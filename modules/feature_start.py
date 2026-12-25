from __future__ import annotations

from collections import deque
import json
import os
import shutil
import subprocess
import tempfile
import time

from PyQt6.QtCore import QFileInfo, QSize, QThread, QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QDesktopServices, QDragEnterEvent, QDropEvent, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QFileDialog,
    QFileIconProvider,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QApplication,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from .config_manager import CACHE_DIR, LAUNCHER_CONFIG_FILE, StateManager
from .metadata.favicon_provider import (
    FAVICON_CACHE_TTL_SECONDS,
    favicon_cache_is_fresh,
    fetch_favicon_png,
)
from .shell_gateway import ShellGateway


CONFIG_VERSION = 2
DEFAULT_APPS = [
    {"name": "记事本", "path": "notepad.exe"},
    {"name": "计算器", "path": "calc.exe"},
    {"name": "画图", "path": "mspaint.exe"},
    {"name": "任务管理器", "path": "taskmgr.exe"},
    {"name": "CMD", "path": "cmd.exe"},
    {"name": "注册表", "path": "regedit.exe"},
]
DEFAULT_BOOKMARKS = [
    {"name": "百度", "url": "https://www.baidu.com"},
    {"name": "Google", "url": "https://www.google.com"},
    {"name": "GitHub", "url": "https://github.com"},
]
CONSOLE_PROGRAMS = {"cmd.exe", "powershell.exe", "pwsh.exe"}
# 一键启动可识别的“应用”后缀：.exe 直接启动进程，
# 其余脚本/快捷方式（.bat/.cmd/.lnk/.vbs 等）保持系统双击（ShellExecute）语义；
# .ps1 直接交给 PowerShell 执行。
APP_EXTENSIONS = {".exe", ".bat", ".cmd", ".lnk", ".vbs", ".ps1"}
SCRIPT_EXTENSIONS = APP_EXTENSIONS - {".exe"}
POWERSHELL_COMMANDS = ("pwsh", "powershell")
MAX_BATCH_FILE_BYTES = 256 * 1024


def normalize_local_path(path: str) -> str:
    value = os.fspath(path).strip() if isinstance(path, (str, os.PathLike)) else ""
    if not value:
        return ""
    if os.path.isabs(value) or os.path.dirname(value):
        return os.path.normpath(value)
    return value


def local_path_key(path: str) -> str:
    value = normalize_local_path(path)
    if not value:
        return ""
    if os.path.isabs(value) or os.path.dirname(value):
        return os.path.normcase(os.path.abspath(value))
    return os.path.normcase(value)


def normalize_bookmark_url(value: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    url = QUrl.fromUserInput(text)
    scheme = url.scheme().lower()
    if (
        not url.isValid()
        or scheme not in {"http", "https"}
        or not url.host()
        or url.userName()
        or url.password()
    ):
        return ""
    url.setScheme(scheme)
    url.setHost(url.host().lower())
    return bytes(url.toEncoded()).decode("ascii")


def _validated_named_paths(values, *, item_type: str | None = None) -> tuple[list[dict], int]:
    if not isinstance(values, list):
        return [], 1
    result: list[dict] = []
    seen: set[str] = set()
    skipped = 0
    for raw in values:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        name = raw.get("name", "")
        path = normalize_local_path(raw.get("path", ""))
        if not isinstance(name, str) or not name.strip() or not path:
            skipped += 1
            continue
        key = local_path_key(path)
        if key in seen:
            skipped += 1
            continue
        entry = {"name": name.strip(), "path": path}
        if item_type is not None:
            stored_type = raw.get("type", item_type)
            entry["type"] = stored_type if stored_type in {"file", "folder"} else item_type
        result.append(entry)
        seen.add(key)
    return result, skipped


def _validated_bookmarks(values) -> tuple[list[dict], int]:
    if not isinstance(values, list):
        return [], 1
    result: list[dict] = []
    seen: set[str] = set()
    skipped = 0
    for raw in values:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        name = raw.get("name", "")
        url = normalize_bookmark_url(raw.get("url", ""))
        if not isinstance(name, str) or not name.strip() or not url or url in seen:
            skipped += 1
            continue
        result.append({"name": name.strip(), "url": url})
        seen.add(url)
    return result, skipped


def validate_launcher_config(data) -> tuple[dict, int, bool]:
    """Validate current and legacy launcher data without raising on bad entries."""
    migrated = not isinstance(data, dict) or data.get("version") != CONFIG_VERSION
    if isinstance(data, list):
        raw_apps = data
        raw_folders = []
        raw_bookmarks = DEFAULT_BOOKMARKS
    elif isinstance(data, dict):
        raw_apps = data.get("apps", DEFAULT_APPS)
        raw_folders = data.get("folders", [])
        raw_bookmarks = data.get("bookmarks", DEFAULT_BOOKMARKS)
    else:
        raw_apps = DEFAULT_APPS
        raw_folders = []
        raw_bookmarks = DEFAULT_BOOKMARKS

    apps, skipped_apps = _validated_named_paths(raw_apps)
    folders, skipped_folders = _validated_named_paths(raw_folders, item_type="folder")
    bookmarks, skipped_bookmarks = _validated_bookmarks(raw_bookmarks)
    return (
        {
            "version": CONFIG_VERSION,
            "apps": apps,
            "folders": folders,
            "bookmarks": bookmarks,
        },
        skipped_apps + skipped_folders + skipped_bookmarks,
        migrated,
    )


def atomic_write_json(path: str, data: dict) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(prefix=".launcher-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass


def build_launch_spec(path: str, resolver=shutil.which) -> dict | None:
    value = normalize_local_path(path)
    if not value:
        return None
    if not os.path.exists(value):
        resolved = resolver(value)
        if not resolved:
            return None
        value = os.path.normpath(resolved)

    absolute = os.path.abspath(value)
    cwd = absolute if os.path.isdir(absolute) else os.path.dirname(absolute)
    extension = os.path.splitext(absolute)[1].lower()
    if os.path.isdir(absolute) or extension not in APP_EXTENSIONS:
        return {"kind": "startfile", "path": absolute, "cwd": cwd}
    if extension == ".ps1":
        program = None
        for candidate in POWERSHELL_COMMANDS:
            resolved = resolver(candidate)
            if resolved:
                program = os.path.normpath(resolved)
                break
        if not program:
            program = "powershell.exe"
        return {
            "kind": "process",
            "program": program,
            "args": [
                program,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                absolute,
            ],
            "cwd": cwd,
            "creationflags": getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            "shell": False,
        }
    if extension in SCRIPT_EXTENSIONS:
        return {"kind": "startfile", "path": absolute, "cwd": cwd}

    creationflags = 0
    if os.path.basename(absolute).lower() in CONSOLE_PROGRAMS:
        creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    return {
        "kind": "process",
        "program": absolute,
        "args": [absolute],
        "cwd": cwd,
        "creationflags": creationflags,
        "shell": False,
    }


# Ensure cache directory exists
os.makedirs(CACHE_DIR, exist_ok=True)

# Favicon 缓存目录
FAVICON_CACHE_DIR = os.path.join(CACHE_DIR, '_favicons')
os.makedirs(FAVICON_CACHE_DIR, exist_ok=True)


class FaviconDownloader(QThread):
    """后台下载网站 favicon 的线程"""
    favicon_downloaded = pyqtSignal(str, str)  # url, local_path
    download_failed = pyqtSignal(str, str)

    def __init__(self, url, save_path):
        super().__init__()
        self.url = url
        self.save_path = save_path
        self.cancelled = False
        self.succeeded = False

    def run(self):
        try:
            fetch_favicon_png(self.url, self.save_path, self.isInterruptionRequested)
            if not self.isInterruptionRequested():
                self.succeeded = True
                self.favicon_downloaded.emit(self.url, self.save_path)
            else:
                self.cancelled = True
        except InterruptedError:
            self.cancelled = True
            return
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.download_failed.emit(self.url, str(exc))

class FeatureStartWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        # --- 初始化数据 ---
        self._favicon_threads = []
        self._pending_favicon_downloads = deque()
        self._active_favicon_urls = set()
        self._max_favicon_threads = 4
        self._downloads_enabled = True
        self._closing = False
        self._icon_load_queue = deque()
        self._queued_icon_paths = set()
        self._app_item_cache = {}
        self._bookmark_item_cache = {}
        self._folder_item_cache = {}
        self._file_icon_provider = QFileIconProvider()
        self._default_app_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self._default_net_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_DriveNetIcon)
        self.config_file = LAUNCHER_CONFIG_FILE
        self.legacy_config_file = os.path.join(CACHE_DIR, 'launcher_apps.json')
        self._initial_status_message = ""
        self.apps = []
        self.folders = []
        self.load_data()

        # --- 主布局 (水平布局：左侧栏 + 右侧内容) ---
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. 左侧导航栏
        self.side_menu = QListWidget()
        self.side_menu.setFixedWidth(180)  # 固定左侧宽度
        self.side_menu.setFrameShape(QFrame.Shape.NoFrame)
        # 美化左侧菜单样式
        self.side_menu.setStyleSheet("""
            QListWidget {
                background-color: #F5F5F5;
                outline: none;
                padding-top: 10px;
                border-right: 1px solid #E0E0E0;
            }
            QListWidget::item {
                height: 50px;
                padding-left: 15px;
                color: #555;
                font-size: 14px;
                border-left: 4px solid transparent;
            }
            QListWidget::item:hover {
                background-color: #E0E0E0;
            }
            QListWidget::item:selected {
                background-color: #FFFFFF;
                color: #2196F3;
                border-left: 4px solid #2196F3;
                font-weight: bold;
            }
        """)

        # 添加导航项
        nav_items = [
            ("应用程序", "SP_DesktopIcon"),
            ("常用网址", "SP_DriveNetIcon"),
            ("文件夹/文件", "SP_DirIcon")
        ]

        for name, icon_name in nav_items:
            item = QListWidgetItem(name)
            icon = self.style().standardIcon(getattr(QStyle.StandardPixmap, icon_name))
            item.setIcon(icon)
            self.side_menu.addItem(item)

        main_layout.addWidget(self.side_menu)

        # 2. 右侧堆叠窗口 (用来切换显示不同页面)
        self.content_stack = QStackedWidget()
        right_panel = QVBoxLayout()
        right_panel.setContentsMargins(0, 0, 0, 0)
        right_panel.setSpacing(0)
        right_panel.addWidget(self.content_stack, 1)
        self.status_label = QLabel("")
        self.status_label.setContentsMargins(12, 5, 12, 5)
        self.status_label.setStyleSheet("color: #666; border-top: 1px solid #E8E8E8;")
        right_panel.addWidget(self.status_label)
        main_layout.addLayout(right_panel, 1)

        # --- 创建三个功能页面 ---
        self.page_apps = self.create_apps_page()
        self.page_bookmarks = self.create_bookmarks_page()
        self.page_folders = self.create_folders_page()

        self.content_stack.addWidget(self.page_apps)
        self.content_stack.addWidget(self.page_bookmarks)
        self.content_stack.addWidget(self.page_folders)

        # --- 信号连接：点击左侧切换右侧 ---
        self.side_menu.currentRowChanged.connect(self.content_stack.setCurrentIndex)

        # 默认选中第一项
        self.side_menu.setCurrentRow(0)

        self._icon_timer = QTimer(self)
        self._icon_timer.setInterval(10)
        self._icon_timer.timeout.connect(self._process_icon_queue)

        # 初始刷新列表
        self.refresh_apps_list()
        self.refresh_bookmark_list()
        self.refresh_folder_list()
        if self._initial_status_message:
            self.update_status(self._initial_status_message)

    def hideEvent(self, event):
        super().hideEvent(event)
        self._downloads_enabled = False
        self._pending_favicon_downloads.clear()
        for thread in list(self._favicon_threads):
            if thread.isRunning():
                thread.requestInterruption()

    def showEvent(self, event):
        super().showEvent(event)
        if self._closing:
            return
        self._downloads_enabled = True
        if hasattr(self, "bookmark_list"):
            self.refresh_bookmark_list()
        self._start_pending_favicon_downloads()

    def closeEvent(self, event):
        self._closing = True
        self._downloads_enabled = False
        self._pending_favicon_downloads.clear()
        active_threads = list(self._favicon_threads)
        for thread in active_threads:
            if thread.isRunning():
                thread.requestInterruption()
        if any(thread.isRunning() for thread in active_threads):
            event.ignore()
            QTimer.singleShot(150, self.close)
            return
        super().closeEvent(event)

    def update_status(self, message: str, *, error: bool = False):
        if not hasattr(self, "status_label"):
            self._initial_status_message = message
            return
        color = "#C62828" if error else "#666"
        self.status_label.setStyleSheet(
            f"color: {color}; border-top: 1px solid #E8E8E8;"
        )
        self.status_label.setText(message)

    # --- 新增：构建应用程序页面的函数 ---
    def create_apps_page(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)

        # 头部
        header_layout = QHBoxLayout()
        header = QLabel("🚀 快速启动")
        header.setStyleSheet("font-size: 20px; color: #333; font-weight: bold;")

        add_btn = QPushButton("添加应用")
        add_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon))
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setStyleSheet("""
            QPushButton {
                background-color: #2196F3; color: white; border-radius: 6px;
                padding: 8px 16px; font-weight: bold; border: none;
            }
            QPushButton:hover { background-color: #1976D2; }
        """)
        add_btn.clicked.connect(self.add_new_app)

        header_layout.addWidget(header)
        header_layout.addStretch()
        header_layout.addWidget(add_btn)
        layout.addLayout(header_layout)

        # 列表
        self.app_list = QListWidget()
        self.app_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.app_list.setIconSize(QSize(48, 48))
        self.app_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.app_list.setSpacing(15)
        self.app_list.setMovement(QListWidget.Movement.Static)
        self.app_list.setFrameShape(QFrame.Shape.NoFrame)
        self.app_list.setStyleSheet("""
            QListWidget::item {
                background-color: white; border: 1px solid #EEE;
                border-radius: 10px; padding: 10px; color: #333;
            }
            QListWidget::item:hover {
                background-color: #F0F7FF; border-color: #90CAF9;
            }
        """)
        self.app_list.itemDoubleClicked.connect(self.launch_from_list)
        self.app_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.app_list.customContextMenuRequested.connect(self.show_app_context_menu)

        layout.addWidget(self.app_list)
        return widget

    # --- 新增：构建网址页面的函数 ---
    def create_bookmarks_page(self):
        widget = QWidget()
        widget.setStyleSheet("QWidget { background-color: #FFF; }")
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)

        # 头部
        header_layout = QHBoxLayout()
        header = QLabel("🔗 收藏网址")
        header.setStyleSheet("font-size: 20px; color: #333; font-weight: bold;")

        add_btn = QPushButton("添加网址")
        add_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton))
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setStyleSheet("""
            QPushButton {
                background-color: #9C27B0; color: white; border-radius: 6px;
                padding: 8px 16px; font-weight: bold; border: none;
            }
            QPushButton:hover { background-color: #7B1FA2; }
        """)
        add_btn.clicked.connect(self.add_new_bookmark)

        header_layout.addWidget(header)
        header_layout.addStretch()
        header_layout.addWidget(add_btn)
        layout.addLayout(header_layout)

        # 列表
        self.bookmark_list = QListWidget()
        self.bookmark_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.bookmark_list.setIconSize(QSize(32, 32))
        self.bookmark_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.bookmark_list.setSpacing(10)
        self.bookmark_list.setMovement(QListWidget.Movement.Static)
        self.bookmark_list.setFrameShape(QFrame.Shape.NoFrame)
        self.bookmark_list.setStyleSheet("""
            QListWidget::item {
                background-color: #FAFAFA; border: 1px solid #EEE;
                border-radius: 8px; padding: 8px;
            }
            QListWidget::item:hover {
                background-color: #F3E5F5; border-color: #CE93D8;
            }
        """)
        self.bookmark_list.itemDoubleClicked.connect(self.open_bookmark)
        self.bookmark_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.bookmark_list.customContextMenuRequested.connect(self.show_bookmark_context_menu)

        layout.addWidget(self.bookmark_list)
        return widget

    # --- 新增：构建文件夹页面的函数 ---
    def create_folders_page(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)

        # 头部
        header_layout = QHBoxLayout()
        header = QLabel("📂 收藏目录")
        header.setStyleSheet("font-size: 20px; color: #333; font-weight: bold;")

        btn_layout = QHBoxLayout()
        add_file_btn = QPushButton("加文件")
        add_file_btn.setStyleSheet(
            "background-color: #FF9800; color: white; border-radius: 4px; padding: 6px 12px; border:none;")
        add_file_btn.clicked.connect(self.add_new_file)

        add_folder_btn = QPushButton("加文件夹")
        add_folder_btn.setStyleSheet(
            "background-color: #4CAF50; color: white; border-radius: 4px; padding: 6px 12px; border:none;")
        add_folder_btn.clicked.connect(self.add_new_folder)

        header_layout.addWidget(header)
        header_layout.addStretch()
        header_layout.addWidget(add_file_btn)
        header_layout.addWidget(add_folder_btn)
        layout.addLayout(header_layout)

        # 列表
        self.folder_list = QListWidget()
        self.folder_list.setFrameShape(QFrame.Shape.NoFrame)
        self.folder_list.setAlternatingRowColors(True)
        self.folder_list.setStyleSheet("QListWidget { background: transparent; }")
        self.folder_list.itemDoubleClicked.connect(self.on_folder_double_clicked)

        layout.addWidget(self.folder_list)
        return widget

    def load_data(self):
        """从版本化 JSON 加载配置，并迁移旧缓存文件。"""
        source_path = self.config_file
        if not os.path.exists(source_path) and os.path.exists(self.legacy_config_file):
            source_path = self.legacy_config_file

        raw_data = None
        load_error = None
        if os.path.exists(source_path):
            try:
                with open(source_path, "r", encoding="utf-8") as stream:
                    raw_data = json.load(stream)
            except Exception as exc:
                load_error = exc
                backup_path = source_path + ".corrupt.bak"
                try:
                    if not os.path.exists(backup_path):
                        shutil.copy2(source_path, backup_path)
                except OSError:
                    pass

        config, skipped, migrated = validate_launcher_config(raw_data)
        self.apps = config["apps"]
        self.folders = config["folders"]
        self.bookmarks = config["bookmarks"]

        should_write = (
            not os.path.exists(self.config_file)
            or source_path != self.config_file
            or migrated
            or skipped > 0
            or load_error is not None
        )
        if should_write:
            try:
                atomic_write_json(self.config_file, config)
                if source_path == self.legacy_config_file and os.path.exists(source_path):
                    backup_path = source_path + ".migrated.bak"
                    if not os.path.exists(backup_path):
                        shutil.copy2(source_path, backup_path)
            except Exception as exc:
                load_error = load_error or exc

        messages = []
        if source_path == self.legacy_config_file:
            messages.append("已迁移旧版启动器配置")
        if skipped:
            messages.append(f"已跳过 {skipped} 条无效或重复数据")
        if load_error:
            messages.append(f"配置读取异常，已使用安全数据：{load_error}")
        self._initial_status_message = "；".join(messages)

    def save_data(self):
        """保存应用、文件夹和书签列表"""
        data, skipped, _migrated = validate_launcher_config({
            "version": CONFIG_VERSION,
            "apps": self.apps,
            "folders": self.folders,
            "bookmarks": getattr(self, "bookmarks", []),
        })
        self.apps = data["apps"]
        self.folders = data["folders"]
        self.bookmarks = data["bookmarks"]
        try:
            atomic_write_json(self.config_file, data)
            if skipped:
                self.update_status(f"保存时跳过了 {skipped} 条无效或重复数据")
            return True
        except Exception as exc:
            self.update_status(f"无法保存配置：{exc}", error=True)
            QMessageBox.warning(self, "错误", f"无法保存配置: {exc}")
            return False

    # 兼容旧代码调用
    def load_apps(self):
        self.load_data()

    def save_apps(self):
        self.save_data()

    def add_new_app(self):
        """手动添加应用程序"""
        filter_text = " ".join(f"*{ext}" for ext in sorted(APP_EXTENSIONS))
        file_path, _ = QFileDialog.getOpenFileName(
            self, "选择应用程序", "",
            f"可启动应用 ({filter_text});;All Files (*)"
        )
        if not file_path:
            return
        file_path = normalize_local_path(file_path)
        if any(local_path_key(app.get("path", "")) == local_path_key(file_path) for app in self.apps):
            QMessageBox.warning(self, "提示", "该应用已在列表中")
            return

        # 默认使用文件名作为应用名
        base_name = os.path.splitext(os.path.basename(file_path))[0]
        name, ok = QInputDialog.getText(self, "应用名称", "请输入显示名称:", text=base_name)

        if ok and name:
            self.apps.append({"name": name, "path": file_path})
            if self.save_data():
                self.refresh_apps_list()

    def remove_app(self, app_data):
        """移除应用"""
        if not isinstance(app_data, dict):
            QMessageBox.warning(self, "错误", "应用数据无效，无法移除。")
            return

        app_name = app_data.get('name', '未命名应用')
        reply = QMessageBox.question(self, "确认", f"确定要移除 '{app_name}' 吗？",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            if app_data in self.apps:
                self.apps.remove(app_data)
                self.save_data()
                self.refresh_apps_list()

    def show_app_context_menu(self, pos):
        item = self.app_list.itemAt(pos)
        if not item: return
        
        app_data = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu()
        open_folder_action = QAction("打开所在文件夹", self)
        open_folder_action.triggered.connect(lambda: self.open_app_folder(app_data))
        menu.addAction(open_folder_action)
        menu.addSeparator()
        remove_action = QAction("移除", self)
        remove_action.triggered.connect(lambda: self.remove_app(app_data))
        menu.addAction(remove_action)
        menu.exec(self.app_list.mapToGlobal(pos))

    def open_app_folder(self, app_data):
        """在文件管理器中打开启动项所在目录。"""
        if not isinstance(app_data, dict):
            return False

        raw_path = normalize_local_path(app_data.get("path", ""))
        if not raw_path:
            self.update_status("启动项路径为空。", error=True)
            return False

        target_path = raw_path
        if not os.path.exists(target_path):
            # 默认启动项（如 notepad.exe）可能只保存命令名，解析为系统
            # 可执行文件的绝对路径后再确定其所在目录。
            target_path = self._get_system_exe_path(raw_path) or raw_path
        target_path = normalize_local_path(target_path)
        if not target_path or not os.path.exists(target_path):
            message = f"找不到启动项，无法打开所在文件夹：\n{raw_path}"
            self.update_status(message, error=True)
            QMessageBox.warning(self, "打开失败", message)
            return False

        folder_path = target_path if os.path.isdir(target_path) else os.path.dirname(target_path)
        if not folder_path or not os.path.isdir(folder_path):
            message = f"找不到所在文件夹：\n{folder_path or target_path}"
            self.update_status(message, error=True)
            QMessageBox.warning(self, "打开失败", message)
            return False

        if not ShellGateway.open_folder(folder_path):
            QApplication.clipboard().setText(folder_path)
            message = "Explorer 暂时不可用，所在文件夹路径已复制到剪贴板。"
            self.update_status(message, error=True)
            QMessageBox.warning(self, "打开失败", f"{message}\n\n{folder_path}")
            return False

        self.update_status(f"已打开所在文件夹：{folder_path}")
        return True

    def launch_from_list(self, item):
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, dict) and 'path' in data:
            self.launch_app(data['path'])

    def refresh_apps_list(self):
        """刷新应用列表 (替换旧的 refresh_grid)"""
        self.app_list.setUpdatesEnabled(False)
        app_keys = []
        for app in self.apps:
            name = app.get("name", "Unknown")
            exe_file = app.get("path", "")
            if not exe_file:
                continue
            key = local_path_key(exe_file)
            app_keys.append(key)

            item = self._app_item_cache.get(key)
            if item is None:
                item = QListWidgetItem()
                item.setSizeHint(QSize(100, 90))
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
                item.setIcon(self._default_app_icon)
                self._app_item_cache[key] = item
                self._queue_app_icon(exe_file)

            if item.text() != name:
                item.setText(name)
            item.setData(Qt.ItemDataRole.UserRole, app)

            current_row = self.app_list.row(item)
            target_row = len(app_keys) - 1
            if current_row == -1:
                self.app_list.insertItem(target_row, item)
            elif current_row != target_row:
                moved = self.app_list.takeItem(current_row)
                self.app_list.insertItem(target_row, moved)

        stale_keys = set(self._app_item_cache.keys()) - set(app_keys)
        for key in stale_keys:
            item = self._app_item_cache.pop(key, None)
            if item is None:
                continue
            row = self.app_list.row(item)
            if row != -1:
                self.app_list.takeItem(row)
        self.app_list.setUpdatesEnabled(True)

    def _queue_app_icon(self, path):
        key = local_path_key(path)
        if not key or key in self._queued_icon_paths:
            return
        self._queued_icon_paths.add(key)
        self._icon_load_queue.append((key, path))
        if hasattr(self, "_icon_timer") and not self._icon_timer.isActive():
            self._icon_timer.start()

    def _process_icon_queue(self):
        processed = 0
        while self._icon_load_queue and processed < 3:
            key, path = self._icon_load_queue.popleft()
            self._queued_icon_paths.discard(key)
            item = self._app_item_cache.get(key)
            if item is not None:
                item.setIcon(self.get_exe_icon(path))
            processed += 1
        if not self._icon_load_queue:
            self._icon_timer.stop()
            
    # 保留旧方法名以防兼容性问题，但重定向
    def refresh_grid(self):
        self.refresh_apps_list()

    def _get_icon_cache_path(self, exe_path):
        """获取图标缓存路径"""
        import hashlib
        # 使用exe路径的hash作为文件名
        path_hash = hashlib.md5(exe_path.encode('utf-8')).hexdigest()[:16]
        # 图标存储目录 - 使用 data/cache/_persist_icons
        icons_dir = os.path.join(CACHE_DIR, '_persist_icons')
        os.makedirs(icons_dir, exist_ok=True)
        return os.path.join(icons_dir, f"{path_hash}.png")

    def _parse_bat_for_exe(self, bat_path):
        """解析 .bat/.cmd 文件，尝试找到它启动的 exe 文件"""
        if not bat_path or os.path.abspath(bat_path).startswith("\\\\"):
            return None
        try:
            # 尝试多种编码读取
            content = None
            for encoding in ['utf-8', 'gbk', 'cp936', 'latin-1']:
                try:
                    with open(bat_path, 'r', encoding=encoding, errors='ignore') as f:
                        content = f.read(MAX_BATCH_FILE_BYTES)
                    break
                except (OSError, UnicodeError):
                    continue

            if not content:
                return None

            import re
            bat_dir = os.path.dirname(os.path.abspath(bat_path))

            # 更全面的模式匹配
            # 1. start "" "%~dp0path\file.exe"
            # 2. start "" %~dp0path\file.exe
            # 3. "%~dp0path\file.exe"
            # 4. call "%~dp0path\file.exe"
            # 5. 直接路径 "C:\path\file.exe"
            patterns = [
                # start "" "%~dp0dist\BBchannel64\BBchannel.exe"
                r'start\s+(?:[""]\s*[""]\s*)?["""]?%~dp0([^"""\r\n]+\.exe)["""]?',
                # start "" "path\file.exe"
                r'start\s+[""]\s*[""]\s*["""]([^"""\r\n]+\.exe)["""]',
                # %~dp0dist\file.exe (不带引号)
                r'%~dp0([^\s"""\r\n]+\.exe)',
                # 绝对路径 "C:\path\file.exe"
                r'["""]([A-Za-z]:[^"""\r\n]+\.exe)["""]',
                # call 命令
                r'call\s+["""]?%~dp0([^"""\r\n]+\.exe)["""]?',
                r'call\s+["""]([^"""\r\n]+\.exe)["""]',
            ]

            found_exes = []
            for pattern in patterns:
                matches = re.findall(pattern, content, re.IGNORECASE | re.MULTILINE)
                for match in matches:
                    # 处理 %~dp0 已经被移除的情况
                    if os.path.isabs(match):
                        exe_path = match
                    else:
                        exe_path = os.path.join(bat_dir, match)

                    # 规范化路径
                    exe_path = os.path.normpath(exe_path)
                    if os.path.exists(exe_path) and exe_path not in found_exes:
                        found_exes.append(exe_path)

            # 返回第一个存在的 exe
            if found_exes:
                return found_exes[0]

        except Exception as e:
            print(f"Failed to parse bat/cmd file {bat_path}: {e}")

        return None

    def _get_system_exe_path(self, name):
        """获取系统程序的完整路径"""
        found = shutil.which(name)
        if found:
            return os.path.normpath(found)

        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        system32 = os.path.join(system_root, "System32")
        system_apps = {
            'notepad': os.path.join(system32, 'notepad.exe'),
            'notepad.exe': os.path.join(system32, 'notepad.exe'),
            'calc': os.path.join(system32, 'calc.exe'),
            'calc.exe': os.path.join(system32, 'calc.exe'),
            'calculator': os.path.join(system32, 'calc.exe'),
            'taskmgr': os.path.join(system32, 'Taskmgr.exe'),
            'taskmgr.exe': os.path.join(system32, 'Taskmgr.exe'),
            'cmd': os.path.join(system32, 'cmd.exe'),
            'cmd.exe': os.path.join(system32, 'cmd.exe'),
            'regedit': os.path.join(system_root, 'regedit.exe'),
            'regedit.exe': os.path.join(system_root, 'regedit.exe'),
            'explorer': os.path.join(system_root, 'explorer.exe'),
            'explorer.exe': os.path.join(system_root, 'explorer.exe'),
            'powershell': os.path.join(system32, 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
            'powershell.exe': os.path.join(system32, 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
            'mspaint': os.path.join(system32, 'mspaint.exe'),
            'mspaint.exe': os.path.join(system32, 'mspaint.exe'),
        }

        name_lower = name.lower()
        base_name = os.path.basename(name_lower)

        # 检查映射
        if base_name in system_apps:
            path = system_apps[base_name]
            if os.path.exists(path):
                return path

        return None

    def get_exe_icon(self, exe_path):
        """使用 Qt 文件图标提供器获取图标，优先读取本地 PNG 缓存。"""
        if not exe_path:
            return self._default_app_icon

        original_path = exe_path
        cache_path = self._get_icon_cache_path(original_path)
        if os.path.exists(cache_path):
            pixmap = QPixmap(cache_path)
            if not pixmap.isNull() and pixmap.width() > 1:
                return QIcon(pixmap)
            try:
                os.remove(cache_path)
            except OSError:
                pass

        actual_exe_path = exe_path
        if not os.path.exists(exe_path):
            system_path = self._get_system_exe_path(exe_path)
            if system_path:
                actual_exe_path = system_path
            else:
                return self._default_app_icon

        if actual_exe_path.lower().endswith(('.bat', '.cmd')):
            parsed_exe = self._parse_bat_for_exe(actual_exe_path)
            if parsed_exe:
                actual_exe_path = parsed_exe

        if os.path.abspath(actual_exe_path).startswith("\\\\"):
            return self._default_app_icon

        if os.path.exists(actual_exe_path):
            file_info = QFileInfo(actual_exe_path)
            icon = self._file_icon_provider.icon(file_info)

            sizes_to_try = [QSize(256, 256), QSize(128, 128), QSize(64, 64), QSize(48, 48), QSize(32, 32)]
            best_pixmap = None

            for size in sizes_to_try:
                pixmap = icon.pixmap(size)
                if not pixmap.isNull() and pixmap.width() >= 32:
                    best_pixmap = pixmap
                    break

            if best_pixmap and not best_pixmap.isNull() and best_pixmap.width() >= 32:
                try:
                    best_pixmap.save(cache_path, "PNG")
                except Exception:
                    pass
                return QIcon(best_pixmap)

            if not icon.isNull():
                return icon

        return self._default_app_icon

    def launch_app(self, path):
        """按文件类型启动；BAT/CMD/VBS 保持双击语义，PS1 直接用 PowerShell 运行。"""
        spec = build_launch_spec(path, resolver=self._get_system_exe_path)
        if spec is None:
            message = f"找不到应用程序或系统命令：\n{path}"
            self.update_status(message, error=True)
            QMessageBox.warning(self, "启动失败", message)
            return False
        try:
            if spec["kind"] == "startfile":
                os.startfile(spec["path"], cwd=spec["cwd"])
            else:
                subprocess.Popen(
                    spec["args"],
                    cwd=spec["cwd"],
                    shell=False,
                    creationflags=spec["creationflags"],
                )
            self.update_status(f"已启动：{path}")
            return True
        except Exception as exc:
            self.update_status(f"启动失败：{exc}", error=True)
            QMessageBox.warning(self, "启动失败", f"无法启动应用程序:\n{path}\n\n错误信息:\n{exc}")
            return False
    # --- 收藏网址相关功能 ---

    def _get_favicon_cache_path(self, url):
        """获取 favicon 缓存路径"""
        import hashlib
        url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        return os.path.join(FAVICON_CACHE_DIR, f"{url_hash}.png")

    def _download_favicon(self, url):
        """异步下载 favicon"""
        if not self._downloads_enabled or self._closing:
            return
        cache_path = self._get_favicon_cache_path(url)

        if favicon_cache_is_fresh(
            cache_path, ttl_seconds=FAVICON_CACHE_TTL_SECONDS
        ):
            return

        if url in self._active_favicon_urls or url in self._pending_favicon_downloads:
            return

        self._pending_favicon_downloads.append(url)
        self._start_pending_favicon_downloads()

    def _start_pending_favicon_downloads(self):
        if not self._downloads_enabled or self._closing:
            return
        while (
            len(self._favicon_threads) < self._max_favicon_threads
            and self._pending_favicon_downloads
        ):
            next_url = self._pending_favicon_downloads.popleft()
            if next_url in self._active_favicon_urls:
                continue

            cache_path = self._get_favicon_cache_path(next_url)
            if favicon_cache_is_fresh(cache_path):
                continue
            if os.path.exists(cache_path):
                try:
                    os.remove(cache_path)
                except OSError:
                    continue

            downloader = FaviconDownloader(next_url, cache_path)
            downloader._start_url = next_url
            downloader.favicon_downloaded.connect(self._on_favicon_downloaded)
            downloader.download_failed.connect(self._on_favicon_failed)

            self._active_favicon_urls.add(next_url)
            self._favicon_threads.append(downloader)

            downloader.finished.connect(lambda d=downloader: self._cleanup_favicon_thread(d))
            downloader.start()

    def _cleanup_favicon_thread(self, thread):
        """清理完成的下载线程"""
        if hasattr(self, '_favicon_threads') and thread in self._favicon_threads:
            self._favicon_threads.remove(thread)
        start_url = getattr(thread, "_start_url", None)
        if start_url in self._active_favicon_urls:
            self._active_favicon_urls.remove(start_url)
        should_retry = (
            getattr(thread, "cancelled", False)
            and self._downloads_enabled
            and not self._closing
            and start_url
            and not favicon_cache_is_fresh(self._get_favicon_cache_path(start_url))
        )
        thread.deleteLater()
        if should_retry and start_url not in self._pending_favicon_downloads:
            self._pending_favicon_downloads.append(start_url)
        if self._downloads_enabled and not self._closing:
            self._start_pending_favicon_downloads()

    def _on_favicon_downloaded(self, url, local_path):
        """favicon 下载完成后更新列表"""
        item = self._bookmark_item_cache.get(url)
        if item is None:
            return
        pixmap = QPixmap(local_path)
        if not pixmap.isNull():
            item.setIcon(QIcon(pixmap.scaled(32, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)))
        else:
            try:
                os.remove(local_path)
            except OSError:
                pass

    def _on_favicon_failed(self, url, message):
        if self._downloads_enabled and not self._closing:
            self.update_status(f"无法获取网站图标：{url}（{message}）", error=True)

    def refresh_bookmark_list(self):
        """刷新书签列表"""
        self.bookmark_list.setUpdatesEnabled(False)
        bookmark_keys = []
        seen = set()

        for bookmark in getattr(self, 'bookmarks', []):
            name = bookmark.get("name", "未命名")
            url = bookmark.get("url", "")
            if not url or url in seen:
                continue
            seen.add(url)
            bookmark_keys.append(url)

            item = self._bookmark_item_cache.get(url)
            if item is None:
                item = QListWidgetItem()
                item.setSizeHint(QSize(100, 50))
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
                self._bookmark_item_cache[url] = item
            if item.text() != name:
                item.setText(name)

            # 尝试加载缓存的 favicon
            favicon_path = self._get_favicon_cache_path(url)
            if favicon_cache_is_fresh(favicon_path):
                pixmap = QPixmap(favicon_path)
                if not pixmap.isNull():
                    item.setIcon(QIcon(pixmap.scaled(32, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)))
                else:
                    item.setIcon(self._default_net_icon)
                    try:
                        os.remove(favicon_path)
                    except OSError:
                        pass
                    self._download_favicon(url)
            else:
                item.setIcon(self._default_net_icon)
                if os.path.exists(favicon_path):
                    try:
                        os.remove(favicon_path)
                    except OSError:
                        pass
                self._download_favicon(url)

            item.setData(Qt.ItemDataRole.UserRole, bookmark)
            item.setToolTip(url)

            current_row = self.bookmark_list.row(item)
            target_row = len(bookmark_keys) - 1
            if current_row == -1:
                self.bookmark_list.insertItem(target_row, item)
            elif current_row != target_row:
                moved = self.bookmark_list.takeItem(current_row)
                self.bookmark_list.insertItem(target_row, moved)

        stale_urls = set(self._bookmark_item_cache.keys()) - set(bookmark_keys)
        for url in stale_urls:
            item = self._bookmark_item_cache.pop(url, None)
            if item is None:
                continue
            row = self.bookmark_list.row(item)
            if row != -1:
                self.bookmark_list.takeItem(row)
        self.bookmark_list.setUpdatesEnabled(True)

    def add_new_bookmark(self):
        """添加新书签"""
        from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout

        dialog = QDialog(self)
        dialog.setWindowTitle("添加网址")
        dialog.setMinimumWidth(400)

        layout = QFormLayout(dialog)

        name_edit = QLineEdit()
        name_edit.setPlaceholderText("例如：百度")
        url_edit = QLineEdit()
        url_edit.setPlaceholderText("例如：https://www.baidu.com")

        layout.addRow("名称:", name_edit)
        layout.addRow("网址:", url_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)

        if dialog.exec() == 1:
            name = name_edit.text().strip()
            url = normalize_bookmark_url(url_edit.text())

            if not name:
                QMessageBox.warning(self, "错误", "请输入名称")
                return
            if not url:
                QMessageBox.warning(self, "错误", "请输入有效且不含用户名密码的 HTTP/HTTPS 网址")
                return

            if not hasattr(self, 'bookmarks'):
                self.bookmarks = []

            if any(bookmark.get("url") == url for bookmark in self.bookmarks):
                QMessageBox.warning(self, "提示", "该网址已在列表中")
                return
            self.bookmarks.append({"name": name, "url": url})
            if self.save_data():
                self.refresh_bookmark_list()

    def open_bookmark(self, item):
        """打开书签"""
        data = item.data(Qt.ItemDataRole.UserRole)
        if data and 'url' in data:
            url = normalize_bookmark_url(data['url'])
            if not url or not QDesktopServices.openUrl(QUrl(url)):
                message = f"系统无法打开网址：\n{data.get('url', '')}"
                self.update_status(message, error=True)
                QMessageBox.warning(self, "打开失败", message)
                return False
            self.update_status(f"已打开：{url}")
            return True
        return False

    def remove_bookmark(self, bookmark_data):
        """移除书签"""
        reply = QMessageBox.question(
            self, "确认",
            f"确定要移除 '{bookmark_data.get('name', '')}' 吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            if hasattr(self, 'bookmarks') and bookmark_data in self.bookmarks:
                self.bookmarks.remove(bookmark_data)
                self.save_data()
                self.refresh_bookmark_list()

    def show_bookmark_context_menu(self, pos):
        """显示书签右键菜单"""
        item = self.bookmark_list.itemAt(pos)
        if not item:
            return

        bookmark_data = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu()

        open_action = QAction("打开", self)
        open_action.triggered.connect(lambda: self.open_bookmark(item))
        menu.addAction(open_action)

        menu.addSeparator()

        remove_action = QAction("移除", self)
        remove_action.triggered.connect(lambda: self.remove_bookmark(bookmark_data))
        menu.addAction(remove_action)

        menu.exec(self.bookmark_list.mapToGlobal(pos))

    # --- 文件夹相关功能 ---

    def add_new_file(self):
        """添加文件到收藏"""
        last_path = StateManager().get_last_path("start_file")
        file_path, _ = QFileDialog.getOpenFileName(self, "选择文件", last_path, "All Files (*)")
        if not file_path:
            return
        file_path = normalize_local_path(file_path)

        StateManager().set_last_path("start_file", os.path.dirname(file_path))

        base_name = os.path.basename(file_path)
        name, ok = QInputDialog.getText(self, "文件名称", "请输入显示名称:", text=base_name)
        
        if ok and name:
            # 检查重复
            for f in self.folders:
                if local_path_key(f.get('path', '')) == local_path_key(file_path):
                    QMessageBox.warning(self, "提示", "该文件已在列表中")
                    return

            self.folders.append({"name": name, "path": file_path, "type": "file"})
            if self.save_data():
                self.refresh_folder_list()

    def add_new_folder(self):
        """添加新文件夹"""
        last_path = StateManager().get_last_path("start_folder")
        folder_path = QFileDialog.getExistingDirectory(self, "选择文件夹", last_path)
        if not folder_path:
            return
        folder_path = normalize_local_path(folder_path)

        StateManager().set_last_path("start_folder", folder_path)

        folder_name = os.path.basename(folder_path)
        if not folder_name: # 根目录情况，如 E:\
            folder_name = folder_path

        name, ok = QInputDialog.getText(self, "文件夹名称", "请输入显示名称:", text=folder_name)
        if ok and name:
            # 检查重复
            for f in self.folders:
                if local_path_key(f.get('path', '')) == local_path_key(folder_path):
                    QMessageBox.warning(self, "提示", "该文件夹已在列表中")
                    return

            self.folders.append({"name": name, "path": folder_path, "type": "folder"})
            if self.save_data():
                self.refresh_folder_list()

    def remove_folder(self, folder_data):
        """移除文件夹/文件"""
        target_name = folder_data.get('name', '')
        reply = QMessageBox.question(self, "确认", f"确定要移除 '{target_name}' 吗？",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            if folder_data in self.folders:
                self.folders.remove(folder_data)
                self.save_data()
                self.refresh_folder_list()

    def _remove_folder_by_path(self, target_path):
        target_key = local_path_key(target_path)
        for folder_data in self.folders:
            if local_path_key(folder_data.get("path", "")) == target_key:
                self.remove_folder(folder_data)
                return

    def on_folder_double_clicked(self, item):
        """双击打开文件夹或文件"""
        folder_data = item.data(Qt.ItemDataRole.UserRole)
        if folder_data and 'path' in folder_data:
            path = folder_data['path']
            if os.path.exists(path):
                self.launch_app(path)
            else:
                QMessageBox.warning(self, "错误", f"路径不存在:\n{path}")

    def refresh_folder_list(self):
        """刷新文件夹/文件列表显示"""
        self.folder_list.setUpdatesEnabled(False)
        folder_keys = []
        seen = set()

        for folder in self.folders:
            name = folder.get("name", "Unknown")
            path = folder.get("path", "")
            key = local_path_key(path)
            if not path or key in seen:
                continue
            seen.add(key)
            folder_keys.append(key)

            # 简单判断图标
            icon = QStyle.StandardPixmap.SP_DirIcon
            if os.path.isfile(path):
                icon = QStyle.StandardPixmap.SP_FileIcon
            elif not os.path.exists(path) and folder.get("type") == "file":
                icon = QStyle.StandardPixmap.SP_FileIcon

            refs = self._folder_item_cache.get(key)
            if refs is None:
                item = QListWidgetItem()
                item.setSizeHint(QSize(0, 60))

                widget = QWidget()
                layout = QHBoxLayout(widget)
                layout.setContentsMargins(10, 8, 10, 8)

                icon_label = QLabel()
                icon_label.setFixedSize(32, 32)
                layout.addWidget(icon_label)

                text_layout = QVBoxLayout()
                text_layout.setSpacing(2)

                name_label = QLabel("")
                name_label.setStyleSheet("font-weight: bold; font-size: 13px; color: #333;")
                name_label.setWordWrap(False)
                name_label.setMinimumWidth(100)

                path_label = QLabel("")
                path_label.setStyleSheet("color: #888; font-size: 11px;")
                path_label.setWordWrap(False)

                text_layout.addWidget(name_label)
                text_layout.addWidget(path_label)
                layout.addLayout(text_layout, stretch=1)

                del_btn = QPushButton("×")
                del_btn.setFixedSize(28, 28)
                del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                del_btn.setStyleSheet("""
                    QPushButton {
                        border: none; color: #BBB; font-weight: bold; font-size: 18px;
                    }
                    QPushButton:hover {
                        color: #F44336; background: #FFEBEE; border-radius: 14px;
                    }
                """)
                del_btn.clicked.connect(lambda checked=False, p=path: self._remove_folder_by_path(p))
                layout.addWidget(del_btn)

                refs = {
                    "item": item,
                    "widget": widget,
                    "icon_label": icon_label,
                    "name_label": name_label,
                    "path_label": path_label,
                }
                self._folder_item_cache[key] = refs
                self.folder_list.setItemWidget(item, widget)
            else:
                item = refs["item"]

            item.setData(Qt.ItemDataRole.UserRole, folder)
            refs["name_label"].setText(name)
            refs["path_label"].setText(path)
            refs["path_label"].setToolTip(path)
            refs["icon_label"].setPixmap(self.style().standardIcon(icon).pixmap(28, 28))

            current_row = self.folder_list.row(item)
            target_row = len(folder_keys) - 1
            if current_row == -1:
                self.folder_list.insertItem(target_row, item)
                self.folder_list.setItemWidget(item, refs["widget"])
            elif current_row != target_row:
                moved = self.folder_list.takeItem(current_row)
                self.folder_list.insertItem(target_row, moved)
                self.folder_list.setItemWidget(moved, refs["widget"])

        stale_paths = set(self._folder_item_cache.keys()) - set(folder_keys)
        for path in stale_paths:
            refs = self._folder_item_cache.pop(path, None)
            if refs is None:
                continue
            item = refs.get("item")
            row = self.folder_list.row(item) if item else -1
            if row != -1:
                self.folder_list.takeItem(row)
        self.folder_list.setUpdatesEnabled(True)

    # 移除旧的 refresh_grid 方法 (因为已经替换为 wrapper)
    def dragEnterEvent(self, event: QDragEnterEvent):
        """当拖拽进入窗口时触发"""
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent):
        """当释放拖拽时触发"""
        mime = event.mimeData()

        # 1. 处理文件列表 (包括从浏览器拖拽的某些链接也可能是文件形式)
        if mime.hasUrls():
            for url in mime.urls():
                # toLocalFile() 如果是本地文件会返回路径，如果是网络链接通常返回空
                local_path = url.toLocalFile()

                if local_path:
                    # 处理本地路径
                    self._process_dropped_path(local_path)
                else:
                    # 处理网络链接 (非文件型 URL)
                    web_url = url.toString()
                    if web_url.startswith(('http://', 'https://')):
                        self._process_dropped_url(web_url)

            event.acceptProposedAction()

        # 2. 处理纯文本 (某些浏览器拖拽网址是纯文本)
        elif mime.hasText():
            text = mime.text().strip()
            if text.startswith(('http://', 'https://', 'www.')):
                self._process_dropped_url(text)
                event.acceptProposedAction()

    def _process_dropped_path(self, path):
        """处理拖入的本地路径"""
        path = os.path.normpath(path)
        if not os.path.exists(path):
            return

        # 获取基本信息
        name = os.path.basename(path)
        if not name:  # 处理根目录如 C:\
            name = path
        name = os.path.splitext(name)[0]  # 去除扩展名作为默认名称

        # --- 情况 A: 文件夹 ---
        if os.path.isdir(path):
            # 检查重复
            for f in self.folders:
                if local_path_key(f.get('path', '')) == local_path_key(path):
                    return

            self.folders.append({"name": name, "path": path, "type": "folder"})
            if self.save_data():
                self.refresh_folder_list()
                self.side_menu.setCurrentRow(2)

            # --- 情况 B: 可执行/脚本/快捷方式 (.exe, .bat, .cmd, .lnk, .vbs, .ps1) ---
        elif path.lower().endswith(tuple(APP_EXTENSIONS)):
            # 检查重复
            for app in self.apps:
                if local_path_key(app.get('path', '')) == local_path_key(path):
                    return

            self.apps.append({"name": name, "path": path})
            if self.save_data():
                self.refresh_apps_list()
                self.side_menu.setCurrentRow(0)

        # --- 情况 C: 其他文件 (加入到文件夹/文件列表) ---
        else:
            # 检查重复
            for f in self.folders:
                if local_path_key(f.get('path', '')) == local_path_key(path):
                    return

            # 使用全名(带扩展名)
            full_name = os.path.basename(path)
            self.folders.append({"name": full_name, "path": path, "type": "file"})
            if self.save_data():
                self.refresh_folder_list()
                self.side_menu.setCurrentRow(2)

    def _process_dropped_url(self, url):
        """处理拖入的网址"""
        url = normalize_bookmark_url(url)
        if not url:
            self.update_status("拖入的网址不是有效的 HTTP/HTTPS 地址", error=True)
            return
        name = QUrl(url).host() or "新书签"

        # 检查重复
        if not hasattr(self, 'bookmarks'):
            self.bookmarks = []

        for bm in self.bookmarks:
            if bm.get('url') == url:
                self.update_status("该网址已在列表中")
                return

        self.bookmarks.append({"name": name, "url": url})
        if self.save_data():
            self.refresh_bookmark_list()
            self.side_menu.setCurrentRow(1)
def get_feature(): # 定义一个函数，用于返回此功能模块的信息
    return { # 返回一个字典
        'name': '一键启动', # 功能名称
        'widget': FeatureStartWidget, # 功能对应的窗口部件类
        'category': '通用', # 功能分类
        'icon': 'assets/icons/feature_d.png' # 功能在主界面显示的图标路径
    }
