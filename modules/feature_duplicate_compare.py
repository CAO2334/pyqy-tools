import csv
import concurrent.futures
from collections import OrderedDict, deque
from dataclasses import dataclass
import hashlib
import json
import mmap
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

from .config_manager import StateManager, DATA_DIR
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QLineEdit,
    QFileDialog,
    QTableView,
    QSpinBox,
    QHeaderView,
    QFrame,
    QMessageBox,
    QAbstractItemView,
    QComboBox,
    QMenu,
    QApplication,
    QCheckBox,
    QSplitter,
    QDialog,
    QScrollArea,
    QProgressBar,
    QPlainTextEdit,
    QToolButton,
)
from PyQt6.QtCore import (
    QObject,
    QThread,
    pyqtSignal,
    Qt,
    pyqtSlot,
    QMimeData,
    QUrl,
    QTimer,
    QProcess,
    QRunnable,
    QThreadPool,
    QSize,
    QAbstractTableModel,
    QModelIndex,
    QSortFilterProxyModel,
)
from PyQt6.QtGui import QDrag, QAction, QDesktopServices, QPixmap, QImageReader, QImage

try:
    import blake3 as _blake3_lib
except ImportError:
    _blake3_lib = None

try:
    import xxhash as _xxhash_lib
except ImportError:
    _xxhash_lib = None

try:
    from PIL import Image, ImageOps
    try:
        PIL_RESAMPLE = Image.Resampling.LANCZOS
    except AttributeError:
        PIL_RESAMPLE = Image.LANCZOS
except ImportError:
    Image = None
    ImageOps = None
    PIL_RESAMPLE = None

try:
    import imagehash as _imagehash_lib
except ImportError:
    _imagehash_lib = None

try:
    import send2trash as _send2trash_lib
except ImportError:
    _send2trash_lib = None

cv2 = None
np = None
_CV2_IMPORT_ATTEMPTED = False
_NUMPY_IMPORT_ATTEMPTED = False


SCAN_TYPE_PRESETS = {
    "all": (),
    "video": (".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".mpg", ".mpeg", ".ts", ".m4v"),
    "audio": (".wav", ".flac", ".mp3", ".aac", ".m4a", ".ogg", ".ape", ".wma"),
    "image": (".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff", ".cr2", ".nef", ".arw", ".dng"),
    "raw": (".cr2", ".nef", ".arw", ".dng", ".orf", ".rw2"),
}
NO_EXTENSION_TOKEN = "__NO_EXTENSION__"
PREVIEW_TARGET_SIZE = QSize(900, 900)
SIDEBAR_PREVIEW_SIZE = QSize(420, 420)
HASH_SAMPLE_SIZE = 4 * 1024 * 1024
FULL_HASH_CHUNK_SIZE = 4 * 1024 * 1024
IMAGE_PREVIEW_CACHE_LIMIT = 24
SIMILAR_IMAGE_HASH_SIZE = 8
SIMILAR_IMAGE_MAX_DISTANCE = 12
ETA_SMOOTHING_WINDOW = 8
SESSION_FILE_VERSION = 1
DEFAULT_VIDEO_FRAME_RATIO = 0.5
VIDEO_THUMBNAIL_LARGE_FILE_THRESHOLD = 512 * 1024 * 1024
VIDEO_THUMBNAIL_TIMEOUT_SECONDS = 1.5
DEFAULT_EXCLUDED_DIR_NAMES = ".git,node_modules,AppData,$RECYCLE.BIN"
FONT_PT_PAGE_TITLE = 15
FONT_PT_SECTION_TITLE = 11
FONT_PT_BODY = 10
FONT_PT_META = 9
ADVANCED_OPTIONS_COLLAPSE_WIDTH = 950
HASH_CACHE_DB_PATH = os.path.join(DATA_DIR, "duplicate_compare_hash_cache.sqlite3")
_IMAGE_PREVIEW_CACHE = OrderedDict()
_IMAGE_PREVIEW_CACHE_LOCK = threading.Lock()
_SIMILAR_IMAGE_HASH_CACHE = {}
_SIMILAR_IMAGE_HASH_CACHE_LOCK = threading.Lock()

if _blake3_lib is not None:
    FILE_HASH_BACKEND = "blake3"
elif _xxhash_lib is not None:
    FILE_HASH_BACKEND = "xxhash64"
elif hasattr(hashlib, "blake2b"):
    FILE_HASH_BACKEND = "blake2b"
else:
    FILE_HASH_BACKEND = "md5"


def build_image_cache_key(file_path, target_size):
    try:
        stat_info = os.stat(file_path)
    except OSError:
        return None
    return (
        os.path.normcase(os.path.abspath(file_path)),
        stat_info.st_size,
        getattr(stat_info, "st_mtime_ns", int(stat_info.st_mtime * 1_000_000_000)),
        target_size.width(),
        target_size.height(),
    )


def build_file_signature(file_path):
    try:
        stat_info = os.stat(file_path)
    except OSError:
        return None
    return (
        os.path.normcase(os.path.abspath(file_path)),
        stat_info.st_size,
        getattr(stat_info, "st_mtime_ns", int(stat_info.st_mtime * 1_000_000_000)),
    )


def format_eta(seconds):
    if seconds is None or seconds < 0:
        return "估算中"
    total_seconds = int(round(seconds))
    minutes, secs = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}小时{minutes}分{secs}秒"
    if minutes:
        return f"{minutes}分{secs}秒"
    return f"{secs}秒"


def compose_styles(*parts):
    cleaned_parts = []
    for part in parts:
        if not part:
            continue
        cleaned = str(part).strip().strip(";")
        if cleaned:
            cleaned_parts.append(cleaned)
    return "; ".join(cleaned_parts)


def font_style(size_pt, *, weight=None, color=None, extra=None):
    parts = [f"font-size: {size_pt}pt"]
    if weight:
        parts.append(f"font-weight: {weight}")
    if color:
        parts.append(f"color: {color}")
    if extra:
        parts.append(extra)
    return compose_styles(*parts)


def resize_dialog_to_available_screen(dialog, width_ratio, height_ratio, min_width, min_height):
    screen = dialog.screen() or QApplication.primaryScreen()
    if screen is None:
        dialog.setMinimumSize(min_width, min_height)
        dialog.resize(min_width, min_height)
        return

    available = screen.availableGeometry()
    max_width = max(min_width, available.width() - 40)
    max_height = max(min_height, available.height() - 40)
    target_width = min(max_width, max(min_width, int(available.width() * width_ratio)))
    target_height = min(max_height, max(min_height, int(available.height() * height_ratio)))
    dialog.setMinimumSize(min_width, min_height)
    dialog.resize(target_width, target_height)


@dataclass(slots=True)
class ResultRow:
    name: str = ""
    size_mb: float = 0.0
    size_bytes: int = 0
    relative_a: str = ""
    relative_b: str = ""
    path_a: str = ""
    path_b: str = ""
    verified_hash: bool = False
    verify_text: str = ""

    @classmethod
    def from_mapping(cls, row_info):
        if isinstance(row_info, cls):
            return row_info
        row_info = row_info or {}
        return cls(
            name=str(row_info.get("name", "")),
            size_mb=float(row_info.get("size_mb", 0.0) or 0.0),
            size_bytes=int(row_info.get("size_bytes", 0) or 0),
            relative_a=str(row_info.get("relative_a", "")),
            relative_b=str(row_info.get("relative_b", "")),
            path_a=str(row_info.get("path_a", "")),
            path_b=str(row_info.get("path_b", "")),
            verified_hash=bool(row_info.get("verified_hash")),
            verify_text=str(row_info.get("verify_text", "")),
        )

    def get(self, key, default=None):
        return getattr(self, key, default)

    def to_dict(self):
        return {
            "name": self.name,
            "size_mb": self.size_mb,
            "size_bytes": self.size_bytes,
            "relative_a": self.relative_a,
            "relative_b": self.relative_b,
            "path_a": self.path_a,
            "path_b": self.path_b,
            "verified_hash": self.verified_hash,
            "verify_text": self.verify_text,
        }


@dataclass(slots=True)
class DirectoryAggregationRow:
    dir_a: str = ""
    dir_b: str = ""
    count: int = 0
    size_mb: float = 0.0
    verified_count: int = 0
    extensions: str = ""

    @classmethod
    def from_mapping(cls, row_info):
        if isinstance(row_info, cls):
            return row_info
        row_info = row_info or {}
        return cls(
            dir_a=str(row_info.get("dir_a", "")),
            dir_b=str(row_info.get("dir_b", "")),
            count=int(row_info.get("count", 0) or 0),
            size_mb=float(row_info.get("size_mb", 0.0) or 0.0),
            verified_count=int(row_info.get("verified_count", 0) or 0),
            extensions=str(row_info.get("extensions", "")),
        )

    def get(self, key, default=None):
        return getattr(self, key, default)

    def to_dict(self):
        return {
            "dir_a": self.dir_a,
            "dir_b": self.dir_b,
            "count": self.count,
            "size_mb": self.size_mb,
            "verified_count": self.verified_count,
            "extensions": self.extensions,
        }


class FileHashCacheStore:
    def __init__(self, db_path):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._connection = None
        self._ready = False

    def _get_connection(self):
        if self._connection is None:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            self._connection = sqlite3.connect(self.db_path, check_same_thread=False)
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=NORMAL")
        if not self._ready:
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS file_hash_cache (
                    file_path TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    stage_key TEXT NOT NULL,
                    backend TEXT NOT NULL,
                    hash_value TEXT NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (file_path, file_size, mtime_ns, stage_key, backend)
                )
                """
            )
            self._ready = True
        return self._connection

    def get_hash(self, file_path, stage_key, backend):
        signature = build_file_signature(file_path)
        if signature is None:
            return None
        normalized_path, file_size, mtime_ns = signature
        with self._lock:
            try:
                connection = self._get_connection()
                cursor = connection.execute(
                    """
                    SELECT hash_value
                    FROM file_hash_cache
                    WHERE file_path = ? AND file_size = ? AND mtime_ns = ? AND stage_key = ? AND backend = ?
                    """,
                    (normalized_path, file_size, mtime_ns, stage_key, backend),
                )
                row = cursor.fetchone()
                return row[0] if row else None
            except sqlite3.Error:
                return None

    def set_hash(self, file_path, stage_key, backend, hash_value):
        if not hash_value or hash_value == "ACCESS_DENIED":
            return
        signature = build_file_signature(file_path)
        if signature is None:
            return
        normalized_path, file_size, mtime_ns = signature
        with self._lock:
            try:
                connection = self._get_connection()
                connection.execute(
                    """
                    INSERT INTO file_hash_cache (file_path, file_size, mtime_ns, stage_key, backend, hash_value, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(file_path, file_size, mtime_ns, stage_key, backend)
                    DO UPDATE SET hash_value = excluded.hash_value, updated_at = excluded.updated_at
                    """,
                    (normalized_path, file_size, mtime_ns, stage_key, backend, hash_value, int(time.time())),
                )
                connection.commit()
            except sqlite3.Error:
                return


FILE_HASH_CACHE = FileHashCacheStore(HASH_CACHE_DB_PATH)


def get_cv2_module():
    global cv2, _CV2_IMPORT_ATTEMPTED
    if _CV2_IMPORT_ATTEMPTED:
        return cv2
    _CV2_IMPORT_ATTEMPTED = True
    try:
        import cv2 as _cv2_module

        cv2 = _cv2_module
    except Exception as exc:
        print(f"Optional dependency 'cv2' unavailable: {exc}")
        cv2 = None
    return cv2


def get_numpy_module():
    global np, _NUMPY_IMPORT_ATTEMPTED
    if _NUMPY_IMPORT_ATTEMPTED:
        return np
    _NUMPY_IMPORT_ATTEMPTED = True
    try:
        import numpy as _numpy_module

        np = _numpy_module
    except Exception as exc:
        print(f"Optional dependency 'numpy' unavailable: {exc}")
        np = None
    return np


def create_file_hasher():
    if FILE_HASH_BACKEND == "blake3" and _blake3_lib is not None:
        return _blake3_lib.blake3()
    if FILE_HASH_BACKEND == "xxhash64" and _xxhash_lib is not None:
        return _xxhash_lib.xxh64()
    if FILE_HASH_BACKEND == "blake2b":
        return hashlib.blake2b(digest_size=32)
    return hashlib.md5()


def get_file_hash_backend_label():
    return FILE_HASH_BACKEND


def get_hash_stage_cache_key(stage):
    if stage == "partial":
        return f"partial:{HASH_SAMPLE_SIZE}"
    return "full"


def get_cached_similarity_hash(file_path, algorithm):
    cache_key = build_file_signature(file_path)
    if cache_key is None:
        return None
    with _SIMILAR_IMAGE_HASH_CACHE_LOCK:
        return _SIMILAR_IMAGE_HASH_CACHE.get((cache_key, algorithm))


def set_cached_similarity_hash(file_path, algorithm, hash_value):
    cache_key = build_file_signature(file_path)
    if cache_key is None:
        return
    with _SIMILAR_IMAGE_HASH_CACHE_LOCK:
        _SIMILAR_IMAGE_HASH_CACHE[(cache_key, algorithm)] = hash_value


def normalize_similarity_algorithm(algorithm):
    normalized = str(algorithm or "dhash").strip().lower()
    return normalized if normalized in {"dhash", "phash", "whash"} else "dhash"


def parse_excluded_dir_names(text):
    names = []
    for part in str(text or "").split(","):
        clean = part.strip()
        if clean:
            names.append(clean.lower())
    return set(names)


def is_hidden_or_system_name(name):
    return str(name or "").startswith(".")


def has_hidden_or_system_attributes(stat_info):
    attributes = getattr(stat_info, "st_file_attributes", 0)
    hidden_flag = 0x2
    system_flag = 0x4
    return bool(attributes & (hidden_flag | system_flag))


def compute_similarity_hash_with_library(file_path, algorithm):
    if _imagehash_lib is None or Image is None or ImageOps is None:
        return None
    try:
        with Image.open(file_path) as image:
            image = ImageOps.exif_transpose(image)
            if algorithm == "phash":
                hash_obj = _imagehash_lib.phash(image)
            elif algorithm == "whash":
                hash_obj = _imagehash_lib.whash(image)
            else:
                hash_obj = _imagehash_lib.dhash(image)
        return int(str(hash_obj), 16)
    except Exception:
        return None


def compute_image_dhash(file_path, hash_size=SIMILAR_IMAGE_HASH_SIZE):
    return compute_image_similarity_hash(file_path, "dhash", hash_size)


def compute_image_similarity_hash(file_path, algorithm="dhash", hash_size=SIMILAR_IMAGE_HASH_SIZE):
    algorithm = normalize_similarity_algorithm(algorithm)
    cached = get_cached_similarity_hash(file_path, algorithm)
    if cached is not None:
        return cached

    if algorithm in {"phash", "whash"}:
        hash_value = compute_similarity_hash_with_library(file_path, algorithm)
        if hash_value is not None:
            set_cached_similarity_hash(file_path, algorithm, hash_value)
            return hash_value

    if Image is not None and ImageOps is not None:
        try:
            with Image.open(file_path) as image:
                image = ImageOps.exif_transpose(image)
                image = image.convert("L").resize((hash_size + 1, hash_size), PIL_RESAMPLE)
                hash_value = 0
                for y in range(hash_size):
                    row_offset = y * (hash_size + 1)
                    for x in range(hash_size):
                        left_value = image.getpixel((x, y))
                        right_value = image.getpixel((x + 1, y))
                        hash_value = (hash_value << 1) | int(left_value > right_value)
                set_cached_similarity_hash(file_path, algorithm, hash_value)
                return hash_value
        except Exception:
            pass

    reader = QImageReader(file_path)
    reader.setAutoTransform(True)
    reader.setScaledSize(QSize(hash_size + 1, hash_size))
    image = reader.read()
    if image.isNull():
        return None

    grayscale = image.convertToFormat(image.Format.Format_Grayscale8)
    hash_value = 0
    for y in range(hash_size):
        for x in range(hash_size):
            left_value = grayscale.pixelColor(x, y).value()
            right_value = grayscale.pixelColor(x + 1, y).value()
            hash_value = (hash_value << 1) | int(left_value > right_value)

    set_cached_similarity_hash(file_path, algorithm, hash_value)
    return hash_value


def hamming_distance(hash_a, hash_b):
    return (int(hash_a) ^ int(hash_b)).bit_count()


class HammingBKTree:
    class _Node:
        def __init__(self, hash_value, payload):
            self.hash_value = hash_value
            self.payloads = [payload]
            self.children = {}

    def __init__(self):
        self._root = None

    def add(self, hash_value, payload):
        if self._root is None:
            self._root = self._Node(hash_value, payload)
            return

        current = self._root
        while True:
            distance = hamming_distance(hash_value, current.hash_value)
            if distance == 0:
                current.payloads.append(payload)
                return
            child = current.children.get(distance)
            if child is None:
                current.children[distance] = self._Node(hash_value, payload)
                return
            current = child

    def query(self, hash_value, max_distance):
        if self._root is None:
            return []

        results = []
        stack = [self._root]
        while stack:
            node = stack.pop()
            distance = hamming_distance(hash_value, node.hash_value)
            if distance <= max_distance:
                for payload in node.payloads:
                    results.append((distance, payload))
            lower = distance - max_distance
            upper = distance + max_distance
            for child_distance, child in node.children.items():
                if lower <= child_distance <= upper:
                    stack.append(child)
        return results


class SimilarHashIndex:
    def __init__(self):
        self._numpy = get_numpy_module()
        self._hashes = []
        self._payloads = []
        self._tree = HammingBKTree() if self._numpy is None else None
        self._hash_array = None

    def add(self, hash_value, payload):
        if self._numpy is None:
            self._tree.add(hash_value, payload)
            return
        self._hashes.append(int(hash_value))
        self._payloads.append(payload)
        self._hash_array = None

    def query(self, hash_value, max_distance):
        if self._numpy is None:
            return self._tree.query(hash_value, max_distance)
        if not self._payloads:
            return []
        if self._hash_array is None:
            self._hash_array = self._numpy.asarray(self._hashes, dtype=self._numpy.uint64)
        xor_values = self._numpy.bitwise_xor(self._hash_array, self._numpy.uint64(int(hash_value)))
        xor_bytes = xor_values.view(self._numpy.uint8).reshape(-1, 8)
        distances = self._numpy.unpackbits(xor_bytes, axis=1).sum(axis=1)
        match_indexes = self._numpy.flatnonzero(distances <= max_distance)
        results = []
        for index in match_indexes.tolist():
            results.append((int(distances[index]), self._payloads[index]))
        return results


def get_cached_image_preview(file_path, target_size):
    cache_key = build_image_cache_key(file_path, target_size)
    if cache_key is None:
        return None
    with _IMAGE_PREVIEW_CACHE_LOCK:
        cached = _IMAGE_PREVIEW_CACHE.pop(cache_key, None)
        if cached is None:
            return None
        _IMAGE_PREVIEW_CACHE[cache_key] = cached
        return cached


def set_cached_image_preview(file_path, target_size, image, metadata):
    cache_key = build_image_cache_key(file_path, target_size)
    if cache_key is None:
        return
    with _IMAGE_PREVIEW_CACHE_LOCK:
        _IMAGE_PREVIEW_CACHE[cache_key] = (image, metadata)
        while len(_IMAGE_PREVIEW_CACHE) > IMAGE_PREVIEW_CACHE_LIMIT:
            _IMAGE_PREVIEW_CACHE.popitem(last=False)


def build_image_metadata(file_path, original_size):
    if not file_path or not os.path.exists(file_path):
        return {
            "file_name": "-",
            "size_text": "-",
            "resolution_text": "-",
            "folder": "-",
            "path": file_path or "",
        }

    try:
        size_mb = os.path.getsize(file_path) / (1024 * 1024)
        size_text = f"{size_mb:.2f} MB"
    except OSError:
        size_text = "-"

    if original_size and original_size.isValid():
        resolution_text = f"{original_size.width()} x {original_size.height()}"
    else:
        resolution_text = "-"

    return {
        "file_name": os.path.basename(file_path),
        "size_text": size_text,
        "resolution_text": resolution_text,
        "folder": os.path.dirname(file_path) or "-",
        "path": file_path,
    }


def build_preview_metadata(file_path):
    if not file_path or not os.path.exists(file_path):
        return build_image_metadata(file_path, QSize())
    cv2_module = get_cv2_module() if str(file_path).lower().endswith(SCAN_TYPE_PRESETS["video"]) else None
    if cv2_module is not None:
        capture = cv2_module.VideoCapture(file_path)
        try:
            if capture.isOpened():
                width = int(capture.get(cv2_module.CAP_PROP_FRAME_WIDTH) or 0)
                height = int(capture.get(cv2_module.CAP_PROP_FRAME_HEIGHT) or 0)
                return build_image_metadata(file_path, QSize(width, height))
        finally:
            capture.release()
    return build_image_metadata(file_path, QImageReader(file_path).size())


def read_video_thumbnail(file_path, target_size, frame_ratio=DEFAULT_VIDEO_FRAME_RATIO):
    metadata = build_image_metadata(file_path, QSize())
    cv2_module = get_cv2_module()
    if cv2_module is None or not file_path or not os.path.exists(file_path):
        return None, metadata

    cached = get_cached_image_preview(file_path, target_size)
    if cached is not None:
        return cached

    backend = cv2_module.CAP_FFMPEG if hasattr(cv2_module, "CAP_FFMPEG") else cv2_module.CAP_ANY
    started_at = time.monotonic()
    capture = cv2_module.VideoCapture(file_path, backend)
    if not capture.isOpened():
        capture.release()
        return None, metadata

    try:
        file_size = 0
        try:
            file_size = os.path.getsize(file_path)
        except OSError:
            file_size = 0

        should_seek = file_size <= VIDEO_THUMBNAIL_LARGE_FILE_THRESHOLD
        if should_seek:
            frame_count = int(capture.get(cv2_module.CAP_PROP_FRAME_COUNT) or 0)
            if 0 < frame_count <= 50000:
                target_frame = max(0, min(frame_count - 1, int(frame_count * frame_ratio)))
                capture.set(cv2_module.CAP_PROP_POS_FRAMES, target_frame)
        else:
            for _ in range(3):
                if time.monotonic() - started_at > VIDEO_THUMBNAIL_TIMEOUT_SECONDS:
                    return None, metadata
                if not capture.grab():
                    break

        success, frame = capture.read()
        if not success or frame is None:
            if time.monotonic() - started_at > VIDEO_THUMBNAIL_TIMEOUT_SECONDS:
                return None, metadata
            capture.set(cv2_module.CAP_PROP_POS_FRAMES, 0)
            success, frame = capture.read()
        if not success or frame is None:
            return None, metadata

        height, width = frame.shape[:2]
        metadata = build_image_metadata(file_path, QSize(width, height))
        rgb_frame = cv2_module.cvtColor(frame, cv2_module.COLOR_BGR2RGB)
        bytes_per_line = rgb_frame.strides[0]
        qimage = QImage(rgb_frame.data, width, height, bytes_per_line, QImage.Format.Format_RGB888).copy()
        if target_size.isValid():
            qimage = qimage.scaled(
                target_size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        set_cached_image_preview(file_path, target_size, qimage, metadata)
        return qimage, metadata
    finally:
        capture.release()


def read_scaled_image(file_path, target_size):
    metadata = build_image_metadata(file_path, QSize())
    if not file_path or not os.path.exists(file_path):
        return None, metadata

    if str(file_path).lower().endswith(SCAN_TYPE_PRESETS["video"]):
        return read_video_thumbnail(file_path, target_size)

    cached = get_cached_image_preview(file_path, target_size)
    if cached is not None:
        return cached

    reader = QImageReader(file_path)
    reader.setAutoTransform(True)
    original_size = reader.size()
    metadata = build_image_metadata(file_path, original_size)
    if original_size.isValid() and target_size.isValid():
        reader.setScaledSize(original_size.scaled(target_size, Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        return None, metadata
    set_cached_image_preview(file_path, target_size, image, metadata)
    return image, metadata


class ImageLoadTaskSignals(QObject):
    finished = pyqtSignal(str, int, object, dict)


class ImageLoadTask(QRunnable):
    def __init__(self, panel_key, request_id, file_path, target_size):
        super().__init__()
        self.panel_key = panel_key
        self.request_id = request_id
        self.file_path = file_path
        self.target_size = target_size
        self.signals = ImageLoadTaskSignals()

    def run(self):
        image, metadata = read_scaled_image(self.file_path, self.target_size)
        self.signals.finished.emit(self.panel_key, self.request_id, image, metadata)


class SessionSaveTaskSignals(QObject):
    finished = pyqtSignal(str)
    failed = pyqtSignal(str)


class SessionSaveTask(QRunnable):
    def __init__(self, file_path, payload):
        super().__init__()
        self.file_path = file_path
        self.payload = payload
        self.signals = SessionSaveTaskSignals()

    def run(self):
        try:
            with open(self.file_path, "w", encoding="utf-8") as file:
                json.dump(self.payload, file, ensure_ascii=False, indent=2)
            self.signals.finished.emit(self.file_path)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class ZoomableImageLabel(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._original_pixmap = None
        self._zoom_factor = 1.0
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet("background: #fafafa;")
        self.setMinimumSize(400, 400)

    def set_preview_pixmap(self, pixmap):
        self._original_pixmap = pixmap
        if pixmap is None or pixmap.isNull():
            self.clear()
            self.setText("图片加载失败")
            return
        fit_scale = min(1.0, 560 / max(1, pixmap.width()), 560 / max(1, pixmap.height()))
        self._zoom_factor = max(fit_scale, 0.1)
        self._apply_zoom()

    def wheelEvent(self, event):
        if self._original_pixmap is None or self._original_pixmap.isNull():
            super().wheelEvent(event)
            return
        if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            event.ignore()
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        if delta > 0:
            self._zoom_factor = min(self._zoom_factor * 1.06, 8.0)
        else:
            self._zoom_factor = max(self._zoom_factor / 1.06, 0.05)
        self._apply_zoom()
        event.accept()

    def _apply_zoom(self):
        if self._original_pixmap is None or self._original_pixmap.isNull():
            return
        width = max(1, int(self._original_pixmap.width() * self._zoom_factor))
        height = max(1, int(self._original_pixmap.height() * self._zoom_factor))
        scaled = self._original_pixmap.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setPixmap(scaled)
        self.resize(scaled.size())

    def reset_zoom(self):
        if self._original_pixmap is None or self._original_pixmap.isNull():
            return
        fit_scale = min(1.0, 560 / max(1, self._original_pixmap.width()), 560 / max(1, self._original_pixmap.height()))
        self._zoom_factor = max(fit_scale, 0.1)
        self._apply_zoom()


def get_feature():
    return {
        "name": "双盘重复文件检查",
        "widget": DuplicateCompareWidget,
        "category": "工具集",
        "icon": "",
    }


class DuplicateResultTableModel(QAbstractTableModel):
    HEADERS = ["文件名", "大小 (MB)", "盘A相对路径", "盘B相对路径", "盘A完整路径", "盘B完整路径", "Hash校验"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = []

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self.HEADERS)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row_info = self._rows[index.row()]
        column = index.column()
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if column == 0:
                return row_info.get("name", "")
            if column == 1:
                return float(row_info.get("size_mb", 0.0))
            if column == 2:
                return row_info.get("relative_a", "")
            if column == 3:
                return row_info.get("relative_b", "")
            if column == 4:
                return row_info.get("path_a", "")
            if column == 5:
                return row_info.get("path_b", "")
            if column == 6:
                return row_info.get("verify_text") or ("是" if row_info.get("verified_hash") else "否")
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == 4:
                return row_info.get("path_a", "")
            if column == 5:
                return row_info.get("path_b", "")
        if role == Qt.ItemDataRole.UserRole:
            return row_info
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return super().headerData(section, orientation, role)

    def append_rows(self, rows):
        if not rows:
            return
        normalized_rows = [ResultRow.from_mapping(row_info) for row_info in rows]
        start_row = len(self._rows)
        end_row = start_row + len(normalized_rows) - 1
        self.beginInsertRows(QModelIndex(), start_row, end_row)
        self._rows.extend(normalized_rows)
        self.endInsertRows()

    def clear(self):
        if not self._rows:
            return
        self.beginResetModel()
        self._rows = []
        self.endResetModel()

    def get_row(self, row):
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rows(self):
        return list(self._rows)

    def serialized_rows(self):
        return [row_info.to_dict() for row_info in self._rows]

    def remove_rows(self, source_rows):
        rows = sorted({row for row in source_rows if 0 <= row < len(self._rows)}, reverse=True)
        for row in rows:
            self.beginRemoveRows(QModelIndex(), row, row)
            del self._rows[row]
            self.endRemoveRows()


class DirectoryAggregationTableModel(QAbstractTableModel):
    HEADERS = ["盘A目录", "盘B目录", "重复文件数", "总大小 (MB)", "已校验数", "扩展名分布"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = []

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self.HEADERS)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row_info = self._rows[index.row()]
        column = index.column()
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if column == 0:
                return row_info.get("dir_a", "")
            if column == 1:
                return row_info.get("dir_b", "")
            if column == 2:
                return int(row_info.get("count", 0))
            if column == 3:
                return float(row_info.get("size_mb", 0.0))
            if column == 4:
                return int(row_info.get("verified_count", 0))
            if column == 5:
                return row_info.get("extensions", "")
        if role == Qt.ItemDataRole.UserRole:
            return row_info
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return super().headerData(section, orientation, role)

    def set_rows(self, rows):
        self.beginResetModel()
        self._rows = [DirectoryAggregationRow.from_mapping(row_info) for row_info in rows]
        self.endResetModel()

    def clear(self):
        self.set_rows([])

    def get_row(self, row):
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rows(self):
        return list(self._rows)

    def serialized_rows(self):
        return [row_info.to_dict() for row_info in self._rows]


class ResultFilterProxyModel(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.verify_mode = "all"
        self.extension_filter = ""
        self.directory_group_filter = None

    def set_filters(self, verify_mode, extension_filter, directory_group_filter):
        self.verify_mode = verify_mode or "all"
        self.extension_filter = extension_filter or ""
        self.directory_group_filter = tuple(directory_group_filter) if directory_group_filter else None
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row, source_parent):
        source_model = self.sourceModel()
        row_info = source_model.get_row(source_row) if source_model else None
        if not row_info:
            return False

        verify_text = row_info.get("verify_text") or ("是" if row_info.get("verified_hash") else "否")
        if self.verify_mode == "verified" and verify_text != "是":
            return False
        if self.verify_mode == "unverified" and verify_text == "是":
            return False

        if self.directory_group_filter is not None:
            relative_a = row_info.get("relative_a", "")
            relative_b = row_info.get("relative_b", "")
            group_key = (os.path.dirname(relative_a) or ".", os.path.dirname(relative_b) or ".")
            if group_key != self.directory_group_filter:
                return False

        if self.extension_filter:
            file_name = row_info.get("name", "")
            extension = os.path.splitext(file_name)[1].lower() or NO_EXTENSION_TOKEN
            if extension != self.extension_filter:
                return False
        return True


class DuplicateResultTable(QTableView):
    def __init__(self, path_getter, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.path_getter = path_getter
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)

    def startDrag(self, supported_actions):
        selection_model = self.selectionModel()
        if selection_model is None:
            return
        selected_rows = sorted({index.row() for index in selection_model.selectedRows()})
        if not selected_rows:
            return

        urls = []
        for proxy_row in selected_rows:
            source_row = self._source_row_from_proxy_row(proxy_row)
            drag_path = self.path_getter(source_row)
            if drag_path and os.path.exists(drag_path):
                urls.append(QUrl.fromLocalFile(drag_path))

        if not urls:
            return

        mime_data = QMimeData()
        mime_data.setUrls(urls)
        drag = QDrag(self)
        drag.setMimeData(mime_data)
        drag.exec(Qt.DropAction.CopyAction)

    def _source_row_from_proxy_row(self, proxy_row):
        model = self.model()
        if model is None:
            return proxy_row
        proxy_index = model.index(proxy_row, 0)
        if not proxy_index.isValid() or not hasattr(model, "mapToSource"):
            return proxy_row
        return model.mapToSource(proxy_index).row()


class DuplicateScanWorker(QObject):
    progress_update = pyqtSignal(str)
    row_found = pyqtSignal(dict)
    finished = pyqtSignal(str)
    stage_update = pyqtSignal(int, int, str)
    hash_mode_update = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._is_running = False
        self._hash_cache = {}
        self._hash_cache_lock = threading.Lock()
        self._hash_executor = None
        self._hash_executor_lock = threading.Lock()
        self._eta_windows = {}

    @pyqtSlot(str, str, int, str, str, bool, bool, int, bool, bool, int, bool, bool, bool, str, str, bool)
    def start_scan(
        self,
        folder_a,
        folder_b,
        min_size_mb,
        scan_type,
        custom_exts,
        use_hash_verification,
        large_file_partial_hash_only,
        partial_hash_threshold_mb,
        partial_hash_video_only,
        use_similar_image_mode,
        similar_image_distance,
        use_parallel_hash,
        single_directory_mode,
        ignore_filename,
        similarity_algorithm,
        excluded_dir_names,
        skip_hidden_system,
    ):
        if self._is_running:
            return
        self._is_running = True
        self._hash_cache.clear()
        self._eta_windows.clear()
        self.stage_update.emit(0, 3, "准备扫描...")
        similarity_algorithm = normalize_similarity_algorithm(similarity_algorithm)
        excluded_dir_names = parse_excluded_dir_names(excluded_dir_names)
        if similarity_algorithm != "dhash" and _imagehash_lib is None:
            self.progress_update.emit("未检测到 ImageHash，pHash/wHash 已自动回退为 dHash。")
            similarity_algorithm = "dhash"
        enable_hash_parallel = use_hash_verification and not use_similar_image_mode and use_parallel_hash
        with self._hash_executor_lock:
            self._hash_executor = (
                concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(2, os.cpu_count() or 2)))
                if enable_hash_parallel
                else None
            )
        if use_similar_image_mode:
            self.hash_mode_update.emit(f"哈希模式: 相似图片 {similarity_algorithm}")
            self.progress_update.emit(f"已启用相似图片模式，算法 {similarity_algorithm}，汉明距离阈值 {similar_image_distance}。")
        elif use_hash_verification:
            if enable_hash_parallel:
                self.hash_mode_update.emit(f"哈希模式: 并发 | {get_file_hash_backend_label()}")
                self.progress_update.emit(f"已启用并发哈希，当前算法 {get_file_hash_backend_label()}，本地哈希缓存已启用。")
            else:
                self.hash_mode_update.emit(f"哈希模式: 串行 | {get_file_hash_backend_label()}")
                self.progress_update.emit(f"当前使用串行哈希，算法 {get_file_hash_backend_label()}，本地哈希缓存已启用。")
        else:
            self.hash_mode_update.emit("哈希模式: 未启用内容校验")

        min_size_bytes = int(max(0, min_size_mb) * 1024 * 1024)
        partial_hash_threshold_bytes = int(max(0, partial_hash_threshold_mb) * 1024 * 1024)
        extensions = self._resolve_extensions(scan_type, custom_exts)
        matched_count = 0
        hash_stage_emitted = False
        index_count = 0
        scan_count = 0
        hash_count = 0
        stage1_started_at = time.monotonic()
        stage2_started_at = None
        stage3_started_at = None
        finish_message = ""

        try:
            if use_similar_image_mode:
                matched_count = self._scan_similar_images(
                    folder_a,
                    folder_a if single_directory_mode else folder_b,
                    min_size_bytes,
                    extensions,
                    similar_image_distance,
                    stage1_started_at,
                    single_directory_mode,
                    similarity_algorithm,
                    excluded_dir_names,
                    skip_hidden_system,
                )
                finish_message = f"扫描完成，共找到 {matched_count} 组相似图片。"
            elif single_directory_mode:
                matched_count = self._scan_single_directory_duplicates(
                    folder_a,
                    min_size_bytes,
                    extensions,
                    use_hash_verification,
                    large_file_partial_hash_only,
                    partial_hash_threshold_bytes,
                    partial_hash_video_only,
                    ignore_filename,
                    stage1_started_at,
                    excluded_dir_names,
                    skip_hidden_system,
                )
                finish_message = f"扫描完成，共找到 {matched_count} 组单目录重复文件。"
            else:
                self.stage_update.emit(1, 3, "阶段 1/3：索引盘B")
                index_b, index_count = self._build_index(
                    folder_b,
                    min_size_bytes,
                    extensions,
                    "盘B",
                    ignore_filename,
                    excluded_dir_names,
                    skip_hidden_system,
                )
                if not self._is_running:
                    self._shutdown_hash_executor(wait=False, cancel_futures=True)
                    self.finished.emit("扫描已停止。")
                    return
                stage1_elapsed = time.monotonic() - stage1_started_at
                self.stage_update.emit(
                    1,
                    3,
                    f"阶段 1/3：索引盘B（已索引 {index_count} 个文件，耗时 {format_eta(stage1_elapsed)}）",
                )

                self.stage_update.emit(2, 3, "阶段 2/3：扫描盘A")
                self.progress_update.emit("开始比对盘A...")
                total_scan_candidates = self._count_matching_files(
                    folder_a,
                    min_size_bytes,
                    extensions,
                    excluded_dir_names,
                    skip_hidden_system,
                )
                stage2_started_at = time.monotonic()
                for full_path_a, filename, size_bytes in self._iter_files(folder_a, excluded_dir_names, skip_hidden_system):
                    if not self._match_extension(full_path_a, extensions):
                        continue
                    if size_bytes < min_size_bytes:
                        continue
                    scan_count += 1
                    if scan_count == 1 or scan_count % 200 == 0:
                        self._record_eta_sample("scan", scan_count)
                        eta_text = self._estimate_remaining_time(
                            stage2_started_at,
                            scan_count,
                            total_scan_candidates,
                            "scan",
                        )
                        self.stage_update.emit(
                            2,
                            3,
                            f"阶段 2/3：扫描盘A（已扫描 {scan_count}/{total_scan_candidates} 个文件，预计剩余 {eta_text}）",
                        )

                    key = self._build_candidate_key(filename, size_bytes, ignore_filename)
                    matches_b = index_b.get(key, [])
                    if not matches_b:
                        continue

                    self.progress_update.emit(f"发现重复: {filename}")
                    relative_a = self._safe_relpath(full_path_a, folder_a)
                    for full_path_b in matches_b:
                        if use_hash_verification:
                            if not hash_stage_emitted:
                                self.stage_update.emit(3, 3, "阶段 3/3：哈希校验中")
                                hash_stage_emitted = True
                                stage3_started_at = time.monotonic()
                            hash_count += 1
                            if hash_count == 1 or hash_count % 50 == 0:
                                self._record_eta_sample("hash", hash_count)
                                estimated_total_hash = max(hash_count, matched_count + len(matches_b))
                                eta_text = self._estimate_remaining_time(
                                    stage3_started_at,
                                    hash_count,
                                    estimated_total_hash,
                                    "hash",
                                )
                                self.stage_update.emit(
                                    3,
                                    3,
                                    f"阶段 3/3：哈希校验中（已校验 {hash_count} 组，预计剩余 {eta_text}）",
                                )
                            match_state = self._files_match_by_hash(
                                full_path_a,
                                full_path_b,
                                filename,
                                size_bytes,
                                large_file_partial_hash_only,
                                partial_hash_threshold_bytes,
                                partial_hash_video_only,
                            )
                            if match_state == "mismatch":
                                continue
                            if match_state == "access_denied":
                                verify_text = "访问被拒绝"
                            else:
                                verify_text = "是"
                        else:
                            verify_text = "否"

                        row_info = {
                            "name": filename,
                            "size_mb": round(size_bytes / (1024 * 1024), 2),
                            "size_bytes": size_bytes,
                            "relative_a": relative_a,
                            "relative_b": self._safe_relpath(full_path_b, folder_b),
                            "path_a": full_path_a,
                            "path_b": full_path_b,
                            "verified_hash": verify_text == "是",
                            "verify_text": verify_text,
                        }
                        self.row_found.emit(row_info)
                        matched_count += 1
                finish_message = f"扫描完成，共找到 {matched_count} 组重复文件。"
        except Exception as exc:
            self.finished.emit(f"扫描失败: {exc}")
            self._is_running = False
            self._shutdown_hash_executor(wait=False, cancel_futures=True)
            return

        if self._is_running:
            self.finished.emit(finish_message or f"扫描完成，共找到 {matched_count} 组重复文件。")
        else:
            if use_similar_image_mode:
                suffix = "组相似图片"
            elif single_directory_mode:
                suffix = "组单目录重复文件"
            else:
                suffix = "组重复文件"
            self.finished.emit(f"扫描已停止，已找到 {matched_count} {suffix}。")
        self._is_running = False
        self.stage_update.emit(3, 3, "阶段 3/3：扫描完成")
        self._shutdown_hash_executor(wait=True, cancel_futures=False)

    def _scan_similar_images(
        self,
        folder_a,
        folder_b,
        min_size_bytes,
        extensions,
        similar_image_distance,
        stage1_started_at,
        single_directory_mode=False,
        similarity_algorithm="dhash",
        excluded_dir_names=None,
        skip_hidden_system=False,
    ):
        target_label = "单目录" if single_directory_mode else "盘B"
        self.stage_update.emit(1, 3, f"阶段 1/3：建立{target_label}相似图片索引")
        tree, index_count = self._build_similarity_index(
            folder_b,
            min_size_bytes,
            extensions,
            target_label,
            similarity_algorithm,
            excluded_dir_names,
            skip_hidden_system,
        )
        if not self._is_running:
            return 0

        stage1_elapsed = time.monotonic() - stage1_started_at
        self.stage_update.emit(
            1,
            3,
            f"阶段 1/3：建立{target_label}相似图片索引（已索引 {index_count} 张图片，耗时 {format_eta(stage1_elapsed)}）",
        )

        self.stage_update.emit(2, 3, "阶段 2/3：扫描盘A图片")
        total_scan_candidates = self._count_matching_files(
            folder_a,
            min_size_bytes,
            extensions,
            excluded_dir_names,
            skip_hidden_system,
        )
        stage2_started_at = time.monotonic()
        stage3_started_at = None
        self.progress_update.emit("开始比对盘A相似图片...")
        matched_count = 0
        scan_count = 0
        compare_count = 0

        for full_path_a, filename, size_bytes in self._iter_files(folder_a, excluded_dir_names, skip_hidden_system):
            if not self._match_extension(full_path_a, extensions):
                continue
            if size_bytes < min_size_bytes:
                continue

            scan_count += 1
            if scan_count == 1 or scan_count % 100 == 0:
                self._record_eta_sample("similar_scan", scan_count)
                eta_text = self._estimate_remaining_time(
                    stage2_started_at,
                    scan_count,
                    total_scan_candidates,
                    "similar_scan",
                )
                self.stage_update.emit(
                    2,
                    3,
                    f"阶段 2/3：扫描盘A图片（已扫描 {scan_count}/{total_scan_candidates} 张，预计剩余 {eta_text}）",
                )

            hash_a = compute_image_similarity_hash(full_path_a, similarity_algorithm)
            if hash_a is None:
                continue

            if stage3_started_at is None:
                stage3_started_at = time.monotonic()
                self.stage_update.emit(3, 3, "阶段 3/3：相似度比对中")

            matches_b = tree.query(hash_a, similar_image_distance)
            if not matches_b:
                continue

            relative_a = self._safe_relpath(full_path_a, folder_a)
            seen_pairs = set()
            for distance, payload in sorted(matches_b, key=lambda item: (item[0], item[1]["path"])):
                if single_directory_mode and payload["path"] <= full_path_a:
                    continue
                compare_count += 1
                if compare_count == 1 or compare_count % 50 == 0:
                    estimated_total = max(compare_count, scan_count)
                    self._record_eta_sample("similar_match", compare_count)
                    eta_text = self._estimate_remaining_time(
                        stage3_started_at,
                        compare_count,
                        estimated_total,
                        "similar_match",
                    )
                    self.stage_update.emit(
                        3,
                        3,
                        f"阶段 3/3：相似度比对中（已找到 {compare_count} 组候选，预计剩余 {eta_text}）",
                    )

                pair_key = (full_path_a, payload["path"])
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                row_info = {
                    "name": filename,
                    "size_mb": round(size_bytes / (1024 * 1024), 2),
                    "size_bytes": size_bytes,
                    "relative_a": relative_a,
                    "relative_b": self._safe_relpath(payload["path"], folder_b),
                    "path_a": full_path_a,
                    "path_b": payload["path"],
                    "verified_hash": False,
                    "verify_text": f"相似({distance})",
                }
                self.row_found.emit(row_info)
                matched_count += 1
        return matched_count

    def _build_similarity_index(
        self,
        folder_path,
        min_size_bytes,
        extensions,
        label,
        similarity_algorithm="dhash",
        excluded_dir_names=None,
        skip_hidden_system=False,
    ):
        tree = SimilarHashIndex()
        indexed_count = 0
        self.progress_update.emit(f"正在建立{label}相似图片索引...")
        for full_path, filename, size_bytes in self._iter_files(folder_path, excluded_dir_names, skip_hidden_system):
            if not self._match_extension(full_path, extensions):
                continue
            if size_bytes < min_size_bytes:
                continue
            hash_value = compute_image_similarity_hash(full_path, similarity_algorithm)
            if hash_value is None:
                continue
            tree.add(
                hash_value,
                {
                    "path": full_path,
                    "name": filename,
                    "size_bytes": size_bytes,
                },
            )
            indexed_count += 1
            if indexed_count == 1 or indexed_count % 100 == 0:
                self.stage_update.emit(1, 3, f"阶段 1/3：建立{label}相似图片索引（已索引 {indexed_count} 张图片）")
        return tree, indexed_count

    def _build_index(
        self,
        folder_path,
        min_size_bytes,
        extensions,
        label,
        ignore_filename=False,
        excluded_dir_names=None,
        skip_hidden_system=False,
    ):
        index = {}
        indexed_count = 0
        self.progress_update.emit(f"正在索引{label}...")
        for full_path, filename, size_bytes in self._iter_files(folder_path, excluded_dir_names, skip_hidden_system):
            if not self._match_extension(full_path, extensions):
                continue
            if size_bytes < min_size_bytes:
                continue
            key = self._build_candidate_key(filename, size_bytes, ignore_filename)
            index.setdefault(key, []).append(full_path)
            indexed_count += 1
            if indexed_count == 1 or indexed_count % 200 == 0:
                self.stage_update.emit(1, 3, f"阶段 1/3：索引{label}（已索引 {indexed_count} 个文件）")
        return index, indexed_count

    def _scan_single_directory_duplicates(
        self,
        root_folder,
        min_size_bytes,
        extensions,
        use_hash_verification,
        large_file_partial_hash_only,
        partial_hash_threshold_bytes,
        partial_hash_video_only,
        ignore_filename,
        stage1_started_at,
        excluded_dir_names=None,
        skip_hidden_system=False,
    ):
        self.stage_update.emit(1, 3, "阶段 1/3：索引单目录")
        index_map, index_count = self._build_index(
            root_folder,
            min_size_bytes,
            extensions,
            "单目录",
            ignore_filename,
            excluded_dir_names,
            skip_hidden_system,
        )
        if not self._is_running:
            return 0

        stage1_elapsed = time.monotonic() - stage1_started_at
        self.stage_update.emit(
            1,
            3,
            f"阶段 1/3：索引单目录（已索引 {index_count} 个文件，耗时 {format_eta(stage1_elapsed)}）",
        )
        candidate_groups = [paths for paths in index_map.values() if len(paths) > 1]
        total_groups = max(1, len(candidate_groups))
        self.stage_update.emit(2, 3, "阶段 2/3：分析重复组")
        group_started_at = time.monotonic()
        matched_count = 0
        hash_count = 0
        hash_stage_emitted = False

        for group_index, group_paths in enumerate(candidate_groups, start=1):
            if not self._is_running:
                break
            if group_index == 1 or group_index % 50 == 0:
                self._record_eta_sample("single_group", group_index)
                eta_text = self._estimate_remaining_time(group_started_at, group_index, total_groups, "single_group")
                self.stage_update.emit(
                    2,
                    3,
                    f"阶段 2/3：分析重复组（已处理 {group_index}/{total_groups} 组，预计剩余 {eta_text}）",
                )

            sorted_paths = sorted(group_paths)
            for left_index in range(len(sorted_paths)):
                path_a = sorted_paths[left_index]
                for right_index in range(left_index + 1, len(sorted_paths)):
                    path_b = sorted_paths[right_index]
                    if use_hash_verification:
                        if not hash_stage_emitted:
                            hash_stage_emitted = True
                            self.stage_update.emit(3, 3, "阶段 3/3：哈希校验中")
                            hash_started_at = time.monotonic()
                        hash_count += 1
                        if hash_count == 1 or hash_count % 50 == 0:
                            self._record_eta_sample("single_hash", hash_count)
                            estimated_total = max(hash_count, total_groups)
                            eta_text = self._estimate_remaining_time(hash_started_at, hash_count, estimated_total, "single_hash")
                            self.stage_update.emit(
                                3,
                                3,
                                f"阶段 3/3：哈希校验中（已校验 {hash_count} 组，预计剩余 {eta_text}）",
                            )
                        size_bytes = self._safe_getsize(path_a)
                        match_state = self._files_match_by_hash(
                            path_a,
                            path_b,
                            os.path.basename(path_a),
                            size_bytes,
                            large_file_partial_hash_only,
                            partial_hash_threshold_bytes,
                            partial_hash_video_only,
                        )
                        if match_state == "mismatch":
                            continue
                        verify_text = "访问被拒绝" if match_state == "access_denied" else "是"
                    else:
                        size_bytes = self._safe_getsize(path_a)
                        verify_text = "否"

                    row_info = {
                        "name": os.path.basename(path_a),
                        "size_mb": round(size_bytes / (1024 * 1024), 2) if size_bytes >= 0 else 0,
                        "size_bytes": size_bytes,
                        "relative_a": self._safe_relpath(path_a, root_folder),
                        "relative_b": self._safe_relpath(path_b, root_folder),
                        "path_a": path_a,
                        "path_b": path_b,
                        "verified_hash": verify_text == "是",
                        "verify_text": verify_text,
                    }
                    self.row_found.emit(row_info)
                    matched_count += 1
        return matched_count

    def _build_candidate_key(self, filename, size_bytes, ignore_filename):
        if ignore_filename:
            return size_bytes
        return (str(filename).lower(), size_bytes)

    def _count_matching_files(self, root_path, min_size_bytes, extensions, excluded_dir_names=None, skip_hidden_system=False):
        count = 0
        for full_path, _filename, size_bytes in self._iter_files(root_path, excluded_dir_names, skip_hidden_system):
            if not self._match_extension(full_path, extensions):
                continue
            if size_bytes < min_size_bytes:
                continue
            count += 1
        return max(1, count)

    def _iter_files(self, root_path, excluded_dir_names=None, skip_hidden_system=False):
        stack = [root_path]
        excluded_dir_names = excluded_dir_names or set()
        while stack and self._is_running:
            current_path = stack.pop()
            try:
                with os.scandir(current_path) as entries:
                    for entry in entries:
                        if not self._is_running:
                            return
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                dir_name = str(entry.name).lower()
                                if dir_name in excluded_dir_names:
                                    continue
                                if skip_hidden_system:
                                    dir_stat = entry.stat(follow_symlinks=False)
                                    if is_hidden_or_system_name(entry.name) or has_hidden_or_system_attributes(dir_stat):
                                        continue
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                stat_info = entry.stat(follow_symlinks=False)
                                if skip_hidden_system and (
                                    is_hidden_or_system_name(entry.name) or has_hidden_or_system_attributes(stat_info)
                                ):
                                    continue
                                yield entry.path, entry.name, stat_info.st_size
                        except OSError:
                            continue
            except OSError:
                continue

    def _resolve_extensions(self, scan_type, custom_exts):
        if scan_type == "custom":
            ext_list = []
            for part in str(custom_exts or "").split(","):
                clean = part.strip().lower()
                if not clean:
                    continue
                if not clean.startswith("."):
                    clean = "." + clean
                ext_list.append(clean)
            return tuple(ext_list)
        return SCAN_TYPE_PRESETS.get(scan_type, ())

    def _match_extension(self, full_path, extensions):
        if not extensions:
            return True
        return full_path.lower().endswith(extensions)

    def _safe_relpath(self, path, root):
        try:
            return os.path.relpath(path, root)
        except Exception:
            return path

    def _get_file_hash(self, full_path, stage):
        stage_cache_key = get_hash_stage_cache_key(stage)
        with self._hash_cache_lock:
            cached = self._hash_cache.get(full_path, {})
            if stage in cached:
                return cached[stage]
        persistent_cached = FILE_HASH_CACHE.get_hash(full_path, stage_cache_key, FILE_HASH_BACKEND)
        if persistent_cached is not None:
            with self._hash_cache_lock:
                self._hash_cache.setdefault(full_path, {})[stage] = persistent_cached
            return persistent_cached
        try:
            if stage == "partial":
                digest = self._compute_partial_hash(full_path)
            else:
                digest = self._compute_full_hash(full_path)
            if not self._is_running:
                return None
            with self._hash_cache_lock:
                self._hash_cache.setdefault(full_path, {})[stage] = digest
            FILE_HASH_CACHE.set_hash(full_path, stage_cache_key, FILE_HASH_BACKEND, digest)
            return digest
        except PermissionError:
            return "ACCESS_DENIED"
        except Exception:
            return None

    def _compute_partial_hash(self, full_path):
        file_size = os.path.getsize(full_path)
        positions = [0]
        if file_size > HASH_SAMPLE_SIZE * 2:
            positions.append(max(0, file_size // 2 - HASH_SAMPLE_SIZE // 2))
        if file_size > HASH_SAMPLE_SIZE * 3:
            positions.append(max(0, file_size - HASH_SAMPLE_SIZE))

        hasher = create_file_hasher()
        seen_positions = set()
        with open(full_path, "rb") as file:
            for position in positions:
                if not self._is_running:
                    return None
                if position in seen_positions:
                    continue
                seen_positions.add(position)
                file.seek(position)
                hasher.update(file.read(HASH_SAMPLE_SIZE))
        return hasher.hexdigest()

    def _compute_full_hash(self, full_path):
        hasher = create_file_hasher()
        file_size = self._safe_getsize(full_path)
        if file_size <= 0:
            return hasher.hexdigest()
        try:
            with open(full_path, "rb") as file:
                with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as mapped_file:
                    if not self._is_running:
                        return None
                    hasher.update(mapped_file)
            return hasher.hexdigest()
        except (ValueError, OSError, BufferError):
            pass

        with open(full_path, "rb") as file:
            while self._is_running:
                chunk = file.read(FULL_HASH_CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()

    def _files_match_by_hash(
        self,
        path_a,
        path_b,
        filename,
        size_bytes,
        large_file_partial_hash_only,
        partial_hash_threshold_bytes,
        partial_hash_video_only,
    ):
        use_partial_hash = self._should_use_partial_hash(
            filename,
            size_bytes,
            large_file_partial_hash_only,
            partial_hash_threshold_bytes,
            partial_hash_video_only,
        )
        if use_partial_hash:
            partial_a, partial_b = self._get_hash_pair(path_a, path_b, "partial")
            if partial_a == "ACCESS_DENIED" or partial_b == "ACCESS_DENIED":
                return "access_denied"
            if partial_a is None or partial_b is None or partial_a != partial_b:
                return "mismatch"
        full_a, full_b = self._get_hash_pair(path_a, path_b, "full")
        if full_a == "ACCESS_DENIED" or full_b == "ACCESS_DENIED":
            return "access_denied"
        if full_a is not None and full_b is not None and full_a == full_b:
            return "match"
        return "mismatch"

    def _should_use_partial_hash(
        self,
        filename,
        size_bytes,
        large_file_partial_hash_only,
        partial_hash_threshold_bytes,
        partial_hash_video_only,
    ):
        if partial_hash_video_only and not self._is_video_file(filename):
            return False
        if large_file_partial_hash_only:
            return size_bytes >= partial_hash_threshold_bytes
        return True

    def _is_video_file(self, file_name):
        return str(file_name).lower().endswith(SCAN_TYPE_PRESETS["video"])

    def _get_hash_pair(self, path_a, path_b, stage):
        with self._hash_executor_lock:
            executor = self._hash_executor
        if executor is None:
            return self._get_file_hash(path_a, stage), self._get_file_hash(path_b, stage)
        future_a = executor.submit(self._get_file_hash, path_a, stage)
        future_b = executor.submit(self._get_file_hash, path_b, stage)
        return future_a.result(), future_b.result()

    def _shutdown_hash_executor(self, wait, cancel_futures):
        with self._hash_executor_lock:
            executor = self._hash_executor
            self._hash_executor = None
        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=cancel_futures)

    def _safe_getsize(self, path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    def _estimate_remaining_time(self, started_at, processed_count, total_count, stage_key=None):
        if not started_at or processed_count <= 0 or total_count <= processed_count:
            return "0秒" if total_count <= processed_count else "估算中"
        rate = self._get_smoothed_rate(stage_key)
        if rate and rate > 0:
            remaining = max(0, total_count - processed_count) / rate
            return format_eta(remaining)

        elapsed = time.monotonic() - started_at
        if elapsed <= 0:
            return "估算中"
        remaining = (elapsed / processed_count) * max(0, total_count - processed_count)
        return format_eta(remaining)

    def _record_eta_sample(self, stage_key, processed_count):
        if not stage_key or processed_count <= 0:
            return
        window = self._eta_windows.setdefault(stage_key, deque(maxlen=ETA_SMOOTHING_WINDOW))
        window.append((time.monotonic(), processed_count))

    def _get_smoothed_rate(self, stage_key):
        if not stage_key:
            return None
        window = self._eta_windows.get(stage_key)
        if not window or len(window) < 2:
            return None
        start_time, start_count = window[0]
        end_time, end_count = window[-1]
        delta_time = end_time - start_time
        delta_count = end_count - start_count
        if delta_time <= 0 or delta_count <= 0:
            return None
        return delta_count / delta_time

    def stop(self):
        self._is_running = False
        self._shutdown_hash_executor(wait=False, cancel_futures=True)


class LargeImagePreviewDialog(QDialog):
    def __init__(self, preview_rows, current_index, parent=None):
        super().__init__(parent)
        self.preview_rows = preview_rows
        self.current_index = max(0, min(current_index, len(preview_rows) - 1)) if preview_rows else 0
        self._request_ids = {"a": 0, "b": 0}
        self._thread_pool = QThreadPool.globalInstance()
        resize_dialog_to_available_screen(self, 0.84, 0.82, 920, 620)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)

        self.panel_a = self._build_image_panel("盘A")
        self.panel_b = self._build_image_panel("盘B")
        layout.addWidget(self.panel_a["frame"])
        layout.addWidget(self.panel_b["frame"])
        self._load_current_pair()

    def _build_image_panel(self, title):
        frame = QFrame()
        frame.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border: 1px solid #EAEAEA;
                border-radius: 10px;
            }
            QLabel {
                border: none;
                color: #444;
            }
            """
        )
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        title_label = QLabel(title)
        title_label.setStyleSheet(font_style(FONT_PT_SECTION_TITLE, weight="bold"))
        layout.addWidget(title_label)

        info_label = QLabel("文件名: -\n大小: -\n分辨率: -\n目录: -")
        info_label.setWordWrap(True)
        info_label.setStyleSheet(
            compose_styles(
                font_style(FONT_PT_META, color="#555"),
                "background: #fafafa",
                "border-radius: 6px",
                "padding: 8px",
            )
        )
        layout.addWidget(info_label)

        path_label = QLabel("-")
        path_label.setWordWrap(True)
        path_label.setStyleSheet(font_style(FONT_PT_META, color="#777"))
        layout.addWidget(path_label)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(False)
        scroll_area.setStyleSheet("background: #fafafa; border-radius: 8px;")

        image_label = ZoomableImageLabel()

        scroll_area.setWidget(image_label)
        layout.addWidget(scroll_area, 1)
        hint_label = QLabel("滚轮可缩放图片，滚动条可查看局部。")
        hint_label.setStyleSheet(font_style(FONT_PT_META, color="#777"))
        layout.addWidget(hint_label)
        return {"frame": frame, "path_label": path_label, "image_label": image_label, "info_label": info_label}

    def _load_current_pair(self):
        if not self.preview_rows:
            self.setWindowTitle("重复媒体大图预览")
            self._set_panel_content(self.panel_a, "")
            self._set_panel_content(self.panel_b, "")
            return

        row_info = self.preview_rows[self.current_index]
        self.setWindowTitle(f"重复媒体大图预览 {self.current_index + 1}/{len(self.preview_rows)}")
        self._set_panel_content(self.panel_a, row_info.get("path_a", ""))
        self._set_panel_content(self.panel_b, row_info.get("path_b", ""))

    def _set_panel_content(self, panel, file_path):
        panel_key = "a" if panel is self.panel_a else "b"
        self._request_ids[panel_key] += 1
        request_id = self._request_ids[panel_key]
        panel["path_label"].setText(file_path or "-")
        image_label = panel["image_label"]
        image_label.clear()
        panel["info_label"].setText(self._build_file_info(file_path))
        if not file_path or not os.path.exists(file_path):
            image_label.setText("没有可预览的图片")
            return
        image_label.setText("图片加载中...")
        task = ImageLoadTask(panel_key, request_id, file_path, PREVIEW_TARGET_SIZE)
        task.signals.finished.connect(self._on_image_loaded)
        self._thread_pool.start(task)

    def _build_file_info(self, file_path):
        if not file_path or not os.path.exists(file_path):
            return "文件名: -\n大小: -\n分辨率: -\n目录: -"
        metadata = build_preview_metadata(file_path)
        return self._format_metadata(metadata)

    def _format_metadata(self, metadata):
        return (
            f"文件名: {metadata.get('file_name', '-')}\n"
            f"大小: {metadata.get('size_text', '-')}\n"
            f"分辨率: {metadata.get('resolution_text', '-')}\n"
            f"目录: {metadata.get('folder', '-')}"
        )

    def _on_image_loaded(self, panel_key, request_id, image, metadata):
        if self._request_ids.get(panel_key) != request_id:
            return
        panel = self.panel_a if panel_key == "a" else self.panel_b
        panel["info_label"].setText(self._format_metadata(metadata))
        if image is None:
            panel["image_label"].setText("图片加载失败")
            return
        panel["image_label"].set_preview_pixmap(QPixmap.fromImage(image))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Left and self.preview_rows:
            if self.current_index > 0:
                self.current_index -= 1
                self._load_current_pair()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Right and self.preview_rows:
            if self.current_index < len(self.preview_rows) - 1:
                self.current_index += 1
                self._load_current_pair()
            event.accept()
            return
        if event.key() == Qt.Key.Key_0 and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.panel_a["image_label"].reset_zoom()
            self.panel_b["image_label"].reset_zoom()
            event.accept()
            return
        super().keyPressEvent(event)


class OperationDetailDialog(QDialog):
    def __init__(self, title, detail_text, parent=None):
        super().__init__(parent)
        self.detail_text = detail_text
        self.setWindowTitle(title)
        resize_dialog_to_available_screen(self, 0.62, 0.68, 720, 500)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        self.detail_edit = QPlainTextEdit()
        self.detail_edit.setReadOnly(True)
        self.detail_edit.setPlainText(detail_text)
        layout.addWidget(self.detail_edit, 1)

        button_row = QHBoxLayout()
        button_row.addStretch()
        copy_button = QPushButton("复制到剪贴板")
        copy_button.clicked.connect(self.copy_to_clipboard)
        button_row.addWidget(copy_button)
        export_button = QPushButton("导出为 txt/json")
        export_button.clicked.connect(self.export_detail)
        button_row.addWidget(export_button)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.accept)
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

    def export_detail(self):
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出执行明细",
            "duplicate_compare_operation_detail.txt",
            "文本文件 (*.txt);;JSON 文件 (*.json)",
        )
        if not file_path:
            return

        try:
            if file_path.lower().endswith(".json"):
                with open(file_path, "w", encoding="utf-8") as file:
                    json.dump({"detail": self.detail_text}, file, ensure_ascii=False, indent=2)
            else:
                with open(file_path, "w", encoding="utf-8") as file:
                    file.write(self.detail_text)
            QMessageBox.information(self, "导出成功", f"执行明细已导出到:\n{file_path}")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))

    def copy_to_clipboard(self):
        QApplication.clipboard().setText(self.detail_text)
        QMessageBox.information(self, "已复制", "执行明细已复制到剪贴板。")


class DuplicateCompareWidget(QWidget):
    feature_name = "双盘重复文件检查"
    trigger_scan = pyqtSignal(str, str, int, str, str, bool, bool, int, bool, bool, int, bool, bool, bool, str, str, bool)

    def __init__(self):
        super().__init__()
        self._pending_rows = []
        self._result_keys = set()
        self._extension_filter = ""
        self._directory_group_filter = None
        self._preview_request_ids = {"a": 0, "b": 0}
        self._thread_pool = QThreadPool.globalInstance()
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(80)
        self._flush_timer.timeout.connect(self._flush_pending_rows)
        self._preview_refresh_timer = QTimer(self)
        self._preview_refresh_timer.setSingleShot(True)
        self._preview_refresh_timer.setInterval(150)
        self._preview_refresh_timer.timeout.connect(self._refresh_preview_after_resize)
        self._session_save_in_progress = False
        self._session_save_task = None
        self._advanced_toggle_initialized = False
        self._result_filter_toggle_initialized = False
        self._close_pending = False
        self._setup_ui()
        self._setup_worker()

    def _setup_worker(self):
        self.worker = DuplicateScanWorker()
        self.thread = QThread()
        self.worker.moveToThread(self.thread)
        self.worker.progress_update.connect(self.update_status)
        self.worker.stage_update.connect(self.update_stage_progress)
        self.worker.hash_mode_update.connect(self.update_hash_mode)
        self.worker.row_found.connect(self.add_result_row)
        self.worker.finished.connect(self.on_scan_finished)
        self.trigger_scan.connect(self.worker.start_scan)
        self.thread.finished.connect(self.thread.deleteLater)
        self.destroyed.connect(self.thread.quit)
        self.thread.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        if hasattr(self, "worker"):
            self.worker.stop()
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        if self._preview_refresh_timer.isActive():
            self._preview_refresh_timer.stop()

    def closeEvent(self, event):
        if self._close_pending:
            event.ignore()
            return
        self._close_pending = True
        if self._preview_refresh_timer.isActive():
            self._preview_refresh_timer.stop()
        if hasattr(self, "worker"):
            self.worker.stop()
        if hasattr(self, "thread") and self.thread.isRunning():
            self.thread.quit()
            if not self.thread.wait(3000):
                self._close_pending = False
                event.ignore()
                QTimer.singleShot(200, self.close)
                return
        super().closeEvent(event)

    def _create_section_header(self, text):
        frame = QFrame()
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(10)

        label = QLabel(text)
        label.setStyleSheet(font_style(FONT_PT_SECTION_TITLE, weight="bold", color="#2F4868"))
        layout.addWidget(label)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Plain)
        divider.setStyleSheet("color: #E4EAF3; background-color: #E4EAF3; min-height: 1px; max-height: 1px;")
        layout.addWidget(divider, 1)
        return frame

    def _create_section_toggle_button(self):
        button = QToolButton()
        button.setCheckable(True)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setStyleSheet(
            """
            QToolButton {
                padding: 8px 14px;
                border: 1px solid #C9D7EA;
                border-radius: 16px;
                background-color: #F4F8FD;
                color: #2F4868;
                font-size: 9pt;
                font-weight: bold;
            }
            QToolButton:hover {
                background-color: #EAF2FC;
                border-color: #AFC4E3;
            }
            QToolButton:checked {
                background-color: #DCEAFB;
                border-color: #88A9D6;
                color: #1F3552;
            }
            """
        )
        return button

    def _sync_result_filter_visibility(self, _checked=None):
        if hasattr(self, "result_filter_toggle_button"):
            if not self._result_filter_toggle_initialized:
                self.result_filter_toggle_button.blockSignals(True)
                self.result_filter_toggle_button.setChecked(True)
                self.result_filter_toggle_button.blockSignals(False)
                self._result_filter_toggle_initialized = True
            expanded = self.result_filter_toggle_button.isChecked()
            self.result_filter_toggle_button.setText("收起结果筛选" if expanded else "展开结果筛选")
            self.result_filter_toggle_button.setArrowType(
                Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
            )
        if hasattr(self, "result_filter_frame"):
            self.result_filter_frame.setVisible(self.result_filter_toggle_button.isChecked())

    def _sync_advanced_options_visibility(self, _checked=None):
        compact_mode = self.width() < ADVANCED_OPTIONS_COLLAPSE_WIDTH
        if hasattr(self, "advanced_toggle_button"):
            if not self._advanced_toggle_initialized:
                self.advanced_toggle_button.blockSignals(True)
                self.advanced_toggle_button.setChecked(not compact_mode)
                self.advanced_toggle_button.blockSignals(False)
                self._advanced_toggle_initialized = True
            expanded = self.advanced_toggle_button.isChecked()
            button_text = "收起高级选项" if expanded else "展开高级选项"
            if compact_mode and not expanded:
                button_text = "展开高级选项"
            self.advanced_toggle_button.setText(button_text)
            self.advanced_toggle_button.setArrowType(
                Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
            )
        if hasattr(self, "advanced_options_frame"):
            self.advanced_options_frame.setVisible(self.advanced_toggle_button.isChecked())

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(14)

        header = QFrame()
        header.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
            QLabel {
                border: none;
                color: #333;
            }
            """
        )
        header_layout = QVBoxLayout(header)
        title = QLabel("双盘重复文件检查")
        title.setStyleSheet(font_style(FONT_PT_PAGE_TITLE, weight="bold"))
        desc = QLabel("比较两个目录中的同名同大小文件，支持过滤、拖拽导出、右键删除、结果保存。")
        desc.setStyleSheet(font_style(FONT_PT_BODY, color="#666"))
        header_layout.addWidget(title)
        header_layout.addWidget(desc)
        main_layout.addWidget(header)

        config_frame = QFrame()
        config_frame.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
            QLabel {
                font-weight: bold;
                color: #444;
                border: none;
            }
            QLineEdit, QSpinBox, QComboBox {
                padding: 8px;
                border: 1px solid #ddd;
                border-radius: 4px;
                background-color: #fafafa;
            }
            """
        )
        config_layout = QVBoxLayout(config_frame)
        config_layout.setContentsMargins(20, 20, 20, 20)
        config_layout.setSpacing(12)

        config_layout.addWidget(self._create_section_header("基础扫描"))

        folder_a_layout = QHBoxLayout()
        folder_a_layout.addWidget(QLabel("盘A目录:"))
        self.folder_a_edit = QLineEdit()
        self.folder_a_edit.setPlaceholderText("请选择盘A或目录")
        folder_a_layout.addWidget(self.folder_a_edit)
        browse_a = QPushButton("浏览...")
        browse_a.clicked.connect(lambda: self._select_folder(self.folder_a_edit, "duplicate_compare_a"))
        folder_a_layout.addWidget(browse_a)
        config_layout.addLayout(folder_a_layout)

        folder_b_layout = QHBoxLayout()
        folder_b_layout.addWidget(QLabel("盘B目录:"))
        self.folder_b_edit = QLineEdit()
        self.folder_b_edit.setPlaceholderText("请选择盘B或目录")
        folder_b_layout.addWidget(self.folder_b_edit)
        self.browse_b_button = QPushButton("浏览...")
        self.browse_b_button.clicked.connect(lambda: self._select_folder(self.folder_b_edit, "duplicate_compare_b"))
        folder_b_layout.addWidget(self.browse_b_button)
        config_layout.addLayout(folder_b_layout)

        mode_layout = QHBoxLayout()
        self.single_directory_check = QCheckBox("单目录模式")
        self.single_directory_check.setToolTip("启用后，仅对盘A目录内部做重复文件查找。")
        self.single_directory_check.toggled.connect(self._on_single_directory_toggled)
        mode_layout.addWidget(self.single_directory_check)
        self.ignore_filename_check = QCheckBox("忽略文件名，仅比对内容")
        self.ignore_filename_check.setToolTip("候选重复按文件大小预分组，再进入内容校验。建议与 hash 校验一起使用。")
        mode_layout.addWidget(self.ignore_filename_check)
        mode_layout.addWidget(QLabel("最小大小 (MB):"))
        self.min_size_spin = QSpinBox()
        self.min_size_spin.setRange(0, 1000000)
        self.min_size_spin.setValue(1)
        mode_layout.addWidget(self.min_size_spin)
        mode_layout.addSpacing(12)
        mode_layout.addWidget(QLabel("扫描类型:"))
        self.scan_type_combo = QComboBox()
        self.scan_type_combo.addItem("全部文件", "all")
        self.scan_type_combo.addItem("视频", "video")
        self.scan_type_combo.addItem("音频", "audio")
        self.scan_type_combo.addItem("图片/RAW", "image")
        self.scan_type_combo.addItem("RAW 图片", "raw")
        self.scan_type_combo.addItem("自定义扩展名", "custom")
        self.scan_type_combo.currentIndexChanged.connect(self._on_scan_type_changed)
        mode_layout.addWidget(self.scan_type_combo)
        mode_layout.addStretch()
        config_layout.addLayout(mode_layout)

        self.custom_ext_row = QWidget()
        custom_layout = QHBoxLayout(self.custom_ext_row)
        custom_layout.setContentsMargins(0, 0, 0, 0)
        custom_layout.addWidget(QLabel("自定义扩展名:"))
        self.custom_ext_edit = QLineEdit()
        self.custom_ext_edit.setPlaceholderText("例如：jpg, png, cr2, mp4")
        custom_layout.addWidget(self.custom_ext_edit)
        custom_layout.addStretch()
        config_layout.addWidget(self.custom_ext_row)
        self.custom_ext_row.setVisible(False)

        result_filter_header_layout = QHBoxLayout()
        result_filter_header_layout.addWidget(self._create_section_header("结果筛选"), 1)
        self.result_filter_toggle_button = self._create_section_toggle_button()
        self.result_filter_toggle_button.toggled.connect(self._sync_result_filter_visibility)
        result_filter_header_layout.addWidget(self.result_filter_toggle_button)
        config_layout.addLayout(result_filter_header_layout)

        self.result_filter_frame = QFrame()
        self.result_filter_frame.setStyleSheet(
            """
            QFrame {
                background-color: #FBFCFE;
                border: 1px solid #E8EEF5;
                border-radius: 10px;
            }
            """
        )
        result_filter_frame_layout = QVBoxLayout(self.result_filter_frame)
        result_filter_frame_layout.setContentsMargins(14, 14, 14, 14)
        result_filter_frame_layout.setSpacing(10)

        result_filter_layout = QHBoxLayout()
        result_filter_layout.addWidget(QLabel("校验筛选:"))
        self.verify_filter_combo = QComboBox()
        self.verify_filter_combo.addItem("全部结果", "all")
        self.verify_filter_combo.addItem("仅已校验", "verified")
        self.verify_filter_combo.addItem("仅未校验", "unverified")
        self.verify_filter_combo.currentIndexChanged.connect(self._apply_hash_filter)
        result_filter_layout.addWidget(self.verify_filter_combo)
        result_filter_layout.addSpacing(12)
        result_filter_layout.addWidget(QLabel("扩展名筛选:"))
        self.extension_filter_combo = QComboBox()
        self.extension_filter_combo.addItem("全部扩展名", "")
        self.extension_filter_combo.currentIndexChanged.connect(self._on_extension_filter_changed)
        result_filter_layout.addWidget(self.extension_filter_combo)
        result_filter_layout.addSpacing(12)
        self.filter_current_ext_button = QPushButton("只显示当前扩展名")
        self.filter_current_ext_button.clicked.connect(self.filter_by_selected_extension)
        result_filter_layout.addWidget(self.filter_current_ext_button)
        self.clear_ext_filter_button = QPushButton("清除扩展名筛选")
        self.clear_ext_filter_button.clicked.connect(self.clear_extension_filter)
        result_filter_layout.addWidget(self.clear_ext_filter_button)
        result_filter_layout.addStretch()
        result_filter_frame_layout.addLayout(result_filter_layout)

        self.ext_filter_status_label = QLabel("扩展名筛选: 全部")
        self.ext_filter_status_label.setStyleSheet(font_style(FONT_PT_META, color="#777", extra="font-weight: normal"))
        result_filter_frame_layout.addWidget(self.ext_filter_status_label)

        self.directory_filter_layout = QHBoxLayout()
        self.directory_group_filter_label = QLabel("目录组筛选: 全部")
        self.directory_group_filter_label.setStyleSheet(
            font_style(FONT_PT_META, color="#777", extra="font-weight: normal")
        )
        self.directory_filter_layout.addWidget(self.directory_group_filter_label)
        self.clear_directory_group_button = QPushButton("清除目录组筛选")
        self.clear_directory_group_button.clicked.connect(self.clear_directory_group_filter)
        self.directory_filter_layout.addWidget(self.clear_directory_group_button)
        self.directory_filter_layout.addStretch()
        result_filter_frame_layout.addLayout(self.directory_filter_layout)
        config_layout.addWidget(self.result_filter_frame)

        advanced_header_layout = QHBoxLayout()
        advanced_header_layout.addWidget(self._create_section_header("高级选项"), 1)
        self.advanced_toggle_button = self._create_section_toggle_button()
        self.advanced_toggle_button.toggled.connect(self._sync_advanced_options_visibility)
        advanced_header_layout.addWidget(self.advanced_toggle_button)
        config_layout.addLayout(advanced_header_layout)

        self.advanced_options_frame = QFrame()
        self.advanced_options_frame.setStyleSheet(
            """
            QFrame {
                background-color: #FBFCFE;
                border: 1px solid #E8EEF5;
                border-radius: 10px;
            }
            """
        )
        advanced_options_layout = QVBoxLayout(self.advanced_options_frame)
        advanced_options_layout.setContentsMargins(14, 14, 14, 14)
        advanced_options_layout.setSpacing(12)

        similarity_layout = QHBoxLayout()
        self.similar_image_check = QCheckBox("相似图片模式")
        self.similar_image_check.setToolTip("启用后会使用 dHash + 汉明距离查找相似图片，不再依赖文件名和大小完全一致。")
        similarity_layout.addWidget(self.similar_image_check)
        similarity_layout.addWidget(QLabel("算法:"))
        self.similarity_algorithm_combo = QComboBox()
        self.similarity_algorithm_combo.addItem("dHash", "dhash")
        self.similarity_algorithm_combo.addItem("pHash", "phash")
        self.similarity_algorithm_combo.addItem("wHash", "whash")
        self.similarity_algorithm_combo.setToolTip("dHash 速度快；pHash/wHash 需要 ImageHash 依赖，精度更高。")
        similarity_layout.addWidget(self.similarity_algorithm_combo)
        self.similar_image_distance_spin = QSpinBox()
        self.similar_image_distance_spin.setRange(0, SIMILAR_IMAGE_MAX_DISTANCE)
        self.similar_image_distance_spin.setValue(6)
        self.similar_image_distance_spin.setPrefix("距离≤")
        self.similar_image_distance_spin.setToolTip("距离越小越严格，推荐 4-8。")
        similarity_layout.addWidget(self.similar_image_distance_spin)
        similarity_layout.addSpacing(12)
        self.hash_verify_check = QCheckBox("按内容 hash 二次校验")
        self.hash_verify_check.setToolTip("开启后会计算文件内容哈希，避免同名同大小误判，但扫描会更慢。")
        similarity_layout.addWidget(self.hash_verify_check)
        self.parallel_hash_check = QCheckBox("并发哈希")
        self.parallel_hash_check.setChecked(True)
        self.parallel_hash_check.setToolTip("显式控制是否并发计算文件哈希，默认开启。")
        similarity_layout.addWidget(self.parallel_hash_check)
        similarity_layout.addStretch()
        advanced_options_layout.addLayout(similarity_layout)

        hash_strategy_layout = QHBoxLayout()
        self.drag_side_combo = QComboBox()
        self.drag_side_combo.addItem("盘A", "a")
        self.drag_side_combo.addItem("盘B", "b")
        self.partial_hash_threshold_check = QCheckBox("仅对大于")
        self.partial_hash_threshold_check.setChecked(True)
        self.partial_hash_threshold_check.setToolTip("勾选后，仅对超过阈值的大文件启用分级哈希；较小文件直接全量哈希。")
        hash_strategy_layout.addWidget(self.partial_hash_threshold_check)
        self.partial_hash_threshold_spin = QSpinBox()
        self.partial_hash_threshold_spin.setRange(1, 102400)
        self.partial_hash_threshold_spin.setValue(200)
        self.partial_hash_threshold_spin.setSuffix(" MB")
        self.partial_hash_threshold_spin.setToolTip("超过该大小的文件先做部分哈希，再做全量哈希。")
        hash_strategy_layout.addWidget(self.partial_hash_threshold_spin)
        self.partial_hash_video_only_check = QCheckBox("仅视频启用")
        self.partial_hash_video_only_check.setToolTip("勾选后，仅视频文件使用分级哈希；图片和音频直接全量哈希。")
        hash_strategy_layout.addWidget(self.partial_hash_video_only_check)
        hash_strategy_layout.addSpacing(12)
        hash_strategy_layout.addWidget(QLabel("拖拽导出来源:"))
        hash_strategy_layout.addWidget(self.drag_side_combo)
        hash_strategy_layout.addSpacing(12)
        hash_strategy_layout.addStretch()
        advanced_options_layout.addLayout(hash_strategy_layout)

        exclusion_layout = QHBoxLayout()
        exclusion_layout.addWidget(QLabel("排除目录名:"))
        self.excluded_dirs_edit = QLineEdit()
        self.excluded_dirs_edit.setPlaceholderText(DEFAULT_EXCLUDED_DIR_NAMES)
        self.excluded_dirs_edit.setText(DEFAULT_EXCLUDED_DIR_NAMES)
        exclusion_layout.addWidget(self.excluded_dirs_edit)
        self.skip_hidden_system_check = QCheckBox("跳过隐藏/系统文件")
        self.skip_hidden_system_check.setChecked(True)
        self.skip_hidden_system_check.setToolTip("跳过隐藏文件、系统文件，以及带隐藏/系统属性的目录。")
        exclusion_layout.addWidget(self.skip_hidden_system_check)
        exclusion_layout.addStretch()
        advanced_options_layout.addLayout(exclusion_layout)
        config_layout.addWidget(self.advanced_options_frame)

        config_scroll = QScrollArea()
        config_scroll.setWidgetResizable(True)
        config_scroll.setFrameShape(QFrame.Shape.NoFrame)
        config_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        config_scroll.setWidget(config_frame)
        config_scroll.setMinimumHeight(250)
        main_layout.addWidget(config_scroll)

        center_splitter = QSplitter(Qt.Orientation.Horizontal)
        center_splitter.setChildrenCollapsible(False)

        table_frame = QFrame()
        table_frame.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
            QTableView {
                border: none;
                selection-background-color: #e3f2fd;
                selection-color: #333;
            }
            QHeaderView::section {
                background-color: #fafafa;
                padding: 5px;
                border: none;
                border-bottom: 1px solid #ddd;
                font-weight: bold;
                color: #555;
            }
            """
        )
        table_layout = QVBoxLayout(table_frame)
        table_layout.setContentsMargins(1, 1, 1, 1)

        table_toolbar_layout = QHBoxLayout()
        table_toolbar_layout.setContentsMargins(12, 12, 12, 0)
        table_toolbar_layout.addWidget(QLabel("查看模式:"))
        self.view_mode_combo = QComboBox()
        self.view_mode_combo.addItem("文件视图", "files")
        self.view_mode_combo.addItem("目录聚合视图", "directories")
        self.view_mode_combo.currentIndexChanged.connect(self._on_view_mode_changed)
        table_toolbar_layout.addWidget(self.view_mode_combo)
        self.sort_by_count_button = QPushButton("按文件数排序")
        self.sort_by_count_button.clicked.connect(lambda: self._sort_directory_table(2))
        table_toolbar_layout.addWidget(self.sort_by_count_button)
        self.sort_by_size_button = QPushButton("按总大小排序")
        self.sort_by_size_button.clicked.connect(lambda: self._sort_directory_table(3))
        table_toolbar_layout.addWidget(self.sort_by_size_button)
        self.export_directory_stats_button = QPushButton("导出目录聚合")
        self.export_directory_stats_button.clicked.connect(self.export_directory_aggregation)
        table_toolbar_layout.addWidget(self.export_directory_stats_button)
        table_toolbar_layout.addStretch()
        table_layout.addLayout(table_toolbar_layout)

        self.result_model = DuplicateResultTableModel(self)
        self.result_proxy_model = ResultFilterProxyModel(self)
        self.result_proxy_model.setSourceModel(self.result_model)
        self.result_table = DuplicateResultTable(self._drag_path_for_row)
        self.result_table.setModel(self.result_proxy_model)
        header = self.result_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(80)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(1, 80)
        header.resizeSection(2, 180)
        header.resizeSection(3, 180)
        header.resizeSection(6, 80)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setShowGrid(False)
        self.result_table.setSortingEnabled(True)
        self.result_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.result_table.customContextMenuRequested.connect(self.show_context_menu)
        self.result_table.doubleClicked.connect(lambda _index: self.compare_selected_files())
        self.result_table.selectionModel().selectionChanged.connect(lambda *_args: self._update_action_state())
        table_layout.addWidget(self.result_table)

        self.directory_model = DirectoryAggregationTableModel(self)
        self.directory_proxy_model = QSortFilterProxyModel(self)
        self.directory_proxy_model.setSourceModel(self.directory_model)
        self.directory_table = QTableView()
        self.directory_table.setModel(self.directory_proxy_model)
        directory_header = self.directory_table.horizontalHeader()
        directory_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        directory_header.setStretchLastSection(False)
        directory_header.setMinimumSectionSize(80)
        directory_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        directory_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        directory_header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        directory_header.resizeSection(2, 90)
        directory_header.resizeSection(3, 90)
        directory_header.resizeSection(4, 90)
        self.directory_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.directory_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.directory_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.directory_table.setShowGrid(False)
        self.directory_table.setSortingEnabled(True)
        self.directory_table.setVisible(False)
        self.directory_table.doubleClicked.connect(self._jump_to_directory_group)
        table_layout.addWidget(self.directory_table)
        center_splitter.addWidget(table_frame)

        preview_frame = QFrame()
        preview_frame.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
            QLabel {
                border: none;
                color: #444;
            }
            """
        )
        preview_layout = QVBoxLayout(preview_frame)
        preview_layout.setContentsMargins(12, 12, 12, 12)
        preview_layout.setSpacing(10)

        preview_title = QLabel("媒体预览")
        preview_title.setStyleSheet(font_style(FONT_PT_SECTION_TITLE, weight="bold"))
        preview_layout.addWidget(preview_title)

        self.preview_a_label = QLabel("盘A预览")
        self.preview_a_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_a_label.setMinimumSize(240, 220)
        self.preview_a_label.setStyleSheet("background: #fafafa; border: 1px solid #e6e6e6; border-radius: 8px;")
        preview_layout.addWidget(self.preview_a_label)
        self.preview_a_path_label = QLabel("盘A路径: -")
        self.preview_a_path_label.setWordWrap(True)
        self.preview_a_path_label.setStyleSheet(font_style(FONT_PT_META, color="#777"))
        preview_layout.addWidget(self.preview_a_path_label)

        self.preview_b_label = QLabel("盘B预览")
        self.preview_b_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_b_label.setMinimumSize(240, 220)
        self.preview_b_label.setStyleSheet("background: #fafafa; border: 1px solid #e6e6e6; border-radius: 8px;")
        preview_layout.addWidget(self.preview_b_label)
        self.preview_b_path_label = QLabel("盘B路径: -")
        self.preview_b_path_label.setWordWrap(True)
        self.preview_b_path_label.setStyleSheet(font_style(FONT_PT_META, color="#777"))
        preview_layout.addWidget(self.preview_b_path_label)

        self.preview_hint_label = QLabel("选择一行后，如为图片或视频文件会在这里显示盘A/盘B缩略图。")
        self.preview_hint_label.setWordWrap(True)
        self.preview_hint_label.setStyleSheet(font_style(FONT_PT_META, color="#777"))
        preview_layout.addWidget(self.preview_hint_label)
        preview_layout.addStretch()

        center_splitter.addWidget(preview_frame)
        center_splitter.setStretchFactor(0, 72)
        center_splitter.setStretchFactor(1, 28)
        main_layout.addWidget(center_splitter, 1)

        action_primary_layout = QHBoxLayout()
        self.scan_button = QPushButton("开始扫描")
        self.scan_button.clicked.connect(self.start_scan)
        action_primary_layout.addWidget(self.scan_button)

        self.stop_button = QPushButton("停止")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_scan)
        action_primary_layout.addWidget(self.stop_button)

        self.save_session_button = QPushButton("保存会话")
        self.save_session_button.clicked.connect(self.save_session)
        action_primary_layout.addWidget(self.save_session_button)

        self.load_session_button = QPushButton("载入会话")
        self.load_session_button.clicked.connect(self.load_session)
        action_primary_layout.addWidget(self.load_session_button)

        self.save_button = QPushButton("保存结果")
        self.save_button.clicked.connect(self.save_results)
        action_primary_layout.addWidget(self.save_button)

        self.preview_button = QPushButton("大图预览")
        self.preview_button.clicked.connect(self.preview_selected_images)
        action_primary_layout.addWidget(self.preview_button)

        self.compare_button = QPushButton("WinMerge 比较")
        self.compare_button.clicked.connect(self.compare_selected_files)
        action_primary_layout.addWidget(self.compare_button)
        action_primary_layout.addStretch()
        main_layout.addLayout(action_primary_layout)

        action_secondary_layout = QHBoxLayout()
        self.bulk_verified_only_check = QCheckBox("批量仅处理已校验结果")
        self.bulk_verified_only_check.setToolTip("勾选后，批量保留只处理 Hash 校验列为“是”的结果。")
        action_secondary_layout.addWidget(self.bulk_verified_only_check)
        self.move_instead_delete_check = QCheckBox("移动代替删除")
        self.move_instead_delete_check.setToolTip("勾选后，不进回收站，而是按相对目录结构移动到隔离目录。")
        action_secondary_layout.addWidget(self.move_instead_delete_check)
        self.keep_a_button = QPushButton("批量保留盘A")
        self.keep_a_button.clicked.connect(lambda: self.bulk_keep_side("a"))
        action_secondary_layout.addWidget(self.keep_a_button)
        self.keep_b_button = QPushButton("批量保留盘B")
        self.keep_b_button.clicked.connect(lambda: self.bulk_keep_side("b"))
        action_secondary_layout.addWidget(self.keep_b_button)
        action_secondary_layout.addStretch()
        main_layout.addLayout(action_secondary_layout)

        quarantine_layout = QHBoxLayout()
        quarantine_layout.addWidget(QLabel("待清理仓库:"))
        self.quarantine_folder_edit = QLineEdit()
        self.quarantine_folder_edit.setPlaceholderText("选择用于隔离移动文件的目录")
        quarantine_layout.addWidget(self.quarantine_folder_edit)
        quarantine_browse = QPushButton("浏览...")
        quarantine_browse.clicked.connect(lambda: self._select_folder(self.quarantine_folder_edit, "duplicate_compare_quarantine"))
        quarantine_layout.addWidget(quarantine_browse)
        main_layout.addLayout(quarantine_layout)

        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #777; margin-left: 5px;")
        main_layout.addWidget(self.status_label)
        self.stage_progress_bar = QProgressBar()
        self.stage_progress_bar.setRange(0, 3)
        self.stage_progress_bar.setValue(0)
        self.stage_progress_bar.setFormat("就绪")
        self.stage_progress_bar.setTextVisible(True)
        main_layout.addWidget(self.stage_progress_bar)
        self.hash_mode_label = QLabel("哈希模式: 未检测")
        self.hash_mode_label.setStyleSheet("color: #777; margin-left: 5px;")
        main_layout.addWidget(self.hash_mode_label)
        self._preview_paths = {"a": "", "b": ""}
        self._sync_result_filter_visibility()
        self._sync_advanced_options_visibility()
        self._update_action_state()

    def _select_folder(self, target_edit, state_key):
        init_dir = target_edit.text().strip() or StateManager().get_last_path(state_key)
        folder = QFileDialog.getExistingDirectory(self, "选择目录", init_dir)
        if folder:
            target_edit.setText(folder)
            StateManager().set_last_path(state_key, folder)

    def _on_scan_type_changed(self, _index=0):
        if hasattr(self, "custom_ext_row"):
            self.custom_ext_row.setVisible(self.scan_type_combo.currentData() == "custom")

    def _on_single_directory_toggled(self, checked):
        self.folder_b_edit.setEnabled(not checked)
        self.browse_b_button.setEnabled(not checked)
        if checked:
            self.folder_b_edit.clear()

    def _update_action_state(self):
        is_file_view = self.view_mode_combo.currentData() == "files"
        has_selection = is_file_view and bool(self._selected_rows())
        visible_rows = self._visible_result_rows()
        self.compare_button.setEnabled(has_selection)
        self.preview_button.setEnabled(is_file_view and self._selected_row_has_previewable_image())
        self.filter_current_ext_button.setEnabled(has_selection)
        self.clear_ext_filter_button.setEnabled(bool(self._extension_filter))
        self.clear_directory_group_button.setEnabled(self._directory_group_filter is not None)
        self.keep_a_button.setEnabled(is_file_view and bool(visible_rows))
        self.keep_b_button.setEnabled(is_file_view and bool(visible_rows))
        is_directory_view = self.view_mode_combo.currentData() == "directories"
        self.sort_by_count_button.setEnabled(is_directory_view and self.directory_proxy_model.rowCount() > 0)
        self.sort_by_size_button.setEnabled(is_directory_view and self.directory_proxy_model.rowCount() > 0)
        self.export_directory_stats_button.setEnabled(self.directory_model.rowCount() > 0)
        self._update_previews()

    def start_scan(self):
        folder_a = self.folder_a_edit.text().strip()
        folder_b = self.folder_b_edit.text().strip()
        single_directory_mode = self.single_directory_check.isChecked()
        if not os.path.isdir(folder_a):
            self.update_status("错误: 请选择有效的盘A目录。")
            return
        if not single_directory_mode and not os.path.isdir(folder_b):
            self.update_status("错误: 请选择两个有效目录。")
            return
        if not single_directory_mode and os.path.normcase(os.path.abspath(folder_a)) == os.path.normcase(os.path.abspath(folder_b)):
            self.update_status("错误: 盘A和盘B不能是同一个目录。")
            return
        if self.ignore_filename_check.isChecked() and not self.hash_verify_check.isChecked():
            self.update_status("错误: 忽略文件名模式需要开启内容 hash 校验。")
            return

        self.result_model.clear()
        self.directory_model.clear()
        self._pending_rows.clear()
        self._result_keys.clear()
        self._extension_filter = ""
        self._directory_group_filter = None
        self.ext_filter_status_label.setText("扩展名筛选: 全部")
        self.directory_group_filter_label.setText("目录组筛选: 全部")
        self.extension_filter_combo.blockSignals(True)
        self.extension_filter_combo.clear()
        self.extension_filter_combo.addItem("全部扩展名", "")
        self.extension_filter_combo.blockSignals(False)
        if self._flush_timer.isActive():
            self._flush_timer.stop()

        self.scan_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.update_stage_progress(0, 3, "准备扫描...")
        if self.similar_image_check.isChecked():
            self.update_hash_mode(f"哈希模式: 相似图片 {self.similarity_algorithm_combo.currentData()}")
        elif self.hash_verify_check.isChecked():
            prefix = "并发" if self.parallel_hash_check.isChecked() else "串行"
            self.update_hash_mode(f"哈希模式: {prefix} | {get_file_hash_backend_label()}")
        else:
            self.update_hash_mode("哈希模式: 未启用内容校验")
        self.update_status("正在准备扫描...")
        self.trigger_scan.emit(
            folder_a,
            folder_b,
            self.min_size_spin.value(),
            self.scan_type_combo.currentData(),
            self.custom_ext_edit.text(),
            self.hash_verify_check.isChecked(),
            self.partial_hash_threshold_check.isChecked(),
            self.partial_hash_threshold_spin.value(),
            self.partial_hash_video_only_check.isChecked(),
            self.similar_image_check.isChecked(),
            self.similar_image_distance_spin.value(),
            self.parallel_hash_check.isChecked(),
            single_directory_mode,
            self.ignore_filename_check.isChecked(),
            self.similarity_algorithm_combo.currentData(),
            self.excluded_dirs_edit.text(),
            self.skip_hidden_system_check.isChecked(),
        )

    def stop_scan(self):
        if hasattr(self, "worker"):
            self.worker.stop()
        self.stop_button.setEnabled(False)
        self.update_stage_progress(0, 3, "已请求停止")

    def add_result_row(self, row_info):
        row_info = ResultRow.from_mapping(row_info)
        key = (row_info.path_a, row_info.path_b)
        if key in self._result_keys:
            return
        self._result_keys.add(key)
        self._pending_rows.append(row_info)
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_pending_rows(self):
        if not self._pending_rows:
            self._flush_timer.stop()
            return

        pending_count = len(self._pending_rows)
        batch_size = 100
        if pending_count > 5000:
            batch_size = 1000
        elif pending_count > 2000:
            batch_size = 500
        elif pending_count > 1000:
            batch_size = 250

        batch = self._pending_rows[:batch_size]
        del self._pending_rows[:batch_size]
        self.result_model.append_rows(batch)
        self._apply_hash_filter()

    def on_scan_finished(self, message):
        while self._pending_rows:
            self._flush_pending_rows()
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        self.scan_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.update_stage_progress(3, 3, "阶段 3/3：完成")
        self.update_status(f"{message}（列表实际 {self.result_model.rowCount()} 项）")
        self._update_previews()

    def save_results(self):
        if self.result_model.rowCount() == 0:
            QMessageBox.information(self, "提示", "当前没有可保存的结果。")
            return

        initial = StateManager().get_last_path("duplicate_compare_export")
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "保存扫描结果",
            os.path.join(initial, "duplicate_compare_results.csv") if initial else "duplicate_compare_results.csv",
            "CSV 文件 (*.csv);;JSON 文件 (*.json)",
        )
        if not file_path:
            return

        rows = []
        for row_info in self.result_model.rows():
            verify_text = row_info.get("verify_text") or ("是" if row_info.get("verified_hash") else "否")
            rows.append({
                "name": row_info.get("name", ""),
                "size_mb": row_info.get("size_mb", ""),
                "relative_a": row_info.get("relative_a", ""),
                "relative_b": row_info.get("relative_b", ""),
                "path_a": row_info.get("path_a", ""),
                "path_b": row_info.get("path_b", ""),
                "verified_hash": verify_text,
            })

        try:
            if file_path.lower().endswith(".json"):
                with open(file_path, "w", encoding="utf-8") as file:
                    json.dump(rows, file, ensure_ascii=False, indent=2)
            else:
                with open(file_path, "w", encoding="utf-8-sig", newline="") as file:
                    writer = csv.DictWriter(
                        file,
                        fieldnames=["name", "size_mb", "relative_a", "relative_b", "path_a", "path_b", "verified_hash"],
                    )
                    writer.writeheader()
                    writer.writerows(rows)
            StateManager().set_last_path("duplicate_compare_export", file_path)
            self.update_status(f"结果已保存: {file_path}")
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))

    def save_session(self):
        if self._session_save_in_progress:
            QMessageBox.information(self, "提示", "会话正在保存中，请稍候。")
            return
        payload = self._build_session_payload()
        initial = StateManager().get_last_path("duplicate_compare_session")
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "保存当前会话",
            os.path.join(initial, "duplicate_compare_session.json") if initial else "duplicate_compare_session.json",
            "JSON 文件 (*.json)",
        )
        if not file_path:
            return

        self._session_save_in_progress = True
        self.save_session_button.setEnabled(False)
        self.update_status("正在保存会话...")
        task = SessionSaveTask(file_path, payload)
        task.signals.finished.connect(self._on_session_save_finished)
        task.signals.failed.connect(self._on_session_save_failed)
        self._session_save_task = task
        self._thread_pool.start(task)

    def load_session(self):
        initial = StateManager().get_last_path("duplicate_compare_session")
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "载入会话",
            initial,
            "JSON 文件 (*.json)",
        )
        if not file_path:
            return

        try:
            with open(file_path, "r", encoding="utf-8") as file:
                payload = json.load(file)
            self._restore_session(payload)
            StateManager().set_last_path("duplicate_compare_session", file_path)
            self.update_status(f"会话已载入: {file_path}")
        except Exception as exc:
            QMessageBox.critical(self, "载入会话失败", str(exc))

    def _build_session_payload(self):
        return {
            "version": SESSION_FILE_VERSION,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "pending_rows": [row_info.to_dict() for row_info in self._pending_rows],
            "result_rows": self._collect_result_rows(),
            "ui_state": {
                "folder_a": self.folder_a_edit.text().strip(),
                "folder_b": self.folder_b_edit.text().strip(),
                "min_size_mb": self.min_size_spin.value(),
                "scan_type": self.scan_type_combo.currentData(),
                "custom_exts": self.custom_ext_edit.text(),
                "drag_side": self.drag_side_combo.currentData(),
                "hash_verify": self.hash_verify_check.isChecked(),
                "parallel_hash": self.parallel_hash_check.isChecked(),
                "single_directory_mode": self.single_directory_check.isChecked(),
                "ignore_filename": self.ignore_filename_check.isChecked(),
                "partial_hash_threshold_check": self.partial_hash_threshold_check.isChecked(),
                "partial_hash_threshold_mb": self.partial_hash_threshold_spin.value(),
                "partial_hash_video_only": self.partial_hash_video_only_check.isChecked(),
                "similar_image_mode": self.similar_image_check.isChecked(),
                "similarity_algorithm": self.similarity_algorithm_combo.currentData(),
                "similar_image_distance": self.similar_image_distance_spin.value(),
                "excluded_dir_names": self.excluded_dirs_edit.text(),
                "skip_hidden_system": self.skip_hidden_system_check.isChecked(),
                "bulk_verified_only": self.bulk_verified_only_check.isChecked(),
                "move_instead_delete": self.move_instead_delete_check.isChecked(),
                "quarantine_folder": self.quarantine_folder_edit.text().strip(),
                "verify_filter": self.verify_filter_combo.currentData(),
                "extension_filter": self._extension_filter,
                "directory_group_filter": list(self._directory_group_filter) if self._directory_group_filter else None,
                "view_mode": self.view_mode_combo.currentData(),
                "hash_mode_label": self.hash_mode_label.text(),
                "stage_value": self.stage_progress_bar.value(),
                "stage_text": self.stage_progress_bar.format(),
            },
        }

    def _collect_result_rows(self):
        return self.result_model.serialized_rows()

    def _restore_session(self, payload):
        ui_state = payload.get("ui_state", {})
        self.stop_scan()
        self.result_model.clear()
        self.directory_model.clear()
        self._pending_rows.clear()
        self._result_keys.clear()
        self._extension_filter = ""
        self._directory_group_filter = None

        self.folder_a_edit.setText(ui_state.get("folder_a", ""))
        self.folder_b_edit.setText(ui_state.get("folder_b", ""))
        self.min_size_spin.setValue(int(ui_state.get("min_size_mb", 1) or 1))
        self.custom_ext_edit.setText(ui_state.get("custom_exts", ""))
        self.hash_verify_check.setChecked(bool(ui_state.get("hash_verify")))
        self.parallel_hash_check.setChecked(bool(ui_state.get("parallel_hash", True)))
        self.single_directory_check.setChecked(bool(ui_state.get("single_directory_mode")))
        self.ignore_filename_check.setChecked(bool(ui_state.get("ignore_filename")))
        self.partial_hash_threshold_check.setChecked(bool(ui_state.get("partial_hash_threshold_check")))
        self.partial_hash_threshold_spin.setValue(int(ui_state.get("partial_hash_threshold_mb", 200) or 200))
        self.partial_hash_video_only_check.setChecked(bool(ui_state.get("partial_hash_video_only")))
        self.similar_image_check.setChecked(bool(ui_state.get("similar_image_mode")))
        self._set_combo_by_data(self.similarity_algorithm_combo, ui_state.get("similarity_algorithm", "dhash"))
        self.similar_image_distance_spin.setValue(
            int(ui_state.get("similar_image_distance", self.similar_image_distance_spin.value()) or 0)
        )
        self.excluded_dirs_edit.setText(ui_state.get("excluded_dir_names", DEFAULT_EXCLUDED_DIR_NAMES))
        self.skip_hidden_system_check.setChecked(bool(ui_state.get("skip_hidden_system", True)))
        self.bulk_verified_only_check.setChecked(bool(ui_state.get("bulk_verified_only")))
        self.move_instead_delete_check.setChecked(bool(ui_state.get("move_instead_delete")))
        self.quarantine_folder_edit.setText(ui_state.get("quarantine_folder", ""))

        self._set_combo_by_data(self.scan_type_combo, ui_state.get("scan_type", "all"))
        self._set_combo_by_data(self.drag_side_combo, ui_state.get("drag_side", "a"))
        self._set_combo_by_data(self.verify_filter_combo, ui_state.get("verify_filter", "all"))
        self._set_combo_by_data(self.view_mode_combo, ui_state.get("view_mode", "files"))
        self._on_scan_type_changed()

        for row_info in payload.get("result_rows", []):
            self.add_result_row(row_info)
        while self._pending_rows:
            self._flush_pending_rows()

        for row_info in payload.get("pending_rows", []):
            self.add_result_row(row_info)
        while self._pending_rows:
            self._flush_pending_rows()

        directory_group_filter = ui_state.get("directory_group_filter")
        self._directory_group_filter = tuple(directory_group_filter) if directory_group_filter else None
        self.directory_group_filter_label.setText(
            "目录组筛选: 全部"
            if self._directory_group_filter is None
            else f"目录组筛选: {self._directory_group_filter[0]}  <->  {self._directory_group_filter[1]}"
        )
        self._set_extension_filter(ui_state.get("extension_filter", ""))
        self.update_stage_progress(
            int(ui_state.get("stage_value", 0) or 0),
            3,
            ui_state.get("stage_text", "会话已恢复"),
        )
        self.update_hash_mode(ui_state.get("hash_mode_label", "哈希模式: 未检测"))
        self._apply_hash_filter()

    def _set_combo_by_data(self, combo, value):
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _require_send2trash(self):
        if _send2trash_lib is None:
            QMessageBox.critical(self, "缺少依赖", "当前环境未安装 send2trash，无法移动到回收站。")
            return None
        return _send2trash_lib

    def _on_session_save_finished(self, file_path):
        self._session_save_in_progress = False
        self.save_session_button.setEnabled(True)
        self._session_save_task = None
        StateManager().set_last_path("duplicate_compare_session", file_path)
        self.update_status(f"会话已保存: {file_path}")

    def _on_session_save_failed(self, message):
        self._session_save_in_progress = False
        self.save_session_button.setEnabled(True)
        self._session_save_task = None
        QMessageBox.critical(self, "保存会话失败", message)

    def show_context_menu(self, pos):
        index = self.result_table.indexAt(pos)
        if not index.isValid():
            return
        row = self.result_proxy_model.mapToSource(index).row()

        menu = QMenu(self)
        open_a_action = QAction("打开盘A所在文件夹", self)
        open_a_action.triggered.connect(lambda: self.open_file_folder(row, "a"))
        menu.addAction(open_a_action)

        open_b_action = QAction("打开盘B所在文件夹", self)
        open_b_action.triggered.connect(lambda: self.open_file_folder(row, "b"))
        menu.addAction(open_b_action)

        copy_a_action = QAction("复制盘A完整路径", self)
        copy_a_action.triggered.connect(lambda: self.copy_file_path(row, "a"))
        menu.addAction(copy_a_action)

        copy_b_action = QAction("复制盘B完整路径", self)
        copy_b_action.triggered.connect(lambda: self.copy_file_path(row, "b"))
        menu.addAction(copy_b_action)

        compare_action = QAction("WinMerge 比较", self)
        compare_action.triggered.connect(lambda: self.compare_selected_files(row))
        menu.addAction(compare_action)

        preview_action = QAction("大图预览", self)
        preview_action.triggered.connect(lambda: self.preview_selected_images(row))
        menu.addAction(preview_action)

        menu.addSeparator()

        delete_a_action = QAction("删除盘A中的重复文件", self)
        delete_a_action.triggered.connect(lambda: self.delete_duplicate_from_side(row, "a"))
        menu.addAction(delete_a_action)

        delete_b_action = QAction("删除盘B中的重复文件", self)
        delete_b_action.triggered.connect(lambda: self.delete_duplicate_from_side(row, "b"))
        menu.addAction(delete_b_action)

        menu.exec(self.result_table.viewport().mapToGlobal(pos))

    def compare_selected_files(self, row=None):
        if row is None:
            selected = self._selected_rows()
            if not selected:
                return
            row = selected[0]

        path_a = self._path_from_cell(row, "a")
        path_b = self._path_from_cell(row, "b")
        if not path_a or not path_b:
            return

        winmerge_path = self._find_winmerge()
        try:
            if winmerge_path:
                subprocess.Popen([winmerge_path, path_a, path_b])
                self.update_status("已启动 WinMerge 比较。")
            else:
                self.open_file_folder(row, "a")
                self.open_file_folder(row, "b")
                self.update_status("未找到 WinMerge，已分别打开两个文件所在目录。")
        except Exception as exc:
            QMessageBox.warning(self, "比较失败", str(exc))

    def preview_selected_images(self, row=None):
        if row is None:
            selected = self._selected_rows()
            if not selected:
                return
            row = selected[0]

        visible_rows = self._visible_preview_rows()
        if not visible_rows:
            QMessageBox.information(self, "提示", "当前没有可预览媒体。")
            return

        current_pair = {
            "path_a": self._path_from_cell(row, "a"),
            "path_b": self._path_from_cell(row, "b"),
        }
        try:
            current_index = next(
                index
                for index, row_info in enumerate(visible_rows)
                if row_info["path_a"] == current_pair["path_a"] and row_info["path_b"] == current_pair["path_b"]
            )
        except StopIteration:
            current_index = 0

        path_a = current_pair["path_a"]
        path_b = current_pair["path_b"]
        if not self._is_previewable_media(path_a) and not self._is_previewable_media(path_b):
            QMessageBox.information(self, "提示", "当前选中项不是可预览媒体。")
            return

        dialog = LargeImagePreviewDialog(visible_rows, current_index, self)
        dialog.exec()

    def filter_by_selected_extension(self):
        selected = self._selected_rows()
        if not selected:
            return
        row = selected[0]
        row_info = self.result_model.get_row(row) or {}
        file_name = row_info.get("name", "")
        extension = self._extension_from_file_name(file_name)
        self._set_extension_filter(extension)

    def clear_extension_filter(self):
        self._set_extension_filter("")

    def clear_directory_group_filter(self):
        self._directory_group_filter = None
        self.directory_group_filter_label.setText("目录组筛选: 全部")
        self._apply_hash_filter()

    def delete_duplicate_from_side(self, row, side):
        file_path = self._path_from_cell(row, side)
        if not file_path:
            return
        action_label = "移动到待清理仓库" if self.move_instead_delete_check.isChecked() else "移动到回收站"

        reply = QMessageBox.question(
            self,
            "确认处理",
            f"确定要将该重复文件从盘{side.upper()}{action_label}吗？\n\n{file_path}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            if self.move_instead_delete_check.isChecked():
                self._move_row_file_to_quarantine(row, side)
            else:
                send2trash_module = self._require_send2trash()
                if send2trash_module is None:
                    return
                if os.path.exists(file_path):
                    send2trash_module.send2trash(file_path)
            row_info = self.result_model.get_row(row)
            if row_info:
                self._result_keys.discard((row_info.get("path_a", ""), row_info.get("path_b", "")))
            self.result_model.remove_rows([row])
            self._apply_hash_filter()
            status_text = "已移动到待清理仓库" if self.move_instead_delete_check.isChecked() else "已删除"
            self.update_status(f"盘{side.upper()}中的重复文件{status_text}。")
        except Exception as exc:
            QMessageBox.warning(self, "处理失败", str(exc))

    def bulk_keep_side(self, keep_side):
        rows = self._target_rows_for_bulk_action(verified_only=self.bulk_verified_only_check.isChecked())
        if not rows:
            message = "当前没有可处理的结果。"
            if self.bulk_verified_only_check.isChecked():
                message = "当前没有可处理的已校验结果。"
            QMessageBox.information(self, "提示", message)
            return

        delete_side = "b" if keep_side == "a" else "a"
        delete_entries = []
        missing_paths = []
        for row in rows:
            file_path = self._path_from_cell(row, delete_side)
            if not file_path:
                continue
            if os.path.exists(file_path):
                delete_entries.append((row, file_path))
            else:
                missing_paths.append(file_path)

        if not delete_entries and not missing_paths:
            QMessageBox.information(self, "提示", f"当前没有可从盘{delete_side.upper()}删除的文件。")
            return

        action_label = "移动到待清理仓库" if self.move_instead_delete_check.isChecked() else "移动到回收站"
        reply = QMessageBox.question(
            self,
            "确认批量处理",
            (
                f"将保留盘{keep_side.upper()}，并把盘{delete_side.upper()}中的 {len(delete_entries)} 个重复文件{action_label}。\n\n"
                f"已不存在文件: {len(missing_paths)} 个。\n\n"
                "如果当前有选中行，则只处理选中行；否则处理当前筛选后可见的全部结果。\n\n是否继续？"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        if not self.move_instead_delete_check.isChecked():
            send2trash_module = self._require_send2trash()
            if send2trash_module is None:
                return
        else:
            send2trash_module = None

        removed = 0
        failed = 0
        success_paths = []
        failed_paths = []
        for row, file_path in delete_entries:
            try:
                if self.move_instead_delete_check.isChecked():
                    self._move_row_file_to_quarantine(row, delete_side)
                else:
                    send2trash_module.send2trash(file_path)
                removed += 1
                success_paths.append(file_path)
            except Exception:
                failed += 1
                failed_paths.append(file_path)

        self._remove_missing_rows_for_side(delete_side)
        self._apply_hash_filter()
        detail_lines = [
            f"保留盘{keep_side.upper()}，处理盘{delete_side.upper()}",
            f"成功处理: {removed}",
            f"处理失败: {failed}",
            f"已不存在: {len(missing_paths)}",
            "",
            "[成功处理]",
            *success_paths,
            "",
            "[处理失败]",
            *failed_paths,
            "",
            "[已不存在]",
            *missing_paths,
        ]
        OperationDetailDialog("批量保留执行明细", "\n".join(detail_lines), self).exec()
        action_result = "移动" if self.move_instead_delete_check.isChecked() else "删除"
        self.update_status(
            f"批量保留盘{keep_side.upper()}完成：成功{action_result} {removed} 个，失败 {failed} 个。"
        )

    def _move_row_file_to_quarantine(self, row, side):
        file_path = self._path_from_cell(row, side)
        if not file_path or not os.path.exists(file_path):
            raise FileNotFoundError("源文件不存在。")
        quarantine_root = self.quarantine_folder_edit.text().strip()
        if not quarantine_root:
            raise RuntimeError("请先设置待清理仓库目录。")
        os.makedirs(quarantine_root, exist_ok=True)

        row_info = self.result_model.get_row(row) or {}
        relative_key = "relative_a" if side == "a" else "relative_b"
        relative_path = row_info.get(relative_key) or os.path.basename(file_path)
        normalized_relative = os.path.normpath(relative_path).lstrip("\\/")
        destination_path = os.path.join(quarantine_root, f"盘{side.upper()}", normalized_relative)
        destination_dir = os.path.dirname(destination_path)
        os.makedirs(destination_dir, exist_ok=True)
        if os.path.exists(destination_path):
            destination_path = self._make_unique_destination_path(destination_path)
        shutil.move(file_path, destination_path)
        return destination_path

    def _make_unique_destination_path(self, destination_path):
        base, ext = os.path.splitext(destination_path)
        counter = 1
        candidate = destination_path
        while os.path.exists(candidate):
            candidate = f"{base}_{counter}{ext}"
            counter += 1
        return candidate

    def export_directory_aggregation(self):
        if self.directory_model.rowCount() == 0:
            QMessageBox.information(self, "提示", "当前没有可导出的目录聚合结果。")
            return

        choice_box = QMessageBox(self)
        choice_box.setWindowTitle("导出范围")
        choice_box.setText("选择目录聚合导出范围")
        current_button = choice_box.addButton("仅当前筛选结果", QMessageBox.ButtonRole.AcceptRole)
        all_button = choice_box.addButton("导出全部结果", QMessageBox.ButtonRole.ActionRole)
        cancel_button = choice_box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        choice_box.exec()

        clicked_button = choice_box.clickedButton()
        if clicked_button == cancel_button or clicked_button is None:
            return

        export_visible_only = clicked_button == current_button

        initial = StateManager().get_last_path("duplicate_compare_directory_export")
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出目录聚合结果",
            os.path.join(initial, "duplicate_compare_directory_groups.csv") if initial else "duplicate_compare_directory_groups.csv",
            "CSV 文件 (*.csv);;JSON 文件 (*.json)",
        )
        if not file_path:
            return

        rows = self._collect_directory_aggregation_rows(visible_only=export_visible_only)

        try:
            if file_path.lower().endswith(".json"):
                with open(file_path, "w", encoding="utf-8") as file:
                    json.dump(rows, file, ensure_ascii=False, indent=2)
            else:
                with open(file_path, "w", encoding="utf-8-sig", newline="") as file:
                    writer = csv.DictWriter(
                        file,
                        fieldnames=["dir_a", "dir_b", "count", "size_mb", "verified_count", "extensions"],
                    )
                    writer.writeheader()
                    writer.writerows(rows)
            StateManager().set_last_path("duplicate_compare_directory_export", file_path)
            self.update_status(f"目录聚合结果已导出: {file_path}")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))

    def copy_file_path(self, row, side):
        file_path = self._path_from_cell(row, side)
        if file_path:
            QApplication.clipboard().setText(file_path)
            self.update_status(f"已复制盘{side.upper()}路径。")

    def open_file_folder(self, row, side):
        file_path = self._path_from_cell(row, side)
        if not file_path or not os.path.exists(file_path):
            QMessageBox.warning(self, "错误", "文件不存在。")
            return

        folder_path = os.path.dirname(file_path)
        try:
            if os.name == "nt":
                ok = QProcess.startDetached("explorer.exe", ["/select,", file_path])
                if not ok:
                    raise RuntimeError("explorer select failed")
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", file_path])
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(folder_path))
            self.update_status(f"已打开盘{side.upper()}所在文件夹。")
        except Exception:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder_path))

    def _drag_path_for_row(self, row):
        side = self.drag_side_combo.currentData()
        return self._path_from_cell(row, side)

    def _path_from_cell(self, row, side):
        row_info = self.result_model.get_row(row)
        if not row_info:
            return ""
        return row_info.get("path_a", "") if side == "a" else row_info.get("path_b", "")

    def _selected_rows(self):
        selection_model = self.result_table.selectionModel()
        if selection_model is None:
            return []
        return sorted({self.result_proxy_model.mapToSource(index).row() for index in selection_model.selectedRows()})

    def _visible_result_rows(self):
        rows = []
        for proxy_row in range(self.result_proxy_model.rowCount()):
            proxy_index = self.result_proxy_model.index(proxy_row, 0)
            if proxy_index.isValid():
                rows.append(self.result_proxy_model.mapToSource(proxy_index).row())
        return rows

    def _target_rows_for_bulk_action(self, verified_only=False):
        selected_rows = self._selected_rows()
        target_rows = selected_rows if selected_rows else self._visible_result_rows()
        if not verified_only:
            return target_rows
        return [row for row in target_rows if self._is_row_verified(row)]

    def _remove_missing_rows_for_side(self, side):
        rows_to_remove = []
        for row in range(self.result_model.rowCount()):
            file_path = self._path_from_cell(row, side)
            if file_path and not os.path.exists(file_path):
                rows_to_remove.append(row)
        for row in rows_to_remove:
            row_info = self.result_model.get_row(row)
            if row_info:
                self._result_keys.discard((row_info.get("path_a", ""), row_info.get("path_b", "")))
        self.result_model.remove_rows(rows_to_remove)

    def _selected_row_has_previewable_image(self):
        selected = self._selected_rows()
        if not selected:
            return False
        row = selected[0]
        return self._is_previewable_media(self._path_from_cell(row, "a")) or self._is_previewable_media(
            self._path_from_cell(row, "b")
        )

    def _visible_preview_rows(self):
        rows = []
        for row in self._visible_result_rows():
            path_a = self._path_from_cell(row, "a")
            path_b = self._path_from_cell(row, "b")
            if self._is_previewable_media(path_a) or self._is_previewable_media(path_b):
                rows.append({"path_a": path_a, "path_b": path_b})
        return rows

    def _on_view_mode_changed(self, _index=0):
        is_file_view = self.view_mode_combo.currentData() == "files"
        self.result_table.setVisible(is_file_view)
        self.directory_table.setVisible(not is_file_view)
        if not is_file_view:
            self._update_directory_aggregation()
        self._update_action_state()

    def _sort_directory_table(self, column):
        self.directory_table.sortByColumn(column, Qt.SortOrder.DescendingOrder)
        self._update_action_state()

    def _on_extension_filter_changed(self, _index=0):
        selected_value = self.extension_filter_combo.currentData()
        self._extension_filter = selected_value or ""
        self._sync_extension_filter_status()
        self._apply_hash_filter()

    def _set_extension_filter(self, extension_key):
        self._extension_filter = extension_key or ""
        target_index = self.extension_filter_combo.findData(self._extension_filter)
        self.extension_filter_combo.blockSignals(True)
        self.extension_filter_combo.setCurrentIndex(target_index if target_index >= 0 else 0)
        self.extension_filter_combo.blockSignals(False)
        self._sync_extension_filter_status()
        self._apply_hash_filter()

    def _sync_extension_filter_status(self):
        if not self._extension_filter:
            self.ext_filter_status_label.setText("扩展名筛选: 全部")
        elif self._extension_filter == NO_EXTENSION_TOKEN:
            self.ext_filter_status_label.setText("扩展名筛选: 无扩展名")
        else:
            self.ext_filter_status_label.setText(f"扩展名筛选: 仅 {self._extension_filter}")

    def _extension_from_file_name(self, file_name):
        extension = os.path.splitext(file_name)[1].lower()
        return extension or NO_EXTENSION_TOKEN

    def _row_directory_group(self, row):
        row_info = self.result_model.get_row(row) or {}
        relative_a = row_info.get("relative_a", "")
        relative_b = row_info.get("relative_b", "")
        return (os.path.dirname(relative_a) or ".", os.path.dirname(relative_b) or ".")

    def _row_matches_verify_filter(self, row, mode):
        row_info = self.result_model.get_row(row) or {}
        verify_text = row_info.get("verify_text") or ("是" if row_info.get("verified_hash") else "否")
        if mode == "verified":
            return verify_text == "是"
        if mode == "unverified":
            return verify_text != "是"
        return True

    def _is_row_verified(self, row):
        row_info = self.result_model.get_row(row) or {}
        verify_text = row_info.get("verify_text") or ("是" if row_info.get("verified_hash") else "否")
        return verify_text == "是"

    def _row_matches_pre_extension_filters(self, row, mode):
        if not self._row_matches_verify_filter(row, mode):
            return False
        if self._directory_group_filter is None:
            return True
        return self._row_directory_group(row) == self._directory_group_filter

    def _row_matches_filters(self, row, mode):
        if not self._row_matches_pre_extension_filters(row, mode):
            return False
        if not self._extension_filter:
            return True
        row_info = self.result_model.get_row(row) or {}
        file_name = row_info.get("name", "")
        return self._extension_from_file_name(file_name) == self._extension_filter

    def _refresh_extension_filter_options(self, mode):
        counts = {}
        for row in range(self.result_model.rowCount()):
            if not self._row_matches_pre_extension_filters(row, mode):
                continue
            row_info = self.result_model.get_row(row) or {}
            file_name = row_info.get("name", "")
            extension = self._extension_from_file_name(file_name)
            counts[extension] = counts.get(extension, 0) + 1

        current_filter = self._extension_filter
        self.extension_filter_combo.blockSignals(True)
        self.extension_filter_combo.clear()
        self.extension_filter_combo.addItem("全部扩展名", "")
        for extension, count in sorted(
            counts.items(),
            key=lambda item: (-item[1], "" if item[0] == NO_EXTENSION_TOKEN else item[0]),
        ):
            label = "无扩展名" if extension == NO_EXTENSION_TOKEN else extension.lstrip(".")
            self.extension_filter_combo.addItem(f"{label} ({count})", extension)

        if current_filter and current_filter not in counts:
            self._extension_filter = ""

        selected_index = self.extension_filter_combo.findData(self._extension_filter)
        self.extension_filter_combo.setCurrentIndex(selected_index if selected_index >= 0 else 0)
        self.extension_filter_combo.blockSignals(False)
        self._sync_extension_filter_status()

    def _update_directory_aggregation(self):
        rows = self._collect_directory_aggregation_rows(visible_only=True)
        self.directory_model.set_rows(rows)

    def _collect_directory_aggregation_rows(self, visible_only):
        groups = {}
        candidate_rows = self._visible_result_rows() if visible_only else list(range(self.result_model.rowCount()))
        for row in candidate_rows:
            row_info = self.result_model.get_row(row) or {}
            relative_a = row_info.get("relative_a", "")
            relative_b = row_info.get("relative_b", "")
            dir_a = os.path.dirname(relative_a) or "."
            dir_b = os.path.dirname(relative_b) or "."
            extension = self._extension_from_file_name(row_info.get("name", ""))
            group_key = (dir_a, dir_b)
            group = groups.setdefault(
                group_key,
                {"count": 0, "size_mb": 0.0, "verified": 0, "extensions": {}},
            )
            group["count"] += 1
            try:
                group["size_mb"] += float(row_info.get("size_mb", 0.0) or 0.0)
            except ValueError:
                pass
            verify_text = row_info.get("verify_text") or ("是" if row_info.get("verified_hash") else "否")
            if verify_text == "是":
                group["verified"] += 1
            group["extensions"][extension] = group["extensions"].get(extension, 0) + 1

        rows = []
        for (dir_a, dir_b), data in sorted(groups.items(), key=lambda item: (-item[1]["count"], item[0][0], item[0][1])):
            ext_summary_parts = []
            for extension, count in sorted(data["extensions"].items(), key=lambda item: (-item[1], item[0])):
                label = "无扩展名" if extension == NO_EXTENSION_TOKEN else extension.lstrip(".")
                ext_summary_parts.append(f"{label} ({count})")
            rows.append(
                {
                    "dir_a": dir_a,
                    "dir_b": dir_b,
                    "count": data["count"],
                    "size_mb": round(data["size_mb"], 2),
                    "verified_count": data["verified"],
                    "extensions": ", ".join(ext_summary_parts),
                }
            )
        return rows

    def _jump_to_directory_group(self, index):
        source_index = self.directory_proxy_model.mapToSource(index)
        row_info = self.directory_model.get_row(source_index.row()) if source_index.isValid() else None
        group_key = (row_info.get("dir_a"), row_info.get("dir_b")) if row_info else None
        if not group_key:
            return
        self._directory_group_filter = tuple(group_key)
        self.directory_group_filter_label.setText(
            f"目录组筛选: {self._directory_group_filter[0]}  <->  {self._directory_group_filter[1]}"
        )
        self.view_mode_combo.setCurrentIndex(self.view_mode_combo.findData("files"))
        self._apply_hash_filter()
        self._select_first_visible_result()

    def _select_first_visible_result(self):
        if self.result_proxy_model.rowCount() <= 0:
            return
        self.result_table.selectRow(0)
        self.result_table.scrollTo(self.result_proxy_model.index(0, 0))

    def _apply_hash_filter(self):
        mode = self.verify_filter_combo.currentData() if hasattr(self, "verify_filter_combo") else "all"
        self.result_proxy_model.set_filters(mode, self._extension_filter, self._directory_group_filter)
        self._refresh_extension_filter_options(mode)
        self._update_directory_aggregation()
        self._update_action_state()

    def _update_previews(self):
        if self.view_mode_combo.currentData() != "files":
            self._set_preview_label(self.preview_a_label, "", "盘A预览")
            self._set_preview_label(self.preview_b_label, "", "盘B预览")
            self.preview_a_path_label.setText("盘A路径: -")
            self.preview_b_path_label.setText("盘B路径: -")
            self._preview_paths = {"a": "", "b": ""}
            return
        selected = self._selected_rows()
        if not selected:
            self._set_preview_label(self.preview_a_label, "", "盘A预览")
            self._set_preview_label(self.preview_b_label, "", "盘B预览")
            self.preview_a_path_label.setText("盘A路径: -")
            self.preview_b_path_label.setText("盘B路径: -")
            self._preview_paths = {"a": "", "b": ""}
            return

        row = selected[0]
        path_a = self._path_from_cell(row, "a")
        path_b = self._path_from_cell(row, "b")
        self._preview_paths = {"a": path_a, "b": path_b}
        self.preview_a_path_label.setText(f"盘A路径: {path_a or '-'}")
        self.preview_b_path_label.setText(f"盘B路径: {path_b or '-'}")
        self._set_preview_label(self.preview_a_label, path_a, "盘A预览")
        self._set_preview_label(self.preview_b_label, path_b, "盘B预览")

    def _refresh_preview_after_resize(self):
        if self.view_mode_combo.currentData() != "files":
            return
        if not getattr(self, "_preview_paths", None):
            return
        self._set_preview_label(self.preview_a_label, self._preview_paths.get("a", ""), "盘A预览")
        self._set_preview_label(self.preview_b_label, self._preview_paths.get("b", ""), "盘B预览")

    def _set_preview_label(self, label, file_path, fallback_text):
        panel_key = "a" if label is self.preview_a_label else "b"
        self._preview_request_ids[panel_key] += 1
        request_id = self._preview_request_ids[panel_key]
        if not file_path or not os.path.exists(file_path) or not self._is_previewable_media(file_path):
            label.clear()
            label.setText(fallback_text)
            return
        label.clear()
        label.setText("图片加载中...")
        task = ImageLoadTask(panel_key, request_id, file_path, SIDEBAR_PREVIEW_SIZE)
        task.signals.finished.connect(self._on_sidebar_image_loaded)
        self._thread_pool.start(task)

    def _on_sidebar_image_loaded(self, panel_key, request_id, image, _metadata):
        if self._preview_request_ids.get(panel_key) != request_id:
            return
        label = self.preview_a_label if panel_key == "a" else self.preview_b_label
        if image is None:
            label.clear()
            label.setText("图片加载失败")
            return
        label.setPixmap(QPixmap.fromImage(image))

    def _is_previewable_media(self, file_path):
        lower_path = str(file_path).lower()
        return lower_path.endswith((".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff")) or lower_path.endswith(
            SCAN_TYPE_PRESETS["video"]
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_result_filter_visibility()
        self._sync_advanced_options_visibility()
        if getattr(self, "_preview_paths", None):
            self._preview_refresh_timer.start()

    def _find_winmerge(self):
        candidates = [
            shutil.which("WinMergeU.exe"),
            os.path.join(os.environ.get("ProgramFiles", "C:\\Program Files"), "WinMerge", "WinMergeU.exe"),
            os.path.join(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)"), "WinMerge", "WinMergeU.exe"),
        ]
        for path in candidates:
            if path and os.path.exists(path):
                return path
        return None

    def update_status(self, message):
        self.status_label.setText(message)

    def update_hash_mode(self, text):
        self.hash_mode_label.setText(text)

    def update_stage_progress(self, value, maximum, text):
        maximum = max(1, maximum)
        value = max(0, min(value, maximum))
        self.stage_progress_bar.setRange(0, maximum)
        self.stage_progress_bar.setValue(value)
        self.stage_progress_bar.setFormat(text)
