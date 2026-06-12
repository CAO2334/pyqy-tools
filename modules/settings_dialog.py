"""
Global Settings Dialog Module
全局设置对话框模块 - 提供应用程序的配置界面
"""

import os
import sys
import json
import subprocess
from PyQt6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QLabel, QLineEdit, QCheckBox, QGroupBox, QFormLayout,
    QStackedWidget, QTreeWidget, QTreeWidgetItem, QFileDialog,
    QSpinBox, QComboBox, QFrame, QScrollArea, QSizePolicy,
    QMessageBox
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from .config_manager import BASE_DIR, DATA_DIR, COVERS_DIR, CACHE_DIR

# Windows registry for autostart (only on Windows)
if sys.platform == 'win32':
    import winreg


class SettingsPage(QScrollArea):
    """Base class for settings pages with scrolling support."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("QScrollArea { background-color: white; border: none; }")

        self.content = QWidget()
        self.content.setStyleSheet("background-color: white;")
        self.layout = QVBoxLayout(self.content)
        self.layout.setContentsMargins(30, 25, 30, 25)
        self.layout.setSpacing(20)
        self.setWidget(self.content)

    def add_header(self, title: str, description: str = ""):
        """Add a page header with title and optional description."""
        title_label = QLabel(title)
        title_label.setStyleSheet("""
            font-size: 20px; 
            font-weight: bold; 
            color: #1a1a2e;
            padding-bottom: 5px;
        """)
        self.layout.addWidget(title_label)

        if description:
            desc_label = QLabel(description)
            desc_label.setStyleSheet("""
                color: #666; 
                font-size: 13px; 
                margin-bottom: 15px;
                line-height: 1.4;
            """)
            desc_label.setWordWrap(True)
            self.layout.addWidget(desc_label)

    def add_group(self, title: str, icon: str = "") -> QVBoxLayout:
        """Add a styled group box and return its layout."""
        group = QGroupBox(f"{icon} {title}" if icon else title)
        group.setStyleSheet("""
            QGroupBox {
                font-weight: bold;
                font-size: 14px;
                color: #333;
                border: 1px solid #e0e0e0;
                border-radius: 8px;
                margin-top: 12px;
                padding-top: 10px;
                background-color: #fafafa;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 15px;
                padding: 0 8px;
                background-color: white;
                border-radius: 4px;
            }
        """)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(15, 20, 15, 15)
        layout.setSpacing(12)
        self.layout.addWidget(group)
        return layout

    def add_stretch(self):
        """Add stretch at the end."""
        self.layout.addStretch()


class GlobalSettingsDialog(QDialog):
    """
    全局设置对话框
    使用 QTreeWidget 实现多级可展开的导航菜单
    """

    def __init__(self, config_manager, parent=None):
        super().__init__(parent)
        self.config = config_manager
        self.setWindowTitle("⚙️ 全局设置")
        self.setMinimumSize(850, 600)
        self.resize(900, 650)
        self.setup_ui()

    @staticmethod
    def _default_settings():
        """Single source of truth for settings defaults used by reset."""
        return {
            # 应用行为
            "close_action": "minimize_to_tray",
            "start_minimized": False,
            "autostart_enabled": False,
            "window_on_game_launch": "keep",
            "restore_after_game": True,
            "always_on_top": False,
            "remember_window_geometry": True,
            "max_open_tabs": 8,
            "show_tray_icon": True,
            "tray_notifications": True,
            "tray_show_dashboard_action": True,
            "tray_show_feature_menu": True,

            # 游戏库
            "track_active_time_only": False,
            "activity_check_interval": 5,
            "save_play_sessions": True,
            "show_playtime_on_card": False,
            "search_extensions": ['.xp3', '.arc', '.dat', '.ini', '.dll', '.txt', '.pac', '.noa', '.sh', '.bin', '.pck'],
            "recursive_search": False,
            "skip_small_folders": False,
            "detect_archives": True,
            "overwrite_names": False,
            "ignore_metadata_results": False,
            "auto_fetch_metadata": True,
            "auto_download_cover": True,
            "cover_quality": 0,
            "auto_scan_on_startup": False,
            "remember_last_game": True,
            "show_archives_in_all": True,
            "show_steam_badge": True,
            "auto_fetch_steam_header": True,
            "launch_via_steam": False,

            # 界面
            "show_rating_on_card": True,
            "show_source_on_card": False,
            "card_width": 160,
            "default_sort": 0,
            "favorites_first": True,
            "theme_mode": 0,
            "accent_color": 0,

            # 网络
            "use_proxy": False,
            "proxy_host": "127.0.0.1",
            "proxy_port": 7890,
            "source_bangumi": True,
            "source_vndb": True,
            "source_ymgal": True,
            "source_dlsite": True,
            "search_all_sources": True,
            "search_timeout": 15,

            # 工具
            "le_default_path": "",
            "magpie_path": "",
        }

    def setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Content area with sidebar + stacked pages
        content_layout = QHBoxLayout()
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        # Left sidebar navigation using QTreeWidget
        self.nav_tree = QTreeWidget()
        self.nav_tree.setFixedWidth(200)
        self.nav_tree.setHeaderHidden(True)
        self.nav_tree.setIndentation(20)
        self.nav_tree.setAnimated(True)
        self.nav_tree.setRootIsDecorated(False)  # Hide expand/collapse arrows
        self.nav_tree.setStyleSheet("""
            QTreeWidget {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #f8f9fa, stop:1 #e9ecef);
                border: none;
                border-right: 1px solid #dee2e6;
                outline: none;
                font-size: 13px;
                padding: 10px 5px;
            }
            QTreeWidget::item {
                padding: 10px 12px;
                border: none;
                border-radius: 6px;
                margin: 2px 8px;
            }
            QTreeWidget::item:selected {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #667eea, stop:1 #764ba2);
                color: white;
                border-radius: 6px;
            }
            QTreeWidget::item:hover:!selected {
                background-color: #e9ecef;
            }
            QTreeWidget::branch {
                background: transparent;
                border: none;
                image: none;
            }
            QTreeWidget::branch:has-siblings:!adjoins-item {
                border-image: none;
                image: none;
            }
            QTreeWidget::branch:has-siblings:adjoins-item {
                border-image: none;
                image: none;
            }
            QTreeWidget::branch:!has-children:!has-siblings:adjoins-item {
                border-image: none;
                image: none;
            }
            QTreeWidget::branch:has-children:!has-siblings:closed,
            QTreeWidget::branch:closed:has-children:has-siblings {
                image: none;
                border-image: none;
            }
            QTreeWidget::branch:open:has-children:!has-siblings,
            QTreeWidget::branch:open:has-children:has-siblings {
                image: none;
                border-image: none;
            }
        """)

        # Build navigation tree
        self._build_nav_tree()
        self.nav_tree.itemClicked.connect(self.on_nav_item_clicked)
        self.nav_tree.expandAll()

        content_layout.addWidget(self.nav_tree)

        # Right stacked widget for pages
        self.stacked_pages = QStackedWidget()
        self.stacked_pages.setStyleSheet("QStackedWidget { background-color: white; }")

        # Create all pages and store page indices
        self.page_indices = {}

        # 应用行为设置
        self.page_indices['app_general'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_app_general_page())

        self.page_indices['app_window'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_app_window_page())

        self.page_indices['app_system'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_app_system_page())

        # 游戏库设置
        self.page_indices['library_general'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_library_general_page())

        self.page_indices['library_scan'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_scan_rules_page())

        self.page_indices['library_import'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_import_settings_page())

        self.page_indices['library_playtime'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_playtime_settings_page())

        # 界面设置
        self.page_indices['ui_display'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_display_options_page())

        self.page_indices['ui_theme'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_theme_page())

        # 网络设置
        self.page_indices['network_proxy'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_proxy_settings_page())

        self.page_indices['network_datasource'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_datasource_page())

        # 工具设置
        self.page_indices['tools_external'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_external_tools_page())

        self.page_indices['tools_paths'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_paths_page())

        # 关于
        self.page_indices['about'] = self.stacked_pages.count()
        self.stacked_pages.addWidget(self._create_about_page())

        content_layout.addWidget(self.stacked_pages, stretch=1)
        main_layout.addLayout(content_layout, stretch=1)

        # Bottom button bar
        btn_bar = QWidget()
        btn_bar.setStyleSheet("""
            QWidget {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #f8f9fa, stop:1 #e9ecef);
                border-top: 1px solid #dee2e6;
            }
        """)
        btn_layout = QHBoxLayout(btn_bar)
        btn_layout.setContentsMargins(20, 12, 20, 12)

        # Reset button on the left
        btn_reset = QPushButton("🔄 恢复默认")
        btn_reset.setStyleSheet("""
            QPushButton {
                padding: 8px 16px;
                border: 1px solid #dc3545;
                border-radius: 6px;
                color: #dc3545;
                background: white;
                font-weight: 500;
            }
            QPushButton:hover {
                background: #dc3545;
                color: white;
            }
        """)
        btn_reset.clicked.connect(self.reset_to_defaults)
        btn_layout.addWidget(btn_reset)

        btn_layout.addStretch()

        btn_cancel = QPushButton("取消")
        btn_cancel.setStyleSheet("""
            QPushButton {
                padding: 8px 24px;
                border: 1px solid #6c757d;
                border-radius: 6px;
                color: #495057;
                background: white;
                font-weight: 500;
            }
            QPushButton:hover {
                background: #e9ecef;
            }
        """)
        btn_cancel.clicked.connect(self.reject)

        btn_save = QPushButton("✓ 保存设置")
        btn_save.setStyleSheet("""
            QPushButton {
                padding: 8px 24px;
                border: none;
                border-radius: 6px;
                color: white;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #667eea, stop:1 #764ba2);
                font-weight: bold;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #5a6fd6, stop:1 #6a4190);
            }
        """)
        btn_save.clicked.connect(self.save_settings)

        btn_layout.addWidget(btn_cancel)
        btn_layout.addWidget(btn_save)
        main_layout.addWidget(btn_bar)

        # Select first leaf item by default
        first_item = self.nav_tree.topLevelItem(0)
        if first_item and first_item.childCount() > 0:
            first_child = first_item.child(0)
            self.nav_tree.setCurrentItem(first_child)
            self.on_nav_item_clicked(first_child, 0)

    def _build_nav_tree(self):
        """Build the navigation tree structure."""
        # 应用行为
        app_item = QTreeWidgetItem(self.nav_tree, ["⚙️ 应用行为"])
        app_item.setFlags(app_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        app_item.setExpanded(True)

        QTreeWidgetItem(app_item, ["常规"]).setData(0, Qt.ItemDataRole.UserRole, 'app_general')
        QTreeWidgetItem(app_item, ["窗口行为"]).setData(0, Qt.ItemDataRole.UserRole, 'app_window')
        QTreeWidgetItem(app_item, ["系统集成"]).setData(0, Qt.ItemDataRole.UserRole, 'app_system')

        # 游戏库
        library_item = QTreeWidgetItem(self.nav_tree, ["🎮 游戏库"])
        library_item.setFlags(library_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        library_item.setExpanded(True)

        QTreeWidgetItem(library_item, ["常规设置"]).setData(0, Qt.ItemDataRole.UserRole, 'library_general')
        QTreeWidgetItem(library_item, ["扫描规则"]).setData(0, Qt.ItemDataRole.UserRole, 'library_scan')
        QTreeWidgetItem(library_item, ["导入行为"]).setData(0, Qt.ItemDataRole.UserRole, 'library_import')
        QTreeWidgetItem(library_item, ["游玩记录"]).setData(0, Qt.ItemDataRole.UserRole, 'library_playtime')

        # 界面
        ui_item = QTreeWidgetItem(self.nav_tree, ["🎨 界面"])
        ui_item.setFlags(ui_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        ui_item.setExpanded(True)

        QTreeWidgetItem(ui_item, ["显示选项"]).setData(0, Qt.ItemDataRole.UserRole, 'ui_display')
        QTreeWidgetItem(ui_item, ["主题外观"]).setData(0, Qt.ItemDataRole.UserRole, 'ui_theme')

        # 网络
        network_item = QTreeWidgetItem(self.nav_tree, ["🌐 网络"])
        network_item.setFlags(network_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        network_item.setExpanded(True)

        QTreeWidgetItem(network_item, ["代理设置"]).setData(0, Qt.ItemDataRole.UserRole, 'network_proxy')
        QTreeWidgetItem(network_item, ["数据源"]).setData(0, Qt.ItemDataRole.UserRole, 'network_datasource')

        # 工具
        tools_item = QTreeWidgetItem(self.nav_tree, ["🔧 工具"])
        tools_item.setFlags(tools_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        tools_item.setExpanded(True)

        QTreeWidgetItem(tools_item, ["外部工具"]).setData(0, Qt.ItemDataRole.UserRole, 'tools_external')
        QTreeWidgetItem(tools_item, ["路径配置"]).setData(0, Qt.ItemDataRole.UserRole, 'tools_paths')

        # 关于
        about_item = QTreeWidgetItem(self.nav_tree, ["ℹ️ 关于"])
        about_item.setData(0, Qt.ItemDataRole.UserRole, 'about')

    def on_nav_item_clicked(self, item, column):
        """Handle navigation tree item click."""
        page_key = item.data(0, Qt.ItemDataRole.UserRole)
        if page_key and page_key in self.page_indices:
            self.stacked_pages.setCurrentIndex(self.page_indices[page_key])

    def _create_app_general_page(self):
        """应用常规设置页面"""
        page = SettingsPage()
        page.add_header("常规", "应用程序的基本行为设置")

        # 关闭行为
        group = page.add_group("关闭行为", "❌")

        close_label = QLabel("点击关闭按钮时:")
        group.addWidget(close_label)

        self.combo_close_action = QComboBox()
        self.combo_close_action.addItems([
            "最小化到系统托盘",
            "直接退出应用",
            "每次询问"
        ])
        close_action = self.config.get("close_action", "minimize_to_tray")
        action_map = {"minimize_to_tray": 0, "exit": 1, "ask": 2}
        self.combo_close_action.setCurrentIndex(action_map.get(close_action, 0))
        self.combo_close_action.setStyleSheet("""
            QComboBox {
                padding: 8px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                min-width: 200px;
            }
            QComboBox:focus { border-color: #667eea; }
            QComboBox::drop-down { border: none; padding-right: 10px; }
        """)
        group.addWidget(self.combo_close_action)

        # 启动设置
        group2 = page.add_group("启动设置", "🚀")

        self.check_start_minimized = QCheckBox("启动时最小化到托盘")
        self.check_start_minimized.setChecked(self.config.get("start_minimized", False))
        group2.addWidget(self.check_start_minimized)

        self.check_autostart = QCheckBox("开机时自动启动")
        self.check_autostart.setChecked(self.config.get("autostart_enabled", False))
        group2.addWidget(self.check_autostart)

        note = QLabel("启用后，应用将在 Windows 启动时自动运行")
        note.setStyleSheet("color: #6c757d; font-size: 11px; margin-left: 24px;")
        group2.addWidget(note)

        page.add_stretch()
        return page

    def _create_app_window_page(self):
        """窗口行为设置页面"""
        page = SettingsPage()
        page.add_header("窗口行为", "控制应用窗口在不同情况下的表现")

        # 游戏运行时
        group = page.add_group("游戏运行时", "🎮")

        window_label = QLabel("启动游戏后主窗口状态:")
        group.addWidget(window_label)

        self.combo_window_on_launch = QComboBox()
        self.combo_window_on_launch.addItems([
            "保持不变",
            "最小化到任务栏",
            "最小化到系统托盘",
            "关闭窗口（保留托盘图标）"
        ])
        window_action = self.config.get("window_on_game_launch", "keep")
        action_map = {"keep": 0, "minimize": 1, "minimize_tray": 2, "hide": 3}
        self.combo_window_on_launch.setCurrentIndex(action_map.get(window_action, 0))
        self.combo_window_on_launch.setStyleSheet("""
            QComboBox {
                padding: 8px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                min-width: 200px;
            }
            QComboBox:focus { border-color: #667eea; }
        """)
        group.addWidget(self.combo_window_on_launch)

        self.check_restore_after_game = QCheckBox("游戏退出后自动恢复窗口")
        self.check_restore_after_game.setChecked(self.config.get("restore_after_game", True))
        group.addWidget(self.check_restore_after_game)

        # 其他窗口行为
        group2 = page.add_group("其他", "🪟")

        self.check_always_on_top = QCheckBox("窗口始终置顶")
        self.check_always_on_top.setChecked(self.config.get("always_on_top", False))
        group2.addWidget(self.check_always_on_top)

        self.check_remember_size = QCheckBox("记住窗口大小和位置")
        self.check_remember_size.setChecked(self.config.get("remember_window_geometry", True))
        group2.addWidget(self.check_remember_size)

        # 页签管理
        group3 = page.add_group("插件页签", "🗂️")
        tabs_layout = QHBoxLayout()
        tabs_label = QLabel("最大挂起页签数:")
        self.spin_max_open_tabs = QSpinBox()
        self.spin_max_open_tabs.setRange(1, 30)
        self.spin_max_open_tabs.setValue(self.config.get("max_open_tabs", 8))
        self.spin_max_open_tabs.setStyleSheet("""
            QSpinBox {
                padding: 6px 10px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                min-width: 100px;
            }
        """)
        tabs_layout.addWidget(tabs_label)
        tabs_layout.addWidget(self.spin_max_open_tabs)
        tabs_layout.addStretch()
        group3.addLayout(tabs_layout)

        tabs_note = QLabel("超过上限时将自动按最近最少使用（LRU）回收旧页签。")
        tabs_note.setStyleSheet("color: #6c757d; font-size: 11px; margin-left: 24px;")
        group3.addWidget(tabs_note)

        page.add_stretch()
        return page

    def _create_app_system_page(self):
        """系统集成设置页面"""
        page = SettingsPage()
        page.add_header("系统集成", "配置应用与系统的集成方式")

        # 系统托盘
        group = page.add_group("系统托盘", "📌")

        self.check_show_tray = QCheckBox("显示系统托盘图标")
        self.check_show_tray.setChecked(self.config.get("show_tray_icon", True))
        group.addWidget(self.check_show_tray)

        self.check_tray_notifications = QCheckBox("显示托盘通知")
        self.check_tray_notifications.setChecked(self.config.get("tray_notifications", True))
        group.addWidget(self.check_tray_notifications)

        note = QLabel("当游戏启动/退出时显示系统通知")
        note.setStyleSheet("color: #6c757d; font-size: 11px; margin-left: 24px;")
        group.addWidget(note)

        # 托盘快捷菜单
        group2 = page.add_group("托盘快捷菜单", "🧭")
        self.check_tray_show_dashboard = QCheckBox("在托盘菜单显示“打开仪表盘”")
        self.check_tray_show_dashboard.setChecked(self.config.get("tray_show_dashboard_action", True))
        group2.addWidget(self.check_tray_show_dashboard)

        self.check_tray_show_modules = QCheckBox("在托盘菜单显示“打开模块”子菜单")
        self.check_tray_show_modules.setChecked(self.config.get("tray_show_feature_menu", True))
        group2.addWidget(self.check_tray_show_modules)

        note2 = QLabel("可在最小化到托盘后快速跳转到对应模块。")
        note2.setStyleSheet("color: #6c757d; font-size: 11px; margin-left: 24px;")
        group2.addWidget(note2)

        page.add_stretch()
        return page

    def _create_playtime_settings_page(self):
        """游玩时间记录设置页面"""
        page = SettingsPage()
        page.add_header("游玩记录", "配置游戏时间的记录方式")

        # 时间记录
        group = page.add_group("时间记录", "⏱️")

        self.check_active_only = QCheckBox("仅记录活动游玩时间")
        self.check_active_only.setChecked(self.config.get("track_active_time_only", False))
        group.addWidget(self.check_active_only)

        note = QLabel("启用后，游戏窗口未激活时（最小化或切换到其他窗口）的时间不计入游玩时长")
        note.setStyleSheet("color: #6c757d; font-size: 11px; margin-left: 24px;")
        note.setWordWrap(True)
        group.addWidget(note)

        # 检测间隔
        interval_layout = QHBoxLayout()
        interval_label = QLabel("活动检测间隔:")
        self.spin_check_interval = QSpinBox()
        self.spin_check_interval.setRange(1, 60)
        self.spin_check_interval.setValue(self.config.get("activity_check_interval", 5))
        self.spin_check_interval.setSuffix(" 秒")
        self.spin_check_interval.setStyleSheet("""
            QSpinBox {
                padding: 6px 10px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                min-width: 80px;
            }
        """)
        interval_layout.addWidget(interval_label)
        interval_layout.addWidget(self.spin_check_interval)
        interval_layout.addStretch()
        group.addLayout(interval_layout)

        # 历史记录
        group2 = page.add_group("历史记录", "📊")

        self.check_save_sessions = QCheckBox("保存详细游玩记录")
        self.check_save_sessions.setChecked(self.config.get("save_play_sessions", True))
        group2.addWidget(self.check_save_sessions)

        note2 = QLabel("记录每次游玩的开始/结束时间，用于生成年度报告等统计")
        note2.setStyleSheet("color: #6c757d; font-size: 11px; margin-left: 24px;")
        note2.setWordWrap(True)
        group2.addWidget(note2)

        self.check_show_playtime_card = QCheckBox("在游戏卡片上显示游玩时长")
        self.check_show_playtime_card.setChecked(self.config.get("show_playtime_on_card", False))
        group2.addWidget(self.check_show_playtime_card)

        page.add_stretch()
        return page

    def _create_library_general_page(self):
        """游戏库常规设置页面"""
        page = SettingsPage()
        page.add_header("常规设置", "配置游戏库的基本行为和偏好")

        # 启动行为
        group = page.add_group("启动行为", "🚀")

        self.check_auto_scan = QCheckBox("启动时自动扫描游戏库变化")
        self.check_auto_scan.setChecked(self.config.get("auto_scan_on_startup", False))
        group.addWidget(self.check_auto_scan)

        self.check_remember_last = QCheckBox("记住上次选择的游戏")
        self.check_remember_last.setChecked(self.config.get("remember_last_game", True))
        group.addWidget(self.check_remember_last)

        # 显示选项
        group2 = page.add_group("显示选项", "👁️")

        self.check_show_archive = QCheckBox("在所有游戏列表中显示压缩包游戏")
        self.check_show_archive.setChecked(self.config.get("show_archives_in_all", True))
        group2.addWidget(self.check_show_archive)

        self.check_show_steam_badge = QCheckBox("显示 Steam 游戏标识")
        self.check_show_steam_badge.setChecked(self.config.get("show_steam_badge", True))
        group2.addWidget(self.check_show_steam_badge)

        # Steam 集成
        group3 = page.add_group("Steam 集成", "🎮")

        self.check_auto_steam_header = QCheckBox("自动获取 Steam 头图背景")
        self.check_auto_steam_header.setChecked(self.config.get("auto_fetch_steam_header", True))
        group3.addWidget(self.check_auto_steam_header)

        self.check_launch_via_steam = QCheckBox("优先通过 Steam 启动 Steam 游戏")
        self.check_launch_via_steam.setChecked(self.config.get("launch_via_steam", False))
        group3.addWidget(self.check_launch_via_steam)

        note = QLabel("通过 Steam 启动可以记录游戏时间、解锁成就等")
        note.setStyleSheet("color: #6c757d; font-size: 11px; margin-left: 24px;")
        group3.addWidget(note)

        page.add_stretch()
        return page

    def _create_scan_rules_page(self):
        """扫描规则页面"""
        page = SettingsPage()
        page.add_header("扫描规则", "配置游戏库扫描时的识别规则")

        # 文件识别
        group = page.add_group("文件识别", "📁")

        form = QFormLayout()
        form.setSpacing(12)

        self.input_extensions = QLineEdit()
        exts = self.config.get("search_extensions", [])
        self.input_extensions.setText(", ".join(exts))
        self.input_extensions.setPlaceholderText("例如: .xp3, .arc, .dat, .ini")
        self.input_extensions.setStyleSheet("""
            QLineEdit {
                padding: 8px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                font-size: 13px;
            }
            QLineEdit:focus {
                border-color: #667eea;
            }
        """)
        form.addRow("特征扩展名:", self.input_extensions)

        ext_note = QLabel("游戏文件夹中必须包含这些扩展名的文件才会被识别为游戏")
        ext_note.setStyleSheet("color: #6c757d; font-size: 11px;")
        ext_note.setWordWrap(True)
        form.addRow("", ext_note)

        group.addLayout(form)

        # 扫描行为
        group2 = page.add_group("扫描行为", "🔍")

        self.check_recursive = QCheckBox("默认递归搜索子目录")
        self.check_recursive.setChecked(self.config.get("recursive_search", False))
        group2.addWidget(self.check_recursive)

        note = QLabel("启用后将扫描所有层级的子文件夹，适用于复杂目录结构")
        note.setStyleSheet("color: #6c757d; font-size: 11px; margin-left: 24px;")
        group2.addWidget(note)

        self.check_skip_small = QCheckBox("跳过小于 100MB 的文件夹")
        self.check_skip_small.setChecked(self.config.get("skip_small_folders", False))
        group2.addWidget(self.check_skip_small)

        self.check_detect_archives = QCheckBox("识别压缩包文件 (.zip, .7z, .rar) 为游戏")
        self.check_detect_archives.setChecked(self.config.get("detect_archives", True))
        group2.addWidget(self.check_detect_archives)

        page.add_stretch()
        return page

    def _create_import_settings_page(self):
        """导入行为设置页面"""
        page = SettingsPage()
        page.add_header("导入行为", "配置导入游戏时的元数据处理方式")

        # 元数据处理
        group = page.add_group("元数据处理", "📝")

        self.check_overwrite = QCheckBox("导入时使用元数据覆盖文件夹名/游戏名")
        self.check_overwrite.setChecked(self.config.get("overwrite_names", False))
        group.addWidget(self.check_overwrite)

        self.check_ignore_results = QCheckBox("忽略元数据查询结果（仅记录ID，不覆盖本地数据）")
        self.check_ignore_results.setChecked(self.config.get("ignore_metadata_results", False))
        group.addWidget(self.check_ignore_results)

        self.check_auto_fetch = QCheckBox("导入时自动获取元数据和封面")
        self.check_auto_fetch.setChecked(self.config.get("auto_fetch_metadata", True))
        group.addWidget(self.check_auto_fetch)

        # 封面下载
        group2 = page.add_group("封面下载", "🖼️")

        self.check_download_cover = QCheckBox("自动下载游戏封面图片")
        self.check_download_cover.setChecked(self.config.get("auto_download_cover", True))
        group2.addWidget(self.check_download_cover)

        form = QFormLayout()
        self.combo_cover_quality = QComboBox()
        self.combo_cover_quality.addItems(["高清 (Large)", "中等 (Medium)", "缩略图 (Small)"])
        self.combo_cover_quality.setCurrentIndex(self.config.get("cover_quality", 0))
        self.combo_cover_quality.setStyleSheet("""
            QComboBox {
                padding: 6px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        form.addRow("封面质量:", self.combo_cover_quality)
        group2.addLayout(form)

        page.add_stretch()
        return page

    def _create_display_options_page(self):
        """显示选项页面"""
        page = SettingsPage()
        page.add_header("显示选项", "配置游戏库界面的显示方式")

        # 游戏卡片
        group = page.add_group("游戏卡片", "🎴")
        note = QLabel("“游戏时长显示”设置已统一到「游戏库 -> 游玩记录」页面。")
        note.setStyleSheet("color: #6c757d; font-size: 11px; margin-left: 4px;")
        group.addWidget(note)

        self.check_show_rating = QCheckBox("在卡片上显示评分")
        self.check_show_rating.setChecked(self.config.get("show_rating_on_card", True))
        group.addWidget(self.check_show_rating)

        self.check_show_source = QCheckBox("在卡片上显示数据来源标签")
        self.check_show_source.setChecked(self.config.get("show_source_on_card", False))
        group.addWidget(self.check_show_source)

        form = QFormLayout()
        self.spin_card_size = QSpinBox()
        self.spin_card_size.setRange(120, 240)
        self.spin_card_size.setValue(self.config.get("card_width", 160))
        self.spin_card_size.setSuffix(" px")
        self.spin_card_size.setStyleSheet("""
            QSpinBox {
                padding: 6px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        form.addRow("卡片宽度:", self.spin_card_size)
        group.addLayout(form)

        # 列表视图
        group2 = page.add_group("列表与排序", "📋")

        form2 = QFormLayout()
        self.combo_default_sort = QComboBox()
        self.combo_default_sort.addItems(["名称", "最近游玩", "游玩时长", "添加时间", "评分"])
        self.combo_default_sort.setCurrentIndex(self.config.get("default_sort", 0))
        self.combo_default_sort.setStyleSheet("""
            QComboBox {
                padding: 6px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        form2.addRow("默认排序:", self.combo_default_sort)
        group2.addLayout(form2)

        self.check_favorites_first = QCheckBox("收藏游戏始终置顶")
        self.check_favorites_first.setChecked(self.config.get("favorites_first", True))
        group2.addWidget(self.check_favorites_first)

        page.add_stretch()
        return page

    def _create_theme_page(self):
        """主题外观页面"""
        page = SettingsPage()
        page.add_header("主题外观", "自定义应用程序的视觉风格")

        # 主题选择
        group = page.add_group("主题", "🎨")

        form = QFormLayout()
        self.combo_theme = QComboBox()
        self.combo_theme.addItems(["浅色模式", "深色模式", "跟随系统"])
        self.combo_theme.setCurrentIndex(self.config.get("theme_mode", 0))
        self.combo_theme.setStyleSheet("""
            QComboBox {
                padding: 6px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        form.addRow("颜色模式:", self.combo_theme)

        self.combo_accent = QComboBox()
        self.combo_accent.addItems(["蓝紫渐变", "经典蓝", "翠绿", "橙红", "粉紫"])
        self.combo_accent.setCurrentIndex(self.config.get("accent_color", 0))
        self.combo_accent.setStyleSheet("""
            QComboBox {
                padding: 6px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        form.addRow("强调色:", self.combo_accent)
        group.addLayout(form)

        note = QLabel("💡 部分主题设置需要重启应用后生效")
        note.setStyleSheet("color: #6c757d; font-size: 12px; font-style: italic; padding: 10px;")
        group.addWidget(note)

        page.add_stretch()
        return page

    def _create_proxy_settings_page(self):
        """代理设置页面"""
        page = SettingsPage()
        page.add_header("代理设置", "配置网络请求的代理服务器")

        # 代理配置
        group = page.add_group("HTTP 代理", "🔗")

        self.check_use_proxy = QCheckBox("启用代理服务器")
        self.check_use_proxy.setChecked(self.config.get("use_proxy", False))
        self.check_use_proxy.stateChanged.connect(self._on_proxy_toggled)
        group.addWidget(self.check_use_proxy)

        form = QFormLayout()
        form.setSpacing(12)

        self.input_proxy_host = QLineEdit()
        self.input_proxy_host.setText(self.config.get("proxy_host", "127.0.0.1"))
        self.input_proxy_host.setPlaceholderText("127.0.0.1")
        self.input_proxy_host.setStyleSheet("""
            QLineEdit {
                padding: 8px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        form.addRow("代理地址:", self.input_proxy_host)

        self.spin_proxy_port = QSpinBox()
        self.spin_proxy_port.setRange(1, 65535)
        self.spin_proxy_port.setValue(self.config.get("proxy_port", 7890))
        self.spin_proxy_port.setStyleSheet("""
            QSpinBox {
                padding: 6px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        form.addRow("代理端口:", self.spin_proxy_port)

        group.addLayout(form)

        note = QLabel("常用端口: Clash (7890), V2Ray (10809), SS (1080)")
        note.setStyleSheet("color: #6c757d; font-size: 11px; margin-top: 5px;")
        group.addWidget(note)

        # 初始化状态
        self._on_proxy_toggled()

        page.add_stretch()
        return page

    def _on_proxy_toggled(self):
        """Toggle proxy input fields based on checkbox state."""
        enabled = self.check_use_proxy.isChecked()
        self.input_proxy_host.setEnabled(enabled)
        self.spin_proxy_port.setEnabled(enabled)

    def _create_datasource_page(self):
        """数据源配置页面"""
        page = SettingsPage()
        page.add_header("数据源配置", "配置元数据抓取的数据源和优先级")

        # 数据源启用
        group = page.add_group("数据源", "📚")

        self.check_source_bangumi = QCheckBox("Bangumi (bgm.tv) - 国内动画/游戏数据库")
        self.check_source_bangumi.setChecked(self.config.get("source_bangumi", True))
        group.addWidget(self.check_source_bangumi)

        self.check_source_vndb = QCheckBox("VNDB (vndb.org) - 全球视觉小说数据库")
        self.check_source_vndb.setChecked(self.config.get("source_vndb", True))
        group.addWidget(self.check_source_vndb)

        self.check_source_ymgal = QCheckBox("Ymgal (ymgal.games) - 国内Galgame社区")
        self.check_source_ymgal.setChecked(self.config.get("source_ymgal", True))
        group.addWidget(self.check_source_ymgal)

        self.check_source_dlsite = QCheckBox("DLsite - 同人作品商店")
        self.check_source_dlsite.setChecked(self.config.get("source_dlsite", True))
        group.addWidget(self.check_source_dlsite)

        # 搜索设置
        group2 = page.add_group("搜索设置", "🔎")

        self.check_search_all = QCheckBox("同时搜索所有数据源（获取最佳结果）")
        self.check_search_all.setChecked(self.config.get("search_all_sources", True))
        group2.addWidget(self.check_search_all)

        form = QFormLayout()
        self.spin_search_timeout = QSpinBox()
        self.spin_search_timeout.setRange(5, 60)
        self.spin_search_timeout.setValue(self.config.get("search_timeout", 15))
        self.spin_search_timeout.setSuffix(" 秒")
        self.spin_search_timeout.setStyleSheet("""
            QSpinBox {
                padding: 6px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        form.addRow("搜索超时:", self.spin_search_timeout)
        group2.addLayout(form)

        page.add_stretch()
        return page

    def _create_external_tools_page(self):
        """外部工具页面"""
        page = SettingsPage()
        page.add_header("外部工具", "配置与游戏运行相关的外部工具")

        # Locale Emulator
        group = page.add_group("Locale Emulator (转区工具)", "🌏")

        desc = QLabel("用于以日本区域设置运行游戏，解决乱码问题")
        desc.setStyleSheet("color: #6c757d; font-size: 12px; margin-bottom: 8px;")
        group.addWidget(desc)

        path_layout = QHBoxLayout()
        self.input_le = QLineEdit(self.config.get("le_default_path", ""))
        self.input_le.setPlaceholderText("选择 LEProc.exe 路径")
        self.input_le.setStyleSheet("""
            QLineEdit {
                padding: 8px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        btn_le = QPushButton("浏览...")
        btn_le.setFixedWidth(80)
        btn_le.setStyleSheet("""
            QPushButton {
                padding: 8px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                background: #f8f9fa;
            }
            QPushButton:hover {
                background: #e9ecef;
            }
        """)
        btn_le.clicked.connect(lambda: self.browse_file(self.input_le))
        path_layout.addWidget(self.input_le)
        path_layout.addWidget(btn_le)
        group.addLayout(path_layout)

        # Magpie
        group2 = page.add_group("Magpie (窗口缩放)", "🔍")

        desc2 = QLabel("开源窗口缩放工具，可用于放大老游戏窗口至全屏")
        desc2.setStyleSheet("color: #6c757d; font-size: 12px; margin-bottom: 8px;")
        group2.addWidget(desc2)

        path_layout2 = QHBoxLayout()
        self.input_magpie = QLineEdit(self.config.get("magpie_path", ""))
        self.input_magpie.setPlaceholderText("选择 Magpie.exe 路径")
        self.input_magpie.setStyleSheet("""
            QLineEdit {
                padding: 8px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
            }
        """)
        btn_magpie = QPushButton("浏览...")
        btn_magpie.setFixedWidth(80)
        btn_magpie.setStyleSheet("""
            QPushButton {
                padding: 8px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                background: #f8f9fa;
            }
            QPushButton:hover {
                background: #e9ecef;
            }
        """)
        btn_magpie.clicked.connect(lambda: self.browse_file(self.input_magpie))
        path_layout2.addWidget(self.input_magpie)
        path_layout2.addWidget(btn_magpie)
        group2.addLayout(path_layout2)

        page.add_stretch()
        return page

    def _create_paths_page(self):
        """路径配置页面"""
        page = SettingsPage()
        page.add_header("路径配置", "配置数据存储和缓存路径")

        # 数据目录
        group = page.add_group("数据目录", "📂")

        form = QFormLayout()
        form.setSpacing(12)

        self.input_data_path = QLineEdit()
        self.input_data_path.setText(os.path.normpath(DATA_DIR))
        self.input_data_path.setReadOnly(True)
        self.input_data_path.setStyleSheet("""
            QLineEdit {
                padding: 8px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                background: #f8f9fa;
            }
        """)
        form.addRow("数据目录:", self.input_data_path)

        self.input_cover_path = QLineEdit()
        self.input_cover_path.setText(os.path.normpath(COVERS_DIR))
        self.input_cover_path.setReadOnly(True)
        self.input_cover_path.setStyleSheet("""
            QLineEdit {
                padding: 8px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                background: #f8f9fa;
            }
        """)
        form.addRow("封面目录:", self.input_cover_path)

        self.input_cache_path = QLineEdit()
        self.input_cache_path.setText(os.path.normpath(CACHE_DIR))
        self.input_cache_path.setReadOnly(True)
        self.input_cache_path.setStyleSheet("""
            QLineEdit {
                padding: 8px 12px;
                border: 1px solid #ced4da;
                border-radius: 6px;
                background: #f8f9fa;
            }
        """)
        form.addRow("缓存目录:", self.input_cache_path)

        group.addLayout(form)

        note = QLabel("💡 当前为程序实际路径（只读显示）")
        note.setStyleSheet("color: #6c757d; font-size: 12px; font-style: italic; padding: 10px;")
        group.addWidget(note)

        page.add_stretch()
        return page

    def _create_about_page(self):
        """关于页面"""
        page = SettingsPage()

        # Logo and title
        header = QVBoxLayout()
        header.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setSpacing(15)

        title = QLabel("🎮 Game Library Manager")
        title.setStyleSheet("""
            font-size: 28px;
            font-weight: bold;
            color: #1a1a2e;
            padding: 10px;
        """)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setMinimumHeight(50)
        header.addWidget(title)

        version = QLabel("版本 1.0.0")
        version.setStyleSheet("font-size: 16px; color: #667eea; padding: 5px;")
        version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        version.setMinimumHeight(30)
        header.addWidget(version)

        desc = QLabel("一个现代化的游戏库管理工具\n支持多数据源元数据获取、游戏时长统计、压缩包管理等功能")
        desc.setStyleSheet("""
            font-size: 14px; 
            color: #666; 
            line-height: 1.6;
            padding: 10px;
        """)
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc.setWordWrap(True)
        desc.setMinimumHeight(60)
        header.addWidget(desc)

        page.layout.addLayout(header)
        page.layout.addSpacing(20)

        # Info
        group = page.add_group("开发信息", "👨‍💻")

        info_text = QLabel(
            "• 使用 Python 3 + PyQt6 开发\n"
            "• 支持数据源: Bangumi, VNDB, Ymgal, DLsite\n"
            "• 开源协议: MIT License"
        )
        info_text.setStyleSheet("""
            font-size: 13px; 
            color: #495057; 
            line-height: 1.8;
            padding: 10px;
        """)
        info_text.setMinimumHeight(80)
        group.addWidget(info_text)

        page.add_stretch()
        return page

    def browse_file(self, line_edit, filter_str="Executables (*.exe)"):
        """Open file browser dialog."""
        path, _ = QFileDialog.getOpenFileName(self, "选择文件", "", filter_str)
        if path:
            line_edit.setText(path)

    def reset_to_defaults(self):
        """Reset all settings to default values and apply immediately."""
        reply = QMessageBox.question(
            self, "确认重置",
            "确定要将所有设置恢复为默认值吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            defaults = self._default_settings()

            # 1) 持久化写回配置
            for key, value in defaults.items():
                self.config.set(key, value)

            # 2) 逐项同步 UI，避免用户误以为未生效
            self.combo_close_action.setCurrentIndex(0)
            self.check_start_minimized.setChecked(defaults["start_minimized"])
            self.check_autostart.setChecked(defaults["autostart_enabled"])

            self.combo_window_on_launch.setCurrentIndex(0)
            self.check_restore_after_game.setChecked(defaults["restore_after_game"])
            self.check_always_on_top.setChecked(defaults["always_on_top"])
            self.check_remember_size.setChecked(defaults["remember_window_geometry"])
            self.spin_max_open_tabs.setValue(defaults["max_open_tabs"])

            self.check_show_tray.setChecked(defaults["show_tray_icon"])
            self.check_tray_notifications.setChecked(defaults["tray_notifications"])
            self.check_tray_show_dashboard.setChecked(defaults["tray_show_dashboard_action"])
            self.check_tray_show_modules.setChecked(defaults["tray_show_feature_menu"])

            self.check_active_only.setChecked(defaults["track_active_time_only"])
            self.spin_check_interval.setValue(defaults["activity_check_interval"])
            self.check_save_sessions.setChecked(defaults["save_play_sessions"])
            self.check_show_playtime_card.setChecked(defaults["show_playtime_on_card"])

            self.input_extensions.setText(", ".join(defaults["search_extensions"]))
            self.check_recursive.setChecked(defaults["recursive_search"])
            self.check_skip_small.setChecked(defaults["skip_small_folders"])
            self.check_detect_archives.setChecked(defaults["detect_archives"])

            self.check_overwrite.setChecked(defaults["overwrite_names"])
            self.check_ignore_results.setChecked(defaults["ignore_metadata_results"])
            self.check_auto_fetch.setChecked(defaults["auto_fetch_metadata"])
            self.check_download_cover.setChecked(defaults["auto_download_cover"])
            self.combo_cover_quality.setCurrentIndex(defaults["cover_quality"])

            self.check_auto_scan.setChecked(defaults["auto_scan_on_startup"])
            self.check_remember_last.setChecked(defaults["remember_last_game"])
            self.check_show_archive.setChecked(defaults["show_archives_in_all"])
            self.check_show_steam_badge.setChecked(defaults["show_steam_badge"])
            self.check_auto_steam_header.setChecked(defaults["auto_fetch_steam_header"])
            self.check_launch_via_steam.setChecked(defaults["launch_via_steam"])

            self.check_show_rating.setChecked(defaults["show_rating_on_card"])
            self.check_show_source.setChecked(defaults["show_source_on_card"])
            self.spin_card_size.setValue(defaults["card_width"])
            self.combo_default_sort.setCurrentIndex(defaults["default_sort"])
            self.check_favorites_first.setChecked(defaults["favorites_first"])

            self.combo_theme.setCurrentIndex(defaults["theme_mode"])
            self.combo_accent.setCurrentIndex(defaults["accent_color"])

            self.check_use_proxy.setChecked(defaults["use_proxy"])
            self.input_proxy_host.setText(defaults["proxy_host"])
            self.spin_proxy_port.setValue(defaults["proxy_port"])
            self._on_proxy_toggled()

            self.check_source_bangumi.setChecked(defaults["source_bangumi"])
            self.check_source_vndb.setChecked(defaults["source_vndb"])
            self.check_source_ymgal.setChecked(defaults["source_ymgal"])
            self.check_source_dlsite.setChecked(defaults["source_dlsite"])
            self.check_search_all.setChecked(defaults["search_all_sources"])
            self.spin_search_timeout.setValue(defaults["search_timeout"])

            self.input_le.setText(defaults["le_default_path"])
            self.input_magpie.setText(defaults["magpie_path"])

            self._handle_autostart_setting()
            QMessageBox.information(self, "完成", "已恢复默认设置并立即生效（部分项需重启窗口/应用后完全体现）。")

    def save_settings(self):
        """Save all settings to config."""
        # === 应用行为设置 ===
        # 关闭行为
        close_action_map = {0: "minimize_to_tray", 1: "exit", 2: "ask"}
        self.config.set("close_action", close_action_map.get(self.combo_close_action.currentIndex(), "minimize_to_tray"))
        self.config.set("start_minimized", self.check_start_minimized.isChecked())
        self.config.set("autostart_enabled", self.check_autostart.isChecked())

        # 窗口行为
        window_action_map = {0: "keep", 1: "minimize", 2: "minimize_tray", 3: "hide"}
        self.config.set("window_on_game_launch", window_action_map.get(self.combo_window_on_launch.currentIndex(), "keep"))
        self.config.set("restore_after_game", self.check_restore_after_game.isChecked())
        self.config.set("always_on_top", self.check_always_on_top.isChecked())
        self.config.set("remember_window_geometry", self.check_remember_size.isChecked())
        self.config.set("max_open_tabs", self.spin_max_open_tabs.value())

        # 系统集成
        self.config.set("show_tray_icon", self.check_show_tray.isChecked())
        self.config.set("tray_notifications", self.check_tray_notifications.isChecked())
        self.config.set("tray_show_dashboard_action", self.check_tray_show_dashboard.isChecked())
        self.config.set("tray_show_feature_menu", self.check_tray_show_modules.isChecked())

        # 游玩记录
        self.config.set("track_active_time_only", self.check_active_only.isChecked())
        self.config.set("activity_check_interval", self.spin_check_interval.value())
        self.config.set("save_play_sessions", self.check_save_sessions.isChecked())
        self.config.set("show_playtime_on_card", self.check_show_playtime_card.isChecked())

        # === 游戏库设置 ===
        # 扫描规则
        raw_exts = self.input_extensions.text().split(',')
        clean_exts = [e.strip() for e in raw_exts if e.strip()]
        if not clean_exts:
            clean_exts = ['.xp3', '.arc', '.dat']

        self.config.set("search_extensions", clean_exts)
        self.config.set("recursive_search", self.check_recursive.isChecked())
        self.config.set("skip_small_folders", self.check_skip_small.isChecked())
        self.config.set("detect_archives", self.check_detect_archives.isChecked())

        # 导入行为
        self.config.set("overwrite_names", self.check_overwrite.isChecked())
        self.config.set("ignore_metadata_results", self.check_ignore_results.isChecked())
        self.config.set("auto_fetch_metadata", self.check_auto_fetch.isChecked())
        self.config.set("auto_download_cover", self.check_download_cover.isChecked())
        self.config.set("cover_quality", self.combo_cover_quality.currentIndex())

        # 库常规设置
        self.config.set("auto_scan_on_startup", self.check_auto_scan.isChecked())
        self.config.set("remember_last_game", self.check_remember_last.isChecked())
        self.config.set("show_archives_in_all", self.check_show_archive.isChecked())
        self.config.set("show_steam_badge", self.check_show_steam_badge.isChecked())
        self.config.set("auto_fetch_steam_header", self.check_auto_steam_header.isChecked())
        self.config.set("launch_via_steam", self.check_launch_via_steam.isChecked())

        # === 界面设置 ===
        # 显示选项
        self.config.set("show_rating_on_card", self.check_show_rating.isChecked())
        self.config.set("show_source_on_card", self.check_show_source.isChecked())
        self.config.set("card_width", self.spin_card_size.value())
        self.config.set("default_sort", self.combo_default_sort.currentIndex())
        self.config.set("favorites_first", self.check_favorites_first.isChecked())

        # 主题
        self.config.set("theme_mode", self.combo_theme.currentIndex())
        self.config.set("accent_color", self.combo_accent.currentIndex())

        # === 网络设置 ===
        # 代理设置
        self.config.set("use_proxy", self.check_use_proxy.isChecked())
        self.config.set("proxy_host", self.input_proxy_host.text())
        self.config.set("proxy_port", self.spin_proxy_port.value())

        # 数据源
        self.config.set("source_bangumi", self.check_source_bangumi.isChecked())
        self.config.set("source_vndb", self.check_source_vndb.isChecked())
        self.config.set("source_ymgal", self.check_source_ymgal.isChecked())
        self.config.set("source_dlsite", self.check_source_dlsite.isChecked())
        self.config.set("search_all_sources", self.check_search_all.isChecked())
        self.config.set("search_timeout", self.spin_search_timeout.value())

        # === 工具设置 ===
        # 外部工具
        self.config.set("le_default_path", self.input_le.text())
        self.config.set("magpie_path", self.input_magpie.text())

        # 处理开机自启动
        self._handle_autostart_setting()

        self.accept()

    def _handle_autostart_setting(self):
        """Handle Windows autostart with a normal per-user Run entry."""
        if sys.platform != 'win32':
            return

        app_name = "PotatoVN"
        autostart_enabled = self.config.get("autostart_enabled", False)

        try:
            self._remove_legacy_startup_script(app_name)

            if autostart_enabled:
                self._set_registry_autostart(app_name, self._build_autostart_command())
            else:
                self._remove_registry_autostart(app_name)
        except PermissionError:
            QMessageBox.warning(
                self,
                "权限错误",
                "无法修改自启动设置，请检查当前用户权限。"
            )
        except Exception as e:
            QMessageBox.warning(
                self,
                "错误",
                f"设置自启动时发生错误：{e}"
            )

    def _set_registry_autostart(self, app_name, command_line):
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        key = winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            key_path,
            0,
            winreg.KEY_SET_VALUE
        )
        try:
            winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, command_line)
        finally:
            winreg.CloseKey(key)

    def _remove_registry_autostart(self, app_name):
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        try:
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                key_path,
                0,
                winreg.KEY_SET_VALUE
            )
        except FileNotFoundError:
            return

        try:
            try:
                winreg.DeleteValue(key, app_name)
            except FileNotFoundError:
                pass
        finally:
            winreg.CloseKey(key)

    def _remove_legacy_startup_script(self, app_name):
        startup_script_path = self._get_autostart_script_path(app_name)
        if os.path.exists(startup_script_path):
            os.remove(startup_script_path)

    def _get_autostart_script_path(self, app_name):
        startup_dir = self._get_windows_startup_dir()
        return os.path.join(startup_dir, f"{app_name}_autostart.vbs")

    def _get_windows_startup_dir(self):
        appdata_dir = os.environ.get("APPDATA", "").strip()
        if not appdata_dir:
            raise RuntimeError("未找到 APPDATA，无法定位 Windows 启动目录。")
        startup_dir = os.path.join(
            appdata_dir,
            "Microsoft",
            "Windows",
            "Start Menu",
            "Programs",
            "Startup",
        )
        return startup_dir

    def _build_autostart_command(self):
        target, args = self._get_autostart_launch_parts()
        return subprocess.list2cmdline([target, *args])

    def _get_autostart_launch_parts(self):
        args = []

        if getattr(sys, "frozen", False):
            target = os.path.normpath(sys.executable)
        else:
            python_dir = os.path.dirname(sys.executable)
            pythonw_path = os.path.join(python_dir, "pythonw.exe")
            target = pythonw_path if os.path.exists(pythonw_path) else sys.executable
            args.append(os.path.join(os.path.normpath(BASE_DIR), "main.py"))

        if self.config.get("start_minimized", False):
            args.append("--minimized")

        return target, args


