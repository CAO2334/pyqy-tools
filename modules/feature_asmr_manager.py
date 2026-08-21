import os
import json
import shutil
import re
import requests
import logging
import datetime
import hashlib
import html
import time
import uuid
from urllib.parse import urlparse

from requests.adapters import HTTPAdapter
from urllib3.util import Retry
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                             QListWidget, QListWidgetItem, QLabel, QLineEdit,
                             QSplitter, QFileDialog, QMessageBox, QMenu,
                             QScrollArea, QFormLayout, QFrame, QDialog,
                             QComboBox, QAbstractItemView, QInputDialog)
from PyQt6.QtGui import QPixmap, QAction, QDesktopServices
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QUrl, QSize, QTimer
from modules.config_manager import CACHE_DIR, COVERS_DIR, StateManager, get_proxy_config
from .flow_layout import FlowLayout
logger = logging.getLogger("ASMRManager")

DATA_FILE = os.path.join(CACHE_DIR, "asmr_manager.json")
# COVERS_DIR is imported from config_manager

VALID_ASMR_SCAN_EXTS = {'.zip', '.rar', '.7z', '.7zip',
                        '.mp4', '.mkv', '.avi', '.mov', '.webm', '.ts', '.m2ts',
                        '.mp3', '.wav', '.flac', '.m4a', '.wma', '.aac', '.ogg'}
VALID_COVER_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.bmp')
RJ_CODE_PATTERN = re.compile(r"RJ\d{6,}", re.IGNORECASE)
HTTP_TIMEOUT = (5, 20)
MAX_COVER_BYTES = 20 * 1024 * 1024
BATCH_FETCH_DELAY_SECONDS = 10.0
# DLsite currently serves this structured endpoint on its own domain, but it is
# not a documented public API. Keep all use behind DLsiteClient with HTML fallback.
DLSITE_PRODUCT_API = "https://www.dlsite.com/maniax/api/=/product.json"
DLSITE_SITE_IDS = {
    "maniax", "home", "girls", "pro", "soft", "books", "bl",
    "girlspro", "girlsdrama", "blpro", "bldrama", "app", "appx", "ai", "aix",
}
ALLOWED_COVER_HOSTS = {"img.dlsite.jp"}
COVER_CONTENT_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}
METADATA_FIELDS = (
    "rj_code", "title", "circle", "cv", "tags", "series", "age_rating",
    "languages", "release_date", "description", "price", "official_price",
    "file_size_bytes", "file_size_display", "rating", "rating_count",
    "review_count", "sales", "source", "source_url", "source_site_id",
    "fetched_at",
)

# if not os.path.exists(COVERS_DIR):
#     os.makedirs(COVERS_DIR)


class MetadataSourceError(RuntimeError):
    pass


class DownloadCancelled(RuntimeError):
    pass


def normalize_rj_code(value):
    value = str(value or "").strip().upper()
    if not re.fullmatch(r"RJ\d{6,}", value):
        return ""
    return value


def _is_meaningful_metadata_value(value):
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


def build_metadata_updates(data, cover_path=None):
    updates = {}
    for key in METADATA_FIELDS:
        value = data.get(key)
        if _is_meaningful_metadata_value(value):
            updates[key] = value
    if cover_path:
        updates["cover_path"] = cover_path
    return updates


def apply_item_updates(data_store, target_uuid, updates):
    for item in data_store:
        if item.get("uuid") == target_uuid:
            item.update(updates)
            return True
    return False


def apply_source_metadata_updates(data_store, target_uuid, data):
    updates = build_metadata_updates(data, data.get("cover_path"))
    for item in data_store:
        if item.get("uuid") != target_uuid:
            continue
        source_metadata = item.get("source_metadata")
        if not isinstance(source_metadata, dict):
            source_metadata = {}
        source_metadata.update(updates)
        item["source_metadata"] = source_metadata

        manual_fields = {
            str(field) for field in (item.get("manual_fields") or [])
            if isinstance(field, str)
        }
        for key, value in updates.items():
            if key in manual_fields and item.get(key) == value:
                manual_fields.discard(key)
            if key not in manual_fields:
                item[key] = value
        item["manual_fields"] = sorted(manual_fields)
        return True
    return False


def update_manual_fields(item, new_values):
    manual_fields = {
        str(field) for field in (item.get("manual_fields") or [])
        if isinstance(field, str)
    }
    source_metadata = item.get("source_metadata")
    if not isinstance(source_metadata, dict):
        source_metadata = {}

    for key, value in new_values.items():
        old_value = item.get(key)
        item[key] = value
        if old_value == value:
            continue
        if key in source_metadata and source_metadata.get(key) == value:
            manual_fields.discard(key)
        else:
            manual_fields.add(key)
    item["manual_fields"] = sorted(manual_fields)
    return item


def set_pending_cover_path(pending_covers, target_uuid, cover_path):
    if target_uuid and cover_path:
        pending_covers[target_uuid] = cover_path


def pop_pending_cover_path(pending_covers, target_uuid):
    if not target_uuid:
        return None
    return pending_covers.pop(target_uuid, None)


def register_background_worker(owner, worker, attr_name="_background_workers"):
    workers = getattr(owner, attr_name, None)
    if workers is None:
        workers = set()
        setattr(owner, attr_name, workers)
    workers.add(worker)
    return worker


def cleanup_background_worker(owner, worker, attr_name="_background_workers"):
    workers = getattr(owner, attr_name, None)
    if workers is not None:
        workers.discard(worker)


def stop_worker_safely(worker, wait_ms=0):
    try:
        if hasattr(worker, "stop"):
            worker.stop()
        running = worker.isRunning() if hasattr(worker, "isRunning") else False
        if running:
            if hasattr(worker, "requestInterruption"):
                worker.requestInterruption()
            if hasattr(worker, "quit"):
                worker.quit()
            # Do not block the GUI thread; retain the worker until finished.
    except Exception:
        logger.warning("Failed to stop worker safely", exc_info=True)


def normalized_path_key(path):
    return os.path.normcase(os.path.normpath(path or ""))


def parse_filename_info(filename):
    info = {'circle': '', 'rj_code': ''}
    rj_match = RJ_CODE_PATTERN.search(filename or "")
    if rj_match:
        info['rj_code'] = rj_match.group(0).upper()
    return info


def find_local_cover_file(path):
    if not os.path.isdir(path):
        base_path = os.path.splitext(path)[0]
        for ext in VALID_COVER_EXTS:
            attempt = base_path + ext
            if os.path.exists(attempt):
                return attempt
        return None

    common_names = ['cover', 'folder', 'main', 'poster', 'front']
    for name in common_names:
        for ext in VALID_COVER_EXTS:
            attempt = os.path.join(path, name + ext)
            if os.path.exists(attempt):
                return attempt
            attempt = os.path.join(path, name.title() + ext)
            if os.path.exists(attempt):
                return attempt

    try:
        for entry in sorted(os.listdir(path), key=str.casefold):
            _, ext = os.path.splitext(entry)
            if ext.lower() in VALID_COVER_EXTS:
                return os.path.join(path, entry)
    except Exception:
        logger.warning(f"Failed to list cover candidates in {path}", exc_info=True)
    return None


def generate_video_thumbnail(video_path, save_path):
    temp_path = save_path + f".{uuid.uuid4().hex}.tmp.jpg"
    try:
        import cv2

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return False
        try:
            frame_count = cap.get(cv2.CAP_PROP_FRAME_COUNT)
            if frame_count > 100:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_count * 0.15))
            success, frame = cap.read()
            if not success or not cv2.imwrite(temp_path, frame):
                return False
        finally:
            cap.release()
        os.replace(temp_path, save_path)
        return True
    except ImportError:
        logger.info("opencv-python not found; skipping video thumbnail")
    except Exception:
        logger.warning("Failed to generate video thumbnail for %s", video_path, exc_info=True)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
    return False


def extract_audio_cover(audio_path, save_path):
    temp_path = save_path + f".{uuid.uuid4().hex}.part"
    try:
        from mutagen import File

        media = File(audio_path)
        if not media:
            return False
        artwork_data = None
        if hasattr(media, "tags") and media.tags:
            for key in media.tags.keys():
                if str(key).startswith("APIC:"):
                    artwork_data = media.tags[key].data
                    break
        if not artwork_data and hasattr(media, "pictures") and media.pictures:
            artwork_data = media.pictures[0].data
        if not artwork_data:
            return False
        with open(temp_path, "wb") as output:
            output.write(artwork_data)
        os.replace(temp_path, save_path)
        return True
    except ImportError:
        logger.info("mutagen not found; skipping embedded audio cover")
    except Exception:
        logger.warning("Failed to extract audio cover from %s", audio_path, exc_info=True)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
    return False


def find_or_generate_cover(path, extract_media=True, cancelled=None):
    cover = find_local_cover_file(path)
    if cover or not extract_media or os.path.isdir(path) or not os.path.isfile(path):
        return cover
    if cancelled and cancelled():
        return None

    os.makedirs(COVERS_DIR, exist_ok=True)
    lower_path = path.lower()
    file_hash = hashlib.sha256(
        normalized_path_key(path).encode("utf-8", errors="replace")
    ).hexdigest()[:24]
    video_exts = {'.mp4', '.mkv', '.avi', '.mov', '.webm', '.ts', '.m2ts', '.wmv'}
    audio_exts = {'.mp3', '.flac', '.m4a', '.ogg'}

    if any(lower_path.endswith(ext) for ext in video_exts):
        cache_path = os.path.join(COVERS_DIR, f"thumb_vid_{file_hash}.jpg")
        if os.path.exists(cache_path) or generate_video_thumbnail(path, cache_path):
            return cache_path
    if cancelled and cancelled():
        return None
    if any(lower_path.endswith(ext) for ext in audio_exts):
        cache_path = os.path.join(COVERS_DIR, f"thumb_aud_{file_hash}.jpg")
        if os.path.exists(cache_path) or extract_audio_cover(path, cache_path):
            return cache_path
    return None


def _new_asmr_entry(full_path, entry_name, cover_finder):
    info = parse_filename_info(entry_name)
    new_item = {
        'uuid': str(uuid.uuid4()),
        'title': entry_name,
        'path': os.path.normpath(full_path),
        'rj_code': info.get('rj_code', ''),
        'circle': info.get('circle', ''),
        'added_date': str(datetime.date.today())
    }
    local_cover = cover_finder(full_path)
    if local_cover:
        new_item['cover_path'] = local_cover
        new_item['manual_fields'] = ['cover_path']
    return new_item


def discover_scan_entries(root_path, existing_path_keys, cover_finder=find_local_cover_file,
                          recursive=False, cancelled=None):
    entries = []
    seen = set(existing_path_keys)

    if not recursive:
        candidates = [
            (entry, os.path.join(root_path, entry))
            for entry in sorted(os.listdir(root_path), key=str.casefold)
        ]
    else:
        candidates = []
        for current_root, dir_names, file_names in os.walk(root_path):
            if cancelled and cancelled():
                break
            dir_names.sort(key=str.casefold)
            file_names.sort(key=str.casefold)
            matched_dirs = []
            for dir_name in list(dir_names):
                if parse_filename_info(dir_name).get("rj_code"):
                    candidates.append((dir_name, os.path.join(current_root, dir_name)))
                    matched_dirs.append(dir_name)
            for dir_name in matched_dirs:
                dir_names.remove(dir_name)
            for file_name in file_names:
                _, ext = os.path.splitext(file_name)
                if ext.lower() in VALID_ASMR_SCAN_EXTS:
                    candidates.append((file_name, os.path.join(current_root, file_name)))

    for entry, full_path in candidates:
        if cancelled and cancelled():
            break
        if not os.path.isdir(full_path):
            _, ext = os.path.splitext(entry)
            if ext.lower() not in VALID_ASMR_SCAN_EXTS:
                continue

        path_key = normalized_path_key(full_path)
        if not path_key or path_key in seen:
            continue
        seen.add(path_key)
        entries.append(_new_asmr_entry(full_path, entry, cover_finder))

    return entries


def write_asmr_data_atomic(data_store, data_file=DATA_FILE):
    data_dir = os.path.dirname(data_file) or "."
    os.makedirs(data_dir, exist_ok=True)
    temp_file = data_file + f".{uuid.uuid4().hex}.tmp"
    backup_file = data_file + ".bak"
    try:
        with open(temp_file, 'w', encoding='utf-8') as f:
            json.dump(data_store, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(data_file):
            shutil.copy2(data_file, backup_file)
        os.replace(temp_file, data_file)
    finally:
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except OSError:
                logger.warning("Failed to remove temporary data file", exc_info=True)


def read_asmr_data(data_file=DATA_FILE):
    candidates = (data_file, data_file + ".bak")
    last_error = None
    for candidate in candidates:
        if not os.path.exists(candidate):
            continue
        try:
            with open(candidate, "r", encoding="utf-8") as source:
                raw = json.load(source)
            if not isinstance(raw, list):
                raise ValueError("ASMR 数据文件根节点不是列表")
            if candidate != data_file:
                logger.warning("Loaded ASMR data from backup: %s", candidate)
            return raw
        except Exception as exc:
            last_error = exc
            logger.error("Failed to load ASMR data from %s: %s", candidate, exc)
    if last_error:
        raise last_error
    return []


def set_no_cover_label(label):
    label.clear()
    label.setText("No Cover")


def canonical_dlsite_url(rj_code, site_id="maniax"):
    normalized = normalize_rj_code(rj_code)
    if not normalized:
        return ""
    site_id = str(site_id or "maniax").strip().lower()
    if site_id not in DLSITE_SITE_IDS:
        site_id = "maniax"
    return f"https://www.dlsite.com/{site_id}/work/=/product_id/{normalized}.html"


def normalize_cover_url(url):
    url = html.unescape(str(url or "").strip())
    if url.startswith("//"):
        url = "https:" + url
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_COVER_HOSTS:
        return ""
    return url


def _clean_html_text(source, separator=" "):
    source = re.sub(r"<br\s*/?>", "\n", source or "", flags=re.IGNORECASE)
    source = re.sub(r"<[^>]+>", separator, source)
    return html.unescape(" ".join(source.split())).strip()


def _extract_table_value(html_source, labels):
    label_pattern = "|".join(re.escape(label) for label in labels)
    match = re.search(
        rf"<th[^>]*>\s*(?:{label_pattern})\s*</th>\s*<td[^>]*>(.*?)</td>",
        html_source,
        re.IGNORECASE | re.DOTALL,
    )
    return match.group(1) if match else ""


def _unique_text(values):
    result = []
    seen = set()
    for value in values:
        value = html.unescape(str(value or "")).strip()
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _age_rating_label(value):
    value = str(value or "").strip()
    return {
        "general": "全年龄",
        "adult": "18禁",
        "r15": "R15",
    }.get(value.lower(), value)


def parse_dlsite_product(payload, requested_rj=""):
    if isinstance(payload, list):
        product = payload[0] if payload else None
    elif isinstance(payload, dict):
        product = payload
    else:
        product = None
    if not isinstance(product, dict):
        raise MetadataSourceError("DLsite 返回了空作品数据")

    workno = normalize_rj_code(product.get("workno") or product.get("product_id"))
    expected = normalize_rj_code(requested_rj) if requested_rj else ""
    if not workno or (expected and workno != expected):
        raise MetadataSourceError("DLsite 返回的作品编号与请求不一致")

    title = str(product.get("work_name") or product.get("product_name") or "").strip()
    if not title:
        raise MetadataSourceError("DLsite 作品数据缺少标题")

    creators = product.get("creaters") or {}
    voice_entries = creators.get("voice_by") if isinstance(creators, dict) else []
    voice_names = [
        entry.get("name") for entry in (voice_entries or []) if isinstance(entry, dict)
    ]
    genres = [
        entry.get("name") for entry in (product.get("genres") or [])
        if isinstance(entry, dict)
    ]
    language_labels = [
        entry.get("label") for entry in (product.get("language_editions") or [])
        if isinstance(entry, dict)
    ]

    image_main = product.get("image_main") or {}
    cover_url = normalize_cover_url(
        image_main.get("url") if isinstance(image_main, dict) else ""
    )
    if not cover_url:
        cover_url = normalize_cover_url(product.get("image_thumb"))

    file_size_bytes = product.get("contents_file_size")
    try:
        file_size_bytes = int(file_size_bytes) if file_size_bytes is not None else None
    except (TypeError, ValueError):
        file_size_bytes = None
    file_size_display = ""
    contents = product.get("contents") or []
    if contents and isinstance(contents[0], dict):
        file_size_display = str(contents[0].get("file_size_unit") or "").strip()

    rating = None
    rate_average_star = product.get("rate_average_star")
    if isinstance(rate_average_star, (int, float)):
        rating = round(float(rate_average_star) / 10.0, 2)
    rate_count_detail = product.get("rate_count_detail") or {}
    if isinstance(rate_count_detail, dict):
        rating_count = sum(
            int(value) for value in rate_count_detail.values()
            if isinstance(value, (int, float))
        )
    elif isinstance(rate_count_detail, list):
        rating_count = sum(
            int(entry.get("count", 0)) for entry in rate_count_detail
            if isinstance(entry, dict) and isinstance(entry.get("count", 0), (int, float))
        )
    else:
        rating_count = None

    site_id = str(product.get("site_id") or "maniax").strip().lower()
    return {
        "rj_code": workno,
        "title": title,
        "circle": str(product.get("maker_name") or "").strip(),
        "cv": " / ".join(_unique_text(voice_names)),
        "tags": _unique_text(genres),
        "series": str(product.get("series_name") or "").strip(),
        "age_rating": _age_rating_label(product.get("age_category_string")),
        "languages": " / ".join(_unique_text(language_labels)),
        "release_date": str(product.get("regist_date") or "").split(" ")[0],
        "description": str(product.get("intro_s") or "").strip(),
        "price": product.get("price"),
        "official_price": product.get("official_price"),
        "file_size_bytes": file_size_bytes,
        "file_size_display": file_size_display,
        "rating": rating,
        "rating_count": rating_count,
        "review_count": product.get("review_count"),
        "sales": product.get("dl_count"),
        "source": "DLsite",
        "source_site_id": site_id,
        "source_url": canonical_dlsite_url(workno, site_id),
        "cover_url": cover_url,
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def parse_dlsite_html(html_source, rj_code, site_type="maniax"):
    normalized = normalize_rj_code(rj_code)
    if not normalized:
        raise MetadataSourceError("RJ号格式无效")

    maker_html = _extract_table_value(html_source, ("サークル名", "ブランド名", "Maker"))
    circle = _clean_html_text(maker_html)
    title_match = re.search(
        r'<meta\s+property=["\']og:title["\']\s+content=["\'](.*?)["\']',
        html_source,
        re.IGNORECASE | re.DOTALL,
    )
    if not title_match:
        title_match = re.search(
            r'<h1[^>]*id=["\']work_name["\'][^>]*>(.*?)</h1>',
            html_source,
            re.IGNORECASE | re.DOTALL,
        )
    title = _clean_html_text(title_match.group(1)) if title_match else ""
    title = re.sub(r"\s*\|\s*DLsite.*$", "", title, flags=re.IGNORECASE).strip()
    if circle and title.endswith(f" [{circle}]"):
        title = title[:-len(circle) - 3].rstrip()
    if not title:
        raise MetadataSourceError("DLsite 页面缺少作品标题")

    image_match = re.search(
        r'<meta\s+property=["\']og:image["\']\s+content=["\'](.*?)["\']',
        html_source,
        re.IGNORECASE | re.DOTALL,
    )
    tag_container = re.search(
        r'<div[^>]*class=["\'][^"\']*main_genre[^"\']*["\'][^>]*>(.*?)</div>',
        html_source,
        re.IGNORECASE | re.DOTALL,
    )
    tag_values = []
    if tag_container:
        tag_values = [
            _clean_html_text(value)
            for value in re.findall(r"<a[^>]*>(.*?)</a>", tag_container.group(1), re.DOTALL)
        ]

    language_values = [
        _clean_html_text(value)
        for value in re.findall(
            r'<a[^>]*class=["\'][^"\']*work_edition_linklist_item[^"\']*["\'][^>]*>(.*?)</a>',
            html_source,
            re.IGNORECASE | re.DOTALL,
        )
    ]
    description = ""
    description_match = re.search(
        r'<meta\s+property=["\']og:description["\']\s+content=["\'](.*?)["\']',
        html_source,
        re.IGNORECASE | re.DOTALL,
    )
    if description_match:
        description = html.unescape(description_match.group(1)).strip()
        description = description.split("「DLsite", 1)[0].strip()

    result = {
        "rj_code": normalized,
        "title": title,
        "circle": circle,
        "cv": _clean_html_text(_extract_table_value(html_source, ("CV", "声優", "Voice Actor"))),
        "tags": _unique_text(tag_values),
        "series": _clean_html_text(_extract_table_value(html_source, ("シリーズ名", "Series"))),
        "age_rating": _clean_html_text(_extract_table_value(html_source, ("年齢指定", "Age"))),
        "languages": " / ".join(_unique_text(language_values)),
        "release_date": _clean_html_text(
            _extract_table_value(html_source, ("販売日", "Release Date"))
        ),
        "description": description,
        "file_size_display": _clean_html_text(
            _extract_table_value(html_source, ("ファイル容量", "File Size"))
        ),
        "source": "DLsite",
        "source_site_id": site_type if site_type in DLSITE_SITE_IDS else "maniax",
        "source_url": canonical_dlsite_url(normalized, site_type),
        "cover_url": normalize_cover_url(image_match.group(1) if image_match else ""),
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    return result


def create_http_session():
    retry = Retry(
        total=3,
        connect=3,
        read=2,
        status=3,
        backoff_factor=0.8,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    session = requests.Session()
    session.headers.update({
        "User-Agent": "PythonProject1-ASMRManager/1.0 (local desktop metadata lookup)",
        "Accept-Language": "ja-JP,ja;q=0.9,en;q=0.7",
    })
    session.mount("https://", HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4))
    session.max_redirects = 5
    return session


class DLsiteClient:
    def __init__(self, session=None, proxies=None, timeout=HTTP_TIMEOUT):
        self.session = session or create_http_session()
        self._owns_session = session is None
        self.proxies = get_proxy_config() if proxies is None else proxies
        self.timeout = timeout

    def close(self):
        if self._owns_session:
            self.session.close()

    def fetch_metadata(self, rj_code, cancelled=None):
        normalized = normalize_rj_code(rj_code)
        if not normalized:
            raise MetadataSourceError("RJ号格式应为 RJ 加至少 6 位数字")
        if cancelled and cancelled():
            raise DownloadCancelled("操作已取消")

        api_error = None
        try:
            response = self.session.get(
                DLSITE_PRODUCT_API,
                params={"workno": normalized},
                headers={"Accept": "application/json"},
                proxies=self.proxies,
                timeout=self.timeout,
            )
            response.raise_for_status()
            if cancelled and cancelled():
                raise DownloadCancelled("操作已取消")
            return parse_dlsite_product(response.json(), normalized)
        except DownloadCancelled:
            raise
        except Exception as exc:
            api_error = exc
            logger.warning("DLsite structured endpoint failed for %s: %s", normalized, exc)

        if cancelled and cancelled():
            raise DownloadCancelled("操作已取消")
        page_url = canonical_dlsite_url(normalized, "maniax")
        try:
            response = self.session.get(
                page_url,
                headers={"Accept": "text/html,application/xhtml+xml"},
                proxies=self.proxies,
                timeout=self.timeout,
            )
            response.raise_for_status()
            if cancelled and cancelled():
                raise DownloadCancelled("操作已取消")
            site_match = re.search(r"dlsite\.com/([^/]+)/work/", str(response.url))
            site_type = site_match.group(1).lower() if site_match else "maniax"
            return parse_dlsite_html(response.text, normalized, site_type)
        except DownloadCancelled:
            raise
        except Exception as page_error:
            raise MetadataSourceError(
                f"DLsite 获取失败；结构化接口: {api_error}；页面降级: {page_error}"
            ) from page_error


def get_feature():
    return {
        'name': 'ASMR管理',
        'icon': 'assets/icons/category_files.png',
        'category': '文件工具',
        'widget': ASMRManagerWidget
    }

class DLsiteScraper(QThread):
    succeeded = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, rj_code):
        super().__init__()
        self.rj_code = normalize_rj_code(rj_code)
        self.running = True

    def run(self):
        client = None
        try:
            client = DLsiteClient()
            data = client.fetch_metadata(self.rj_code, self._is_cancelled)
            if not self._is_cancelled():
                self.succeeded.emit(data)
        except DownloadCancelled:
            return
        except Exception as exc:
            if not self._is_cancelled():
                self.error.emit(str(exc))
        finally:
            if client is not None:
                client.close()

    def parse_html(self, html_source, site_type):
        return parse_dlsite_html(html_source, self.rj_code, site_type)

    def _is_cancelled(self):
        return not self.running or self.isInterruptionRequested()

    def stop(self):
        self.running = False
        self.requestInterruption()


def download_cover_to_cache(url, rj_code, session=None, proxies=None,
                            cancelled=None, max_bytes=MAX_COVER_BYTES):
    normalized_url = normalize_cover_url(url)
    if not normalized_url:
        raise MetadataSourceError("封面地址不是受信任的 DLsite HTTPS 图片地址")

    normalized_rj = normalize_rj_code(rj_code)
    owns_session = session is None
    session = session or create_http_session()
    proxies = get_proxy_config() if proxies is None else proxies
    temp_path = ""
    try:
        if cancelled and cancelled():
            raise DownloadCancelled("封面下载已取消")
        with session.get(
            normalized_url,
            headers={"Accept": "image/jpeg,image/png,image/webp,image/bmp"},
            stream=True,
            proxies=proxies,
            timeout=HTTP_TIMEOUT,
        ) as response:
            response.raise_for_status()
            content_type = str(response.headers.get("Content-Type") or "").split(";", 1)[0].lower()
            extension = COVER_CONTENT_TYPES.get(content_type)
            if not extension:
                raise MetadataSourceError(f"封面响应类型不受支持: {content_type or '未知'}")

            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    if int(content_length) > max_bytes:
                        raise MetadataSourceError("封面文件超过 20MB 限制")
                except ValueError:
                    pass

            os.makedirs(COVERS_DIR, exist_ok=True)
            stem = normalized_rj or f"cover_{uuid.uuid4().hex}"
            save_path = os.path.join(COVERS_DIR, stem + extension)
            temp_path = save_path + f".{uuid.uuid4().hex}.part"
            total = 0
            with open(temp_path, "wb") as output:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if cancelled and cancelled():
                        raise DownloadCancelled("封面下载已取消")
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise MetadataSourceError("封面文件超过 20MB 限制")
                    output.write(chunk)
            if total <= 0:
                raise MetadataSourceError("封面响应为空")
            os.replace(temp_path, save_path)
            temp_path = ""
            return save_path
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.warning("Failed to remove partial cover %s", temp_path, exc_info=True)
        if owns_session:
            session.close()


class CoverDownloadWorker(QThread):
    cover_downloaded = pyqtSignal(str, str)  # uuid, cover_path
    error = pyqtSignal(str)

    def __init__(self, target_uuid, url, rj_code):
        super().__init__()
        self.target_uuid = target_uuid
        self.url = url
        self.rj_code = rj_code
        self.running = True

    def run(self):
        try:
            save_path = download_cover_to_cache(
                self.url,
                self.rj_code,
                cancelled=self._is_cancelled,
            )
            if self._is_cancelled():
                return
            self.cover_downloaded.emit(self.target_uuid, save_path)
        except DownloadCancelled:
            return
        except Exception as e:
            logger.error(f"Failed to download cover: {e}")
            self.error.emit(str(e))

    def _is_cancelled(self):
        return not self.running or self.isInterruptionRequested()

    def stop(self):
        self.running = False
        self.requestInterruption()


class ScanFolderWorker(QThread):
    scan_finished = pyqtSignal(list)
    error = pyqtSignal(str)

    def __init__(self, root_path, existing_path_keys, recursive=False):
        super().__init__()
        self.root_path = root_path
        self.existing_path_keys = set(existing_path_keys)
        self.recursive = recursive
        self.running = True

    def run(self):
        try:
            if not self.running:
                return
            entries = discover_scan_entries(
                self.root_path,
                self.existing_path_keys,
                find_local_cover_file,
                recursive=self.recursive,
                cancelled=self._is_cancelled,
            )
            if self.running:
                self.scan_finished.emit(entries)
        except Exception as e:
            logger.error(f"ASMR scan failed: {e}", exc_info=True)
            self.error.emit(str(e))

    def stop(self):
        self.running = False
        self.requestInterruption()

    def _is_cancelled(self):
        return not self.running or self.isInterruptionRequested()


class BatchFetchWorker(QThread):
    item_updated = pyqtSignal(str, dict)
    item_failed = pyqtSignal(str, str)
    progress_updated = pyqtSignal(int, int, int, int, int)
    completed = pyqtSignal(dict)

    def __init__(self, data_store, uuids, client_factory=DLsiteClient,
                 delay_seconds=BATCH_FETCH_DELAY_SECONDS):
        super().__init__()
        self.data_store = [dict(item) for item in data_store if isinstance(item, dict)]
        self.uuids = list(uuids)
        self.client_factory = client_factory
        self.delay_seconds = max(0.0, float(delay_seconds))
        self.running = True

    def run(self):
        total = len(self.uuids)
        summary = {
            "total": total,
            "processed": 0,
            "success": 0,
            "failed": 0,
            "skipped": 0,
            "cancelled": False,
        }
        client = None
        try:
            client = self.client_factory()
            for index, target_uuid in enumerate(self.uuids, start=1):
                if self._is_cancelled():
                    summary["cancelled"] = True
                    break

                item = next(
                    (entry for entry in self.data_store if entry.get('uuid') == target_uuid),
                    None,
                )
                rj_code = normalize_rj_code(item.get('rj_code')) if item else ""
                if not item or not rj_code:
                    summary["skipped"] += 1
                    summary["processed"] += 1
                    self.progress_updated.emit(
                        summary["processed"], total, summary["success"],
                        summary["failed"], summary["skipped"],
                    )
                    continue

                try:
                    found_data = client.fetch_metadata(rj_code, self._is_cancelled)
                    cover_path = None
                    cover_url = found_data.get('cover_url')
                    manual_fields = set(item.get("manual_fields") or [])
                    if cover_url and "cover_path" not in manual_fields:
                        try:
                            cover_path = download_cover_to_cache(
                                cover_url,
                                rj_code,
                                session=client.session,
                                proxies=client.proxies,
                                cancelled=self._is_cancelled,
                            )
                        except DownloadCancelled:
                            raise
                        except Exception as cover_error:
                            logger.warning(
                                "Batch cover download failed for %s: %s",
                                rj_code,
                                cover_error,
                            )

                    self.item_updated.emit(
                        target_uuid,
                        build_metadata_updates(found_data, cover_path),
                    )
                    summary["success"] += 1
                except DownloadCancelled:
                    summary["cancelled"] = True
                    break
                except Exception as exc:
                    summary["failed"] += 1
                    logger.error("Batch fetch error for %s: %s", rj_code, exc)
                    self.item_failed.emit(target_uuid, str(exc))

                summary["processed"] += 1
                self.progress_updated.emit(
                    summary["processed"], total, summary["success"],
                    summary["failed"], summary["skipped"],
                )
                if index < total and not self._wait_between_requests():
                    summary["cancelled"] = True
                    break
        except Exception as exc:
            remaining = max(1, total - summary["processed"]) if total else 0
            summary["failed"] += remaining
            logger.error("Batch fetch worker failed: %s", exc, exc_info=True)
            self.item_failed.emit("", str(exc))
        finally:
            if client is not None:
                client.close()
            self.completed.emit(summary)

    def stop(self):
        self.running = False
        self.requestInterruption()

    def _is_cancelled(self):
        return not self.running or self.isInterruptionRequested()

    def _wait_between_requests(self):
        deadline = time.monotonic() + self.delay_seconds
        while time.monotonic() < deadline:
            if self._is_cancelled():
                return False
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        return True


class CoverGeneratorWorker(QThread):
    """
    Background worker to check and generate missing covers for existing items.
    """
    cover_updated = pyqtSignal(str, str) # uuid, new_cover_path
    log_message = pyqtSignal(str)

    def __init__(self, items):
        super().__init__()
        self.items = items
        self.running = True

    def run(self):
        for item in self.items:
            if self._is_cancelled():
                break

            current_cover = item.get('cover_path')
            if current_cover and os.path.exists(current_cover):
                continue

            path = item.get('path', '')
            if not os.path.exists(path):
                continue

            target_uuid = item.get('uuid')
            found_cover = self._find_cover(path)

            if found_cover:
                self.cover_updated.emit(target_uuid, found_cover)
                self.log_message.emit(f"Found cover for {item.get('title')}: {found_cover}")

    def _find_cover(self, path):
        return find_or_generate_cover(path, extract_media=True, cancelled=self._is_cancelled)

    def _generate_video_thumbnail(self, video_path, save_path):
        return generate_video_thumbnail(video_path, save_path)

    def _extract_audio_cover(self, audio_path, save_path):
        return extract_audio_cover(audio_path, save_path)

    def stop(self):
        self.running = False
        self.requestInterruption()

    def _is_cancelled(self):
        return not self.running or self.isInterruptionRequested()


# Backward-compatible alias for older imports.
CoverGeneratoWorker = CoverGeneratorWorker


class ClickableLabel(QLabel):
    doubleClicked = pyqtSignal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()

class ImageViewerDialog(QDialog):
    def __init__(self, image_path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("查看封面")
        self.resize(800, 600)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        pixmap = QPixmap(image_path)
        if not pixmap.isNull():
            self.image_label.setPixmap(pixmap)

        self.scroll_area.setWidget(self.image_label)
        layout.addWidget(self.scroll_area)

        # Close on click
        self.image_label.mousePressEvent = lambda e: self.close()

class ASMRItemWidget(QWidget):
    def __init__(self, data, parent=None):
        super().__init__(parent)
        self.data = data
        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)

        # Cover (Rectangular aspect ratio, e.g. 16:9 for videos)
        self.cover_lbl = QLabel()
        self.cover_lbl.setFixedSize(120, 68) # ~16:9 ratio
        self.cover_lbl.setStyleSheet("background-color: #eee; border-radius: 4px;")
        self.cover_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_lbl.setText("封面")

        if data.get('cover_path') and os.path.exists(data['cover_path']) and hasattr(QTimer, "singleShot"):
            QTimer.singleShot(0, self._load_cover_pixmap)
        layout.addWidget(self.cover_lbl)

        # Info
        info_layout = QVBoxLayout()
        title = data.get('title', '未知标题')
        code = data.get('rj_code', '')
        circle = data.get('circle', '')

        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet("font-weight: bold; font-size: 14px;")

        display_sub = ""
        if code:
            display_sub = f"{code} | {circle}" if circle else code
        elif circle:
            display_sub = circle
        else:
            # If no code and no circle, show nothing (cleaner for generic files)
            # or maybe show size/date if we had it easily available/formatted
            display_sub = ""

        self.code_lbl = QLabel(display_sub)
        self.code_lbl.setStyleSheet("color: #666;")

        info_layout.addWidget(self.title_lbl)
        info_layout.addWidget(self.code_lbl)
        layout.addLayout(info_layout)
        layout.addStretch()

    def _load_cover_pixmap(self):
        cover_path = self.data.get('cover_path')
        if not cover_path or not os.path.exists(cover_path):
            return
        pix = QPixmap(cover_path)
        if not pix.isNull():
            self.cover_lbl.setPixmap(pix.scaled(
                self.cover_lbl.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            ))


class ASMRManagerWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.data_store = []
        self._item_widget_cache = {}
        self._item_widget_signatures = {}
        self._item_list_item_cache = {}
        self._nav_item_cache = {}
        self._background_workers = set()
        self._pending_cover_paths_by_uuid = {}
        # 默认分类列表
        self.system_categories = ["全部项目", "未分类"]
        self.user_categories = ["听过", "想听", "好用", "收藏"]
        self.current_category_filter = "全部项目"  # 当前选中的分类

        self._load_data()
        self._setup_ui()
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(150)
        self._filter_timer.timeout.connect(self._refresh_items)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._flush_save_data)
        self._refresh_nav()  # 刷新左侧导航
        self._refresh_items()  # 刷新中间列表

        # Start background cover check
        # Pass a copy of data to avoid thread issues
        self.cover_worker = self._track_background_worker(CoverGeneratorWorker([d.copy() for d in self.data_store]))
        self.cover_worker.cover_updated.connect(self._on_background_cover_found)
        self.cover_worker.log_message.connect(lambda msg: logger.info(msg))
        self.cover_worker.start()

    def _track_background_worker(self, worker):
        register_background_worker(self, worker)

        def release_worker(*_args, worker_ref=worker):
            cleanup_background_worker(self, worker_ref)

        signal = getattr(worker, "finished", None)
        if signal:
            try:
                signal.connect(release_worker)
            except Exception:
                pass

        return worker

    def _cancel_active_fetches(self):
        cancelled = False
        worker_types = (DLsiteScraper, BatchFetchWorker, CoverDownloadWorker)
        for worker in list(getattr(self, "_background_workers", set())):
            if isinstance(worker, worker_types) and worker.isRunning():
                stop_worker_safely(worker, 200)
                cancelled = True
        if cancelled:
            self.metadata_status_label.setStyleSheet("color: #ef6c00;")
            self.metadata_status_label.setText("正在取消任务…")
        self.cancel_fetch_btn.setEnabled(False)

    def _update_cancel_button(self):
        worker_types = (DLsiteScraper, BatchFetchWorker, CoverDownloadWorker)
        active = any(
            isinstance(worker, worker_types) and worker.isRunning()
            for worker in getattr(self, "_background_workers", set())
        )
        self.cancel_fetch_btn.setEnabled(active)

    def hideEvent(self, event):
        """隐藏时停止后台线程"""
        super().hideEvent(event)
        self._flush_save_data()
        for worker in list(getattr(self, "_background_workers", set())):
            stop_worker_safely(worker)

    def showEvent(self, event):
        """显示时恢复刷新"""
        super().showEvent(event)
        # 可以选择不重新启动后台线程，因为通常只需要首次加载时检查封面

    def _on_background_cover_found(self, uuid, new_path):
        # Update data store
        updated = False
        for item in self.data_store:
            if item.get('uuid') == uuid:
                if item.get('cover_path') != new_path:
                    update_manual_fields(item, {'cover_path': new_path})
                    updated = True
                break

        if updated:
            # Save silently
            self._save_data()
            list_item = self._item_list_item_cache.get(uuid)
            data = next((x for x in self.data_store if x.get('uuid') == uuid), None)
            if list_item and data:
                self._item_widget_signatures.pop(uuid, None)
                self.item_list.setItemWidget(list_item, self._ensure_item_widget(uuid, data))

    def _setup_ui(self):
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        # === 1. Left Panel: Category Navigation ===
        nav_panel = QWidget()
        nav_layout = QVBoxLayout(nav_panel)
        nav_layout.setContentsMargins(0, 0, 0, 0)

        nav_header = QLabel("  分类导航")
        nav_header.setStyleSheet("font-weight: bold; padding: 8px; background-color: #f0f0f0;")
        nav_layout.addWidget(nav_header)

        self.nav_list = QListWidget()
        self.nav_list.setFrameShape(QFrame.Shape.NoFrame)
        self.nav_list.setStyleSheet("""
            QListWidget::item { padding: 8px; }
            QListWidget::item:selected { background-color: #e3f2fd; color: #1976d2; }
        """)
        self.nav_list.itemClicked.connect(self._on_nav_selected)
        nav_layout.addWidget(self.nav_list)

        # === 2. Middle Panel: Item List & Toolbar ===
        list_panel = QWidget()
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(5, 5, 5, 5)

        # Toolbar
        toolbar = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索...")
        self.search_input.textChanged.connect(self._filter_list)

        add_btn = QPushButton("+")
        add_btn.setToolTip("添加项目")
        add_btn.setMaximumWidth(30)
        add_btn.clicked.connect(self._add_item_dialog)

        scan_btn = QPushButton("📂")
        scan_btn.setToolTip("扫描文件夹")
        scan_btn.setMaximumWidth(30)
        scan_btn.clicked.connect(self._scan_folder_dialog)

        toolbar.addWidget(self.search_input)
        toolbar.addWidget(add_btn)
        toolbar.addWidget(scan_btn)
        list_layout.addLayout(toolbar)

        # Item List
        self.item_list = QListWidget()
        self.item_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.item_list.itemClicked.connect(self._on_item_selected)
        self.item_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.item_list.customContextMenuRequested.connect(self._show_context_menu)
        list_layout.addWidget(self.item_list)

        # === 3. Right Panel: Details ===
        self.detail_panel = QFrame()
        self.detail_panel.setFrameShape(QFrame.Shape.StyledPanel)
        self.detail_panel.setVisible(False)  # Initially hidden
        self._setup_detail_ui()

        # === Splitter Setup ===
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(nav_panel)
        splitter.addWidget(list_panel)
        splitter.addWidget(self.detail_panel)

        # Set initial sizes (Nav: 15%, List: 45%, Detail: 40%)
        splitter.setStretchFactor(0, 15)
        splitter.setStretchFactor(1, 45)
        splitter.setStretchFactor(2, 40)

        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)

        main_layout.addWidget(splitter)

    def _setup_detail_ui(self):
        layout = QVBoxLayout(self.detail_panel)

        # Top: Cover and Basic Info
        top_layout = QHBoxLayout()

        # Usign ClickableLabel for detail view
        self.detail_cover = ClickableLabel()
        self.detail_cover.setFixedSize(320, 180)  # Widescreen rectangle
        self.detail_cover.setStyleSheet("border: 1px solid #ccc; background-color: #f0f0f0;")
        self.detail_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_cover.setText("No Cover")
        self.detail_cover.doubleClicked.connect(self._show_full_cover)

        # --- Right Side Panel ---
        right_sub = QVBoxLayout()

        # --- Form for Editable Info ---
        form_layout = QFormLayout()
        self.edit_title = QLineEdit()
        self.edit_rj = QLineEdit()
        self.edit_circle = QLineEdit()
        self.edit_cv = QLineEdit()
        self.edit_tags = QLineEdit()
        self.edit_category = QComboBox()
        self.edit_category.setEditable(True)
        self.path_lbl = QLabel("")
        self.path_lbl.setWordWrap(True)

        form_layout.addRow("标题:", self.edit_title)
        form_layout.addRow("RJ号:", self.edit_rj)
        form_layout.addRow("社团:", self.edit_circle)
        form_layout.addRow("CV:", self.edit_cv)

        # 澄清概念：用户自定义的“分类”
        form_layout.addRow("分类:", self.edit_category)

        # 澄清概念：从网站获取的“标签”，设为只读
        self.edit_tags.setReadOnly(True)
        form_layout.addRow("DLsite标签:", self.edit_tags)

        form_layout.addRow("路径:", self.path_lbl)
        right_sub.addLayout(form_layout)

        # --- Buttons ---
        btn_layout = QHBoxLayout()
        self.fetch_btn = QPushButton("从DLsite抓取信息")
        self.fetch_btn.clicked.connect(self._fetch_metadata)
        self.cancel_fetch_btn = QPushButton("取消任务")
        self.cancel_fetch_btn.setEnabled(False)
        self.cancel_fetch_btn.clicked.connect(self._cancel_active_fetches)
        self.open_btn = QPushButton("打开")
        self.open_btn.clicked.connect(self._open_item_path)
        save_btn = QPushButton("保存修改")
        save_btn.clicked.connect(self._save_current_item)
        delete_btn = QPushButton("删除条目")
        delete_btn.setStyleSheet("color: red;")
        delete_btn.clicked.connect(self._delete_selected_items)
        btn_layout.addWidget(self.fetch_btn)
        btn_layout.addWidget(self.cancel_fetch_btn)
        btn_layout.addWidget(self.open_btn)
        btn_layout.addWidget(save_btn)
        btn_layout.addWidget(delete_btn)
        right_sub.addLayout(btn_layout)

        # --- Link Buttons ---
        link_layout = QHBoxLayout()
        self.btn_dlsite = QPushButton("🔗 DLsite")
        self.btn_dlsite.setStyleSheet(
            "QPushButton { background-color: #1e88e5; color: white; border: none; padding: 6px 12px; border-radius: 4px; } QPushButton:hover { background-color: #1976d2; } QPushButton:disabled { background-color: #bdbdbd; }")
        self.btn_dlsite.clicked.connect(self._open_dlsite)
        link_layout.addWidget(self.btn_dlsite)
        self.btn_asmr_one = QPushButton("🎧 ASMR.one（暂不可用）")
        self.btn_asmr_one.setStyleSheet(
            "QPushButton { background-color: #7b1fa2; color: white; border: none; padding: 6px 12px; border-radius: 4px; } QPushButton:hover { background-color: #6a1b9a; } QPushButton:disabled { background-color: #bdbdbd; }")
        self.btn_asmr_one.clicked.connect(self._open_asmr_one)
        self.btn_asmr_one.setEnabled(False)
        self.btn_asmr_one.setToolTip("ASMR.one 当前页面和作品接口不可稳定访问，暂不作为数据源")
        link_layout.addWidget(self.btn_asmr_one)
        link_layout.addStretch()
        right_sub.addLayout(link_layout)

        # === DLsite Info Display Area ===
        self.dlsite_info_widget = QWidget()
        dlsite_info_layout = QVBoxLayout(self.dlsite_info_widget)
        dlsite_info_layout.setContentsMargins(0, 8, 0, 0)
        dlsite_info_layout.setSpacing(6)

        info_badge_style = "QLabel { background-color: #f5f5f5; border: 1px solid #e0e0e0; border-radius: 4px; padding: 4px 8px; font-size: 11px; color: #555; }"

        # Row 1: Circle, Series
        row1_layout = QHBoxLayout()
        self.lbl_circle_badge = QLabel("社团: -")
        self.lbl_circle_badge.setStyleSheet(info_badge_style)
        self.lbl_circle_badge.setWordWrap(True) # 允许换行
        row1_layout.addWidget(self.lbl_circle_badge)
        row1_layout.addStretch()
        dlsite_info_layout.addLayout(row1_layout)

        # Row 2: Series (系列单独一行，防止挤压)
        row_series_layout = QHBoxLayout()
        self.lbl_series_badge = QLabel("系列: -")
        self.lbl_series_badge.setStyleSheet(info_badge_style)
        self.lbl_series_badge.setWordWrap(True) # 允许长标题自动换行
        row_series_layout.addWidget(self.lbl_series_badge)
        row_series_layout.addStretch()
        dlsite_info_layout.addLayout(row_series_layout)

        # Row 2: CV, Age Rating
        row2_layout = QHBoxLayout()
        self.lbl_cv_badge = QLabel("声优: -")
        self.lbl_cv_badge.setStyleSheet(info_badge_style)
        row2_layout.addWidget(self.lbl_cv_badge)
        self.lbl_age_badge = QLabel("年龄指定: -")
        self.lbl_age_badge.setStyleSheet(info_badge_style.replace("#f5f5f5", "#fff3e0").replace("#e0e0e0", "#ffcc80"))
        row2_layout.addWidget(self.lbl_age_badge)
        row2_layout.addStretch()
        dlsite_info_layout.addLayout(row2_layout)

        # Row 3: Language
        self.lbl_lang_badge = QLabel("语言: -")
        self.lbl_lang_badge.setStyleSheet(info_badge_style.replace("#f5f5f5", "#e3f2fd").replace("#e0e0e0", "#90caf9"))
        dlsite_info_layout.addWidget(self.lbl_lang_badge)

        row3_layout = QHBoxLayout()
        self.lbl_release_badge = QLabel("发售日: -")
        self.lbl_release_badge.setStyleSheet(info_badge_style)
        row3_layout.addWidget(self.lbl_release_badge)
        self.lbl_price_badge = QLabel("价格: -")
        self.lbl_price_badge.setStyleSheet(info_badge_style)
        row3_layout.addWidget(self.lbl_price_badge)
        self.lbl_size_badge = QLabel("容量: -")
        self.lbl_size_badge.setStyleSheet(info_badge_style)
        row3_layout.addWidget(self.lbl_size_badge)
        dlsite_info_layout.addLayout(row3_layout)

        row4_layout = QHBoxLayout()
        self.lbl_rating_badge = QLabel("评分: -")
        self.lbl_rating_badge.setStyleSheet(info_badge_style)
        row4_layout.addWidget(self.lbl_rating_badge)
        self.lbl_source_badge = QLabel("来源: -")
        self.lbl_source_badge.setStyleSheet(info_badge_style)
        row4_layout.addWidget(self.lbl_source_badge)
        dlsite_info_layout.addLayout(row4_layout)

        self.lbl_description = QLabel("简介: -")
        self.lbl_description.setWordWrap(True)
        self.lbl_description.setMaximumHeight(90)
        self.lbl_description.setStyleSheet(info_badge_style)
        dlsite_info_layout.addWidget(self.lbl_description)

        # === Tag Display Area (with FlowLayout for auto-wrapping) ===
        tags_widget_container = QWidget()
        self.tags_layout = FlowLayout(tags_widget_container)  # Apply FlowLayout
        self.tags_layout.setContentsMargins(0, 4, 0, 0)
        self.tags_layout.setSpacing(6)
        dlsite_info_layout.addWidget(tags_widget_container)

        self.metadata_status_label = QLabel("")
        self.metadata_status_label.setWordWrap(True)
        dlsite_info_layout.addWidget(self.metadata_status_label)

        right_sub.addWidget(self.dlsite_info_widget)
        right_sub.addStretch()

        # --- Final Assembly ---
        cover_layout = QVBoxLayout()
        cover_layout.addWidget(self.detail_cover)
        browse_cover_btn = QPushButton("手动选择封面")
        browse_cover_btn.clicked.connect(self._browse_cover)
        cover_layout.addWidget(browse_cover_btn)
        cover_layout.addStretch()

        top_layout.addLayout(cover_layout)
        top_layout.addLayout(right_sub)

        layout.addLayout(top_layout)

        self.current_item_uuid = None

    def _open_dlsite(self):
        """打开 DLsite 页面"""
        rj_code = normalize_rj_code(self.edit_rj.text())
        if not rj_code:
            QMessageBox.warning(self, "提示", "RJ号格式应为 RJ 加至少 6 位数字")
            return
        item = next(
            (entry for entry in self.data_store if entry.get("uuid") == self.current_item_uuid),
            None,
        )
        source_url = str(item.get("source_url") or "") if item else ""
        if not source_url.startswith("https://www.dlsite.com/"):
            source_url = canonical_dlsite_url(
                rj_code,
                item.get("source_site_id", "maniax") if item else "maniax",
            )
        url = source_url
        QDesktopServices.openUrl(QUrl(url))

    def _open_asmr_one(self):
        """ASMR.one 当前不可稳定访问，仅保留兼容入口。"""
        rj_code = normalize_rj_code(self.edit_rj.text())
        if not rj_code:
            QMessageBox.warning(self, "提示", "RJ号格式应为 RJ 加至少 6 位数字")
            return
        url = f"https://asmr.one/work/{rj_code}"
        QDesktopServices.openUrl(QUrl(url))

    def _browse_cover(self):
        # 只需要打开当前文件夹
        init_dir = ""

        # Try to open in the current item's folder
        if self.current_item_uuid:
            item = next((x for x in self.data_store if x.get('uuid') == self.current_item_uuid), None)
            if item:
                path = item.get('path', '')
                if path and os.path.exists(path):
                    if os.path.isdir(path):
                        init_dir = path
                    else:
                        init_dir = os.path.dirname(path)

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择封面图片",
            init_dir,
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if file_path:
            temp_path = ""
            try:
                if not self.current_item_uuid:
                    return
                ext = os.path.splitext(file_path)[1].lower()
                if ext not in VALID_COVER_EXTS:
                    raise ValueError("不支持的图片格式")
                os.makedirs(COVERS_DIR, exist_ok=True)
                new_filename = f"manual_{uuid.uuid4().hex}{ext}"
                save_path = os.path.join(COVERS_DIR, new_filename)
                temp_path = save_path + f".{uuid.uuid4().hex}.part"
                shutil.copy2(file_path, temp_path)
                os.replace(temp_path, save_path)
                temp_path = ""

                item = next(
                    (
                        entry for entry in self.data_store
                        if entry.get("uuid") == self.current_item_uuid
                    ),
                    None,
                )
                if item:
                    update_manual_fields(item, {"cover_path": save_path})
                self.current_detail_cover_path = save_path
                self._save_data()
                self._refresh_tree_item(self.current_item_uuid)
                self.detail_cover.setPixmap(
                    QPixmap(save_path).scaled(
                        self.detail_cover.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
            except Exception as e:
                QMessageBox.warning(self, "错误", f"无法复制图片: {e}")
            finally:
                if temp_path and os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

    def _load_data(self):
        self.data_store = []
        if os.path.exists(DATA_FILE) or os.path.exists(DATA_FILE + ".bak"):
            try:
                raw = read_asmr_data(DATA_FILE)
                if isinstance(raw, list):
                    for idx, item in enumerate(raw):
                        if not isinstance(item, dict):
                            continue
                        path = item.get('path', '')
                        if not path:
                            continue
                        normalized = dict(item)
                        normalized['uuid'] = str(normalized.get('uuid') or uuid.uuid4())
                        normalized['title'] = str(normalized.get('title') or os.path.basename(path) or "未命名")
                        normalized['path'] = os.path.normpath(path)
                        detected_rj = parse_filename_info(os.path.basename(path)).get("rj_code", "")
                        normalized['rj_code'] = normalize_rj_code(
                            normalized.get('rj_code')
                        ) or detected_rj
                        normalized.setdefault('circle', '')
                        normalized.setdefault('cv', '')
                        tags = normalized.get('tags', [])
                        if isinstance(tags, str):
                            tags = [part.strip() for part in tags.split(",") if part.strip()]
                        normalized['tags'] = tags if isinstance(tags, list) else []
                        languages = normalized.get("languages", "")
                        if isinstance(languages, list):
                            languages = " / ".join(_unique_text(languages))
                        normalized["languages"] = str(languages or "")
                        source_metadata = normalized.get("source_metadata")
                        if not isinstance(source_metadata, dict):
                            source_metadata = {}
                        normalized["source_metadata"] = source_metadata
                        manual_fields = {
                            str(field) for field in (normalized.get("manual_fields") or [])
                            if isinstance(field, str)
                        }
                        if normalized.get("cover_path") and not source_metadata.get("cover_path"):
                            manual_fields.add("cover_path")
                        normalized["manual_fields"] = sorted(manual_fields)
                        normalized.setdefault('my_category', '未分类')
                        normalized.setdefault('added_date', str(datetime.date.today()))
                        self.data_store.append(normalized)
            except Exception as e:
                logger.error(f"Failed to load data: {e}")

    def _save_data(self, immediate=False):
        if immediate or not hasattr(self, "_save_timer"):
            self._flush_save_data()
            return
        self._save_timer.start()

    def _flush_save_data(self):
        try:
            write_asmr_data_atomic(self.data_store, DATA_FILE)
        except Exception as e:
            logger.error(f"Failed to save data: {e}")

    def _refresh_nav(self):
        """刷新左侧分类导航"""
        self.nav_list.setUpdatesEnabled(False)

        # 1. 统计所有项目的分类计数
        cat_counts = {}
        for item in self.data_store:
            c = item.get('my_category', '未分类')
            if not c: c = '未分类'
            cat_counts[c] = cat_counts.get(c, 0) + 1

        # 2. 构建一个有序且唯一的分类列表
        ordered_cats = []
        seen_cats = set()

        # 先添加系统和预设的用户分类
        for cat in self.system_categories + self.user_categories:
            if cat not in seen_cats:
                ordered_cats.append(cat)
                seen_cats.add(cat)

        # 添加数据中存在但不在预设列表里的动态分类，并排序
        dynamic_cats = []
        for cat in cat_counts.keys():
            if cat not in seen_cats:
                dynamic_cats.append(cat)

        ordered_cats.extend(sorted(dynamic_cats))

        desired = []
        for cat in ordered_cats:
            count = 0
            if cat == "全部项目":
                count = len(self.data_store)
            else:
                count = cat_counts.get(cat, 0)

            # 只显示有项目的分类，或系统/默认分类
            if count == 0 and cat not in self.system_categories and cat not in self.user_categories:
                continue

            desired.append((cat, f"{cat} ({count})"))

        desired_cats = [cat for cat, _ in desired]
        target_item = None
        for target_row, (cat, label_text) in enumerate(desired):
            item = self._nav_item_cache.get(cat)
            if item is None:
                item = QListWidgetItem(label_text)
                self._nav_item_cache[cat] = item
            elif item.text() != label_text:
                item.setText(label_text)

            item.setData(Qt.ItemDataRole.UserRole, cat)

            current_row = self.nav_list.row(item)
            if current_row == -1:
                self.nav_list.insertItem(target_row, item)
            elif current_row != target_row:
                moved = self.nav_list.takeItem(current_row)
                self.nav_list.insertItem(target_row, moved)

            if cat == self.current_category_filter:
                target_item = item

        stale_cats = set(self._nav_item_cache.keys()) - set(desired_cats)
        for cat in stale_cats:
            stale_item = self._nav_item_cache.pop(cat, None)
            if stale_item is None:
                continue
            stale_row = self.nav_list.row(stale_item)
            if stale_row != -1:
                self.nav_list.takeItem(stale_row)

        if target_item is not None:
            self.nav_list.setCurrentItem(target_item)

        # 如果当前过滤器对应的分类已经没有项目了，则切换到“全部项目”
        if self.nav_list.currentItem() is None and self.nav_list.count() > 0:
            self.current_category_filter = "全部项目"
            self.nav_list.setCurrentRow(0)
            self._refresh_items()
        self.nav_list.setUpdatesEnabled(True)

    def _on_nav_selected(self, item):
        cat = item.data(Qt.ItemDataRole.UserRole)
        self.current_category_filter = cat
        self._refresh_items()

    def _refresh_items(self):
        """根据当前选中的分类和搜索词刷新中间列表"""
        self.item_list.setUpdatesEnabled(False)
        filter_text = self.search_input.text().lower()
        visible_uuids = []
        all_uuids = set()

        for item_data in self.data_store:
            item_uuid = item_data.get('uuid')
            if not item_uuid:
                continue
            all_uuids.add(item_uuid)
            # 1. 搜索过滤
            title = item_data.get('title', '').lower()
            rj = item_data.get('rj_code', '').lower()
            cv = item_data.get('cv', '').lower()
            circle = item_data.get('circle', '').lower()

            if filter_text and (
                    filter_text not in title and filter_text not in rj and filter_text not in cv and filter_text not in circle):
                continue

            # 2. 分类过滤
            item_cat = item_data.get('my_category', '未分类')
            if not item_cat: item_cat = '未分类'

            should_show = False
            if self.current_category_filter == "全部项目":
                should_show = True
            elif self.current_category_filter == item_cat:
                should_show = True

            if should_show:
                visible_uuids.append(item_uuid)
                list_item = self._item_list_item_cache.get(item_uuid)
                if list_item is None:
                    list_item = QListWidgetItem()
                    list_item.setSizeHint(QSize(0, 80))  # 固定高度
                    list_item.setData(Qt.ItemDataRole.UserRole, item_uuid)
                    self._item_list_item_cache[item_uuid] = list_item
                else:
                    list_item.setData(Qt.ItemDataRole.UserRole, item_uuid)

                widget = self._ensure_item_widget(item_uuid, item_data)

                target_row = len(visible_uuids) - 1
                current_row = self.item_list.row(list_item)
                if current_row == -1:
                    self.item_list.insertItem(target_row, list_item)
                    self.item_list.setItemWidget(list_item, widget)
                elif current_row != target_row:
                    moved = self.item_list.takeItem(current_row)
                    self.item_list.insertItem(target_row, moved)
                    self.item_list.setItemWidget(moved, widget)
                else:
                    self.item_list.setItemWidget(list_item, widget)

        visible_set = set(visible_uuids)
        for row in range(self.item_list.count() - 1, -1, -1):
            list_item = self.item_list.item(row)
            if not list_item:
                continue
            item_uuid = list_item.data(Qt.ItemDataRole.UserRole)
            if item_uuid not in visible_set:
                self.item_list.takeItem(row)

        stale_all = set(self._item_list_item_cache.keys()) - all_uuids
        for item_uuid in stale_all:
            self._item_list_item_cache.pop(item_uuid, None)
            self._item_widget_cache.pop(item_uuid, None)
            self._item_widget_signatures.pop(item_uuid, None)

        self.item_list.setUpdatesEnabled(True)

    def _item_widget_signature(self, data):
        return (
            data.get('title', ''),
            data.get('rj_code', ''),
            data.get('circle', ''),
            data.get('cover_path', '')
        )

    def _ensure_item_widget(self, item_uuid, data):
        signature = self._item_widget_signature(data)
        if self._item_widget_signatures.get(item_uuid) != signature or item_uuid not in self._item_widget_cache:
            self._item_widget_cache[item_uuid] = ASMRItemWidget(data)
            self._item_widget_signatures[item_uuid] = signature
        return self._item_widget_cache[item_uuid]

    def _filter_list(self):
        if hasattr(self, "_filter_timer"):
            self._filter_timer.start()
        else:
            self._refresh_items()

    def _on_item_selected(self, item):
        # QListWidget的itemClicked信号只发送一个参数: item
        if not item: return # 安全检查
        uuid = item.data(Qt.ItemDataRole.UserRole)
        if not uuid: return

        data = next((x for x in self.data_store if x.get('uuid') == uuid), None)
        if data:
            self._display_detail(data)

    def _display_detail(self, data):
        self.current_item_uuid = data.get('uuid')
        self.detail_panel.setVisible(True)

        self.edit_title.setText(data.get('title', ''))
        self.edit_rj.setText(data.get('rj_code', ''))
        self.edit_circle.setText(data.get('circle', ''))
        self.edit_cv.setText(data.get('cv', ''))
        self.edit_tags.setText(", ".join(data.get('tags', [])))
        self.path_lbl.setText(data.get('path', ''))

        # Populate Category Combo
        current_cat = data.get('my_category', '未分类')
        if not current_cat: current_cat = '未分类'

        # 获取所有可用分类
        all_cats = set(self.user_categories)
        all_cats.add("未分类")
        for item in self.data_store:
            c = item.get('my_category')
            if c: all_cats.add(c)

        self.edit_category.blockSignals(True)
        self.edit_category.clear()
        self.edit_category.addItems(sorted(list(all_cats)))
        self.edit_category.setCurrentText(current_cat)
        self.edit_category.blockSignals(False)

        self._update_metadata_display(data)

        # Update Open Button Text based on type
        path = data.get('path', '')
        if os.path.isfile(path):
             self.open_btn.setText("打开文件")
        else:
             self.open_btn.setText("打开文件夹")

        cover_path = data.get('cover_path', '')
        self.current_detail_cover_path = cover_path # Store for viewer

        if cover_path and os.path.exists(cover_path):
            pix = QPixmap(cover_path)
            if not pix.isNull():
                self.detail_cover.setPixmap(pix.scaled(
                    self.detail_cover.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation
                ))
            else:
                self.detail_cover.setText("Invalid Image")
        else:
            set_no_cover_label(self.detail_cover)

    def _update_metadata_display(self, data):
        circle = str(data.get('circle') or "")
        self.lbl_circle_badge.setText(f"社团: {circle}" if circle else "社团: -")
        self.lbl_circle_badge.setToolTip(circle)

        series = str(data.get('series') or "")
        self.lbl_series_badge.setText(f"系列: {series}" if series else "系列: -")
        self.lbl_series_badge.setToolTip(series)

        cv = str(data.get('cv') or "")
        cv_display = cv[:25] + "..." if len(cv) > 25 else cv
        self.lbl_cv_badge.setText(f"声优: {cv_display}" if cv else "声优: -")
        self.lbl_cv_badge.setToolTip(cv)

        age_rating = str(data.get('age_rating') or "")
        self.lbl_age_badge.setText(
            f"年龄指定: {age_rating}" if age_rating else "年龄指定: -"
        )

        languages = str(data.get('languages') or "")
        lang_display = languages[:20] + "..." if len(languages) > 20 else languages
        self.lbl_lang_badge.setText(f"语言: {lang_display}" if languages else "语言: -")
        self.lbl_lang_badge.setToolTip(languages)

        release_date = str(data.get("release_date") or "")
        self.lbl_release_badge.setText(
            f"发售日: {release_date}" if release_date else "发售日: -"
        )

        price = data.get("price")
        official_price = data.get("official_price")
        if price is not None:
            price_text = f"¥{price}"
            if official_price is not None and official_price != price:
                price_text += f" / 原价 ¥{official_price}"
        else:
            price_text = "-"
        self.lbl_price_badge.setText(f"价格: {price_text}")

        file_size = str(data.get("file_size_display") or "")
        if not file_size and data.get("file_size_bytes"):
            file_size = f"{int(data['file_size_bytes']) / (1024 * 1024):.1f}MB"
        self.lbl_size_badge.setText(f"容量: {file_size or '-'}")

        rating = data.get("rating")
        rating_count = data.get("rating_count")
        rating_text = str(rating) if rating is not None else "-"
        if rating is not None and rating_count is not None:
            rating_text += f"（{rating_count}人）"
        self.lbl_rating_badge.setText(f"评分: {rating_text}")

        source = str(data.get("source") or "")
        self.lbl_source_badge.setText(f"来源: {source or '-'}")
        self.lbl_source_badge.setToolTip(str(data.get("source_url") or ""))

        description = str(data.get("description") or "")
        description_display = description[:220] + "..." if len(description) > 220 else description
        self.lbl_description.setText(
            f"简介: {description_display}" if description_display else "简介: -"
        )
        self.lbl_description.setToolTip(description)

        while self.tags_layout.count():
            child = self.tags_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        tag_badge_style = """
            QLabel {
                background-color: #f3e5f5;
                border: 1px solid #ce93d8;
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 11px;
                color: #555;
            }
        """
        for tag_text in data.get('tags', []) or []:
            tag_label = QLabel(str(tag_text))
            tag_label.setStyleSheet(tag_badge_style)
            tag_label.setToolTip(str(tag_text))
            self.tags_layout.addWidget(tag_label)

    def _show_full_cover(self):
        if hasattr(self, 'current_detail_cover_path') and self.current_detail_cover_path and os.path.exists(self.current_detail_cover_path):
             dialog = ImageViewerDialog(self.current_detail_cover_path, self)
             dialog.exec()

    def _add_item_dialog(self):
        last_path = StateManager().get_last_path("asmr_add")
        path = QFileDialog.getExistingDirectory(self, "选择ASMR文件夹", last_path)
        if path:
            path = os.path.normpath(path)
            StateManager().set_last_path("asmr_add", path)
            path_key = normalized_path_key(path)
            if any(
                normalized_path_key(item.get("path", "")) == path_key
                for item in self.data_store
            ):
                QMessageBox.information(self, "提示", "该路径已经在 ASMR 列表中")
                return
            folder_name = os.path.basename(path)
            info = self._parse_filename_info(folder_name)

            new_item = {
                'uuid': str(uuid.uuid4()),
                'title': folder_name,
                'path': path,
                'rj_code': info.get("rj_code", ""),
                'circle': info.get("circle", ""),
                'added_date': str(datetime.date.today())
            }

            # Attempt to find local cover
            local_cover = self._find_local_cover(path)
            if local_cover:
                new_item['cover_path'] = local_cover
                new_item['manual_fields'] = ['cover_path']

            self.data_store.append(new_item)
            self._save_data()
            self._refresh_nav()    # 刷新左侧分类计数
            self._refresh_items()  # 刷新中间列表

    def _parse_filename_info(self, filename):
        return parse_filename_info(filename)

    def _find_local_cover(self, path, extract_media=True):
        return find_or_generate_cover(path, extract_media=extract_media)

    def _generate_video_thumbnail(self, video_path, save_path):
        return generate_video_thumbnail(video_path, save_path)

    def _extract_audio_cover(self, audio_path, save_path):
        return extract_audio_cover(audio_path, save_path)

    def _scan_folder_dialog(self):
        last_path = StateManager().get_last_path("asmr_scan")
        root_path = QFileDialog.getExistingDirectory(self, "选择包含多个ASMR的根目录", last_path)
        if not root_path:
            return

        StateManager().set_last_path("asmr_scan", root_path)
        recursive_choice = QMessageBox.question(
            self,
            "扫描方式",
            "是否递归扫描子目录？\n\n"
            "“是”：递归查找名称含 RJ号的文件夹及媒体文件。\n"
            "“否”：仅扫描根目录下一层。",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
        )
        if recursive_choice == QMessageBox.StandardButton.Cancel:
            return
        recursive = recursive_choice == QMessageBox.StandardButton.Yes
        existing_path_keys = {normalized_path_key(item.get('path', '')) for item in self.data_store}
        self.scan_worker = self._track_background_worker(
            ScanFolderWorker(root_path, existing_path_keys, recursive=recursive)
        )
        self.scan_worker.scan_finished.connect(self._on_scan_folder_finished)
        self.scan_worker.error.connect(lambda e: QMessageBox.critical(self, "Error", e))
        self.scan_worker.start()

    def _on_scan_folder_finished(self, entries):
        existing_path_keys = {normalized_path_key(item.get('path', '')) for item in self.data_store}
        new_entries = []
        for entry in entries:
            path_key = normalized_path_key(entry.get('path', ''))
            if not path_key or path_key in existing_path_keys:
                continue
            existing_path_keys.add(path_key)
            new_entries.append(entry)

        if new_entries:
            self.data_store.extend(new_entries)
            self._save_data()
            self._refresh_nav()    # 刷新左侧分类计数
            self._refresh_items()  # 刷新中间列表
            QMessageBox.information(self, "扫描完成", f"已添加 {len(new_entries)} 个新项目")
        else:
            QMessageBox.information(self, "扫描完成", "未发现新项目")

    def _fetch_metadata(self):
        rj_code = normalize_rj_code(self.edit_rj.text())
        if not rj_code:
            QMessageBox.warning(self, "错误", "RJ号格式应为 RJ 加至少 6 位数字")
            return
        if not self.current_item_uuid:
            QMessageBox.warning(self, "错误", "请先选择一个条目")
            return
        if hasattr(self, "fetch_thread") and self.fetch_thread.isRunning():
            QMessageBox.information(self, "提示", "当前抓取任务尚未完成")
            return

        target_uuid = self.current_item_uuid
        self.fetch_thread = self._track_background_worker(DLsiteScraper(rj_code))
        worker = self.fetch_thread
        worker.succeeded.connect(
            lambda data, target=target_uuid: self._on_metadata_fetched(data, target)
        )
        worker.error.connect(
            lambda message, target=target_uuid: self._on_metadata_fetch_error(
                target, message
            )
        )
        worker.finished.connect(
            lambda worker_ref=worker: self._on_fetch_worker_finished(worker_ref)
        )
        self.fetch_btn.setEnabled(False)
        self.cancel_fetch_btn.setEnabled(True)
        self.metadata_status_label.setStyleSheet("color: #1976d2;")
        self.metadata_status_label.setText(f"正在从 DLsite 获取 {rj_code}…")
        self.fetch_thread.start()

    def _on_metadata_fetched(self, data, target_uuid=None):
        target_uuid = target_uuid or self.current_item_uuid
        if not target_uuid:
            return

        updates = build_metadata_updates(data)
        if apply_source_metadata_updates(self.data_store, target_uuid, updates):
            self._save_data()
            self._refresh_items()
            self._refresh_tree_item(target_uuid)

        target_item = next(
            (entry for entry in self.data_store if entry.get("uuid") == target_uuid),
            None,
        )
        manual_fields = set(target_item.get("manual_fields") or []) if target_item else set()
        if data.get('cover_url') and "cover_path" not in manual_fields:
            self._start_cover_download(target_uuid, data['cover_url'], data.get('rj_code', ''))

        if target_uuid != self.current_item_uuid:
            return

        item = next(
            (entry for entry in self.data_store if entry.get("uuid") == target_uuid),
            None,
        )
        if item:
            self._display_detail(item)
        self.metadata_status_label.setStyleSheet("color: #2e7d32;")
        self.metadata_status_label.setText(
            f"{data.get('rj_code', '')} 元数据已更新，来源：{data.get('source', 'DLsite')}"
        )
        QMessageBox.information(self, "成功", "抓取成功并已自动保存")

    def _on_metadata_fetch_error(self, target_uuid, message):
        if target_uuid == self.current_item_uuid:
            item = next(
                (entry for entry in self.data_store if entry.get("uuid") == target_uuid),
                None,
            )
            if item:
                self._display_detail(item)
            self.metadata_status_label.setStyleSheet("color: #c62828;")
            self.metadata_status_label.setText(f"抓取失败：{message}")
        QMessageBox.warning(self, "抓取失败", message)

    def _on_fetch_worker_finished(self, worker):
        if getattr(self, "fetch_thread", None) is worker:
            self.fetch_btn.setEnabled(True)
        self._update_cancel_button()

    def _start_cover_download(self, target_uuid, url, rj_code):
        worker = self._track_background_worker(CoverDownloadWorker(target_uuid, url, rj_code))
        worker.cover_downloaded.connect(self._on_cover_downloaded)
        worker.error.connect(
            lambda e, target=target_uuid: self._on_cover_download_error(target, e)
        )
        worker.finished.connect(self._update_cancel_button)
        worker.start()
        self.cancel_fetch_btn.setEnabled(True)
        self.cover_download_worker = worker

    def _on_cover_download_error(self, target_uuid, message):
        logger.warning("Cover download failed: %s", message)
        if target_uuid == self.current_item_uuid:
            self.metadata_status_label.setStyleSheet("color: #ef6c00;")
            self.metadata_status_label.setText(f"元数据已保存，但封面下载失败：{message}")

    def _on_cover_downloaded(self, target_uuid, cover_path):
        if apply_source_metadata_updates(
            self.data_store,
            target_uuid,
            {'cover_path': cover_path},
        ):
            self._save_data()
            self._refresh_tree_item(target_uuid)
            if target_uuid == self.current_item_uuid:
                item = next(
                    (
                        entry for entry in self.data_store
                        if entry.get("uuid") == target_uuid
                    ),
                    None,
                )
                effective_cover = item.get("cover_path") if item else cover_path
                self.current_detail_cover_path = effective_cover
                if effective_cover and os.path.exists(effective_cover):
                    self.detail_cover.setPixmap(
                        QPixmap(effective_cover).scaled(
                            self.detail_cover.size(),
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    )
                else:
                    set_no_cover_label(self.detail_cover)

    def _save_current_item(self, silent=False):
        if not self.current_item_uuid:
            return
        raw_rj_code = self.edit_rj.text().strip()
        rj_code = normalize_rj_code(raw_rj_code) if raw_rj_code else ""
        if raw_rj_code and not rj_code:
            QMessageBox.warning(self, "错误", "RJ号格式应为 RJ 加至少 6 位数字")
            return

        for item in self.data_store:
            if item.get('uuid') == self.current_item_uuid:
                update_manual_fields(item, {
                    'title': self.edit_title.text().strip(),
                    'rj_code': rj_code,
                    'circle': self.edit_circle.text().strip(),
                    'cv': self.edit_cv.text().strip(),
                    'tags': [
                        t.strip() for t in self.edit_tags.text().split(',')
                        if t.strip()
                    ],
                })
                item['my_category'] = self.edit_category.currentText().strip()

                pending_cover_path = pop_pending_cover_path(self._pending_cover_paths_by_uuid, self.current_item_uuid)
                if pending_cover_path:
                    update_manual_fields(item, {'cover_path': pending_cover_path})
                    self.current_detail_cover_path = pending_cover_path

                break

        self._save_data()
        self._refresh_nav() # 刷新数量
        self._refresh_items() # 刷新列表（如果当前分类不再匹配，项目会从列表消失）
        if not silent:
            QMessageBox.information(self, "保存", "修改已保存")


    def _open_item_path(self):
        path = self.path_lbl.text()
        if os.path.exists(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        else:
             QMessageBox.warning(self, "错误", "路径不存在")

    def _delete_current_item(self):
        # Kept for compatibility if called internally, but UI now uses _delete_selected_items
        self._delete_selected_items()

    def _delete_selected_items(self):
        selected_items = self.item_list.selectedItems()
        if not selected_items:
            return

        uuids_to_delete = set()
        for item in selected_items:
            uuid = item.data(Qt.ItemDataRole.UserRole)
            if uuid:
                uuids_to_delete.add(uuid)

        if not uuids_to_delete: return

        count = len(uuids_to_delete)
        msg = f"确定要删除这 {count} 个条目吗？(不会删除本地文件)"
        confirm = QMessageBox.question(self, "确认删除", msg,
                                       QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)

        if confirm == QMessageBox.StandardButton.Yes:
            self.data_store = [x for x in self.data_store if x.get('uuid') not in uuids_to_delete]
            for uid in uuids_to_delete:
                if uid in self._item_widget_cache:
                    del self._item_widget_cache[uid]
                if uid in self._item_widget_signatures:
                    del self._item_widget_signatures[uid]
                if uid in self._item_list_item_cache:
                    del self._item_list_item_cache[uid]
            self._save_data()
            self._refresh_nav()
            self._refresh_items()
            self.detail_panel.setVisible(False)
            self.current_item_uuid = None

    def _show_context_menu(self, position):
        # 使用 item_list 而不是 tree_widget
        selected_items = self.item_list.selectedItems()
        if not selected_items:
            return

        uuids = []
        for item in selected_items:
            uid = item.data(Qt.ItemDataRole.UserRole)
            if uid:
                uuids.append(uid)

        if not uuids:
            return

        menu = QMenu()

        delete_action = QAction("删除选中项目", self)
        delete_action.triggered.connect(self._delete_selected_items)
        menu.addAction(delete_action)

        cat_menu = menu.addMenu("移动到分类")

        # Collect all categories
        all_cats = set(self.user_categories)
        all_cats.add("未分类")
        for item in self.data_store:
            c = item.get('my_category')
            if c: all_cats.add(c)

        for cat in sorted(list(all_cats)):
            action = QAction(cat, self)
            action.triggered.connect(lambda checked, c=cat: self._batch_set_category(uuids, c))
            cat_menu.addAction(action)

        # 允许创建新分类
        new_cat_action = QAction("新建分类并移动...", self)
        new_cat_action.triggered.connect(lambda: self._batch_set_new_category(uuids))
        cat_menu.addAction(new_cat_action)

        menu.addSeparator()

        if len(uuids) == 1:
            # Single item actions
            fetch_action = QAction("抓取信息 (DLsite)", self)
            fetch_action.triggered.connect(self._fetch_metadata_context)
            menu.addAction(fetch_action)
        else:
            batch_fetch_action = QAction(f"批量抓取信息 ({len(uuids)}个)", self)
            batch_fetch_action.triggered.connect(lambda: self._batch_fetch_metadata(uuids))
            menu.addAction(batch_fetch_action)

        menu.exec(self.item_list.viewport().mapToGlobal(position))

    def _batch_set_new_category(self, uuids):
        text, ok = QInputDialog.getText(self, "新建分类", "请输入新分类名称:")
        if ok and text:
            self._batch_set_category(uuids, text.strip())

    def _batch_set_category(self, uuids, category):
        count = 0
        for item in self.data_store:
            if item.get('uuid') in uuids:
                item['my_category'] = category
                count += 1

        if count > 0:
            self._save_data()
            self._refresh_nav()
            self._refresh_items()
            # If detail panel is showing one of these items, update it
            if self.current_item_uuid in uuids:
                self.edit_category.setCurrentText(category)
    def _fetch_metadata_context(self):
        # Trigger fetch for the currently selected single item (which is also displayed in detail panel)
        # Check if detail panel is showing the right item
        if self.current_item_uuid:
             self._fetch_metadata()

    def _batch_fetch_metadata(self, uuids):
        confirm = QMessageBox.question(
            self,
            "批量抓取",
            f"确定要为 {len(uuids)} 个项目抓取信息吗？\n"
            "任务会串行执行，并在请求之间等待 10 秒以降低站点压力。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        self._batch_failures = {}
        self.batch_worker = self._track_background_worker(BatchFetchWorker(self.data_store, uuids))
        self.batch_worker.item_updated.connect(self._on_batch_item_updated)
        self.batch_worker.item_failed.connect(self._on_batch_item_failed)
        self.batch_worker.progress_updated.connect(self._on_batch_progress)
        self.batch_worker.completed.connect(self._on_batch_fetch_finished)
        self.batch_worker.finished.connect(self._update_cancel_button)
        self.metadata_status_label.setStyleSheet("color: #1976d2;")
        self.metadata_status_label.setText("批量抓取准备中…")
        self.cancel_fetch_btn.setEnabled(True)
        self.batch_worker.start()

    def _on_batch_item_updated(self, uuid, updates):
        if apply_source_metadata_updates(self.data_store, uuid, updates):
            self._refresh_tree_item(uuid)
            if self.current_item_uuid == uuid:
                data = next((x for x in self.data_store if x.get('uuid') == uuid), None)
                if data:
                    self._display_detail(data)

    def _on_batch_item_failed(self, target_uuid, message):
        self._batch_failures[target_uuid] = message

    def _on_batch_progress(self, processed, total, success, failed, skipped):
        self.metadata_status_label.setStyleSheet("color: #1976d2;")
        self.metadata_status_label.setText(
            f"批量抓取 {processed}/{total}：成功 {success}，失败 {failed}，跳过 {skipped}"
        )

    def _on_batch_fetch_finished(self, summary):
        self._save_data()
        success = summary.get("success", 0)
        failed = summary.get("failed", 0)
        skipped = summary.get("skipped", 0)
        cancelled = summary.get("cancelled", False)
        status = "已取消" if cancelled else "已完成"
        message = f"批量抓取{status}：成功 {success}，失败 {failed}，跳过 {skipped}"
        self.metadata_status_label.setStyleSheet(
            "color: #ef6c00;" if failed or cancelled else "color: #2e7d32;"
        )
        self.metadata_status_label.setText(message)
        if self._batch_failures:
            first_errors = list(self._batch_failures.values())[:3]
            message += "\n\n部分错误：\n" + "\n".join(first_errors)
        QMessageBox.information(self, "批量抓取", message)

    def _refresh_tree_item(self, uuid):
        item = self._item_list_item_cache.get(uuid)
        if not item:
            return
        data = next((x for x in self.data_store if x.get('uuid') == uuid), None)
        if data:
            # 强制重建对应条目组件
            self._item_widget_signatures.pop(uuid, None)
            widget = self._ensure_item_widget(uuid, data)
            self.item_list.setItemWidget(item, widget)
