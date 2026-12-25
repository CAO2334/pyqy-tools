import os
import shutil
import subprocess
import json
import re
import sys
import ctypes
import time
import wave
import logging
import sqlite3
import threading
import tempfile
import hashlib
import csv
import math
from collections import deque, defaultdict, Counter
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from .config_manager import StateManager, CACHE_DIR
from .shell_gateway import ShellGateway
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                             QLineEdit, QFileDialog, QTableView,
                             QSpinBox, QHeaderView, QFrame, QMessageBox, QAbstractItemView,
                             QComboBox, QProgressBar, QDoubleSpinBox, QDialog, QCheckBox,
                             QFormLayout, QTextEdit,
                             QMenu, QApplication)
from PyQt6.QtCore import (QObject, QThread, pyqtSignal, Qt, pyqtSlot, QMimeData, QUrl,
                          QTimer, QProcess, QItemSelectionModel, QAbstractTableModel,
                          QSortFilterProxyModel, QModelIndex, QSize)
from PyQt6.QtGui import QDrag, QAction, QDesktopServices, QColor, QIcon, QPixmap


logger = logging.getLogger(__name__)


# 定义支持的视频文扩展名
VIDEO_EXTENSIONS = ('.mp4', '.mkv', '.avi', '.mov', '.wmv', '.flv', '.webm', '.mpg', '.mpeg', '.av1')
AUDIO_EXTENSIONS = ('.wav',)
FLAC_EXTENSIONS = ('.flac',)
MODE_VIDEO = "video"
MODE_AUDIO_FLAC = "audio_flac"
MODE_FLAC_FILTER = "flac_filter"
MODE_DUPLICATE_QUICK = "duplicate_quick"
MODE_DUPLICATE_CONTENT = "duplicate_content"
MODE_SIMILAR_VIDEO = "similar_video"
VIDEO_MODES = (
    MODE_VIDEO,
    MODE_DUPLICATE_QUICK,
    MODE_DUPLICATE_CONTENT,
    MODE_SIMILAR_VIDEO,
)
FLAC_MODE_FAST = "fast"
FLAC_MODE_SAMPLE = "sample"
FLAC_MODE_EXACT = "exact"
FLAC_SAMPLE_SECONDS = 30
FILTER_AND = "and"
FILTER_OR = "or"
FILTER_SIZE_ONLY = "size_only"
FILTER_METRIC_ONLY = "metric_only"
FILTER_MODES = (FILTER_AND, FILTER_OR, FILTER_SIZE_ONLY, FILTER_METRIC_ONLY)
ANALYZER_VERSION = 3
VIDEO_ANALYSIS_MODE = "video_metadata_v3"
QUICK_DUPLICATE_ANALYSIS_MODE = "quick_duplicate_v1"
CONTENT_DUPLICATE_ANALYSIS_MODE = "content_duplicate_v1"
SIMILAR_VIDEO_ANALYSIS_MODE = "similar_video_v2"
DEFAULT_VIDEO_WORKERS = 4
DEFAULT_FLAC_SAMPLE_WORKERS = 2
DEFAULT_FLAC_EXACT_WORKERS = 1
VIDEO_QUICK_BITRATE_THRESHOLD = 4000
FEATURE_B_LAST_RESULTS_KEY = "feature_b_last_results"
FEATURE_B_RESULT_SNAPSHOT_VERSION = 3
FEATURE_B_ANALYSIS_CACHE_FILE = os.path.join(CACHE_DIR, "feature_b_analysis_cache.sqlite3")
FEATURE_B_DRAG_ALIAS_KEY = "feature_b_drag_alias"
ALIAS_DIR_NAME = "_ff_alias"
FF_ALIAS_MAP_FILE = os.path.join(os.path.dirname(CACHE_DIR), "ff_alias_map.json")
FF_OUTPUT_WATCH_INTERVAL_MS = 30000
FF_OUTPUT_DURATION_TOLERANCE_RATIO = 0.001
FF_OUTPUT_DURATION_TOLERANCE_MIN = 1.0


def build_alias_filename(full_path):
    """为拖给格式工厂的硬链接生成纯 ASCII 文件名，优先使用文件名末尾的 [视频ID]。"""
    base = os.path.basename(full_path)
    stem, ext = os.path.splitext(base)
    if not re.fullmatch(r"\.[A-Za-z0-9]{1,8}", ext or ""):
        ext = ""
    match = re.search(r"\[([A-Za-z0-9_-]{3,64})\]\s*$", stem)
    if match:
        return f"ff_{match.group(1)}{ext}"
    digest = hashlib.sha1(
        os.path.normcase(os.path.abspath(full_path)).encode("utf-8")
    ).hexdigest()[:12]
    return f"ff_{digest}{ext}"


def ensure_alias_hardlink(full_path, alias_dir=None):
    """在源文件同卷创建或复用纯 ASCII 的硬链接别名，删除别名不会影响原文件。"""
    source = os.path.abspath(full_path)
    directory = alias_dir or os.path.join(os.path.dirname(source), ALIAS_DIR_NAME)
    os.makedirs(directory, exist_ok=True)
    base = build_alias_filename(source)
    stem, ext = os.path.splitext(base)
    for index in range(100):
        name = base if index == 0 else f"{stem}_{index}{ext}"
        candidate = os.path.join(directory, name)
        try:
            os.link(source, candidate)
            return candidate
        except FileExistsError:
            try:
                if os.path.samefile(source, candidate):
                    return candidate
            except OSError:
                pass
            continue
    raise OSError(f"无法为 {os.path.basename(source)} 生成唯一的别名")


def load_alias_registry():
    try:
        with open(FF_ALIAS_MAP_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_alias_registry(registry):
    directory = os.path.dirname(FF_ALIAS_MAP_FILE)
    os.makedirs(directory, exist_ok=True)
    temp_path = FF_ALIAS_MAP_FILE + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(registry, handle, ensure_ascii=False, indent=2)
    os.replace(temp_path, FF_ALIAS_MAP_FILE)


def register_alias_mapping(alias_path, original_path):
    registry = load_alias_registry()
    alias_key = os.path.normpath(alias_path)
    registry[alias_key] = {
        "original": os.path.normpath(original_path),
        "alias_stem": os.path.splitext(os.path.basename(alias_key))[0],
    }
    _save_alias_registry(registry)


def register_existing_aliases(root):
    """给已有的 _ff_alias 硬链接补登记映射，返回新增条数。"""
    if not root or not os.path.isdir(root):
        return 0
    registry = load_alias_registry()
    added = 0
    for dirpath, dirnames, filenames in os.walk(os.path.abspath(root)):
        alias_children = [d for d in dirnames if d.lower() == ALIAS_DIR_NAME]
        dirnames[:] = [d for d in dirnames if d.lower() != ALIAS_DIR_NAME]
        if not alias_children:
            continue
        originals_by_id = {}
        for filename in filenames:
            match = re.search(
                r"\[([A-Za-z0-9_-]{3,64})\]\s*$",
                os.path.splitext(filename)[0],
            )
            if match:
                originals_by_id.setdefault(match.group(1), os.path.join(dirpath, filename))
        if not originals_by_id:
            continue
        for child in alias_children:
            alias_dir = os.path.join(dirpath, child)
            try:
                alias_names = os.listdir(alias_dir)
            except OSError:
                continue
            for name in alias_names:
                if not name.lower().startswith("ff_"):
                    continue
                alias_stem = os.path.splitext(name)[0]
                original = originals_by_id.get(alias_stem[3:])
                if not original:
                    continue
                alias_path = os.path.join(alias_dir, name)
                alias_key = os.path.normpath(alias_path)
                if alias_key in registry or not os.path.isfile(alias_path):
                    continue
                try:
                    if not os.path.samefile(alias_path, original):
                        continue
                except OSError:
                    continue
                registry[alias_key] = {
                    "original": os.path.normpath(original),
                    "alias_stem": alias_stem,
                }
                added += 1
    if added:
        _save_alias_registry(registry)
    return added


def find_alias_paths_for_original(original_path):
    """找出某个原视频对应的所有别名（映射表 + _ff_alias 里同 inode 的硬链接）。"""
    original_abs = os.path.abspath(original_path)
    original_key = os.path.normcase(os.path.normpath(original_abs))
    found = []
    for alias_path, info in load_alias_registry().items():
        if not isinstance(info, dict):
            continue
        stored = info.get("original")
        if stored and os.path.normcase(os.path.normpath(stored)) == original_key:
            found.append(alias_path)
    alias_dir = os.path.join(os.path.dirname(original_abs), ALIAS_DIR_NAME)
    if os.path.isdir(alias_dir):
        try:
            names = os.listdir(alias_dir)
        except OSError:
            names = []
        for name in names:
            if not name.lower().startswith("ff_"):
                continue
            candidate = os.path.join(alias_dir, name)
            try:
                if os.path.isfile(candidate) and os.path.samefile(candidate, original_abs):
                    found.append(candidate)
            except OSError:
                continue
    result = []
    seen = set()
    for path in found:
        key = os.path.normcase(os.path.normpath(path))
        if key not in seen:
            seen.add(key)
            result.append(path)
    return result


def remove_alias_paths(alias_paths):
    """删除别名硬链接并同步清掉映射表条目，返回实际删掉的别名数。"""
    if not alias_paths:
        return 0
    registry = load_alias_registry()
    removed = 0
    changed = False
    for alias_path in alias_paths:
        key = os.path.normpath(alias_path)
        try:
            if os.path.exists(key):
                os.remove(key)
                removed += 1
        except OSError:
            logger.warning("删除别名失败: %s", key, exc_info=True)
            continue
        if key in registry:
            registry.pop(key, None)
            changed = True
    if changed:
        try:
            _save_alias_registry(registry)
        except OSError:
            logger.exception("保存别名映射表失败")
    return removed


def _formatfactory_watch_dirs():
    documents = os.path.join(os.path.expanduser("~"), "Documents", "FormatFactory")
    return [documents] if os.path.isdir(documents) else []


def _matches_alias_stem(stem, alias_stem):
    if stem == alias_stem:
        return True
    # 格式工厂可能在文件名后追加 "_1"、"(1)" 或开启“添加设置名称”后的
    # "[AV1 最终版]" 之类后缀。
    return (
        stem.startswith(alias_stem)
        and stem[len(alias_stem):len(alias_stem) + 1] in (" ", "_", "-", "(", "[")
    )


def find_formatfactory_outputs(registry=None, watch_dirs=None):
    """找出格式工厂用别名转出来的新文件（排除别名硬链接本身）。"""
    registry = load_alias_registry() if registry is None else registry
    dirs = set(watch_dirs if watch_dirs is not None else _formatfactory_watch_dirs())
    by_stem = {}
    for alias_path, info in registry.items():
        if not isinstance(info, dict):
            continue
        original = info.get("original")
        if not original or not os.path.exists(original):
            continue
        alias_stem = info.get("alias_stem") or os.path.splitext(
            os.path.basename(alias_path)
        )[0]
        by_stem.setdefault(alias_stem, []).append((alias_path, original))
        dirs.add(os.path.dirname(alias_path))
        dirs.add(os.path.dirname(original))

    candidates = []
    seen = set()
    for directory in dirs:
        if not os.path.isdir(directory):
            continue
        for dirpath, _dirnames, filenames in os.walk(directory):
            for filename in filenames:
                stem = os.path.splitext(filename)[0]
                for alias_stem, pairs in by_stem.items():
                    if not _matches_alias_stem(stem, alias_stem):
                        continue
                    path = os.path.join(dirpath, filename)
                    key = os.path.normcase(os.path.normpath(path))
                    if key in seen:
                        continue
                    for alias_path, original in pairs:
                        try:
                            if os.path.samefile(path, alias_path) or os.path.samefile(path, original):
                                continue
                        except OSError:
                            pass
                        seen.add(key)
                        candidates.append((path, original))
                        break
    return candidates


def recover_formatfactory_output(output_path, original_path):
    """把格式工厂产物改回原标题；产物若落在 _ff_alias 内则搬回原视频目录。"""
    output_path = os.path.normpath(output_path)
    original_path = os.path.normpath(original_path)
    extension = os.path.splitext(output_path)[1]
    parent = os.path.dirname(output_path)
    if os.path.basename(parent).lower() == ALIAS_DIR_NAME:
        target_dir = os.path.dirname(original_path)
    else:
        target_dir = parent
    base = os.path.splitext(os.path.basename(original_path))[0]
    target = os.path.join(target_dir, base + extension)
    counter = 1
    while os.path.exists(target):
        target = os.path.join(target_dir, f"{base}_{counter}{extension}")
        counter += 1
    os.makedirs(target_dir, exist_ok=True)
    os.rename(output_path, target)
    return target


def find_ffprobe_binary():
    for name in ("ffprobe", "ffprobe.exe"):
        path = shutil.which(name)
        if path:
            return path
    for path in (
        os.path.join(os.getcwd(), "ffprobe.exe"),
        os.path.join(os.getcwd(), "bin", "ffprobe.exe"),
    ):
        if os.path.exists(path):
            return path
    return None


def probe_media_duration(ffprobe_path, full_path, timeout=20):
    """用 ffprobe 读容器时长（秒）；读不到（半成品/损坏）返回 None。"""
    if not ffprobe_path or not full_path or not os.path.exists(full_path):
        return None
    command = [
        ffprobe_path,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        full_path,
    ]
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=creationflags,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    text = completed.stdout.decode("utf-8", errors="ignore").strip()
    if not text:
        return None
    return _positive_float(text.splitlines()[0].strip())


def is_file_released(full_path):
    """Windows 下独占打开成功 = 没有其他进程（格式工厂）还持有这个文件的句柄。"""
    if os.name != "nt":
        return True
    if not full_path or not os.path.exists(full_path):
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = ctypes.c_void_p
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ]
        kernel32.CloseHandle.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        # GENERIC_READ，共享模式 0，OPEN_EXISTING
        handle = kernel32.CreateFileW(full_path, 0x80000000, 0, None, 3, 0x80, None)
        invalid = ctypes.c_void_p(-1).value
        if not handle or handle in (invalid, 0xFFFFFFFF):
            return False
        kernel32.CloseHandle(handle)
        return True
    except (OSError, AttributeError):
        return False


def target_extensions_for_mode(scan_mode):
    """返回各筛选模式扫描的文件扩展名。"""
    if scan_mode == MODE_FLAC_FILTER:
        return FLAC_EXTENSIONS
    if scan_mode in VIDEO_MODES:
        return VIDEO_EXTENSIONS
    return AUDIO_EXTENSIONS
FEATURE_B_RESULT_SNAPSHOT_FILE = os.path.join(CACHE_DIR, "feature_b_last_results.json")
FEATURE_B_SCAN_HISTORY_FILE = os.path.join(CACHE_DIR, "feature_b_scan_history.json")
FEATURE_B_THUMBNAIL_DIR = os.path.join(CACHE_DIR, "feature_b_thumbnails")
FEATURE_B_HISTORY_VERSION = 1
MAX_SCAN_HISTORY = 50
RESULT_TABLE_COLUMN_COUNT = 13
NAME_COLUMN = 0
SIZE_COLUMN = 1
METRIC_COLUMN = 2
CODEC_COLUMN = 3
RESOLUTION_COLUMN = 4
DURATION_COLUMN = 5
FPS_COLUMN = 6
MODIFIED_COLUMN = 7
TARGET_SIZE_COLUMN = 8
SAVINGS_COLUMN = 9
GROUP_COLUMN = 10
SIMILARITY_COLUMN = 11
PATH_COLUMN = 12
MARKED_ROW_BACKGROUND = QColor("#FFF3CD")
SORT_ROLE = 257
QUICK_HASH_CHUNK_SIZE = 1024 * 1024
SIMILAR_SAMPLE_POSITIONS = (0.1, 0.5, 0.9)
SIMILAR_FRAME_SIDE = 16
VIDEO_FILTER_PRESETS = {
    "custom": {
        "label": "自定义",
    },
    "format_factory": {
        "label": "格式工厂：常用压缩候选",
        "size_threshold": 100,
        "metric_threshold": 10000,
        "filter_mode": FILTER_OR,
        "min_height": 0,
        "min_duration": 0,
        "min_fps": 0,
    },
    "large_1080p": {
        "label": "大体积 1080P+",
        "size_threshold": 500,
        "metric_threshold": 8000,
        "filter_mode": FILTER_AND,
        "min_height": 1080,
        "min_duration": 0,
        "min_fps": 0,
    },
    "high_bitrate_4k": {
        "label": "高码率 4K",
        "size_threshold": 0,
        "metric_threshold": 20000,
        "filter_mode": FILTER_METRIC_ONLY,
        "min_height": 2160,
        "min_duration": 0,
        "min_fps": 0,
    },
    "long_video": {
        "label": "长视频（1 小时以上）",
        "size_threshold": 0,
        "metric_threshold": 0,
        "filter_mode": FILTER_OR,
        "min_height": 0,
        "min_duration": 3600,
        "min_fps": 0,
    },
}


def build_ffprobe_bitrate_command(ffprobe_path, full_path):
    """兼容旧调用名：一次读取码率、时长、编码和画面信息。"""
    return [
        ffprobe_path,
        "-v", "error",
        "-show_entries",
        (
            "format=bit_rate,duration,size,format_name:"
            "stream=codec_type,codec_name,bit_rate,width,height,"
            "avg_frame_rate,r_frame_rate,pix_fmt,sample_rate,channels"
        ),
        "-of", "json",
        full_path,
    ]


def parse_ffprobe_bitrate_kbps(output):
    metadata = parse_ffprobe_metadata(output)
    return metadata.get("value2") if metadata else None


def _positive_float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number


def _parse_fraction(value):
    if value in (None, "", "0/0"):
        return None
    if isinstance(value, (int, float)):
        return _positive_float(value)
    text = str(value).strip()
    if "/" not in text:
        return _positive_float(text)
    numerator, denominator = text.split("/", 1)
    top = _positive_float(numerator)
    bottom = _positive_float(denominator)
    if top is None or bottom is None:
        return None
    return top / bottom


def format_duration(seconds):
    value = _coerce_optional_float(seconds)
    if value is None:
        return "-"
    total_seconds = max(0, int(round(value)))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def resolution_label(width, height):
    width = int(width or 0)
    height = int(height or 0)
    return f"{width}×{height}" if width and height else "-"


def aspect_ratio_label(width, height):
    width = int(width or 0)
    height = int(height or 0)
    if not width or not height:
        return "-"
    divisor = math.gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def parse_ffprobe_metadata(output, fallback_size_bytes=None):
    """解析 ffprobe JSON，并在缺少 bit_rate 时用文件大小/时长回退。"""
    try:
        payload = json.loads((output or "").strip())
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None

    format_data = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    streams = payload.get("streams") if isinstance(payload.get("streams"), list) else []
    video_streams = [
        stream for stream in streams
        if isinstance(stream, dict) and stream.get("codec_type") == "video"
    ]
    audio_streams = [
        stream for stream in streams
        if isinstance(stream, dict) and stream.get("codec_type") == "audio"
    ]

    bit_rate = _positive_float(format_data.get("bit_rate"))
    if bit_rate is None:
        stream_rates = [
            _positive_float(stream.get("bit_rate"))
            for stream in streams if isinstance(stream, dict)
        ]
        stream_rates = [rate for rate in stream_rates if rate is not None]
        if stream_rates:
            bit_rate = sum(stream_rates)
    duration = _positive_float(format_data.get("duration"))
    if duration is None:
        stream_durations = [
            _positive_float(stream.get("duration"))
            for stream in streams
            if isinstance(stream, dict)
        ]
        stream_durations = [value for value in stream_durations if value is not None]
        if stream_durations:
            duration = max(stream_durations)
    size_bytes = _positive_float(format_data.get("size"))
    if size_bytes is None:
        size_bytes = _positive_float(fallback_size_bytes)
    if bit_rate is None and duration and size_bytes:
        bit_rate = size_bytes * 8.0 / duration
    if bit_rate is None:
        return None

    primary_video = video_streams[0] if video_streams else {}
    primary_audio = audio_streams[0] if audio_streams else {}
    fps = (
        _parse_fraction(primary_video.get("avg_frame_rate"))
        or _parse_fraction(primary_video.get("r_frame_rate"))
    )
    return {
        "value2": round(bit_rate / 1000.0),
        "value3": None,
        "duration": round(duration, 3) if duration else None,
        "codec": str(primary_video.get("codec_name") or ""),
        "width": int(primary_video.get("width") or 0),
        "height": int(primary_video.get("height") or 0),
        "fps": round(fps, 3) if fps else None,
        "pixel_format": str(primary_video.get("pix_fmt") or ""),
        "audio_codec": str(primary_audio.get("codec_name") or ""),
        "audio_sample_rate": int(primary_audio.get("sample_rate") or 0),
        "audio_channels": int(primary_audio.get("channels") or 0),
        "container": str(format_data.get("format_name") or ""),
    }


def build_ffmpeg_flac_command(ffmpeg_path, full_path, sample_seconds=None):
    command = [ffmpeg_path, "-v", "error"]
    if sample_seconds:
        command.extend(["-t", str(int(sample_seconds))])
    command.extend([
        "-i", full_path,
        "-map_metadata", "-1",
        "-c:a", "flac",
        "-f", "flac",
        "-",
    ])
    return command


def build_analysis_cache_key(path, size_bytes, mtime, mode, analysis_mode):
    return {
        "path": os.path.normcase(os.path.abspath(os.path.normpath(path))),
        "size": int(size_bytes),
        "mtime": int(mtime),
        "mode": mode,
        "analysis_mode": analysis_mode or "",
        "version": ANALYZER_VERSION,
    }


def analysis_cache_id(cache_key):
    return "|".join([
        cache_key["path"],
        str(cache_key["size"]),
        str(cache_key["mtime"]),
        cache_key["mode"],
        cache_key["analysis_mode"],
        str(cache_key.get("version", ANALYZER_VERSION)),
    ])


class AnalysisCache:
    def __init__(self, path=FEATURE_B_ANALYSIS_CACHE_FILE):
        self.path = path
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=NORMAL")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS analysis_cache (
                cache_id TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                mode TEXT NOT NULL,
                analysis_mode TEXT NOT NULL,
                analyzer_version INTEGER NOT NULL,
                value_json TEXT NOT NULL,
                last_used REAL NOT NULL
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_analysis_cache_last_used ON analysis_cache(last_used)"
        )
        self._connection.commit()

    def load(self):
        """SQLite 在初始化时按需读取；保留方法用于兼容旧调用。"""

    def save(self):
        with self._lock:
            self._connection.commit()

    def get(self, cache_key):
        cache_id = analysis_cache_id(cache_key)
        with self._lock:
            row = self._connection.execute(
                "SELECT value_json FROM analysis_cache WHERE cache_id = ?",
                (cache_id,),
            ).fetchone()
            if row is None:
                return None
            self._connection.execute(
                "UPDATE analysis_cache SET last_used = ? WHERE cache_id = ?",
                (time.time(), cache_id),
            )
            try:
                value = json.loads(row[0])
            except (TypeError, ValueError, json.JSONDecodeError):
                self._connection.execute(
                    "DELETE FROM analysis_cache WHERE cache_id = ?",
                    (cache_id,),
                )
                return None
            return value if isinstance(value, dict) else None

    def set(self, cache_key, value):
        if not isinstance(value, dict):
            return
        cache_id = analysis_cache_id(cache_key)
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO analysis_cache (
                    cache_id, path, size_bytes, mtime_ns, mode, analysis_mode,
                    analyzer_version, value_json, last_used
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_id) DO UPDATE SET
                    value_json = excluded.value_json,
                    last_used = excluded.last_used
                """,
                (
                    cache_id,
                    cache_key["path"],
                    cache_key["size"],
                    cache_key["mtime"],
                    cache_key["mode"],
                    cache_key["analysis_mode"],
                    cache_key.get("version", ANALYZER_VERSION),
                    json.dumps(value, ensure_ascii=False, separators=(",", ":")),
                    time.time(),
                ),
            )
            self._connection.commit()

    def prune(self, max_entries=100000, max_age_days=180):
        cutoff = time.time() - max_age_days * 86400
        with self._lock:
            self._connection.execute(
                "DELETE FROM analysis_cache WHERE last_used < ?",
                (cutoff,),
            )
            count = self._connection.execute(
                "SELECT COUNT(*) FROM analysis_cache"
            ).fetchone()[0]
            if count > max_entries:
                self._connection.execute(
                    """
                    DELETE FROM analysis_cache
                    WHERE cache_id IN (
                        SELECT cache_id FROM analysis_cache
                        ORDER BY last_used ASC LIMIT ?
                    )
                    """,
                    (count - max_entries,),
                )
            self._connection.commit()

    def close(self):
        with self._lock:
            self._connection.commit()
            self._connection.close()


class ProgressThrottler:
    def __init__(self, emit_func, min_interval=0.25):
        self.emit_func = emit_func
        self.min_interval = min_interval
        self._last_emit_at = 0.0
        self._lock = threading.Lock()

    def emit(self, message, force=False):
        with self._lock:
            now = time.monotonic()
            if force or now - self._last_emit_at >= self.min_interval:
                self.emit_func(message)
                self._last_emit_at = now


class MediaAnalysisError(RuntimeError):
    """Raised when ffprobe cannot produce usable media metadata."""


FFPROBE_TIMEOUT_SECONDS = 30
MAX_TOOL_ERROR_TEXT = 600


def _summarize_tool_error(raw_error):
    """Normalize ffprobe stderr for a compact, actionable failure message."""
    if isinstance(raw_error, bytes):
        text = raw_error.decode("utf-8", errors="replace")
    else:
        text = str(raw_error or "")
    text = " ".join(text.split())
    if len(text) > MAX_TOOL_ERROR_TEXT:
        return text[:MAX_TOOL_ERROR_TEXT - 1].rstrip() + "…"
    return text


def matches_video_filters(file_size_mb, bitrate_kbps, size_threshold, metric_threshold, filter_mode):
    filter_mode = filter_mode if filter_mode in FILTER_MODES else FILTER_AND
    size_match = file_size_mb > size_threshold
    metric_match = bitrate_kbps is not None and bitrate_kbps > metric_threshold
    if filter_mode == FILTER_OR:
        return size_match or metric_match
    if filter_mode == FILTER_SIZE_ONLY:
        return size_match
    if filter_mode == FILTER_METRIC_ONLY:
        return metric_match
    return size_match and metric_match


def matches_extended_video_filters(analysis, filters, modified_timestamp=None):
    filters = filters if isinstance(filters, dict) else {}
    codec_filter = str(filters.get("codec") or "").strip().casefold()
    codec = str(analysis.get("codec") or "").casefold()
    if codec_filter and codec_filter != "all" and codec != codec_filter:
        return False
    if int(analysis.get("height") or 0) < int(filters.get("min_height") or 0):
        return False
    if float(analysis.get("duration") or 0) < float(filters.get("min_duration") or 0):
        return False
    if float(analysis.get("fps") or 0) < float(filters.get("min_fps") or 0):
        return False
    aspect_filter = str(filters.get("aspect_ratio") or "all")
    width = float(analysis.get("width") or 0)
    height = float(analysis.get("height") or 0)
    if aspect_filter != "all":
        if not width or not height:
            return False
        ratio = width / height
        if aspect_filter == "landscape" and ratio <= 1.05:
            return False
        if aspect_filter == "portrait" and ratio >= 0.95:
            return False
        if aspect_filter == "square" and abs(ratio - 1.0) > 0.05:
            return False
        if aspect_filter == "16:9" and abs(ratio - 16 / 9) > 0.08:
            return False
        if aspect_filter == "4:3" and abs(ratio - 4 / 3) > 0.08:
            return False
    max_age_days = int(filters.get("max_age_days") or 0)
    if max_age_days and modified_timestamp:
        cutoff = time.time() - max_age_days * 86400
        if float(modified_timestamp) < cutoff:
            return False
    return True


def estimate_video_target(file_size_mb, duration, current_bitrate_kbps, target_bitrate_kbps):
    duration = _coerce_optional_float(duration)
    current_bitrate = _coerce_optional_float(current_bitrate_kbps)
    target_bitrate = _coerce_optional_float(target_bitrate_kbps)
    file_size = max(0.0, float(file_size_mb or 0))
    if not duration or not current_bitrate or not target_bitrate:
        return None, None
    effective_target = min(current_bitrate, target_bitrate)
    target_size = duration * effective_target * 1000.0 / 8.0 / (1024 * 1024)
    target_size = min(file_size, target_size)
    savings = max(0.0, file_size - target_size)
    return round(target_size, 2), round(savings, 2)


def calculate_quick_hash(path, chunk_size=QUICK_HASH_CHUNK_SIZE):
    """读取文件头、中、尾三个片段；用于快速发现高度可信的相同文件。"""
    size = os.path.getsize(path)
    digest = hashlib.sha256()
    digest.update(str(size).encode("ascii"))
    with open(path, "rb") as stream:
        offsets = [0]
        if size > chunk_size:
            offsets.append(max(0, size // 2 - chunk_size // 2))
            offsets.append(max(0, size - chunk_size))
        for offset in sorted(set(offsets)):
            stream.seek(offset)
            digest.update(stream.read(chunk_size))
    return digest.hexdigest()


def calculate_full_hash(path, chunk_size=4 * 1024 * 1024, cancel_event=None):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return None
            block = stream.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def frame_hash_similarity(first_hashes, second_hashes):
    if not first_hashes or not second_hashes or len(first_hashes) != len(second_hashes):
        return 0.0
    compared_bits = 0
    different_bits = 0
    color_scores = []
    for first, second in zip(first_hashes, second_hashes):
        first_parts = str(first).split(":", 1)
        second_parts = str(second).split(":", 1)
        try:
            first_value = int(first_parts[0], 16)
            second_value = int(second_parts[0], 16)
        except (TypeError, ValueError):
            return 0.0
        bits = max(len(first_parts[0]), len(second_parts[0])) * 4
        compared_bits += bits
        different_bits += (first_value ^ second_value).bit_count()
        if len(first_parts) == 2 and len(second_parts) == 2:
            try:
                first_rgb = tuple(
                    int(first_parts[1][offset:offset + 2], 16)
                    for offset in (0, 2, 4)
                )
                second_rgb = tuple(
                    int(second_parts[1][offset:offset + 2], 16)
                    for offset in (0, 2, 4)
                )
            except (TypeError, ValueError):
                return 0.0
            distance = math.sqrt(sum(
                (first_component - second_component) ** 2
                for first_component, second_component in zip(first_rgb, second_rgb)
            ))
            color_scores.append(max(0.0, 1.0 - distance / math.sqrt(3 * 255 ** 2)))
    if not compared_bits:
        return 0.0
    structure_score = 1.0 - different_bits / compared_bits
    if color_scores:
        combined_score = structure_score * 0.85 + (sum(color_scores) / len(color_scores)) * 0.15
    else:
        combined_score = structure_score
    return round(combined_score * 100.0, 2)


def _media_identity_key(item, mode):
    if mode == MODE_DUPLICATE_QUICK:
        return item.get("size_bytes"), item.get("quick_hash")
    analysis = item.get("analysis") or {}
    return (
        item.get("full_hash"),
        round(float(analysis.get("duration") or 0), 2),
        int(analysis.get("width") or 0),
        int(analysis.get("height") or 0),
        str(analysis.get("codec") or ""),
        str(analysis.get("audio_codec") or ""),
    )


def group_exact_duplicates(items, mode):
    grouped = defaultdict(list)
    for item in items or []:
        key = _media_identity_key(item, mode)
        if mode == MODE_DUPLICATE_QUICK:
            invalid_key = key[0] is None or not key[1]
        else:
            invalid_key = not key[0]
        if invalid_key:
            continue
        grouped[key].append(item)
    results = []
    group_number = 0
    for members in grouped.values():
        if len(members) < 2:
            continue
        group_number += 1
        for member in members:
            row = dict(member.get("row") or {})
            row["group"] = f"重复组 {group_number}"
            row["similarity"] = 100.0
            results.append(row)
    return results


def group_similar_videos(items, threshold=88.0):
    candidates = [
        item for item in (items or [])
        if item.get("frame_hashes") and (item.get("analysis") or {}).get("duration")
    ]
    parents = list(range(len(candidates)))

    def find(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(first, second):
        first_root, second_root = find(first), find(second)
        if first_root != second_root:
            parents[second_root] = first_root

    duration_buckets = defaultdict(list)
    for index, item in enumerate(candidates):
        duration = float(item["analysis"].get("duration") or 0)
        duration_buckets[int(duration // 5)].append(index)

    pair_scores = {}
    for bucket, indexes in duration_buckets.items():
        nearby = indexes + duration_buckets.get(bucket - 1, []) + duration_buckets.get(bucket + 1, [])
        for first in indexes:
            first_analysis = candidates[first]["analysis"]
            first_duration = float(first_analysis.get("duration") or 0)
            first_ratio = (
                float(first_analysis.get("width") or 0) / float(first_analysis.get("height") or 1)
            )
            for second in nearby:
                if second <= first:
                    continue
                second_analysis = candidates[second]["analysis"]
                second_duration = float(second_analysis.get("duration") or 0)
                if abs(first_duration - second_duration) / max(first_duration, second_duration) > 0.03:
                    continue
                second_ratio = (
                    float(second_analysis.get("width") or 0) / float(second_analysis.get("height") or 1)
                )
                if abs(first_ratio - second_ratio) > 0.08:
                    continue
                score = frame_hash_similarity(
                    candidates[first].get("frame_hashes"),
                    candidates[second].get("frame_hashes"),
                )
                if score >= float(threshold):
                    pair_scores[(first, second)] = score
                    union(first, second)

    groups = defaultdict(list)
    for index in range(len(candidates)):
        groups[find(index)].append(index)
    results = []
    group_number = 0
    for indexes in groups.values():
        if len(indexes) < 2:
            continue
        group_number += 1
        representative = indexes[0]
        for index in indexes:
            if index == representative:
                similarity = 100.0
            else:
                pair = (min(representative, index), max(representative, index))
                similarity = pair_scores.get(pair)
                if similarity is None:
                    similarity = frame_hash_similarity(
                        candidates[representative].get("frame_hashes"),
                        candidates[index].get("frame_hashes"),
                    )
            row = dict(candidates[index].get("row") or {})
            row["group"] = f"相似组 {group_number}"
            row["similarity"] = round(similarity, 2)
            results.append(row)
    return results


def compare_scan_records(previous, current):
    previous = previous if isinstance(previous, dict) else {}
    current = current if isinstance(current, dict) else {}

    def inventory_map(record):
        return {
            os.path.normcase(os.path.normpath(item.get("path", ""))): item
            for item in record.get("inventory", [])
            if isinstance(item, dict) and item.get("path")
        }

    previous_files = inventory_map(previous)
    current_files = inventory_map(current)
    previous_paths, current_paths = set(previous_files), set(current_files)
    modified = sum(
        1 for path in previous_paths & current_paths
        if (
            int(previous_files[path].get("size", 0)) != int(current_files[path].get("size", 0))
            or int(previous_files[path].get("mtime", 0)) != int(current_files[path].get("mtime", 0))
        )
    )
    previous_results = {
        os.path.normcase(os.path.normpath(path))
        for path in previous.get("result_paths", []) if path
    }
    current_results = {
        os.path.normcase(os.path.normpath(path))
        for path in current.get("result_paths", []) if path
    }
    return {
        "added": len(current_paths - previous_paths),
        "removed": len(previous_paths - current_paths),
        "modified": modified,
        "result_added": len(current_results - previous_results),
        "result_removed": len(previous_results - current_results),
    }


def compact_scan_history(records):
    """每个目录/模式只保留最新一份文件清单，避免历史文件随大目录线性膨胀。"""
    compacted = [dict(record) for record in (records or []) if isinstance(record, dict)]
    seen_scopes = set()
    for record in reversed(compacted):
        scope = (
            os.path.normcase(os.path.normpath(record.get("folder_path", ""))),
            record.get("mode"),
        )
        if scope in seen_scopes:
            record.pop("inventory", None)
            record.pop("result_paths", None)
        else:
            seen_scopes.add(scope)
    return compacted[-MAX_SCAN_HISTORY:]


def load_scan_history(path=FEATURE_B_SCAN_HISTORY_FILE):
    try:
        with open(path, "r", encoding="utf-8") as stream:
            payload = json.load(stream)
    except FileNotFoundError:
        return []
    except (OSError, ValueError, json.JSONDecodeError):
        logger.warning("扫描历史损坏或无法读取: %s", path, exc_info=True)
        return []
    records = payload.get("records", []) if isinstance(payload, dict) else []
    return [record for record in records if isinstance(record, dict)]


def save_scan_history(records, path=FEATURE_B_SCAN_HISTORY_FILE):
    payload = {
        "version": FEATURE_B_HISTORY_VERSION,
        "records": compact_scan_history(records),
    }
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.",
        suffix=".tmp",
        dir=os.path.dirname(path),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.warning("无法清理扫描历史临时文件: %s", temp_path, exc_info=True)


def export_result_rows(rows, path):
    rows = normalize_result_rows(rows)
    target_path = os.path.abspath(os.path.normpath(path))
    target_dir = os.path.dirname(target_path)
    os.makedirs(target_dir, exist_ok=True)
    suffix = ".json" if target_path.lower().endswith(".json") else ".csv"
    fd, temp_path = tempfile.mkstemp(prefix=".feature-b-export-", suffix=suffix, dir=target_dir)
    os.close(fd)
    try:
        if suffix == ".json":
            with open(temp_path, "w", encoding="utf-8") as stream:
                json.dump(rows, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
        else:
            fieldnames = [
                "name", "value1", "value2", "codec", "resolution", "duration",
                "fps", "modified", "value3", "savings", "group", "similarity", "path",
            ]
            with open(temp_path, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
                stream.flush()
                os.fsync(stream.fileno())
        os.replace(temp_path, target_path)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.warning("无法清理导出临时文件: %s", temp_path, exc_info=True)


def _coerce_optional_float(value):
    if value in (None, "", "-"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalize_result_rows(rows):
    normalized = []
    seen_paths = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        raw_path = str(row.get("path") or "").strip()
        if not raw_path:
            continue
        path = os.path.abspath(os.path.normpath(raw_path))
        dedupe_key = os.path.normcase(path)
        if dedupe_key in seen_paths:
            continue
        seen_paths.add(dedupe_key)

        name = str(row.get("name") or os.path.basename(path))
        width = int(_coerce_optional_float(row.get("width")) or 0)
        height = int(_coerce_optional_float(row.get("height")) or 0)
        normalized.append({
            "name": name,
            "value1": _coerce_optional_float(row.get("value1")) or 0,
            "value2": _coerce_optional_float(row.get("value2")),
            "value3": _coerce_optional_float(row.get("value3")),
            "savings": _coerce_optional_float(row.get("savings")),
            "duration": _coerce_optional_float(row.get("duration")),
            "fps": _coerce_optional_float(row.get("fps")),
            "codec": str(row.get("codec") or ""),
            "audio_codec": str(row.get("audio_codec") or ""),
            "container": str(row.get("container") or ""),
            "pixel_format": str(row.get("pixel_format") or ""),
            "width": width,
            "height": height,
            "resolution": str(row.get("resolution") or resolution_label(width, height)),
            "aspect_ratio": str(row.get("aspect_ratio") or aspect_ratio_label(width, height)),
            "modified": str(row.get("modified") or ""),
            "mtime": int(_coerce_optional_float(row.get("mtime")) or 0),
            "group": str(row.get("group") or ""),
            "similarity": _coerce_optional_float(row.get("similarity")),
            "thumbnail": str(row.get("thumbnail") or ""),
            "marked": bool(row.get("marked", False)),
            "path": path,
        })
    return normalized


def build_result_snapshot(
    mode,
    folder_path,
    metric_threshold,
    size_threshold,
    analyze_flac,
    rows,
    flac_mode=None,
    filter_mode=FILTER_AND,
    advanced_filters=None,
    target_bitrate=6000,
):
    if flac_mode not in (FLAC_MODE_FAST, FLAC_MODE_SAMPLE, FLAC_MODE_EXACT):
        flac_mode = FLAC_MODE_EXACT if analyze_flac else FLAC_MODE_FAST
    return {
        "version": FEATURE_B_RESULT_SNAPSHOT_VERSION,
        "mode": (
            mode
            if mode in (*VIDEO_MODES, MODE_AUDIO_FLAC, MODE_FLAC_FILTER)
            else MODE_VIDEO
        ),
        "folder_path": os.path.normpath(folder_path) if folder_path else "",
        "metric_threshold": int(metric_threshold or 0),
        "size_threshold": int(size_threshold or 0),
        "analyze_flac": bool(analyze_flac),
        "flac_mode": flac_mode,
        "filter_mode": filter_mode if filter_mode in FILTER_MODES else FILTER_AND,
        "advanced_filters": dict(advanced_filters or {}),
        "target_bitrate": int(target_bitrate or 0),
        "rows": normalize_result_rows(rows),
    }


def rows_from_result_snapshot(snapshot):
    if not isinstance(snapshot, dict):
        return []
    return normalize_result_rows(snapshot.get("rows", []))


def save_result_snapshot_file(snapshot, path=FEATURE_B_RESULT_SNAPSHOT_FILE):
    """将大结果快照与全局配置分离，并采用原子替换避免损坏。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.",
        suffix=".tmp",
        dir=os.path.dirname(path),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(snapshot, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.warning("无法清理结果快照临时文件: %s", temp_path, exc_info=True)


def load_result_snapshot_file(path=FEATURE_B_RESULT_SNAPSHOT_FILE):
    try:
        with open(path, "r", encoding="utf-8") as stream:
            snapshot = json.load(stream)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, json.JSONDecodeError):
        logger.warning("视频筛选结果快照损坏或无法读取: %s", path, exc_info=True)
        return None
    return snapshot if isinstance(snapshot, dict) else None


class ResultTableModel(QAbstractTableModel):
    headers = [
        "文件名称", "大小 (MB)", "码率 (Kbps)", "编码", "分辨率",
        "时长", "帧率", "修改时间", "预计转换后 (MB)", "预计节省 (MB)",
        "分组", "相似度 (%)", "完整路径",
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self._icon_cache = {}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else RESULT_TABLE_COLUMN_COUNT

    def flags(self, index):
        # 自定义模型默认不带 ItemIsDragEnabled，会导致 Qt 不发起向外拖拽，
        # 这里显式补上，让结果表格能拖出行/多行到外部程序（如格式工坊）。
        return super().flags(index) | Qt.ItemFlag.ItemIsDragEnabled

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self.rows)):
            return None
        row = self.rows[index.row()]
        column = index.column()
        keys = (
            "name", "value1", "value2", "codec", "resolution", "duration",
            "fps", "modified", "value3", "savings", "group", "similarity", "path",
        )
        value = row.get(keys[column])

        if role == Qt.ItemDataRole.DisplayRole:
            if column == DURATION_COLUMN:
                return format_duration(value)
            if column == FPS_COLUMN and value is not None:
                return round(float(value), 2)
            if column in (
                METRIC_COLUMN, TARGET_SIZE_COLUMN, SAVINGS_COLUMN, SIMILARITY_COLUMN
            ) and value is None:
                return "-"
            return value if value not in ("", None) else "-"
        if role == Qt.ItemDataRole.DecorationRole and column == NAME_COLUMN:
            thumbnail = row.get("thumbnail")
            if thumbnail and os.path.isfile(thumbnail):
                icon = self._icon_cache.get(thumbnail)
                if icon is None:
                    icon = QIcon(thumbnail)
                    self._icon_cache[thumbnail] = icon
                return icon
        if role == Qt.ItemDataRole.UserRole:
            return row.get("path") if column == PATH_COLUMN else row
        if role == Qt.ItemDataRole.BackgroundRole and row.get("marked"):
            return MARKED_ROW_BACKGROUND
        if role == Qt.ItemDataRole.ToolTipRole:
            return (
                f"{row.get('name', '')}\n"
                f"编码：{row.get('codec') or '-'} / 音频 {row.get('audio_codec') or '-'}\n"
                f"分辨率：{row.get('resolution') or '-'}（{row.get('aspect_ratio') or '-'}）\n"
                f"时长：{format_duration(row.get('duration'))}　帧率：{row.get('fps') or '-'}\n"
                f"容器：{row.get('container') or '-'}　像素格式：{row.get('pixel_format') or '-'}\n"
                f"路径：{row.get('path') or ''}"
            )
        if role == Qt.ItemDataRole.TextAlignmentRole and column in (
            SIZE_COLUMN, METRIC_COLUMN, DURATION_COLUMN, FPS_COLUMN,
            TARGET_SIZE_COLUMN, SAVINGS_COLUMN, SIMILARITY_COLUMN,
        ):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == SORT_ROLE:
            if column == NAME_COLUMN:
                return str(row.get("name") or "").casefold()
            if column == PATH_COLUMN:
                return str(row.get("path") or "").casefold()
            return value if value is not None else float("-inf")
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self.headers):
                return self.headers[section]
        return super().headerData(section, orientation, role)

    def set_headers(self, headers):
        self.headers = list(headers)
        self.headerDataChanged.emit(
            Qt.Orientation.Horizontal,
            0,
            max(0, len(self.headers) - 1),
        )

    def append_rows(self, rows):
        normalized = normalize_result_rows(rows)
        if not normalized:
            return
        first = len(self.rows)
        self.beginInsertRows(QModelIndex(), first, first + len(normalized) - 1)
        self.rows.extend(normalized)
        self.endInsertRows()

    def clear(self):
        if not self.rows:
            return
        self.beginResetModel()
        self.rows.clear()
        self._icon_cache.clear()
        self.endResetModel()

    def remove_rows(self, source_rows):
        for row in sorted(set(source_rows), reverse=True):
            if not 0 <= row < len(self.rows):
                continue
            self.beginRemoveRows(QModelIndex(), row, row)
            del self.rows[row]
            self.endRemoveRows()

    def row_data(self, source_row):
        if 0 <= source_row < len(self.rows):
            return self.rows[source_row]
        return None

    def update_row(self, source_row, **changes):
        row = self.row_data(source_row)
        if row is None:
            return
        row.update(changes)
        self.dataChanged.emit(
            self.index(source_row, 0),
            self.index(source_row, RESULT_TABLE_COLUMN_COUNT - 1),
        )

    def set_marked(self, source_row, marked):
        row = self.row_data(source_row)
        if row is None:
            return
        row["marked"] = bool(marked)
        self.dataChanged.emit(
            self.index(source_row, 0),
            self.index(source_row, RESULT_TABLE_COLUMN_COUNT - 1),
            [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.UserRole],
        )

    def set_marked_batch(self, source_rows, marked):
        """批量设置标记：只发一次 dataChanged，避免大列表逐行重绘导致卡顿。"""
        if not source_rows:
            return
        valid_rows = [
            row for row in set(source_rows)
            if 0 <= row < len(self.rows)
        ]
        if not valid_rows:
            return
        for row in valid_rows:
            self.rows[row]["marked"] = bool(marked)
        self.dataChanged.emit(
            self.index(min(valid_rows), 0),
            self.index(max(valid_rows), RESULT_TABLE_COLUMN_COUNT - 1),
            [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.UserRole],
        )


class DragDropTableWidget(QTableView):
    """
    支持向外拖拽文件，同时也支持接收外部文件拖入的表格组件。
    """
    # 定义信号：当有文件拖入时触发，传递文件路径列表
    files_dropped = pyqtSignal(list)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.allowed_extensions = VIDEO_EXTENSIONS
        self.drag_alias_enabled = False
        self.alias_resolver = None
        self.setDragEnabled(True)
        # 【修改】改为支持 DragDrop (既能拖出也能拖入)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        # 【修改】显式允许接收 Drop
        self.setAcceptDrops(True)
        # 显示拖放指示器
        self.setDropIndicatorShown(True)

    def dragEnterEvent(self, event):
        """当拖拽进入组件区域时触发"""
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        """当在组件区域内移动时触发"""
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        """当释放鼠标进行放置时触发"""
        # 如果拖拽源是表格自己（比如内部行排序），则忽略
        if event.source() == self:
            event.ignore()
            return

        if event.mimeData().hasUrls():
            files = []
            for url in event.mimeData().urls():
                path = url.toLocalFile()
                # 简单的过滤：必须是文件且后缀名匹配
                if os.path.isfile(path) and path.lower().endswith(self.allowed_extensions):
                    files.append(path)

            if files:
                # 发送信号给主界面处理数据添加
                self.files_dropped.emit(files)
                event.accept()
        else:
            event.ignore()

    def set_allowed_extensions(self, extensions):
        self.allowed_extensions = tuple(ext.lower() for ext in extensions) if extensions else VIDEO_EXTENSIONS

    def startDrag(self, supportedActions):
        """向外拖拽选中的视频文件；若拖拽行未选中则直接拖该行。"""
        selection_model = self.selectionModel()
        if selection_model is None:
            return

        mime_data = QMimeData()
        urls = []
        paths = set()
        model = self.model()
        selected_rows = selection_model.selectedRows()
        if not selected_rows:
            current = self.currentIndex()
            if not current.isValid():
                return
            selected_rows = [current]

        for selected_index in selected_rows:
            path_index = model.index(selected_index.row(), PATH_COLUMN)
            path = model.data(path_index, Qt.ItemDataRole.UserRole)
            if path:
                paths.add(path)

        for path in paths:
            if not os.path.exists(path):
                continue
            target = path
            if self.drag_alias_enabled and self.alias_resolver is not None:
                target = self.alias_resolver(path)
                if not target:
                    continue
            urls.append(QUrl.fromLocalFile(target))

        if not urls:
            return

        mime_data.setUrls(urls)
        drag = QDrag(self)
        drag.setMimeData(mime_data)
        drag.exec(Qt.DropAction.CopyAction)


class Worker(QObject):
    # 定义信号，用于线程与主线程之间的通信
    progress_update = pyqtSignal(str)  # 更新进度的信号
    row_found = pyqtSignal(dict)  # 找到符合条件的文件时的信号
    failure_found = pyqtSignal(str)
    summary_ready = pyqtSignal(dict)
    finished = pyqtSignal(str)  # 任务完成时的信号

    def __init__(self):
        super().__init__()
        self._is_running = False
        self._cancel_event = threading.Event()
        self._process_lock = threading.Lock()
        self._active_processes = set()

    @pyqtSlot(str, int, int, str, str, str, dict)
    def start_new_task(
        self,
        folder_path,
        metric_threshold,
        size_threshold_mb,
        scan_mode,
        flac_mode,
        filter_mode,
        advanced_filters,
    ):
        """开始新的扫描任务"""
        self._run_task(
            folder_path=folder_path,
            explicit_paths=None,
            metric_threshold=metric_threshold,
            size_threshold_mb=size_threshold_mb,
            scan_mode=scan_mode,
            flac_mode=flac_mode,
            filter_mode=filter_mode,
            advanced_filters=advanced_filters,
        )

    @pyqtSlot(list, int, int, str, str, str, dict)
    def start_file_task(
        self,
        file_paths,
        metric_threshold,
        size_threshold_mb,
        scan_mode,
        flac_mode,
        filter_mode,
        advanced_filters,
    ):
        """拖放文件也进入同一后台分析流水线。"""
        self._run_task(
            folder_path="",
            explicit_paths=file_paths,
            metric_threshold=metric_threshold,
            size_threshold_mb=size_threshold_mb,
            scan_mode=scan_mode,
            flac_mode=flac_mode,
            filter_mode=filter_mode,
            advanced_filters=advanced_filters,
        )

    def _run_task(
        self,
        folder_path,
        explicit_paths,
        metric_threshold,
        size_threshold_mb,
        scan_mode,
        flac_mode,
        filter_mode,
        advanced_filters,
    ):
        if self._is_running:
            self.finished.emit("已有分析任务正在运行。")
            return
        self._is_running = True
        self._cancel_event.clear()

        if scan_mode == MODE_VIDEO:
            # 普通视频模式只按码率筛选；4000 Kbps 是界面默认值，允许用户调整阈值。
            size_threshold_mb = 0
            filter_mode = FILTER_METRIC_ONLY
            advanced_filters = {}

        flac_mode = (
            flac_mode
            if flac_mode in (FLAC_MODE_FAST, FLAC_MODE_SAMPLE, FLAC_MODE_EXACT)
            else FLAC_MODE_EXACT
        )
        filter_mode = filter_mode if filter_mode in FILTER_MODES else FILTER_AND
        ffprobe_path = self._find_binary_path("ffprobe.exe", "ffprobe")
        ffmpeg_path = self._find_binary_path("ffmpeg.exe", "ffmpeg")
        if scan_mode in VIDEO_MODES and scan_mode != MODE_DUPLICATE_QUICK and not ffprobe_path:
            self.finished.emit("错误: 未找到 ffprobe，无法分析视频信息。")
            self._is_running = False
            return
        if scan_mode == MODE_SIMILAR_VIDEO and not ffmpeg_path:
            self.finished.emit("错误: 未找到 ffmpeg，无法抽取画面指纹。")
            self._is_running = False
            return
        if scan_mode == MODE_AUDIO_FLAC and flac_mode != FLAC_MODE_FAST and not ffmpeg_path:
            self.finished.emit("错误: 未找到 ffmpeg，无法分析 FLAC 压缩率。")
            self._is_running = False
            return

        progress = ProgressThrottler(self.progress_update.emit)
        progress.emit("开始扫描文件...", force=True)
        cache = None
        executor = None
        matched_count = 0
        analyzed_count = 0
        discovered_count = 0
        cache_hits = 0
        failure_count = 0
        inventory = []
        grouped_items = []
        started_at = time.monotonic()
        started_wall_time = datetime.now().isoformat(timespec="seconds")

        try:
            cache = AnalysisCache()
            worker_count = self._worker_count(scan_mode, flac_mode, filter_mode)
            executor = ThreadPoolExecutor(
                max_workers=worker_count,
                thread_name_prefix="feature-b-analyze",
            )
            pending = set()
            max_pending = max(worker_count * 3, 4)
            if explicit_paths is None:
                candidates = self._iter_candidates(
                    folder_path,
                    target_extensions_for_mode(scan_mode),
                    size_threshold_mb,
                    scan_mode,
                    flac_mode,
                    filter_mode,
                    progress,
                )
            else:
                candidates = self._iter_explicit_candidates(
                    explicit_paths,
                    target_extensions_for_mode(scan_mode),
                    progress,
                )

            def consume_completed(block):
                nonlocal matched_count, analyzed_count, cache_hits, failure_count
                if not pending:
                    return
                done, _ = wait(
                    pending,
                    timeout=None if block else 0,
                    return_when=FIRST_COMPLETED,
                )
                for future in done:
                    pending.discard(future)
                    analyzed_count += 1
                    try:
                        result = future.result()
                    except Exception as exc:
                        failure_count += 1
                        logger.exception("媒体分析任务异常")
                        self.failure_found.emit(str(exc))
                        progress.emit(f"分析失败 {failure_count} 项：{exc}", force=True)
                        continue
                    if result.get("cache_hit"):
                        cache_hits += 1
                    if result.get("error"):
                        failure_count += 1
                        self.failure_found.emit(result["error"])
                    row = result.get("row")
                    if result.get("group_item") is not None:
                        grouped_items.append(result["group_item"])
                    elif row is not None:
                        self.row_found.emit(row)
                        matched_count += 1
                elapsed = max(0.001, time.monotonic() - started_at)
                speed = analyzed_count / elapsed
                progress.emit(
                    f"已发现 {discovered_count}，已分析 {analyzed_count}，"
                    f"符合 {matched_count}，缓存 {cache_hits}，失败 {failure_count}，"
                    f"{speed:.1f} 项/秒"
                )

            if scan_mode in (MODE_DUPLICATE_QUICK, MODE_DUPLICATE_CONTENT):
                candidates = list(candidates)
                size_counts = Counter(candidate["size_bytes"] for candidate in candidates)
                for candidate in candidates:
                    if size_counts[candidate["size_bytes"]] < 2:
                        candidate["skip_analysis"] = True

            for candidate in candidates:
                if self._cancel_event.is_set():
                    break
                discovered_count += 1
                inventory.append({
                    "path": os.path.normpath(candidate["path"]),
                    "size": int(candidate["size_bytes"]),
                    "mtime": int(candidate["mtime"]),
                })
                if candidate.get("skip_analysis"):
                    continue
                future = executor.submit(
                    self._analyze_candidate,
                    candidate,
                    metric_threshold,
                    size_threshold_mb,
                    scan_mode,
                    flac_mode,
                    filter_mode,
                    ffprobe_path,
                    ffmpeg_path,
                    cache,
                    progress,
                    advanced_filters,
                )
                pending.add(future)
                while len(pending) >= max_pending and not self._cancel_event.is_set():
                    consume_completed(block=True)

            while pending and not self._cancel_event.is_set():
                consume_completed(block=True)
            if self._cancel_event.is_set():
                for future in pending:
                    future.cancel()
            elif scan_mode in (MODE_DUPLICATE_QUICK, MODE_DUPLICATE_CONTENT):
                rows = group_exact_duplicates(grouped_items, scan_mode)
                for row in rows:
                    if self._cancel_event.is_set():
                        break
                    row["thumbnail"] = self._ensure_thumbnail(
                        ffmpeg_path, row, progress
                    ) if ffmpeg_path else ""
                    self.row_found.emit(row)
                matched_count = len(rows)
            elif scan_mode == MODE_SIMILAR_VIDEO:
                rows = group_similar_videos(
                    grouped_items,
                    threshold=float((advanced_filters or {}).get("similarity_threshold") or 88),
                )
                for row in rows:
                    if self._cancel_event.is_set():
                        break
                    row["thumbnail"] = self._ensure_thumbnail(ffmpeg_path, row, progress)
                    self.row_found.emit(row)
                matched_count = len(rows)

            cache.prune()
            self.summary_ready.emit({
                "folder_path": os.path.normpath(folder_path) if folder_path else "",
                "mode": scan_mode,
                "started_at": started_wall_time,
                "duration_seconds": round(time.monotonic() - started_at, 2),
                "discovered_count": discovered_count,
                "analyzed_count": analyzed_count,
                "matched_count": matched_count,
                "cache_hits": cache_hits,
                "failure_count": failure_count,
                "inventory": inventory,
            })
            if self._cancel_event.is_set():
                self.finished.emit(
                    f"任务已停止。发现 {discovered_count}，完成 {analyzed_count}，"
                    f"符合 {matched_count}，失败 {failure_count}。"
                )
            else:
                self.finished.emit(
                    f"扫描完成！发现 {discovered_count}，分析 {analyzed_count}，"
                    f"符合 {matched_count}，缓存命中 {cache_hits}，失败 {failure_count}。"
                )
        except Exception as exc:
            logger.exception("视频筛选任务失败")
            self.finished.emit(f"扫描失败: {exc}")
        finally:
            self._cancel_event.set()
            self._terminate_active_processes()
            if executor is not None:
                executor.shutdown(wait=True, cancel_futures=True)
            if cache is not None:
                cache.close()
            self._is_running = False

    def _worker_count(self, scan_mode, flac_mode, filter_mode):
        if scan_mode in VIDEO_MODES or scan_mode == MODE_FLAC_FILTER:
            return DEFAULT_VIDEO_WORKERS
        if flac_mode == FLAC_MODE_EXACT:
            return DEFAULT_FLAC_EXACT_WORKERS
        if flac_mode == FLAC_MODE_SAMPLE:
            return DEFAULT_FLAC_SAMPLE_WORKERS
        return 1

    def _iter_candidates(
        self,
        folder_path,
        target_extensions,
        size_threshold_mb,
        scan_mode,
        flac_mode,
        filter_mode,
        progress,
    ):
        checked_count = 0
        for dirpath, dirnames, filenames in os.walk(folder_path):
            dirnames[:] = [d for d in dirnames if d.lower() != ALIAS_DIR_NAME]
            if self._cancel_event.is_set():
                break
            for filename in filenames:
                if self._cancel_event.is_set():
                    break
                checked_count += 1
                if not filename.lower().endswith(target_extensions):
                    continue
                full_path = os.path.join(dirpath, filename)
                try:
                    stat = os.stat(full_path)
                    file_size_mb = round(stat.st_size / (1024 * 1024), 2)
                    can_prefilter_size = (
                        scan_mode == MODE_AUDIO_FLAC
                        or (
                            scan_mode in (MODE_VIDEO, MODE_FLAC_FILTER)
                            and filter_mode in (FILTER_AND, FILTER_SIZE_ONLY)
                        )
                    )
                    candidate = {
                        "name": filename,
                        "path": full_path,
                        "size_bytes": stat.st_size,
                        "size_mb": file_size_mb,
                        "mtime": stat.st_mtime_ns,
                    }
                    if can_prefilter_size and file_size_mb <= size_threshold_mb:
                        candidate["skip_analysis"] = True
                    yield candidate
                    progress.emit(f"正在扫描：已检查 {checked_count} 个文件")
                except OSError:
                    progress.emit(f"警告: 无法获取 '{filename}' 的文件大小，已跳过。", force=True)

    def _iter_explicit_candidates(self, file_paths, target_extensions, progress):
        for raw_path in file_paths or []:
            if self._cancel_event.is_set():
                return
            full_path = os.path.abspath(os.path.normpath(raw_path))
            if not full_path.lower().endswith(target_extensions):
                continue
            try:
                stat = os.stat(full_path)
            except OSError:
                progress.emit(f"警告: 无法读取 '{os.path.basename(full_path)}'。", force=True)
                continue
            yield {
                "name": os.path.basename(full_path),
                "path": full_path,
                "size_bytes": stat.st_size,
                "size_mb": round(stat.st_size / (1024 * 1024), 2),
                "mtime": stat.st_mtime_ns,
                "force_include": True,
            }

    def _analyze_candidate(
        self,
        candidate,
        metric_threshold,
        size_threshold_mb,
        scan_mode,
        flac_mode,
        filter_mode,
        ffprobe_path,
        ffmpeg_path,
        cache,
        progress,
        advanced_filters=None,
    ):
        if self._cancel_event.is_set():
            return {"row": None, "cache_hit": False, "error": None}

        if scan_mode == MODE_AUDIO_FLAC:
            analysis_mode = flac_mode
        elif scan_mode == MODE_DUPLICATE_QUICK:
            analysis_mode = QUICK_DUPLICATE_ANALYSIS_MODE
        elif scan_mode == MODE_DUPLICATE_CONTENT:
            analysis_mode = CONTENT_DUPLICATE_ANALYSIS_MODE
        elif scan_mode == MODE_SIMILAR_VIDEO:
            analysis_mode = SIMILAR_VIDEO_ANALYSIS_MODE
        else:
            analysis_mode = VIDEO_ANALYSIS_MODE
        cache_key = build_analysis_cache_key(
            candidate["path"],
            candidate["size_bytes"],
            candidate["mtime"],
            scan_mode,
            analysis_mode,
        )
        cache_hit = False
        analysis = None
        analysis = cache.get(cache_key)
        cache_hit = analysis is not None

        try:
            if analysis is None:
                if scan_mode == MODE_DUPLICATE_QUICK:
                    analysis = {
                        "quick_hash": calculate_quick_hash(candidate["path"]),
                    }
                elif scan_mode in (
                    MODE_VIDEO, MODE_FLAC_FILTER,
                    MODE_DUPLICATE_CONTENT, MODE_SIMILAR_VIDEO,
                ):
                    analysis = self._analyze_video_bitrate(
                        ffprobe_path,
                        candidate["path"],
                        progress,
                    )
                    if analysis is not None and scan_mode == MODE_DUPLICATE_CONTENT:
                        analysis["full_hash"] = calculate_full_hash(
                            candidate["path"],
                            cancel_event=self._cancel_event,
                        )
                    elif analysis is not None and scan_mode == MODE_SIMILAR_VIDEO:
                        analysis["frame_hashes"] = self._extract_frame_hashes(
                            ffmpeg_path,
                            candidate["path"],
                            analysis.get("duration"),
                            progress,
                        )
                else:
                    analysis = self._analyze_audio_flac(
                        ffmpeg_path,
                        candidate["path"],
                        candidate["size_bytes"],
                        flac_mode,
                        progress,
                    )
                if analysis is None:
                    if self._cancel_event.is_set():
                        return {"row": None, "cache_hit": cache_hit, "error": None}
                    return {
                        "row": None,
                        "cache_hit": cache_hit,
                        "error": (
                            f"{candidate['name']}: 媒体信息缺失或 ffprobe 未返回有效码率\n"
                            f"路径：{candidate['path']}"
                        ),
                    }
                cache.set(cache_key, analysis)

            row = self._row_from_analysis(
                candidate,
                scan_mode,
                flac_mode,
                metric_threshold,
                size_threshold_mb,
                filter_mode,
                analysis,
                advanced_filters,
                force_include=bool(candidate.get("force_include")),
            )
            if scan_mode in (
                MODE_DUPLICATE_QUICK, MODE_DUPLICATE_CONTENT, MODE_SIMILAR_VIDEO
            ):
                group_item = {
                    "row": row,
                    "analysis": analysis,
                    "size_bytes": candidate["size_bytes"],
                    "quick_hash": analysis.get("quick_hash"),
                    "full_hash": analysis.get("full_hash"),
                    "frame_hashes": analysis.get("frame_hashes"),
                }
                return {
                    "row": None,
                    "group_item": group_item,
                    "cache_hit": cache_hit,
                    "error": None,
                }
            # Quick video mode intentionally skips ffmpeg thumbnail extraction;
            # metadata-only probing keeps large-folder scans responsive.
            return {"row": row, "cache_hit": cache_hit, "error": None}
        except MediaAnalysisError as exc:
            logger.warning("媒体分析失败: %s", candidate["path"], exc_info=True)
            return {
                "row": None,
                "cache_hit": cache_hit,
                "error": f"{candidate['name']}: {exc}\n路径：{candidate['path']}",
            }
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            logger.warning("分析文件失败: %s", candidate["path"], exc_info=True)
            return {
                "row": None,
                "cache_hit": cache_hit,
                "error": f"{candidate['name']}: {exc}\n路径：{candidate['path']}",
            }

    def _process_options(self):
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        return creation_flags, os.name != "nt"

    def _register_process(self, process):
        with self._process_lock:
            self._active_processes.add(process)
        if self._cancel_event.is_set():
            self._terminate_process(process)

    def _unregister_process(self, process):
        with self._process_lock:
            self._active_processes.discard(process)

    @staticmethod
    def _terminate_process(process):
        try:
            if process.poll() is None:
                process.kill()
        except OSError:
            logger.debug("外部媒体进程已结束")

    def _terminate_active_processes(self):
        with self._process_lock:
            processes = list(self._active_processes)
        for process in processes:
            self._terminate_process(process)

    def _analyze_video_bitrate(self, ffprobe_path, full_path, progress):
        if not ffprobe_path:
            raise MediaAnalysisError("未找到 ffprobe 可执行文件")
        if not os.path.isfile(full_path):
            raise MediaAnalysisError("文件不存在或已被移动")
        try:
            file_size = os.path.getsize(full_path)
        except OSError as exc:
            raise MediaAnalysisError(f"无法读取文件属性：{exc}") from exc
        if file_size <= 0:
            raise MediaAnalysisError("文件大小为 0，可能是不完整文件")

        command = build_ffprobe_bitrate_command(ffprobe_path, full_path)
        creation_flags, close_fds_val = self._process_options()
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=creation_flags,
                close_fds=close_fds_val,
            )
        except OSError as exc:
            raise MediaAnalysisError(f"无法启动 ffprobe：{exc}") from exc

        self._register_process(process)
        try:
            try:
                stdout_bytes, stderr_bytes = process.communicate(
                    timeout=FFPROBE_TIMEOUT_SECONDS
                )
            except subprocess.TimeoutExpired as exc:
                self._terminate_process(process)
                stdout_bytes, stderr_bytes = process.communicate()
                raise MediaAnalysisError(
                    f"ffprobe 超时（超过 {FFPROBE_TIMEOUT_SECONDS} 秒）"
                ) from exc
        finally:
            self._unregister_process(process)
        if self._cancel_event.is_set():
            return None
        if process.returncode != 0:
            error_message = _summarize_tool_error(stderr_bytes)
            detail = f"ffprobe 退出码 {process.returncode}"
            if error_message:
                detail += f"：{error_message}"
            progress.emit(
                f"警告: 分析 '{os.path.basename(full_path)}' 失败。{detail}",
                force=True,
            )
            raise MediaAnalysisError(detail)

        stdout_text = stdout_bytes.decode('utf-8', errors='replace')
        analysis = parse_ffprobe_metadata(stdout_text, fallback_size_bytes=file_size)
        if analysis is None:
            error_message = _summarize_tool_error(stderr_bytes)
            detail = "ffprobe 输出无法解析或缺少有效码率"
            if error_message:
                detail += f"：{error_message}"
            else:
                output_hint = _summarize_tool_error(stdout_text)
                if output_hint:
                    detail += f"（输出片段：{output_hint}）"
            progress.emit(
                f"警告: 解析 '{os.path.basename(full_path)}' 的码率失败。{detail}",
                force=True,
            )
            raise MediaAnalysisError(detail)
        return analysis

    def _extract_frame_hashes(self, ffmpeg_path, full_path, duration, progress):
        duration = float(duration or 0)
        if duration <= 0:
            return None
        hashes = []
        expected_pixels = SIMILAR_FRAME_SIDE * SIMILAR_FRAME_SIDE
        expected_bytes = expected_pixels * 3
        for position in SIMILAR_SAMPLE_POSITIONS:
            if self._cancel_event.is_set():
                return None
            timestamp = max(0.0, min(duration - 0.1, duration * position))
            command = [
                ffmpeg_path,
                "-v", "error",
                "-ss", f"{timestamp:.3f}",
                "-i", full_path,
                "-frames:v", "1",
                "-vf", f"scale={SIMILAR_FRAME_SIDE}:{SIMILAR_FRAME_SIDE},format=rgb24",
                "-f", "rawvideo",
                "-",
            ]
            creation_flags, close_fds_val = self._process_options()
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=creation_flags,
                close_fds=close_fds_val,
            )
            self._register_process(process)
            try:
                output, error = process.communicate()
            finally:
                self._unregister_process(process)
            if process.returncode != 0 or len(output) < expected_bytes:
                detail = error.decode("utf-8", errors="ignore").strip()
                progress.emit(
                    f"警告: 无法为 '{os.path.basename(full_path)}' 抽取画面指纹。{detail}",
                    force=True,
                )
                return None
            frame = output[:expected_bytes]
            red = frame[0::3]
            green = frame[1::3]
            blue = frame[2::3]
            grayscale = [
                (int(red[index]) * 299 + int(green[index]) * 587 + int(blue[index]) * 114) // 1000
                for index in range(expected_pixels)
            ]
            average = sum(grayscale) / len(grayscale)
            bits = 0
            for value in grayscale:
                bits = (bits << 1) | int(value >= average)
            average_rgb = (
                round(sum(red) / len(red)),
                round(sum(green) / len(green)),
                round(sum(blue) / len(blue)),
            )
            hashes.append(
                f"{bits:064x}:{average_rgb[0]:02x}{average_rgb[1]:02x}{average_rgb[2]:02x}"
            )
        return hashes

    def _ensure_thumbnail(self, ffmpeg_path, row, progress):
        if not ffmpeg_path or self._cancel_event.is_set():
            return ""
        full_path = row.get("path") or ""
        if not full_path or not os.path.isfile(full_path):
            return ""
        identity = "|".join([
            os.path.normcase(os.path.abspath(full_path)),
            str(row.get("value1") or ""),
            str(row.get("mtime") or ""),
        ])
        filename = hashlib.sha1(identity.encode("utf-8", errors="ignore")).hexdigest() + ".jpg"
        os.makedirs(FEATURE_B_THUMBNAIL_DIR, exist_ok=True)
        thumbnail_path = os.path.join(FEATURE_B_THUMBNAIL_DIR, filename)
        if os.path.isfile(thumbnail_path):
            return thumbnail_path
        fd, temp_path = tempfile.mkstemp(
            prefix=".thumb-",
            suffix=".jpg",
            dir=FEATURE_B_THUMBNAIL_DIR,
        )
        os.close(fd)
        try:
            timestamp = max(0.0, min(float(row.get("duration") or 1) * 0.1, 30.0))
            command = [
                ffmpeg_path,
                "-v", "error",
                "-y",
                "-ss", f"{timestamp:.3f}",
                "-i", full_path,
                "-frames:v", "1",
                "-vf", "scale=320:-2",
                "-q:v", "4",
                temp_path,
            ]
            creation_flags, close_fds_val = self._process_options()
            process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=creation_flags,
                close_fds=close_fds_val,
            )
            self._register_process(process)
            try:
                _, error = process.communicate()
            finally:
                self._unregister_process(process)
            if process.returncode == 0 and os.path.getsize(temp_path) > 0:
                os.replace(temp_path, thumbnail_path)
                return thumbnail_path
            detail = error.decode("utf-8", errors="ignore").strip()
            logger.debug("缩略图生成失败 %s: %s", full_path, detail)
            return ""
        except OSError:
            logger.debug("缩略图生成失败: %s", full_path, exc_info=True)
            return ""
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    logger.debug("缩略图临时文件清理失败: %s", temp_path, exc_info=True)

    def _analyze_audio_flac(self, ffmpeg_path, full_path, file_size_bytes, flac_mode, progress):
        if flac_mode == FLAC_MODE_FAST:
            return {"value2": None, "value3": None}
        sample_seconds = FLAC_SAMPLE_SECONDS if flac_mode == FLAC_MODE_SAMPLE else None
        flac_size_bytes = self._estimate_flac_size_bytes(
            ffmpeg_path,
            full_path,
            sample_seconds=sample_seconds,
        )
        if flac_size_bytes is None or file_size_bytes <= 0:
            return None
        denominator_bytes = file_size_bytes
        if flac_mode == FLAC_MODE_SAMPLE:
            denominator_bytes = self._estimate_wav_sample_input_bytes(full_path, file_size_bytes, FLAC_SAMPLE_SECONDS)
        if denominator_bytes <= 0:
            return None
        compress_ratio = (flac_size_bytes / denominator_bytes) * 100.0
        if flac_mode == FLAC_MODE_SAMPLE:
            target_size_mb = round((file_size_bytes * (compress_ratio / 100.0)) / (1024 * 1024), 2)
        else:
            target_size_mb = round(flac_size_bytes / (1024 * 1024), 2)
        return {"value2": round(compress_ratio, 2), "value3": target_size_mb}

    def _estimate_wav_sample_input_bytes(self, full_path, file_size_bytes, sample_seconds):
        try:
            with wave.open(full_path, "rb") as wf:
                bytes_per_second = wf.getframerate() * wf.getnchannels() * wf.getsampwidth()
                sample_bytes = int(bytes_per_second * sample_seconds)
                data_bytes = wf.getnframes() * wf.getnchannels() * wf.getsampwidth()
                if data_bytes <= 0:
                    return min(file_size_bytes, sample_bytes)
                header_bytes = max(0, file_size_bytes - data_bytes)
                return min(file_size_bytes, header_bytes + sample_bytes)
        except (wave.Error, OSError, EOFError):
            return min(file_size_bytes, max(1, file_size_bytes))

    def _row_from_analysis(
        self,
        candidate,
        scan_mode,
        flac_mode,
        metric_threshold,
        size_threshold,
        filter_mode,
        analysis,
        advanced_filters=None,
        force_include=False,
    ):
        filename = candidate["name"]
        full_path = candidate["path"]
        file_size_mb = candidate["size_mb"]
        advanced_filters = advanced_filters if isinstance(advanced_filters, dict) else {}
        if scan_mode == MODE_VIDEO:
            # 普通视频模式只保留码率严格大于阈值的文件，忽略旧版扩展条件。
            if not matches_video_filters(
                file_size_mb,
                analysis.get("value2"),
                0,
                metric_threshold,
                FILTER_METRIC_ONLY,
            ):
                return None
        elif scan_mode == MODE_FLAC_FILTER:
            if not force_include and not matches_video_filters(
                file_size_mb,
                analysis.get("value2"),
                size_threshold,
                metric_threshold,
                filter_mode,
            ):
                return None
            if not force_include and not matches_extended_video_filters(
                analysis,
                advanced_filters,
                modified_timestamp=candidate.get("mtime", 0) / 1_000_000_000,
            ):
                return None
        elif scan_mode == MODE_AUDIO_FLAC and flac_mode != FLAC_MODE_FAST:
            if analysis.get("value2") is None or analysis["value2"] > metric_threshold:
                return None
        target_size = analysis.get("value3")
        savings = None
        if scan_mode == MODE_FLAC_FILTER:
            target_size, savings = estimate_video_target(
                file_size_mb,
                analysis.get("duration"),
                analysis.get("value2"),
                advanced_filters.get("target_bitrate"),
            )
        elif target_size is not None:
            savings = round(max(0.0, file_size_mb - float(target_size)), 2)
        modified = ""
        mtime_ns = int(candidate.get("mtime") or 0)
        if mtime_ns:
            try:
                modified = datetime.fromtimestamp(mtime_ns / 1_000_000_000).strftime("%Y-%m-%d %H:%M")
            except (OSError, OverflowError, ValueError):
                modified = ""
        width = int(analysis.get("width") or 0)
        height = int(analysis.get("height") or 0)
        return {
            'name': filename,
            'value1': file_size_mb,
            'value2': analysis.get("value2"),
            'value3': target_size,
            'savings': savings,
            'duration': analysis.get("duration"),
            'fps': analysis.get("fps"),
            'codec': analysis.get("codec", ""),
            'audio_codec': analysis.get("audio_codec", ""),
            'container': analysis.get("container", ""),
            'pixel_format': analysis.get("pixel_format", ""),
            'width': width,
            'height': height,
            'resolution': resolution_label(width, height),
            'aspect_ratio': aspect_ratio_label(width, height),
            'modified': modified,
            'mtime': mtime_ns,
            'group': "",
            'similarity': None,
            'thumbnail': "",
            'path': full_path,
        }

    def _find_binary_path(self, local_name, command_name):
        binary_path = shutil.which(command_name)
        if binary_path:
            return binary_path
        possible_paths = [
            os.path.join(os.getcwd(), local_name),
            os.path.join(os.getcwd(), 'bin', local_name),
        ]
        for p in possible_paths:
            if os.path.exists(p):
                return p
        return None

    def _estimate_flac_size_bytes(self, ffmpeg_path, full_path, sample_seconds=None):
        command = build_ffmpeg_flac_command(ffmpeg_path, full_path, sample_seconds=sample_seconds)
        creation_flags, close_fds_val = self._process_options()
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creation_flags,
            close_fds=close_fds_val
        )
        self._register_process(process)
        total_size = 0
        try:
            while True:
                if self._cancel_event.is_set():
                    self._terminate_process(process)
                    return None
                chunk = process.stdout.read(256 * 1024)
                if not chunk:
                    break
                total_size += len(chunk)
            _, stderr_bytes = process.communicate()
            if process.returncode != 0:
                error_message = stderr_bytes.decode('utf-8', errors='ignore').strip()
                if error_message:
                    self.progress_update.emit(f"警告: FLAC 分析失败。{error_message}")
                return None
            return total_size
        finally:
            self._terminate_process(process)
            self._unregister_process(process)

    def stop_task(self):
        """停止当前任务"""
        self._cancel_event.set()
        self._terminate_active_processes()


class FeatureBWidget(QWidget):
    feature_name = "视频筛选器"  # 功能名称
    trigger_scan = pyqtSignal(str, int, int, str, str, str, dict)
    trigger_files_analysis = pyqtSignal(list, int, int, str, str, str, dict)
    ff_outputs_probed = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self._result_paths = set()
        self._pending_videos = deque()
        self._loading_last_results = False
        self._task_active = False
        self._cleanup_started = False
        self._scan_failures = []
        self._scan_history = load_scan_history()
        self._pending_scan_summary = None
        self._last_comparison = None
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(False)
        self._flush_timer.setInterval(80)
        self._flush_timer.timeout.connect(self._flush_pending_videos)
        self._ff_probe_running = False
        self._ff_backfill_root = ""
        self._ff_watch_timer = QTimer(self)
        self._ff_watch_timer.setInterval(FF_OUTPUT_WATCH_INTERVAL_MS)
        self._ff_watch_timer.timeout.connect(self._poll_formatfactory_outputs)
        self.ff_outputs_probed.connect(self._on_ff_outputs_probed)
        self._ff_watch_timer.start()
        self._setup_ui()  # 初始化用户界面
        self.setup_worker_thread()  # 设置后台线程
        self._load_last_results()

    def hideEvent(self, event):
        """模块切换不再中断扫描。"""
        super().hideEvent(event)

    def cleanup(self):
        """关闭模块时请求停止；线程退出由 Qt finished 信号异步完成。"""
        if self._cleanup_started:
            return
        self._cleanup_started = True
        self._flush_timer.stop()
        if hasattr(self, "worker"):
            self.worker.stop_task()
        if hasattr(self, "thread") and self.thread.isRunning():
            self.thread.requestInterruption()
            self.thread.quit()

    def setup_worker_thread(self):
        """创建、连接并启动一个可长期重用的后台线程和Worker。"""
        self.worker = Worker()
        self.thread = QThread()
        self.worker.moveToThread(self.thread)

        self.worker.progress_update.connect(self.update_status)
        self.worker.row_found.connect(self.add_video_to_table)
        self.worker.failure_found.connect(self._on_failure_found)
        self.worker.summary_ready.connect(self._on_scan_summary)
        self.worker.finished.connect(self.on_scan_finished)

        self.trigger_scan.connect(self.worker.start_new_task)
        self.trigger_files_analysis.connect(self.worker.start_file_task)

        # 【最终修正】
        # 线程的退出(quit)由主窗口(widget)的销毁(destroyed)信号触发。
        # 线程的删除(deleteLater)由它自己的完成(finished)信号触发。
        # 我们不再连接 worker.finished 到 worker.deleteLater，因为worker需要被重���。
        self.thread.finished.connect(self.thread.deleteLater)
        self.destroyed.connect(self.thread.quit)

        self.thread.start()

    def handle_dropped_files(self, file_paths):
        """将拖入文件交给后台分析流水线，避免阻塞界面。"""
        if self._task_active:
            QMessageBox.information(self, "任务进行中", "请先等待当前扫描结束，或点击停止。")
            return
        mode = self._current_mode()
        flac_mode = self._current_flac_mode()
        allowed = target_extensions_for_mode(mode)
        paths = []
        seen = set()
        existing = {os.path.normcase(path) for path in self._result_paths}
        for path in file_paths:
            normalized = os.path.abspath(os.path.normpath(path))
            dedupe_key = os.path.normcase(normalized)
            if (
                dedupe_key in seen
                or dedupe_key in existing
                or not os.path.isfile(normalized)
                or not normalized.lower().endswith(allowed)
            ):
                continue
            seen.add(dedupe_key)
            paths.append(normalized)
        if not paths:
            self.update_status("拖入文件均已存在或格式不匹配。")
            return

        if mode == MODE_VIDEO:
            metric_threshold = self.bitrate_spin.value()
            size_threshold = 0
            filter_mode = FILTER_METRIC_ONLY
            advanced_filters = {}
        else:
            metric_threshold = self.bitrate_spin.value()
            size_threshold = self.size_spin.value()
            filter_mode = self._current_filter_mode()
            advanced_filters = self._collect_advanced_filters()

        self._set_task_active(True)
        self.update_status(f"正在后台分析 {len(paths)} 个拖入文件...")
        self.trigger_files_analysis.emit(
            paths,
            metric_threshold,
            size_threshold,
            mode,
            flac_mode,
            filter_mode,
            advanced_filters,
        )

    def _setup_ui(self):
        """设置用户界面"""
        # 创建主布局
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(30, 30, 30, 30)
        main_layout.setSpacing(20)
        self.main_layout = main_layout

        # --- 标题 ---
        header_frame = QFrame()
        header_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
        """)
        header_layout = QVBoxLayout(header_frame)
        title_label = QLabel(self.feature_name)
        title_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #333; border: none;")
        header_layout.addWidget(title_label)
        self.desc_label = QLabel("扫描并筛选高码率或大文件的视频，支持直接拖拽导出或删除。")
        self.desc_label.setStyleSheet("color: #666; font-size: 13px; border: none;")
        header_layout.addWidget(self.desc_label)
        main_layout.addWidget(header_frame)

        # --- 配置卡片 ---
        config_frame = QFrame()
        config_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
            QLabel {
                font-weight: bold;
                color: #444; border: none;
            }
            QLineEdit, QSpinBox {
                padding: 8px;
                border: 1px solid #ddd;
                border-radius: 4px;
                background-color: #fafafa;
            }
            QLineEdit:focus, QSpinBox:focus {
                border: 1px solid #2196F3;
                background-color: #fff;
            }
            QPushButton {
                background-color: #f5f5f5;
                border: 1px solid #ccc;
                border-radius: 4px;
                padding: 6px 12px;
                color: #333;
            }
            QPushButton:hover {
                background-color: #e0e0e0;
            }
        """)
        self.config_frame = config_frame
        config_layout = QVBoxLayout(config_frame)
        config_layout.setContentsMargins(20, 20, 20, 20)
        config_layout.setSpacing(12)

        self.filter_toggle_button = QPushButton()
        self.filter_toggle_button.setCheckable(True)
        self.filter_toggle_button.setChecked(True)
        self.filter_toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.filter_toggle_button.setStyleSheet(
            """
            QPushButton {
                background: transparent;
                border: none;
                padding: 2px 0 8px 0;
                text-align: left;
                color: #334155;
                font-size: 14px;
                font-weight: bold;
            }
            QPushButton:hover { color: #1976D2; background: transparent; }
            """
        )
        self.filter_toggle_button.toggled.connect(self._set_filter_panel_expanded)
        config_layout.addWidget(self.filter_toggle_button)

        self.filter_panel = QWidget()
        self.filter_panel.setObjectName("VideoFilterPanel")
        self.filter_panel.setStyleSheet(
            "QWidget#VideoFilterPanel { background: transparent; border: none; }"
        )
        filter_panel_layout = QVBoxLayout(self.filter_panel)
        filter_panel_layout.setContentsMargins(0, 0, 0, 0)
        filter_panel_layout.setSpacing(15)

        folder_layout = QHBoxLayout()
        # 文件夹选择部分
        folder_layout.addWidget(QLabel("扫描文件夹:"))
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("请选择要扫描的视频文件夹")
        folder_layout.addWidget(self.folder_edit)
        browse_btn = QPushButton("浏览...")
        browse_btn.clicked.connect(self._select_folder)
        folder_layout.addWidget(browse_btn)
        filter_panel_layout.addLayout(folder_layout)

        mode_layout = QHBoxLayout()
        mode_layout.addWidget(QLabel("筛选模式:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("视频快速扫描（默认码率 > 4000 Kbps）", MODE_VIDEO)
        self.mode_combo.addItem("快速重复（大小 + 快速哈希）", MODE_DUPLICATE_QUICK)
        self.mode_combo.addItem("内容重复（完整文件校验）", MODE_DUPLICATE_CONTENT)
        self.mode_combo.addItem("相似视频（独立画面指纹模式）", MODE_SIMILAR_VIDEO)
        self.mode_combo.addItem("音频筛选（WAV 可压缩为 FLAC）", MODE_AUDIO_FLAC)
        self.mode_combo.addItem("FLAC筛选（高码率/大文件）", MODE_FLAC_FILTER)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_layout.addWidget(self.mode_combo)
        self.preset_label = QLabel("筛选预设:")
        mode_layout.addWidget(self.preset_label)
        self.preset_combo = QComboBox()
        for preset_key, preset in VIDEO_FILTER_PRESETS.items():
            self.preset_combo.addItem(preset["label"], preset_key)
        self.preset_combo.currentIndexChanged.connect(self._apply_filter_preset)
        mode_layout.addWidget(self.preset_combo)
        mode_layout.addStretch()
        filter_panel_layout.addLayout(mode_layout)

        filter_layout = QHBoxLayout()
        # 码率阈值
        self.metric_label = QLabel("码率阈值 (Kbps):")
        filter_layout.addWidget(self.metric_label)
        self.bitrate_spin = QSpinBox()
        self.bitrate_spin.setRange(0, 100000)
        self.bitrate_spin.setValue(VIDEO_QUICK_BITRATE_THRESHOLD)
        self.bitrate_spin.setSingleStep(1000)
        filter_layout.addWidget(self.bitrate_spin)

        self.filter_mode_label = QLabel("条件关系:")
        filter_layout.addWidget(self.filter_mode_label)
        self.filter_mode_combo = QComboBox()
        self.filter_mode_combo.addItem("大小且码率", FILTER_AND)
        self.filter_mode_combo.addItem("大小或码率", FILTER_OR)
        self.filter_mode_combo.addItem("只按大小", FILTER_SIZE_ONLY)
        self.filter_mode_combo.addItem("只按码率", FILTER_METRIC_ONLY)
        self.filter_mode_combo.currentIndexChanged.connect(self._on_filter_mode_changed)
        filter_layout.addWidget(self.filter_mode_combo)

        self.flac_mode_label = QLabel("FLAC分析:")
        filter_layout.addWidget(self.flac_mode_label)
        self.flac_mode_combo = QComboBox()
        self.flac_mode_combo.addItem("快速（只列出 WAV）", FLAC_MODE_FAST)
        self.flac_mode_combo.addItem("抽样估算（前30秒）", FLAC_MODE_SAMPLE)
        self.flac_mode_combo.addItem("精确（完整编码，较慢）", FLAC_MODE_EXACT)
        self.flac_mode_combo.setCurrentIndex(1)
        self.flac_mode_combo.currentIndexChanged.connect(self._on_flac_mode_changed)
        filter_layout.addWidget(self.flac_mode_combo)

        filter_layout.addSpacing(20)

        # 文件大小阈值
        self.size_label = QLabel("大小阈值 (MB):")
        filter_layout.addWidget(self.size_label)
        self.size_spin = QSpinBox()
        self.size_spin.setRange(0, 100000)
        self.size_spin.setValue(100)
        self.size_spin.setSingleStep(100)
        filter_layout.addWidget(self.size_spin)
        filter_layout.addStretch()
        filter_panel_layout.addLayout(filter_layout)

        self.advanced_filter_layout = QHBoxLayout()
        self.advanced_filter_layout.addWidget(QLabel("编码:"))
        self.codec_combo = QComboBox()
        for label, value in (
            ("全部", "all"), ("H.264", "h264"), ("H.265/HEVC", "hevc"),
            ("AV1", "av1"), ("VP9", "vp9"), ("MPEG-4", "mpeg4"),
        ):
            self.codec_combo.addItem(label, value)
        self.advanced_filter_layout.addWidget(self.codec_combo)

        self.advanced_filter_layout.addWidget(QLabel("最低分辨率:"))
        self.resolution_combo = QComboBox()
        for label, height in (
            ("全部", 0), ("720P", 720), ("1080P", 1080),
            ("1440P", 1440), ("4K", 2160),
        ):
            self.resolution_combo.addItem(label, height)
        self.advanced_filter_layout.addWidget(self.resolution_combo)

        self.advanced_filter_layout.addWidget(QLabel("画面比例:"))
        self.aspect_combo = QComboBox()
        for label, value in (
            ("全部", "all"), ("横屏", "landscape"), ("竖屏", "portrait"),
            ("方形", "square"), ("16:9", "16:9"), ("4:3", "4:3"),
        ):
            self.aspect_combo.addItem(label, value)
        self.advanced_filter_layout.addWidget(self.aspect_combo)

        self.advanced_filter_layout.addWidget(QLabel("最短时长(秒):"))
        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(0, 7 * 24 * 3600)
        self.duration_spin.setSingleStep(60)
        self.advanced_filter_layout.addWidget(self.duration_spin)

        self.advanced_filter_layout.addWidget(QLabel("最低帧率:"))
        self.fps_spin = QDoubleSpinBox()
        self.fps_spin.setRange(0, 240)
        self.fps_spin.setDecimals(2)
        self.fps_spin.setSingleStep(1)
        self.advanced_filter_layout.addWidget(self.fps_spin)
        self.advanced_filter_layout.addStretch()
        filter_panel_layout.addLayout(self.advanced_filter_layout)

        self.estimate_layout = QHBoxLayout()
        self.estimate_layout.addWidget(QLabel("最近修改(天):"))
        self.modified_days_spin = QSpinBox()
        self.modified_days_spin.setRange(0, 3650)
        self.modified_days_spin.setSpecialValueText("不限")
        self.estimate_layout.addWidget(self.modified_days_spin)

        self.target_bitrate_label = QLabel("预计目标码率:")
        self.estimate_layout.addWidget(self.target_bitrate_label)
        self.target_bitrate_spin = QSpinBox()
        self.target_bitrate_spin.setRange(500, 100000)
        self.target_bitrate_spin.setValue(6000)
        self.target_bitrate_spin.setSingleStep(500)
        self.target_bitrate_spin.setSuffix(" Kbps")
        self.target_bitrate_spin.valueChanged.connect(self._recalculate_estimates)
        self.estimate_layout.addWidget(self.target_bitrate_spin)

        self.similarity_label = QLabel("相似阈值:")
        self.estimate_layout.addWidget(self.similarity_label)
        self.similarity_spin = QSpinBox()
        self.similarity_spin.setRange(70, 100)
        self.similarity_spin.setValue(88)
        self.similarity_spin.setSuffix("%")
        self.estimate_layout.addWidget(self.similarity_spin)
        self.estimate_layout.addStretch()
        filter_panel_layout.addLayout(self.estimate_layout)
        config_layout.addWidget(self.filter_panel)
        self._set_filter_panel_expanded(True)

        main_layout.addWidget(config_frame)

        # --- 结果表格 ---
        table_frame = QFrame()
        self.table_frame = table_frame
        table_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
            QTableView {
                border: none;
                gridline-color: #f0f0f0;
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
        """)
        table_layout = QVBoxLayout(table_frame)
        table_layout.setContentsMargins(1, 1, 1, 1)

        self.result_table = DragDropTableWidget()
        self.result_model = ResultTableModel(self)
        self.result_proxy = QSortFilterProxyModel(self)
        self.result_proxy.setSourceModel(self.result_model)
        self.result_proxy.setSortRole(SORT_ROLE)
        self.result_proxy.setDynamicSortFilter(True)
        self.result_table.setModel(self.result_proxy)
        header = self.result_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(120)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.resizeSection(NAME_COLUMN, 240)
        header.resizeSection(SIZE_COLUMN, 120)
        header.resizeSection(METRIC_COLUMN, 140)
        header.resizeSection(CODEC_COLUMN, 90)
        header.resizeSection(RESOLUTION_COLUMN, 110)
        header.resizeSection(DURATION_COLUMN, 100)
        header.resizeSection(FPS_COLUMN, 80)
        header.resizeSection(MODIFIED_COLUMN, 140)
        header.resizeSection(TARGET_SIZE_COLUMN, 150)
        header.resizeSection(SAVINGS_COLUMN, 140)
        header.resizeSection(GROUP_COLUMN, 100)
        header.resizeSection(SIMILARITY_COLUMN, 110)
        header.resizeSection(PATH_COLUMN, 260)
        self.result_table.setIconSize(QSize(96, 54))
        self.result_table.setMinimumHeight(260)
        self.result_table.verticalHeader().setDefaultSectionSize(58)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setSortingEnabled(True)
        self.result_table.setAlternatingRowColors(False) # 自定义样式不需要这个默认的交替色
        self.result_table.setShowGrid(False) # 隐藏网格线更现代
        self.result_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.result_table.customContextMenuRequested.connect(self.show_context_menu)
        self.result_table.doubleClicked.connect(self.show_video_details)
        table_layout.addWidget(self.result_table)
        self.result_table.files_dropped.connect(self.handle_dropped_files) # 处理拖入
        self.result_table.selectionModel().selectionChanged.connect(
            lambda *_args: self.update_delete_button_state()
        )
        main_layout.addWidget(table_frame, 1)
        self._on_mode_changed(0)

        # --- 操作按钮栏 ---
        action_layout = QHBoxLayout()

        self.scan_button = QPushButton("开始扫描")
        self.scan_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_button.setStyleSheet("""
            QPushButton {
                background-color: #2196F3; 
                color: white; 
                border-radius: 20px; 
                font-size: 14px; 
                font-weight: bold; 
                padding: 10px 30px;
                border: none;
            }
            QPushButton:hover { background-color: #1976D2; }
            QPushButton:pressed { background-color: #0D47A1; }
        """)
        self.scan_button.clicked.connect(self.start_scan)
        action_layout.addWidget(self.scan_button)

        self.stop_button = QPushButton("停止")
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.setEnabled(False)
        self.stop_button.setStyleSheet("""
            QPushButton {
                background-color: #FF5252; 
                color: white; 
                border-radius: 20px; 
                font-size: 14px; 
                font-weight: bold; 
                padding: 10px 30px;
                border: none;
            }
            QPushButton:hover { background-color: #D32F2F; }
            QPushButton:disabled { background-color: #FFCDD2; color: #eee; }
        """)
        self.stop_button.clicked.connect(self.stop_scan)
        action_layout.addWidget(self.stop_button)

        self.failure_button = QPushButton("失败明细")
        self.failure_button.setEnabled(False)
        self.failure_button.setToolTip("查看本次扫描中无法读取或分析的文件")
        self.failure_button.clicked.connect(self.show_scan_failures)
        action_layout.addWidget(self.failure_button)

        insight_layout = QHBoxLayout()
        self.export_button = QPushButton("导出结果")
        self.export_button.setToolTip("将当前列表导出为 CSV 或 JSON，便于后续整理")
        self.export_button.clicked.connect(self.export_results)
        insight_layout.addWidget(self.export_button)

        self.statistics_button = QPushButton("空间统计")
        self.statistics_button.setToolTip("按编码、分辨率和文件大小查看空间占用及预计节省")
        self.statistics_button.clicked.connect(self.show_statistics)
        insight_layout.addWidget(self.statistics_button)

        self.history_button = QPushButton("扫描历史")
        self.history_button.setToolTip("查看历次扫描及目录变化")
        self.history_button.clicked.connect(self.show_scan_history)
        insight_layout.addWidget(self.history_button)

        self.comparison_button = QPushButton("前后对比")
        self.comparison_button.setEnabled(False)
        self.comparison_button.clicked.connect(self.show_last_comparison)
        insight_layout.addWidget(self.comparison_button)
        insight_layout.addStretch()
        action_layout.addSpacing(20)

        self.mark_selected_btn = QPushButton("标记选中项")
        self.mark_selected_btn.setToolTip("标记当前选中的视频/音频，标记会随上次结果保存")
        self.mark_selected_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mark_selected_btn.setStyleSheet("""
            QPushButton { background-color: #607D8B; color: white; border-radius: 20px; font-weight: bold; padding: 10px 18px; border: none; }
            QPushButton:hover { background-color: #455A64; }
        """)
        self.mark_selected_btn.clicked.connect(self.mark_selected_items)
        action_layout.addWidget(self.mark_selected_btn)

        self.select_marked_btn = QPushButton("选中已标记")
        self.select_marked_btn.setToolTip("选中所有已标记的视频/音频，方便批量删除")
        self.select_marked_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.select_marked_btn.setStyleSheet("""
            QPushButton { background-color: #7E57C2; color: white; border-radius: 20px; font-weight: bold; padding: 10px 18px; border: none; }
            QPushButton:hover { background-color: #5E35B1; }
        """)
        self.select_marked_btn.clicked.connect(self.select_marked_items)
        action_layout.addWidget(self.select_marked_btn)

        # 1. 选中特殊字符文件按钮
        self.select_special_btn = QPushButton("选中特殊符号")
        self.select_special_btn.setToolTip("选中文件名中包含Emoji或非常规字符的文件")
        self.select_special_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.select_special_btn.setStyleSheet("""
            QPushButton { background-color: #FF9800; color: white; border-radius: 20px; font-weight: bold; padding: 10px 20px; border: none; } 
            QPushButton:hover { background-color: #F57C00; }
        """)
        self.select_special_btn.clicked.connect(self.select_special_files)
        action_layout.addWidget(self.select_special_btn)

        # 2. 一键改名按钮
        self.rename_btn = QPushButton("一键改名")
        self.rename_btn.setToolTip("将选中文件重命名（仅保留中英文数字和常用符号）")
        self.rename_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rename_btn.setStyleSheet("""
            QPushButton { background-color: #4CAF50; color: white; border-radius: 20px; font-weight: bold; padding: 10px 20px; border: none; } 
            QPushButton:hover { background-color: #388E3C; }
        """)
        self.rename_btn.clicked.connect(self.rename_selected_files)
        action_layout.addWidget(self.rename_btn)

        self.drag_alias_checkbox = QCheckBox("拖拽为格式工厂别名")
        self.drag_alias_checkbox.setToolTip(
            "开启后，从结果表格往外拖文件时，先在源文件旁的 _ff_alias 目录里"
            "创建纯英文名的硬链接，再把别名拖给格式工厂；原文件不改名。"
        )
        self.drag_alias_checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        action_layout.addWidget(self.drag_alias_checkbox)
        self.result_table.alias_resolver = self._ensure_drag_alias_link
        saved_drag_alias = bool(StateManager()._state.get(FEATURE_B_DRAG_ALIAS_KEY, False))
        self.result_table.drag_alias_enabled = saved_drag_alias
        self.drag_alias_checkbox.setChecked(saved_drag_alias)
        self.drag_alias_checkbox.toggled.connect(self._on_drag_alias_toggled)
        action_layout.addStretch()

        self.delete_button = QPushButton("删除选中项")
        self.delete_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_button.setStyleSheet("""
            QPushButton {
                background-color: #fff; 
                color: #d32f2f; 
                border: 1px solid #d32f2f;
                border-radius: 20px; 
                font-size: 14px; 
                padding: 10px 20px;
            }
            QPushButton:hover { background-color: #ffebee; }
        """)
        self.delete_button.clicked.connect(self.delete_selected_videos)
        action_layout.addWidget(self.delete_button)

        main_layout.addLayout(action_layout)
        main_layout.addLayout(insight_layout)

        # --- 状态栏 ---
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(5)
        self.progress_bar.hide()
        main_layout.addWidget(self.progress_bar)
        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #777; margin-left: 5px;")
        main_layout.addWidget(self.status_label)

    def _set_filter_panel_expanded(self, expanded):
        expanded = bool(expanded)
        self.filter_panel.setVisible(expanded)
        self.filter_toggle_button.setChecked(expanded)
        self.filter_toggle_button.setText(
            "筛选条件（点击收起）  ▲"
            if expanded
            else "筛选条件（点击展开）  ▼"
        )
        self.filter_toggle_button.setToolTip(
            "收起筛选条件，给结果列表留出更多空间"
            if expanded
            else "展开并修改扫描与筛选条件"
        )

    def _apply_filter_preset(self, _index):
        preset_key = self.preset_combo.currentData()
        preset = VIDEO_FILTER_PRESETS.get(preset_key) or {}
        if preset_key == "custom":
            return
        self.size_spin.setValue(int(preset.get("size_threshold", self.size_spin.value())))
        self.bitrate_spin.setValue(int(preset.get("metric_threshold", self.bitrate_spin.value())))
        filter_index = self.filter_mode_combo.findData(preset.get("filter_mode"))
        if filter_index >= 0:
            self.filter_mode_combo.setCurrentIndex(filter_index)
        resolution_index = self.resolution_combo.findData(int(preset.get("min_height") or 0))
        if resolution_index >= 0:
            self.resolution_combo.setCurrentIndex(resolution_index)
        self.duration_spin.setValue(int(preset.get("min_duration") or 0))
        self.fps_spin.setValue(float(preset.get("min_fps") or 0))

    def _collect_advanced_filters(self):
        if self._current_mode() == MODE_VIDEO:
            # 保持视频快速扫描的参数面足够小；旧版筛选项不再参与扫描。
            return {}
        return {
            "codec": self.codec_combo.currentData() or "all",
            "min_height": int(self.resolution_combo.currentData() or 0),
            "aspect_ratio": self.aspect_combo.currentData() or "all",
            "min_duration": int(self.duration_spin.value()),
            "min_fps": float(self.fps_spin.value()),
            "max_age_days": int(self.modified_days_spin.value()),
            "target_bitrate": int(self.target_bitrate_spin.value()),
            "similarity_threshold": int(self.similarity_spin.value()),
        }

    def _recalculate_estimates(self, *_args):
        if (
            not hasattr(self, "result_model")
            or self._current_mode() in (MODE_AUDIO_FLAC, MODE_VIDEO)
        ):
            return
        target_bitrate = self.target_bitrate_spin.value()
        for row_index, row in enumerate(self.result_model.rows):
            target_size, savings = estimate_video_target(
                row.get("value1"),
                row.get("duration"),
                row.get("value2"),
                target_bitrate,
            )
            if row.get("value3") != target_size or row.get("savings") != savings:
                self.result_model.update_row(
                    row_index,
                    value3=target_size,
                    savings=savings,
                )

    def export_results(self):
        rows = self._collect_result_rows_from_table()
        if not rows:
            QMessageBox.information(self, "导出结果", "当前没有可导出的结果。")
            return
        initial_dir = self.folder_edit.text().strip() or StateManager().get_last_path("feature_b_folder")
        default_path = os.path.join(initial_dir, "视频筛选结果.csv") if initial_dir else "视频筛选结果.csv"
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "导出筛选结果",
            default_path,
            "CSV 表格 (*.csv);;JSON 数据 (*.json)",
        )
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".json" if "JSON" in selected_filter else ".csv"
        try:
            export_result_rows(rows, path)
        except OSError as exc:
            QMessageBox.critical(self, "导出失败", f"无法保存结果：{exc}")
            return
        self.update_status(f"已导出 {len(rows)} 项：{path}")

    @staticmethod
    def _format_space(total_mb):
        total_mb = float(total_mb or 0)
        if total_mb >= 1024:
            return f"{total_mb / 1024:.2f} GB"
        return f"{total_mb:.2f} MB"

    def show_statistics(self):
        rows = self._collect_result_rows_from_table()
        if not rows:
            QMessageBox.information(self, "空间统计", "当前没有可统计的结果。")
            return
        codec_sizes = defaultdict(float)
        resolution_sizes = defaultdict(float)
        size_band_counts = Counter()
        total_size = total_savings = 0.0
        for row in rows:
            size = float(row.get("value1") or 0)
            total_size += size
            total_savings += float(row.get("savings") or 0)
            codec_sizes[row.get("codec") or "未知"] += size
            resolution_sizes[row.get("resolution") or "未知"] += size
            if size < 100:
                size_band_counts["小于 100 MB"] += 1
            elif size < 500:
                size_band_counts["100–500 MB"] += 1
            elif size < 1024:
                size_band_counts["500 MB–1 GB"] += 1
            else:
                size_band_counts["1 GB 以上"] += 1

        lines = [
            f"结果数量：{len(rows)}",
            f"总空间占用：{self._format_space(total_size)}",
            "",
            "按编码统计：",
        ]
        if self._current_mode() != MODE_VIDEO:
            lines.insert(2, f"按当前目标码率预计可节省：{self._format_space(total_savings)}")
        lines.extend(
            f"  {name}：{self._format_space(size)}"
            for name, size in sorted(codec_sizes.items(), key=lambda item: item[1], reverse=True)
        )
        lines.append("\n按分辨率统计：")
        lines.extend(
            f"  {name}：{self._format_space(size)}"
            for name, size in sorted(resolution_sizes.items(), key=lambda item: item[1], reverse=True)
        )
        lines.append("\n按文件大小统计：")
        lines.extend(f"  {name}：{count} 个" for name, count in size_band_counts.items())
        title = "空间统计" if self._current_mode() == MODE_VIDEO else "空间统计与预计节省"
        self._show_text_dialog(title, "\n".join(lines), 640, 560)

    def _show_text_dialog(self, title, text, width=620, height=480):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(width, height)
        layout = QVBoxLayout(dialog)
        viewer = QTextEdit()
        viewer.setReadOnly(True)
        viewer.setPlainText(text)
        layout.addWidget(viewer)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button)
        dialog.exec()

    def show_video_details(self, proxy_index):
        if not proxy_index.isValid():
            return
        source_row = self.result_proxy.mapToSource(proxy_index).row()
        row = self.result_model.row_data(source_row)
        if not row:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"文件详情 - {row.get('name', '')}")
        dialog.resize(720, 560)
        layout = QVBoxLayout(dialog)
        thumbnail = QLabel()
        thumbnail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumbnail_path = row.get("thumbnail")
        if thumbnail_path and os.path.isfile(thumbnail_path):
            pixmap = QPixmap(thumbnail_path)
            thumbnail.setPixmap(
                pixmap.scaled(
                    640, 320,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            thumbnail.setText("暂无缩略图")
        layout.addWidget(thumbnail)

        form = QFormLayout()
        details = [
            ("文件名", row.get("name") or "-"),
            ("大小", self._format_space(row.get("value1"))),
            ("码率", f"{row.get('value2')} Kbps" if row.get("value2") is not None else "-"),
            ("编码", f"{row.get('codec') or '-'} / 音频 {row.get('audio_codec') or '-'}"),
            ("分辨率", f"{row.get('resolution') or '-'}（{row.get('aspect_ratio') or '-'}）"),
            ("时长 / 帧率", f"{format_duration(row.get('duration'))} / {row.get('fps') or '-'}"),
            ("容器 / 像素格式", f"{row.get('container') or '-'} / {row.get('pixel_format') or '-'}"),
            ("修改时间", row.get("modified") or "-"),
            ("预计转换后", self._format_space(row.get("value3")) if row.get("value3") is not None else "-"),
            ("预计节省", self._format_space(row.get("savings")) if row.get("savings") is not None else "-"),
            ("重复/相似分组", f"{row.get('group') or '-'} / {row.get('similarity') or '-'}"),
            ("完整路径", row.get("path") or "-"),
        ]
        if self._current_mode() == MODE_VIDEO:
            details = [
                item for item in details
                if item[0] not in ("预计转换后", "预计节省")
            ]
        for label, value in details:
            value_label = QLabel(str(value))
            value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value_label.setWordWrap(True)
            form.addRow(label + "：", value_label)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        open_file_button = QPushButton("用默认程序打开")
        open_file_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(row.get("path") or ""))
        )
        buttons.addWidget(open_file_button)
        folder_button = QPushButton("打开所在文件夹")
        folder_button.clicked.connect(lambda: self.open_file_folder(source_row))
        buttons.addWidget(folder_button)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(dialog.accept)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)
        dialog.exec()

    def _on_scan_summary(self, summary):
        self._pending_scan_summary = dict(summary or {})

    def _finalize_scan_history(self):
        summary = self._pending_scan_summary
        self._pending_scan_summary = None
        if not summary or not summary.get("folder_path"):
            return
        summary["result_paths"] = [
            row.get("path") for row in self.result_model.rows if row.get("path")
        ]
        previous = next(
            (
                record for record in reversed(self._scan_history)
                if (
                    os.path.normcase(record.get("folder_path", ""))
                    == os.path.normcase(summary.get("folder_path", ""))
                    and record.get("mode") == summary.get("mode")
                )
            ),
            None,
        )
        self._last_comparison = compare_scan_records(previous, summary) if previous else None
        self.comparison_button.setEnabled(self._last_comparison is not None)
        self._scan_history.append(summary)
        self._scan_history = compact_scan_history(self._scan_history)
        try:
            save_scan_history(self._scan_history)
        except OSError:
            logger.exception("保存扫描历史失败")
            self.update_status(self.status_label.text() + "（扫描历史保存失败）")

    def show_last_comparison(self):
        if not self._last_comparison:
            QMessageBox.information(self, "前后对比", "当前目录还没有可用于对比的上一次扫描。")
            return
        comparison = self._last_comparison
        text = (
            f"目录文件变化\n"
            f"新增：{comparison['added']} 个\n"
            f"删除：{comparison['removed']} 个\n"
            f"修改：{comparison['modified']} 个\n\n"
            f"筛选结果变化\n"
            f"新增结果：{comparison['result_added']} 个\n"
            f"不再命中：{comparison['result_removed']} 个"
        )
        QMessageBox.information(self, "扫描前后对比", text)

    def show_scan_history(self):
        if not self._scan_history:
            QMessageBox.information(self, "扫描历史", "还没有扫描历史。")
            return
        mode_labels = {
            MODE_VIDEO: "视频筛选",
            MODE_AUDIO_FLAC: "音频筛选",
            MODE_FLAC_FILTER: "FLAC筛选",
            MODE_DUPLICATE_QUICK: "快速重复",
            MODE_DUPLICATE_CONTENT: "内容重复",
            MODE_SIMILAR_VIDEO: "相似视频",
        }
        lines = []
        for record in reversed(self._scan_history[-30:]):
            lines.append(
                f"{record.get('started_at', '-')}\n"
                f"  {mode_labels.get(record.get('mode'), record.get('mode', '-'))} | "
                f"发现 {record.get('discovered_count', 0)} | "
                f"结果 {record.get('matched_count', 0)} | "
                f"失败 {record.get('failure_count', 0)} | "
                f"{record.get('duration_seconds', 0)} 秒\n"
                f"  {record.get('folder_path', '')}"
            )
        self._show_text_dialog("扫描历史（最近 30 次）", "\n\n".join(lines), 760, 560)

    def update_delete_button_state(self):
        """更新删除按钮的状态"""
        self.delete_button.setEnabled(len(self._get_selected_rows()) > 0)

    def delete_selected_videos(self):
        """删除所有选中的文件到回收站"""
        # 1. 检查依赖库
        try:
            import send2trash
        except ImportError:
            QMessageBox.critical(self, "缺少依赖",
                "错误：需要安装 'send2trash' 库才能使用删除到回收站功能。\n\n请在终端运行: pip install send2trash")
            return

        selected_rows = sorted(self._get_selected_rows(), reverse=True)
        if not selected_rows: return

        risky_paths = self._collect_non_recycle_friendly_paths(selected_rows)
        risk_hint = ""
        if risky_paths:
            risk_hint = (
                f"\n\n警告：检测到 {len(risky_paths)} 个文件位于网络路径/非固定磁盘，"
                "这些文件可能不会进入回收站。"
            )

        reply = QMessageBox.question(self, "确认删除", f"您确定要将选中的 {len(selected_rows)} 个文件移动到回收站吗？{risk_hint}",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.No: return

        selected_total = len(selected_rows)
        deleted_count = 0
        missing_count = 0
        failed_count = 0
        alias_removed = 0
        rows_to_remove = []
        for row in selected_rows:
            row_data = self.result_model.row_data(row)
            if not row_data:
                continue
            full_path = os.path.normpath(row_data["path"])
            alias_paths = find_alias_paths_for_original(full_path)

            if os.path.exists(full_path):
                try:
                    send2trash.send2trash(full_path)
                    self._result_paths.discard(full_path)
                    rows_to_remove.append(row)
                    deleted_count += 1
                    alias_removed += remove_alias_paths(alias_paths)
                except OSError as exc:
                    logger.warning("无法移动文件到回收站: %s", full_path, exc_info=True)
                    self.update_status(f"错误: 无法删除 '{os.path.basename(full_path)}': {exc}")
                    failed_count += 1
            else:
                self.update_status(f"警告: 文件已不存在 '{os.path.basename(full_path)}'")
                self._result_paths.discard(full_path)
                rows_to_remove.append(row)
                missing_count += 1
                alias_removed += remove_alias_paths(alias_paths)
        self.result_model.remove_rows(rows_to_remove)

        self.update_status(
            f"操作完成：选中 {selected_total}，回收站 {deleted_count}，已不存在 {missing_count}，"
            f"失败 {failed_count}，清理别名 {alias_removed}。"
        )
        if deleted_count or missing_count:
            self._save_last_results()
        self.update_delete_button_state()

    def _on_drag_alias_toggled(self, checked):
        checked = bool(checked)
        self.result_table.drag_alias_enabled = checked
        state = StateManager()
        if bool(state._state.get(FEATURE_B_DRAG_ALIAS_KEY, False)) != checked:
            state._state[FEATURE_B_DRAG_ALIAS_KEY] = checked
            state.save_state()
        if not hasattr(self, "status_label"):
            return
        if checked:
            self.update_status(
                "拖拽为格式工厂别名：已开启。从表格拖出的文件会用 _ff_alias 里的纯英文硬链接。"
            )
        else:
            self.update_status("拖拽为格式工厂别名：已关闭。从表格拖出的是原文件。")

    def _ensure_drag_alias_link(self, full_path):
        try:
            alias = ensure_alias_hardlink(full_path)
        except OSError as exc:
            logger.warning("创建拖拽别名失败: %s", full_path, exc_info=True)
            self.update_status(
                f"别名创建失败：{os.path.basename(full_path)}（{exc}）。"
                "需要在与源文件同卷的 NTFS 磁盘上。"
            )
            return ""
        self.update_status(f"已准备格式工厂别名：{os.path.relpath(alias)}")
        try:
            register_alias_mapping(alias, full_path)
        except OSError:
            logger.exception("保存格式工厂别名映射失败")
        self._ff_watch_timer.start()
        return alias

    def _poll_formatfactory_outputs(self):
        """每 30 秒检查一次：输出时长追上源视频时，自动改回原标题。"""
        if self._ff_probe_running:
            return
        try:
            root = self.folder_edit.text().strip()
            if root and root != self._ff_backfill_root:
                register_existing_aliases(root)
                self._ff_backfill_root = root
            candidates = find_formatfactory_outputs()
        except Exception:
            logger.exception("扫描格式工厂输出失败")
            return
        candidates = [
            (output, original)
            for output, original in candidates
            if os.path.isfile(output) and os.path.getsize(output) > 0
        ]
        if not candidates:
            return
        ffprobe_path = find_ffprobe_binary()
        if not ffprobe_path:
            logger.warning("未找到 ffprobe，无法按时长判断格式工厂输出是否完成")
            return
        self._ff_probe_running = True
        threading.Thread(
            target=self._probe_ff_outputs,
            args=(candidates, ffprobe_path),
            daemon=True,
            name="feature-b-ffprobe",
        ).start()

    def _probe_ff_outputs(self, candidates, ffprobe_path):
        try:
            results = []
            for output_path, original_path in candidates:
                source_duration = probe_media_duration(ffprobe_path, original_path)
                output_duration = probe_media_duration(ffprobe_path, output_path)
                results.append(
                    (
                        output_path,
                        original_path,
                        source_duration,
                        output_duration,
                        is_file_released(output_path),
                    )
                )
        except Exception:
            logger.exception("ffprobe 检查格式工厂输出时长失败")
            results = []
        try:
            self.ff_outputs_probed.emit(results)
        except RuntimeError:
            pass

    @pyqtSlot(list)
    def _on_ff_outputs_probed(self, results):
        self._ff_probe_running = False
        for (
            output_path,
            original_path,
            source_duration,
            output_duration,
            released,
        ) in results:
            if not source_duration or not output_duration:
                continue
            if not released:
                continue
            # 是否还在写由“文件句柄已释放”判断；时长只做防中途截断的粗校验。
            allowed_shortfall = max(
                FF_OUTPUT_DURATION_TOLERANCE_MIN,
                source_duration * FF_OUTPUT_DURATION_TOLERANCE_RATIO,
            )
            if output_duration + allowed_shortfall < source_duration:
                continue
            try:
                target = recover_formatfactory_output(output_path, original_path)
            except OSError as exc:
                logger.warning(
                    "自动收回格式工厂输出失败: %s", output_path, exc_info=True
                )
                continue
            self.update_status(f"已自动收回格式工厂输出：{os.path.basename(target)}")

    def is_special_filename(self, filename):
        """判断名称是否包含特殊字符（保留中英文、数字、点、下划线、横杠、括号、空格、方括号）。"""
        # 正则匹配：如果包含除了白名单以外的字符，返回 True
        pattern = re.compile(r'[^\u4e00-\u9fa5a-zA-Z0-9\.\-\_\(\)\[\]（）【】\s]')
        return bool(pattern.search(filename))

    def select_special_files(self):
        """选中列表中所有包含特殊字符的文件"""
        self.result_table.clearSelection()
        selected_model = self.result_table.selectionModel()

        for row, row_data in enumerate(self.result_model.rows):
            full_path = row_data["path"]
            filename = os.path.basename(full_path)
            rel_parent = ""
            scan_root = self.folder_edit.text().strip()
            if scan_root:
                try:
                    abs_root = os.path.abspath(scan_root)
                    abs_path = os.path.abspath(full_path)
                    if os.path.commonpath([abs_root, abs_path]) == abs_root:
                        rel_parent = os.path.relpath(os.path.dirname(abs_path), abs_root)
                except (OSError, ValueError):
                    rel_parent = ""
            has_special_in_dirs = False
            if rel_parent and rel_parent not in ("", "."):
                for part in rel_parent.split(os.sep):
                    if self.is_special_filename(part):
                        has_special_in_dirs = True
                        break

            if self.is_special_filename(filename) or has_special_in_dirs:
                if selected_model is not None:
                    model_index = self.result_proxy.mapFromSource(
                        self.result_model.index(row, 0)
                    )
                    selected_model.select(
                        model_index,
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
                    )

        found_count = len(self._get_selected_rows())
        if found_count > 0:
            self.update_status(f"已选中 {found_count} 个包含特殊字符的文件。")
            self.update_delete_button_state()
        else:
            QMessageBox.information(self, "扫描结果", "未发现包含特殊字符的文件名。")

    def rename_selected_files(self):
        """将选中的文件重命名为安全格式"""
        selected_rows = self._get_selected_rows()
        if not selected_rows:
            QMessageBox.warning(self, "提示", "请先选中要改名的文件。")
            return

        reply = QMessageBox.question(self, "确认改名",
                                     f"即将对 {len(selected_rows)} 个文件进行自动改名。\n"
                                     "改名将移除Emoji和特殊符号，仅保留中英文数字和常用符号。\n\n是否继续？",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)

        if reply == QMessageBox.StandardButton.No: return

        success_count = 0
        folder_rename_count = 0
        # 定义非法字符的正则（与 is_special_filename 保持一致）
        pattern = re.compile(r'[^\u4e00-\u9fa5a-zA-Z0-9\.\-\_\(\)\[\]（）【】\s]')
        scan_root = self.folder_edit.text().strip()
        if scan_root:
            scan_root = os.path.abspath(scan_root)
        else:
            # 未选择扫描目录时，降级为“本次选中文件父目录公共路径”
            selected_dirs = []
            for row in selected_rows:
                row_data = self.result_model.row_data(row)
                if not row_data:
                    continue
                p = row_data["path"]
                if p:
                    selected_dirs.append(os.path.abspath(os.path.dirname(os.path.normpath(p))))
            scan_root = os.path.commonpath(selected_dirs) if selected_dirs else ""

        renamed_dir_map = {}
        self.result_proxy.setDynamicSortFilter(False)
        try:
            for row in selected_rows:
                row_data = self.result_model.row_data(row)
                if not row_data:
                    continue

                recorded_path = os.path.normpath(row_data["path"])
                old_full_path = recorded_path
                old_full_path = self._apply_renamed_dir_map(old_full_path, renamed_dir_map)
                if not os.path.exists(old_full_path):
                    continue

                # 先处理扫描目录内路径上的文件夹名特殊符号
                old_full_path, renamed_dirs = self._sanitize_parent_dirs_in_path(
                    old_full_path, scan_root, pattern, renamed_dir_map
                )
                folder_rename_count += renamed_dirs

                dir_name = os.path.dirname(old_full_path)
                old_filename = os.path.basename(old_full_path)
                name_part, ext_part = os.path.splitext(old_filename)

                # 生成新文件名：将非法字符替换为空
                new_name_part = pattern.sub('', name_part).strip()

                # 防止文件名被删空
                if not new_name_part:
                    new_name_part = "renamed_video"

                new_filename = new_name_part + ext_part

                # 如果名字没变，也要回填可能变化过的目录路径
                if new_filename == old_filename:
                    self.result_model.update_row(row, path=old_full_path)
                    self._result_paths.discard(recorded_path)
                    self._result_paths.add(old_full_path)
                    continue

                new_full_path = os.path.join(dir_name, new_filename)

                # 处理重名：如果新名字已存在，加 _1, _2
                counter = 1
                while os.path.exists(new_full_path):
                    new_filename = f"{new_name_part}_{counter}{ext_part}"
                    new_full_path = os.path.join(dir_name, new_filename)
                    counter += 1

                try:
                    os.rename(old_full_path, new_full_path)

                    self.result_model.update_row(
                        row,
                        name=new_filename,
                        path=new_full_path,
                    )
                    self._result_paths.discard(recorded_path)
                    self._result_paths.add(new_full_path)

                    success_count += 1
                except OSError:
                    logger.warning("改名失败: %s", old_full_path, exc_info=True)
        finally:
            self.result_proxy.setDynamicSortFilter(True)
            self.result_proxy.invalidate()

        self.update_status(
            f"改名完成：成功修改 {success_count} 个文件，修复 {folder_rename_count} 个文件夹名。"
        )
        if success_count or folder_rename_count:
            self._save_last_results()

    def _sanitize_component_name(self, name, pattern):
        clean = pattern.sub('', (name or '')).strip()
        return clean or "renamed_folder"

    def _ensure_unique_dir_path(self, target_dir):
        if not os.path.exists(target_dir):
            return target_dir
        parent = os.path.dirname(target_dir)
        base = os.path.basename(target_dir)
        idx = 1
        while True:
            candidate = os.path.join(parent, f"{base}_{idx}")
            if not os.path.exists(candidate):
                return candidate
            idx += 1

    def _apply_renamed_dir_map(self, path, renamed_dir_map):
        if not path or not renamed_dir_map:
            return path
        norm_path = os.path.normpath(path)
        # 优先匹配最长前缀，确保多级目录映射正确
        for old_dir, new_dir in sorted(renamed_dir_map.items(), key=lambda kv: len(kv[0]), reverse=True):
            old_dir = os.path.normpath(old_dir)
            new_dir = os.path.normpath(new_dir)
            if norm_path == old_dir:
                return new_dir
            prefix = old_dir + os.sep
            if norm_path.startswith(prefix):
                return os.path.join(new_dir, norm_path[len(prefix):])
        return norm_path

    def _sanitize_parent_dirs_in_path(self, file_path, scan_root, pattern, renamed_dir_map=None):
        """清理 file_path 在 scan_root 内部的目录名特殊符号，返回(新路径, 修改目录数)。"""
        try:
            abs_file = os.path.abspath(file_path)
            if not scan_root or not os.path.isdir(scan_root):
                return abs_file, 0

            abs_root = os.path.abspath(scan_root)
            if os.path.normcase(os.path.commonpath([abs_root, abs_file])) != os.path.normcase(abs_root):
                return abs_file, 0

            current_parent = abs_root
            rel_dir = os.path.relpath(os.path.dirname(abs_file), abs_root)
            if rel_dir in ("", "."):
                return abs_file, 0

            renamed_count = 0
            for part in rel_dir.split(os.sep):
                old_dir = os.path.join(current_parent, part)
                new_part = self._sanitize_component_name(part, pattern)
                new_dir = os.path.join(current_parent, new_part)

                if os.path.normcase(old_dir) != os.path.normcase(new_dir):
                    if not os.path.exists(old_dir):
                        # 可能已在前序步骤被改名，按新名继续
                        current_parent = new_dir
                        continue
                    if os.path.exists(new_dir):
                        new_dir = self._ensure_unique_dir_path(new_dir)
                    os.rename(old_dir, new_dir)
                    if renamed_dir_map is not None:
                        renamed_dir_map[os.path.normpath(old_dir)] = os.path.normpath(new_dir)
                    renamed_count += 1
                    current_parent = new_dir
                else:
                    current_parent = old_dir

            new_file_path = os.path.join(current_parent, os.path.basename(abs_file))
            return new_file_path, renamed_count
        except (OSError, ValueError):
            logger.warning("目录名清理失败: %s", file_path, exc_info=True)
            return file_path, 0

    def _select_folder(self):
        """打开文件夹选择对话框"""
        init_dir = self.folder_edit.text()
        if not init_dir:
            init_dir = StateManager().get_last_path("feature_b_folder")

        folder = QFileDialog.getExistingDirectory(self, "选择扫描文件夹", init_dir)
        if folder:
            self.folder_edit.setText(folder)
            StateManager().set_last_path("feature_b_folder", folder)

    def start_scan(self):
        """开始扫描任务"""
        if self._task_active:
            return
        folder_path = self.folder_edit.text()
        if not folder_path or not os.path.isdir(folder_path):
            self.status_label.setText("错误: 请选择一个有效的文件夹。")
            return
        self._set_task_active(True)
        self.result_model.clear()
        self._result_paths.clear()
        self._pending_videos.clear()
        self._pending_scan_summary = None
        self._last_comparison = None
        self.comparison_button.setEnabled(False)
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        self.status_label.setText("正在准备...")

        scan_mode = self._current_mode()
        flac_mode = self._current_flac_mode()
        if scan_mode == MODE_VIDEO:
            metric_threshold = self.bitrate_spin.value()
            size_threshold = 0
            filter_mode = FILTER_METRIC_ONLY
            advanced_filters = {}
        else:
            metric_threshold = self.bitrate_spin.value()
            size_threshold = self.size_spin.value()
            filter_mode = self._current_filter_mode()
            advanced_filters = self._collect_advanced_filters()
        StateManager().set_last_path("feature_b_folder", folder_path)
        if scan_mode == MODE_VIDEO:
            self.status_label.setText(
                f"正在准备视频快速扫描...（仅保留码率 > {metric_threshold} Kbps）"
            )
        elif scan_mode == MODE_AUDIO_FLAC and flac_mode == FLAC_MODE_FAST:
            self.status_label.setText("正在准备...（音频快速模式，仅按大小阈值筛选）")
        elif scan_mode == MODE_FLAC_FILTER:
            self.status_label.setText("正在准备 FLAC 筛选...（按码率/大小阈值）")
        elif scan_mode == MODE_DUPLICATE_QUICK:
            self.status_label.setText("正在准备快速重复检查...（先按大小分组，再读取文件片段）")
        elif scan_mode == MODE_DUPLICATE_CONTENT:
            self.status_label.setText("正在准备内容重复检查...（会完整读取候选文件）")
        elif scan_mode == MODE_SIMILAR_VIDEO:
            self.status_label.setText("正在准备画面相似检查...（将抽取 3 个时间点）")
        self.result_proxy.setDynamicSortFilter(False)
        self.trigger_scan.emit(
            folder_path,
            metric_threshold,
            size_threshold,
            scan_mode,
            flac_mode,
            filter_mode,
            advanced_filters,
        )

    def stop_scan(self):
        """停止扫描任务"""
        if self.worker:
            self.worker.stop_task()
            self.stop_button.setEnabled(False)

    def _set_task_active(self, active):
        self._task_active = bool(active)
        if active:
            self._scan_failures.clear()
            self.failure_button.setText("失败明细")
            self.failure_button.setEnabled(False)
        self.scan_button.setEnabled(not active)
        self.stop_button.setEnabled(active)
        self.progress_bar.setVisible(active)

    def update_status(self, message):
        """更新状态栏信息"""
        self.status_label.setText(message)

    def _on_failure_found(self, message):
        text = str(message or "").strip()
        if not text:
            return
        if len(self._scan_failures) < 500:
            self._scan_failures.append(text)
        self.failure_button.setEnabled(True)
        self.failure_button.setText(f"失败明细 ({len(self._scan_failures)})")

    def show_scan_failures(self):
        if not self._scan_failures:
            QMessageBox.information(self, "失败明细", "本次任务没有失败项。")
            return
        preview = "\n".join(f"{index}. {message}" for index, message in enumerate(self._scan_failures[:100], 1))
        if len(self._scan_failures) > 100:
            preview += f"\n\n仅显示前 100 项，共 {len(self._scan_failures)} 项。"
        QMessageBox.warning(self, "失败明细", preview)

    def add_video_to_table(self, video_info):
        """向缓冲区添加结果，由定时器批量刷新到表格。"""
        raw_path = os.path.normpath(video_info.get('path', ''))
        if not raw_path or raw_path in self._result_paths:
            return

        self._result_paths.add(raw_path)
        pending_row = dict(video_info)
        pending_row["path"] = raw_path
        pending_row["marked"] = bool(video_info.get("marked", False))
        self._pending_videos.append(pending_row)

        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_pending_videos(self):
        if not self._pending_videos:
            self._flush_timer.stop()
            return

        batch_size = min(len(self._pending_videos), 500)
        batch = [self._pending_videos.popleft() for _ in range(batch_size)]
        self.result_model.append_rows(batch)

    def on_scan_finished(self, message):
        """扫描完成后的处理"""
        while self._pending_videos:
            self._flush_pending_videos()
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        listed_count = self.result_model.rowCount()
        self.status_label.setText(f"{message}（列表实际 {listed_count} 项）")
        self.result_proxy.setDynamicSortFilter(True)
        self.result_proxy.invalidate()
        self._set_task_active(False)
        self._save_last_results()
        self._finalize_scan_history()

    def _current_mode(self):
        return self.mode_combo.currentData() if hasattr(self, "mode_combo") else MODE_VIDEO

    def _current_filter_mode(self):
        if not hasattr(self, "filter_mode_combo"):
            return FILTER_METRIC_ONLY if self._current_mode() == MODE_VIDEO else FILTER_AND
        if self._current_mode() == MODE_VIDEO:
            return FILTER_METRIC_ONLY
        mode = self.filter_mode_combo.currentData()
        return mode if mode in FILTER_MODES else FILTER_AND

    def _on_filter_mode_changed(self, *_args):
        if self._current_mode() == MODE_VIDEO:
            # 视频模式不显示条件关系控件，但码率阈值仍可由用户调整。
            return
        if self._current_mode() != MODE_FLAC_FILTER:
            return
        filter_mode = self._current_filter_mode()
        self.bitrate_spin.setEnabled(filter_mode != FILTER_SIZE_ONLY)
        self.size_spin.setEnabled(filter_mode != FILTER_METRIC_ONLY)

    def _should_analyze_flac(self):
        return self._current_flac_mode() != FLAC_MODE_FAST

    def _current_flac_mode(self):
        if not hasattr(self, "flac_mode_combo"):
            return FLAC_MODE_EXACT
        return self.flac_mode_combo.currentData() or FLAC_MODE_EXACT

    def _resize_table_headers(self):
        try:
            self.result_table.resizeColumnsToContents()
            self.result_table.horizontalHeader().setStretchLastSection(True)
        except RuntimeError:
            logger.debug("结果表头调整失败", exc_info=True)

    def _collect_result_rows_from_table(self):
        return normalize_result_rows(self.result_model.rows)

    def _set_row_marked(self, row, marked):
        self.result_model.set_marked(row, marked)

    def _is_row_marked(self, row):
        row_data = self.result_model.row_data(row)
        return bool(row_data and row_data.get("marked"))

    def mark_selected_items(self):
        rows = self._get_selected_rows()
        if not rows:
            QMessageBox.information(self, "提示", "请先选中要标记的视频/音频。")
            return

        self.result_model.set_marked_batch(rows, True)
        self._save_last_results()
        self.update_status(f"已标记 {len(rows)} 个选中项。")

    def select_marked_items(self):
        self.result_table.clearSelection()
        selected_model = self.result_table.selectionModel()
        if selected_model is None:
            return

        marked_count = 0
        for row in range(self.result_model.rowCount()):
            if not self._is_row_marked(row):
                continue
            model_index = self.result_proxy.mapFromSource(
                self.result_model.index(row, 0)
            )
            selected_model.select(
                model_index,
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
            )
            marked_count += 1

        self.update_delete_button_state()
        if marked_count:
            self.update_status(f"已选中 {marked_count} 个标记项，可直接点击删除选中项。")
        else:
            QMessageBox.information(self, "标记结果", "当前列表没有已标记的文件。")

    def _save_last_results(self):
        if self._loading_last_results:
            return
        while self._pending_videos:
            self._flush_pending_videos()
        mode = self._current_mode()
        snapshot = build_result_snapshot(
            mode=mode,
            folder_path=self.folder_edit.text().strip(),
            metric_threshold=self.bitrate_spin.value(),
            size_threshold=0 if mode == MODE_VIDEO else self.size_spin.value(),
            analyze_flac=self._should_analyze_flac(),
            flac_mode=self._current_flac_mode(),
            filter_mode=self._current_filter_mode(),
            advanced_filters=self._collect_advanced_filters(),
            target_bitrate=0 if mode == MODE_VIDEO else self.target_bitrate_spin.value(),
            rows=self._collect_result_rows_from_table(),
        )
        try:
            save_result_snapshot_file(snapshot)
        except OSError:
            logger.exception("保存视频筛选结果快照失败")
            self.update_status("结果已生成，但上次结果快照保存失败。")

    def _load_last_results(self):
        snapshot = load_result_snapshot_file()
        if snapshot is None:
            # 兼容旧版本存在全局状态中的结果。
            snapshot = StateManager()._state.get(FEATURE_B_LAST_RESULTS_KEY)
        rows = rows_from_result_snapshot(snapshot)
        if not rows:
            return

        self._loading_last_results = True
        self.result_proxy.setDynamicSortFilter(False)
        try:
            mode = snapshot.get("mode", MODE_VIDEO) if isinstance(snapshot, dict) else MODE_VIDEO
            mode_index = self.mode_combo.findData(mode)
            if mode_index >= 0:
                self.mode_combo.setCurrentIndex(mode_index)

            self.folder_edit.setText(snapshot.get("folder_path", "") if isinstance(snapshot, dict) else "")
            filter_mode = snapshot.get("filter_mode", FILTER_AND) if isinstance(snapshot, dict) else FILTER_AND
            if mode != MODE_VIDEO:
                filter_mode_index = self.filter_mode_combo.findData(filter_mode)
                if filter_mode_index >= 0:
                    self.filter_mode_combo.setCurrentIndex(filter_mode_index)
            flac_mode = snapshot.get("flac_mode") if isinstance(snapshot, dict) else None
            if flac_mode not in (FLAC_MODE_FAST, FLAC_MODE_SAMPLE, FLAC_MODE_EXACT):
                flac_mode = FLAC_MODE_EXACT if bool(snapshot.get("analyze_flac", True)) else FLAC_MODE_FAST
            flac_mode_index = self.flac_mode_combo.findData(flac_mode)
            if flac_mode_index >= 0:
                self.flac_mode_combo.setCurrentIndex(flac_mode_index)
            self._on_flac_mode_changed()

            if mode == MODE_VIDEO:
                self.bitrate_spin.setValue(
                    int(snapshot.get("metric_threshold", VIDEO_QUICK_BITRATE_THRESHOLD))
                    if isinstance(snapshot, dict)
                    else VIDEO_QUICK_BITRATE_THRESHOLD
                )
                self.size_spin.setValue(0)
            else:
                metric_threshold = int(snapshot.get("metric_threshold", self.bitrate_spin.value()))
                size_threshold = int(snapshot.get("size_threshold", self.size_spin.value()))
                self.bitrate_spin.setValue(metric_threshold)
                self.size_spin.setValue(size_threshold)
            advanced_filters = snapshot.get("advanced_filters", {}) if isinstance(snapshot, dict) else {}
            if mode != MODE_VIDEO:
                codec_index = self.codec_combo.findData(advanced_filters.get("codec", "all"))
                if codec_index >= 0:
                    self.codec_combo.setCurrentIndex(codec_index)
                resolution_index = self.resolution_combo.findData(int(advanced_filters.get("min_height") or 0))
                if resolution_index >= 0:
                    self.resolution_combo.setCurrentIndex(resolution_index)
                aspect_index = self.aspect_combo.findData(advanced_filters.get("aspect_ratio", "all"))
                if aspect_index >= 0:
                    self.aspect_combo.setCurrentIndex(aspect_index)
                self.duration_spin.setValue(int(advanced_filters.get("min_duration") or 0))
                self.fps_spin.setValue(float(advanced_filters.get("min_fps") or 0))
                self.modified_days_spin.setValue(int(advanced_filters.get("max_age_days") or 0))
                self.similarity_spin.setValue(int(advanced_filters.get("similarity_threshold") or 88))
                self.target_bitrate_spin.setValue(
                    int(snapshot.get("target_bitrate", advanced_filters.get("target_bitrate", 6000)))
                )

            self.result_model.clear()
            self._result_paths.clear()
            self._pending_videos.clear()
            for row in rows:
                self.add_video_to_table(row)
            while self._pending_videos:
                self._flush_pending_videos()
            self.status_label.setText(f"已恢复上次筛选结果（{self.result_model.rowCount()} 项）")
            self.update_delete_button_state()
        except Exception as e:
            logger.exception("恢复视频筛选器上次结果失败")
            self.status_label.setText(f"恢复上次筛选结果失败: {e}")
        finally:
            self.result_proxy.setDynamicSortFilter(True)
            self.result_proxy.invalidate()
            self._loading_last_results = False

    def _on_mode_changed(self, _index):
        mode = self._current_mode()
        self.result_model.clear()
        self._result_paths.clear()
        self._pending_videos.clear()
        if self._flush_timer.isActive():
            self._flush_timer.stop()

        is_audio = mode == MODE_AUDIO_FLAC
        is_regular_video = mode == MODE_VIDEO
        is_video_like = is_regular_video or mode == MODE_FLAC_FILTER
        # 普通视频模式只保留目录和码率阈值；这些旧版扩展条件仍
        # 只供 FLAC 筛选兼容使用，不再出现在视频快速扫描界面。
        show_extended = mode == MODE_FLAC_FILTER
        for index in range(self.advanced_filter_layout.count()):
            widget = self.advanced_filter_layout.itemAt(index).widget()
            if widget is not None:
                widget.setVisible(show_extended)
        for index in range(self.estimate_layout.count()):
            widget = self.estimate_layout.itemAt(index).widget()
            if widget is not None:
                if widget in (self.similarity_label, self.similarity_spin):
                    widget.setVisible(mode == MODE_SIMILAR_VIDEO)
                else:
                    widget.setVisible(show_extended)
        self.similarity_label.setVisible(mode == MODE_SIMILAR_VIDEO)
        self.similarity_spin.setVisible(mode == MODE_SIMILAR_VIDEO)
        self.preset_combo.setEnabled(is_video_like)
        self.preset_label.setVisible(is_video_like and not is_regular_video)
        self.preset_combo.setVisible(is_video_like and not is_regular_video)
        self.metric_label.setVisible(is_audio or is_video_like)
        self.bitrate_spin.setVisible(is_audio or is_video_like)
        show_size = is_audio or mode == MODE_FLAC_FILTER
        self.size_label.setVisible(show_size)
        self.size_spin.setVisible(show_size)
        self.filter_mode_label.setVisible(mode == MODE_FLAC_FILTER)
        self.filter_mode_combo.setVisible(mode == MODE_FLAC_FILTER)
        self.flac_mode_label.setVisible(is_audio)
        self.flac_mode_combo.setVisible(is_audio)

        if mode == MODE_AUDIO_FLAC:
            self.desc_label.setText("扫描并筛选可有效压缩为 FLAC 的 WAV 文件，支持直接拖拽导出或删除。")
            self.metric_label.setText("最大压缩率 (%)：")
            self.bitrate_spin.setRange(1, 100)
            self.bitrate_spin.setValue(90)
            self.bitrate_spin.setSingleStep(1)
            self.folder_edit.setPlaceholderText("请选择要扫描 WAV 的文件夹")
            self.result_model.set_headers([
                "音频名称", "大小 (MB)", "FLAC 压缩率 (%)", "编码", "参数",
                "时长", "帧率", "修改时间", "目标压缩后 (MB)", "预计节省 (MB)",
                "分组", "相似度 (%)", "完整路径",
            ])
            self.result_table.set_allowed_extensions(AUDIO_EXTENSIONS)
            self.size_spin.setEnabled(True)
            self._on_flac_mode_changed()
        else:
            descriptions = {
                MODE_VIDEO: "快速扫描视频，默认仅列出码率超过 4000 Kbps 的文件。",
                MODE_FLAC_FILTER: "筛选高码率或大文件的 FLAC 音频，并显示码率、时长等参数。",
                MODE_DUPLICATE_QUICK: "按文件大小和头中尾快速哈希查找高度可信的完全相同文件。",
                MODE_DUPLICATE_CONTENT: "结合完整文件校验、时长、分辨率和音视频参数识别改名副本。",
                MODE_SIMILAR_VIDEO: "抽取多个时间点的画面指纹，查找不同码率、分辨率或带水印的同源视频。",
            }
            self.desc_label.setText(descriptions.get(mode, descriptions[MODE_VIDEO]))
            self.metric_label.setText(
                "码率阈值（默认 4000 Kbps）："
                if mode == MODE_VIDEO else "码率阈值 (Kbps):"
            )
            self.bitrate_spin.setRange(0, 100000)
            self.bitrate_spin.setValue(
                VIDEO_QUICK_BITRATE_THRESHOLD if mode == MODE_VIDEO else 10000
            )
            self.bitrate_spin.setSingleStep(1000)
            self.bitrate_spin.setEnabled(True)
            if mode == MODE_FLAC_FILTER:
                self.folder_edit.setPlaceholderText("请选择要扫描 FLAC 的文件夹")
                self.result_model.set_headers([
                    "FLAC 文件名称", "大小 (MB)", "码率 (Kbps)", "编码", "分辨率",
                    "时长", "帧率", "修改时间", "预计转换后 (MB)", "预计节省 (MB)",
                    "分组", "相似度 (%)", "完整路径",
                ])
                self.result_table.set_allowed_extensions(FLAC_EXTENSIONS)
            else:
                self.folder_edit.setPlaceholderText("请选择要扫描的视频文件夹")
                self.result_model.set_headers([
                    "视频名称", "大小 (MB)", "码率 (Kbps)", "编码", "分辨率",
                    "时长", "帧率", "修改时间", "预计转换后 (MB)", "预计节省 (MB)",
                    "分组", "相似度 (%)", "完整路径",
                ])
                self.result_table.set_allowed_extensions(VIDEO_EXTENSIONS)
            if mode == MODE_FLAC_FILTER:
                self._on_filter_mode_changed()

        self._resize_table_headers()

    def _on_flac_mode_changed(self, *_args):
        if self._current_mode() != MODE_AUDIO_FLAC:
            return
        flac_mode = self._current_flac_mode()
        enabled = flac_mode != FLAC_MODE_FAST
        self.bitrate_spin.setEnabled(enabled)
        if flac_mode == FLAC_MODE_FAST:
            self.metric_label.setText("最大压缩率 (%)：快速模式未启用")
        elif flac_mode == FLAC_MODE_SAMPLE:
            self.metric_label.setText("最大压缩率 (%)：抽样估算")
        else:
            self.metric_label.setText("最大压缩率 (%)：精确")

    def show_context_menu(self, pos):
        """显示右键菜单"""
        proxy_index = self.result_table.indexAt(pos)
        if not proxy_index.isValid():
            return
        row = self.result_proxy.mapToSource(proxy_index).row()
        menu = QMenu(self)

        details_action = QAction("🎞 查看媒体详情", self)
        details_action.triggered.connect(
            lambda: self.show_video_details(
                self.result_proxy.mapFromSource(self.result_model.index(row, 0))
            )
        )
        menu.addAction(details_action)

        # 添加 "打开所在文件夹" 动作
        open_folder_action = QAction("📂 打开所在文件夹", self)
        open_folder_action.triggered.connect(lambda: self.open_file_folder(row))
        menu.addAction(open_folder_action)

        # 也可以添加 "复制路径"
        copy_path_action = QAction("📄 复制完整路径", self)
        copy_path_action.triggered.connect(lambda: self.copy_file_path(row))
        menu.addAction(copy_path_action)

        menu.exec(self.result_table.viewport().mapToGlobal(pos))

    def copy_file_path(self, row):
        """复制路径到剪贴板"""
        row_data = self.result_model.row_data(row)
        if row_data:
            full_path = row_data["path"]
            QApplication.clipboard().setText(full_path)
            self.update_status("路径已复制到剪贴板")

    def open_file_folder(self, row_index=None):
        """打开文件所在的文件夹并选中文件"""
        # 如果是双击触发的，row_index 是 QModelIndex，需要转换
        if hasattr(row_index, 'row'):
            row = self.result_proxy.mapToSource(row_index).row()
        elif isinstance(row_index, int):
            row = row_index
        else:
            selected = self._get_selected_rows()
            if not selected:
                return
            row = selected[0]

        row_data = self.result_model.row_data(row)
        if not row_data:
            return
        full_path = row_data["path"]
        full_path = os.path.normpath((full_path or "").strip().strip('"'))  # 规范化路径分隔符

        if not os.path.exists(full_path):
            QMessageBox.warning(self, "错误", "文件不存在，可能已被移动或删除。")
            return

        folder_path = os.path.dirname(full_path)
        if not ShellGateway.reveal(full_path, select=True):
            QApplication.clipboard().setText(full_path)
            self.update_status("Explorer 暂时不可用，文件路径已复制到剪贴板")
            return
        self.update_status(f"已打开文件夹: {folder_path}")

    def _get_selected_rows(self):
        selection_model = self.result_table.selectionModel()
        if selection_model is None:
            return []
        return sorted({
            self.result_proxy.mapToSource(index).row()
            for index in selection_model.selectedRows()
            if index.isValid()
        })

    def _collect_non_recycle_friendly_paths(self, rows):
        risky = []
        for row in rows:
            row_data = self.result_model.row_data(row)
            if not row_data:
                continue
            full_path = os.path.normpath(row_data.get("path") or "")
            if self._is_non_recycle_friendly_path(full_path):
                risky.append(full_path)
        return risky

    def _is_non_recycle_friendly_path(self, full_path):
        if not full_path:
            return False
        if os.name != 'nt':
            return False
        # UNC 网络路径通常不走本地回收站
        if full_path.startswith("\\\\"):
            return True
        drive, _ = os.path.splitdrive(full_path)
        if not drive:
            return False
        root = drive + "\\"
        drive_type = self._get_windows_drive_type(root)
        # DRIVE_FIXED=3，其它类型(可移动/网络/CD等)都标记为高风险
        return drive_type not in (0, 1, 3)

    def _get_windows_drive_type(self, root):
        try:
            return int(ctypes.windll.kernel32.GetDriveTypeW(root))
        except (AttributeError, OSError, ValueError):
            return 0

def get_feature():
    """返回功能的元信息"""
    return {
        'name': FeatureBWidget.feature_name,
        'widget': FeatureBWidget,
        'category': '工具集',
        'icon': 'assets/icons/video_filter.png'
    }
