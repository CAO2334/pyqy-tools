import asyncio
import os
import json
import subprocess
import logging
import platform
import requests
import hashlib
import time
import threading
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                             QTreeWidget, QTreeWidgetItem, QHeaderView,
                             QFileDialog, QMessageBox, QLabel, QAbstractItemView,
                             QMenu, QLineEdit, QInputDialog, QDialog, QComboBox,
                             QFormLayout, QDialogButtonBox, QSplitter,
                             QTextBrowser, QScrollArea, QTabWidget, QListWidget, QListWidgetItem, QGridLayout, QGroupBox, QStyledItemDelegate, QFrame, QSizePolicy)
from PyQt6.QtWidgets import QTableWidget, QTableWidgetItem
from PyQt6.QtGui import QAction, QIcon, QPixmap, QImage, QPainter
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize
from .config_manager import CACHE_DIR, StateManager, ANIPIC_CACHE_DIR, ANITABI_CACHE_DIR, CALENDAR_CACHE_DIR
from .shell_gateway import ShellGateway

# 配置日志
logging.basicConfig(level=logging.DEBUG,
                   format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("AnimeManager")

BANGUMI_ACCESS_TOKEN_ENV = "BANGUMI_ACCESS_TOKEN"
BANGUMI_ACCESS_TOKEN_STATE_KEY = "bangumi_access_token"
ANIME_METADATA_OFFLINE_STATE_KEY = "anime_metadata_offline"
CALENDAR_CACHE_TTL_SECONDS = 24 * 60 * 60
MAX_CHARACTER_IMAGE_LOADERS = 8


def get_bangumi_access_token():
    token = os.environ.get(BANGUMI_ACCESS_TOKEN_ENV, "").strip()
    if token:
        return token
    try:
        return str(StateManager()._state.get(BANGUMI_ACCESS_TOKEN_STATE_KEY, "")).strip()
    except Exception:
        return ""


def build_bangumi_headers(access_token=None):
    token = get_bangumi_access_token() if access_token is None else str(access_token).strip()
    headers = {
        'User-Agent': os.environ.get(
            "BANGUMI_USER_AGENT",
            "PotatoToolbox-AnimeManager/2.0 (Windows desktop metadata client)",
        ).strip(),
        'Content-Type': 'application/json',
        'Accept': 'application/json'
    }
    if token:
        headers['Authorization'] = f'Bearer {token}'
    return headers


def build_image_request_headers():
    return {
        'User-Agent': os.environ.get(
            "BANGUMI_USER_AGENT",
            "PotatoToolbox-AnimeManager/2.0 (Windows desktop metadata client)",
        ).strip(),
        'Accept': 'image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8'
    }


def log_optional_fetch_failure(endpoint, error):
    logger.warning(f"Optional Bangumi request failed for {endpoint}: {error}")


def replace_data_file_atomically(temp_file, data_file):
    os.replace(temp_file, data_file)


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


def should_apply_calendar_image_update(current_generation, job_generation, item):
    return item is not None and current_generation == job_generation


def should_apply_character_image_update(current_generation, job_generation, card):
    return card is not None and current_generation == job_generation


def stop_thread_safely(thread, wait_ms=0):
    if not isinstance(thread, QThread):
        return
    try:
        if thread.isRunning():
            cancel = getattr(thread, "cancel", None)
            if callable(cancel):
                cancel()
            else:
                thread.requestInterruption()
            thread.quit()
            # Never block the GUI thread here.  The owner keeps a reference
            # until QThread.finished and can poll its state asynchronously.
    except Exception:
        pass


def discover_mother_folder_entries(dir_path, existing_paths):
    entries = []
    with os.scandir(dir_path) as it:
        for entry in it:
            if not entry.is_dir():
                continue
            full_path = entry.path.replace('\\', '/')
            norm_path = os.path.normpath(full_path).lower()
            if norm_path in existing_paths:
                continue
            entries.append({
                'name': entry.name,
                'path': full_path,
                'count': 0,
                'group': DEFAULT_GROUP,
                'media_kind': 'auto',
                'source_refs': {},
            })
    return entries


def clean_anime_name(raw_name):
    """
    智能清洗动漫名称，提取核心关键词用于搜索
    """
    import re
    if not raw_name: return ""

    # Remove file extension if present and looks like one (short)
    if '.' in raw_name and len(raw_name.split('.')[-1]) <= 4:
        base_name = raw_name.rsplit('.', 1)[0]
    else:
        base_name = raw_name

    junk_regex = r'(1080[pP]|720[pP]|2160[pP]|4[kK]|BDRip|BluRay|WebRip|DVD|HDTV|TVRip|HEVC|AVC|x264|x265|H\.264|H\.265|10bit|8bit|Hi10P|AAC|FLAC|AC3|DTS|MKV|MP4|AVI|ASS|SRT|CHS|JPN|ENG|BIG5|GB|Multi-Subs?|Weibo|Fin|End)'
    content_regex = r'(正片|特典|映像|OAD|OVA|SP|NCED|NCOP|Vol\.|Ep\d+|Season\s*\d+|S\d+|本篇|Extra)'

    brackets_content = re.findall(r'\[(.*?)\]|\((.*?)\)', base_name)
    bracket_chunks = [g[0] or g[1] for g in brackets_content if g[0] or g[1]]

    text_outside = re.sub(r'\[.*?\]|\(.*?\)', '', base_name).strip()
    text_outside_clean = re.sub(r'[_\s.]', ' ', text_outside).strip()

    final_query = ""

    # Strategy 1: Use text outside brackets if it looks valid
    # Must be at least 2 chars, not just digits, not just junk
    if len(text_outside_clean) >= 2 and not re.match(r'^\d+$', text_outside_clean):
        if not re.fullmatch(junk_regex, text_outside_clean, re.IGNORECASE):
            final_query = text_outside_clean

    # Strategy 2: If no text outside (or it was invalid), pick the best chunk from brackets
    if not final_query and bracket_chunks:
        best_score = -9999
        best_chunk = ""
        for i, chunk in enumerate(bracket_chunks):
            score = 0
            t = chunk.lower()

            # Penalties
            if re.search(junk_regex, t, re.IGNORECASE): score -= 100
            if re.search(content_regex, t, re.IGNORECASE): score -= 50
            if re.match(r'^\d{4}\.?\d{2}\.?\d{2}$', t): score -= 50 # Date

            # First chunk bias
            if i == 0:
                if not re.search(r'[\u4e00-\u9fff]', t):
                    score -= 20
                else:
                    score += 10

            # Bonuses
            if re.search(r'[\u4e00-\u9fff]', t): score += 50 # Has Chinese

            score += len(chunk)

            if score > best_score:
                best_score = score
                best_chunk = chunk

        final_query = best_chunk

    # Fallback to base name
    if not final_query: final_query = base_name.strip()

    # Final cleanup of the result
    final_query = re.sub(r'\b' + junk_regex + r'\b', '', final_query, flags=re.IGNORECASE).strip()
    final_query = re.sub(r'\s+', ' ', final_query).strip()

    return final_query


def game_character_to_anime_dict(character):
    if hasattr(character, "to_dict"):
        data = character.to_dict()
    elif isinstance(character, dict):
        data = dict(character)
    else:
        return {}
    return {
        **data,
        "id": data.get("source_id") or data.get("id"),
        "name": data.get("name") or data.get("name_jp") or "未知角色",
        "image": data.get("image_url") or data.get("image") or "",
        "relation": data.get("role") or data.get("relation") or "",
        "actors": (
            [{"name": data.get("cv")}]
            if data.get("cv")
            else data.get("actors", [])
        ),
    }


def unified_metadata_to_folder_payload(metadata):
    if not metadata:
        return None
    if isinstance(metadata, dict):
        from .metadata.models import GameMetadata
        metadata = GameMetadata.from_dict(metadata)

    source_refs = {
        str(key).lower(): str(value)
        for key, value in (metadata.source_refs or {}).items()
        if value not in (None, "")
    }
    source_key = str(metadata.source or "").lower()
    if metadata.source_id and source_key:
        source_refs.setdefault(source_key, str(metadata.source_id))

    scores = dict(metadata.scores or {})
    if not scores and metadata.score:
        scores[source_key or "primary"] = {
            "score": metadata.score,
            "scale": 10,
        }

    return {
        "title_cn": metadata.title_cn or metadata.title,
        "title_orig": metadata.title,
        "meta_cover": metadata.cover_url,
        "meta_summary": metadata.summary,
        "meta_score": metadata.score,
        "meta_scores": scores,
        "meta_rank": None,
        "meta_date": metadata.release_date,
        "meta_eps": len(metadata.episodes) if metadata.episodes else None,
        "meta_developer": metadata.developer,
        "meta_platforms": list(metadata.platforms or []),
        "meta_languages": list(metadata.languages or []),
        "meta_aliases": list(metadata.aliases or []),
        "meta_tags": list(metadata.tags or []),
        "meta_characters": [
            game_character_to_anime_dict(character)
            for character in metadata.characters or []
        ],
        "meta_staff": list(metadata.staff or []),
        "meta_episodes": list(metadata.episodes or []),
        "meta_relations": list(metadata.relations or []),
        "source_refs": source_refs,
        "primary_source": metadata.source,
        "media_kind": metadata.media_kind,
        "external_urls": list(metadata.external_urls or []),
        "field_sources": dict(metadata.field_sources or {}),
        "metadata_version": int(metadata.schema_version or 2),
        "bgm_id": source_refs.get("bangumi"),
    }


def migrate_anime_folder_record(item):
    """Normalize one legacy anime_manager.json row without touching the input."""
    if not isinstance(item, dict) or "name" not in item or "path" not in item:
        return None
    migrated = dict(item)
    migrated.setdefault("group", DEFAULT_GROUP)
    migrated.setdefault("count", 0)
    source_refs = {
        str(key).casefold(): str(value)
        for key, value in (migrated.get("source_refs") or {}).items()
        if value not in (None, "")
    }
    if migrated.get("bgm_id"):
        source_refs.setdefault("bangumi", str(migrated["bgm_id"]))
    migrated["source_refs"] = source_refs
    migrated.setdefault("media_kind", "anime")
    migrated.setdefault(
        "primary_source",
        "Bangumi" if source_refs.get("bangumi") else "",
    )
    migrated["metadata_version"] = max(
        2,
        int(migrated.get("metadata_version", 0) or 0),
    )
    migrated["bgm_id"] = source_refs.get("bangumi")
    return migrated


def build_linked_metadata_records(folder):
    from .metadata.models import GameMetadata

    source_names = {
        "bangumi": "Bangumi",
        "vndb": "VNDB",
        "ymgal": "Ymgal",
    }
    records = []
    for source_key, source_id in (folder.get("source_refs") or {}).items():
        source_key = str(source_key).casefold()
        if source_key not in source_names or not source_id:
            continue
        records.append(GameMetadata(
            source=source_names[source_key],
            source_id=str(source_id),
            title=folder.get("title_orig") or folder.get("title_cn") or folder.get("name", ""),
            title_cn=folder.get("title_cn"),
            cover_url="",
            developer=folder.get("meta_developer", ""),
            release_date=folder.get("meta_date", ""),
            summary="",
            score=0,
            media_kind=folder.get("media_kind") or "visual_novel",
            source_refs={source_key: str(source_id)},
        ))
    return records


class LibraryMetadataRefreshWorker(QThread):
    item_ready = pyqtSignal(str, object)
    progress_changed = pyqtSignal(int, int, str)
    completed = pyqtSignal(int, int, bool)

    def __init__(self, manager, folders, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.folders = [dict(folder) for folder in folders]
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def run(self):
        from .metadata.http import reset_cancel_event, set_cancel_event

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        cancel_token = set_cancel_event(self._cancel_event)
        updated = 0
        failed = 0
        total = len(self.folders)
        try:
            for index, folder in enumerate(self.folders, 1):
                if self._cancel_event.is_set():
                    break
                title = folder.get("title_cn") or folder.get("name") or "未命名作品"
                self.progress_changed.emit(index - 1, total, f"正在刷新：{title}")
                records = build_linked_metadata_records(folder)
                if not records:
                    failed += 1
                    continue
                try:
                    details = loop.run_until_complete(
                        self.manager.get_details_many(
                            records,
                            folder.get("media_kind") or "visual_novel",
                        )
                    )
                    merged = self.manager.merge_records_with_preferences(
                        details,
                        folder.get("field_sources") or {},
                        folder.get("primary_source"),
                    )
                    payload = unified_metadata_to_folder_payload(merged)
                    if not payload:
                        failed += 1
                        continue
                    self.item_ready.emit(str(folder.get("path") or ""), payload)
                    updated += 1
                except asyncio.CancelledError:
                    break
                except Exception:
                    failed += 1
                self.progress_changed.emit(index, total, f"已处理：{title}")
        finally:
            reset_cancel_event(cancel_token)
            loop.close()
            self.completed.emit(updated, failed, self._cancel_event.is_set())


def get_feature():
    return {
        'name': '动漫管理',
        'icon': 'assets/icons/category_files.png',
        'category': '文件工具',
        'widget': AnimeManagerWidget
    }


class MetadataWorker(QThread):
    finished = pyqtSignal(dict) # Returns full details
    search_results = pyqtSignal(list) # Returns list of subjects
    error = pyqtSignal(str)

    def __init__(self, query, mode='details', filters=None, subject_id=None):
        super().__init__()
        self.query = query
        self.mode = mode # 'details' (legacy/auto) or 'search' or 'fetch_by_id'
        self.filters = filters
        self.subject_id = subject_id
        self.access_token = get_bangumi_access_token()

    def run(self):
        try:
            headers = build_bangumi_headers(self.access_token)

            if self.mode == 'search':
                self.do_search(headers)
            elif self.mode == 'fetch_by_id':
                self.do_fetch_full_details(self.subject_id, headers)
            elif self.mode == 'fetch_character':
                self.do_fetch_character(self.subject_id, headers) # subject_id reused as ID
            elif self.mode == 'fetch_person':
                self.do_fetch_person(self.subject_id, headers) # subject_id reused as ID
            elif self.mode == 'fetch_episode':
                self.do_fetch_episode(self.subject_id, headers) # subject_id reused as episode ID
            elif self.mode == 'fetch_calendar':
                self.do_fetch_calendar(headers)
            else:
                # Legacy mode: Clean name -> Search -> Pick First -> Fetch IDs
                self.do_legacy_auto(headers)

        except Exception as e:
            self.error.emit(str(e))

    def do_search(self, headers):
        url = "https://api.bgm.tv/v0/search/subjects"

        req_filters = self.filters.copy() if self.filters else {"type": [2]}

        # Extract special fields passed via filters dict
        sort_val = "match"
        if '_sort' in req_filters:
            sort_val = req_filters.pop('_sort')

        payload = {
            "keyword": self.query,
            "filter": req_filters,
            "sort": sort_val,
        }

        resp = requests.post(
            url,
            params={"limit": 20, "offset": 0},
            json=payload,
            headers=headers,
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json()
            items = data.get('data', [])
            self.search_results.emit(items)
        else:
            self.error.emit(f"Search API Error: {resp.status_code}")

    def do_fetch_full_details(self, subject_id, headers):
        # 1. Subject Details
        url = f"https://api.bgm.tv/v0/subjects/{subject_id}"
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code != 200:
            self.error.emit(f"Fetch Error: {resp.status_code}")
            return

        item = resp.json()

        # 2. Characters
        chars = []
        try:
            c_resp = requests.get(f"https://api.bgm.tv/v0/subjects/{subject_id}/characters", headers=headers, timeout=5)
            if c_resp.status_code == 200:
                chars = c_resp.json()
            else:
                log_optional_fetch_failure("subject characters", f"HTTP {c_resp.status_code}")
        except Exception as e:
            log_optional_fetch_failure("subject characters", e)

        # 3. Persons (Staff)
        persons = []
        try:
            p_resp = requests.get(f"https://api.bgm.tv/v0/subjects/{subject_id}/persons", headers=headers, timeout=5)
            if p_resp.status_code == 200:
                persons = p_resp.json()
            else:
                log_optional_fetch_failure("subject persons", f"HTTP {p_resp.status_code}")
        except Exception as e:
            log_optional_fetch_failure("subject persons", e)

        # 4. Relations
        relations = []
        try:
            r_resp = requests.get(f"https://api.bgm.tv/v0/subjects/{subject_id}/subjects", headers=headers, timeout=5)
            if r_resp.status_code == 200:
                relations = r_resp.json()
            else:
                log_optional_fetch_failure("subject relations", f"HTTP {r_resp.status_code}")
        except Exception as e:
            log_optional_fetch_failure("subject relations", e)

        # 5. Episodes
        episodes = []
        try:
             # episodes endpoint is /v0/episodes?subject_id=...
            e_resp = requests.get(f"https://api.bgm.tv/v0/episodes", params={'subject_id': subject_id}, headers=headers, timeout=5)
            if e_resp.status_code == 200:
                ep_data = e_resp.json()
                episodes = ep_data.get('data', [])
            else:
                log_optional_fetch_failure("subject episodes", f"HTTP {e_resp.status_code}")
        except Exception as e:
            log_optional_fetch_failure("subject episodes", e)

        # Process and emit
        result = self.process_full_data(item, chars, persons, relations, episodes)
        self.finished.emit(result)

    def do_fetch_character(self, char_id, headers):
        try:
            # 1. Details
            resp = requests.get(f"https://api.bgm.tv/v0/characters/{char_id}", headers=headers, timeout=10)
            if resp.status_code != 200:
                self.error.emit(f"Fetch Error: {resp.status_code}")
                return
            details = resp.json()

            # 2. Related Subjects
            subjects = []
            try:
                s_resp = requests.get(f"https://api.bgm.tv/v0/characters/{char_id}/subjects", headers=headers, timeout=10)
                if s_resp.status_code == 200:
                    subjects = s_resp.json() # usually 'data' or list? v0 usually raw list for relations or inside data?
                    # v0.yaml: check response. Usually it is directly the schema or {data: ...}
                    # Checking v0.yaml for characters/{id}/subjects response...
                    # It usually returns array of v0_related_subject
                else:
                    log_optional_fetch_failure("character subjects", f"HTTP {s_resp.status_code}")
            except Exception as e:
                log_optional_fetch_failure("character subjects", e)

            # 3. Related Persons
            persons = []
            try:
                p_resp = requests.get(f"https://api.bgm.tv/v0/characters/{char_id}/persons", headers=headers, timeout=10)
                if p_resp.status_code == 200:
                    persons = p_resp.json()
                else:
                    log_optional_fetch_failure("character persons", f"HTTP {p_resp.status_code}")
            except Exception as e:
                log_optional_fetch_failure("character persons", e)

            result = {
                'type': 'character_details',
                'details': details,
                'subjects': subjects,
                'persons': persons
            }
            self.finished.emit(result)
        except Exception as e:
            self.error.emit(str(e))

    def do_fetch_person(self, person_id, headers):
        try:
            # 1. Details
            resp = requests.get(f"https://api.bgm.tv/v0/persons/{person_id}", headers=headers, timeout=10)
            if resp.status_code != 200:
                self.error.emit(f"Fetch Error: {resp.status_code}")
                return
            details = resp.json()

            # 2. Related Subjects
            subjects = []
            try:
                s_resp = requests.get(f"https://api.bgm.tv/v0/persons/{person_id}/subjects", headers=headers, timeout=10)
                if s_resp.status_code == 200:
                    subjects = s_resp.json()
                else:
                    log_optional_fetch_failure("person subjects", f"HTTP {s_resp.status_code}")
            except Exception as e:
                log_optional_fetch_failure("person subjects", e)

            # 3. Voiced Characters
            characters = []
            try:
                c_resp = requests.get(f"https://api.bgm.tv/v0/persons/{person_id}/characters", headers=headers, timeout=10)
                if c_resp.status_code == 200:
                    characters = c_resp.json()
                else:
                    log_optional_fetch_failure("person characters", f"HTTP {c_resp.status_code}")
            except Exception as e:
                log_optional_fetch_failure("person characters", e)

            result = {
                'type': 'person_details',
                'details': details,
                'subjects': subjects,
                'characters': characters
            }
            self.finished.emit(result)
        except Exception as e:
            self.error.emit(str(e))

    def do_fetch_episode(self, ep_id, headers):
        try:
            url = f"https://api.bgm.tv/v0/episodes/{ep_id}"
            resp = requests.get(url, headers=headers, timeout=10)
            if resp.status_code != 200:
                self.error.emit(f"Fetch Error: {resp.status_code}")
                return
            details = resp.json()

            result = {
                'type': 'episode_details',
                'details': details
            }
            self.finished.emit(result)
        except Exception as e:
            self.error.emit(str(e))

    def do_fetch_calendar(self, headers):
        cache_file = os.path.join(CALENDAR_CACHE_DIR, 'calendar_data.json')

        # 1. 检查缓存是否存在且未过期
        if os.path.exists(cache_file):
            try:
                mtime = os.path.getmtime(cache_file)
                if time.time() - mtime < CALENDAR_CACHE_TTL_SECONDS:
                    logger.debug("Calendar cache hit, loading from file.")
                    with open(cache_file, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    result = {'type': 'calendar_data', 'data': data}
                    self.finished.emit(result)
                    return  # 缓存有效，任务结束
            except Exception as e:
                logger.warning(f"Failed to load calendar cache, refetching. Error: {e}")

        # 2. 缓存未命中或已过期，从网络获取
        try:
            logger.debug("Calendar cache miss or stale, fetching from network.")
            url = "https://api.bgm.tv/calendar"
            resp = requests.get(url, headers=headers, timeout=10)
            if resp.status_code != 200:
                self.error.emit(f"Fetch Error: {resp.status_code}")
                return

            data = resp.json()

            # 3. 保存到缓存文件
            with open(cache_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False)

            logger.debug("Calendar data fetched and cached.")

            result = {
                'type': 'calendar_data',
                'data': data
            }
            self.finished.emit(result)
        except Exception as e:
            self.error.emit(str(e))

    def do_legacy_auto(self, headers):
        # ...existing code... (Basically what run() did before: Search -> Pick 1st -> Process)
        # We can implement it by calling search (limit 1) then fetch_details
        final_query = clean_anime_name(self.query)
        if not final_query:
            self.error.emit("无法提取有效关键词")
            return
        logger.info(f"Searching: {final_query}")

        url = "https://api.bgm.tv/v0/search/subjects"
        payload = {
            "keyword": final_query,
            "filter": {"type": [2]},
            "limit": 1
        }
        resp = requests.post(url, json=payload, headers=headers, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            if data.get('data'):
                self.do_fetch_full_details(data['data'][0]['id'], headers)
            else:
                 self.error.emit(f"未找到相关结果: {final_query}")
        else:
             self.error.emit(f"API Error: {resp.status_code}")

    def process_full_data(self, item, chars, persons, relations, episodes):
        # Extract fields
        subject_id = item.get('id')
        cover_url = ""
        if 'images' in item and item['images']:
            cover_url = item['images'].get('large', item['images'].get('common', ''))

        tags = []
        if 'tags' in item and isinstance(item['tags'], list):
            sorted_tags = sorted(item['tags'], key=lambda x: x.get('count', 0), reverse=True)
            tags = [t.get('name') for t in sorted_tags[:10]]

        # Process staff (persons)
        # Limit to reasonable number
        meta_staff = []
        for p in persons[:10]:
            p_img = ""
            if 'images' in p and p['images']:
                p_img = p['images'].get('grid', p['images'].get('small', ''))
            meta_staff.append({
                'name': p.get('name', ''),
                'relation': p.get('relation', ''),
                'image': p_img,
                'id': p.get('id')
            })

        # Process characters
        # Fetching details for each character is too heavy for the main fetch.
        # We store basics here.
        meta_chars = []
        for c in chars: # Keep all, UI can scroll
            c_img = ""
            if 'images' in c and c['images']:
                c_img = c['images'].get('grid', c['images'].get('small', ''))
            meta_chars.append({
                'name': c.get('name', ''),
                'relation': c.get('relation', ''),
                'image': c_img,
                'id': c.get('id'),
                'type': c.get('type') # 1=char, 2=mech, etc.
            })

        # Process Relations
        meta_relations = []
        for r in relations:
            sub = r # relation object has id, type, name, name_cn, relation etc or simplified subject?
            # v0 relation response structure: {relation: str, ...subject_fields}
            # Or item: { ... } ? Docs say: array of v0_subject_relation
            # v0_subject_relation: allOf Subject + {relation: str} ? No.
            # v0_subject_relation usually: {id, type, name, name_cn, images, relation}
            r_img = ""
            if 'images' in r and r['images']:
                r_img = r['images'].get('grid', r['images'].get('common', ''))

            meta_relations.append({
                'id': r.get('id'),
                'name': r.get('name_cn') or r.get('name'),
                'relation': r.get('relation', ''),
                'image': r_img
            })

        return {
            'bgm_id': subject_id,
            'title_cn': item.get('name_cn') or item.get('name'),
            'title_orig': item.get('name'),
            'meta_summary': item.get('summary', ''),
            'meta_cover': cover_url,
            'meta_score': item.get('rating', {}).get('score', 0),
            'meta_rank': item.get('rating', {}).get('rank', 0),
            'meta_fetched': True,
            'web_url': f"https://bgm.tv/subject/{subject_id}",
            'meta_tags': tags,
            'meta_date': item.get('date', '未知'),
            'meta_eps': item.get('eps', 0) or item.get('total_episodes', 0),
            'meta_characters': meta_chars,
            'meta_staff': meta_staff,
            'meta_episodes': episodes,
            'meta_relations': meta_relations
        }

class AnitabiWorker(QThread):
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, subject_id):
        super().__init__()
        self.subject_id = subject_id

    def run(self):
        # 1. 定义缓存文件路径
        cache_path = os.path.join(ANITABI_CACHE_DIR, f"{self.subject_id}.json")

        # 2. 检查缓存是否存在
        if os.path.exists(cache_path):
            try:
                with open(cache_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                logger.debug(f"Cache hit for Anitabi data: subject_id={self.subject_id}")
                self.finished.emit(data)
                return # 缓存命中，任务结束
            except Exception as e:
                logger.warning(f"Failed to load Anitabi cache for {self.subject_id}, refetching. Error: {e}")
                # 如果缓存文件损坏，则继续执行后续的网络请求逻辑

        # 3. 缓存未命中或损坏，从网络获取
        try:
            logger.debug(f"Cache miss for Anitabi data, downloading: subject_id={self.subject_id}")
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
            }

            # Fetch Lite Info
            url_lite = f"https://api.anitabi.cn/bangumi/{self.subject_id}/lite"
            resp = requests.get(url_lite, headers=headers, timeout=10)

            data = {} # 初始化 data
            if resp.status_code == 404:
                # API返回404，表示没有数据。我们用一个空字典表示，并缓存这个结果。
                data = {}
            elif resp.status_code == 200:
                data = resp.json()
                # Fetch Detailed Points
                url_detail = f"https://api.anitabi.cn/bangumi/{self.subject_id}/points/detail?haveImage=true"
                try:
                    resp_detail = requests.get(url_detail, headers=headers, timeout=10)
                    if resp_detail.status_code == 200:
                        data['detailedPoints'] = resp_detail.json()
                except Exception:
                    pass # 非关键请求，失败也可继续
            else:
                self.error.emit(f"Anitabi API Error: {resp.status_code}")
                return

            # 4. 保存到缓存文件
            try:
                with open(cache_path, 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                logger.debug(f"Anitabi data cached for subject_id={self.subject_id}")
            except Exception as e:
                logger.error(f"Failed to save Anitabi cache: {e}")

            # 5. 发送结果信号
            self.finished.emit(data)

        except Exception as e:
            self.error.emit(str(e))


class ImageLoader(QThread):
    loaded = pyqtSignal(QImage)  # 信号类型是 QImage

    def __init__(self, url):
        super().__init__()
        self.url = url

    def run(self):
        if not self.url:
            return

        try:
            # 1. 根据 URL 生成一个安全且唯一的文件名 (使用MD5哈希)
            filename = hashlib.md5(self.url.encode('utf-8')).hexdigest()
            # 尝试从URL获取扩展名
            try:
                ext = os.path.splitext(self.url.split('?')[0])[-1]
                if not ext or len(ext) > 5:
                    ext = '.jpg'
            except Exception:
                ext = '.jpg'
            cache_path = os.path.join(ANIPIC_CACHE_DIR, filename + ext)

            # 2. 检查缓存是否存在
            if os.path.exists(cache_path):
                # 【关键修改】这里必须用 QImage，不能用 QPixmap
                image = QImage(cache_path)
                if not image.isNull():
                    # 确认图片有效，发送 QImage
                    logger.debug(f"Cache hit for image: {self.url}")
                    self.loaded.emit(image)
                    return
                else:
                    # 缓存损坏
                    logger.warning(f"Corrupted cache file, deleting: {cache_path}")
                    os.remove(cache_path)

            # 3. 缓存未命中，从网络下载
            logger.debug(f"Cache miss, downloading: {self.url}")
            resp = requests.get(self.url, headers=build_image_request_headers(), timeout=10)
            if resp.status_code == 200:
                # 4. 保存缓存
                with open(cache_path, 'wb') as f:
                    f.write(resp.content)

                # 5. 【关键修改】从数据加载 QImage
                image = QImage()
                image.loadFromData(resp.content)
                if not image.isNull():
                    self.loaded.emit(image)

        except Exception as e:
            logger.error(f"Failed to load image from {self.url}: {e}")
            pass


def calendar_item_image_url(item):
    if not isinstance(item, dict):
        return ""
    images = item.get('images') or {}
    if not isinstance(images, dict):
        return ""
    return (
        images.get('common')
        or images.get('large')
        or images.get('medium')
        or images.get('grid')
        or images.get('small')
        or ""
    )


def iter_calendar_image_jobs(calendar_data):
    for day_data in calendar_data or []:
        if not isinstance(day_data, dict):
            continue
        for item in day_data.get('items', []) or []:
            img_url = calendar_item_image_url(item)
            if img_url:
                yield item, img_url


def iter_character_image_jobs(characters):
    for character in characters or []:
        if not isinstance(character, dict):
            continue
        img_url = character.get('image')
        if img_url:
            yield character, img_url


class FolderCountWorker(QThread):
    finished = pyqtSignal(dict)

    def __init__(self, folders):
        super().__init__()
        # snapshot to avoid mutating UI data structure from worker thread
        self.folders = [dict(f) for f in folders if isinstance(f, dict)]

    def run(self):
        results = {}
        try:
            for folder in self.folders:
                if self.isInterruptionRequested():
                    break
                path = folder.get('path')
                if not path:
                    continue
                count = 0
                if os.path.exists(path):
                    try:
                        for _, _, files in os.walk(path):
                            if self.isInterruptionRequested():
                                break
                            for file in files:
                                if os.path.splitext(file)[1].lower() in VIDEO_EXTENSIONS:
                                    count += 1
                    except Exception:
                        pass
                results[path] = count
        finally:
            self.finished.emit(results)


VIDEO_EXTENSIONS = {'.mp4', '.mkv', '.avi', '.mov', '.flv', '.wmv', '.rmvb', '.m4v', '.webm', '.ts', '.m2ts'}
DEFAULT_GROUP = "未分类"

class CharacterCache:
    _cache = {}
    _file_path = os.path.join(CACHE_DIR, 'character_cache.json')

    @classmethod
    def load(cls):
        if os.path.exists(cls._file_path):
            try:
                with open(cls._file_path, 'r', encoding='utf-8') as f:
                    cls._cache = json.load(f)
            except Exception as e:
                logger.error(f"Failed to load character cache: {e}")

    @classmethod
    def save(cls):
        try:
            with open(cls._file_path, 'w', encoding='utf-8') as f:
                json.dump(cls._cache, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"Failed to save character cache: {e}")

    @classmethod
    def get(cls, cid):
        return cls._cache.get(str(cid))

    @classmethod
    def set(cls, cid, data):
        cls._cache[str(cid)] = data
        cls.save()

class SubjectCache:
    _cache = {}
    _file_path = os.path.join(CACHE_DIR, 'subject_cache.json')

    @classmethod
    def load(cls):
        if os.path.exists(cls._file_path):
            try:
                with open(cls._file_path, 'r', encoding='utf-8') as f:
                    cls._cache = json.load(f)
            except Exception as e:
                logger.error(f"Failed to load subject cache: {e}")

    @classmethod
    def save(cls):
        try:
            with open(cls._file_path, 'w', encoding='utf-8') as f:
                json.dump(cls._cache, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"Failed to save subject cache: {e}")

    @classmethod
    def get(cls, sid):
        return cls._cache.get(str(sid))

    @classmethod
    def set(cls, sid, data):
        cls._cache[str(sid)] = data
        cls.save()

# --- Dialogs & Widgets (Moved Up for better resolution) ---

class DetailDialog(QDialog):
    def __init__(self, parent=None, title="详情"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(850, 600) # Slightly larger default
        self._setup_ui()

    def _setup_ui(self):
        # Improve Dialog UI styling with modern Flat/Card design
        self.setStyleSheet("""
            QDialog {
                background-color: white;
            }
            QLabel {
                color: #333;
                font-family: "Segoe UI", "Microsoft YaHei", sans-serif;
            }
            QTextBrowser {
                background-color: transparent;
                border: none;
                font-family: "Segoe UI", "Microsoft YaHei", sans-serif;
                line-height: 1.6;
                color: #555;
            }
            /* Modern Tab Style */
            QTabWidget::pane {
                border: none;
                background: white;
            }
            QTabWidget::tab-bar {
                alignment: left;
            }
            QTabBar::tab {
                background: transparent;
                border: none;
                border-bottom: 2px solid transparent;
                padding: 10px 16px;
                color: #666;
                font-weight: 500;
                margin: 0;
            }
            QTabBar::tab:hover {
                color: #1976d2;
                background-color: #f5f5f5;
            }
            QTabBar::tab:selected {
                color: #1976d2;
                border-bottom: 2px solid #1976d2;
                font-weight: bold;
            }

            /* Modern List/Grid Item Style inside Tabs */
            QListWidget {
                border: none;
                background-color: white;
                outline: none;
            }
            QListWidget::item {
                background-color: #f8f9fa;
                border: 1px solid #eee;
                border-radius: 6px;
                padding: 8px 10px;
                margin-bottom: 5px; /* Spacing between items if list mode */
                color: #444;
            }
            QListWidget::item:hover {
                background-color: #ffffff;
                border-color: #b3e5fc;
                color: #0277bd;
            }
            QListWidget::item:selected {
                background-color: #e1f5fe;
                border-color: #0288d1;
                color: #0277bd;
            }
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(25, 25, 25, 25)
        layout.setSpacing(25)

        # Left: Image
        self.image_label = QLabel()
        self.image_label.setFixedSize(260, 390)
        self.image_label.setStyleSheet("""
            background-color: #f0f0f0; 
            border: 1px solid #eee; 
            border-radius: 12px;
        """)
        self.image_label.setScaledContents(False)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        left_layout = QVBoxLayout()
        left_layout.addWidget(self.image_label)
        left_layout.addStretch()
        layout.addLayout(left_layout)

        # Right: Info & Tabs
        right_layout = QVBoxLayout()
        right_layout.setSpacing(15)

        # Header Info
        header_widget = QWidget()
        header_layout = QVBoxLayout(header_widget)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(5)

        self.name_cn_label = QLabel("加载中...")
        self.name_cn_label.setStyleSheet("font-size: 26px; font-weight: 700; color: #222;")
        self.name_cn_label.setWordWrap(True)

        self.name_en_label = QLabel("")
        self.name_en_label.setStyleSheet("font-size: 15px; color: #888; font-style: italic; font-family: 'Segoe UI';")
        self.name_en_label.setWordWrap(True)

        header_layout.addWidget(self.name_cn_label)
        header_layout.addWidget(self.name_en_label)
        right_layout.addWidget(header_widget)

        # Summary Area
        self.summary_text = QTextBrowser()
        self.summary_text.setStyleSheet("border: none; background: transparent; selection-background-color: #b3d7ff;")
        self.summary_text.setMaximumHeight(140)
        right_layout.addWidget(self.summary_text)

        # Divider
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        line.setStyleSheet("background-color: #f0f0f0; border: none; max-height: 1px;")
        right_layout.addWidget(line)

        # Tabs for relations
        self.tabs = QTabWidget()
        right_layout.addWidget(self.tabs)

        layout.addLayout(right_layout)

    def set_loading_state(self):
        self.name_cn_label.setText("加载中...")
        self.name_en_label.setText("Fetching...")
        self.summary_text.setHtml("<p style='color: gray;'>从 Bangumi 获取数据中...</p>")
        self.image_label.setText("Loading Image...")
        self.image_label.setPixmap(QPixmap()) # clear previous image
        self.tabs.clear()

    def set_content(self, data):
        try:
            # Type check
            dtype = data.get('type')
            details = data.get('details', {})

            # Set Basic Info
            cn = details.get('name_cn') or details.get('name')
            orig = details.get('name')

            self.name_cn_label.setText(cn or "未知")
            self.name_en_label.setText(orig if cn != orig else "")

            # Summary
            summary = details.get('summary') or details.get('description', '暂无简介')
            if not isinstance(summary, str): summary = str(summary)

            # Infobox Parsing
            infobox = details.get('infobox', [])
            infobox_rows = ""

            if isinstance(infobox, list):
                for info in infobox:
                    if isinstance(info, dict) and 'key' in info and 'value' in info:
                        key = info['key']
                        val = info['value']
                        # Handle list values safely
                        if isinstance(val, list):
                            if not val: # Empty list
                                val = ""
                            elif isinstance(val[0], dict): # List of dicts
                                val = ", ".join([v.get('v','') for v in val if isinstance(v, dict)])
                            else: # List of strings/others
                                val = ", ".join(map(str, val))

                        infobox_rows += f"""
                        <tr>
                            <td class="key">{key}</td>
                            <td class="value">{val}</td>
                        </tr>
                        """

            # HTML Styling
            style_block = """
            <style>
                table { width: 100%; border-collapse: collapse; margin-bottom: 10px; }
                td { padding: 5px 0; resize: none; vertical-align: top;}
                .key { color: #888; font-weight: 600; width: 100px; padding-right: 10px; font-size: 13px; }
                .value { color: #333; font-size: 13px; }
                .summary { margin-top: 15px; color: #444; line-height: 1.8; font-size: 14px; text-align: justify; }
                hr { border: none; border-top: 1px solid #f0f0f0; margin: 15px 0; }
            </style>
            """

            full_html = style_block

            if infobox_rows:
                full_html += f"<table>{infobox_rows}</table>"
                full_html += "<hr>"

            # Process summary newlines often come as \n or \r\n, replace with <br> or <p>
            formatted_summary = summary.replace('\r\n', '<br>').replace('\n', '<br>')
            full_html += f"<div class='summary'>{formatted_summary}</div>"

            self.summary_text.setHtml(full_html)

            # Image
            img_url = ""
            if 'images' in details and details['images']:
                img_url = details['images'].get('large', details['images'].get('medium', ''))

            if img_url:
                self.loader = ImageLoader(img_url)
                self.loader.loaded.connect(self.set_image)
                self.loader.start()

            # Clear Tabs
            self.tabs.clear()

            if dtype == 'character_details':
                self.setup_char_tabs(data)
            elif dtype == 'person_details':
                self.setup_person_tabs(data)
            elif dtype == 'subject_details':
                self.setup_subject_tabs(data)
                if 'details' in data and 'id' in data['details']:
                    self.fetch_anitabi_data(data['details']['id'])

        except Exception as e:
            logger.error(f"Error setting content in DetailDialog: {e}", exc_info=True)
            self.summary_text.setHtml(f"<p style='color:red'>加载详情出错: {e}</p>")

    def fetch_anitabi_data(self, subject_id):
        # Keep reference to prevent GC
        self.anitabi_worker = AnitabiWorker(subject_id)
        self.anitabi_worker.finished.connect(self.setup_pilgrimage_tab)
        self.anitabi_worker.start()

    def setup_pilgrimage_tab(self, data):
        if not data or 'litePoints' not in data: return

        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)

        # Info Header
        city = data.get('city', '未知城市')
        cnt = data.get('pointsLength', 0)

        info_widget = QWidget()
        info_layout = QHBoxLayout(info_widget)
        info_layout.setContentsMargins(0,0,0,0)

        lbl_city = QLabel(f"🏙️ 主要城市: {city}")
        lbl_city.setStyleSheet("font-weight: bold; font-size: 14px; color: #02a7bd;")
        info_layout.addWidget(lbl_city)
        info_layout.addStretch()
        lbl_count = QLabel(f"共 {cnt} 个地标")
        lbl_count.setStyleSheet("color: #666;")
        info_layout.addWidget(lbl_count)

        layout.addWidget(info_widget)

        # Points List
        p_list = QListWidget()
        p_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        p_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        p_list.setStyleSheet("""
            QListWidget { border: 1px solid #eee; border-radius: 4px; background-color: #fcfcfc; }
            QListWidget::item { padding: 8px; border-bottom: 1px solid #eee; color: #444; }
        """)

        for p in data.get('litePoints', []):
            cn = p.get('cn', '')
            orig = p.get('name', '')
            ep = p.get('ep', '')

            text = cn if cn else orig
            if orig and cn != orig: text += f" ({orig})"
            if ep: text = f"[EP{ep}] {text}"

            item = QListWidgetItem(text)
            p_list.addItem(item)

        layout.addWidget(p_list)

        # Map Button
        btn_map = QPushButton("🗺️ 查看巡礼地图 (Anitabi)")
        btn_map.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_map.setStyleSheet("""
            QPushButton {
                background-color: #02a7bd; color: white; border: none; 
                border-radius: 4px; padding: 10px; font-weight: bold; font-size: 14px;
            }
            QPushButton:hover { background-color: #028a9b; }
        """)
        btn_map.clicked.connect(lambda: self.open_anitabi_map(data.get('id')))
        layout.addWidget(btn_map)

        self.tabs.addTab(tab, "圣地巡礼")

    def open_anitabi_map(self, subject_id):
        if not subject_id: return
        url = f"https://anitabi.cn/map?bangumiId={subject_id}"
        import webbrowser
        webbrowser.open(url)

    def set_image(self, image):
        # 先缩放 QImage，再转换为 QPixmap
        scaled_image = image.scaled(self.image_label.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
        self.image_label.setPixmap(QPixmap.fromImage(scaled_image))

    def setup_subject_tabs(self, data):
        try:
            # Tab 1: Characters
            chars = data.get('characters', [])
            char_list = QListWidget()
            char_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            char_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            char_list.setSpacing(4)
            for c in chars:
                if not isinstance(c, dict): continue
                name = c.get('name', '')
                relation = c.get('relation', '')
                item = QListWidgetItem(f"{name} ({relation})")
                char_list.addItem(item)
            self.tabs.addTab(char_list, f"角色 ({len(chars)})")

            # Tab 2: Staff
            staff = data.get('staff', [])
            staff_list = QListWidget()
            staff_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            staff_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            staff_list.setSpacing(4)
            for p in staff:
                if not isinstance(p, dict): continue
                name = p.get('name', '')
                role = p.get('relation', '')
                item = QListWidgetItem(f"{name} ({role})")
                staff_list.addItem(item)
            self.tabs.addTab(staff_list, f"制作人员 ({len(staff)})")

            # Tab 3: Relations
            rels = data.get('relations', [])
            rel_list = QListWidget()
            rel_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            rel_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            rel_list.setSpacing(4)
            for r in rels:
                if not isinstance(r, dict): continue
                name = r.get('name', '')
                relation = r.get('relation', '')
                item = QListWidgetItem(f"[{relation}] {name}")
                rel_list.addItem(item)
            self.tabs.addTab(rel_list, f"关联条目 ({len(rels)})")

        except Exception as e:
            logger.error(f"Error setup_subject_tabs: {e}")

    def setup_char_tabs(self, data):
        try:
            # Tab 1: Related Works (Subjects)
            subjects = data.get('subjects', [])
            subj_list = QListWidget()
            subj_list.setFocusPolicy(Qt.FocusPolicy.NoFocus) # Remove focus outline
            subj_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            subj_list.setSpacing(4)

            for s in subjects:
                if not isinstance(s, dict): continue
                name = s.get('name_cn') or s.get('name') or "未知"
                # role = s.get('staff') or "出演"
                item = QListWidgetItem(f"{name}")
                item.setToolTip(s.get('name', ''))
                subj_list.addItem(item)
            self.tabs.addTab(subj_list, f"出演作品 ({len(subjects)})")

            # Tab 2: Voice Actors (Persons)
            persons = data.get('persons', [])
            cv_list = QListWidget()
            cv_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            cv_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            cv_list.setSpacing(4)

            for p in persons:
                if not isinstance(p, dict): continue
                name = p.get('name_cn') or p.get('name') or "未知"
                item = QListWidgetItem(f"{name}")
                cv_list.addItem(item)
            self.tabs.addTab(cv_list, f"声优 ({len(persons)})")
        except Exception as e:
             logger.error(f"Error setup_char_tabs: {e}")

    def setup_person_tabs(self, data):
        try:
            # Tab 1: Works (Subjects)
            subjects = data.get('subjects', [])
            subj_list = QListWidget()
            subj_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            subj_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            subj_list.setSpacing(4)

            for s in subjects:
                if not isinstance(s, dict): continue
                name = s.get('name_cn') or s.get('name') or "未知"
                role = s.get('staff') or "参与"
                item = QListWidgetItem(f"[{role}] {name}")
                subj_list.addItem(item)
            self.tabs.addTab(subj_list, f"参与作品 ({len(subjects)})")

            # Tab 2: Voiced Characters
            chars = data.get('characters', [])
            char_list = QListWidget()
            char_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            char_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            char_list.setSpacing(4)

            for c in chars:
                if not isinstance(c, dict): continue
                name = c.get('name_cn') or c.get('name') or "未知"
                # role = c.get('staff') or "配音"
                related_subject = ""
                # Checks structure for related subject in character relation
                if 'subject' in c and c['subject']:
                    related_subject = " - " + (c['subject'].get('name_cn') or c['subject'].get('name') or "")

                item = QListWidgetItem(f"{name}{related_subject}")
                char_list.addItem(item)
            self.tabs.addTab(char_list, f"配音角色 ({len(chars)})")
        except Exception as e:
            logger.error(f"Error setup_person_tabs: {e}")

# --- Advanced Search Dialog ---

class AdvancedSearchDialog(QDialog):
    def __init__(self, parent=None, initial_keyword=""):
        super().__init__(parent)
        self.setWindowTitle("高级搜索")
        self.resize(700, 800) # Increased height from 650 to 800
        self._setup_ui()
        self.keyword_edit.setText(initial_keyword)

    def _setup_ui(self):
        self.setStyleSheet("""
            QDialog { background-color: white; }
            QLabel { font-weight: bold; color: #444; }
            QLineEdit, QComboBox {
                padding: 8px;
                border: 1px solid #ddd;
                border-radius: 4px;
                background-color: #f9f9f9;
            }
            QLineEdit:focus, QComboBox:focus {
                border-color: #1890ff;
                background-color: #ffffff;
            }
            QGroupBox {
                border: 1px solid #e0e0e0;
                border-radius: 6px;
                margin-top: 20px; /* Increased from 1.2em */
                font-weight: bold;
                color: #555;
                padding-top: 10px;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                subcontrol-position: top left;
                left: 10px;
                padding: 0 5px;
                background-color: white;
            }
            QListWidget {
                border: 1px solid #e0e0e0;
                border-radius: 4px;
                background-color: #fcfcfc;
                outline: none;
            }
            QListWidget::item {
                padding: 8px;
                border-bottom: 1px solid #eee;
            }
            QListWidget::item:hover {
                background-color: #f0f8ff;
            }
            QListWidget::item:selected {
                background-color: #e6f7ff;
                color: #000;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10) # Reduced spacing

        # Keyword input
        input_layout = QVBoxLayout()
        input_layout.addWidget(QLabel("搜索关键词:"))
        self.keyword_edit = QLineEdit()
        self.keyword_edit.setPlaceholderText("输入动漫名称...")
        self.keyword_edit.setClearButtonEnabled(True)
        input_layout.addWidget(self.keyword_edit)
        layout.addLayout(input_layout)

        # Filters
        self.filter_group = QGroupBox("筛选选项")
        self.filter_layout = QFormLayout(self.filter_group)
        self.filter_layout.setContentsMargins(15, 20, 15, 15)
        self.filter_layout.setSpacing(10)

        # Type
        self.type_combo = QComboBox()
        self.type_combo.addItems(["全部 (All)", "动画 (Anime)", "书籍 (Book)", "音乐 (Music)", "游戏 (Game)", "三次元 (Real)"])
        self.type_combo.setCurrentIndex(1) # Default to Anime
        self.filter_layout.addRow("类型 (Type):", self.type_combo)

        # Sort
        self.sort_combo = QComboBox()
        self.sort_combo.addItems(["匹配度 (Match)", "收藏人数 (Heat)", "排名 (Rank)", "评分 (Score)"])
        self.filter_layout.addRow("排序 (Sort):", self.sort_combo)

        # Tags
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("例如: 童年, 原创 (逗号分隔)")
        self.filter_layout.addRow("标签 (Tags):", self.tags_edit)

        # Air Date
        date_layout = QHBoxLayout()
        self.date_start = QLineEdit()
        self.date_start.setPlaceholderText("YYYY-MM-DD")
        self.date_end = QLineEdit()
        self.date_end.setPlaceholderText("YYYY-MM-DD")
        date_layout.addWidget(QLabel("开始:"))
        date_layout.addWidget(self.date_start)
        date_layout.addWidget(QLabel("结束:"))
        date_layout.addWidget(self.date_end)
        self.filter_layout.addRow("播出日期:", date_layout)

        # Rating
        rating_layout = QHBoxLayout()
        self.rating_min = QLineEdit()
        self.rating_min.setPlaceholderText("0")
        self.rating_max = QLineEdit()
        self.rating_max.setPlaceholderText("10")
        rating_layout.addWidget(QLabel("最小:"))
        rating_layout.addWidget(self.rating_min)
        rating_layout.addWidget(QLabel("最大:"))
        rating_layout.addWidget(self.rating_max)
        self.filter_layout.addRow("评分范围:", rating_layout)

        # Rank
        rank_layout = QHBoxLayout()
        self.rank_min = QLineEdit()
        self.rank_min.setPlaceholderText("1")
        self.rank_max = QLineEdit()
        self.rank_max.setPlaceholderText("Top N")
        rank_layout.addWidget(QLabel("Top:"))
        rank_layout.addWidget(self.rank_min)
        rank_layout.addWidget(QLabel("Bottom:"))
        rank_layout.addWidget(self.rank_max)
        self.filter_layout.addRow("排名范围:", rank_layout)

        # NSFW
        self.nsfw_combo = QComboBox()
        self.nsfw_combo.addItems(["混合 (Mixed)", "仅非 R18 (Safe)", "仅 R18 (R18 Only)"])
        self.filter_layout.addRow("NSFW:", self.nsfw_combo)

        # Status (Legacy field kept for UI but disabled if not supported)
        # self.status_combo = QComboBox()
        # self.status_combo.addItems(["全部", "连载/待看", "已完结"])
        # self.status_combo.setCurrentIndex(0)
        # self.filter_layout.addRow("状态:", self.status_combo) # Disable for now as API support limited

        layout.addWidget(self.filter_group)

        # Buttons
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("搜索")
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("关闭")

        # Style Buttons
        for btn in btns.buttons():
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet("""
                QPushButton {
                    background-color: #f0f0f0; border: 1px solid #d0d0d0; border-radius: 4px; padding: 6px 15px;
                }
                QPushButton:hover { background-color: #e0e0e0; }
            """)

        ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setStyleSheet("""
            QPushButton {
                background-color: #1890ff; color: white; border: none; border-radius: 4px; padding: 6px 20px; font-weight: bold;
            }
            QPushButton:hover { background-color: #40a9ff; }
            QPushButton:pressed { background-color: #096dd9; }
        """)

        btns.accepted.connect(self.on_search_clicked)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

        # Results
        res_label = QLabel("搜索结果 (双击选择):")
        layout.addWidget(res_label)

        self.results_list = QListWidget()
        self.results_list.setMinimumHeight(300) # Enforce a minimum height
        layout.addWidget(self.results_list, 10) # Increased stretch factor significantly

        self.selected_subject = None

        # Connect item double-click to accept dialog with selected subject
        self.results_list.itemDoubleClicked.connect(self.accept_selected_subject)

    def on_search_clicked(self):
        self.perform_search()

    def perform_search(self):
        keyword = self.keyword_edit.text().strip()
        # Ensure that if auto-triggered with empty keyword, we don't block efficiently
        # But this function is called by "Search" button explicitly too.
        # If explicitly called and empty...
        if not keyword and not self.tags_edit.text().strip():
             if not keyword:
                QMessageBox.warning(self, "提示", "请输入关键词")
                return

        self.results_list.clear()
        self.results_list.addItem("搜索中...")

        # 1. Sort: match, heat, rank, score
        sort_map = ["match", "heat", "rank", "score"]
        sort_val = sort_map[self.sort_combo.currentIndex()]

        # 2. Filter
        filters = {}

        # Type
        type_map = {1: [2], 2: [1], 3: [3], 4: [4], 5: [6]}
        t_idx = self.type_combo.currentIndex()
        if t_idx in type_map:
            filters["type"] = type_map[t_idx]

        # Tags
        tags_txt = self.tags_edit.text().strip()
        if tags_txt:
            # Split by comma or space
            import re
            tags = [t.strip() for t in re.split(r'[,，\s]+', tags_txt) if t.strip()]
            if tags: filters["tag"] = tags

        # Air Date
        # Format: ">=2020-07-01", "<2020-10-01"
        date_filters = []
        d_start = self.date_start.text().strip()
        d_end = self.date_end.text().strip()
        if d_start: date_filters.append(f">={d_start}")
        if d_end: date_filters.append(f"<={d_end}")
        if date_filters: filters["air_date"] = date_filters

        # Rating
        # ">=6", "<8"
        rate_filters = []
        r_min = self.rating_min.text().strip()
        r_max = self.rating_max.text().strip()
        if r_min: rate_filters.append(f">={r_min}")
        if r_max: rate_filters.append(f"<={r_max}")
        if rate_filters: filters["rating"] = rate_filters

        # Rank
        rank_filters = []
        rk_min = self.rank_min.text().strip()
        rk_max = self.rank_max.text().strip()
        if rk_min: rank_filters.append(f">={rk_min}")
        if rk_max: rank_filters.append(f"<={rk_max}")
        if rank_filters: filters["rank"] = rank_filters

        # NSFW
        # Default/null = mixed. true = R18 only. false = Non-R18 only.
        nsfw_idx = self.nsfw_combo.currentIndex()
        if nsfw_idx == 1: # Safe
            filters["nsfw"] = False
        elif nsfw_idx == 2: # R18 Only
            filters["nsfw"] = True
        # else case 0 (Mixed) -> do not send key (or send null)

        self.worker = MetadataWorker(keyword, mode='search', filters=filters)
        # Pass sort option
        filters['_sort'] = sort_val

        self.worker.search_results.connect(self.display_results)
        self.worker.error.connect(lambda e: self.results_list.addItem(f"Error: {e}"))
        self.worker.start()

    def display_results(self, items):
        self.results_list.clear() # Clear "搜索中..."
        if not items:
            self.results_list.addItem("未找到结果")
            return

        for item in items:
            name = item.get('name_cn') or item.get('name')
            orig = item.get('name')
            sid = item.get('id')
            score = item.get('score', 0)

            # format
            text = f"[{sid}] {name}"
            if orig and orig != name:
                text += f" ({orig})"
            if score:
                text += f" [★{score}]"

            list_item = QListWidgetItem(text)
            list_item.setData(Qt.ItemDataRole.UserRole, item)
            self.results_list.addItem(list_item)

    def accept_selected_subject(self, item):
        if item and item.data(Qt.ItemDataRole.UserRole):
            self.selected_subject = item.data(Qt.ItemDataRole.UserRole)
            super().accept()

    def accept(self):
         if self.results_list.selectedItems():
             self.accept_selected_subject(self.results_list.selectedItems()[0])
         else:
             super().accept() # Allow closing if nothing selected but maybe via OK button logic check?
             # Actually OK button connects to on_search_clicked, wait where is OK button?
             # Ideally OK button should confirm selection if one is made, or do search if focus is in edit.
             # The button box OK connects to on_search_clicked.
             # But if user presses Enter in list? or double clicks?
             pass

class MultiSourceSearchDialog(QDialog):
    """四源作品搜索。控制区分行布局，较窄窗口下也不会挤压控件。"""

    def __init__(self, manager, parent=None, initial_keyword="", initial_kind="visual_novel"):
        super().__init__(parent)
        self.manager = manager
        self.selected_metadata = None
        self.selected_records = []
        self.worker = None
        self.setWindowTitle("搜索动漫 / Galgame 元数据")
        self.resize(860, 680)
        self.setMinimumSize(640, 480)
        self._setup_ui()
        self.keyword_edit.setText(initial_keyword)
        kind_index = self.media_combo.findData(initial_kind)
        if kind_index >= 0:
            self.media_combo.setCurrentIndex(kind_index)

    def _setup_ui(self):
        self.setStyleSheet("""
            QDialog { background: #ffffff; }
            QGroupBox {
                border: 1px solid #e5e7eb;
                border-radius: 8px;
                margin-top: 12px;
                padding-top: 10px;
                font-weight: 600;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px;
            }
            QLineEdit, QComboBox {
                min-height: 34px;
                padding: 0 10px;
                border: 1px solid #d9dde3;
                border-radius: 6px;
                background: #fafafa;
            }
            QListWidget {
                border: 1px solid #e5e7eb;
                border-radius: 8px;
                background: #ffffff;
                outline: none;
            }
            QListWidget::item {
                padding: 8px 10px;
                border-bottom: 1px solid #f0f1f3;
            }
            QListWidget::item:selected {
                background: #e8f3ff;
                color: #1f2937;
            }
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        search_group = QGroupBox("搜索条件")
        controls = QGridLayout(search_group)
        controls.setContentsMargins(14, 18, 14, 14)
        controls.setHorizontalSpacing(10)
        controls.setVerticalSpacing(10)
        controls.setColumnStretch(1, 1)

        controls.addWidget(QLabel("作品名称"), 0, 0)
        self.keyword_edit = QLineEdit()
        self.keyword_edit.setPlaceholderText("输入动画、Galgame 中文名、原名或别名")
        self.keyword_edit.setClearButtonEnabled(True)
        self.keyword_edit.returnPressed.connect(self.perform_search)
        controls.addWidget(self.keyword_edit, 0, 1, 1, 5)

        controls.addWidget(QLabel("作品类型"), 1, 0)
        self.media_combo = QComboBox()
        self.media_combo.addItem("Galgame / 视觉小说", "visual_novel")
        self.media_combo.addItem("动画", "anime")
        self.media_combo.addItem("自动识别", "auto")
        self.media_combo.setMinimumWidth(150)
        controls.addWidget(self.media_combo, 1, 1)

        controls.addWidget(QLabel("数据来源"), 1, 2)
        self.source_combo = QComboBox()
        self.source_combo.addItems(["全部", "Bangumi", "VNDB", "Ymgal", "本地"])
        self.source_combo.setMinimumWidth(120)
        controls.addWidget(self.source_combo, 1, 3)

        self.search_button = QPushButton("搜索")
        self.search_button.setMinimumWidth(90)
        self.search_button.setMinimumHeight(36)
        self.search_button.setStyleSheet("""
            QPushButton {
                background: #1677ff;
                color: white;
                border: none;
                border-radius: 6px;
                padding: 0 18px;
                font-weight: 600;
            }
            QPushButton:hover { background: #4096ff; }
            QPushButton:disabled { background: #aeb8c5; }
        """)
        self.search_button.clicked.connect(self.perform_search)
        controls.addWidget(self.search_button, 1, 5)
        root.addWidget(search_group)

        hint = QLabel(
            "Galgame 模式会同时检索 Bangumi 游戏条目、VNDB、Ymgal 和本地缓存；"
            "相似作品仅分组提示，不会自动覆盖资料。可按住 Ctrl 选择同作后关联来源。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #667085; font-size: 12px;")
        root.addWidget(hint)

        self.results_list = QListWidget()
        self.results_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.results_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.results_list.itemDoubleClicked.connect(lambda _item: self.accept_selected())
        root.addWidget(self.results_list, 1)

        self.status_label = QLabel("请输入作品名称")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #667085;")
        root.addWidget(self.status_label)

        footer = QHBoxLayout()
        footer.addStretch()
        cancel_button = QPushButton("取消")
        cancel_button.setMinimumSize(88, 34)
        cancel_button.clicked.connect(self.reject)
        footer.addWidget(cancel_button)
        merge_button = QPushButton("关联所选来源")
        merge_button.setMinimumSize(118, 34)
        merge_button.setToolTip("按住 Ctrl 选择同一作品的多个来源后建立关联")
        merge_button.clicked.connect(self.accept_merged)
        footer.addWidget(merge_button)
        select_button = QPushButton("使用所选资料")
        select_button.setMinimumSize(128, 34)
        select_button.setStyleSheet("""
            QPushButton {
                background: #1677ff; color: white; border: none;
                border-radius: 6px; padding: 0 16px; font-weight: 600;
            }
            QPushButton:hover { background: #4096ff; }
        """)
        select_button.clicked.connect(self.accept_selected)
        footer.addWidget(select_button)
        root.addLayout(footer)

    def perform_search(self):
        keyword = self.keyword_edit.text().strip()
        if not keyword:
            QMessageBox.information(self, "提示", "请输入作品名称")
            return
        if self.worker and self.worker.isRunning():
            return

        self.results_list.clear()
        loading = QListWidgetItem("正在检索四个数据源，请稍候…")
        loading.setFlags(loading.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        self.results_list.addItem(loading)
        self.search_button.setEnabled(False)
        self.status_label.setText("正在搜索…")

        from .metadata import MetadataWorker as UnifiedMetadataWorker
        self.worker = UnifiedMetadataWorker(self.manager)
        self.worker.search(
            keyword,
            source=self.source_combo.currentText(),
            media_kind=self.media_combo.currentData(),
        )
        self.worker.search_finished.connect(self.display_results)
        self.worker.status_changed.connect(self.display_source_status)
        self.worker.finished.connect(lambda: self.search_button.setEnabled(True))
        self.worker.start()

    def display_results(self, results):
        self.results_list.clear()
        if not results:
            empty = QListWidgetItem("没有找到匹配作品；可更换原文标题或切换数据来源重试。")
            empty.setFlags(empty.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.results_list.addItem(empty)
            return

        groups = self.manager.group_results(results)
        group_sizes = {
            self.manager.candidate_group_key(item): len(group)
            for group in groups.values()
            for item in group
        }
        for metadata in results:
            title = metadata.title_cn or metadata.title or "未命名作品"
            lines = [f"[{metadata.source}] {title}"]
            original = metadata.title
            if original and original != title:
                lines[0] += f"  /  {original}"
            details = []
            if metadata.developer:
                details.append(metadata.developer)
            if metadata.release_date:
                details.append(str(metadata.release_date))
            if metadata.score:
                details.append(f"评分 {metadata.score:g}")
            if metadata.field_sources.get("cache") == "local":
                details.append("本地缓存")
            group_size = group_sizes.get(self.manager.candidate_group_key(metadata), 1)
            if group_size > 1:
                details.append(f"疑似同作 {group_size} 个来源")
            if details:
                lines.append(" · ".join(details))

            item = QListWidgetItem("\n".join(lines))
            item.setData(Qt.ItemDataRole.UserRole, metadata)
            item.setToolTip(
                f"来源 ID: {metadata.source}:{metadata.source_id}\n"
                "双击或点击“使用所选资料”继续"
            )
            item.setSizeHint(QSize(0, 62))
            self.results_list.addItem(item)
        self.results_list.setCurrentRow(0)

    def display_source_status(self, status):
        if not status:
            self.status_label.setText("搜索完成")
            return
        parts = [f"{name}: {message}" for name, message in status.items()]
        self.status_label.setText("  |  ".join(parts))

    def accept_selected(self):
        item = self.results_list.currentItem()
        metadata = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not metadata:
            QMessageBox.information(self, "提示", "请先选择一条有效结果")
            return
        self.selected_metadata = metadata
        self.selected_records = [metadata]
        self.accept()

    def accept_merged(self):
        selected = [
            item.data(Qt.ItemDataRole.UserRole)
            for item in self.results_list.selectedItems()
            if item.data(Qt.ItemDataRole.UserRole)
        ]
        if len(selected) < 2:
            QMessageBox.information(
                self,
                "提示",
                "请按住 Ctrl 选择同一作品的至少两个数据来源。",
            )
            return
        primary = selected[0]
        if any(
            not self.manager._same_candidate(primary, candidate)
            for candidate in selected[1:]
        ):
            QMessageBox.warning(
                self,
                "无法关联",
                "所选结果的标题、发行年份或开发商不一致。为避免错误覆盖，本次没有关联。",
            )
            return
        self.selected_metadata = self.manager.merge_records(
            selected,
            primary.source,
        )
        self.selected_records = selected
        self.accept()

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            stop_thread_safely(self.worker, 300)
        super().closeEvent(event)


class MetadataMergePreviewDialog(QDialog):
    """Field-level source selection for records confirmed as the same work."""

    FIELD_DEFINITIONS = (
        ("中文标题", "title_cn", "single"),
        ("原始标题", "title", "single"),
        ("简介", "summary", "single"),
        ("封面", "cover_url", "single"),
        ("开发商", "developer", "single"),
        ("发行日期", "release_date", "single"),
        ("标签", "tags", "list"),
        ("平台", "platforms", "list"),
        ("语言", "languages", "list"),
        ("角色", "characters", "list"),
        ("制作人员", "staff", "list"),
        ("关联作品", "relations", "list"),
    )
    SOURCE_PREFERENCES = {
        "title_cn": ("Ymgal", "Bangumi", "VNDB"),
        "title": ("VNDB", "Bangumi", "Ymgal"),
        "summary": ("Ymgal", "Bangumi", "VNDB"),
        "cover_url": ("Bangumi", "Ymgal", "VNDB"),
        "developer": ("VNDB", "Ymgal", "Bangumi"),
        "release_date": ("VNDB", "Ymgal", "Bangumi"),
    }

    def __init__(self, manager, records, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.records = [record for record in records if record]
        self.merged_metadata = None
        self._field_combos = {}
        self._preview_items = {}
        self.setWindowTitle("比较并合并多来源资料")
        self.resize(900, 620)
        self.setMinimumSize(700, 500)
        self._setup_ui()

    @staticmethod
    def _has_value(value):
        return value not in (None, "", [], {}, ())

    @staticmethod
    def _preview(value):
        if isinstance(value, list):
            if not value:
                return "无"
            if hasattr(value[0], "name"):
                names = [entry.name for entry in value[:8] if getattr(entry, "name", "")]
                suffix = f" 等 {len(value)} 项" if len(value) > len(names) else ""
                return "、".join(names) + suffix
            if isinstance(value[0], dict):
                names = [
                    str(entry.get("name") or entry.get("title") or entry.get("relation") or "")
                    for entry in value[:8]
                ]
                names = [name for name in names if name]
                suffix = f" 等 {len(value)} 项" if len(value) > len(names) else ""
                return "、".join(names) + suffix if names else f"{len(value)} 项"
            text = "、".join(str(entry) for entry in value[:10])
            return text + (f" 等 {len(value)} 项" if len(value) > 10 else "")
        text = str(value or "无").replace("\r", " ").replace("\n", " ")
        return text if len(text) <= 180 else f"{text[:177]}…"

    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        title = QLabel("选择每个字段采用的数据来源")
        title.setStyleSheet("font-size: 18px; font-weight: 700; color: #1f2937;")
        root.addWidget(title)

        source_text = "、".join(
            (
                f"{record.source}:{record.source_id}"
                + (
                    "（仅搜索摘要）"
                    if record.field_sources.get("detail_status") == "search_only"
                    else "（本地缓存）"
                    if record.field_sources.get("cache") == "local"
                    else ""
                )
            )
            for record in self.records
        )
        hint = QLabel(
            f"已获取：{source_text}\n"
            "评分和来源 ID 会全部保留；列表字段默认合并去重，其他字段可逐项选择。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #667085;")
        root.addWidget(hint)

        primary_row = QHBoxLayout()
        primary_row.addWidget(QLabel("主来源"))
        self.primary_combo = QComboBox()
        for record in self.records:
            self.primary_combo.addItem(
                f"{record.source} · {record.title_cn or record.title}",
                record.source,
            )
        self.primary_combo.setMinimumWidth(220)
        primary_row.addWidget(self.primary_combo)
        primary_row.addStretch()
        root.addLayout(primary_row)

        visible_fields = [
            definition
            for definition in self.FIELD_DEFINITIONS
            if any(self._has_value(getattr(record, definition[1])) for record in self.records)
        ]
        self.table = QTableWidget(len(visible_fields), 3)
        self.table.setHorizontalHeaderLabels(["字段", "采用来源", "内容预览"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

        for row, (label, attr, mode) in enumerate(visible_fields):
            field_item = QTableWidgetItem(label)
            field_item.setFlags(field_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 0, field_item)

            combo = QComboBox()
            available = [
                (index, record)
                for index, record in enumerate(self.records)
                if self._has_value(getattr(record, attr))
            ]
            if mode == "list" and len(available) > 1:
                combo.addItem("合并全部来源", "__all__")
            for index, record in available:
                combo.addItem(record.source, index)
            self.table.setCellWidget(row, 1, combo)

            preview_item = QTableWidgetItem("")
            preview_item.setFlags(preview_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 2, preview_item)
            self._field_combos[attr] = combo
            self._preview_items[attr] = preview_item

            self._set_default_choice(combo, attr, mode, available)
            combo.currentIndexChanged.connect(
                lambda _index, field=attr: self._update_preview(field)
            )
            self._update_preview(attr)

        self.table.resizeRowsToContents()
        root.addWidget(self.table, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确认合并")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept_merge)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _set_default_choice(self, combo, attr, mode, available):
        if mode == "list" and combo.findData("__all__") >= 0:
            combo.setCurrentIndex(combo.findData("__all__"))
            return
        preferences = self.SOURCE_PREFERENCES.get(attr, ())
        for source in preferences:
            for index, record in available:
                if record.source.casefold() == source.casefold():
                    combo.setCurrentIndex(combo.findData(index))
                    return
        if combo.count():
            combo.setCurrentIndex(0)

    def _merged_list_value(self, attr):
        merged = []
        for record in self.records:
            for value in getattr(record, attr):
                if value not in merged:
                    merged.append(value)
        return merged

    def _selected_value(self, attr):
        combo = self._field_combos[attr]
        selected = combo.currentData()
        if selected == "__all__":
            return self._merged_list_value(attr), "multiple"
        if isinstance(selected, int) and 0 <= selected < len(self.records):
            record = self.records[selected]
            return getattr(record, attr), record.source.lower()
        return None, ""

    def _update_preview(self, attr):
        value, _source = self._selected_value(attr)
        self._preview_items[attr].setText(self._preview(value))
        self.table.resizeRowToContents(self._preview_items[attr].row())

    def _accept_merge(self):
        primary_source = self.primary_combo.currentData()
        merged = self.manager.merge_records(self.records, primary_source)
        if not merged:
            QMessageBox.warning(self, "无法合并", "没有可用的详情数据。")
            return
        for attr in self._field_combos:
            value, source = self._selected_value(attr)
            if value is None:
                continue
            setattr(merged, attr, list(value) if isinstance(value, list) else value)
            merged.field_sources[attr] = source
            if attr == "developer":
                merged.developers = [
                    part.strip()
                    for part in str(value).split(",")
                    if part.strip()
                ]
        primary_record = next(
            (
                record for record in self.records
                if record.source.casefold() == str(primary_source).casefold()
            ),
            self.records[0],
        )
        merged.source = primary_record.source
        merged.source_id = primary_record.source_id
        merged.media_kind = primary_record.media_kind
        self.merged_metadata = merged
        self.accept()


class SourceLinksDialog(QDialog):
    SOURCE_ROWS = (
        ("bangumi", "Bangumi 条目 ID"),
        ("vndb", "VNDB 条目 ID"),
        ("ymgal", "Ymgal 游戏 ID"),
    )

    def __init__(self, source_refs, primary_source="", parent=None):
        super().__init__(parent)
        self.source_refs = {}
        self.setWindowTitle("管理元数据来源关联")
        self.setMinimumSize(520, 320)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        title = QLabel("来源关联")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        root.addWidget(title)
        hint = QLabel(
            "填写作品在各数据源中的条目 ID；清空某一行即可解除该来源关联。"
            "VNDB 可填写 v123 或 123。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #667085;")
        root.addWidget(hint)

        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        self.edits = {}
        normalized = {
            str(key).casefold(): str(value)
            for key, value in (source_refs or {}).items()
            if value not in (None, "")
        }
        for source, label in self.SOURCE_ROWS:
            edit = QLineEdit(normalized.get(source, ""))
            edit.setMinimumHeight(34)
            edit.setPlaceholderText("未关联")
            form.addRow(label, edit)
            self.edits[source] = edit

        self.primary_combo = QComboBox()
        self.primary_combo.addItem("自动选择", "")
        for source, _label in self.SOURCE_ROWS:
            display = "VNDB" if source == "vndb" else source.title()
            self.primary_combo.addItem(display, source)
        primary_key = str(primary_source or "").casefold()
        index = self.primary_combo.findData(primary_key)
        self.primary_combo.setCurrentIndex(index if index >= 0 else 0)
        form.addRow("主来源", self.primary_combo)
        root.addLayout(form)
        root.addStretch()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存关联")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept_links)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _accept_links(self):
        refs = {}
        for source, edit in self.edits.items():
            value = edit.text().strip()
            if not value:
                continue
            if source == "bangumi" and not value.isdigit():
                QMessageBox.warning(self, "ID 格式错误", "Bangumi 条目 ID 应为数字。")
                edit.setFocus()
                return
            if source == "vndb":
                if value.isdigit():
                    value = f"v{value}"
                if not re.fullmatch(r"v\d+", value, flags=re.I):
                    QMessageBox.warning(self, "ID 格式错误", "VNDB 条目 ID 应类似 v123。")
                    edit.setFocus()
                    return
                value = value.casefold()
            refs[source] = value
        self.source_refs = refs
        self.primary_source = self.primary_combo.currentData() or ""
        if self.primary_source and self.primary_source not in refs:
            self.primary_source = next(iter(refs), "")
        self.accept()


# --- Calendar Dialog ---

class CalendarDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("每日放送 - 放送表")
        self.resize(950, 700)
        self.loaders = [] # Keep references to loaders
        self.max_calendar_image_loaders = 8
        self._calendar_image_queue = []
        self._active_calendar_image_loaders = 0
        self._retired_calendar_image_loaders = []
        self._calendar_image_generation = 0
        self._background_workers = set()
        self._setup_ui()

    def _setup_ui(self):
        # Apply style
        self.setStyleSheet("""
            QDialog { background-color: white; }
            QTabWidget::pane { border: none; background: #fdfdfd; }
            QTabBar::tab {
                background: white; border: none; padding: 10px 20px;
                color: #555; font-size: 14px; font-weight: 500;
                border-bottom: 3px solid transparent;
            }
            QTabBar::tab:selected {
                color: #1890ff; border-bottom-color: #1890ff; font-weight: bold;
            }
            QTabBar::tab:hover { background: #f5f5f5; }
            QListWidget {
                border: none; background: #fdfdfd; outline: none; padding: 10px;
            }
            QListWidget::item {
                background: white; border: 1px solid #eee; border-radius: 8px;
                padding: 5px; margin: 5px; color: #333;
            }
            QListWidget::item:hover {
                border-color: #b3e5fc; background-color: #f0fbff;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # Header
        header = QFrame()
        header.setStyleSheet("background-color: #f7f7f9; border-bottom: 1px solid #eee;")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(20, 15, 20, 15)

        title = QLabel("📅 每日放送时间表")
        title.setStyleSheet("font-size: 18px; font-weight: bold; color: #333; border: none;")
        header_layout.addWidget(title)

        today_btn = QPushButton("跳到今天")
        today_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        today_btn.setStyleSheet("""
            QPushButton { background-color: #fff0f6; color: #eb2f96; border: none; border-radius: 4px; padding: 6px 12px; font-weight: bold; }
            QPushButton:hover { background-color: #ffadd2; }
        """)
        today_btn.clicked.connect(self.go_to_today)
        header_layout.addWidget(today_btn)
        header_layout.addStretch()

        layout.addWidget(header)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        # Pre-create tabs for Mon-Sun
        self.weekdays = ["周一 (Mon)", "周二 (Tue)", "周三 (Wed)", "周四 (Thu)", "周五 (Fri)", "周六 (Sat)", "周日 (Sun)"]
        self.lists = []

        for day in self.weekdays:
            lw = QListWidget()
            lw.setViewMode(QListWidget.ViewMode.IconMode)
            lw.setIconSize(QSize(140, 200)) # Increased icon size
            lw.setResizeMode(QListWidget.ResizeMode.Adjust)
            lw.setSpacing(10)
            lw.setMovement(QListWidget.Movement.Static)
            lw.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            lw.setWordWrap(True) # Enable word wrap for text
            # Ensure text elide is used if it still overflows, though wrapping is preferred
            lw.setTextElideMode(Qt.TextElideMode.ElideRight)
            lw.itemDoubleClicked.connect(self.on_item_dbl_click)
            self.tabs.addTab(lw, day)
            self.lists.append(lw)

    def set_loading_state(self):
        # Clear all lists
        for lw in self.lists:
            lw.clear()
            lw.addItem("加载中...")

    def set_content(self, result):
        data = result.get('data', [])
        self._cancel_calendar_image_jobs()

        # Clear lists first
        for lw in self.lists: lw.clear()

        if not data:
            for lw in self.lists: lw.addItem("暂无数据")
            return

        for day_data in data:
            weekday_info = day_data.get('weekday', {})
            wd_id = weekday_info.get('id') # 1..7 for Mon..Sun

            if not wd_id or wd_id < 1 or wd_id > 7: continue

            tab_idx = wd_id - 1
            lw = self.lists[tab_idx]

            items = day_data.get('items', [])

            # Use a thread pool or sequential loader?
            # Spawning 50+ threads at once is bad.
            # But simplistic approach: limit concurrent downloads or just queue them.
            # For this context, let's keep it simple but maybe add a small delay or check existence

            for item in items:
                name = item.get('name_cn') or item.get('name')
                rating = item.get('rating', {}).get('score', 0)

                img_url = calendar_item_image_url(item)

                display_text = name

                # Truncate only very long titles to prevent them from pushing rating out
                # But allow 2-3 lines of text
                if len(display_text) > 40:
                    display_text = display_text[:38] + "..."

                if rating:
                    display_text += f"\n★ {rating}"
                else:
                    display_text += "\n★ -"

                list_item = QListWidgetItem(display_text)
                list_item.setData(Qt.ItemDataRole.UserRole, item)
                list_item.setToolTip(f"{name}\n点击查看详情 (ID: {item.get('id')})")
                list_item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)

                # Increase height to accommodate 200px image + ~3 lines of text
                # 200 (img) + 60 (text) + 20 (padding) = 280
                list_item.setSizeHint(QSize(160, 280))

                # Placeholder Icon
                # Check if asset exists, otherwise use empty pixmap
                if os.path.exists("assets/icons/image_loading.png"):
                    list_item.setIcon(QIcon("assets/icons/image_loading.png"))
                else:
                    list_item.setIcon(QIcon(QPixmap(120, 170))) # Empty placeholder

                lw.addItem(list_item)

                if img_url:
                    self._calendar_image_queue.append((img_url, list_item))

        self._start_next_calendar_image_loaders()
        # Set focus to today
        self.go_to_today()

    def _start_next_calendar_image_loaders(self):
        while (
            self._calendar_image_queue
            and self._active_calendar_image_loaders < self.max_calendar_image_loaders
        ):
            img_url, list_item = self._calendar_image_queue.pop(0)
            loader = ImageLoader(img_url)
            job_generation = self._calendar_image_generation

            def update_icon(image, item_ref=list_item, generation=job_generation):
                if (
                    should_apply_calendar_image_update(self._calendar_image_generation, generation, item_ref)
                    and not image.isNull()
                ):
                    item_ref.setIcon(QIcon(QPixmap.fromImage(image)))

            def on_finished(loader_ref=loader, generation=job_generation):
                if generation == self._calendar_image_generation:
                    self._active_calendar_image_loaders = max(0, self._active_calendar_image_loaders - 1)
                try:
                    self.loaders.remove(loader_ref)
                except ValueError:
                    pass
                self._release_retired_calendar_image_loader(loader_ref)
                if generation == self._calendar_image_generation:
                    self._start_next_calendar_image_loaders()

            loader.loaded.connect(update_icon)
            loader.finished.connect(on_finished)
            loader.start()
            self.loaders.append(loader)
            self._active_calendar_image_loaders += 1

    def _cancel_calendar_image_jobs(self):
        self._calendar_image_generation += 1
        self._calendar_image_queue.clear()
        old_loaders = list(self.loaders)
        self.loaders.clear()
        self._active_calendar_image_loaders = 0

        for loader in old_loaders:
            stop_thread_safely(loader)
            if loader not in self._retired_calendar_image_loaders:
                self._retired_calendar_image_loaders.append(loader)
                try:
                    loader.finished.connect(
                        lambda loader_ref=loader: self._release_retired_calendar_image_loader(loader_ref)
                    )
                except Exception:
                    pass

    def _release_retired_calendar_image_loader(self, loader):
        try:
            self._retired_calendar_image_loaders.remove(loader)
        except ValueError:
            pass

    def closeEvent(self, event):
        self._cancel_calendar_image_jobs()
        super().closeEvent(event)

    def go_to_today(self):
        try:
            import datetime
            # Python weekday: Mon=0, Sun=6
            # Tabs are: Mon (0) .. Sun (6)
            weekday = datetime.datetime.today().weekday()

            # Map Python weekday to tab index (which is already 0-based Mon-Sun)
            if 0 <= weekday <= 6:
                self.tabs.setCurrentIndex(weekday)
        except Exception:
            pass # Fallback to first tab or do nothing

    def on_item_dbl_click(self, item):
        data = item.data(Qt.ItemDataRole.UserRole)
        # Use parent's detail logic if possible
        # Since CalendarDialog is separate, we can re-implement fetching logic or use a weak ref to main widget
        # For robustness, let's implement standalone fetching here
        if not data: return

        sid = data.get('id')
        name = data.get('name_cn') or data.get('name')
        if not sid: return

        dialog = DetailDialog(self, f"动漫详情: {name}")
        dialog.set_loading_state()

        # We need a worker
        worker = register_background_worker(self, MetadataWorker("", mode='fetch_by_id', subject_id=sid))

        def release_worker(*_args, worker_ref=worker):
            cleanup_background_worker(self, worker_ref)

        # We need show_relation_details logic. We can instantiate AnimeManagerWidget? No.
        # We can implement a static helper or just copy the logic.
        # For simplicity, I'll copy the format logic here or make DetailDialog handle raw 'full' result?
        # Better: make DetailDialog handle 'process_full_data' result directly.
        # But 'process_full_data' returns what we need.
        # Let's verify process_full_data return value vs DetailDialog.

        # process_full_data (MetadataWorker result) returns:
        # { 'bgm_id':..., 'meta_characters': [], ... }

        # DetailDialog expects:
        # { 'type': 'subject_details', 'details': {...}, 'characters': [...] }

        # Adapter logic:
        def on_finished(res):
            details = {
                'name_cn': res.get('title_cn'),
                'name': res.get('title_orig'),
                'summary': res.get('meta_summary'),
                'images': {'large': res.get('meta_cover')},
                'infobox': [
                    {'key': '放送开始', 'value': res.get('meta_date')},
                    {'key': '话数', 'value': str(res.get('meta_eps'))},
                    {'key': '评分', 'value': str(res.get('meta_score'))},
                    {'key': '排名', 'value': str(res.get('meta_rank'))}
                ]
            }
            # Cache
            if res.get('bgm_id'):
                SubjectCache.set(res['bgm_id'], {
                    'type': 'subject_details',
                    'details': details,
                    'characters': res.get('meta_characters', []),
                    'staff': res.get('meta_staff', []),
                    'relations': res.get('meta_relations', [])
                })

            dialog.set_content({
                'type': 'subject_details',
                'details': details,
                'characters': res.get('meta_characters', []),
                'staff': res.get('meta_staff', []),
                'relations': res.get('meta_relations', [])
            })

        worker.finished.connect(release_worker)
        worker.finished.connect(on_finished)
        worker.error.connect(release_worker)
        worker.error.connect(lambda e: dialog.summary_text.setText(f"Error: {e}"))
        worker.start()

        self._temp_cal_worker = worker # Keep ref
        dialog.exec()

# --- Main Widget ---
# ==================== 开始复制 ====================

class CharacterCardWidget(QWidget):
    """一个自定义的角色卡片控件，能根据图片比例自适应高度"""
    # 增加一个信号，用于处理点击事件
    doubleClicked = pyqtSignal()

    def __init__(self, fixed_width=130, parent=None):
        super().__init__(parent)
        self.fixed_width = fixed_width
        self.setFixedWidth(self.fixed_width)

        # 初始高度，图片加载前
        self.setMinimumHeight(180)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(5)

        # 图片标签
        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setStyleSheet("background-color: #f0f0f0; border-radius: 6px;")
        self.image_label.setText("...")

        # 名字标签
        self.name_label = QLabel("...")
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.name_label.setWordWrap(True)
        self.name_label.setStyleSheet("padding: 0 4px; color: #333;")

        self.layout.addWidget(self.image_label, 1)  # 图片占满剩余空间
        self.layout.addWidget(self.name_label)

        # 存储角色数据
        self.character_data = None

    def set_character_data(self, data):
        self.character_data = data

    def set_text(self, name):
        self.name_label.setText(name)

    def set_image(self, image: QImage):
        if image.isNull():
            return

        # --- 核心逻辑：根据图片比例计算并设置新高度 ---
        # 确保图片宽度大于0，避免除零错误
        if image.height() == 0: return

        aspect_ratio = image.width() / image.height()

        # 1. 计算图片在固定宽度下应有的高度
        image_height = int(self.fixed_width / aspect_ratio)

        # 2. 获取文字标签的高度
        name_height = self.name_label.sizeHint().height() + self.layout.spacing()

        # 3. 计算并设置整个卡片的总高度
        total_height = image_height + name_height
        self.setFixedSize(self.fixed_width, total_height)

        # 4. 将图片缩放到新的尺寸并显示
        scaled_image = image.scaled(
            self.fixed_width, image_height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        self.image_label.setPixmap(QPixmap.fromImage(scaled_image))

    def mouseDoubleClickEvent(self, event):
        """处理双击事件，并发出信号"""
        self.doubleClicked.emit()
        super().mouseDoubleClickEvent(event)


# ==================== 结束复制 ====================

class AnimeManagerWidget(QWidget):
    def __init__(self):
        super().__init__()
        CharacterCache.load()
        SubjectCache.load()
        self.data_file = os.path.join(CACHE_DIR, 'anime_manager.json')
        self.folders = [] # List of dict: {'name': str, 'path': str, 'count': int, 'group': str}
        self._tree_group_cache = {}
        self._tree_item_cache = {}
        self._background_workers = set()
        self.char_image_loaders = []
        self._char_image_queue = []
        self._active_char_image_loaders = 0
        self._retired_char_image_loaders = []
        self._char_image_generation = 0
        self.max_char_image_loaders = MAX_CHARACTER_IMAGE_LOADERS
        from .metadata import MetadataManager as UnifiedMetadataManager
        self.metadata_manager = UnifiedMetadataManager(CACHE_DIR)
        self.metadata_offline = bool(
            StateManager()._state.get(ANIME_METADATA_OFFLINE_STATE_KEY, False)
        )
        self.metadata_manager.set_offline_mode(self.metadata_offline)

        logger.info("Initializing AnimeManagerWidget")
        self._setup_ui()
        self.load_data()

    def _track_background_worker(self, worker):
        register_background_worker(self, worker)

        def release_worker(*_args, worker_ref=worker):
            cleanup_background_worker(self, worker_ref)

        for signal_name in ("finished", "search_results", "error"):
            signal = getattr(worker, signal_name, None)
            if signal:
                try:
                    signal.connect(release_worker)
                except Exception:
                    pass

        return worker

    def hideEvent(self, event):
        super().hideEvent(event)
        # 页面隐藏时尽量中断后台线程，减少挂起页面资源占用
        for value in list(getattr(self, "__dict__", {}).values()):
            if isinstance(value, QThread):
                stop_thread_safely(value, 300)
            elif isinstance(value, list):
                for v in value:
                    if isinstance(v, QThread):
                        stop_thread_safely(v, 200)
            elif isinstance(value, set):
                for v in list(value):
                    if isinstance(v, QThread):
                        stop_thread_safely(v, 200)
        if hasattr(self, "_refresh_worker") and isinstance(self._refresh_worker, QThread):
            stop_thread_safely(self._refresh_worker, 300)

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # --- Toolbar ---
        toolbar_widget = QWidget()
        toolbar_widget.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        toolbar_widget.setStyleSheet("""
            QWidget {
                background-color: #ffffff;
                border-bottom: 1px solid #f0f0f0;
            }
            QPushButton {
                background-color: transparent;
                border: none;
                border-radius: 6px;
                padding: 6px 12px;
                color: #555;
                font-family: "Segoe UI", "Microsoft YaHei", sans-serif;
                font-weight: 500;
            }
            QPushButton:hover {
                background-color: #f5f5f7;
                color: #000;
            }
            QPushButton:pressed {
                background-color: #e5e5ea;
            }
            QLineEdit {
                padding: 6px 10px;
                border: 1px solid #e0e0e0;
                border-radius: 15px; /* Pill shape */
                background-color: #f8f9fa;
                selection-background-color: #007aff;
            }
            QLineEdit:focus {
                border-color: #007aff;
                background-color: #ffffff;
            }
        """)
        toolbar = QVBoxLayout(toolbar_widget)
        toolbar.setContentsMargins(15, 8, 15, 8)
        toolbar.setSpacing(6)

        # 第一行只放筛选框和删除操作，让输入框在窄窗口中仍有足够空间。
        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        self.search_bar = QLineEdit()
        self.search_bar.setPlaceholderText("🔍 筛选动漫 / Galgame 资料库…")
        self.search_bar.setMinimumWidth(180)
        self.search_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.search_bar.textChanged.connect(self.filter_tree)
        top_row.addWidget(self.search_bar, 1)

        btn_del = QPushButton("🗑️ 移除")
        btn_del.setMinimumWidth(76)
        btn_del.setStyleSheet("""
            QPushButton { color: #ff3b30; }
            QPushButton:hover { background-color: #fff1f0; }
        """)
        btn_del.clicked.connect(self.remove_selected)
        top_row.addWidget(btn_del)

        self.btn_metadata_mode = QPushButton()
        self.btn_metadata_mode.setCheckable(True)
        self.btn_metadata_mode.setChecked(self.metadata_offline)
        self.btn_metadata_mode.setMinimumWidth(88)
        self.btn_metadata_mode.setToolTip(
            "离线时只检索和读取本地元数据缓存，不访问 Bangumi、VNDB 或 Ymgal"
        )
        self.btn_metadata_mode.toggled.connect(self.set_metadata_offline_mode)
        top_row.addWidget(self.btn_metadata_mode)
        self._update_metadata_mode_button()
        toolbar.addLayout(top_row)

        # 第二行可横向滚动。按钮保持可读宽度，不会因主窗口变窄而互相挤压。
        action_scroll = QScrollArea()
        action_scroll.setWidgetResizable(False)
        action_scroll.setFrameShape(QFrame.Shape.NoFrame)
        action_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        action_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        action_scroll.setFixedHeight(52)
        action_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.action_scroll = action_scroll
        actions_widget = QWidget()
        actions = QHBoxLayout(actions_widget)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)

        btn_scan = QPushButton("📂 扫描库")
        btn_scan.setToolTip("选择一个包含多个作品文件夹的目录进行扫描")
        btn_scan.clicked.connect(self.scan_mother_folder)
        actions.addWidget(btn_scan)

        btn_add = QPushButton("➕ 添加")
        btn_add.setToolTip("添加单个作品文件夹")
        btn_add.clicked.connect(self.add_single_folder)
        actions.addWidget(btn_add)

        btn_refresh = QPushButton("🔄 刷新")
        btn_refresh.setToolTip("重新检查所有文件夹的视频数量")
        btn_refresh.clicked.connect(self.refresh_all)
        actions.addWidget(btn_refresh)

        btn_auto_group = QPushButton("🧩 自动分组")
        btn_auto_group.setToolTip("尝试根据名称自动归类同系列动漫")
        btn_auto_group.clicked.connect(self.auto_group_items)
        actions.addWidget(btn_auto_group)

        btn_meta = QPushButton("☁️ 获取元数据")
        btn_meta.setToolTip("从 Bangumi、VNDB、Ymgal 或本地缓存更新当前作品")
        btn_meta.clicked.connect(self.fetch_metadata_for_selected)
        actions.addWidget(btn_meta)

        self.btn_refresh_library_metadata = QPushButton("🔗 刷新资料库")
        self.btn_refresh_library_metadata.setToolTip(
            "按每个作品已保存的来源关联，排队刷新整个资料库"
        )
        self.btn_refresh_library_metadata.clicked.connect(
            self.refresh_library_metadata
        )
        actions.addWidget(self.btn_refresh_library_metadata)

        btn_search = QPushButton("🔍 搜索条目")
        btn_search.setToolTip("搜索 Bangumi、VNDB、Ymgal 和本地缓存")
        btn_search.clicked.connect(lambda: self.show_advanced_search())
        actions.addWidget(btn_search)

        btn_calendar = QPushButton("📅 每日放送")
        btn_calendar.setToolTip("查看 Bangumi 每日动画放送列表")
        btn_calendar.clicked.connect(self.show_calendar)
        actions.addWidget(btn_calendar)

        btn_ranking = QPushButton("🏆 排行榜")
        btn_ranking.setToolTip("查看 Bangumi 动漫/游戏排行")
        btn_ranking.clicked.connect(self.show_ranking)
        actions.addWidget(btn_ranking)
        actions.addStretch()

        for button in actions_widget.findChildren(QPushButton):
            button.setMinimumHeight(34)
            button.setMinimumWidth(max(78, button.sizeHint().width()))
        actions_widget.setMinimumWidth(actions_widget.sizeHint().width())
        action_scroll.setWidget(actions_widget)
        toolbar.addWidget(action_scroll)

        layout.addWidget(toolbar_widget)

        # --- Main Content Splitter ---
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setHandleWidth(1)
        self.splitter.setStyleSheet("""
            QSplitter::handle {
                background-color: #e0e0e0;
            }
        """)
        layout.addWidget(self.splitter, 1)

        # --- Left: Tree Widget ---
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["作品列表", "路径", "媒体"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(0, 300)
        self.tree.setColumnWidth(2, 60)
        self.tree.setFrameShape(QTreeWidget.Shape.NoFrame)

        self.tree.setStyleSheet("""
            QTreeWidget {
                border: none;
                background-color: #fafafa;
                selection-background-color: #e3f2fd;
                selection-color: #1976d2;
                outline: none;
            }
            QHeaderView::section {
                background-color: #f0f0f0;
                padding: 8px;
                border: none;
                border-bottom: 1px solid #e0e0e0;
                font-weight: 600;
                color: #555;
                font-size: 12px;
            }
            QTreeWidget::item {
                padding: 6px;
                border-bottom: 1px solid #f5f5f5;
            }
            QTreeWidget::item:hover {
                background-color: #f0f0f0;
            }
            QTreeWidget::item:selected {
                background-color: #e3f2fd;
                color: #1976d2;
                font-weight: 500;
            }
        """)

        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.show_context_menu)
        self.tree.itemDoubleClicked.connect(self.on_item_double_click)
        self.tree.itemSelectionChanged.connect(self.on_selection_changed)

        self.splitter.addWidget(self.tree)

        # --- Right: Details Panel ---
        self.details_container = QWidget()
        self.details_container.setStyleSheet("""
            QWidget#DetailsContainer {
                background-color: white;
                border-left: 1px solid #e0e0e0;
            }
            QTabWidget::pane {
                border: none;
                background: white;
            }
            QTabWidget::tab-bar {
                alignment: left;
            }
            QTabBar::tab {
                background: transparent;
                border: none;
                border-bottom: 2px solid transparent;
                padding: 10px 16px;
                color: #666;
                font-weight: 500;
                margin: 0;
            }
            QTabBar::tab:hover {
                color: #1976d2;
                background-color: #f5f5f5;
            }
            QTabBar::tab:selected {
                color: #1976d2;
                border-bottom: 2px solid #1976d2;
                font-weight: bold;
            }
        """)
        self.details_container.setObjectName("DetailsContainer")
        self.details_layout = QVBoxLayout(self.details_container)
        self.details_layout.setContentsMargins(0, 0, 0, 0) # Tabs will handle margins

        self.tabs = QTabWidget()
        self.details_layout.addWidget(self.tabs)

        # 1. Overview Tab
        self.tab_overview = QWidget()
        self.setup_overview_tab()
        self.tabs.addTab(self.tab_overview, "概览")

        # 2. Characters Tab
        self.tab_chars = QWidget()
        self.setup_chars_tab()
        self.tabs.addTab(self.tab_chars, "角色")

        # 3. Staff Tab
        self.tab_staff = QWidget()
        self.setup_staff_tab()
        self.tabs.addTab(self.tab_staff, "制作人员")

        # 4. Episodes Tab
        self.tab_eps = QWidget()
        self.setup_eps_tab()
        self.tabs.addTab(self.tab_eps, "章节")

        # 5. Relations Tab
        self.tab_relations = QWidget()
        self.setup_relations_tab()
        self.tabs.addTab(self.tab_relations, "关联")

        # 6. Pilgrimage Tab
        self.tab_pilgrimage = QWidget()
        self.setup_pilgrimage_tab()
        self.tabs.addTab(self.tab_pilgrimage, "圣地巡礼")

        self.splitter.addWidget(self.details_container)
        self.splitter.setSizes([450, 550]) # Adjusted ratio
        self.splitter.setCollapsible(1, False)

        # --- Status Bar ---
        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #666; font-size: 12px; margin-left: 5px;")
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self.status_label.setMinimumHeight(24)
        layout.addWidget(self.status_label)

    def setup_overview_tab(self):
        layout = QHBoxLayout(self.tab_overview)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(20)

        # Left: Cover
        left_layout = QVBoxLayout()
        self.cover_label = QLabel("无封面")
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setMinimumSize(170, 240)
        self.cover_label.setMaximumSize(220, 310)
        self.cover_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.cover_label.setStyleSheet("background-color: #f0f0f0; border-radius: 8px; border: 1px solid #eee;")
        self.cover_label.setScaledContents(True)
        left_layout.addWidget(self.cover_label)

        # External Links below cover
        self.btn_bgm = QPushButton("在 Bangumi 查看")
        self.btn_bgm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_bgm.setStyleSheet("""
            QPushButton {
                background-color: #fbebf1;
                color: #f09199;
                border: none;
                border-radius: 15px;
                padding: 6px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #f8dce5;
            }
        """)
        self.btn_bgm.clicked.connect(lambda: self.open_web_link("bgm"))
        left_layout.addWidget(self.btn_bgm)
        left_layout.addStretch()

        layout.addLayout(left_layout)

        # Right: Info
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        right_content = QWidget()
        right_layout = QVBoxLayout(right_content)
        right_layout.setContentsMargins(0, 0, 10, 0) # Right margin for scrollbar
        right_layout.setSpacing(15)

        self.title_label = QLabel("请选择动漫")
        self.title_label.setWordWrap(True)
        self.title_label.setStyleSheet("font-size: 24px; font-weight: 700; color: #333; margin-bottom: 2px;")
        right_layout.addWidget(self.title_label)

        self.orig_title_label = QLabel("")
        self.orig_title_label.setStyleSheet("font-size: 14px; color: #888; font-style: italic; margin-bottom: 10px;")
        right_layout.addWidget(self.orig_title_label)

        # Info Grid with Card style
        info_card = QFrame()
        info_card.setStyleSheet(".QFrame { background-color: #f8f9fa; border-radius: 8px; padding: 10px; }")
        grid_layout = QVBoxLayout(info_card)
        grid = QGridLayout()
        grid.setVerticalSpacing(10)
        grid.setHorizontalSpacing(12)
        grid.setColumnStretch(1, 1)

        # Helper to style grid labels
        def add_label_pair(row, title, value_widget):
            lbl = QLabel(title)
            lbl.setStyleSheet("color: #777; font-weight: 600; font-size: 13px;")
            lbl.setMinimumWidth(66)
            grid.addWidget(lbl, row, 0)
            value_widget.setStyleSheet("color: #333; font-size: 13px;")
            value_widget.setWordWrap(True)
            grid.addWidget(value_widget, row, 1)

        self.score_label = QLabel("-")
        self.score_label.setStyleSheet("color: #ff9800; font-weight: 900; font-size: 20px;")
        add_label_pair(0, "评分", self.score_label)

        self.rank_label = QLabel("-")
        self.rank_label.setStyleSheet("color: #333; font-weight: bold; background-color: #e0e0e0; border-radius: 4px; padding: 2px 6px;")
        add_label_pair(1, "排名", self.rank_label)

        self.date_label = QLabel("-")
        add_label_pair(2, "发行日期", self.date_label)

        self.eps_label = QLabel("-")
        add_label_pair(3, "章节数量", self.eps_label)

        self.source_label = QLabel("-")
        add_label_pair(4, "资料来源", self.source_label)

        self.developer_label = QLabel("-")
        add_label_pair(5, "制作 / 开发", self.developer_label)

        self.platform_label = QLabel("-")
        add_label_pair(6, "平台 / 语言", self.platform_label)

        grid_layout.addLayout(grid)
        right_layout.addWidget(info_card)

        # Tags Section with clickable badges
        tags_section = QWidget()
        tags_section_layout = QVBoxLayout(tags_section)
        tags_section_layout.setContentsMargins(0, 5, 0, 5)
        tags_section_layout.setSpacing(8)

        tags_header = QHBoxLayout()
        lbl = QLabel("🏷️ 标签")
        lbl.setStyleSheet("color: #333; font-weight: 600; font-size: 14px;")
        tags_header.addWidget(lbl)
        tags_header.addStretch()
        tags_section_layout.addLayout(tags_header)

        # Flow container for tag buttons
        self.tags_flow_container = QWidget()
        self.tags_flow_layout = QHBoxLayout(self.tags_flow_container)
        self.tags_flow_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_flow_layout.setSpacing(8)

        # We'll use a wrap-capable widget
        self.tags_scroll = QScrollArea()
        self.tags_scroll.setWidgetResizable(True)
        self.tags_scroll.setMinimumHeight(100)
        self.tags_scroll.setMaximumHeight(150)
        self.tags_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tags_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tags_scroll.setStyleSheet("""
            QScrollArea { border: none; background: transparent; }
            QScrollArea > QWidget > QWidget { background: transparent; }
            QScrollBar:vertical { width: 6px; background: #f0f0f0; border-radius: 3px; }
            QScrollBar::handle:vertical { background: #c0c0c0; border-radius: 3px; min-height: 20px; }
        """)

        self.tags_widget = QWidget()
        self.tags_widget.setStyleSheet("background: transparent;")
        # Use grid layout for tags
        self.tags_grid = QGridLayout(self.tags_widget)
        self.tags_grid.setContentsMargins(0, 0, 0, 0)
        self.tags_grid.setSpacing(6)

        self.tags_scroll.setWidget(self.tags_widget)
        tags_section_layout.addWidget(self.tags_scroll)

        # Keep tags_label for compatibility but hide it
        self.tags_label = QLabel("-")
        self.tags_label.setVisible(False)

        right_layout.addWidget(tags_section)

        right_layout.addSpacing(5)

        lbl_summary = QLabel("简介")
        lbl_summary.setStyleSheet("color: #333; font-weight: 700; font-size: 16px; margin-bottom: 5px;")
        right_layout.addWidget(lbl_summary)

        self.summary_text = QLabel("暂无简介")
        self.summary_text.setWordWrap(True)
        self.summary_text.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.summary_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary_text.setStyleSheet("""
            background-color: #fff;
            color: #444;
            padding: 0px;
            font-size: 14px;
            line-height: 1.6;
        """)
        right_layout.addWidget(self.summary_text)

        right_layout.addStretch()

        right_scroll.setWidget(right_content)
        layout.addWidget(right_scroll)

        # ==================== 开始复制 ====================

    def setup_chars_tab(self):
        layout = QVBoxLayout(self.tab_chars)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(0)

        # 1. 创建一个滚动区域
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        # 2. 创建一个容器QWidget来存放所有卡片
        self.chars_container = QWidget()

        # 使用可变列数网格。详情面板变窄时减少列数，卡片不会被压扁。
        self.chars_grid = QGridLayout(self.chars_container)
        self.chars_grid.setSpacing(15)
        self.chars_grid.setContentsMargins(0, 0, 0, 0)
        self.chars_grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        # 4. 将容器放入滚动区域
        scroll_area.setWidget(self.chars_container)


        # 5. 将滚动区域添加到Tab页
        layout.addWidget(scroll_area)

    # ==================== 结束复制 ====================

    def setup_staff_tab(self):
        layout = QVBoxLayout(self.tab_staff)
        self.staff_list = QListWidget()
        self.staff_list.itemDoubleClicked.connect(self.show_person_details) # Connect Signal
        layout.addWidget(self.staff_list)

    def setup_eps_tab(self):
        layout = QVBoxLayout(self.tab_eps)
        self.eps_list = QTreeWidget()
        self.eps_list.setHeaderLabels(["类型", "章节", "标题", "对应文件"])
        self.eps_list.setColumnWidth(0, 60)
        self.eps_list.setColumnWidth(1, 60)
        self.eps_list.itemDoubleClicked.connect(self.show_episode_details)
        layout.addWidget(self.eps_list)

    def setup_relations_tab(self):
        layout = QVBoxLayout(self.tab_relations)
        self.relations_list = QListWidget()
        self.relations_list.itemDoubleClicked.connect(self.on_relation_clicked)
        layout.addWidget(self.relations_list)

    def setup_pilgrimage_tab(self):
        layout = QVBoxLayout(self.tab_pilgrimage)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)

        # Info Header
        info_widget = QWidget()
        self.pilgrimage_info_layout = QHBoxLayout(info_widget)
        self.pilgrimage_info_layout.setContentsMargins(0,0,0,0)

        self.lbl_city = QLabel("请选择动漫")
        self.lbl_city.setStyleSheet("font-weight: bold; font-size: 14px; color: #02a7bd;")
        self.pilgrimage_info_layout.addWidget(self.lbl_city)
        self.pilgrimage_info_layout.addStretch()

        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet("color: #666;")
        self.pilgrimage_info_layout.addWidget(self.lbl_count)

        layout.addWidget(info_widget)

        # Points List
        self.pilgrimage_list = QListWidget()
        self.pilgrimage_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pilgrimage_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.pilgrimage_list.setStyleSheet("""
            QListWidget { border: 1px solid #eee; border-radius: 4px; background-color: #fcfcfc; }
            QListWidget::item { padding: 8px; border-bottom: 1px solid #eee; color: #444; }
        """)
        self.pilgrimage_list.itemDoubleClicked.connect(self.on_pilgrimage_item_clicked)
        layout.addWidget(self.pilgrimage_list)

        # Map Button
        self.btn_map = QPushButton("🗺️ 查看巡礼地图 (Anitabi)")
        self.btn_map.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_map.setStyleSheet("""
            QPushButton {
                background-color: #02a7bd; color: white; border: none; 
                border-radius: 4px; padding: 10px; font-weight: bold; font-size: 14px;
            }
            QPushButton:hover { background-color: #028a9b; }
            QPushButton:disabled { background-color: #cccccc; }
        """)
        self.btn_map.clicked.connect(self.open_current_anitabi_map)
        self.btn_map.setEnabled(False)
        layout.addWidget(self.btn_map)

    def on_pilgrimage_item_clicked(self, item):
        data = item.data(Qt.ItemDataRole.UserRole)
        if data and 'originURL' in data:
            import webbrowser
            webbrowser.open(data['originURL'])

    def open_current_anitabi_map(self):
        if hasattr(self, 'current_pilgrimage_data') and self.current_pilgrimage_data:
            sid = self.current_pilgrimage_data.get('id')
            if sid:
                url = f"https://anitabi.cn/map?bangumiId={sid}"
                import webbrowser
                webbrowser.open(url)

    def show_char_details_from_card(self, card_widget):
        """从自定义的CharacterCardWidget获取数据并显示详情"""
        data = card_widget.character_data
        self.show_char_details(data)

    def show_char_details(self, data):
        # data 现在是一个字典，而不是 QListWidgetItem
        if not data or 'id' not in data:
            return

        cid = data['id']
        char_name = data.get('name', '')

        # Check cache first
        cached_data = CharacterCache.get(cid)

        dialog = DetailDialog(self, f"角色详情: {char_name}")

        if cached_data:
            logger.info(f"Loaded character {cid} from cache")
            dialog.set_content(cached_data)
        else:
            # Start worker
            dialog.set_loading_state()
            self.detail_worker = self._track_background_worker(MetadataWorker("", mode='fetch_character', subject_id=cid))
            self.detail_worker.finished.connect(lambda res: self.on_char_fetched(cid, res, dialog))
            self.detail_worker.error.connect(lambda e: self.status_label.setText(f"获取角色详情失败: {e}"))
            self.detail_worker.start()

        dialog.exec()

    def on_char_fetched(self, cid, result, dialog):
        CharacterCache.set(cid, result) # Cache it
        dialog.set_content(result)

    def show_person_details(self, item):
         data = item.data(Qt.ItemDataRole.UserRole)
         if not data or 'id' not in data:
             return

         dialog = DetailDialog(self, f"人物详情: {data.get('name','')}")

         self.detail_worker = self._track_background_worker(MetadataWorker("", mode='fetch_person', subject_id=data['id']))
         self.detail_worker.finished.connect(dialog.set_content)
         self.detail_worker.error.connect(lambda e: self.status_label.setText(f"获取人物详情失败: {e}"))
         self.detail_worker.start()

         dialog.exec()

    def show_episode_details(self, item, column):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data or 'id' not in data:
            return

        ep_id = data['id']
        ep_name = data.get('name_cn') or data.get('name') or f"章节 {data.get('sort')}"

        # Simple dialog or leverage DetailDialog?
        # Episode details are simpler: Summary, AirDate, Duration.
        # Let's use a specialized simple dialog.

        # Start worker first
        self.status_label.setText(f"获取章节信息: {ep_name}...")
        self.ep_worker = self._track_background_worker(MetadataWorker("", mode='fetch_episode', subject_id=ep_id))
        self.ep_worker.finished.connect(lambda res: self.show_episode_dialog(ep_name, res))
        self.ep_worker.error.connect(lambda e: self.status_label.setText(f"获取章节失败: {e}"))
        self.ep_worker.start()

    def on_relation_clicked(self, item):
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data or 'id' not in data:
            return

        sid = data['id']
        name = data.get('name_cn') or data.get('name') or "未知条目"

        # Reuse DetailDialog for subject details
        dialog = DetailDialog(self, f"关联详情: {name}")

        # Check SubjectCache
        cached_data = SubjectCache.get(sid)
        if cached_data:
            logger.info(f"Loaded subject {sid} from cache")
            dialog.set_content(cached_data)
        else:
            dialog.set_loading_state()
            # Use existing MetadataWorker to fetch by ID (returns main panel format)
            self.relation_worker = self._track_background_worker(MetadataWorker("", mode='fetch_by_id', subject_id=sid))
            self.relation_worker.finished.connect(lambda res: self.on_relation_fetched(sid, dialog, res))
            self.relation_worker.error.connect(lambda e: dialog.summary_text.setHtml(f"<p style='color:red;'>获取失败: {e}</p>"))
            self.relation_worker.start()

        dialog.exec()

    def on_relation_fetched(self, sid, dialog, result):
        # Convert main panel result to DetailDialog format
        # This formatting logic should be consistent with what we save to cache
        details = {
            'name_cn': result.get('title_cn'),
            'name': result.get('title_orig'),
            'summary': result.get('meta_summary'),
            'images': {'large': result.get('meta_cover')},
        }

        # Construct infobox for subject
        infobox = []
        date_label = "放送开始" if result.get("media_kind") == "anime" else "发行日期"
        if result.get('meta_date'): infobox.append({'key': date_label, 'value': result['meta_date']})
        if result.get('meta_eps'): infobox.append({'key': '话数', 'value': str(result['meta_eps'])})
        scores = result.get("meta_scores") or {}
        if scores:
            for source, score_data in scores.items():
                if not isinstance(score_data, dict) or not score_data.get("score"):
                    continue
                score_text = str(score_data["score"])
                if score_data.get("votes"):
                    score_text += f"（{score_data['votes']}票）"
                infobox.append({
                    "key": f"{str(source).upper() if str(source).lower() == 'vndb' else str(source).title()} 评分",
                    "value": score_text,
                })
        elif result.get('meta_score'):
            infobox.append({'key': '评分', 'value': f"{result['meta_score']}"})
        if result.get('meta_rank'): infobox.append({'key': '排名', 'value': f"#{result['meta_rank']}"})
        if result.get("meta_developer"):
            infobox.append({"key": "制作 / 开发", "value": result["meta_developer"]})
        if result.get("meta_platforms"):
            infobox.append({"key": "平台", "value": "、".join(result["meta_platforms"])})
        if result.get("meta_languages"):
            infobox.append({"key": "语言", "value": "、".join(result["meta_languages"])})
        if result.get("source_refs"):
            infobox.append({
                "key": "来源关联",
                "value": "、".join(
                    f"{source}:{source_id}"
                    for source, source_id in result["source_refs"].items()
                ),
            })

        details['infobox'] = infobox

        data = {
            'type': 'subject_details',
            'details': details,
            'characters': result.get('meta_characters', []),
            'staff': result.get('meta_staff', []),
            'relations': result.get('meta_relations', [])
        }

        # Save to cache
        if result.get('bgm_id'):
            SubjectCache.set(result['bgm_id'], data)

        dialog.set_content(data)

    def show_calendar(self):
        try:
            dialog = CalendarDialog(self)
            dialog.set_loading_state()

            # Ensure we create a new worker instance every time
            self.cal_worker = self._track_background_worker(MetadataWorker("", mode='fetch_calendar'))

            # Use safe robust connection with try/catch inside parsing
            self.cal_worker.finished.connect(lambda res: self._safe_set_calendar_content(dialog, res))

            # Properly handle errors without crashing
            self.cal_worker.error.connect(lambda e: self._safe_calendar_error(dialog, e))

            self.cal_worker.start()
            dialog.exec()
        except Exception as e:
            logger.error(f"Error launching calendar: {e}")
            QMessageBox.critical(self, "错误", f"无法启动每日放送功能: {e}")

    def _safe_set_calendar_content(self, dialog, result):
        try:
            if dialog and dialog.isVisible():
                dialog.set_content(result)
        except Exception as e:
            logger.error(f"Error parsing calendar data: {e}")
            if dialog:
                QMessageBox.warning(dialog, "显示错误", f"解析数据时出错: {e}")

    def _safe_calendar_error(self, dialog, error_msg):
        try:
            if dialog:
                QMessageBox.warning(dialog, "获取失败", f"无法获取每日放送表: {error_msg}")
                # Ideally clear loading state or show empty
        except Exception:
            pass

    def show_ranking(self):
        # Ranking Selector Dialog
        menu = QMenu(self)

        # We can implement a direct link opener or a small dialog
        # A menu is cleaner for just links

        action_anime = QAction("动画排行榜", self)
        action_anime.triggered.connect(lambda: self.open_browser("https://bgm.tv/anime/browser?sort=rank"))
        menu.addAction(action_anime)

        action_book = QAction("书籍排行榜", self)
        action_book.triggered.connect(lambda: self.open_browser("https://bgm.tv/book/browser?sort=rank"))
        menu.addAction(action_book)

        action_music = QAction("音乐排行榜", self)
        action_music.triggered.connect(lambda: self.open_browser("https://bgm.tv/music/browser?sort=rank"))
        menu.addAction(action_music)

        action_game = QAction("游戏排行榜", self)
        action_game.triggered.connect(lambda: self.open_browser("https://bgm.tv/game/browser?sort=rank"))
        menu.addAction(action_game)

        action_real = QAction("三次元排行榜", self)
        action_real.triggered.connect(lambda: self.open_browser("https://bgm.tv/real/browser?sort=rank"))
        menu.addAction(action_real)

        # Show menu at button position
        # Find the button
        sender = self.sender()
        if isinstance(sender, QPushButton):
            menu.exec(sender.mapToGlobal(sender.rect().bottomLeft()))

    def open_browser(self, url):
        import webbrowser
        webbrowser.open(url)

    def show_episode_dialog(self, title, result):
        details = result.get('details', {})
        desc = details.get('desc', '暂无简介')
        airdate = details.get('airdate', '未知')
        duration = details.get('duration', '未知')
        name = details.get('name', '')
        name_cn = details.get('name_cn', '')

        content = f"""
        <h3>{name_cn}</h3>
        <h4>{name}</h4>
        <p><b>放送日期:</b> {airdate}</p>
        <p><b>时长:</b> {duration}</p>
        <hr>
        <p>{desc}</p>
        """

        dialog = QDialog(self)
        dialog.setWindowTitle(f"章节详情 - {title}")
        dialog.resize(500, 400)
        layout = QVBoxLayout(dialog)

        browser = QTextBrowser()
        browser.setHtml(content)
        layout.addWidget(browser)

        dialog.exec()

    def load_data(self):
        logger.debug(f"Loading data from {self.data_file}")
        if os.path.exists(self.data_file):
            try:
                with open(self.data_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)

                validated_data = []
                migrated_changed = False
                if isinstance(data, list):
                    for item in data:
                        migrated = migrate_anime_folder_record(item)
                        if migrated is not None:
                            validated_data.append(migrated)
                            migrated_changed = migrated_changed or migrated != item
                        else:
                            logger.warning(f"Skipping invalid data item: {item}")

                self.folders = validated_data
                logger.info(f"Loaded {len(self.folders)} folders successfully")
                if migrated_changed:
                    self.save_data()

            except Exception as e:
                logger.error(f"Error loading data: {e}", exc_info=True)
                self.folders = []
        else:
            self.folders = []
        self.refresh_tree()

    def save_data(self):
        try:
            temp_file = self.data_file + ".tmp"
            with open(temp_file, 'w', encoding='utf-8') as f:
                json.dump(self.folders, f, ensure_ascii=False, indent=4)

            replace_data_file_atomically(temp_file, self.data_file)
        except Exception as e:
            logger.error(f"Error saving data: {e}", exc_info=True)
            QMessageBox.critical(self, "错误", f"保存数据失败: {e}")

    def refresh_tree(self):
        # Block signals during tree updates to prevent selection handlers from reading half-updated nodes
        selected_paths = set()
        for item in self.tree.selectedItems():
            if item.parent() is None:
                continue
            path_text = item.text(1)
            if path_text:
                selected_paths.add(os.path.normpath(path_text).lower())

        self.tree.blockSignals(True)
        self.tree.setUpdatesEnabled(False)
        try:
            # Group data
            groups = {}
            for folder in self.folders:
                g_name = folder.get('group', DEFAULT_GROUP)
                if g_name not in groups:
                    groups[g_name] = []
                groups[g_name].append(folder)

            desired_group_names = list(groups.keys())
            desired_item_keys = set()

            # Build/Update Tree incrementally
            for group_index, g_name in enumerate(desired_group_names):
                folders = groups[g_name]
                group_item = self._tree_group_cache.get(g_name)
                if group_item is None:
                    group_item = QTreeWidgetItem()
                    self._tree_group_cache[g_name] = group_item

                group_item.setText(0, g_name)
                group_item.setIcon(0, QIcon("assets/icons/folder_group.png")) # Fallback icon handling needed usually
                # Set bold font for group
                font = group_item.font(0)
                font.setBold(True)
                group_item.setFont(0, font)
                group_item.setFlags(group_item.flags() & ~Qt.ItemFlag.ItemIsSelectable) # Optional: make group unselectable? usually selectable is fine

                current_group_row = self.tree.indexOfTopLevelItem(group_item)
                if current_group_row == -1:
                    self.tree.insertTopLevelItem(group_index, group_item)
                elif current_group_row != group_index:
                    moved_group = self.tree.takeTopLevelItem(current_group_row)
                    self.tree.insertTopLevelItem(group_index, moved_group)

                for child_index, folder in enumerate(folders):
                    path_key = os.path.normpath(folder.get('path', '')).lower()
                    if not path_key:
                        continue
                    desired_item_keys.add(path_key)

                    item = self._tree_item_cache.get(path_key)
                    if item is None:
                        item = QTreeWidgetItem()
                        self._tree_item_cache[path_key] = item

                    item.setText(0, folder['name'])
                    item.setText(1, folder['path'])
                    item.setText(2, str(folder.get('count', 0)))
                    item.setToolTip(1, folder['path'])
                    item.setData(0, Qt.ItemDataRole.UserRole, folder)

                    current_parent = item.parent()
                    if current_parent is not group_item:
                        if current_parent is not None:
                            old_index = current_parent.indexOfChild(item)
                            if old_index != -1:
                                current_parent.takeChild(old_index)
                        elif self.tree.indexOfTopLevelItem(item) != -1:
                            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
                        group_item.addChild(item)

                    current_child_index = group_item.indexOfChild(item)
                    if current_child_index != child_index:
                        moved_item = group_item.takeChild(current_child_index)
                        group_item.insertChild(child_index, moved_item)

                # Remove stale children under this group
                stale_children = []
                for i in range(group_item.childCount()):
                    child = group_item.child(i)
                    child_path = os.path.normpath(child.text(1)).lower() if child.text(1) else ""
                    if child_path and child_path not in desired_item_keys:
                        stale_children.append(child)

                for child in stale_children:
                    idx = group_item.indexOfChild(child)
                    if idx != -1:
                        group_item.takeChild(idx)

                group_item.setExpanded(True)

            # Remove stale groups
            stale_groups = set(self._tree_group_cache.keys()) - set(desired_group_names)
            for g_name in stale_groups:
                stale_group = self._tree_group_cache.pop(g_name, None)
                if stale_group is None:
                    continue
                stale_index = self.tree.indexOfTopLevelItem(stale_group)
                if stale_index != -1:
                    self.tree.takeTopLevelItem(stale_index)

            # Remove stale folder item cache keys
            stale_item_keys = set(self._tree_item_cache.keys()) - desired_item_keys
            for key in stale_item_keys:
                self._tree_item_cache.pop(key, None)

            self.status_label.setText(f"共管理 {len(self.folders)} 个作品文件夹")
        finally:
            self.tree.setUpdatesEnabled(True)
            self.tree.blockSignals(False)

        # Restore selection when possible
        if selected_paths:
            self.tree.clearSelection()
            for path_key in selected_paths:
                item = self._tree_item_cache.get(path_key)
                if item:
                    item.setSelected(True)

        self.filter_tree(self.search_bar.text())
        self.on_selection_changed()

    def filter_tree(self, text):
        search_text = text.lower()
        root = self.tree.invisibleRootItem()
        child_count = root.childCount()

        for i in range(child_count):
            group_item = root.child(i)
            group_visible = False

            for j in range(group_item.childCount()):
                item = group_item.child(j)
                name = item.text(0).lower()
                path = item.text(1).lower()

                if not search_text or search_text in name or search_text in path:
                    item.setHidden(False)
                    group_visible = True
                else:
                    item.setHidden(True)

            group_item.setHidden(not group_visible)
            if group_visible and search_text:
                group_item.setExpanded(True)

    def count_videos(self, folder_path):
        count = 0
        if not os.path.exists(folder_path): return 0
        try:
            for root, dirs, files in os.walk(folder_path):
                for file in files:
                    if os.path.splitext(file)[1].lower() in VIDEO_EXTENSIONS:
                        count += 1
        except Exception: pass
        return count

    def scan_mother_folder(self):
        dir_path = QFileDialog.getExistingDirectory(self, "选择母文件夹")
        if not dir_path: return

        self.status_label.setText(f"扫描 {dir_path}...")

        existing_paths = {os.path.normpath(f['path']).lower() for f in self.folders}

        try:
            new_entries = discover_mother_folder_entries(dir_path, existing_paths)
        except Exception as e:
            QMessageBox.critical(self, "Error", str(e))
            return

        added = len(new_entries)
        if new_entries:
            self.folders.extend(new_entries)

        self.save_data()
        self.refresh_tree()
        if new_entries:
            added_paths = {os.path.normpath(entry['path']).lower() for entry in new_entries}
            self.status_label.setText(f"新增 {added} 个候选文件夹，正在后台统计视频数量...")
            self._scan_worker = self._track_background_worker(FolderCountWorker(new_entries))
            self._scan_worker.finished.connect(
                lambda counts, paths=added_paths: self._on_scan_mother_counts_finished(counts, paths)
            )
            self._scan_worker.start()
        QMessageBox.information(self, "扫描完成", f"新增 {added} 个候选文件夹，视频数量将在后台刷新")

    def _on_scan_mother_counts_finished(self, counts_by_path, added_paths):
        self._on_refresh_all_finished(counts_by_path)
        normalized_counts = {
            os.path.normpath(path).lower(): count
            for path, count in counts_by_path.items()
            if path
        }
        before = len(self.folders)
        self.folders = [
            folder for folder in self.folders
            if (
                os.path.normpath(folder.get('path', '')).lower() not in added_paths
                or normalized_counts.get(os.path.normpath(folder.get('path', '')).lower(), 0) > 0
            )
        ]
        removed = before - len(self.folders)
        if removed:
            self.save_data()
            self.refresh_tree()
        self.status_label.setText(f"母文件夹扫描完成，移除 {removed} 个无视频文件夹")

    def add_single_folder(self):
        last_path = StateManager().get_last_path("anime_single")
        dir_path = QFileDialog.getExistingDirectory(self, "选择动漫文件夹", last_path)
        if not dir_path: return

        StateManager().set_last_path("anime_single", dir_path)

        full_path = dir_path.replace('\\', '/')
        if any(os.path.normpath(f['path']).lower() == os.path.normpath(full_path).lower() for f in self.folders):
            QMessageBox.warning(self, "重复", "该文件夹已存在")
            return

        self.folders.append({
            'name': os.path.basename(full_path),
            'path': full_path,
            'count': self.count_videos(full_path),
            'group': DEFAULT_GROUP,
            'media_kind': 'auto',
            'source_refs': {},
        })
        self.save_data()
        self.refresh_tree()

    def _update_metadata_mode_button(self):
        if not hasattr(self, "btn_metadata_mode"):
            return
        if self.btn_metadata_mode.isChecked():
            self.btn_metadata_mode.setText("📴 离线")
            self.btn_metadata_mode.setStyleSheet(
                "QPushButton { color: #b54708; background: #fff7ed; }"
            )
        else:
            self.btn_metadata_mode.setText("🌐 在线")
            self.btn_metadata_mode.setStyleSheet("")

    def set_metadata_offline_mode(self, enabled):
        self.metadata_offline = bool(enabled)
        self.metadata_manager.set_offline_mode(self.metadata_offline)
        state = StateManager()
        state._state[ANIME_METADATA_OFFLINE_STATE_KEY] = self.metadata_offline
        state.save_state()
        self._update_metadata_mode_button()
        self.status_label.setText(
            "元数据已切换为离线缓存模式"
            if self.metadata_offline
            else "元数据已切换为在线模式"
        )

    def fetch_metadata_for_selected(self):
        selected_items = self.tree.selectedItems()
        if not selected_items:
            QMessageBox.information(self, "提示", "请先选择一个动漫文件夹")
            return

        # Prefer the first selected item that is actually a folder (has parent)
        # Groups have no parent usually, unless nested. Here groups are top level.
        target_item = None
        for item in selected_items:
            if item.parent() is not None:
                target_item = item
                break

        if not target_item:
             QMessageBox.information(self, "提示", "请选择具体的动漫文件夹（而非分组）")
             return

        self.fetch_metadata_for_item(target_item)

    def remove_selected(self):
        selected_items = self.tree.selectedItems()
        folders_to_remove = []
        for item in selected_items:
            # Ignore group items (which don't have user data usually, or we verify parent)
            if item.parent() is None: continue

            folder_data = item.data(0, Qt.ItemDataRole.UserRole)
            if folder_data:
                folders_to_remove.append(folder_data)

        if not folders_to_remove: return

        if QMessageBox.question(self, "确认", f"移除选中的 {len(folders_to_remove)} 个文件夹?",
                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:

            # Remove from list
            for f in folders_to_remove:
                if f in self.folders:
                    self.folders.remove(f)

            self.save_data()
            self.refresh_tree()

    def refresh_all(self):
        if hasattr(self, "_refresh_worker") and isinstance(self._refresh_worker, QThread) and self._refresh_worker.isRunning():
            return
        self.status_label.setText("刷新中...")
        self._refresh_worker = FolderCountWorker(self.folders)
        self._refresh_worker.finished.connect(self._on_refresh_all_finished)
        self._refresh_worker.start()

    def _iter_tree_folder_items(self):
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            group_item = root.child(i)
            for j in range(group_item.childCount()):
                yield group_item.child(j)

    def _on_refresh_all_finished(self, counts_by_path):
        normalized_counts = {}
        for path, count in counts_by_path.items():
            if not path:
                continue
            normalized_counts[os.path.normpath(path).lower()] = count

        tree_path_items = {}
        for item in self._iter_tree_folder_items():
            path_text = item.text(1)
            if path_text:
                tree_path_items[os.path.normpath(path_text).lower()] = item

        changed = False
        for f in self.folders:
            path = f.get('path')
            if not path:
                continue
            path_key = os.path.normpath(path).lower()
            if path_key in normalized_counts:
                new_count = normalized_counts[path_key]
                if f.get('count', 0) != new_count:
                    f['count'] = new_count
                    changed = True
                tree_item = tree_path_items.get(path_key)
                if tree_item and tree_item.text(2) != str(new_count):
                    tree_item.setText(2, str(new_count))

        self.save_data()
        self.status_label.setText("就绪")

    def auto_group_items(self):
        reply = QMessageBox.question(self, "自动分组", "是否尝试根据动漫名称自动归类？\n(这将根据名称相似度创建新分组)",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes: return

        import re
        count = 0

        # Helper to extract series key
        def get_series_key(name):
            cleaned = clean_anime_name(name)
            # Remove Season identifiers
            # "Season 1", "S1", "2nd Season", "2nd"
            s = re.sub(r'\b(Season|S)\s*\d+', '', cleaned, flags=re.IGNORECASE)
            s = re.sub(r'\b\d+(st|nd|rd|th)(\s*Season)?', '', s, flags=re.IGNORECASE)
            s = re.sub(r'\sII\s|\sIII\s|\sIV\s', ' ', s) # Roman numerals surrounded by space
            # Remove trailing numbers
            s = re.sub(r'\s\d+$', '', s)
            return s.strip()

        # Map series_key -> list of folder_data
        groups_map = {}
        for f in self.folders:
            key = get_series_key(f['name'])
            if not key: continue
            if len(key) < 2: continue

            if key not in groups_map: groups_map[key] = []
            groups_map[key].append(f)

        for key, items in groups_map.items():
            # Only group if multiple items found for the same series Key
            if len(items) > 1:
                for item in items:
                    # Update group if it is currently default or we want to force update?
                    # Let's assume we update everything to the detected series key
                    if item.get('group') != key:
                        item['group'] = key
                        count += 1

        if count > 0:
            self.save_data()
            self.refresh_tree()
            QMessageBox.information(self, "完成", f"已自动归类 {count} 个项目")
        else:
            QMessageBox.information(self, "提示", "未发现可合并的同系列项目 (需 > 1 个)")

    def show_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        if not item: return

        menu = QMenu()

        if item.parent() is None:
            # Group Item
            rename_group_action = QAction("重命名分组", self)
            rename_group_action.triggered.connect(lambda: self.rename_group(item))
            menu.addAction(rename_group_action)
        else:
            # Folder Item
            open_action = QAction("打开文件夹", self)
            open_action.triggered.connect(lambda: self.open_folder(item))
            menu.addAction(open_action)

            fetch_action = QAction("搜索并更新元数据（多来源）", self)
            fetch_action.setIcon(QIcon("assets/icons/cloud_download.png")) # Optional
            fetch_action.triggered.connect(lambda: self.fetch_metadata_for_item(item))
            menu.addAction(fetch_action)

            folder_data = item.data(0, Qt.ItemDataRole.UserRole) or {}
            manage_sources_action = QAction("管理来源关联…", self)
            manage_sources_action.triggered.connect(
                lambda: self.manage_source_links(item)
            )
            menu.addAction(manage_sources_action)
            if len(folder_data.get("source_refs") or {}) > 1:
                refresh_sources_action = QAction("刷新已关联的全部来源", self)
                refresh_sources_action.triggered.connect(
                    lambda: self.refresh_linked_sources(item)
                )
                menu.addAction(refresh_sources_action)

            menu.addSeparator()

            rename_action = QAction("重命名动漫 (修改文件夹名)", self)
            rename_action.triggered.connect(lambda: self.rename_folder(item))
            menu.addAction(rename_action)

            move_action = QAction("移动到分组...", self)
            move_action.triggered.connect(lambda: self.move_to_group([item]))
            menu.addAction(move_action)

            refresh_action = QAction("刷新此文件夹", self)
            refresh_action.triggered.connect(lambda: self.refresh_single_item(item))
            menu.addAction(refresh_action)

            menu.addSeparator()
            remove_action = QAction("移除", self)
            remove_action.triggered.connect(self.remove_selected)
            menu.addAction(remove_action)

        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def on_item_double_click(self, item, column):
        if item.parent(): # Is a file item
            self.open_folder(item)

    def open_folder(self, item):
        path = item.text(1)
        if os.path.exists(path):
            if not ShellGateway.open_folder(path):
                QApplication.clipboard().setText(path)
                QMessageBox.warning(self, "提示", "Explorer 暂时不可用，路径已复制到剪贴板。")
        else:
            QMessageBox.warning(self, "Error", "Path not found")

    def rename_folder(self, item):
        old_path = item.text(1)
        old_name = item.text(0)
        parent_dir = os.path.dirname(old_path)

        new_name, ok = QInputDialog.getText(self, "重命名", "请输入新名称:", text=old_name)
        if ok and new_name and new_name != old_name:
            new_path = os.path.join(parent_dir, new_name).replace('\\', '/')

            try:
                os.rename(old_path, new_path)
                # Update item text and data
                item.setText(0, new_name)
                item.setText(1, new_path)

                # Update internal data
                folder_data = item.data(0, Qt.ItemDataRole.UserRole)
                folder_data['name'] = new_name
                folder_data['path'] = new_path
                self.save_data()

            except Exception as e:
                QMessageBox.critical(self, "Error", f"Failed to rename: {e}")

    def rename_group(self, item):
        old_group = item.text(0)
        new_group, ok = QInputDialog.getText(self, "重命名分组", "新分组名称:", text=old_group)
        if ok and new_group and new_group != old_group:
            # Update all items belonging to this group
            for f in self.folders:
                if f.get('group') == old_group:
                    f['group'] = new_group
            self.save_data()
            self.refresh_tree()

    def move_to_group(self, items):
        # Collect unique existing groups
        existing_groups = sorted(list(set(f.get('group', DEFAULT_GROUP) for f in self.folders)))

        dialog = QDialog(self)
        dialog.setWindowTitle("移动到分组")
        layout = QVBoxLayout(dialog)

        combo = QComboBox()
        combo.setEditable(True)
        combo.addItems(existing_groups)
        layout.addWidget(QLabel("选择或输入新分组:"))
        layout.addWidget(combo)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            new_group = combo.currentText().strip()
            if not new_group: new_group = DEFAULT_GROUP

            for item in items:
                folder_data = item.data(0, Qt.ItemDataRole.UserRole)
                if folder_data:
                    folder_data['group'] = new_group

            self.save_data()
            self.refresh_tree()

    def refresh_single_item(self, item):
        path = item.text(1)
        count = self.count_videos(path)
        item.setText(2, str(count))

        folder_data = item.data(0, Qt.ItemDataRole.UserRole)
        folder_data['count'] = count
        self.save_data()

    def on_selection_changed(self):
        items = self.tree.selectedItems()
        if not items or len(items) > 1 or items[0].parent() is None:
            self.clear_details_panel()
            self.current_selected_data = None
            return

        item = items[0]
        data = item.data(0, Qt.ItemDataRole.UserRole)
        self.current_selected_data = data
        self.update_details_panel(data)

    def open_web_link(self, platform_key):
        if not hasattr(self, 'current_selected_data') or not self.current_selected_data:
            return

        data = self.current_selected_data
        url = ""
        external_urls = data.get("external_urls") or []
        if external_urls and isinstance(external_urls[0], dict):
            url = external_urls[0].get("url") or ""
        source_refs = data.get("source_refs") or {}
        primary_source = str(data.get("primary_source") or "").casefold()
        if not url and primary_source == "bangumi" and source_refs.get("bangumi"):
            url = f"https://bgm.tv/subject/{source_refs['bangumi']}"
        elif not url and primary_source == "vndb" and source_refs.get("vndb"):
            url = f"https://vndb.org/{source_refs['vndb']}"

        if url:
             import webbrowser
             webbrowser.open(url)

    def clear_details_panel(self):
        self.title_label.setText("选择作品查看详情")
        self.orig_title_label.setText("")
        self.summary_text.setText("暂无简介")
        self.score_label.setText("-")
        self.rank_label.setText("-")
        self.date_label.setText("-")
        self.eps_label.setText("-")
        self.source_label.setText("-")
        self.developer_label.setText("-")
        self.platform_label.setText("-")
        self.btn_bgm.setText("在资料来源查看")
        self.btn_bgm.setEnabled(False)

        # Clear tags buttons
        self._populate_tags_buttons([])

        self.cover_label.setText("无封面")
        self.cover_label.setPixmap(QPixmap())

        if hasattr(self, "chars_grid"):
            while self.chars_grid.count():
                layout_item = self.chars_grid.takeAt(0)
                widget = layout_item.widget()
                if widget:
                    widget.deleteLater()

        self.staff_list.clear()
        self.eps_list.clear()
        self.relations_list.clear()

    def set_cover_image(self, image):
        # 获取发送信号的loader对象
        loader = self.sender()
        if not isinstance(loader, ImageLoader):
            return

        # 检查当前是否有选中的动漫，并且其封面URL是否与这个loader任务的URL一致
        if (self.current_selected_data and
                self.current_selected_data.get('meta_cover') == loader.url):
            # 一致，才更新UI
            scaled_image = image.scaled(self.cover_label.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                        Qt.TransformationMode.SmoothTransformation)
            self.cover_label.setPixmap(QPixmap.fromImage(scaled_image))

    def on_meta_fetched(self, item, result):
        if not result:
            QMessageBox.warning(
                self,
                "获取失败",
                "在线来源与本地缓存都未能返回详情，请稍后重试。",
            )
            self.status_label.setText("元数据获取失败")
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        # Merge result into data
        data.update(result)

        # Ensure we are updating the actual object in self.folders
        # data is a reference to the dict in self.folders (because python dicts are objects)
        # However, to be absolutely safe and trigger any necessary updates (though dict update is in place)
        # Find the folder by path (unique key) and update it
        for i, f in enumerate(self.folders):
            if f.get('path') == data.get('path'):
                self.folders[i] = data
                break

        # Explicitly update the item data to ensure UI has the latest version immediately
        item.setData(0, Qt.ItemDataRole.UserRole, data)

        self.save_data()
        self.status_label.setText("元数据更新完成")
        QMessageBox.information(self, "成功", f"已更新: {result.get('title_cn') or data.get('name')}")
        if item.isSelected():
            self.update_details_panel(data)

    def _populate_tags_buttons(self, tags):
        """Populate tags section with clickable tag buttons."""
        # Clear existing tags
        while self.tags_grid.count():
            item = self.tags_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not tags:
            no_tags = QLabel("暂无标签")
            no_tags.setStyleSheet("color: #999; font-size: 12px;")
            self.tags_grid.addWidget(no_tags, 0, 0)
            return

        # Colors for tag badges
        colors = ["#667eea", "#764ba2", "#f093fb", "#f5576c", "#4facfe",
                  "#43e97b", "#38f9d7", "#fa709a", "#fee140", "#30cfd0",
                  "#11998e", "#fc4a1a", "#6a11cb", "#2575fc", "#c471ed"]

        # Layout tags in a grid (5 per row)
        row, col = 0, 0
        max_cols = 4

        for i, tag in enumerate(tags[:12]):  # Limit to 12 tags
            color = colors[i % len(colors)]
            tag_btn = QPushButton(tag)
            tag_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            tag_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {color};
                    color: white;
                    border: none;
                    border-radius: 10px;
                    padding: 4px 10px;
                    font-size: 11px;
                    font-weight: 500;
                    max-height: 22px;
                }}
                QPushButton:hover {{
                    background-color: {color}cc;
                }}
            """)
            tag_btn.setToolTip(f"点击搜索标签: {tag}")
            tag_btn.clicked.connect(lambda checked, t=tag: self._on_tag_clicked(t))
            self.tags_grid.addWidget(tag_btn, row, col)

            col += 1
            if col >= max_cols:
                col = 0
                row += 1

    def _on_tag_clicked(self, tag):
        """Handle tag click - trigger search with this tag."""
        # Open advanced search dialog with tag pre-filled
        dialog = AdvancedSearchDialog(self, "")
        # Pre-fill the tag field if it exists
        if hasattr(dialog, 'tags_edit'):
            dialog.tags_edit.setText(tag)
        dialog.exec()

    def _cancel_character_image_jobs(self):
        self._char_image_generation += 1
        self._char_image_queue.clear()
        old_loaders = list(getattr(self, "char_image_loaders", []))
        self.char_image_loaders = []
        self._active_char_image_loaders = 0

        for loader in old_loaders:
            stop_thread_safely(loader)
            if loader not in self._retired_char_image_loaders:
                self._retired_char_image_loaders.append(loader)
                try:
                    loader.finished.connect(
                        lambda loader_ref=loader: self._release_retired_character_image_loader(loader_ref)
                    )
                except Exception:
                    pass

    def _release_retired_character_image_loader(self, loader):
        try:
            self._retired_char_image_loaders.remove(loader)
        except ValueError:
            pass

    def _start_next_character_image_loaders(self):
        while (
            self._char_image_queue
            and self._active_char_image_loaders < self.max_char_image_loaders
        ):
            img_url, card = self._char_image_queue.pop(0)
            loader = ImageLoader(img_url)
            job_generation = self._char_image_generation

            def update_card(image, card_ref=card, generation=job_generation):
                if should_apply_character_image_update(self._char_image_generation, generation, card_ref):
                    card_ref.set_image(image)

            def on_finished(loader_ref=loader, generation=job_generation):
                if generation == self._char_image_generation:
                    self._active_char_image_loaders = max(0, self._active_char_image_loaders - 1)
                try:
                    self.char_image_loaders.remove(loader_ref)
                except ValueError:
                    pass
                self._release_retired_character_image_loader(loader_ref)
                if generation == self._char_image_generation:
                    self._start_next_character_image_loaders()

            loader.loaded.connect(update_card)
            loader.finished.connect(on_finished)
            loader.start()
            self.char_image_loaders.append(loader)
            self._active_char_image_loaders += 1

    def update_details_panel(self, data):
        if not data: return

        # 1. Overview
        self.title_label.setText(data.get('title_cn') or data.get('name', '未知'))
        self.orig_title_label.setText(data.get('title_orig', ''))
        self.summary_text.setText(data.get('meta_summary', '暂无简介'))
        scores = data.get("meta_scores") or {}
        score_parts = []
        for source, score_data in scores.items():
            if not isinstance(score_data, dict):
                continue
            score_value = score_data.get("score")
            if score_value not in (None, "", 0, 0.0):
                votes = score_data.get("votes")
                label = str(source).upper() if str(source).lower() == "vndb" else str(source).title()
                text = f"{label} {score_value}"
                if votes:
                    text += f"（{votes}票）"
                score_parts.append(text)
        self.score_label.setText(
            "  |  ".join(score_parts)
            or str(data.get("meta_score", "-"))
        )
        self.rank_label.setText(str(data.get('meta_rank', '-')))
        self.date_label.setText(str(data.get('meta_date', '未知')))
        self.eps_label.setText(str(data.get('meta_eps', '-')))
        primary_source = data.get("primary_source") or "-"
        source_refs = data.get("source_refs") or {}
        source_ref_text = "、".join(
            f"{source}:{source_id}"
            for source, source_id in source_refs.items()
        )
        self.source_label.setText(
            f"{primary_source}  ·  {source_ref_text}"
            if source_ref_text
            else str(primary_source)
        )
        self.developer_label.setText(data.get("meta_developer") or "-")
        platform_parts = list(data.get("meta_platforms") or [])
        platform_parts.extend(
            language for language in data.get("meta_languages") or []
            if language not in platform_parts
        )
        self.platform_label.setText("、".join(platform_parts) or "-")

        links = data.get("external_urls") or []
        self.btn_bgm.setEnabled(bool(links or source_refs.get("bangumi") or source_refs.get("vndb")))
        self.btn_bgm.setText(f"在 {primary_source} 查看" if primary_source != "-" else "在资料来源查看")
        tags = data.get('meta_tags', [])

        # Update tags with clickable buttons
        self._populate_tags_buttons(tags)

        cover_url = data.get('meta_cover')
        if cover_url:
            self.cover_label.setText("加载中...")
            if hasattr(self, "_cover_loader") and isinstance(self._cover_loader, QThread) and self._cover_loader.isRunning():
                try:
                    self._cover_loader.requestInterruption()
                    self._cover_loader.quit()
                except Exception:
                    pass
            loader = ImageLoader(cover_url)
            # 修改信号连接，让回调函数知道是哪个loader完成了
            loader.loaded.connect(self.set_cover_image)
            loader.start()
            # 将loader暂存到cover_label上是一个好习惯，但我们主要依赖sender()
            self.cover_label.loader = loader
            self._cover_loader = loader

        else:
            self.cover_label.setText("无封面")

        # ==================== 开始复制 ====================

        # 2. Characters
        # --- [修改开始] 使用预先创建好的列 ---

        # 1. 清空现有的卡片 (但不删除布局本身)
        if hasattr(self, "chars_grid"):
            while self.chars_grid.count():
                layout_item = self.chars_grid.takeAt(0)
                widget = layout_item.widget()
                if widget:
                    widget.deleteLater()
        else:
            # 如果因为某种原因没初始化(防御性代码)，重新初始化一次
            self.setup_chars_tab()

        self._cancel_character_image_jobs()
        chars = data.get('meta_characters', [])

        card_width = 125
        available_width = max(160, self.tab_chars.width() - 30)
        column_count = max(1, min(4, available_width // (card_width + 15)))

        for i, c in enumerate(chars):
            # 创建角色卡片
            card = CharacterCardWidget(fixed_width=card_width)
            card.set_character_data(c)
            card.set_text(c.get('name'))
            card.setToolTip(f"{c.get('name')} ({c.get('relation', '')})")

            card.doubleClicked.connect(
                lambda current_card=card: self.show_char_details_from_card(current_card)
            )

            if hasattr(self, "chars_grid"):
                self.chars_grid.addWidget(
                    card,
                    i // column_count,
                    i % column_count,
                    alignment=Qt.AlignmentFlag.AlignTop,
                )

            # 异步加载图片
            img_url = c.get('image')
            if img_url:
                self._char_image_queue.append((img_url, card))

        self._start_next_character_image_loaders()

        # --- [修改结束] ---

        # 3. Staff
        self.staff_list.clear()
        staff = data.get('meta_staff', [])
        for p in staff:
            text = f"{p.get('name')} ({p.get('relation')})"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, p) # Store data
            self.staff_list.addItem(item)

        # 4. Episodes
        self.eps_list.clear()
        eps = data.get('meta_episodes', [])
        self.tabs.setTabVisible(3, bool(eps))
        # Group by type: 0=Main, 1=SP, 2=OP, 3=ED
        type_names = {0: "本篇", 1: "SP", 2: "OP", 3: "ED"}
        for ep in eps:
            ep_type = ep.get('type', 0)
            ep_sort = ep.get('sort', '?')
            ep_title = ep.get('name_cn') or ep.get('name') or ""

            t_item = QTreeWidgetItem(self.eps_list)
            t_item.setText(0, type_names.get(ep_type, str(ep_type)))
            t_item.setText(1, str(ep_sort))
            t_item.setText(2, ep_title)
            # Store full episode data
            t_item.setData(0, Qt.ItemDataRole.UserRole, ep)

        # 5. Relations
        self.relations_list.clear()
        rels = data.get('meta_relations', [])
        for r in rels:
            text = f"[{r.get('relation')}] {r.get('name')}"
            # self.relations_list.addItem(text)
            # Create item to store data
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, r) # Store relation data
            self.relations_list.addItem(item)

        # 6. Pilgrimage
        self.pilgrimage_list.clear()
        self.lbl_city.setText("加载中...")
        self.lbl_count.setText("-")
        self.btn_map.setEnabled(False)
        self.current_pilgrimage_data = None

        bgm_id = data.get('bgm_id')
        is_anime = data.get("media_kind", "anime") == "anime"
        self.tabs.setTabVisible(5, bool(bgm_id and is_anime))
        if bgm_id and is_anime:
            # We don't have a reliable cache for this yet per-item in folders, so we might need to fetch it.
            # But making a request every time we click might be slow.
            # However, if we don't cache it, we must fetch it.
            # Let's use a temporary in-memory cache or reuse SubjectCache somewhat if possible,
            # but Anitabi data is separate.
            # For now, fetch it live.
            self.fetch_pilgrimage_for_current(bgm_id)
        else:
            self.lbl_city.setText("该来源或作品类型不支持巡礼数据")


    def fetch_pilgrimage_for_current(self, sid):
        # Cancel any previous worker if running?
        if hasattr(self, '_pilgrimage_worker'):
            # It's hard to stop a thread safely in python easily without flags,
            # but we can just ignore its result by checking current selected ID.
            pass

        self.lbl_city.setText("获取巡礼信息...")
        worker = AnitabiWorker(sid)
        worker.finished.connect(lambda res: self.update_pilgrimage_ui(sid, res))
        worker.error.connect(lambda e: self.lbl_city.setText(f"获取失败: {e}"))
        worker.start()
        self._pilgrimage_worker = worker

    def update_pilgrimage_ui(self, sid, data):
        # Verify if we are still looking at the same anime
        # 1. 检查当前是否有选中的数据
        # 2. 检查选中的数据ID是否和本次任务的ID匹配
        if not self.current_selected_data or str(self.current_selected_data.get('bgm_id')) != str(sid):
            # 如果不匹配，说明用户已经切换到其他项，或者清除了选择。忽略这个过时的结果。
            return

        if not data or ('litePoints' not in data and 'detailedPoints' not in data):
            self.lbl_city.setText("暂无巡礼数据")
            self.pilgrimage_list.clear() # Clear list
            self.btn_map.setEnabled(False)
            return

        self.current_pilgrimage_data = data

        city = data.get('city', '未知城市')
        cnt = data.get('pointsLength', 0)

        self.lbl_city.setText(f"🏙️ {city}")
        self.lbl_count.setText(f"{cnt} 个地标")
        self.btn_map.setEnabled(True)

        self.pilgrimage_list.clear()

        # Use detailed points if available, otherwise litePoints
        points = data.get('detailedPoints') or data.get('litePoints') or []

        for p in points:
            cn = p.get('cn', '')
            orig = p.get('name', '')
            ep = p.get('ep', '')
            origin = p.get('origin', '') # Source (e.g. Google Maps)

            text = cn if cn else orig
            if orig and cn and cn != orig: text += f" ({orig})"
            if ep: text = f"[EP{ep}] {text}"
            if origin: text += f" - {origin}"

            item = QListWidgetItem(text)

            if 'originURL' in p:
                item.setToolTip(f"双击打开来源: {p['originURL']}")

            # Store point data
            item.setData(Qt.ItemDataRole.UserRole, p)
            self.pilgrimage_list.addItem(item)

    def fetch_metadata_for_item(self, item):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data: return

        raw_name = data.get('name')
        search_query = clean_anime_name(raw_name)

        dialog = MultiSourceSearchDialog(
            self.metadata_manager,
            self,
            search_query,
            data.get("media_kind") or "auto",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.selected_metadata:
            return

        selected = dialog.selected_metadata
        selected_records = dialog.selected_records or [selected]
        name = selected.title_cn or selected.title
        source_names = "、".join(record.source for record in selected_records)
        self.status_label.setText(f"正在从 {source_names} 获取详情: {name}…")
        from .metadata import MetadataWorker as UnifiedMetadataWorker
        self.meta_worker = self._track_background_worker(
            UnifiedMetadataWorker(self.metadata_manager)
        )
        self.meta_worker.status_changed.connect(self._show_metadata_source_status)
        if len(selected_records) > 1:
            self.meta_worker.details_many_finished.connect(
                lambda records, selected_items=selected_records: self.on_unified_many_fetched(
                    item,
                    records,
                    selected_items,
                )
            )
            self.meta_worker.get_details_many(
                selected_records,
                selected.media_kind,
            )
        else:
            self.meta_worker.details_finished.connect(
                lambda metadata, selected_record=selected: self.on_unified_meta_fetched(
                    item,
                    metadata,
                    selected_record,
                )
            )
            self.meta_worker.get_details(
                selected.source,
                selected.source_id,
                selected.media_kind,
            )

    def manage_source_links(self, item):
        data = item.data(0, Qt.ItemDataRole.UserRole) or {}
        old_refs = {
            str(key).casefold(): str(value)
            for key, value in (data.get("source_refs") or {}).items()
            if value not in (None, "")
        }
        dialog = SourceLinksDialog(
            old_refs,
            data.get("primary_source", ""),
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        removed = sorted(set(old_refs) - set(dialog.source_refs))
        if removed:
            answer = QMessageBox.question(
                self,
                "确认解除关联",
                "将解除以下来源关联："
                + "、".join(source.upper() for source in removed)
                + "。本地已保存的标题、封面和简介不会被删除，是否继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        display_names = {
            "bangumi": "Bangumi",
            "vndb": "VNDB",
            "ymgal": "Ymgal",
        }
        data["source_refs"] = dict(dialog.source_refs)
        data["bgm_id"] = dialog.source_refs.get("bangumi")
        primary_key = dialog.primary_source or next(iter(dialog.source_refs), "")
        data["primary_source"] = display_names.get(primary_key, "")
        data["metadata_version"] = max(
            2,
            int(data.get("metadata_version", 0) or 0),
        )
        item.setData(0, Qt.ItemDataRole.UserRole, data)
        self.save_data()
        if item.isSelected():
            self.update_details_panel(data)
        self.status_label.setText("来源关联已保存")

    def refresh_library_metadata(self):
        if (
            hasattr(self, "library_metadata_worker")
            and isinstance(self.library_metadata_worker, QThread)
            and self.library_metadata_worker.isRunning()
        ):
            QMessageBox.information(self, "正在刷新", "资料库元数据刷新任务仍在运行。")
            return
        eligible = [
            folder
            for folder in self.folders
            if build_linked_metadata_records(folder)
        ]
        if not eligible:
            QMessageBox.information(
                self,
                "没有可刷新项目",
                "资料库中尚无已关联 Bangumi、VNDB 或 Ymgal 的作品。",
            )
            return
        mode_text = "本地缓存" if self.metadata_manager.offline_mode else "在线数据源"
        answer = QMessageBox.question(
            self,
            "刷新整个资料库",
            f"将按已保存的来源关联排队刷新 {len(eligible)} 个作品，"
            f"当前使用{mode_text}。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        self.btn_refresh_library_metadata.setEnabled(False)
        self.status_label.setText(f"准备刷新 {len(eligible)} 个作品…")
        self.library_metadata_worker = self._track_background_worker(
            LibraryMetadataRefreshWorker(self.metadata_manager, eligible, self)
        )
        self.library_metadata_worker.item_ready.connect(
            self._apply_library_metadata_payload
        )
        self.library_metadata_worker.progress_changed.connect(
            self._on_library_metadata_progress
        )
        self.library_metadata_worker.completed.connect(
            self._on_library_metadata_completed
        )
        self.library_metadata_worker.start()

    def _apply_library_metadata_payload(self, path, payload):
        normalized = os.path.normcase(os.path.normpath(path))
        for folder in self.folders:
            if os.path.normcase(os.path.normpath(folder.get("path", ""))) != normalized:
                continue
            folder.update(payload)
            tree_item = self._tree_item_cache.get(normalized.lower())
            if tree_item is not None:
                tree_item.setData(0, Qt.ItemDataRole.UserRole, folder)
                if tree_item.isSelected():
                    self.update_details_panel(folder)
            break

    def _on_library_metadata_progress(self, done, total, text):
        self.status_label.setText(f"{text}（{done}/{total}）")

    def _on_library_metadata_completed(self, updated, failed, cancelled):
        self.btn_refresh_library_metadata.setEnabled(True)
        self.save_data()
        self.refresh_tree()
        if cancelled:
            self.status_label.setText(
                f"资料库刷新已取消：已更新 {updated}，失败或跳过 {failed}"
            )
            return
        self.status_label.setText(
            f"资料库刷新完成：已更新 {updated}，失败或跳过 {failed}"
        )
        QMessageBox.information(
            self,
            "资料库刷新完成",
            f"已更新 {updated} 个作品；失败或无可用详情 {failed} 个。",
        )

    def refresh_linked_sources(self, item):
        data = item.data(0, Qt.ItemDataRole.UserRole) or {}
        source_refs = data.get("source_refs") or {}
        if len(source_refs) < 2:
            self.fetch_metadata_for_item(item)
            return

        records = build_linked_metadata_records(data)
        if len(records) < 2:
            self.fetch_metadata_for_item(item)
            return

        self.status_label.setText(
            f"正在刷新 {len(records)} 个已关联来源…"
        )
        from .metadata import MetadataWorker as UnifiedMetadataWorker
        self.linked_refresh_worker = self._track_background_worker(
            UnifiedMetadataWorker(self.metadata_manager)
        )
        self.linked_refresh_worker.details_many_finished.connect(
            lambda details: self.on_unified_many_fetched(item, details, records)
        )
        self.linked_refresh_worker.status_changed.connect(
            self._show_metadata_source_status
        )
        self.linked_refresh_worker.get_details_many(
            records,
            data.get("media_kind") or "visual_novel",
        )

    def on_unified_meta_fetched(self, item, metadata, selected_record=None):
        if metadata and selected_record:
            metadata = self.metadata_manager.merge_records(
                [metadata, selected_record],
                metadata.source,
            )
        payload = unified_metadata_to_folder_payload(metadata)
        self.on_meta_fetched(item, payload)

    @staticmethod
    def _complete_selected_records(details, selected_records):
        complete = list(details or [])
        existing = {
            (record.source.casefold(), str(record.source_id))
            for record in complete
        }
        for record in selected_records or []:
            key = (record.source.casefold(), str(record.source_id))
            if key not in existing:
                record.field_sources.setdefault("detail_status", "search_only")
                complete.append(record)
                existing.add(key)
        return complete

    def _show_merge_preview(self, records):
        if not records:
            return None
        dialog = MetadataMergePreviewDialog(
            self.metadata_manager,
            records,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.merged_metadata

    def on_unified_many_fetched(self, item, details, selected_records):
        records = self._complete_selected_records(details, selected_records)
        merged = self._show_merge_preview(records)
        if not merged:
            self.status_label.setText("已取消多来源合并")
            return
        payload = unified_metadata_to_folder_payload(merged)
        self.on_meta_fetched(item, payload)

    def _show_metadata_source_status(self, status):
        failures = [
            f"{name}: {message}"
            for name, message in (status or {}).items()
            if "完成" not in str(message)
        ]
        if failures:
            self.status_label.setToolTip("\n".join(failures))

    def show_advanced_search(self):
        dialog = MultiSourceSearchDialog(
            self.metadata_manager,
            self,
            "",
            "visual_novel",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.selected_metadata:
            return

        selected = dialog.selected_metadata
        selected_records = dialog.selected_records or [selected]
        title = selected.title_cn or selected.title
        detail_dialog = DetailDialog(self, f"详情: {title}")
        detail_dialog.set_loading_state()
        from .metadata import MetadataWorker as UnifiedMetadataWorker
        worker = self._track_background_worker(
            UnifiedMetadataWorker(self.metadata_manager)
        )

        def show_metadata(metadata):
            if metadata:
                metadata = self.metadata_manager.merge_records(
                    [metadata, selected],
                    metadata.source,
                )
            payload = unified_metadata_to_folder_payload(metadata)
            if payload:
                self.show_relation_details(detail_dialog, payload)
            else:
                detail_dialog.summary_text.setHtml(
                    "<p style='color:#d4380d'>在线来源与本地缓存均未返回详情。</p>"
                )

        def show_many_metadata(details):
            records = self._complete_selected_records(details, selected_records)
            merged = self._show_merge_preview(records)
            if not merged:
                detail_dialog.reject()
                return
            payload = unified_metadata_to_folder_payload(merged)
            if payload:
                self.show_relation_details(detail_dialog, payload)

        worker.status_changed.connect(self._show_metadata_source_status)
        if len(selected_records) > 1:
            worker.details_many_finished.connect(show_many_metadata)
            worker.get_details_many(selected_records, selected.media_kind)
        else:
            worker.details_finished.connect(show_metadata)
            worker.get_details(
                selected.source,
                selected.source_id,
                selected.media_kind,
            )
        self._temp_search_worker = worker
        detail_dialog.exec()

    def show_relation_details(self, dialog, result):
        # Format result for DetailDialog and save cache
        details = {
            'id': result.get('bgm_id'),
            'name_cn': result.get('title_cn'),
            'name': result.get('title_orig'),
            'summary': result.get('meta_summary'),
            'images': {'large': result.get('meta_cover')},
        }

        # Construct infobox for subject
        infobox = []
        if result.get('meta_date'): infobox.append({'key': '放送开始', 'value': result['meta_date']})
        if result.get('meta_eps'): infobox.append({'key': '话数', 'value': str(result['meta_eps'])})
        if result.get('meta_score'): infobox.append({'key': '评分', 'value': f"{result['meta_score']}"})
        if result.get('meta_rank'): infobox.append({'key': '排名', 'value': f"#{result['meta_rank']}"})

        details['infobox'] = infobox

        data = {
            'type': 'subject_details',
            'details': details,
            'characters': result.get('meta_characters', []),
            'staff': result.get('meta_staff', []),
            'relations': result.get('meta_relations', [])
        }

        # Save to cache
        if result.get('bgm_id'):
            SubjectCache.set(result['bgm_id'], data)

        dialog.set_content(data)

