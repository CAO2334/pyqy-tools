from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QToolButton, QMessageBox,
                             QSizePolicy, QStyle, QGridLayout, QLabel, QFrame, QLineEdit,
                             QStackedWidget, QListWidget, QListWidgetItem, QPushButton)
from PyQt6.QtGui import QPixmap, QIcon, QImage, QFont, QAction, QDragEnterEvent, QDropEvent # 添加了 QDragEnterEvent, QDropEvent
from PyQt6.QtCore import Qt, QSize, QFileInfo, QThread, pyqtSignal, QUrl # 添加了 QUrl
import os # 导入 os 模块，用于与操作系统交互，如文件路径操作
from PyQt6.QtWidgets import QFileDialog, QInputDialog, QFileIconProvider, QMenu # 导入文件选择对话框
from PyQt6.QtWidgets import QListWidget, QListWidgetItem, QSplitter, QPushButton # added QListWidget, etc
from .config_manager import CACHE_DIR, StateManager
import subprocess
# Ensure cache directory exists
os.makedirs(CACHE_DIR, exist_ok=True)

# Favicon 缓存目录
FAVICON_CACHE_DIR = os.path.join(CACHE_DIR, '_favicons')
os.makedirs(FAVICON_CACHE_DIR, exist_ok=True)


class FaviconDownloader(QThread):
    """后台下载网站 favicon 的线程"""
    favicon_downloaded = pyqtSignal(str, str)  # url, local_path

    def __init__(self, url, save_path):
        super().__init__()
        self.url = url
        self.save_path = save_path

    def run(self):
        try:
            import requests
            from urllib.parse import urlparse

            if self.isInterruptionRequested():
                return

            parsed = urlparse(self.url)
            domain = f"{parsed.scheme}://{parsed.netloc}"

            # 尝试多种 favicon 获取方式
            favicon_urls = [
                f"{domain}/favicon.ico",
                f"{domain}/favicon.png",
                f"https://www.google.com/s2/favicons?domain={parsed.netloc}&sz=64",
                f"https://favicon.yandex.net/favicon/{parsed.netloc}",
            ]

            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
            }

            for fav_url in favicon_urls:
                if self.isInterruptionRequested():
                    return
                try:
                    resp = requests.get(fav_url, headers=headers, timeout=5, allow_redirects=True)
                    if resp.status_code == 200 and len(resp.content) > 100:
                        # 保存图标
                        with open(self.save_path, 'wb') as f:
                            f.write(resp.content)

                        # 验证是否为有效图片
                        if os.path.exists(self.save_path):
                            self.favicon_downloaded.emit(self.url, self.save_path)
                            return
                except:
                    continue

        except Exception as e:
            print(f"Favicon download failed for {self.url}: {e}")

class FeatureStartWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        # --- 初始化数据 ---
        self._favicon_threads = []
        self._pending_favicon_downloads = []
        self._active_favicon_urls = set()
        self._max_favicon_threads = 6
        self._app_item_cache = {}
        self._bookmark_item_cache = {}
        self._folder_item_cache = {}
        self._default_app_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self._default_net_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_DriveNetIcon)
        self.config_file = os.path.join(CACHE_DIR, 'launcher_apps.json')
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
        main_layout.addWidget(self.content_stack)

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

        # 初始刷新列表
        self.refresh_apps_list()
        self.refresh_bookmark_list()
        self.refresh_folder_list()

    def hideEvent(self, event):
        super().hideEvent(event)
        # 页面隐藏时尝试停止 favicon 下载线程，降低后台占用
        if hasattr(self, '_favicon_threads'):
            for thread in list(self._favicon_threads):
                try:
                    if thread.isRunning():
                        thread.requestInterruption()
                        thread.wait(200)
                except Exception:
                    pass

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
        """从 JSON 加载配置，支持旧版本迁移"""
        import json
        default_apps = [
            {"name": "记事本", "path": "notepad.exe"},
            {"name": "计算器", "path": "calc.exe"},
            {"name": "画图", "path": "mspaint.exe"},
            {"name": "任务管理器", "path": "taskmgr.exe"},
            {"name": "CMD", "path": "cmd.exe"},
            {"name": "注册表", "path": "regedit.exe"}
        ]

        default_bookmarks = [
            {"name": "百度", "url": "https://www.baidu.com"},
            {"name": "Google", "url": "https://www.google.com"},
            {"name": "GitHub", "url": "https://github.com"},
        ]

        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)

                if isinstance(data, list):
                    # 迁移旧格式 [app1, app2] -> {"apps": [], "folders": [], "bookmarks": []}
                    self.apps = data
                    self.folders = []
                    self.bookmarks = default_bookmarks
                    # 自动保存新格式
                    self.save_data()
                elif isinstance(data, dict):
                    self.apps = data.get("apps", default_apps)
                    self.folders = data.get("folders", [])
                    self.bookmarks = data.get("bookmarks", default_bookmarks)
                else:
                    self.apps = default_apps
                    self.folders = []
                    self.bookmarks = default_bookmarks
            except Exception as e:
                print(f"Error loading config: {e}")
                self.apps = default_apps
                self.folders = []
                self.bookmarks = default_bookmarks
        else:
            self.apps = default_apps
            self.folders = []
            self.bookmarks = default_bookmarks

    def save_data(self):
        """保存应用、文件夹和书签列表"""
        import json
        data = {
            "apps": self.apps,
            "folders": self.folders,
            "bookmarks": getattr(self, 'bookmarks', [])
        }
        try:
            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            QMessageBox.warning(self, "错误", f"无法保存配置: {e}")

    # 兼容旧代码调用
    def load_apps(self):
        self.load_data()

    def save_apps(self):
        self.save_data()

    def add_new_app(self):
        """手动添加应用程序"""
        file_path, _ = QFileDialog.getOpenFileName(
            self, "选择应用程序", "",
            "Executables (*.exe *.bat *.cmd *.lnk);;All Files (*)"
        )
        if not file_path:
            return

        # 默认使用文件名作为应用名
        base_name = os.path.splitext(os.path.basename(file_path))[0]
        name, ok = QInputDialog.getText(self, "应用名称", "请输入显示名称:", text=base_name)

        if ok and name:
            self.apps.append({"name": name, "path": file_path})
            self.save_data()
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
        remove_action = QAction("移除", self)
        remove_action.triggered.connect(lambda: self.remove_app(app_data))
        menu.addAction(remove_action)
        menu.exec(self.app_list.mapToGlobal(pos))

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
            key = exe_file
            app_keys.append(key)

            item = self._app_item_cache.get(key)
            if item is None:
                item = QListWidgetItem()
                item.setSizeHint(QSize(100, 90))
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
                self._app_item_cache[key] = item

            if item.text() != name:
                item.setText(name)
            icon = self.get_exe_icon(exe_file) if exe_file else self._default_app_icon
            item.setIcon(icon)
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
        try:
            # 尝试多种编码读取
            content = None
            for encoding in ['utf-8', 'gbk', 'cp936', 'latin-1']:
                try:
                    with open(bat_path, 'r', encoding=encoding, errors='ignore') as f:
                        content = f.read()
                    break
                except:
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
        import shutil

        # 常见系统程序映射
        system_apps = {
            'notepad': r'C:\Windows\System32\notepad.exe',
            'notepad.exe': r'C:\Windows\System32\notepad.exe',
            'calc': r'C:\Windows\System32\calc.exe',
            'calc.exe': r'C:\Windows\System32\calc.exe',
            'calculator': r'C:\Windows\System32\calc.exe',
            'taskmgr': r'C:\Windows\System32\Taskmgr.exe',
            'taskmgr.exe': r'C:\Windows\System32\Taskmgr.exe',
            'cmd': r'C:\Windows\System32\cmd.exe',
            'cmd.exe': r'C:\Windows\System32\cmd.exe',
            'regedit': r'C:\Windows\regedit.exe',
            'regedit.exe': r'C:\Windows\regedit.exe',
            'explorer': r'C:\Windows\explorer.exe',
            'explorer.exe': r'C:\Windows\explorer.exe',
            'powershell': r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe',
            'powershell.exe': r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe',
            'mspaint': r'C:\Windows\System32\mspaint.exe',
            'mspaint.exe': r'C:\Windows\System32\mspaint.exe',
        }

        name_lower = name.lower()
        base_name = os.path.basename(name_lower)

        # 检查映射
        if base_name in system_apps:
            path = system_apps[base_name]
            if os.path.exists(path):
                return path

        # 尝试 shutil.which
        found = shutil.which(name)
        if found:
            return found

        return None

    def _extract_icon_with_extracticon(self, exe_path, save_path):
        """使用 ExtractIconExW 提取图标"""
        try:
            import ctypes
            from ctypes import wintypes
            from PyQt6.QtGui import QImage, QPixmap

            shell32 = ctypes.windll.shell32
            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32

            # 提取图标
            large_icons = (ctypes.c_void_p * 1)()
            small_icons = (ctypes.c_void_p * 1)()

            num_icons = shell32.ExtractIconExW(exe_path, 0, large_icons, small_icons, 1)

            if num_icons == 0 or not large_icons[0]:
                return False

            hicon = large_icons[0]

            # 获取图标信息
            class ICONINFO(ctypes.Structure):
                _fields_ = [
                    ("fIcon", wintypes.BOOL),
                    ("xHotspot", wintypes.DWORD),
                    ("yHotspot", wintypes.DWORD),
                    ("hbmMask", wintypes.HBITMAP),
                    ("hbmColor", wintypes.HBITMAP)
                ]

            icon_info = ICONINFO()
            if not user32.GetIconInfo(hicon, ctypes.byref(icon_info)):
                user32.DestroyIcon(hicon)
                if small_icons[0]:
                    user32.DestroyIcon(small_icons[0])
                return False

            # 获取位图尺寸
            class BITMAP(ctypes.Structure):
                _fields_ = [
                    ("bmType", wintypes.LONG),
                    ("bmWidth", wintypes.LONG),
                    ("bmHeight", wintypes.LONG),
                    ("bmWidthBytes", wintypes.LONG),
                    ("bmPlanes", wintypes.WORD),
                    ("bmBitsPixel", wintypes.WORD),
                    ("bmBits", ctypes.c_void_p)
                ]

            bmp = BITMAP()
            success = False

            if icon_info.hbmColor:
                gdi32.GetObjectW(icon_info.hbmColor, ctypes.sizeof(BITMAP), ctypes.byref(bmp))
                width = bmp.bmWidth
                height = bmp.bmHeight

                if width > 0 and height > 0:
                    # 创建 DC
                    hdc_screen = user32.GetDC(0)
                    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)

                    # BITMAPINFOHEADER
                    class BITMAPINFOHEADER(ctypes.Structure):
                        _fields_ = [
                            ("biSize", wintypes.DWORD),
                            ("biWidth", wintypes.LONG),
                            ("biHeight", wintypes.LONG),
                            ("biPlanes", wintypes.WORD),
                            ("biBitCount", wintypes.WORD),
                            ("biCompression", wintypes.DWORD),
                            ("biSizeImage", wintypes.DWORD),
                            ("biXPelsPerMeter", wintypes.LONG),
                            ("biYPelsPerMeter", wintypes.LONG),
                            ("biClrUsed", wintypes.DWORD),
                            ("biClrImportant", wintypes.DWORD)
                        ]

                    bi = BITMAPINFOHEADER()
                    bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
                    bi.biWidth = width
                    bi.biHeight = -height  # 自上而下
                    bi.biPlanes = 1
                    bi.biBitCount = 32
                    bi.biCompression = 0

                    # 获取像素数据
                    buffer_size = width * height * 4
                    buffer = (ctypes.c_ubyte * buffer_size)()

                    gdi32.GetDIBits(hdc_mem, icon_info.hbmColor, 0, height,
                                   ctypes.byref(buffer), ctypes.byref(bi), 0)

                    # 创建 QImage 并保存
                    img = QImage(bytes(buffer), width, height, width * 4, QImage.Format.Format_ARGB32)
                    pixmap = QPixmap.fromImage(img)

                    if not pixmap.isNull() and pixmap.width() > 1:
                        pixmap.save(save_path, "PNG")
                        success = True

                    gdi32.DeleteDC(hdc_mem)
                    user32.ReleaseDC(0, hdc_screen)

            # 清理
            if icon_info.hbmColor:
                gdi32.DeleteObject(icon_info.hbmColor)
            if icon_info.hbmMask:
                gdi32.DeleteObject(icon_info.hbmMask)
            user32.DestroyIcon(hicon)
            if small_icons[0]:
                user32.DestroyIcon(small_icons[0])

            return success

        except Exception as e:
            print(f"ExtractIconExW failed for {exe_path}: {e}")

        return False

    def get_exe_icon(self, exe_path):
        """获取可执行文件的图标，优先从缓存加载"""
        if not exe_path:
            return self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)

        original_path = exe_path

        # 检查缓存（使用原始路径作为 key）
        cache_path = self._get_icon_cache_path(original_path)
        if os.path.exists(cache_path):
            pixmap = QPixmap(cache_path)
            if not pixmap.isNull() and pixmap.width() > 1:
                return QIcon(pixmap)

        # 确定实际要提取图标的文件
        actual_exe_path = exe_path

        # 如果路径不存在，尝试查找系统程序
        if not os.path.exists(exe_path):
            system_path = self._get_system_exe_path(exe_path)
            if system_path:
                actual_exe_path = system_path
            else:
                return self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)

        # 如果是 .bat/.cmd 文件，尝试解析获取实际 exe
        if actual_exe_path.lower().endswith(('.bat', '.cmd')):
            parsed_exe = self._parse_bat_for_exe(actual_exe_path)
            if parsed_exe:
                actual_exe_path = parsed_exe

        # 提取图标
        if os.path.exists(actual_exe_path):
            # 方法1: 使用 ExtractIconExW
            if self._extract_icon_with_extracticon(actual_exe_path, cache_path):
                pixmap = QPixmap(cache_path)
                if not pixmap.isNull() and pixmap.width() > 1:
                    return QIcon(pixmap)

            # 方法2: 使用 QFileIconProvider
            file_info = QFileInfo(actual_exe_path)
            icon_provider = QFileIconProvider()
            icon = icon_provider.icon(file_info)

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
                except Exception as e:
                    print(f"Failed to cache icon: {e}")
                return QIcon(best_pixmap)

            if not icon.isNull():
                return icon

        return self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)

    def launch_app(self, path):
        """启动应用程序（修复工作目录问题，并确保 bat/cmd 显示窗口）"""
        try:
            if os.path.exists(path):
                # 获取文件扩展名
                file_ext = os.path.splitext(path)[1].lower()

                # 1. 对于 .bat 和 .cmd 文件
                # 使用 os.startfile() 来确保它们在新命令行窗口中打开
                if file_ext in ['.bat', '.cmd']:
                    os.startfile(path)

                # 2. 对于 .exe 文件
                # 继续使用 Popen 以便能设置正确的工作目录(cwd)，这对于某些程序很重要
                elif file_ext == '.exe':
                    work_dir = os.path.dirname(os.path.abspath(path))
                    subprocess.Popen(f'"{path}"', cwd=work_dir, shell=True)

                # 3. 对于其他所有文件（如 .lnk, .txt, 文件夹快捷方式等）
                # 使用 os.startfile() 通过系统关联打开
                else:
                    os.startfile(path)
            else:
                # 4. 如果路径不存在，可能是系统命令（如 "notepad"）
                # 这种情况直接运行
                subprocess.Popen(path, shell=True)

        except Exception as e:
            QMessageBox.warning(self, "启动失败", f"无法启动应用程序:\n{path}\n\n错误信息:\n{e}")
    # --- 收藏网址相关功能 ---

    def _get_favicon_cache_path(self, url):
        """获取 favicon 缓存路径"""
        import hashlib
        from urllib.parse import urlparse

        parsed = urlparse(url)
        domain = parsed.netloc.replace(':', '_').replace('.', '_')
        url_hash = hashlib.md5(url.encode()).hexdigest()[:8]
        return os.path.join(FAVICON_CACHE_DIR, f"{domain}_{url_hash}.png")

    def _download_favicon(self, url):
        """异步下载 favicon"""
        cache_path = self._get_favicon_cache_path(url)

        if os.path.exists(cache_path):
            return  # 已缓存

        if url in self._active_favicon_urls or url in self._pending_favicon_downloads:
            return

        self._pending_favicon_downloads.append(url)
        self._start_pending_favicon_downloads()

    def _start_pending_favicon_downloads(self):
        while len(self._favicon_threads) < self._max_favicon_threads and self._pending_favicon_downloads:
            next_url = self._pending_favicon_downloads.pop(0)
            if next_url in self._active_favicon_urls:
                continue

            cache_path = self._get_favicon_cache_path(next_url)
            if os.path.exists(cache_path):
                continue

            downloader = FaviconDownloader(next_url, cache_path)
            downloader._start_url = next_url
            downloader.favicon_downloaded.connect(self._on_favicon_downloaded)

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
        self._start_pending_favicon_downloads()

    def _on_favicon_downloaded(self, url, local_path):
        """favicon 下载完成后更新列表"""
        item = self._bookmark_item_cache.get(url)
        if item is None:
            return
        pixmap = QPixmap(local_path)
        if not pixmap.isNull():
            item.setIcon(QIcon(pixmap.scaled(32, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)))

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
            if os.path.exists(favicon_path):
                pixmap = QPixmap(favicon_path)
                if not pixmap.isNull():
                    item.setIcon(QIcon(pixmap.scaled(32, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)))
                else:
                    # 缓存文件无效，使用默认图标
                    item.setIcon(self._default_net_icon)
            else:
                # 使用默认图标，并异步下载 favicon
                item.setIcon(self._default_net_icon)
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
            url = url_edit.text().strip()

            if not name:
                QMessageBox.warning(self, "错误", "请输入名称")
                return
            if not url:
                QMessageBox.warning(self, "错误", "请输入网址")
                return

            # 自动添加 https:// 前缀
            if not url.startswith(('http://', 'https://')):
                url = 'https://' + url

            if not hasattr(self, 'bookmarks'):
                self.bookmarks = []

            self.bookmarks.append({"name": name, "url": url})
            self.save_data()
            self.refresh_bookmark_list()

    def open_bookmark(self, item):
        """打开书签"""
        from PyQt6.QtGui import QDesktopServices
        from PyQt6.QtCore import QUrl

        data = item.data(Qt.ItemDataRole.UserRole)
        if data and 'url' in data:
            url = data['url']
            QDesktopServices.openUrl(QUrl(url))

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

        StateManager().set_last_path("start_file", os.path.dirname(file_path))

        base_name = os.path.basename(file_path)
        name, ok = QInputDialog.getText(self, "文件名称", "请输入显示名称:", text=base_name)
        
        if ok and name:
             # 检查重复
            for f in self.folders:
                if f['path'] == file_path:
                    QMessageBox.warning(self, "提示", "该文件已在列表中")
                    return

            self.folders.append({"name": name, "path": file_path, "type": "file"})
            self.save_data()
            self.refresh_folder_list()

    def add_new_folder(self):
        """添加新文件夹"""
        last_path = StateManager().get_last_path("start_folder")
        folder_path = QFileDialog.getExistingDirectory(self, "选择文件夹", last_path)
        if not folder_path:
            return

        StateManager().set_last_path("start_folder", folder_path)

        folder_name = os.path.basename(folder_path)
        if not folder_name: # 根目录情况，如 E:\
            folder_name = folder_path

        name, ok = QInputDialog.getText(self, "文件夹名称", "请输入显示名称:", text=folder_name)
        if ok and name:
            # 检查重复
            for f in self.folders:
                if f['path'] == folder_path:
                    QMessageBox.warning(self, "提示", "该文件夹已在列表中")
                    return

            self.folders.append({"name": name, "path": folder_path, "type": "folder"})
            self.save_data()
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
        for folder_data in self.folders:
            if folder_data.get("path", "") == target_path:
                self.remove_folder(folder_data)
                return

    def on_folder_double_clicked(self, item):
        """双击打开文件夹或文件"""
        folder_data = item.data(Qt.ItemDataRole.UserRole)
        if folder_data and 'path' in folder_data:
            path = folder_data['path']
            if os.path.exists(path):
                os.startfile(path)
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
            if not path or path in seen:
                continue
            seen.add(path)
            folder_keys.append(path)

            # 简单判断图标
            icon = QStyle.StandardPixmap.SP_DirIcon
            if os.path.isfile(path):
                icon = QStyle.StandardPixmap.SP_FileIcon
            elif not os.path.exists(path) and folder.get("type") == "file":
                icon = QStyle.StandardPixmap.SP_FileIcon

            refs = self._folder_item_cache.get(path)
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
                self._folder_item_cache[path] = refs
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
                if f['path'] == path: return  # 已存在则跳过

            self.folders.append({"name": name, "path": path, "type": "folder"})
            self.save_data()
            self.refresh_folder_list()
            # 自动切换到文件夹页
            self.side_menu.setCurrentRow(2)

            # --- 情况 B: 可执行文件 (.exe, .bat, .cmd, .lnk) ---
        elif path.lower().endswith(('.exe', '.bat', '.cmd', '.lnk')):
            # 检查重复
            for app in self.apps:
                if app['path'] == path: return

            self.apps.append({"name": name, "path": path})
            self.save_data()
            self.refresh_apps_list()
            # 自动切换到应用页
            self.side_menu.setCurrentRow(0)

        # --- 情况 C: 其他文件 (加入到文件夹/文件列表) ---
        else:
            # 检查重复
            for f in self.folders:
                if f['path'] == path: return

            # 使用全名(带扩展名)
            full_name = os.path.basename(path)
            self.folders.append({"name": full_name, "path": path, "type": "file"})
            self.save_data()
            self.refresh_folder_list()
            self.side_menu.setCurrentRow(2)

    def _process_dropped_url(self, url):
        """处理拖入的网址"""
        # 简单的清理
        if url.startswith('www.'):
            url = 'https://' + url

        # 尝试从 URL 获取默认名称 (域名)
        try:
            from urllib.parse import urlparse
            parsed = urlparse(url)
            name = parsed.netloc
            if not name:
                name = "新书签"
        except:
            name = "新书签"

        # 检查重复
        if not hasattr(self, 'bookmarks'):
            self.bookmarks = []

        for bm in self.bookmarks:
            if bm['url'] == url: return

        self.bookmarks.append({"name": name, "url": url})
        self.save_data()
        self.refresh_bookmark_list()
        # 自动切换到书签页
        self.side_menu.setCurrentRow(1)
def get_feature(): # 定义一个函数，用于返回此功能模块的信息
    return { # 返回一个字典
        'name': '一键启动', # 功能名称
        'widget': FeatureStartWidget, # 功能对应的窗口部件类
        'category': '通用', # 功能分类
        'icon': 'assets/icons/feature_d.png' # 功能在主界面显示的图标路径
    }
