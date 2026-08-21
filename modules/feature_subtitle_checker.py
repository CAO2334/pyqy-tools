from __future__ import annotations

from collections import deque
import json
import os
import shutil
import subprocess
import tempfile
import threading

from PyQt6.QtCore import (
    QAbstractTableModel,
    QMimeData,
    QModelIndex,
    QObject,
    QSortFilterProxyModel,
    Qt,
    QThread,
    QTimer,
    QUrl,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QColor, QDrag
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .config_manager import CACHE_DIR, StateManager


VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".m4v", ".ts", ".m2ts",
    ".mts", ".webm", ".mpg", ".mpeg", ".rm", ".rmvb", ".vob", ".3gp", ".f4v",
    ".m2v", ".ogv", ".divx", ".asf", ".tp", ".trp", ".dvr-ms",
})
AUDIO_EXTENSIONS = frozenset({
    ".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".oga", ".opus", ".wma",
    ".mka", ".ape", ".ac3", ".dts", ".aif", ".aiff", ".amr", ".wv", ".tak",
    ".tta",
})
# “所有种类的字幕都算存在”：常见 + 少见的外挂字幕扩展名。
SUBTITLE_EXTENSIONS = frozenset({
    ".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".vtt", ".ttml", ".dfxp",
    ".smi", ".sami", ".stl", ".rt", ".usf", ".sbv", ".scc", ".mks", ".lrc",
    ".aqt", ".jss", ".psb", ".slt", ".spu", ".son",
})

COLUMN_COUNT = 7
COLUMN_NAME = 0
COLUMN_KIND = 1
COLUMN_SIZE = 2
COLUMN_STATE = 3
COLUMN_SOURCE = 4
COLUMN_SUBTITLES = 5
COLUMN_PATH = 6

STATE_HAS = "有字幕"
STATE_MISSING = "无字幕"
SOURCE_EXTERNAL = "外挂"
SOURCE_EMBEDDED = "内嵌"
SOURCE_BOTH = "外挂+内嵌"
SOURCE_NONE = "无"

STATE_FILTER_ALL = "全部"
STATE_FILTER_HAS = "仅有字幕"
STATE_FILTER_MISSING = "缺失字幕"

MISSING_ROW_BACKGROUND = QColor("#FDE9E9")
RESULT_SNAPSHOT_VERSION = 1
SUBTITLE_CHECKER_RESULT_FILE = os.path.join(CACHE_DIR, "subtitle_checker_results.json")


# ---------------------------------------------------------------------------
# 纯函数：文件类型判断 / 外挂字幕匹配 / ffprobe 内嵌字幕检测
# ---------------------------------------------------------------------------

def media_kind(path: str) -> str | None:
    """返回 'video' / 'audio'；非媒体文件返回 None。"""
    extension = os.path.splitext(path)[1].lower()
    if extension in VIDEO_EXTENSIONS:
        return "video"
    if extension in AUDIO_EXTENSIONS:
        return "audio"
    return None


def is_video_file(path: str) -> bool:
    return media_kind(path) == "video"


def is_audio_file(path: str) -> bool:
    return media_kind(path) == "audio"


def is_subtitle_file(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in SUBTITLE_EXTENSIONS


def build_subtitle_index(subtitle_paths):
    """以字幕文件主名（点号前首段）建索引，便于大目录下快速匹配。"""
    index = {}
    for path in subtitle_paths:
        stem = os.path.splitext(os.path.basename(path))[0].lower()
        base = stem.split(".")[0]
        index.setdefault(base, []).append((stem, path))
    return index


def match_external_subtitles(media_path: str, subtitle_index) -> list:
    """返回与媒体同名的外挂字幕（允许语言后缀，如 movie.zh-cn.srt）。"""
    base = os.path.splitext(os.path.basename(media_path))[0].lower()
    matches = []
    for stem, path in subtitle_index.get(base, ()):
        if stem == base or stem.startswith(base + "."):
            matches.append(path)
    return sorted(set(matches))


def build_ffprobe_subtitle_command(ffprobe_path: str, media_path: str) -> list:
    return [
        ffprobe_path,
        "-v", "error",
        "-select_streams", "s",
        "-show_entries", "stream=index,codec_name",
        "-of", "csv=p=0",
        media_path,
    ]


def parse_ffprobe_subtitle_output(output: str) -> bool:
    """ffprobe 输出非空即代表存在字幕流。"""
    return bool(output and output.strip())


def has_embedded_subtitles(ffprobe_path, media_path: str, timeout: int = 20):
    """
    用 ffprobe 检查容器内嵌字幕流。
    返回 True/False；探测失败（工具缺失、文件损坏、超时）返回 None。
    """
    if not ffprobe_path or not os.path.isfile(media_path):
        return None
    command = build_ffprobe_subtitle_command(ffprobe_path, media_path)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
    except Exception:
        return None
    if process.returncode != 0:
        return None
    return parse_ffprobe_subtitle_output(process.stdout)


def classify_subtitle_state(external_matches, embedded_flag):
    """汇总外挂/内嵌情况，返回 (状态, 来源, 匹配到的外挂字幕列表)。"""
    has_external = bool(external_matches)
    if has_external and embedded_flag:
        return STATE_HAS, SOURCE_BOTH, list(external_matches)
    if has_external:
        return STATE_HAS, SOURCE_EXTERNAL, list(external_matches)
    if embedded_flag:
        return STATE_HAS, SOURCE_EMBEDDED, []
    return STATE_MISSING, SOURCE_NONE, []


def build_result_row(media_path: str, state: str, source: str, subtitle_files) -> dict:
    try:
        size_mb = os.path.getsize(media_path) / (1024.0 * 1024.0)
    except OSError:
        size_mb = 0.0
    return {
        "name": os.path.basename(media_path),
        "kind": "视频" if media_kind(media_path) == "video" else "音频",
        "size_mb": size_mb,
        "state": state,
        "source": source,
        "subtitle_files": "；".join(subtitle_files) if subtitle_files else "",
        "path": os.path.normpath(media_path),
    }


def normalize_result_row(row) -> dict:
    if not isinstance(row, dict):
        return {
            "name": "", "kind": "", "size_mb": 0.0, "state": STATE_MISSING,
            "source": SOURCE_NONE, "subtitle_files": "", "path": "",
        }
    return {
        "name": str(row.get("name") or ""),
        "kind": str(row.get("kind") or ""),
        "size_mb": float(row.get("size_mb") or 0.0),
        "state": (
            str(row.get("state"))
            if str(row.get("state")) in (STATE_HAS, STATE_MISSING)
            else STATE_MISSING
        ),
        "source": str(row.get("source") or SOURCE_NONE),
        "subtitle_files": str(row.get("subtitle_files") or ""),
        "path": str(row.get("path") or ""),
    }


def normalize_result_rows(rows) -> list:
    if not isinstance(rows, list):
        return []
    return [normalize_result_row(row) for row in rows]


def build_result_snapshot(folder_path: str, include_audio: bool, rows) -> dict:
    return {
        "version": RESULT_SNAPSHOT_VERSION,
        "folder_path": os.path.normpath(folder_path) if folder_path else "",
        "include_audio": bool(include_audio),
        "rows": normalize_result_rows(rows),
    }


def save_result_snapshot_file(snapshot, path=SUBTITLE_CHECKER_RESULT_FILE) -> None:
    """原子写入结果快照，避免中途崩溃损坏文件。"""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.",
        suffix=".tmp",
        dir=directory,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(snapshot, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass


def load_result_snapshot_file(path=SUBTITLE_CHECKER_RESULT_FILE):
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as stream:
            data = json.load(stream)
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        return None
    return data


def rows_from_result_snapshot(snapshot) -> list:
    if not isinstance(snapshot, dict):
        return []
    return normalize_result_rows(snapshot.get("rows", []))


# ---------------------------------------------------------------------------
# 后台扫描任务
# ---------------------------------------------------------------------------

class SubtitleScanWorker(QObject):
    progress_update = pyqtSignal(str)
    row_found = pyqtSignal(dict)
    scan_summary = pyqtSignal(dict)
    finished = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, folder_path: str, include_audio: bool, ffprobe_path):
        super().__init__()
        self.folder_path = folder_path
        self.include_audio = include_audio
        self.ffprobe_path = ffprobe_path
        self._stop_event = threading.Event()

    def request_stop(self):
        self._stop_event.set()

    @pyqtSlot()
    def run(self):
        try:
            media_files, subtitle_files = self._collect_files()
            if self._stop_event.is_set():
                self.finished.emit("已停止")
                return

            subtitle_index = build_subtitle_index(subtitle_files)
            total = len(media_files)
            has_count = 0
            missing_count = 0
            probe_failed = 0

            for position, media in enumerate(media_files, 1):
                if self._stop_event.is_set():
                    self.finished.emit(f"已停止（已完成 {position - 1}/{total}）")
                    return

                external_matches = match_external_subtitles(media, subtitle_index)
                embedded = False
                if not external_matches and self.ffprobe_path:
                    embedded = has_embedded_subtitles(self.ffprobe_path, media)
                if embedded is None:
                    probe_failed += 1
                    embedded = False

                state, source, subs = classify_subtitle_state(external_matches, embedded)
                if state == STATE_HAS:
                    has_count += 1
                else:
                    missing_count += 1

                self.row_found.emit(build_result_row(media, state, source, subs))
                if position % 50 == 0 or position == total:
                    self.progress_update.emit(f"正在检测 {position}/{total} …")

            self.scan_summary.emit({
                "total": total,
                "has": has_count,
                "missing": missing_count,
                "probe_failed": probe_failed,
                "ffprobe_available": bool(self.ffprobe_path),
            })
            self.finished.emit("检测完成")
        except Exception as exc:
            self.error.emit(str(exc))
            self.finished.emit(f"检测失败：{exc}")

    def _collect_files(self):
        media_files = []
        subtitle_files = []
        for root, _dirs, names in os.walk(self.folder_path):
            if self._stop_event.is_set():
                break
            for name in names:
                full_path = os.path.join(root, name)
                try:
                    if not os.path.isfile(full_path):
                        continue
                    extension = os.path.splitext(name)[1].lower()
                    if extension in SUBTITLE_EXTENSIONS:
                        subtitle_files.append(full_path)
                    elif extension in VIDEO_EXTENSIONS or (
                        self.include_audio and extension in AUDIO_EXTENSIONS
                    ):
                        media_files.append(full_path)
                except OSError:
                    continue
        return sorted(media_files), sorted(subtitle_files)


# ---------------------------------------------------------------------------
# 结果表格模型 / 过滤代理
# ---------------------------------------------------------------------------

class SubtitleResultTableModel(QAbstractTableModel):
    headers = [
        "文件名", "类型", "大小 (MB)", "字幕状态", "字幕来源", "字幕文件", "完整路径",
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else COLUMN_COUNT

    def flags(self, index):
        # 允许把结果行拖出到外部程序（如格式工坊）。
        return super().flags(index) | Qt.ItemFlag.ItemIsDragEnabled

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self.rows)):
            return None
        row = self.rows[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            values = (
                row.get("name", ""),
                row.get("kind", ""),
                round(float(row.get("size_mb") or 0.0), 2),
                row.get("state", ""),
                row.get("source", ""),
                row.get("subtitle_files", ""),
                row.get("path", ""),
            )
            return values[column]
        if role == Qt.ItemDataRole.UserRole:
            return row.get("path") if column == COLUMN_PATH else row
        if role == Qt.ItemDataRole.BackgroundRole and column == COLUMN_STATE:
            if row.get("state") == STATE_MISSING:
                return MISSING_ROW_BACKGROUND
        if role == Qt.ItemDataRole.TextAlignmentRole and column == COLUMN_SIZE:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self.headers):
                return self.headers[section]
        return super().headerData(section, orientation, role)

    def append_rows(self, rows):
        if not rows:
            return
        first = len(self.rows)
        self.beginInsertRows(QModelIndex(), first, first + len(rows) - 1)
        self.rows.extend(rows)
        self.endInsertRows()

    def clear(self):
        if not self.rows:
            return
        self.beginResetModel()
        self.rows.clear()
        self.endResetModel()

    def row_data(self, source_row):
        if 0 <= source_row < len(self.rows):
            return self.rows[source_row]
        return None


class SubtitleFilterProxy(QSortFilterProxyModel):
    """按字幕状态过滤，并保持排序。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._state_filter = STATE_FILTER_ALL

    def set_state_filter(self, value):
        self._state_filter = value
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row, source_parent):
        if self._state_filter == STATE_FILTER_ALL:
            return True
        source_model = self.sourceModel()
        if source_model is None:
            return True
        index = source_model.index(source_row, COLUMN_STATE)
        state = source_model.data(index, Qt.ItemDataRole.DisplayRole)
        if self._state_filter == STATE_FILTER_HAS:
            return state == STATE_HAS
        if self._state_filter == STATE_FILTER_MISSING:
            return state == STATE_MISSING
        return True


class SubtitleDragDropTable(QTableView):
    """
    支持把结果行拖出到外部程序；也支持拖入一个文件夹作为扫描目录。
    """
    folder_dropped = pyqtSignal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setAcceptDrops(True)

    def startDrag(self, supportedActions):
        """向外拖拽选中的媒体文件；未选中时直接拖当前行。"""
        selection_model = self.selectionModel()
        if selection_model is None:
            return

        model = self.model()
        selected_rows = selection_model.selectedRows()
        if not selected_rows:
            current = self.currentIndex()
            if not current.isValid():
                return
            selected_rows = [current]

        paths = set()
        for selected_index in selected_rows:
            path_index = model.index(selected_index.row(), COLUMN_PATH)
            path = model.data(path_index, Qt.ItemDataRole.UserRole)
            if path and os.path.exists(path):
                paths.add(path)
        if not paths:
            return

        mime_data = QMimeData()
        mime_data.setUrls([QUrl.fromLocalFile(path) for path in sorted(paths)])
        drag = QDrag(self)
        drag.setMimeData(mime_data)
        drag.exec(Qt.DropAction.CopyAction)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        if event.source() == self:
            event.ignore()
            return
        if not event.mimeData().hasUrls():
            event.ignore()
            return
        for url in event.mimeData().urls():
            folder = url.toLocalFile()
            if folder and os.path.isdir(folder):
                self.folder_dropped.emit(os.path.normpath(folder))
                event.accept()
                return
        event.ignore()


# ---------------------------------------------------------------------------
# 主界面组件
# ---------------------------------------------------------------------------

class FeatureSubtitleCheckerWidget(QWidget):
    feature_name = "字幕检测"

    def __init__(self):
        super().__init__()
        self._is_running = False
        self._worker = None
        self._thread = None
        self._pending_rows = deque()
        self._summary = {
            "total": 0,
            "has": 0,
            "missing": 0,
            "probe_failed": 0,
            "ffprobe_available": False,
        }
        self._build_ui()

        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(150)
        self._flush_timer.timeout.connect(self._flush_pending_rows)
        self._load_last_results()

    def _build_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(10)

        # --- 顶部：目录选择与扫描控制 ---
        folder_row = QHBoxLayout()
        folder_row.setSpacing(8)
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("选择要检测的大文件夹（递归扫描全部子目录）")
        self.folder_edit.setClearButtonEnabled(True)
        browse_btn = QPushButton("浏览…")
        browse_btn.clicked.connect(self._choose_folder)
        self.include_audio_check = QCheckBox("包含音频文件")
        self.include_audio_check.setChecked(True)
        self.include_audio_check.setToolTip("取消勾选后只检测视频文件")
        self.scan_btn = QPushButton("开始检测")
        self.scan_btn.clicked.connect(self._start_scan)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop_scan)
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(browse_btn)
        folder_row.addWidget(self.include_audio_check)
        folder_row.addWidget(self.scan_btn)
        folder_row.addWidget(self.stop_btn)
        main_layout.addLayout(folder_row)

        # --- 过滤与统计 ---
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        filter_row.addWidget(QLabel("显示:"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItem(STATE_FILTER_ALL)
        self.filter_combo.addItem(STATE_FILTER_HAS)
        self.filter_combo.addItem(STATE_FILTER_MISSING)
        self.filter_combo.currentTextChanged.connect(self._on_filter_changed)
        filter_row.addWidget(self.filter_combo)
        filter_row.addStretch(1)
        self.summary_label = QLabel("尚未检测")
        filter_row.addWidget(self.summary_label)
        main_layout.addLayout(filter_row)

        # --- 结果表格 ---
        table_frame = QFrame()
        table_layout = QVBoxLayout(table_frame)
        table_layout.setContentsMargins(1, 1, 1, 1)
        self.result_model = SubtitleResultTableModel(self)
        self.result_proxy = SubtitleFilterProxy(self)
        self.result_proxy.setSourceModel(self.result_model)
        self.result_table = SubtitleDragDropTable()
        self.result_table.setModel(self.result_proxy)
        self.result_table.folder_dropped.connect(self._set_folder)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setSortingEnabled(True)
        self.result_table.setAlternatingRowColors(False)
        self.result_table.setShowGrid(False)
        header = self.result_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(80)
        header.resizeSection(COLUMN_NAME, 260)
        header.resizeSection(COLUMN_KIND, 60)
        header.resizeSection(COLUMN_SIZE, 90)
        header.resizeSection(COLUMN_STATE, 90)
        header.resizeSection(COLUMN_SOURCE, 100)
        header.resizeSection(COLUMN_SUBTITLES, 240)
        header.resizeSection(COLUMN_PATH, 320)
        table_layout.addWidget(self.result_table)
        main_layout.addWidget(table_frame, 1)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: #666;")
        main_layout.addWidget(self.status_label)

    def _choose_folder(self):
        last_path = StateManager().get_last_path("subtitle_checker_folder")
        folder = QFileDialog.getExistingDirectory(
            self, "选择要检测的文件夹", last_path or ""
        )
        if not folder:
            return
        self._set_folder(folder)

    def _set_folder(self, folder):
        if not folder:
            return
        self.folder_edit.setText(os.path.normpath(folder))
        StateManager().set_last_path("subtitle_checker_folder", folder)

    def _start_scan(self):
        if self._is_running:
            return
        folder = self.folder_edit.text().strip()
        if not folder or not os.path.isdir(folder):
            QMessageBox.warning(self, "提示", "请先选择有效的文件夹。")
            return

        self._is_running = True
        self._pending_rows.clear()
        self.result_model.clear()
        self._summary = {
            "total": 0,
            "has": 0,
            "missing": 0,
            "probe_failed": 0,
            "ffprobe_available": False,
        }
        self._update_summary_label()
        self.scan_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

        ffprobe_path = shutil.which("ffprobe")
        if not ffprobe_path:
            self.update_status("未找到 ffprobe，将只检测外挂字幕文件（内嵌字幕无法检测）", error=True)

        self._worker = SubtitleScanWorker(
            folder, self.include_audio_check.isChecked(), ffprobe_path
        )
        self._thread = QThread(self)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.row_found.connect(self._on_row_found)
        self._worker.progress_update.connect(self._on_progress)
        self._worker.scan_summary.connect(self._on_scan_summary)
        self._worker.finished.connect(self._on_finished)
        self._worker.finished.connect(self._thread.quit)
        self._worker.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._thread.deleteLater)
        self._thread.start()
        self.update_status("正在收集文件…")

    def _stop_scan(self):
        if self._worker is not None:
            self._worker.request_stop()

    def _on_row_found(self, row):
        self._pending_rows.append(row)
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_pending_rows(self):
        if not self._pending_rows:
            self._flush_timer.stop()
            return
        batch_size = min(len(self._pending_rows), 500)
        batch = [self._pending_rows.popleft() for _ in range(batch_size)]
        self.result_model.append_rows(batch)

    def _on_progress(self, message):
        self.update_status(message)

    def _on_scan_summary(self, summary):
        self._summary.update(summary or {})

    def _on_finished(self, message):
        self._flush_pending_rows()
        self._is_running = False
        self.scan_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self._update_summary_label()
        self._save_last_results()
        if message and message != "检测完成":
            self.update_status(message, error=message.startswith("已停止") or message.startswith("检测失败"))
        else:
            note = ""
            if not self._summary.get("ffprobe_available"):
                note = "（未找到 ffprobe，内嵌字幕未检测）"
            self.update_status(f"检测完成{note}")

    def _on_filter_changed(self, _text):
        self.result_proxy.set_state_filter(self.filter_combo.currentText())

    def _update_summary_label(self):
        total = self._summary.get("total", 0)
        has = self._summary.get("has", 0)
        missing = self._summary.get("missing", 0)
        if total:
            self.summary_label.setText(
                f"总计 {total} 项 · 有字幕 {has} · 无字幕 {missing}"
            )
        else:
            self.summary_label.setText("尚未检测")

    def update_status(self, message, *, error=False):
        if hasattr(self, "status_label"):
            self.status_label.setText(message)
            self.status_label.setStyleSheet(
                "color: #C62828;" if error else "color: #666;"
            )

    def _load_last_results(self):
        """恢复上一次扫描结果。"""
        snapshot = load_result_snapshot_file(SUBTITLE_CHECKER_RESULT_FILE)
        if not snapshot:
            return
        rows = rows_from_result_snapshot(snapshot)
        if not rows:
            return
        self.result_model.clear()
        self.result_model.append_rows(rows)
        folder = snapshot.get("folder_path") or ""
        if folder:
            self.folder_edit.setText(folder)
        include_audio = snapshot.get("include_audio", True)
        self.include_audio_check.setChecked(bool(include_audio))
        has_count = sum(1 for row in rows if row.get("state") == STATE_HAS)
        self._summary = {
            "total": len(rows),
            "has": has_count,
            "missing": len(rows) - has_count,
            "probe_failed": 0,
            "ffprobe_available": True,
        }
        self._update_summary_label()
        self.update_status(f"已恢复上次结果（共 {len(rows)} 项）")

    def _save_last_results(self):
        """自动保存当前结果，供下次打开恢复。"""
        if not getattr(self, "result_model", None):
            return
        snapshot = build_result_snapshot(
            folder_path=self.folder_edit.text().strip(),
            include_audio=self.include_audio_check.isChecked(),
            rows=self.result_model.rows,
        )
        try:
            save_result_snapshot_file(snapshot, SUBTITLE_CHECKER_RESULT_FILE)
        except Exception as exc:
            self.update_status(f"自动保存失败：{exc}", error=True)

    def closeEvent(self, event):
        if self._is_running and self._worker is not None:
            self._worker.request_stop()
        self._save_last_results()
        super().closeEvent(event)


def get_feature():
    """返回功能的元信息"""
    return {
        "name": FeatureSubtitleCheckerWidget.feature_name,
        "widget": FeatureSubtitleCheckerWidget,
        "category": "工具集",
        "icon": "assets/icons/subtitle_checker.png",
    }
