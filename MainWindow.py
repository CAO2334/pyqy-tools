# MainWindow.py (最终修正版)
import ast
import os
import sys  # Add import sys
import importlib
import traceback # Add traceback
from PyQt6.QtWidgets import (QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
                             QStackedWidget, QLabel, QGridLayout,
                             QPushButton, QFrame, QScrollArea, QMessageBox,
                             QSystemTrayIcon, QMenu, QSizePolicy)  # Add tray related
from PyQt6.QtGui import QIcon, QAction
from PyQt6.QtCore import Qt, QThread, QTimer
from CustomWidgets import FeatureButton, CategoryButton
from modules.config_manager import ConfigManager
from modules.settings_dialog import GlobalSettingsDialog

def resource_path(relative_path: str) -> str:
    """ Get absolute path to resource, works for dev and for PyInstaller """
    if getattr(sys, 'frozen', False):
        if hasattr(sys, '_MEIPASS'):
            base_path = sys._MEIPASS
        else:
            # Check for _internal folder (PyInstaller v6+ onedir mode)
            exe_dir = os.path.dirname(sys.executable)
            internal_dir = os.path.join(exe_dir, '_internal')
            if os.path.exists(internal_dir):
                base_path = internal_dir
            else:
                base_path = exe_dir
    else:
        base_path = os.path.dirname(os.path.abspath(__file__))

    return os.path.join(base_path, relative_path)

# 定义分类和它们对应的图标
CATEGORY_ICONS = {
    "工具集": resource_path("assets/icons/category_tools.png"),
    "系统管理": resource_path("assets/icons/category_system.png"),
    "文件工具": resource_path("assets/icons/category_files.png"), # <-- 添加新分类
    "未分类": resource_path("assets/icons/category_default.png")
}

PACKAGED_DISABLED_MODULES = {
    "feature_ai_trainer",
    "feature_web_crawler",
}


def _extract_string_constant(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _extract_class_string_attributes(tree):
    class_attrs = {}
    for node in getattr(tree, "body", []):
        if not isinstance(node, ast.ClassDef):
            continue
        for stmt in node.body:
            targets = []
            value = None
            if isinstance(stmt, ast.Assign):
                targets = [target for target in stmt.targets if isinstance(target, ast.Name)]
                value = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                targets = [stmt.target]
                value = stmt.value
            if value is None:
                continue
            literal_value = _extract_string_constant(value)
            if literal_value is None:
                continue
            for target in targets:
                class_attrs[(node.name, target.id)] = literal_value
    return class_attrs


def _extract_feature_info_from_source(module_path, module_name):
    with open(module_path, "r", encoding="utf-8-sig") as f:
        source = f.read()

    tree = ast.parse(source, filename=module_path)
    class_attrs = _extract_class_string_attributes(tree)

    for node in getattr(tree, "body", []):
        if not isinstance(node, ast.FunctionDef) or node.name != "get_feature":
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Return) or not isinstance(stmt.value, ast.Dict):
                continue

            feature_info = {
                "name": module_name,
                "icon": "",
                "category": "未分类",
                "widget": None,
            }

            for key_node, value_node in zip(stmt.value.keys, stmt.value.values):
                key = _extract_string_constant(key_node)
                if not key:
                    continue

                if key == "widget" and isinstance(value_node, ast.Name):
                    feature_info["widget"] = value_node.id
                    continue

                literal_value = _extract_string_constant(value_node)
                if literal_value is not None:
                    feature_info[key] = literal_value
                    continue

                if (
                    key == "name"
                    and isinstance(value_node, ast.Attribute)
                    and isinstance(value_node.value, ast.Name)
                ):
                    feature_name = class_attrs.get((value_node.value.id, value_node.attr))
                    if feature_name:
                        feature_info["name"] = feature_name

            if feature_info.get("widget"):
                feature_info["module_name"] = module_name
                feature_info["module_path"] = module_path
                feature_info["feature_id"] = module_name
                feature_info["widget_class_name"] = feature_info["widget"]
                feature_info["widget_class"] = None
                return feature_info

    raise ValueError("无法从 get_feature() 静态提取模块信息")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("模块化桌面应用框架")
        self.setGeometry(100, 100, 1440, 900) # Increased width further to 1440
        icon_path = resource_path('assets/app_icon.png')
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self.features_by_category = {}
        self.stacked_widget_map = {}
        self.category_buttons = {}
        self.open_feature_tabs = {}
        self.open_feature_names = {}
        self.open_tab_sequence = []  # 视觉顺序（从左到右）
        self.open_tab_lru = []  # 最近使用顺序（末尾最新）
        self.feature_info_by_widget = {}
        self._pending_feature_closes = set()
        self._close_poll_scheduled = False

        self._setup_ui()
        self.max_open_tabs = self._get_max_open_tabs()
        self._load_modules()
        self._post_load_setup()
        # 1. 应用“窗口始终置顶”设置
        if self.config_manager.get("always_on_top", False):
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)

        # 2. 应用“记住窗口大小和位置”设置
        if self.config_manager.get("remember_window_geometry", True):
            geometry_data = self.config_manager.get("window_geometry")
            if geometry_data:
                from PyQt6.QtCore import QByteArray
                try:
                    # 从保存的十六进制字符串恢复几何信息
                    self.restoreGeometry(QByteArray.fromHex(geometry_data.encode()))
                except Exception as e:
                    print(f"无法恢复窗口位置: {e}")
        # --- [新增修复结束] ---
        # Setup system tray
        self._setup_system_tray()

    def _get_max_open_tabs(self):
        raw_value = self.config_manager.get("max_open_tabs", 8)
        try:
            value = int(raw_value)
        except (TypeError, ValueError):
            value = 8
        return max(1, min(value, 30))

    def _setup_system_tray(self):
        """Setup system tray icon and menu."""
        # --- [新增修复] 检查是否需要显示托盘图标 ---
        if not self.config_manager.get("show_tray_icon", True):
            self.tray_icon = None # 确保托盘对象不存在
            return # 如果设置为不显示，则直接跳过后续所有创建逻辑
        # --- [新增修复结束] ---
        # Create system tray icon
        self.tray_icon = QSystemTrayIcon(self)

        # Set tray icon
        icon_path = resource_path('assets/app_icon.png')
        if os.path.exists(icon_path):
            self.tray_icon.setIcon(QIcon(icon_path))
        else:
            # Fallback to window icon
            self.tray_icon.setIcon(self.windowIcon())

        # Create tray menu
        tray_menu = QMenu()
        tray_menu.setStyleSheet("""
            QMenu {
                background-color: white;
                border: 1px solid #ccc;
                border-radius: 6px;
                padding: 5px;
            }
            QMenu::item {
                padding: 8px 25px 8px 20px;
                border-radius: 4px;
                color: #333;
            }
            QMenu::item:selected {
                background-color: #e3f2fd;
                color: #1976d2;
            }
        """)

        # Show action
        show_action = QAction("显示主窗口", self)
        show_action.triggered.connect(self.show_and_raise)
        tray_menu.addAction(show_action)

        tray_menu.addSeparator()

        if self.config_manager.get("tray_show_dashboard_action", True):
            dashboard_action = QAction("打开仪表盘", self)
            dashboard_action.triggered.connect(lambda: (self.show_and_raise(), self._back_to_dashboard()))
            tray_menu.addAction(dashboard_action)

        if self.config_manager.get("tray_show_feature_menu", True):
            self.tray_feature_menu = tray_menu.addMenu("打开模块")
            self._populate_tray_feature_menu()
        else:
            self.tray_feature_menu = None

        tray_menu.addSeparator()

        # Exit action
        exit_action = QAction("退出", self)
        exit_action.triggered.connect(self._quit_application)
        tray_menu.addAction(exit_action)

        self.tray_icon.setContextMenu(tray_menu)

        # Handle double-click on tray icon
        self.tray_icon.activated.connect(self._on_tray_activated)

        # Set tooltip
        self.tray_icon.setToolTip("模块化桌面应用框架")

        # Show tray icon
        self.tray_icon.show()

    def _populate_tray_feature_menu(self):
        if not hasattr(self, "tray_feature_menu") or self.tray_feature_menu is None:
            return

        self.tray_feature_menu.clear()
        if not self.features_by_category:
            empty_action = QAction("暂无可用模块", self)
            empty_action.setEnabled(False)
            self.tray_feature_menu.addAction(empty_action)
            return

        for category in sorted(self.features_by_category.keys()):
            category_menu = self.tray_feature_menu.addMenu(category)
            features = sorted(self.features_by_category.get(category, []), key=lambda x: x.get("name", ""))
            for feature in features:
                action = QAction(feature.get("name", "未命名模块"), self)
                action.triggered.connect(lambda checked=False, f=feature: self._open_feature_from_tray(f))
                category_menu.addAction(action)

    def _open_feature_from_tray(self, feature_info):
        self.show_and_raise()
        self._launch_feature(feature_info)

    def show_and_raise(self):
        """Show the window and bring it to front."""
        self.show()
        self.showNormal()  # In case it was minimized
        self.activateWindow()
        self.raise_()

    def _on_tray_activated(self, reason):
        """Handle tray icon activation."""
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.show_and_raise()

    def _quit_application(self):
        """Quit the application completely."""
        if not self._close_all_feature_tabs():
            return
        # Hide tray icon before quitting
        if self.tray_icon:
            self.tray_icon.hide()
        from PyQt6.QtWidgets import QApplication
        QApplication.instance().quit()

    def closeEvent(self, event):
        """根据用户设置决定关闭窗口时的行为"""

        # 保存窗口大小和位置
        if self.config_manager.get("remember_window_geometry", True):
            geometry = self.saveGeometry().toHex().data().decode()
            self.config_manager.set("window_geometry", geometry)

        action = self.config_manager.get("close_action", "minimize_to_tray")

        if action == "exit":
            if not self._close_all_feature_tabs():
                event.ignore()
                return
            if self.tray_icon:  # <-- 修改点
                self.tray_icon.hide()
            event.accept()
            from PyQt6.QtWidgets import QApplication
            QApplication.instance().quit()

        elif action == "ask":
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("关闭应用")
            msg_box.setText("您希望如何操作？")
            msg_box.setIcon(QMessageBox.Icon.Question)
            btn_minimize = msg_box.addButton("最小化到托盘", QMessageBox.ButtonRole.ActionRole)
            btn_exit = msg_box.addButton("退出应用", QMessageBox.ButtonRole.DestructiveRole)
            btn_cancel = msg_box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            msg_box.exec()
            clicked_button = msg_box.clickedButton()
            if clicked_button == btn_minimize:
                event.ignore()
                self.hide()
                if self.tray_icon and self.tray_icon.isVisible() and self.config_manager.get("tray_notifications",
                                                                                             True):  # <-- 修改点
                    self.tray_icon.showMessage("应用已最小化", "已最小化到托盘",
                                               QSystemTrayIcon.MessageIcon.Information, 1000)
            elif clicked_button == btn_exit:
                if not self._close_all_feature_tabs():
                    event.ignore()
                    return
                if self.tray_icon:  # <-- 修改点
                    self.tray_icon.hide()
                event.accept()
                from PyQt6.QtWidgets import QApplication
                QApplication.instance().quit()
            else:
                event.ignore()
        else:  # minimize_to_tray
            event.ignore()
            self.hide()
            if self.tray_icon and self.tray_icon.isVisible() and self.config_manager.get("tray_notifications",
                                                                                         True):  # <-- 修改点
                self.tray_icon.showMessage(
                    "应用已最小化",
                    "应用程序已最小化到系统托盘。双击图标可恢复窗口。",
                    QSystemTrayIcon.MessageIcon.Information,
                    2000
                )

    def _setup_ui(self):
        main_widget = QWidget()
        self.setCentralWidget(main_widget)
        main_layout = QHBoxLayout(main_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Initialize config manager for settings
        self.config_manager = ConfigManager()

        # --- 侧边栏 ---
        sidebar_container = QFrame()
        sidebar_container.setFixedWidth(220)
        sidebar_container.setProperty("class", "Sidebar")
        sidebar_layout = QVBoxLayout(sidebar_container)
        sidebar_layout.setContentsMargins(0, 10, 0, 10)
        sidebar_layout.setSpacing(5)
        self.sidebar_layout = sidebar_layout
        main_layout.addWidget(sidebar_container)

        # Create a widget to hold category buttons (will expand)
        self.category_container = QWidget()
        self.category_layout = QVBoxLayout(self.category_container)
        self.category_layout.setContentsMargins(0, 0, 0, 0)
        self.category_layout.setSpacing(5)
        self.category_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        sidebar_layout.addWidget(self.category_container, stretch=1)

        # Settings button at bottom of sidebar
        settings_btn = QPushButton("⚙️  全局设置")
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_btn.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #667eea, stop:1 #764ba2);
                color: white;
                border: none;
                border-radius: 8px;
                padding: 12px 20px;
                font-size: 14px;
                font-weight: bold;
                margin: 10px 15px;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #5a6fd6, stop:1 #6a4190);
            }
            QPushButton:pressed {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #4e5fc2, stop:1 #5a3780);
            }
        """)
        settings_btn.clicked.connect(self._open_settings)
        sidebar_layout.addWidget(settings_btn)

        # --- 右侧内容区 ---
        content_area = QWidget()
        content_layout = QVBoxLayout(content_area)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        main_layout.addWidget(content_area)

        # --- 右侧内容区 - 已打开模块栏 ---
        self.open_tabs_bar = QFrame()
        self.open_tabs_bar.setProperty("class", "OpenTabsBar")
        self.open_tabs_bar.setVisible(False)
        self.open_tabs_bar.setFixedHeight(44)
        self.open_tabs_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        open_tabs_bar_layout = QHBoxLayout(self.open_tabs_bar)
        open_tabs_bar_layout.setContentsMargins(10, 6, 10, 6)
        open_tabs_bar_layout.setSpacing(0)

        self.open_tabs_scroll = QScrollArea()
        self.open_tabs_scroll.setWidgetResizable(True)
        self.open_tabs_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.open_tabs_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.open_tabs_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.open_tabs_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.open_tabs_scroll.setFixedHeight(32)

        self.open_tabs_container = QWidget()
        self.open_tabs_container.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self.open_tabs_container.setMaximumHeight(30)
        self.open_tabs_layout = QHBoxLayout(self.open_tabs_container)
        self.open_tabs_layout.setContentsMargins(0, 0, 0, 0)
        self.open_tabs_layout.setSpacing(8)
        self.open_tabs_layout.addStretch()

        self.open_tabs_scroll.setWidget(self.open_tabs_container)
        open_tabs_bar_layout.addWidget(self.open_tabs_scroll)
        content_layout.addWidget(self.open_tabs_bar, 0)

        # --- 右侧内容区 - 顶部导航栏 ---
        self.header = QFrame()
        self.header.setFixedHeight(50)
        self.header.setVisible(False)  # 初始隐藏
        self.header.setProperty("class", "Header")
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(15, 0, 15, 0)

        self.back_button = QPushButton(" 返回")
        self.back_button.setIcon(QIcon(resource_path("assets/icons/back_arrow.png")))

        # ==================== 核心修正 ====================
        # 使用lambda直接执行两个动作，不再调用独立的函数
        self.back_button.clicked.connect(self._back_to_dashboard)
        # ================================================

        self.feature_title_label = QLabel("功能标题")
        header_layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addSpacing(20)
        header_layout.addWidget(self.feature_title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addStretch()
        content_layout.addWidget(self.header, 0)

        # --- 右侧内容区 - 堆叠窗口 ---
        self.stacked_widget = QStackedWidget()
        self.stacked_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        content_layout.addWidget(self.stacked_widget, 1)

        # 创建仪表盘页面 (永远在 index 0)
        dashboard_wrapper = QWidget()
        dashboard_wrapper_layout = QVBoxLayout(dashboard_wrapper)
        dashboard_wrapper_layout.setContentsMargins(30, 20, 30, 20)

        self.dashboard_title = QLabel("仪表盘")
        self.dashboard_title.setProperty("class", "DashboardTitle")
        dashboard_wrapper_layout.addWidget(self.dashboard_title)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        dashboard_wrapper_layout.addWidget(scroll_area)

        self.dashboard_page = QWidget()
        self.dashboard_layout = QGridLayout(self.dashboard_page)
        self.dashboard_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.dashboard_layout.setSpacing(25)
        scroll_area.setWidget(self.dashboard_page)

        self.stacked_widget.addWidget(dashboard_wrapper)

    def _back_to_dashboard(self):
        self.stacked_widget.setCurrentIndex(0)
        self.header.setVisible(False)
        self._set_active_feature_tab(None)

    def _register_feature_tab(self, widget_class, feature_name):
        if widget_class in self.open_feature_tabs:
            self._touch_tab_lru(widget_class)
            return

        tab_container = QFrame()
        tab_container.setProperty("class", "OpenFeatureTabContainer")
        tab_layout = QHBoxLayout(tab_container)
        tab_layout.setContentsMargins(0, 0, 0, 0)
        tab_layout.setSpacing(0)

        tab_button = QPushButton(feature_name)
        tab_button.setProperty("class", "OpenFeatureTab")
        tab_button.setCheckable(True)
        tab_button.setCursor(Qt.CursorShape.PointingHandCursor)
        tab_button.setToolTip(feature_name)
        tab_button.clicked.connect(lambda checked=False, wc=widget_class: self._switch_to_feature_tab(wc))
        tab_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tab_button.customContextMenuRequested.connect(
            lambda pos, wc=widget_class, btn=tab_button: self._show_tab_context_menu(wc, btn, pos)
        )

        close_button = QPushButton("×")
        close_button.setProperty("class", "OpenFeatureTabClose")
        close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        close_button.setToolTip(f"关闭 {feature_name}")
        close_button.clicked.connect(lambda checked=False, wc=widget_class: self._close_feature_tab(wc))

        tab_layout.addWidget(tab_button)
        tab_layout.addWidget(close_button)

        insert_index = max(0, self.open_tabs_layout.count() - 1)
        self.open_tabs_layout.insertWidget(insert_index, tab_container)
        self.open_feature_tabs[widget_class] = {
            "container": tab_container,
            "tab_button": tab_button,
            "close_button": close_button,
            "base_name": feature_name,
        }
        self.open_feature_names[widget_class] = feature_name
        self.open_tab_sequence.append(widget_class)
        self._touch_tab_lru(widget_class)
        self.open_tabs_bar.setVisible(True)
        self._set_tab_pinned_state(widget_class, self._is_feature_tab_pinned(widget_class))
        self._enforce_tab_limit(exclude_widget=widget_class)

    def _get_feature_info(self, widget_class):
        return self.feature_info_by_widget.get(widget_class, {}) if widget_class else {}

    def _is_feature_tab_pinned(self, widget_class):
        pinned = bool(self._get_feature_info(widget_class).get("pinned_tab", False))
        widget_instance = self.stacked_widget_map.get(widget_class)
        if widget_instance is not None and hasattr(widget_instance, "is_tab_pinned"):
            try:
                pinned = bool(widget_instance.is_tab_pinned())
            except Exception:
                pass
        return pinned

    def _set_tab_pinned_state(self, widget_class, pinned):
        tab_info = self.open_feature_tabs.get(widget_class)
        if not tab_info:
            return
        close_button = tab_info.get("close_button")
        tab_button = tab_info.get("tab_button")
        base_name = tab_info.get("base_name", self.open_feature_names.get(widget_class, ""))
        display_name = f"📌 {base_name}" if pinned else base_name
        self.open_feature_names[widget_class] = display_name
        if tab_button:
            if tab_button.text() != display_name:
                tab_button.setText(display_name)
            tab_button.setToolTip(f"{display_name}{'（已固定）' if pinned else ''}")
        if close_button:
            close_button.setEnabled(not pinned)
            close_button.setVisible(not pinned)

    def _set_active_feature_tab(self, widget_class):
        for cls, tab_info in self.open_feature_tabs.items():
            tab_info["tab_button"].setChecked(cls == widget_class)

    def _switch_to_feature_tab(self, widget_class):
        if widget_class not in self.stacked_widget_map:
            return
        widget_instance = self.stacked_widget_map[widget_class]
        index = self.stacked_widget.indexOf(widget_instance)
        if index < 0:
            return
        self.stacked_widget.setCurrentIndex(index)
        self.feature_title_label.setText(self.open_feature_names.get(widget_class, "功能标题"))
        self.header.setVisible(True)
        self._set_active_feature_tab(widget_class)
        self._touch_tab_lru(widget_class)

    def _touch_tab_lru(self, widget_class):
        if widget_class in self.open_tab_lru:
            self.open_tab_lru.remove(widget_class)
        self.open_tab_lru.append(widget_class)

    def _enforce_tab_limit(self, exclude_widget=None):
        while len(self.open_tab_sequence) > self.max_open_tabs:
            victim = None
            for cls in self.open_tab_lru:
                if cls in self.open_feature_tabs and cls != exclude_widget and not self._is_feature_tab_pinned(cls):
                    victim = cls
                    break

            if victim is None:
                for cls in self.open_tab_sequence:
                    if cls != exclude_widget and not self._is_feature_tab_pinned(cls):
                        victim = cls
                        break

            if victim is None:
                break
            self._close_feature_tab(victim)

    def _show_tab_context_menu(self, widget_class, source_button, pos):
        if widget_class not in self.open_tab_sequence:
            return

        current_index = self.open_tab_sequence.index(widget_class)
        has_left = current_index > 0
        has_right = current_index < len(self.open_tab_sequence) - 1
        has_other = len(self.open_tab_sequence) > 1
        current_pinned = self._is_feature_tab_pinned(widget_class)

        menu = QMenu(self)

        close_action = QAction("关闭", self)
        close_action.setEnabled(not current_pinned)
        close_action.triggered.connect(lambda: self._close_feature_tab(widget_class))
        menu.addAction(close_action)

        close_other_action = QAction("关闭其他", self)
        close_other_targets = [cls for cls in self.open_tab_sequence if cls != widget_class and not self._is_feature_tab_pinned(cls)]
        close_other_action.setEnabled(has_other and len(close_other_targets) > 0)
        close_other_action.triggered.connect(lambda: self._close_tabs_others(widget_class))
        menu.addAction(close_other_action)

        close_left_action = QAction("关闭左侧", self)
        close_left_targets = [cls for cls in self.open_tab_sequence[:current_index] if not self._is_feature_tab_pinned(cls)]
        close_left_action.setEnabled(has_left and len(close_left_targets) > 0)
        close_left_action.triggered.connect(lambda: self._close_tabs_left(widget_class))
        menu.addAction(close_left_action)

        close_right_action = QAction("关闭右侧", self)
        close_right_targets = [cls for cls in self.open_tab_sequence[current_index + 1:] if not self._is_feature_tab_pinned(cls)]
        close_right_action.setEnabled(has_right and len(close_right_targets) > 0)
        close_right_action.triggered.connect(lambda: self._close_tabs_right(widget_class))
        menu.addAction(close_right_action)

        menu.exec(source_button.mapToGlobal(pos))

    def _close_tabs_left(self, widget_class):
        if widget_class not in self.open_tab_sequence:
            return
        idx = self.open_tab_sequence.index(widget_class)
        targets = list(self.open_tab_sequence[:idx])
        for cls in targets:
            self._close_feature_tab(cls)

    def _close_tabs_right(self, widget_class):
        if widget_class not in self.open_tab_sequence:
            return
        idx = self.open_tab_sequence.index(widget_class)
        targets = list(self.open_tab_sequence[idx + 1:])
        for cls in targets:
            self._close_feature_tab(cls)

    def _close_tabs_others(self, widget_class):
        targets = [cls for cls in self.open_tab_sequence if cls != widget_class]
        for cls in list(targets):
            self._close_feature_tab(cls)

    @staticmethod
    def _owned_threads(widget_instance):
        """Return QThread objects owned by a feature without touching private workers."""
        found = []
        seen = set()

        def visit(value):
            if id(value) in seen:
                return
            seen.add(id(value))
            if isinstance(value, QThread):
                found.append(value)
                return
            if isinstance(value, dict):
                for item in value.values():
                    visit(item)
            elif isinstance(value, (list, tuple, set)):
                for item in value:
                    visit(item)

        for value in getattr(widget_instance, "__dict__", {}).values():
            visit(value)
        # Threads are often parented to the widget without being exposed in a
        # simple attribute (for example through a helper QObject). Include Qt's
        # child-object list so those threads are also stopped before deletion.
        try:
            for thread in widget_instance.findChildren(QThread):
                visit(thread)
        except (AttributeError, RuntimeError, TypeError):
            pass
        return found

    @classmethod
    def _running_owned_threads(cls, widget_instance):
        running = []
        for thread in cls._owned_threads(widget_instance):
            try:
                if thread.isRunning():
                    running.append(thread)
            except RuntimeError:
                # A thread already deleted by Qt cannot be running.
                continue
        return running

    def _release_widget_resources(self, widget_instance):
        """Request shutdown without blocking or deleting a running QThread.

        Feature widgets are responsible for cancelling their own workers.  The
        main window only requests interruption/quit and waits asynchronously;
        this avoids the previous ``wait(800)`` followed by ``deleteLater`` race.
        """
        stop_method = None
        for method_name in ("request_stop", "stop_task", "stop_scan", "stop", "cancel"):
            candidate = getattr(widget_instance, method_name, None)
            if callable(candidate):
                stop_method = candidate
                break
        if stop_method is not None:
            try:
                stop_method()
            except Exception:
                pass

        cleanup = getattr(widget_instance, "cleanup", None)
        if callable(cleanup):
            try:
                cleanup()
            except Exception:
                pass

        for thread in self._owned_threads(widget_instance):
            try:
                if thread.isRunning():
                    thread.requestInterruption()
                    thread.quit()
            except RuntimeError:
                continue

        return not self._running_owned_threads(widget_instance)

    def _schedule_pending_feature_close_poll(self):
        if self._close_poll_scheduled:
            return
        self._close_poll_scheduled = True
        QTimer.singleShot(150, self._poll_pending_feature_closes)

    def _poll_pending_feature_closes(self):
        self._close_poll_scheduled = False
        pending = list(self._pending_feature_closes)
        for widget_class in pending:
            widget_instance = self.stacked_widget_map.get(widget_class)
            if widget_instance is None:
                self._pending_feature_closes.discard(widget_class)
                continue
            if self._running_owned_threads(widget_instance):
                continue
            self._pending_feature_closes.discard(widget_class)
            self._close_feature_tab(widget_class, force=True, check_can_close=False)
        if self._pending_feature_closes:
            self._schedule_pending_feature_close_poll()

    def _close_feature_tab(self, widget_class, force=False, check_can_close=True):
        if widget_class not in self.open_feature_tabs:
            return True
        if self._is_feature_tab_pinned(widget_class) and not force:
            return False

        widget_instance = self.stacked_widget_map.get(widget_class)
        if widget_instance is not None and check_can_close:
            can_close = getattr(widget_instance, "can_close", None)
            if callable(can_close) and not can_close():
                return False

        widget_instance = self.stacked_widget_map.get(widget_class)
        active_closing = widget_instance is not None and self.stacked_widget.currentWidget() is widget_instance

        if widget_instance is not None:
            if not self._release_widget_resources(widget_instance):
                self._pending_feature_closes.add(widget_class)
                self._schedule_pending_feature_close_poll()
                return False
            self.stacked_widget_map.pop(widget_class, None)
            self.stacked_widget.removeWidget(widget_instance)
            widget_instance.deleteLater()

        tab_info = self.open_feature_tabs.pop(widget_class, None)
        self.open_feature_names.pop(widget_class, None)
        if widget_class in self.open_tab_sequence:
            self.open_tab_sequence.remove(widget_class)
        if widget_class in self.open_tab_lru:
            self.open_tab_lru.remove(widget_class)
        if tab_info:
            tab_info["container"].deleteLater()

        if not self.open_feature_tabs:
            self.open_tabs_bar.setVisible(False)

        if active_closing:
            self._back_to_dashboard()
        return True

    def _close_all_feature_tabs(self):
        targets = list(self.open_feature_tabs.keys())
        # 先完成所有关闭许可检查，避免用户取消退出时只关闭了一部分标签页。
        for widget_class in targets:
            widget_instance = self.stacked_widget_map.get(widget_class)
            can_close = getattr(widget_instance, "can_close", None)
            if callable(can_close) and not can_close():
                return False

        all_closed = True
        for widget_class in targets:
            if not self._close_feature_tab(widget_class, force=True, check_can_close=False):
                all_closed = False
        return all_closed and not self.open_feature_tabs

    def _load_modules(self):
        modules_dir = resource_path('modules')
        if not os.path.exists(modules_dir):
             print(f"Warning: Modules directory not found at {modules_dir}")
             # 如果找不到模块目录，也弹窗提示
             QMessageBox.warning(self, "警告", f"找不到模块目录:\n{modules_dir}")
             return

        load_errors = [] # 收集错误信息

        module_files = sorted(
            filename for filename in os.listdir(modules_dir)
            if filename.startswith("feature_") and filename.endswith(".py")
        )
        for filename in module_files:
            module_name = filename[:-3]
            if getattr(sys, 'frozen', False) and module_name in PACKAGED_DISABLED_MODULES:
                continue
            module_path = os.path.join(modules_dir, filename)
            try:
                feature_info = _extract_feature_info_from_source(module_path, module_name)
                self.feature_info_by_widget[feature_info["feature_id"]] = feature_info
                category = feature_info.get('category', '未分类')
                if category not in self.features_by_category:
                    self.features_by_category[category] = []
                self.features_by_category[category].append(feature_info)
            except Exception as e:
                error_msg = f"模块 {module_name} 元信息解析失败:\n{str(e)}\n{traceback.format_exc()}"
                print(error_msg)
                load_errors.append(error_msg)

        # 如果有加载错误，显示弹窗
        if load_errors:
            error_summary = "\n\n".join(load_errors)
            # 为了防止弹窗太大，只截取一部分或者使用滚动区域（这里简单处理）
            QMessageBox.warning(self, "模块加载错误", f"以下模块加载失败，可能缺少依赖库：\n\n{error_summary}")

    def _post_load_setup(self):
        sorted_categories = sorted(self.features_by_category.keys())
        for category in sorted_categories:
            icon_path = CATEGORY_ICONS.get(category, CATEGORY_ICONS["未分类"])
            cat_btn = CategoryButton(category, icon_path)
            cat_btn.clicked.connect(self._on_category_changed)
            self.category_layout.addWidget(cat_btn)
            self.category_buttons[category] = cat_btn

        if sorted_categories:
            self._on_category_changed(sorted_categories[0])

    def _resolve_feature_widget_class(self, feature_info):
        widget_class = feature_info.get("widget_class")
        if widget_class is not None:
            return widget_class

        module_name = feature_info.get("module_name", "")
        widget_class_name = feature_info.get("widget_class_name", "")
        try:
            module = importlib.import_module(f"modules.{module_name}")
            widget_class = getattr(module, widget_class_name, None)

            if hasattr(module, "get_feature"):
                runtime_feature_info = module.get_feature() or {}
                feature_info["name"] = runtime_feature_info.get("name", feature_info.get("name", module_name))
                feature_info["icon"] = runtime_feature_info.get("icon", feature_info.get("icon", ""))
                feature_info["category"] = runtime_feature_info.get("category", feature_info.get("category", "未分类"))
                widget_class = runtime_feature_info.get("widget", widget_class)

            if widget_class is None:
                raise AttributeError(f"未找到窗口类 {widget_class_name}")

            feature_info["widget_class"] = widget_class
            self.feature_info_by_widget[feature_info["feature_id"]] = feature_info
            return widget_class
        except Exception as e:
            QMessageBox.critical(
                self,
                "模块加载失败",
                f"无法加载模块 {module_name}:\n{e}"
            )
            return None

    def _open_settings(self):
        """Open the global settings dialog."""
        dialog = GlobalSettingsDialog(self.config_manager, self)
        result = dialog.exec()
        if result:
            # 尽量立即应用可热更新配置
            self.max_open_tabs = self._get_max_open_tabs()
            self._enforce_tab_limit()

            if self.config_manager.get("always_on_top", False):
                self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            else:
                self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
            self.show()

            # 重建托盘菜单以应用“托盘快捷菜单”设置
            if self.tray_icon:
                self.tray_icon.hide()
                self._setup_system_tray()

    def _on_category_changed(self, category_name: str):
        # (此函数逻辑保持不变, 它的职责很清晰)
        for name, button in self.category_buttons.items():
            button.set_selected(name == category_name)

        self.dashboard_title.setText(category_name)

        while self.dashboard_layout.count():
            child = self.dashboard_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        features = self.features_by_category.get(category_name, [])
        row, col, max_cols = 0, 0, 5
        for feature in features:
            # Determine icon path. If it's relative, make it absolute via resource_path.
            icon_path = feature['icon']
            if not os.path.isabs(icon_path):
                icon_path = resource_path(icon_path)

            btn = FeatureButton(feature['name'], icon_path)
            btn.clicked.connect(lambda f=feature: self._launch_feature(f))
            self.dashboard_layout.addWidget(btn, row, col)
            col = (col + 1) % max_cols
            if col == 0:
                row += 1

        self.stacked_widget.setCurrentIndex(0)
        self.header.setVisible(False)
        self._set_active_feature_tab(None)

    def _launch_feature(self, feature_info):
        feature_id = feature_info['feature_id']
        self.feature_info_by_widget[feature_id] = feature_info
        widget_class = self._resolve_feature_widget_class(feature_info)
        if widget_class is None:
            return
        widget_instance = None

        if feature_id in self.stacked_widget_map:
            widget_instance = self.stacked_widget_map[feature_id]
            index = self.stacked_widget.indexOf(widget_instance)
            if index >= 0:
                self.stacked_widget.setCurrentIndex(index)
            else:
                self.stacked_widget_map.pop(feature_id, None)
                widget_instance = None

        if widget_instance is None:
            # --- [核心修改] ---
            # 尝试将主窗口实例传递给模块的构造函数
            try:
                new_widget = widget_class(main_window=self)
            except TypeError:
                # 如果模块不支持接收 main_window，则正常创建
                new_widget = widget_class()

            widget_instance = new_widget
            new_index = self.stacked_widget.addWidget(new_widget)
            self.stacked_widget_map[feature_id] = new_widget
            self.stacked_widget.setCurrentIndex(new_index)

        self._register_feature_tab(feature_id, feature_info['name'])
        self._set_active_feature_tab(feature_id)
        self._touch_tab_lru(feature_id)

        # --- [新增代码] ---
        # 检查模块是否有 game_started 和 game_finished 信号，并连接它们
        if widget_instance:
            if hasattr(widget_instance, 'tab_pin_changed'):
                try:
                    widget_instance.tab_pin_changed.disconnect()
                except Exception:
                    pass
                widget_instance.tab_pin_changed.connect(
                    lambda pinned, wc=feature_id: self._set_tab_pinned_state(wc, bool(pinned))
                )
            if hasattr(widget_instance, 'game_started'):
                try:
                    # 断开旧的连接，防止重复
                    widget_instance.game_started.disconnect(self._on_game_started)
                except TypeError:
                    pass  # 如果从未连接过，会抛出TypeError
                widget_instance.game_started.connect(self._on_game_started)

            if hasattr(widget_instance, 'game_finished'):
                try:
                    widget_instance.game_finished.disconnect(self._on_game_finished)
                except TypeError:
                    pass
                widget_instance.game_finished.connect(self._on_game_finished)

        self.feature_title_label.setText(feature_info['name'])
        self.header.setVisible(True)
        self._set_tab_pinned_state(feature_id, self._is_feature_tab_pinned(feature_id))

    def _on_game_started(self):
        """处理游戏启动事件"""
        action = self.config_manager.get("window_on_game_launch", "keep")

        # 根据设置执行操作
        if action == "minimize":
            self.showMinimized()
        elif action == "minimize_tray" or action == "hide":
            self.hide()

        # 显示启动通知
        if self.tray_icon and self.config_manager.get("tray_notifications", True):
            self.tray_icon.showMessage(
                "游戏已启动",
                "游戏正在运行中...",
                QSystemTrayIcon.MessageIcon.Information,
                2000
            )

    def _on_game_finished(self, game_title):
        """处理游戏结束事件"""
        # 检查是否需要恢复窗口
        if self.config_manager.get("restore_after_game", True):
            # 如果窗口是隐藏的，则恢复它
            if self.isHidden():
                self.show_and_raise()

        # 显示结束通知
        if self.tray_icon and self.config_manager.get("tray_notifications", True):
            self.tray_icon.showMessage(
                "游戏已结束",
                f"'{game_title}' 已结束运行。",
                QSystemTrayIcon.MessageIcon.Information,
                3000
            )
