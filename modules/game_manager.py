import os
import json
import uuid
import subprocess
import datetime
import time
import psutil  # Added psutil
import shutil
import urllib.request
import ctypes
import ctypes.wintypes
import zipfile

AudioUtilities = None
ISimpleAudioVolume = None
comtypes = None
PYCAW_AVAILABLE = False

try:
    import comtypes
    from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume
    PYCAW_AVAILABLE = True
except ImportError:
    print("Warning: pycaw or comtypes not found. Background mute disabled.")

# Magpie API 常量
# 参考: https://github.com/Blinue/Magpie/wiki/以编程方式与-Magpie-交互
MAGPIE_SCALING_WINDOW_CLASS = "Window_Magpie_967EB565-6F73-4E94-AE53-00CC42592A22"

from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QPushButton, QScrollArea,
                             QLabel, QFileDialog, QFrame, QHBoxLayout, QLayout,
                             QProgressDialog, QMessageBox, QStackedWidget,
                             QDialog, QLineEdit, QCheckBox, QFormLayout, QListWidget,
                             QListWidgetItem, QGroupBox, QFileIconProvider, QTableWidget,
                             QTableWidgetItem, QHeaderView, QAbstractItemView, QProgressBar, QMenu,
                             QComboBox, QTextEdit, QInputDialog, QSystemTrayIcon, QApplication)
from PyQt6.QtWidgets import QSplitter, QSizePolicy
from PyQt6.QtCore import Qt, QPoint, QRect, QSize, QThread, pyqtSignal, QFileInfo, QTimer, QObject
from PyQt6.QtGui import QPixmap, QDragEnterEvent, QDropEvent, QAction

# Import Metadata Manager
from .metadata.manager import MetadataManager, MetadataWorker
from .game_library.launcher import executable_command, steam_run_uri
from .game_library.images import download_image
from .game_library.metadata_merge import (
    apply_metadata as apply_metadata_to_record,
    metadata_match_score,
)
from .game_library.models import Game as DomainGame
from .game_library.repository import GameLibraryConfig, GameRepository
from .game_library.steam_local import SteamLocalScanner
from .game_library.steam_web import SteamWebApiClient

# Import Settings Dialog
from .settings_dialog import GlobalSettingsDialog
from .shell_gateway import ShellGateway
from .config_manager import (
    BASE_DIR as APP_BASE_DIR,
    CACHE_DIR,
    ConfigManager as AppConfigManager,
    ensure_dirs,
)

# Configuration for data storage
# Always anchor cache/config paths to the application directory instead of cwd.
DATA_DIR = CACHE_DIR
GAMES_JSON_PATH = os.path.join(DATA_DIR, 'games.json')
CONFIG_JSON_PATH = os.path.join(DATA_DIR, 'config.json')
GAME_CONFIG_JSON_PATH = os.path.join(DATA_DIR, 'game_library_config.json')

# Ensure the data directory exists
ensure_dirs()
os.makedirs(DATA_DIR, exist_ok=True)

class ConfigManager(GameLibraryConfig):
    def __init__(self):
        self.app_config = AppConfigManager()
        super().__init__(GAME_CONFIG_JSON_PATH, legacy_path=CONFIG_JSON_PATH)

    def get(self, key, default=None):
        if key in self.config:
            return super().get(key, default)
        return self.app_config.get(key, default)

    def set(self, key, value):
        if key in self.config:
            return super().set(key, value)
        return self.app_config.set(key, value)



class AnnualReportDialog(QDialog):
    """Dialog displaying annual gaming statistics and report."""

    def __init__(self, games: list, parent=None):
        super().__init__(parent)
        self.games = games
        self.current_year = datetime.datetime.now().year
        self.selected_year = self.current_year
        self.setWindowTitle("📊 年度游玩报告")
        self.setMinimumSize(700, 600)
        self.setup_ui()
        self.calculate_and_display_stats()

    def setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Header with gradient background
        header = QFrame()
        header.setFixedHeight(120)
        header.setStyleSheet("""
            QFrame {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #667eea, stop:1 #764ba2);
            }
        """)
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(30, 20, 30, 20)

        # Year selector row
        year_row = QHBoxLayout()

        title_label = QLabel("🎮 年度游玩报告")
        title_label.setStyleSheet("color: white; font-size: 28px; font-weight: bold;")
        year_row.addWidget(title_label)

        year_row.addStretch()

        # Year dropdown
        self.year_combo = QComboBox()
        self.year_combo.setStyleSheet("""
            QComboBox {
                background-color: rgba(255,255,255,0.2);
                color: white;
                border: 1px solid rgba(255,255,255,0.3);
                border-radius: 6px;
                padding: 8px 15px;
                font-size: 16px;
                font-weight: bold;
                min-width: 100px;
            }
            QComboBox::drop-down {
                border: none;
                width: 30px;
            }
            QComboBox::down-arrow {
                image: none;
                border: none;
            }
            QComboBox QAbstractItemView {
                background-color: white;
                color: #333;
                selection-background-color: #667eea;
            }
        """)
        # Add years from current year to 5 years ago
        for year in range(self.current_year, self.current_year - 6, -1):
            self.year_combo.addItem(str(year), year)
        self.year_combo.currentIndexChanged.connect(self.on_year_changed)
        year_row.addWidget(self.year_combo)

        header_layout.addLayout(year_row)
        main_layout.addWidget(header)

        # Content area with scroll
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("""
            QScrollArea {
                border: none;
                background-color: #f5f7fa;
            }
        """)

        content_widget = QWidget()
        content_widget.setStyleSheet("background-color: #f5f7fa;")
        self.content_layout = QVBoxLayout(content_widget)
        self.content_layout.setContentsMargins(30, 25, 30, 25)
        self.content_layout.setSpacing(20)

        # Stats cards row
        stats_row = QHBoxLayout()
        stats_row.setSpacing(15)

        # Total play time card
        self.total_time_card = self._create_stat_card("⏱️ 总游玩时长", "0 小时", "#4CAF50")
        stats_row.addWidget(self.total_time_card)

        # Games played card
        self.games_count_card = self._create_stat_card("🎲 游玩游戏数", "0 款", "#2196F3")
        stats_row.addWidget(self.games_count_card)

        # Sessions count card
        self.sessions_card = self._create_stat_card("🔄 游玩次数", "0 次", "#9C27B0")
        stats_row.addWidget(self.sessions_card)

        self.content_layout.addLayout(stats_row)

        # Most played game section
        most_played_frame = QFrame()
        most_played_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 12px;
                border: 1px solid #e0e0e0;
            }
        """)
        most_played_layout = QVBoxLayout(most_played_frame)
        most_played_layout.setContentsMargins(20, 15, 20, 15)

        mp_title = QLabel("👑 最常玩的游戏")
        mp_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #333; border: none;")
        most_played_layout.addWidget(mp_title)

        self.most_played_content = QHBoxLayout()
        self.most_played_content.setSpacing(15)

        self.mp_cover = QLabel()
        self.mp_cover.setFixedSize(80, 100)
        self.mp_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mp_cover.setStyleSheet("""
            QLabel {
                background-color: #f0f0f0;
                border-radius: 8px;
                border: 1px solid #ddd;
                color: #aaa;
            }
        """)
        self.mp_cover.setText("🎮")
        self.most_played_content.addWidget(self.mp_cover)

        mp_info = QVBoxLayout()
        self.mp_name = QLabel("暂无数据")
        self.mp_name.setStyleSheet("font-size: 18px; font-weight: bold; color: #333;")
        mp_info.addWidget(self.mp_name)

        self.mp_time = QLabel("游玩时长: --")
        self.mp_time.setStyleSheet("font-size: 14px; color: #666;")
        mp_info.addWidget(self.mp_time)

        self.mp_sessions = QLabel("游玩次数: --")
        self.mp_sessions.setStyleSheet("font-size: 14px; color: #666;")
        mp_info.addWidget(self.mp_sessions)

        mp_info.addStretch()
        self.most_played_content.addLayout(mp_info, stretch=1)
        most_played_layout.addLayout(self.most_played_content)

        self.content_layout.addWidget(most_played_frame)

        # Monthly activity section
        monthly_frame = QFrame()
        monthly_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 12px;
                border: 1px solid #e0e0e0;
            }
        """)
        monthly_layout = QVBoxLayout(monthly_frame)
        monthly_layout.setContentsMargins(20, 15, 20, 15)

        monthly_title = QLabel("📅 月度活跃度")
        monthly_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #333; border: none;")
        monthly_layout.addWidget(monthly_title)

        # Grid for monthly bars
        self.monthly_grid = QHBoxLayout()
        self.monthly_grid.setSpacing(8)
        self.monthly_bars = []

        months = ["1月", "2月", "3月", "4月", "5月", "6月",
                  "7月", "8月", "9月", "10月", "11月", "12月"]
        for month in months:
            bar_widget = self._create_month_bar(month, 0)
            self.monthly_bars.append(bar_widget)
            self.monthly_grid.addWidget(bar_widget)

        monthly_layout.addLayout(self.monthly_grid)
        self.content_layout.addWidget(monthly_frame)

        # Favorite tags section
        tags_frame = QFrame()
        tags_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 12px;
                border: 1px solid #e0e0e0;
            }
        """)
        tags_layout = QVBoxLayout(tags_frame)
        tags_layout.setContentsMargins(20, 15, 20, 15)

        tags_title = QLabel("🏷️ 偏好游戏类型")
        tags_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #333; border: none;")
        tags_layout.addWidget(tags_title)

        self.tags_container = QHBoxLayout()
        self.tags_container.setSpacing(10)
        tags_layout.addLayout(self.tags_container)

        self.no_tags_label = QLabel("暂无标签数据")
        self.no_tags_label.setStyleSheet("color: #999; font-size: 14px; padding: 20px;")
        self.no_tags_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tags_layout.addWidget(self.no_tags_label)

        self.content_layout.addWidget(tags_frame)

        # Word cloud section (简易词云展示)
        wordcloud_frame = QFrame()
        wordcloud_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 12px;
                border: 1px solid #e0e0e0;
            }
        """)
        wordcloud_layout = QVBoxLayout(wordcloud_frame)
        wordcloud_layout.setContentsMargins(20, 15, 20, 15)

        wc_title = QLabel("☁️ 游戏标签词云")
        wc_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #333; border: none;")
        wordcloud_layout.addWidget(wc_title)

        self.wordcloud_container = QFrame()
        self.wordcloud_container.setMinimumHeight(120)
        self.wordcloud_container.setStyleSheet("border: none;")
        self.wordcloud_layout = QVBoxLayout(self.wordcloud_container)
        self.wordcloud_layout.setContentsMargins(0, 10, 0, 10)
        self.wordcloud_layout.setSpacing(8)
        wordcloud_layout.addWidget(self.wordcloud_container)

        self.no_wordcloud_label = QLabel("暂无足够的标签数据生成词云")
        self.no_wordcloud_label.setStyleSheet("color: #999; font-size: 14px; padding: 20px;")
        self.no_wordcloud_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        wordcloud_layout.addWidget(self.no_wordcloud_label)

        self.content_layout.addWidget(wordcloud_frame)

        # Favorite developer section
        developer_frame = QFrame()
        developer_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 12px;
                border: 1px solid #e0e0e0;
            }
        """)
        developer_layout = QVBoxLayout(developer_frame)
        developer_layout.setContentsMargins(20, 15, 20, 15)

        dev_title = QLabel("🏢 最喜欢的游戏会社")
        dev_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #333; border: none;")
        developer_layout.addWidget(dev_title)

        self.developer_container = QVBoxLayout()
        self.developer_container.setSpacing(10)
        developer_layout.addLayout(self.developer_container)

        self.no_developer_label = QLabel("暂无开发商数据")
        self.no_developer_label.setStyleSheet("color: #999; font-size: 14px; padding: 20px;")
        self.no_developer_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        developer_layout.addWidget(self.no_developer_label)

        self.content_layout.addWidget(developer_frame)

        self.content_layout.addStretch()

        scroll.setWidget(content_widget)
        main_layout.addWidget(scroll, stretch=1)

        # Footer
        footer = QFrame()
        footer.setStyleSheet("background-color: white; border-top: 1px solid #e0e0e0;")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(20, 15, 20, 15)
        footer_layout.addStretch()

        btn_close = QPushButton("关闭")
        btn_close.setStyleSheet("""
            QPushButton {
                background-color: #667eea;
                color: white;
                padding: 10px 30px;
                border-radius: 6px;
                font-weight: bold;
                font-size: 14px;
                border: none;
            }
            QPushButton:hover {
                background-color: #5a6fd6;
            }
        """)
        btn_close.clicked.connect(self.accept)
        footer_layout.addWidget(btn_close)

        main_layout.addWidget(footer)

    def _create_stat_card(self, title: str, value: str, color: str) -> QFrame:
        """Create a statistics card widget."""
        card = QFrame()
        card.setStyleSheet(f"""
            QFrame {{
                background-color: white;
                border-radius: 12px;
                border: 1px solid #e0e0e0;
            }}
        """)
        card.setMinimumHeight(100)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 15, 20, 15)
        layout.setSpacing(8)

        title_label = QLabel(title)
        title_label.setStyleSheet("font-size: 13px; color: #666; border: none;")
        layout.addWidget(title_label)

        value_label = QLabel(value)
        value_label.setObjectName("value_label")
        value_label.setStyleSheet(f"font-size: 24px; font-weight: bold; color: {color}; border: none;")
        layout.addWidget(value_label)

        layout.addStretch()
        return card

    def _create_month_bar(self, month: str, percentage: float) -> QWidget:
        """Create a vertical bar for monthly activity."""
        widget = QWidget()
        widget.setFixedWidth(45)
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)

        # Bar container
        bar_container = QFrame()
        bar_container.setFixedSize(30, 100)
        bar_container.setStyleSheet("""
            QFrame {
                background-color: #e8e8e8;
                border-radius: 4px;
            }
        """)

        # Inner bar (filled part)
        bar_fill = QFrame(bar_container)
        bar_fill.setObjectName("bar_fill")
        height = int(100 * (percentage / 100)) if percentage > 0 else 0
        bar_fill.setGeometry(0, 100 - height, 30, height)
        bar_fill.setStyleSheet("""
            QFrame {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #667eea, stop:1 #764ba2);
                border-radius: 4px;
            }
        """)

        layout.addWidget(bar_container, alignment=Qt.AlignmentFlag.AlignCenter)

        # Month label
        label = QLabel(month)
        label.setStyleSheet("font-size: 11px; color: #666;")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(label)

        return widget

    def _update_month_bar(self, index: int, percentage: float):
        """Update a month bar's fill height."""
        if 0 <= index < len(self.monthly_bars):
            bar_widget = self.monthly_bars[index]
            bar_container = bar_widget.findChild(QFrame)
            if bar_container:
                bar_fill = bar_container.findChild(QFrame, "bar_fill")
                if bar_fill:
                    height = int(100 * (percentage / 100)) if percentage > 0 else 0
                    bar_fill.setGeometry(0, 100 - height, 30, height)

    def on_year_changed(self, index):
        """Handle year selection change."""
        self.selected_year = self.year_combo.currentData()
        self.calculate_and_display_stats()

    def calculate_and_display_stats(self):
        """Calculate statistics for the selected year and update the UI."""
        year = self.selected_year

        # Initialize counters
        total_duration = 0.0
        games_played = set()
        total_sessions = 0
        monthly_durations = [0.0] * 12
        game_durations = {}  # game_id -> total_duration
        game_sessions = {}   # game_id -> session_count
        tag_counts = {}      # tag -> count (weighted by play time)
        developer_counts = {}  # developer -> total_duration

        # Process all games
        for game in self.games:
            play_history = game.play_history if hasattr(game, 'play_history') else []

            for session in play_history:
                # Parse session start time
                start_time_str = session.get('start_time', '')
                if not start_time_str:
                    continue

                try:
                    if 'T' in start_time_str:
                        session_time = datetime.datetime.fromisoformat(start_time_str)
                    else:
                        session_time = datetime.datetime.strptime(start_time_str, "%Y-%m-%d %H:%M:%S")
                except (ValueError, TypeError):
                    continue

                # Check if session is in the selected year
                if session_time.year != year:
                    continue

                duration = session.get('duration', 0)

                # Update counters
                total_duration += duration
                total_sessions += 1
                games_played.add(game.id)
                monthly_durations[session_time.month - 1] += duration

                # Track per-game stats
                if game.id not in game_durations:
                    game_durations[game.id] = 0
                    game_sessions[game.id] = 0
                game_durations[game.id] += duration
                game_sessions[game.id] += 1

                # Track tags (weighted by duration)
                for tag in (game.tags or []):
                    if tag not in tag_counts:
                        tag_counts[tag] = 0
                    tag_counts[tag] += duration

                # Track developers (weighted by duration)
                developer = getattr(game, 'developer', '') or ''
                if developer and developer.strip() and developer.lower() not in ['unknown', 'unknown developer', '未知']:
                    dev_name = developer.strip()
                    if dev_name not in developer_counts:
                        developer_counts[dev_name] = 0
                    developer_counts[dev_name] += duration

        # Update total time card
        hours = int(total_duration // 3600)
        minutes = int((total_duration % 3600) // 60)
        time_str = f"{hours} 小时 {minutes} 分"
        self.total_time_card.findChild(QLabel, "value_label").setText(time_str)

        # Update games count card
        self.games_count_card.findChild(QLabel, "value_label").setText(f"{len(games_played)} 款")

        # Update sessions card
        self.sessions_card.findChild(QLabel, "value_label").setText(f"{total_sessions} 次")

        # Update most played game
        if game_durations:
            most_played_id = max(game_durations, key=game_durations.get)
            most_played_game = next((g for g in self.games if g.id == most_played_id), None)

            if most_played_game:
                self.mp_name.setText(most_played_game.title)
                mp_hours = int(game_durations[most_played_id] // 3600)
                mp_mins = int((game_durations[most_played_id] % 3600) // 60)
                self.mp_time.setText(f"游玩时长: {mp_hours} 小时 {mp_mins} 分")
                self.mp_sessions.setText(f"游玩次数: {game_sessions[most_played_id]} 次")

                # Load cover
                if most_played_game.icon_path and os.path.exists(most_played_game.icon_path):
                    pixmap = QPixmap(most_played_game.icon_path)
                    if not pixmap.isNull():
                        self.mp_cover.setPixmap(pixmap.scaled(
                            self.mp_cover.size(),
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation
                        ))
                        self.mp_cover.setText("")
        else:
            self.mp_name.setText("暂无数据")
            self.mp_time.setText("游玩时长: --")
            self.mp_sessions.setText("游玩次数: --")
            self.mp_cover.setText("🎮")
            self.mp_cover.setPixmap(QPixmap())

        # Update monthly bars
        max_monthly = max(monthly_durations) if monthly_durations else 1
        for i, duration in enumerate(monthly_durations):
            percentage = (duration / max_monthly * 100) if max_monthly > 0 else 0
            self._update_month_bar(i, percentage)

        # Update tags
        # Clear existing tags
        while self.tags_container.count():
            item = self.tags_container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if tag_counts:
            self.no_tags_label.hide()
            # Sort tags by count (duration) and take top 5
            sorted_tags = sorted(tag_counts.items(), key=lambda x: x[1], reverse=True)[:5]
            colors = ["#667eea", "#764ba2", "#f093fb", "#f5576c", "#4facfe"]

            for i, (tag, count) in enumerate(sorted_tags):
                tag_widget = QLabel(f"  {tag}  ")
                color = colors[i % len(colors)]
                tag_widget.setStyleSheet(f"""
                    QLabel {{
                        background-color: {color};
                        color: white;
                        padding: 8px 16px;
                        border-radius: 16px;
                        font-size: 13px;
                        font-weight: 500;
                    }}
                """)
                self.tags_container.addWidget(tag_widget)
            self.tags_container.addStretch()
        else:
            self.no_tags_label.show()

        # Update word cloud
        self._update_wordcloud(tag_counts)

        # Update developers
        self._update_developers(developer_counts)

    def _update_wordcloud(self, tag_counts: dict):
        """Update the word cloud display with tag data."""
        # Clear existing
        while self.wordcloud_layout.count():
            item = self.wordcloud_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                while item.layout().count():
                    sub_item = item.layout().takeAt(0)
                    if sub_item.widget():
                        sub_item.widget().deleteLater()

        if not tag_counts or len(tag_counts) < 3:
            self.no_wordcloud_label.show()
            self.wordcloud_container.hide()
            return

        self.no_wordcloud_label.hide()
        self.wordcloud_container.show()

        # Get top 15 tags for word cloud
        sorted_tags = sorted(tag_counts.items(), key=lambda x: x[1], reverse=True)[:15]
        if not sorted_tags:
            return

        max_count = sorted_tags[0][1]
        min_count = sorted_tags[-1][1] if len(sorted_tags) > 1 else max_count

        # Create word cloud rows
        import random
        random.shuffle(sorted_tags)  # Shuffle for more natural look

        # Split into 3 rows
        rows = [[], [], []]
        for i, tag_data in enumerate(sorted_tags):
            rows[i % 3].append(tag_data)

        colors = ["#667eea", "#764ba2", "#f093fb", "#f5576c", "#4facfe",
                  "#43e97b", "#38f9d7", "#fa709a", "#fee140", "#30cfd0"]

        for row_tags in rows:
            if not row_tags:
                continue

            row_widget = QWidget()
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(10)
            row_layout.addStretch()

            for tag, count in row_tags:
                # Calculate font size based on count (12-24px range)
                if max_count > min_count:
                    ratio = (count - min_count) / (max_count - min_count)
                else:
                    ratio = 0.5
                font_size = int(12 + ratio * 12)

                color = random.choice(colors)
                tag_label = QLabel(tag)
                tag_label.setStyleSheet(f"""
                    QLabel {{
                        color: {color};
                        font-size: {font_size}px;
                        font-weight: {'bold' if ratio > 0.5 else 'normal'};
                        padding: 4px 8px;
                    }}
                """)
                row_layout.addWidget(tag_label)

            row_layout.addStretch()
            self.wordcloud_layout.addWidget(row_widget)

    def _update_developers(self, developer_counts: dict):
        """Update the developers section."""
        # Clear existing
        while self.developer_container.count():
            item = self.developer_container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not developer_counts:
            self.no_developer_label.show()
            return

        self.no_developer_label.hide()

        # Sort by duration and take top 5
        sorted_devs = sorted(developer_counts.items(), key=lambda x: x[1], reverse=True)[:5]
        max_duration = sorted_devs[0][1] if sorted_devs else 1

        colors = ["#FFD700", "#C0C0C0", "#CD7F32", "#667eea", "#764ba2"]
        medals = ["🥇", "🥈", "🥉", "4.", "5."]

        for i, (developer, duration) in enumerate(sorted_devs):
            dev_widget = QFrame()
            dev_widget.setStyleSheet("""
                QFrame {
                    background-color: #f8f9fa;
                    border-radius: 8px;
                    border: 1px solid #e9ecef;
                }
            """)
            dev_layout = QHBoxLayout(dev_widget)
            dev_layout.setContentsMargins(15, 10, 15, 10)
            dev_layout.setSpacing(12)

            # Rank medal/number
            rank_label = QLabel(medals[i] if i < len(medals) else f"{i+1}.")
            rank_label.setStyleSheet(f"font-size: 18px; min-width: 30px; border: none;")
            dev_layout.addWidget(rank_label)

            # Developer name
            name_label = QLabel(developer)
            name_label.setStyleSheet("font-size: 14px; font-weight: bold; color: #333; border: none;")
            dev_layout.addWidget(name_label, stretch=1)

            # Progress bar showing relative time
            progress = QProgressBar()
            progress.setFixedWidth(150)
            progress.setFixedHeight(8)
            progress.setTextVisible(False)
            progress.setMaximum(100)
            progress.setValue(int((duration / max_duration) * 100))
            color = colors[i] if i < len(colors) else "#667eea"
            progress.setStyleSheet(f"""
                QProgressBar {{
                    background-color: #e9ecef;
                    border-radius: 4px;
                    border: none;
                }}
                QProgressBar::chunk {{
                    background-color: {color};
                    border-radius: 4px;
                }}
            """)
            dev_layout.addWidget(progress)

            # Duration text
            hours = int(duration // 3600)
            mins = int((duration % 3600) // 60)
            time_label = QLabel(f"{hours}h {mins}m")
            time_label.setStyleSheet("font-size: 12px; color: #666; min-width: 60px; border: none;")
            time_label.setAlignment(Qt.AlignmentFlag.AlignRight)
            dev_layout.addWidget(time_label)

            self.developer_container.addWidget(dev_widget)


class PendingGame:
    def __init__(
        self,
        title,
        exe_path,
        working_dir,
        icon_path=None,
        is_archive=False,
        media_kind="game",
    ):
        self.title = title
        self.exe_path = exe_path
        self.working_dir = working_dir
        self.icon_path = icon_path
        self.is_archive = is_archive
        self.media_kind = media_kind


class SteamHelper:
    """Steam 集成助手类"""

    # Steam header 图片尺寸：460x215 或 920x430
    HEADER_URL_TEMPLATE = "https://steamcdn-a.akamaihd.net/steam/apps/{app_id}/header.jpg"
    LIBRARY_HEADER_URL = "https://steamcdn-a.akamaihd.net/steam/apps/{app_id}/library_hero.jpg"

    @staticmethod
    def find_steam_path():
        """查找 Steam 安装路径"""
        return SteamLocalScanner.find_steam_path()

    @staticmethod
    def get_steam_library_folders(steam_path):
        """获取所有 Steam 库文件夹"""
        return SteamLocalScanner.library_folders(steam_path)

    @staticmethod
    def scan_steam_games(steam_path=None):
        """扫描 Steam 游戏库，返回游戏列表"""
        return [
            item.to_dict()
            for item in SteamLocalScanner().scan(steam_path)
        ]

    @staticmethod
    def parse_appmanifest(acf_path, steamapps_folder):
        """解析 appmanifest_*.acf 文件"""
        item = SteamLocalScanner.parse_manifest(acf_path, steamapps_folder)
        return item.to_dict() if item else None

    @staticmethod
    def get_header_url(app_id):
        """获取 Steam 游戏 header 图片 URL"""
        return SteamHelper.HEADER_URL_TEMPLATE.format(app_id=app_id)

    @staticmethod
    def get_library_hero_url(app_id):
        """获取 Steam 库大图 URL (更大更清晰)"""
        return SteamHelper.LIBRARY_HEADER_URL.format(app_id=app_id)

    @staticmethod
    def launch_steam_game(app_id):
        """通过 Steam 启动游戏"""
        os.startfile(steam_run_uri(app_id))

    @staticmethod
    def search_steam_app_id(game_title):
        """Deprecated synchronous helper; use the Steam metadata worker."""
        return None


class SteamHeaderDownloader(QThread):
    """后台下载 Steam Header 图片的线程"""
    finished = pyqtSignal(str, str)  # game_id, local_path

    def __init__(self, game_id, app_id, save_dir):
        super().__init__()
        self.game_id = game_id
        self.app_id = app_id
        self.save_dir = save_dir
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()

    def run(self):
        try:
            os.makedirs(self.save_dir, exist_ok=True)
            save_path = os.path.join(self.save_dir, f"steam_header_{self.app_id}.jpg")

            # 如果已存在，直接返回
            if os.path.exists(save_path):
                self.finished.emit(self.game_id, save_path)
                return

            # 先尝试 library_hero (更大)，失败则用 header
            urls = [
                SteamHelper.get_library_hero_url(self.app_id),
                SteamHelper.get_header_url(self.app_id)
            ]

            for url in urls:
                try:
                    result = download_image(
                        url,
                        save_path,
                        timeout=15,
                        cancelled=lambda: self._cancelled or self.isInterruptionRequested(),
                    )
                except Exception:
                    result = ""
                if result:
                    self.finished.emit(self.game_id, result)
                    return

            self.finished.emit(self.game_id, "")
        except Exception as e:
            print(f"Steam header download failed: {e}")
            self.finished.emit(self.game_id, "")


Game = DomainGame


class AutoMetadataScheduler(QObject):
    game_updated = pyqtSignal(str) # game_id
    status_changed = pyqtSignal(str)

    def __init__(self, game_manager):
        super().__init__()
        self.game_manager = game_manager
        self.queue = []
        self.is_processing = False
        self.is_paused = False  # 暂停标志
        self.current_worker = None
        self.current_game = None

    def pause(self):
        """暂停处理队列"""
        self.is_paused = True

    def resume(self):
        """恢复处理队列"""
        self.is_paused = False
        if not self.is_processing and self.queue:
            self.process_next()

    def stop(self):
        self.is_paused = True
        self.queue.clear()
        for worker_name in ("current_worker", "details_worker", "img_worker"):
            worker = getattr(self, worker_name, None)
            if worker and worker.isRunning():
                cancel = getattr(worker, "cancel", None)
                if callable(cancel):
                    cancel()
                else:
                    worker.requestInterruption()

    def queue_game(self, game):
        if not any(g.id == game.id for g in self.queue):
            self.queue.append(game)
            if not self.is_paused:
                self.process_next()

    def process_next(self):
        if self.is_processing or not self.queue or self.is_paused:
            return

        self.is_processing = True
        self.current_game = self.queue.pop(0)

        # Start Search
        # We need a MetadataWorker. Note that GameManager has create_metadata_worker
        self.current_worker = self.game_manager.create_metadata_worker(
            self.current_game.title,
            self.current_game.exe_path,
            media_kind=self.current_game.media_kind,
        )
        self.current_worker.search_finished.connect(self.on_search_finished)
        self.current_worker.start()

    def on_search_finished(self, results):
        if not results:
            self.finalize_current_game(updated=False)
            return

        strong_matches = []
        seen_sources = set()
        for candidate in results:
            confidence = metadata_match_score(self.current_game, candidate)
            source_key = str(candidate.source or "").casefold()
            if confidence >= 0.88 and source_key not in seen_sources:
                strong_matches.append(candidate)
                seen_sources.add(source_key)
        if not strong_matches:
            self.status_changed.emit(
                f"“{self.current_game.title}”匹配置信度较低，请手动确认元数据"
            )
            self.finalize_current_game(updated=False)
            return
        meta = strong_matches[0]
        self._pending_meta = meta  # Store for later use
        if len(strong_matches) > 1:
            self.details_worker = MetadataWorker(self.game_manager.metadata_manager)
            self.details_worker.details_many_finished.connect(self.on_details_many_finished)
            self.details_worker.get_details_many(
                strong_matches,
                media_kind=self.current_game.media_kind,
            )
            return

        # Now fetch details to get characters
        if meta.source and meta.source_id:
            self.details_worker = MetadataWorker(self.game_manager.metadata_manager)
            self.details_worker.details_finished.connect(self.on_details_finished)
            self.details_worker.get_details(meta.source, meta.source_id)
        else:
            # No details to fetch, use search result directly
            self._apply_metadata(meta)

    def on_details_finished(self, detailed_meta):
        """Handle details fetch completion."""
        if detailed_meta:
            self._apply_metadata(detailed_meta)
        else:
            # Fall back to search result
            self._apply_metadata(self._pending_meta)

    def on_details_many_finished(self, detailed_records):
        if not detailed_records:
            self._apply_metadata(self._pending_meta)
            return
        preferred_source = (
            "Steam"
            if self.current_game.media_kind == "game"
            else "VNDB"
        )
        merged = self.game_manager.metadata_manager.merge_records_with_preferences(
            detailed_records,
            field_sources=getattr(self.current_game, "field_sources", {}),
            primary_source=preferred_source,
        )
        self._apply_metadata(merged or self._pending_meta)

    def _apply_metadata(self, meta):
        """Apply metadata to current game."""
        if not meta or not self.current_game:
            self.finalize_current_game(updated=False)
            return

        # Update Game
        game = self.current_game
        apply_metadata_to_record(game, meta, overwrite=True)

        # Handle Cover
        if meta.cover_url:
            cache_dir = os.path.join(DATA_DIR, 'covers')
            if not os.path.exists(cache_dir):
                os.makedirs(cache_dir, exist_ok=True)

            filename = f"auto_{uuid.uuid4().hex}.jpg"
            save_path = os.path.join(cache_dir, filename)

            self.img_worker = ImageDownloaderWorker(meta.cover_url, save_path)
            self.img_worker.finished.connect(self.on_cover_downloaded)
            self.img_worker.start()
        else:
            self.finalize_current_game(updated=True)


    def on_cover_downloaded(self, url, local_path):
        if local_path and os.path.exists(local_path):
            self.current_game.icon_path = local_path
        self.finalize_current_game(updated=True)

    def finalize_current_game(self, updated):
        if updated:
            self.game_manager.save_games()
            self.game_updated.emit(self.current_game.id)
            self.status_changed.emit(f"已更新“{self.current_game.title}”的元数据")

        self.is_processing = False
        self.current_game = None
        self.process_next()

class GameManager:
    ONLINE_METADATA_SOURCES = (
        ("全部", "全部"),
        ("Steam", "Steam"),
        ("Bangumi", "Bangumi"),
        ("VNDB", "VNDB"),
        ("Ymgal", "Ymgal"),
    )
    OFFLINE_METADATA_SOURCES = (
        ("全部本地库", "全部"),
        ("Bangumi 本地库", "Bangumi"),
        ("Ymgal 本地库", "Ymgal"),
    )

    def __init__(self):
        self.games = []
        self.config = ConfigManager()
        self.repository = GameRepository(GAMES_JSON_PATH)
        self.metadata_manager = MetadataManager()
        self.metadata_offline = bool(
            self.config.get("metadata_offline", False)
        )
        self.metadata_offline_source = self._normalize_offline_source(
            self.config.get("metadata_offline_source", "全部")
        )
        self.metadata_manager.set_offline_mode(self.metadata_offline)
        self._save_games_debounce_token = 0

        # Need to initialize scheduler AFTER self.metadata_manager is ready
        # But AutoMetadataScheduler requires 'self' (GameManager) which is not fully init yet?
        # Python passes ref fine.
        # However, AutoMetadataScheduler is a QObject/QWidget, so it must be on Main Thread.
        # GameManager is usually created on Main Thread.
        self.auto_scheduler = None # Will init lazily or explicitly if needed,
                                   # but let's init here if QApplication exists.
        # Assuming GameManager is instantiated after QApplication
        self.auto_scheduler = AutoMetadataScheduler(self)

        self.load_games()

    @staticmethod
    def _normalize_offline_source(source):
        source = str(source or "全部").strip()
        return source if source in {"全部", "Bangumi", "Ymgal"} else "全部"

    def set_metadata_mode(self, offline, source=None):
        """Persist and apply the game library's metadata access mode."""
        self.metadata_offline = bool(offline)
        if source is not None:
            self.metadata_offline_source = self._normalize_offline_source(source)
            self.config.set(
                "metadata_offline_source",
                self.metadata_offline_source,
            )
        self.metadata_manager.set_offline_mode(self.metadata_offline)
        self.config.set("metadata_offline", self.metadata_offline)

    def set_metadata_offline_source(self, source):
        self.metadata_offline_source = self._normalize_offline_source(source)
        self.config.set(
            "metadata_offline_source",
            self.metadata_offline_source,
        )

    def metadata_source_options(self):
        if not self.metadata_offline:
            return self.ONLINE_METADATA_SOURCES
        return tuple(
            (label, source)
            for label, source in self.OFFLINE_METADATA_SOURCES
            if source == self.metadata_offline_source
        )

    def effective_metadata_source(self, requested="全部"):
        if self.metadata_offline:
            return self.metadata_offline_source
        requested = str(requested or "全部").strip()
        return requested or "全部"

    def metadata_mode_status_text(self):
        if not self.metadata_offline:
            return "在线数据源：按游戏类型自动选择"
        if self.metadata_offline_source == "全部":
            return "离线数据库：Bangumi + Ymgal"
        return f"离线数据库：{self.metadata_offline_source}"

    def populate_metadata_source_combo(self, combo):
        """Keep search dialogs consistent with the library-wide mode."""
        combo.clear()
        for label, source in self.metadata_source_options():
            combo.addItem(label, source)

    def load_games(self):
        """Load games from the local JSON file."""
        self.games = self.repository.load()
        if self.repository.last_error:
            print(f"Error loading games from {GAMES_JSON_PATH}: {self.repository.last_error}")

    def save_games(self):
        """Save current games list to the local JSON file."""
        try:
            self.repository.save(self.games)
        except Exception as e:
            print(f"Error saving games to {GAMES_JSON_PATH}: {e}")

    def save_games_debounced(self, delay_ms=500):
        """Coalesce frequent save requests to reduce disk I/O."""
        self._save_games_debounce_token += 1
        token = self._save_games_debounce_token
        QTimer.singleShot(delay_ms, lambda: self._flush_debounced_save(token))

    def _flush_debounced_save(self, token):
        if token != self._save_games_debounce_token:
            return
        self.save_games()

    def add_game(self, path):
        """Add a new game based on the executable path or archive file."""
        if not path or not os.path.exists(path):
            return None

        # Check for duplicates
        norm_path = os.path.normpath(path)
        if any(os.path.normpath(g.exe_path) == norm_path for g in self.games):
            return None

        # Check if it's an archive file
        ext = os.path.splitext(path)[1].lower()
        is_archive = ext in ARCHIVE_EXTENSIONS

        if is_archive:
            # For archives, use filename (without extension) as title
            filename = os.path.basename(path)
            title = os.path.splitext(filename)[0]
            parent_dir = os.path.dirname(path)

            new_game = Game(
                title=title,
                exe_path=path,  # exe_path points to the archive
                working_dir=parent_dir,
                executable_confirmed=False,
                is_archive=True,
                media_kind="visual_novel",
            )
        else:
            # Use parent folder name as title
            parent_dir = os.path.dirname(path)
            title = os.path.basename(parent_dir)

            # Fallback if parent dir is root or empty (unlikely for a valid exe path but good to be safe)
            if not title:
                filename = os.path.basename(path)
                title = os.path.splitext(filename)[0]

            # Explicitly added games are considered confirmed
            new_game = Game(
                title=title,
                exe_path=path,
                executable_confirmed=True,
                media_kind="game",
            )

        self.games.append(new_game)
        self.save_games()

        # Trigger auto metadata fetch
        if self.auto_scheduler:
            self.auto_scheduler.queue_game(new_game)

        return new_game

    def delete_games(self, game_ids: list):
        """Delete multiple games by ID."""
        if not game_ids:
            return

        self.games = [g for g in self.games if g.id not in game_ids]
        self.save_games()

    def get_all_tags(self):
        """Get all unique tags from all games."""
        tags = set()
        for game in self.games:
            if game.tags:
                tags.update(game.tags)
        return tags

    def get_games_by_filter(self, filter_type, filter_value=None):
        """
        Filter games based on filter type.
        filter_type: 'all', 'favorites', 'archives', 'steam', 'tag'
        filter_value: tag name when filter_type is 'tag'
        """
        if filter_type == 'all':
            return self.games
        elif filter_type == 'favorites':
            return [g for g in self.games if g.is_favorite]
        elif filter_type == 'archives':
            return [g for g in self.games if g.is_archive]
        elif filter_type == 'steam':
            return [g for g in self.games if g.steam_app_id]
        elif filter_type == 'tag' and filter_value:
            return [g for g in self.games if filter_value in g.tags]
        return self.games

    def add_game_from_pending(self, pending_game):
        """Add a game from a PendingGame object."""
        if not pending_game or not os.path.exists(pending_game.exe_path):
            return None

        norm_path = os.path.normpath(pending_game.exe_path)
        if any(os.path.normpath(g.exe_path) == norm_path for g in self.games):
            return None

        # Games from scanner/importer are NOT confirmed by default
        new_game = Game(
            title=pending_game.title,
            exe_path=pending_game.exe_path,
            working_dir=pending_game.working_dir,
            icon_path=pending_game.icon_path,
            executable_confirmed=False,
            is_archive=getattr(pending_game, 'is_archive', False),
            media_kind=getattr(pending_game, 'media_kind', 'game'),
        )

        # Apply metadata if available
        if hasattr(pending_game, 'metadata'):
            meta = pending_game.metadata
            new_game.developer = meta.get('developer', '')
            new_game.description = meta.get('summary', '')
            new_game.scraped_id = meta.get('scraped_id')
            new_game.source = meta.get('source')
            if new_game.scraped_id and new_game.source:
                new_game.source_refs[str(new_game.source).casefold()] = str(new_game.scraped_id)
            if meta.get("tags"):
                new_game.tags = list(meta["tags"])
            if meta.get("characters"):
                new_game.characters = list(meta["characters"])
            # If cover was downloaded, pending_game.icon_path is already updated.
        else:
            # If no metadata, queue for auto fetch
            if self.auto_scheduler:
                self.auto_scheduler.queue_game(new_game)

        self.games.append(new_game)
        self.save_games()
        return new_game



    def create_metadata_worker(
        self,
        keyword,
        exe_filename=None,
        source="全部",
        media_kind="visual_novel",
    ):
        """Create a worker thread for metadata search."""
        worker = MetadataWorker(self.metadata_manager)
        worker.search(
            keyword,
            exe_filename,
            self.effective_metadata_source(source),
            media_kind=media_kind,
        )
        return worker

    def identify_game(self, directory):
        """
        Analyze a single directory to see if it qualifies as a game folder.
        Returns PendingGame if valid, else None.
        """
        # Read extensions from config
        target_extensions = set(self.config.get("search_extensions", []))
        if not target_extensions:
             target_extensions = {
                '.xp3', '.arc', '.dat', '.ini', '.dll', '.txt',
                '.pac', '.noa', '.sh', '.bin', '.pck'
            }

        try:
            files = os.listdir(directory)
        except OSError:
            return None

        exes = [f for f in files if f.lower().endswith('.exe')]
        if not exes:
            return None

        # Strict Rule: Must contain at least one file from target_extensions (besides exes)
        has_valid_resource = False
        for f in files:
            if f.lower().endswith('.exe'):
                continue
            _, ext = os.path.splitext(f)
            if ext.lower() in target_extensions:
                has_valid_resource = True
                break

        if not has_valid_resource:
            return None

        # Identify main executable
        selected_exe = None

        # 1. Name Match: Exe name matches parent folder name
        folder_name = os.path.basename(directory)
        for exe in exes:
            exe_name = os.path.splitext(exe)[0]
            if exe_name.lower() == folder_name.lower():
                selected_exe = exe
                break

        # 2. Heuristic: Largest file size
        if not selected_exe:
            exes_with_size = []
            for exe in exes:
                full_path = os.path.join(directory, exe)
                try:
                    size = os.path.getsize(full_path)
                    exes_with_size.append((exe, size))
                except OSError:
                    pass

            if exes_with_size:
                exes_with_size.sort(key=lambda x: x[1], reverse=True)
                selected_exe = exes_with_size[0][0]

        if selected_exe:
            exe_path = os.path.join(directory, selected_exe)
            # Look for icon
            icon_path = None
            potential_icons = ['icon.ico', 'icon.png', 'folder.jpg', 'cover.jpg']
            for icon in potential_icons:
                if icon in files:
                    icon_path = os.path.join(directory, icon)
                    break

            return PendingGame(
                title=folder_name,
                exe_path=exe_path,
                working_dir=directory,
                icon_path=icon_path,
                media_kind="visual_novel",
            )
        return None

    def scan_folder(self, folder_path, recursive=False):
        """
        Scans a folder for games based on specific rules.
        Returns a list of PendingGame objects.
        Also detects archive files (.zip, .7z, .rar) as potential game packages.
        """
        pending_games = []

        # Scanning Strategy
        if recursive:
            # Recursive mode: Walk everything
            for root, dirs, files in os.walk(folder_path):
                pg = self.identify_game(root)
                if pg:
                    pending_games.append(pg)
                # Also check for archives in this directory
                for f in files:
                    ext = os.path.splitext(f)[1].lower()
                    if ext in ARCHIVE_EXTENSIONS:
                        archive_path = os.path.join(root, f)
                        pg = self._create_pending_from_archive(archive_path)
                        if pg:
                            pending_games.append(pg)
        else:
            # Default mode: Scan immediate subdirectories and files
            try:
                for entry in os.scandir(folder_path):
                    if entry.is_dir():
                        pg = self.identify_game(entry.path)
                        if pg:
                            pending_games.append(pg)
                    elif entry.is_file():
                        # Check if it's an archive
                        ext = os.path.splitext(entry.name)[1].lower()
                        if ext in ARCHIVE_EXTENSIONS:
                            pg = self._create_pending_from_archive(entry.path)
                            if pg:
                                pending_games.append(pg)
            except OSError:
                pass

        return pending_games

    def _create_pending_from_archive(self, archive_path):
        """Create a PendingGame object from an archive file."""
        if not os.path.exists(archive_path):
            return None

        filename = os.path.basename(archive_path)
        title = os.path.splitext(filename)[0]
        parent_dir = os.path.dirname(archive_path)

        return PendingGame(
            title=title,
            exe_path=archive_path,  # exe_path points to the archive
            working_dir=parent_dir,
            icon_path=None,
            is_archive=True,
            media_kind="visual_novel",
        )

class ScanWorker(QThread):
    progress_signal = pyqtSignal(str) # Emits current folder being scanned (optional, not used in simple implementation)
    finished_signal = pyqtSignal(list) # Emits list of found exe paths

    def __init__(self, folder_path, recursive, game_manager):
        super().__init__()
        self.folder_path = folder_path
        self.recursive = recursive
        self.game_manager = game_manager
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()

    def run(self):
        # We delegate the actual scanning logic to GameManager to keep logic centralized,
        # but we run it in this thread.
        # Note: GameManager.scan_folder is synchronous, so it works here.
        # It now returns PendingGame objects

        # To support progress updates, we might need to modify scan_folder to accept a callback
        # or implement walking here. For simplicity, we just emit a generic "Scanning..."
        # message continuously or just wait.
        # Ideally, we refactor scan_folder to be a generator or take a callback.

        # Let's override scan_folder effectively here for progress reporting if we want strictly
        # better UI, but for now sticking to the requested architecture:

        # Re-implementing parts of scan_folder logic here to allow emitting progress
        pending_games = []

        if self.recursive:
            for root, dirs, files in os.walk(self.folder_path):
                if self._cancelled or self.isInterruptionRequested():
                    break
                self.progress_signal.emit(f"Scanning: {root}")
                pg = self.game_manager.identify_game(root)
                if pg:
                    pending_games.append(pg)
                # Also check for archives
                for f in files:
                    ext = os.path.splitext(f)[1].lower()
                    if ext in ARCHIVE_EXTENSIONS:
                        archive_path = os.path.join(root, f)
                        pg = self.game_manager._create_pending_from_archive(archive_path)
                        if pg:
                            pending_games.append(pg)
        else:
            try:
                # Get total count for progress estimation if needed, but ScandirIterator has no len
                # Just iterate
                for entry in os.scandir(self.folder_path):
                    if self._cancelled or self.isInterruptionRequested():
                        break
                    if entry.is_dir():
                        self.progress_signal.emit(f"Checking: {entry.name}")
                        pg = self.game_manager.identify_game(entry.path)
                        if pg:
                            pending_games.append(pg)
                    elif entry.is_file():
                        # Check for archives
                        ext = os.path.splitext(entry.name)[1].lower()
                        if ext in ARCHIVE_EXTENSIONS:
                            self.progress_signal.emit(f"Found archive: {entry.name}")
                            pg = self.game_manager._create_pending_from_archive(entry.path)
                            if pg:
                                pending_games.append(pg)
            except OSError:
                pass

        self.finished_signal.emit(pending_games)


class SteamScanWorker(QThread):
    progress_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(list)
    error_signal = pyqtSignal(str)

    def __init__(self, steam_path, parent=None):
        super().__init__(parent)
        self.steam_path = steam_path
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()

    def run(self):
        try:
            records = SteamLocalScanner().scan(
                self.steam_path,
                cancelled=lambda: self._cancelled or self.isInterruptionRequested(),
                progress=self.progress_signal.emit,
            )
            self.finished_signal.emit([record.to_dict() for record in records])
        except Exception as error:
            self.error_signal.emit(str(error))


class SteamAccountSyncWorker(QThread):
    finished_signal = pyqtSignal(list)
    error_signal = pyqtSignal(str)

    def __init__(self, api_key, steam_id, parent=None):
        super().__init__(parent)
        self.api_key = api_key
        self.steam_id = steam_id

    def run(self):
        try:
            games = SteamWebApiClient(self.api_key).get_owned_games(self.steam_id)
            self.finished_signal.emit([
                {
                    "app_id": game.app_id,
                    "name": game.name or f"Steam Game {game.app_id}",
                    "install_path": "",
                    "playtime_minutes": game.playtime_minutes,
                    "recent_playtime_minutes": game.recent_playtime_minutes,
                    "icon_hash": game.icon_hash,
                    "account_sync": True,
                }
                for game in games
            ])
        except Exception as error:
            self.error_signal.emit(str(error))


class SteamAchievementsWorker(QThread):
    finished_signal = pyqtSignal(list)
    error_signal = pyqtSignal(str)

    def __init__(self, api_key, steam_id, app_id, parent=None):
        super().__init__(parent)
        self.api_key = api_key
        self.steam_id = steam_id
        self.app_id = app_id

    def run(self):
        try:
            achievements = SteamWebApiClient(self.api_key).get_player_achievements(
                self.steam_id,
                self.app_id,
            )
            self.finished_signal.emit(achievements)
        except Exception as error:
            self.error_signal.emit(str(error))


class ExecutableSelectorDialog(QDialog):
    def __init__(self, directory, parent=None):
        super().__init__(parent)
        self.setWindowTitle("首次运行 - 请选择游戏程序")
        self.resize(500, 400)
        self.directory = directory
        self.selected_path = None
        self.setup_ui()
        self.load_executables()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("检测到该目录下有多个可执行文件，请选择正确的主程序："))

        self.list_widget = QListWidget()
        self.list_widget.setIconSize(QSize(32, 32))
        self.list_widget.itemDoubleClicked.connect(self.on_confirm)
        layout.addWidget(self.list_widget)

        btn_layout = QHBoxLayout()
        btn_ok = QPushButton("确定启动")
        btn_ok.setStyleSheet("background-color: #0078d7; color: white; font-weight: bold; padding: 6px;")
        btn_ok.clicked.connect(self.on_confirm)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)

        btn_layout.addStretch()
        btn_layout.addWidget(btn_ok)
        btn_layout.addWidget(btn_cancel)
        layout.addLayout(btn_layout)

    def load_executables(self):
        try:
            icon_provider = QFileIconProvider()
            files = [f for f in os.listdir(self.directory) if f.lower().endswith('.exe')]

            # Sort hint: common game exe names
            priority_names = ['start.exe', 'launcher.exe', 'patch', 'setup', 'unins']

            # Simple sorting
            files.sort()

            for f in files:
                full_path = os.path.join(self.directory, f)
                item = QListWidgetItem(f)
                item.setData(Qt.ItemDataRole.UserRole, full_path)

                # Get Icon
                file_info = QFileInfo(full_path)
                icon = icon_provider.icon(file_info)
                item.setIcon(icon)

                self.list_widget.addItem(item)

        except OSError:
            pass

    def on_confirm(self):
        current_item = self.list_widget.currentItem()
        if current_item:
            self.selected_path = current_item.data(Qt.ItemDataRole.UserRole)
            self.accept()
        else:
            QMessageBox.warning(self, "提示", "请先选择一个文件。")

class GameSettingsDialog(QDialog):
    def __init__(self, game, game_manager):
        super().__init__()
        self.game = game
        self.game_manager = game_manager
        self.setWindowTitle("游戏设置")
        # Increase width slightly to accommodate layout
        self.resize(640, 560)
        self.setMinimumWidth(560)
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)

        # --- Group 1: General Info ---
        info_group = QGroupBox("基础信息")
        info_layout = QFormLayout(info_group)

        # Title Row with Search
        title_layout = QHBoxLayout()
        self.input_title = QLineEdit(self.game.title)
        title_layout.addWidget(self.input_title)

        self.combo_source = QComboBox()
        self.game_manager.populate_metadata_source_combo(self.combo_source)
        title_layout.addWidget(self.combo_source)

        btn_search = QPushButton("搜索元数据")
        btn_search.clicked.connect(self.search_metadata)
        title_layout.addWidget(btn_search)

        info_layout.addRow("名称:", title_layout)

        self.media_kind_combo = QComboBox()
        self.media_kind_combo.addItem("视觉小说 / Galgame", "visual_novel")
        self.media_kind_combo.addItem("普通游戏", "game")
        kind_index = self.media_kind_combo.findData(self.game.media_kind)
        self.media_kind_combo.setCurrentIndex(max(0, kind_index))
        info_layout.addRow("游戏类型:", self.media_kind_combo)

        path_layout = QHBoxLayout()
        self.input_path = QLineEdit(self.game.exe_path)
        btn_browse_path = QPushButton("...")
        btn_browse_path.setFixedWidth(30)
        btn_browse_path.clicked.connect(self.browse_exe_path)
        path_layout.addWidget(self.input_path)
        path_layout.addWidget(btn_browse_path)
        info_layout.addRow("执行文件:", path_layout)

        layout.addWidget(info_group)

        # --- Group 2: Run Options ---
        run_group = QGroupBox("高级运行选项")
        run_layout = QFormLayout(run_group)

        # Checkboxes
        self.check_admin = QCheckBox("以管理员身份运行")
        self.check_admin.setChecked(self.game.run_as_admin)
        run_layout.addRow(self.check_admin)

        self.input_command_args = QLineEdit(self.game.command_args)
        self.input_command_args.setPlaceholderText('例如：--profile "User One"')
        run_layout.addRow("启动参数:", self.input_command_args)

        self.launch_mode_combo = QComboBox()
        self.launch_mode_combo.addItem("自动（Steam 游戏优先通过 Steam）", "auto")
        self.launch_mode_combo.addItem("通过 Steam 启动", "steam")
        self.launch_mode_combo.addItem("直接运行执行文件", "executable")
        selected_mode = self.launch_mode_combo.findData(self.game.launch_mode)
        self.launch_mode_combo.setCurrentIndex(max(0, selected_mode))
        self.launch_mode_combo.setEnabled(bool(self.game.steam_app_id))
        run_layout.addRow("启动方式:", self.launch_mode_combo)

        # Locale Emulator
        le_layout = QHBoxLayout()
        self.check_le = QCheckBox("使用转区运行 (Locale Emulator)")
        self.check_le.setChecked(self.game.use_locale_emulator)
        self.input_le_path = QLineEdit(self.game.le_path)
        self.input_le_path.setPlaceholderText("指定 LEProc.exe 路径 (留空使用全局设置)")
        btn_browse_le = QPushButton("...")
        btn_browse_le.setFixedWidth(30)
        btn_browse_le.clicked.connect(self.browse_le_path)

        le_layout.addWidget(self.check_le)
        le_layout.addWidget(self.input_le_path)
        le_layout.addWidget(btn_browse_le)
        run_layout.addRow(le_layout)

        # Magpie
        self.check_magpie = QCheckBox("使用 Magpie 缩放联动")
        self.check_magpie.setChecked(self.game.use_magpie)
        run_layout.addRow(self.check_magpie)

        # High DPI
        self.check_high_dpi = QCheckBox("启用高 DPI 替代缩放")
        self.check_high_dpi.setChecked(self.game.high_dpi_scaling)
        self.check_high_dpi.setToolTip("尝试修复高分辨率屏幕下的显示问题")
        run_layout.addRow(self.check_high_dpi)

        layout.addWidget(run_group)

        # --- Group 3: Tools & Utils ---
        tools_group = QGroupBox("实用工具")
        tools_layout = QHBoxLayout(tools_group)

        btn_open_text = QPushButton("📂 打开文本")
        btn_open_text.clicked.connect(self.open_text_folder)
        tools_layout.addWidget(btn_open_text)

        btn_reset = QPushButton("🔄 重置运行路径")
        btn_reset.clicked.connect(self.reset_path_confirmation)
        tools_layout.addWidget(btn_reset)

        layout.addWidget(tools_group)

        # Bottom Buttons
        btn_layout = QHBoxLayout()
        btn_save = QPushButton("保存配置")
        btn_save.setStyleSheet("background-color: #0078d7; color: white; font-weight: bold; padding: 5px;")
        btn_save.clicked.connect(self.save_settings)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)

        btn_layout.addStretch()
        btn_layout.addWidget(btn_save)
        btn_layout.addWidget(btn_cancel)

        layout.addLayout(btn_layout)

    def search_metadata(self):
        keyword = self.input_title.text()
        if not keyword:
            return

        source = self.combo_source.currentData() or self.combo_source.currentText()
        exe_path = self.game.exe_path

        # Show simple progress
        self.setWindowTitle("正在搜索...")
        self.input_title.setEnabled(False)

        # Use GameManager's metadata worker creation
        self.worker = self.game_manager.create_metadata_worker(
            keyword,
            exe_path,
            source,
            media_kind=self.game.media_kind,
        )
        self.worker.search_finished.connect(self.on_search_finished)
        self.worker.start()

    def on_search_finished(self, results):
        self.setWindowTitle("游戏设置")
        self.input_title.setEnabled(True)

        if not results:
            QMessageBox.information(self, "搜索结果", "未找到相关元数据。")
            return

        results_dicts = []
        for r in results:
            release_date_str = str(r.release_date) if r.release_date is not None else ""
            results_dicts.append({
                'title': r.title,
                'release_date': r.release_date,
                'year': release_date_str[:4] if release_date_str else "Unknown",
                'developer': r.developer,
                'score': r.score,
                'cover_url': r.cover_url,
                'summary': r.summary,
                'source': r.source,
                'scraped_id': r.source_id,
                '_obj': r
            })

        search_dialog = GameSearchResultsDialog(results_dicts, self)
        if search_dialog.exec() == QDialog.DialogCode.Accepted and search_dialog.selected_item:
            data = search_dialog.selected_item

            # Apply metadata
            self.input_title.setText(data.get('title'))
            metadata_object = data.get('_obj')
            if metadata_object is not None:
                apply_metadata_to_record(self.game, metadata_object, overwrite=True)

            # Handle Cover
            cover_url = data.get('cover_url')
            if cover_url:
                cache_dir = os.path.join(DATA_DIR, 'covers')
                if not os.path.exists(cache_dir):
                    os.makedirs(cache_dir, exist_ok=True)

                filename = f"manual_{uuid.uuid4().hex}.jpg"
                save_path = os.path.join(cache_dir, filename)

                # We need a downloader
                self.downloader = ImageDownloaderWorker(cover_url, save_path)
                self.downloader.finished.connect(self.on_cover_downloaded)
                self.downloader.start()

            QMessageBox.information(self, "应用成功", "元数据已更新，如果下载了封面，保存后生效。")

    def on_cover_downloaded(self, url, path):
        if path and os.path.exists(path):
            self.game.icon_path = path

    def browse_exe_path(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择执行文件", "", "Executables (*.exe *.bat)")
        if path:
            self.input_path.setText(path)

    def browse_le_path(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 LEProc.exe", "", "Executables (*.exe)")
        if path:
            self.input_le_path.setText(path)

    def open_text_folder(self):
        folder = self.game.text_folder_path
        if not folder or not os.path.exists(folder):
            folder = self.game.working_dir

        if folder and os.path.exists(folder):
            if not ShellGateway.open_folder(folder):
                QApplication.clipboard().setText(folder)
                QMessageBox.warning(self, "提示", "Explorer 暂时不可用，路径已复制到剪贴板。")
        else:
            QMessageBox.warning(self, "错误", "目录不存在。")

    def save_settings(self):
        self.game.title = self.input_title.text()
        new_executable = self.input_path.text().strip()
        self.game.exe_path = os.path.normpath(new_executable) if new_executable else ""
        if self.game.exe_path:
            self.game.working_dir = os.path.dirname(self.game.exe_path)
            self.game.executable_confirmed = os.path.isfile(self.game.exe_path)
        self.game.media_kind = self.media_kind_combo.currentData() or "visual_novel"
        self.game.run_as_admin = self.check_admin.isChecked()
        self.game.command_args = self.input_command_args.text()
        self.game.launch_mode = self.launch_mode_combo.currentData() or "auto"
        self.game.use_locale_emulator = self.check_le.isChecked()
        self.game.le_path = self.input_le_path.text()
        self.game.use_magpie = self.check_magpie.isChecked()
        self.game.high_dpi_scaling = self.check_high_dpi.isChecked()
        # text_folder_path mostly follows working_dir unless explicitly changeable,
        # for now we assume it defaults to working_dir or user manually edits json potentially.
        # Adding explicit setter would require another UI input.
        # Keeping it simple as per prompt requirements (UI primarily for buttons).

        self.game_manager.save_games()
        self.accept()

    def reset_path_confirmation(self):
        self.game.executable_confirmed = False
        self.game_manager.save_games()
        QMessageBox.information(self, "重置", "已重置。下次启动时将重新检测执行文件。")

class ImageDownloaderWorker(QThread):
    finished = pyqtSignal(str, str) # url, local_path

    def __init__(self, url, save_path):
        super().__init__()
        self.url = url
        self.save_path = save_path
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()

    def run(self):
        try:
            if not self.url or not self.save_path:
                self.finished.emit(self.url, "")
                return

            local_path = download_image(
                self.url,
                self.save_path,
                cancelled=lambda: self._cancelled or self.isInterruptionRequested(),
            )
            self.finished.emit(self.url, local_path)
        except Exception as e:
            print(f"Image download error: {e}")
            self.finished.emit(self.url, "")


class CharacterCard(QFrame):
    """A clickable card widget displaying a character's avatar and name."""
    double_clicked = pyqtSignal(dict)  # Emits character data on double click

    def __init__(self, character_data: dict, parent=None):
        super().__init__(parent)
        self.character_data = character_data
        self.setFixedSize(90, 145)  # Adjusted for portrait rectangle
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("""
            CharacterCard {
                background-color: #f8f9fa;
                border-radius: 8px;
                border: 1px solid #e9ecef;
            }
            CharacterCard:hover {
                background-color: #e9ecef;
                border: 1px solid #ced4da;
            }
        """)
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(4)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Avatar (rectangular portrait style)
        self.avatar_label = QLabel()
        self.avatar_label.setFixedSize(80, 100)  # Portrait rectangle (4:5 ratio)
        self.avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar_label.setStyleSheet("""
            QLabel {
                background-color: #dee2e6;
                border-radius: 6px;
                border: 1px solid #ccc;
                color: #6c757d;
                font-size: 24px;
            }
        """)
        self.avatar_label.setText("👤")
        self.avatar_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.avatar_label, alignment=Qt.AlignmentFlag.AlignCenter)

        # Name
        name = self.character_data.get('name', 'Unknown')
        self.name_label = QLabel(name)
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.name_label.setWordWrap(True)
        self.name_label.setFixedHeight(30)
        self.name_label.setStyleSheet("""
            QLabel {
                font-size: 10px;
                color: #495057;
                background: transparent;
                border: none;
            }
        """)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.name_label)

        # Load image if URL is available
        image_url = self.character_data.get('image_url')
        if image_url:
            self._load_avatar(image_url)

    def _load_avatar(self, url):
        """Asynchronously load avatar image from URL."""
        cache_dir = os.path.join(DATA_DIR, 'covers', 'characters')
        os.makedirs(cache_dir, exist_ok=True)

        # Create unique filename from URL hash
        import hashlib
        url_hash = hashlib.md5(url.encode()).hexdigest()[:12]
        filename = f"char_{url_hash}.jpg"
        save_path = os.path.join(cache_dir, filename)

        # Check if already cached
        if os.path.exists(save_path):
            self._set_avatar_pixmap(save_path)
            return

        # Download asynchronously
        self.downloader = ImageDownloaderWorker(url, save_path)
        self.downloader.finished.connect(self._on_avatar_downloaded)
        self.downloader.start()

    def _on_avatar_downloaded(self, url, local_path):
        if local_path and os.path.exists(local_path):
            self._set_avatar_pixmap(local_path)

    def _set_avatar_pixmap(self, path):
        """Set the avatar with a rounded rectangle mask, showing upper portion for face."""
        pixmap = QPixmap(path)
        if pixmap.isNull():
            return

        # Target size for portrait rectangle
        target_width = 80
        target_height = 100

        # Scale to fill the target area (keeping aspect ratio, expanding)
        scaled = pixmap.scaled(target_width, target_height,
                               Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                               Qt.TransformationMode.SmoothTransformation)

        # Create rounded rectangle mask
        from PyQt6.QtGui import QPainter, QPainterPath
        rounded = QPixmap(target_width, target_height)
        rounded.fill(Qt.GlobalColor.transparent)

        painter = QPainter(rounded)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Create rounded rectangle path
        path = QPainterPath()
        path.addRoundedRect(0, 0, target_width, target_height, 6, 6)
        painter.setClipPath(path)

        # Position the image - bias towards top to show face
        # Center horizontally, but show top portion of image
        x = (target_width - scaled.width()) // 2
        # Move crop area up significantly to capture face (top 15% of overflow)
        overflow_y = scaled.height() - target_height
        y = -int(overflow_y * 0.15) if overflow_y > 0 else 0

        painter.drawPixmap(x, y, scaled)
        painter.end()

        self.avatar_label.setPixmap(rounded)
        self.avatar_label.setText("")

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.character_data)
        super().mouseDoubleClickEvent(event)


class CharacterDetailDialog(QDialog):
    """Dialog showing detailed character information."""

    def __init__(self, character_data: dict, parent=None):
        super().__init__(parent)
        self.character_data = character_data
        self.setWindowTitle("角色详情")
        self.setMinimumSize(550, 500)
        self.setMaximumSize(750, 700)
        self.setup_ui()

    def setup_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(20)

        # Left: Large character image
        self.image_label = QLabel()
        self.image_label.setFixedSize(200, 280)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setStyleSheet("""
            QLabel {
                background-color: #f0f0f0;
                border-radius: 12px;
                border: 1px solid #ddd;
                color: #aaa;
                font-size: 48px;
            }
        """)
        self.image_label.setText("👤")
        layout.addWidget(self.image_label)

        # Right: Character info with scroll
        right_widget = QWidget()
        info_layout = QVBoxLayout(right_widget)
        info_layout.setContentsMargins(0, 0, 0, 0)
        info_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(right_widget, stretch=1)

        # Name
        name = self.character_data.get('name', 'Unknown')
        name_jp = self.character_data.get('name_jp', '')

        self.name_label = QLabel(name)
        self.name_label.setStyleSheet("font-size: 22px; font-weight: bold; color: #333;")
        self.name_label.setWordWrap(True)
        info_layout.addWidget(self.name_label)

        if name_jp and name_jp != name:
            self.name_jp_label = QLabel(name_jp)
            self.name_jp_label.setStyleSheet("font-size: 14px; color: #666; margin-bottom: 8px;")
            info_layout.addWidget(self.name_jp_label)

        info_layout.addSpacing(8)

        # Role badge and gender
        badges_layout = QHBoxLayout()
        badges_layout.setSpacing(8)

        role = self.character_data.get('role', '')
        if role:
            role_display = {
                'main': ('主角', '#28a745', '#e8f5e9'),
                '主角': ('主角', '#28a745', '#e8f5e9'),
                'primary': ('主要角色', '#17a2b8', '#e0f7fa'),
                'side': ('配角', '#6c757d', '#f5f5f5'),
                '配角': ('配角', '#6c757d', '#f5f5f5'),
                'appears': ('登场角色', '#adb5bd', '#f8f9fa'),
                '客串': ('客串', '#adb5bd', '#f8f9fa')
            }.get(role, (role, '#6c757d', '#f5f5f5'))

            role_label = QLabel(role_display[0])
            role_label.setStyleSheet(f"""
                QLabel {{
                    background-color: {role_display[2]};
                    color: {role_display[1]};
                    padding: 4px 12px;
                    border-radius: 10px;
                    font-size: 11px;
                    font-weight: 500;
                }}
            """)
            badges_layout.addWidget(role_label)

        # Gender badge
        gender = self.character_data.get('gender', '')
        if gender:
            gender_colors = {
                '男': ('#2196f3', '#e3f2fd'),
                '女': ('#e91e63', '#fce4ec'),
                'male': ('#2196f3', '#e3f2fd'),
                'female': ('#e91e63', '#fce4ec')
            }
            gender_display = '♂ ' + gender if gender in ['男', 'male'] else '♀ ' + gender
            colors = gender_colors.get(gender, ('#6c757d', '#f5f5f5'))

            gender_label = QLabel(gender_display)
            gender_label.setStyleSheet(f"""
                QLabel {{
                    background-color: {colors[1]};
                    color: {colors[0]};
                    padding: 4px 12px;
                    border-radius: 10px;
                    font-size: 11px;
                    font-weight: 500;
                }}
            """)
            badges_layout.addWidget(gender_label)

        badges_layout.addStretch()
        info_layout.addLayout(badges_layout)
        info_layout.addSpacing(12)

        # Info grid
        info_grid = QFormLayout()
        info_grid.setSpacing(8)
        info_grid.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        # CV (Voice Actor)
        cv = self.character_data.get('cv', '')
        if cv:
            cv_label = QLabel(cv)
            cv_label.setStyleSheet("color: #0078d7; font-weight: 500;")
            cv_label.setWordWrap(True)
            info_grid.addRow("🎤 CV:", cv_label)

        # Birthday
        birth_month = self.character_data.get('birth_month')
        birth_day = self.character_data.get('birth_day')
        if birth_month or birth_day:
            birthday_parts = []
            if birth_month:
                birthday_parts.append(f"{birth_month}月")
            if birth_day:
                birthday_parts.append(f"{birth_day}日")
            birthday_label = QLabel("".join(birthday_parts))
            birthday_label.setStyleSheet("color: #495057;")
            info_grid.addRow("🎂 生日:", birthday_label)

        # Blood type
        blood_type = self.character_data.get('blood_type', '')
        if blood_type:
            blood_label = QLabel(f"{blood_type}型")
            blood_label.setStyleSheet("color: #495057;")
            info_grid.addRow("🩸 血型:", blood_label)

        # Height
        height = self.character_data.get('height', '')
        if height:
            height_label = QLabel(height)
            height_label.setStyleSheet("color: #495057;")
            info_grid.addRow("📏 身高:", height_label)

        # Weight
        weight = self.character_data.get('weight', '')
        if weight:
            weight_label = QLabel(weight)
            weight_label.setStyleSheet("color: #495057;")
            info_grid.addRow("⚖️ 体重:", weight_label)

        # BWH
        bust = self.character_data.get('bust', '')
        if bust:
            bust_label = QLabel(bust)
            bust_label.setStyleSheet("color: #495057;")
            info_grid.addRow("📐 三围:", bust_label)

        # Age
        age = self.character_data.get('age', '')
        if age:
            age_label = QLabel(age)
            age_label.setStyleSheet("color: #495057;")
            info_grid.addRow("👤 年龄:", age_label)

        if info_grid.rowCount() > 0:
            info_layout.addLayout(info_grid)
            info_layout.addSpacing(12)

        # Summary/Description
        summary = self.character_data.get('summary', '')
        if summary:
            summary_title = QLabel("📝 简介")
            summary_title.setStyleSheet("font-weight: bold; color: #495057; margin-top: 5px;")
            info_layout.addWidget(summary_title)

            summary_text = QTextEdit()
            summary_text.setPlainText(summary)
            summary_text.setReadOnly(True)
            summary_text.setStyleSheet("""
                QTextEdit {
                    background-color: #f8f9fa;
                    border: 1px solid #e9ecef;
                    border-radius: 6px;
                    padding: 8px;
                    color: #495057;
                    font-size: 13px;
                }
            """)
            summary_text.setMinimumHeight(100)
            info_layout.addWidget(summary_text, stretch=1)
        else:
            info_layout.addStretch()

        # Close button
        btn_close = QPushButton("关闭")
        btn_close.setStyleSheet("""
            QPushButton {
                background-color: #6c757d;
                color: white;
                padding: 8px 24px;
                border-radius: 6px;
                border: none;
                font-weight: 500;
            }
            QPushButton:hover {
                background-color: #5a6268;
            }
        """)
        btn_close.clicked.connect(self.accept)
        info_layout.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignRight)

        # Load large image
        image_url = self.character_data.get('image_url')
        if image_url:
            self._load_image(image_url)

    def _load_image(self, url):
        """Load the character's large image."""
        cache_dir = os.path.join(DATA_DIR, 'covers', 'characters')
        os.makedirs(cache_dir, exist_ok=True)

        import hashlib
        url_hash = hashlib.md5(url.encode()).hexdigest()[:12]
        filename = f"char_{url_hash}.jpg"
        save_path = os.path.join(cache_dir, filename)

        if os.path.exists(save_path):
            self._set_image(save_path)
            return

        self.downloader = ImageDownloaderWorker(url, save_path)
        self.downloader.finished.connect(self._on_image_downloaded)
        self.downloader.start()

    def _on_image_downloaded(self, url, local_path):
        if local_path and os.path.exists(local_path):
            self._set_image(local_path)

    def _set_image(self, path):
        pixmap = QPixmap(path)
        if not pixmap.isNull():
            self.image_label.setPixmap(pixmap.scaled(
                self.image_label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            ))
            self.image_label.setText("")


class SteamSourceDialog(QDialog):
    """Choose local-client scan or official account synchronization."""

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.mode = ""
        self.setWindowTitle("Steam 导入")
        self.setMinimumWidth(520)
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        intro = QLabel(
            "本机扫描无需密钥，只导入已安装游戏。\n"
            "账号同步使用 Steam 官方 Web API，可导入拥有的游戏和官方游玩时间。"
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        account_group = QGroupBox("Steam 账号同步（可选）")
        form = QFormLayout(account_group)
        self.api_key_input = QLineEdit(self.config.get_secret("steam_api_key"))
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setPlaceholderText("Steam User Web API Key")
        self.steam_id_input = QLineEdit(str(self.config.get("steam_id", "") or ""))
        self.steam_id_input.setPlaceholderText("17 位 SteamID64")
        form.addRow("API Key:", self.api_key_input)
        form.addRow("SteamID64:", self.steam_id_input)
        help_label = QLabel(
            '<a href="https://steamcommunity.com/dev/apikey">'
            "申请 Steam User Web API Key</a>（密钥仅加密保存在本机）"
        )
        help_label.setOpenExternalLinks(True)
        form.addRow("", help_label)
        layout.addWidget(account_group)

        buttons = QHBoxLayout()
        local_button = QPushButton("扫描本机已安装")
        local_button.clicked.connect(self._choose_local)
        account_button = QPushButton("同步账号游戏")
        account_button.setStyleSheet(
            "QPushButton { background:#1b2838; color:#c7d5e0; padding:8px 14px; }"
        )
        account_button.clicked.connect(self._choose_account)
        cancel_button = QPushButton("取消")
        cancel_button.clicked.connect(self.reject)
        buttons.addWidget(local_button)
        buttons.addStretch()
        buttons.addWidget(cancel_button)
        buttons.addWidget(account_button)
        layout.addLayout(buttons)

    def _choose_local(self):
        self.mode = "local"
        self.accept()

    def _choose_account(self):
        api_key = self.api_key_input.text().strip()
        steam_id = self.steam_id_input.text().strip()
        if not api_key or not steam_id.isdigit():
            QMessageBox.warning(self, "配置不完整", "请输入 API Key 和数字格式的 SteamID64。")
            return
        self.config.set_secret("steam_api_key", api_key)
        self.config.set("steam_id", steam_id)
        self.mode = "account"
        self.accept()


class SteamGameImportDialog(QDialog):
    """Steam 游戏导入选择对话框"""

    def __init__(self, steam_games, game_manager, parent=None):
        super().__init__(parent)
        self.steam_games = steam_games
        self.game_manager = game_manager
        self.setWindowTitle("导入 Steam 游戏")
        self.setMinimumSize(600, 500)
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)

        # 标题
        title = QLabel(f"🎮 发现 {len(self.steam_games)} 个 Steam 游戏")
        title.setStyleSheet("font-size: 18px; font-weight: bold; color: #1b2838;")
        layout.addWidget(title)

        # 说明
        desc = QLabel("选择要导入的游戏：")
        desc.setStyleSheet("color: #666;")
        layout.addWidget(desc)

        # 全选/取消按钮
        btn_layout = QHBoxLayout()
        btn_select_all = QPushButton("全选")
        btn_select_all.clicked.connect(self._select_all)
        btn_deselect_all = QPushButton("取消全选")
        btn_deselect_all.clicked.connect(self._deselect_all)
        btn_layout.addWidget(btn_select_all)
        btn_layout.addWidget(btn_deselect_all)
        btn_layout.addStretch()
        layout.addLayout(btn_layout)

        # 游戏列表
        self.list_widget = QListWidget()
        self.list_widget.setStyleSheet("""
            QListWidget {
                border: 1px solid #ddd;
                border-radius: 4px;
            }
            QListWidget::item {
                padding: 8px;
                border-bottom: 1px solid #eee;
            }
            QListWidget::item:hover {
                background-color: #f5f5f5;
            }
        """)

        # 获取已存在的游戏路径和 AppID
        existing_paths = {os.path.normpath(g.working_dir) for g in self.game_manager.games if g.working_dir}
        existing_app_ids = {g.steam_app_id for g in self.game_manager.games if g.steam_app_id}

        for sg in self.steam_games:
            install_path = os.path.normpath(sg.get('install_path') or "")
            # 检查是否已存在
            is_existing = (
                sg['app_id'] in existing_app_ids or
                (install_path and install_path in existing_paths)
            )

            item = QListWidgetItem()
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            should_update = bool(is_existing and sg.get("account_sync"))
            item.setCheckState(
                Qt.CheckState.Checked
                if not is_existing or should_update
                else Qt.CheckState.Unchecked
            )
            item.setData(Qt.ItemDataRole.UserRole, sg)

            # 显示文本
            display_text = f"{sg['name']}"
            if is_existing:
                display_text += " (将更新)" if should_update else " (已存在)"
                item.setForeground(Qt.GlobalColor.gray)

            item.setText(display_text)
            tooltip = f"AppID: {sg['app_id']}"
            if install_path:
                tooltip += f"\n路径: {install_path}"
            if sg.get("account_sync"):
                tooltip += f"\n官方游玩时间: {int(sg.get('playtime_minutes') or 0)} 分钟"
            item.setToolTip(tooltip)

            self.list_widget.addItem(item)

        layout.addWidget(self.list_widget)

        # 确定/取消按钮
        button_layout = QHBoxLayout()
        button_layout.addStretch()

        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        button_layout.addWidget(btn_cancel)

        btn_import = QPushButton("导入选中")
        btn_import.setStyleSheet("""
            QPushButton {
                background-color: #1b2838;
                color: #c7d5e0;
                padding: 8px 20px;
                border: none;
                border-radius: 4px;
                font-weight: bold;
            }
            QPushButton:hover { background-color: #2a475e; }
        """)
        btn_import.clicked.connect(self.accept)
        button_layout.addWidget(btn_import)

        layout.addLayout(button_layout)

    def _select_all(self):
        for i in range(self.list_widget.count()):
            self.list_widget.item(i).setCheckState(Qt.CheckState.Checked)

    def _deselect_all(self):
        for i in range(self.list_widget.count()):
            self.list_widget.item(i).setCheckState(Qt.CheckState.Unchecked)

    def get_selected_games(self):
        """返回选中的游戏列表"""
        selected = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                selected.append(item.data(Qt.ItemDataRole.UserRole))
        return selected


# Supported archive extensions
ARCHIVE_EXTENSIONS = {'.zip', '.7z', '.rar'}

class UnpackWorker(QThread):
    """Worker thread for extracting archive files in the background."""
    progress_signal = pyqtSignal(int, int)  # current, total (for progress bar)
    status_signal = pyqtSignal(str)  # Status message
    finished_signal = pyqtSignal(bool, str)  # success, extract_dir or error_message

    def __init__(self, archive_path, extract_dir):
        super().__init__()
        self.archive_path = archive_path
        self.extract_dir = extract_dir
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            if not os.path.exists(self.archive_path):
                self.finished_signal.emit(False, "压缩文件不存在")
                return

            # Create extract directory
            os.makedirs(self.extract_dir, exist_ok=True)

            ext = os.path.splitext(self.archive_path)[1].lower()

            if ext == '.zip':
                self._extract_zip()
            elif ext in ('.7z', '.rar'):
                self._extract_with_7z()
            else:
                self.finished_signal.emit(False, f"不支持的压缩格式: {ext}")
                return

            if self._cancelled:
                self.finished_signal.emit(False, "解压已取消")
                return

            self.finished_signal.emit(True, self.extract_dir)

        except Exception as e:
            self.finished_signal.emit(False, f"解压失败: {str(e)}")

    def _extract_zip(self):
        """Extract using Python's built-in zipfile module."""
        self.status_signal.emit("正在解压 ZIP 文件...")

        with zipfile.ZipFile(self.archive_path, 'r') as zf:
            members = zf.namelist()
            total = len(members)

            for i, member in enumerate(members):
                if self._cancelled:
                    return

                self.progress_signal.emit(i + 1, total)
                self.status_signal.emit(f"解压中: {member}")

                try:
                    zf.extract(member, self.extract_dir)
                except Exception as e:
                    print(f"Warning: Failed to extract {member}: {e}")

    def _extract_with_7z(self):
        """Extract using 7z command line tool (for .7z and .rar files)."""
        self.status_signal.emit("正在使用 7-Zip 解压...")

        # Try to find 7z executable
        possible_paths = [
            r"C:\Program Files\7-Zip\7z.exe",
            r"C:\Program Files (x86)\7-Zip\7z.exe",
            "7z.exe",  # If in PATH
            "7z"
        ]

        seven_zip_path = None
        for path in possible_paths:
            if os.path.exists(path) or shutil.which(path):
                seven_zip_path = path
                break

        if not seven_zip_path:
            # Fallback: try to use system PATH
            seven_zip_path = shutil.which("7z") or shutil.which("7za")

        if not seven_zip_path:
            raise Exception("未找到 7-Zip。请安装 7-Zip 后重试。")

        # Run 7z extraction
        cmd = [
            seven_zip_path,
            'x',  # Extract with full paths
            '-y',  # Yes to all prompts
            f'-o{self.extract_dir}',  # Output directory
            self.archive_path
        ]

        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        )

        # Wait for completion
        stdout, stderr = process.communicate()

        if process.returncode != 0:
            raise Exception(f"7-Zip 解压失败: {stderr or stdout}")


class GameSearchResultsDialog(QDialog):
    def __init__(self, results, parent=None):
        super().__init__(parent)
        self.setWindowTitle("选择元数据")
        self.resize(700, 450)
        self.results = results
        self.selected_item = None
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)

        self.table = QTableWidget()
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["封面", "来源", "标题", "发售日期"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed) # Cover
        self.table.setColumnWidth(0, 60)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents) # Source
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch) # Title
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents) # Date

        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setIconSize(QSize(45, 64))

        layout.addWidget(self.table)

        self.populate_table()

        self.table.itemDoubleClicked.connect(self.select_item)

        btn_layout = QHBoxLayout()
        btn_ok = QPushButton("应用选中数据")
        btn_ok.clicked.connect(self.select_item)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_layout.addStretch()
        btn_layout.addWidget(btn_ok)
        btn_layout.addWidget(btn_cancel)
        layout.addLayout(btn_layout)

    def populate_table(self):
        self.table.setRowCount(len(self.results))
        for i, item in enumerate(self.results):
            # 0: Cover (Placeholder)
            cover_item = QTableWidgetItem()
            cover_item.setText("")
            self.table.setItem(i, 0, cover_item)

            # 1: Source
            source = item.get('source', '?')
            source_item = QTableWidgetItem(source)
            source_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(i, 1, source_item)

            # 2: Title & Details
            title = item.get('title', 'Unknown')
            obj = item.get('_obj')
            if obj and obj.title_cn:
                title += f"\n{obj.title_cn}"

            title_item = QTableWidgetItem(title)
            summary = item.get('summary', '')
            if summary:
                title_item.setToolTip(summary[:500] + "..." if len(summary) > 500 else summary)
            self.table.setItem(i, 2, title_item)

            # 3: Date
            date_str = item.get('release_date', '') or item.get('year', '')
            self.table.setItem(i, 3, QTableWidgetItem(str(date_str)))

            # Store data
            cover_item.setData(Qt.ItemDataRole.UserRole, item)

            self.table.setRowHeight(i, 70)

    def select_item(self):
        current_row = self.table.currentRow()
        if current_row >= 0:
            item = self.table.item(current_row, 0)
            self.selected_item = item.data(Qt.ItemDataRole.UserRole)
            self.accept()

class GameImportDialog(QDialog):
    def __init__(self, game_manager, pending_games, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导入游戏确认")
        self.resize(900, 600)
        self.game_manager = game_manager
        self.pending_games = pending_games
        self.setup_ui()

    def setup_ui(self):
        # 修正：移除这里的 self，避免立即设置布局
        main_layout = QHBoxLayout()

        # Left Panel: List of detected games
        left_layout = QVBoxLayout()
        left_layout.addWidget(QLabel("检测到的游戏:"))

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.list_widget.itemChanged.connect(self.on_item_check_changed)
        self.list_widget.currentItemChanged.connect(self.on_current_item_changed)

        for pg in self.pending_games:
            item = QListWidgetItem(pg.title)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setData(Qt.ItemDataRole.UserRole, pg)
            self.list_widget.addItem(item)

        left_layout.addWidget(self.list_widget)

        # Select All / None
        btn_select_layout = QHBoxLayout()
        btn_all = QPushButton("全选")
        btn_all.clicked.connect(lambda: self.set_all_checked(True))
        btn_none = QPushButton("全不选")
        btn_none.clicked.connect(lambda: self.set_all_checked(False))
        btn_select_layout.addWidget(btn_all)
        btn_select_layout.addWidget(btn_none)
        left_layout.addLayout(btn_select_layout)

        main_layout.addLayout(left_layout, 1) # Stretch factor 1

        # Right Panel: Details Editor
        right_group = QGroupBox("详细信息 (选中以编辑)")
        right_layout = QVBoxLayout(right_group)

        self.cover_label = QLabel("无封面")
        self.cover_label.setFixedSize(200, 280)
        self.cover_label.setStyleSheet("background-color: #eee; border: 1px solid #ccc;")
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right_layout.addWidget(self.cover_label, alignment=Qt.AlignmentFlag.AlignHCenter)

        form_layout = QFormLayout()

        self.edit_title = QLineEdit()
        self.edit_title.textChanged.connect(self.on_title_edited)

        search_layout = QHBoxLayout()
        search_layout.addWidget(self.edit_title)

        self.combo_source = QComboBox()
        self.game_manager.populate_metadata_source_combo(self.combo_source)
        self.combo_source.setMinimumWidth(110)
        self.combo_source.setMaximumWidth(150)
        search_layout.addWidget(self.combo_source)

        btn_search = QPushButton("搜索")
        btn_search.setFixedWidth(60)
        btn_search.clicked.connect(self.on_search_clicked)
        search_layout.addWidget(btn_search)

        form_layout.addRow("标题:", search_layout)

        self.search_progress = QProgressBar()
        self.search_progress.setRange(0, 0)
        self.search_progress.setFixedHeight(4)
        self.search_progress.setTextVisible(False)
        self.search_progress.hide()
        form_layout.addRow("", self.search_progress)

        self.edit_exe = QLineEdit()
        self.edit_exe.setReadOnly(True)
        # Only display
        form_layout.addRow("执行文件:", self.edit_exe)

        right_layout.addLayout(form_layout)
        right_layout.addStretch()

        main_layout.addWidget(right_group, 2) # Stretch factor 2

        # --- 整体布局结构修正 ---
        # 创建一个最终的垂直布局
        final_layout = QVBoxLayout()
        final_layout.addLayout(main_layout) # 添加包含左右面板的布局

        # Bottom Buttons
        btn_layout = QHBoxLayout()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)

        self.btn_import = QPushButton("确认导入")
        self.btn_import.setStyleSheet("background-color: #28a745; color: white; padding: 6px 12px; font-weight: bold;")
        self.btn_import.clicked.connect(self.accept)

        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_import)
        btn_layout.addWidget(btn_cancel)

        # 将按钮布局添加到最终布局中
        final_layout.addLayout(btn_layout)

        # 一次性设置最终的布局
        self.setLayout(final_layout)

        # Select first item if exists
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)


    def set_all_checked(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.list_widget.count()):
            self.list_widget.item(i).setCheckState(state)

    def on_item_check_changed(self, item):
        pass

    def on_current_item_changed(self, current, previous):
        if not current:
            return

        pg = current.data(Qt.ItemDataRole.UserRole)

        # Get the title - for archives, clean up the filename for better search
        title = pg.title
        if getattr(pg, 'is_archive', False):
            # Clean up archive filename for better search keyword
            title = self._clean_archive_name_for_search(title)

        self.edit_title.blockSignals(True)
        self.edit_title.setText(title)
        self.edit_title.blockSignals(False)
        self.edit_exe.setText(pg.exe_path)

        # Show archive indicator
        if getattr(pg, 'is_archive', False):
            self.edit_exe.setStyleSheet("color: #ff9800; font-weight: bold;")
        else:
            self.edit_exe.setStyleSheet("")

        if pg.icon_path and os.path.exists(pg.icon_path):
            pixmap = QPixmap(pg.icon_path)
            if not pixmap.isNull():
                 self.cover_label.setPixmap(pixmap.scaled(
                     self.cover_label.size(),
                     Qt.AspectRatioMode.KeepAspectRatio,
                     Qt.TransformationMode.SmoothTransformation
                 ))
            else:
                self.cover_label.setText("无效图片")
                self.cover_label.setPixmap(QPixmap())
        else:
            if getattr(pg, 'is_archive', False):
                self.cover_label.setText("📦 压缩包")
            else:
                self.cover_label.setText("无封面")
            self.cover_label.setPixmap(QPixmap())

    def _clean_archive_name_for_search(self, name: str) -> str:
        """Clean up archive filename to create better search keywords."""
        import re

        # Remove common archive suffixes and patterns
        # Remove version numbers like v1.0, 1.02, etc.
        name = re.sub(r'\bv?\d+(\.\d+)+\b', '', name, flags=re.IGNORECASE)

        # Remove common tags in brackets
        name = re.sub(r'\[.*?\]', '', name)
        name = re.sub(r'\(.*?\)', '', name)

        # Remove common suffixes
        suffixes_to_remove = [
            'パッケージ版', 'DL版', 'ダウンロード版', '通常版', '豪華版', '限定版',
            'Package', 'Download', 'Patch', 'Update', 'Fix',
            'CHS', 'CHT', 'ENG', 'JPN', 'JAP'
        ]
        for suffix in suffixes_to_remove:
            name = re.sub(rf'\b{re.escape(suffix)}\b', '', name, flags=re.IGNORECASE)

        # Remove RJ/VJ codes (DLsite IDs) but keep as potential search term
        rj_match = re.search(r'(RJ\d+|VJ\d+)', name, re.IGNORECASE)
        name = re.sub(r'\b[RV]J\d+\b', '', name, flags=re.IGNORECASE)

        # Clean up multiple spaces and trim
        name = re.sub(r'\s+', ' ', name).strip()
        name = re.sub(r'^[-_\s]+|[-_\s]+$', '', name)

        # If name is empty after cleaning, try to use RJ code
        if not name and rj_match:
            name = rj_match.group(1)

        return name if name else "Unknown"

    def on_title_edited(self, text):
        current_item = self.list_widget.currentItem()
        if current_item:
            current_item.setText(text)
            pg = current_item.data(Qt.ItemDataRole.UserRole)
            pg.title = text

    def on_search_clicked(self):
        current_item = self.list_widget.currentItem()
        if not current_item:
            return

        keyword = self.edit_title.text()
        if not keyword:
            return

        # Get pending game for exe path
        pg = None
        if current_item:
             pg = current_item.data(Qt.ItemDataRole.UserRole)
        exe_path = pg.exe_path if pg else None

        source = self.combo_source.currentData() or self.combo_source.currentText()

        btn = self.sender()
        if isinstance(btn, QPushButton):
            btn.setEnabled(False)
            btn.setText("...")

        self.search_progress.show()

        # Create worker
        self.worker = self.game_manager.create_metadata_worker(
            keyword,
            exe_path,
            source,
            media_kind="visual_novel",
        )
        self.worker.search_finished.connect(lambda results: self.on_search_finished(results, btn))
        self.worker.start()

    def on_search_finished(self, results, btn):
        self.search_progress.hide()
        if btn:
            btn.setEnabled(True)
            btn.setText("搜索")

        if not results:
            QMessageBox.information(self, "搜索", "未找到相关游戏。")
            return

        results_dicts = []
        for r in results:
            release_date_str = str(r.release_date) if r.release_date is not None else ""
            results_dicts.append({
                'title': r.title,
                'release_date': r.release_date,
                'year': release_date_str[:4] if release_date_str else "Unknown",
                'developer': r.developer,
                'score': r.score,
                'cover_url': r.cover_url,
                'summary': r.summary,
                'source': r.source,
                'scraped_id': r.source_id,
                '_obj': r
            })

        search_dialog = GameSearchResultsDialog(results_dicts, self)
        if search_dialog.exec() == QDialog.DialogCode.Accepted and search_dialog.selected_item:
            data = search_dialog.selected_item

            # 1. Apply Title
            new_title = data.get('title')
            self.edit_title.setText(new_title)

            # 2. Update Pending Game Data
            current_item = self.list_widget.currentItem()
            if current_item:
                pg = current_item.data(Qt.ItemDataRole.UserRole)
                pg.title = new_title
                pg.metadata = data # Attach metadata for importer

            # 3. Download Cover
            cover_url = data.get('cover_url')
            if cover_url:
                cache_dir = os.path.join(DATA_DIR, 'covers')
                if not os.path.exists(cache_dir):
                    os.makedirs(cache_dir, exist_ok=True)

                filename = f"temp_{uuid.uuid4().hex}.jpg"
                save_path = os.path.join(cache_dir, filename)

                self.cover_label.setText("正在下载封面...")

                self.downloader = ImageDownloaderWorker(cover_url, save_path)
                self.downloader.finished.connect(lambda url, path: self.on_cover_downloaded(path, current_item))
                self.downloader.start()

            QMessageBox.information(self, "更新", f"已选择源: {data.get('source')} - {new_title}")

    def on_cover_downloaded(self, path, list_item):
        if not path or not os.path.exists(path):
            self.cover_label.setText("下载封面失败")
            return

        # Update UI if still on same item
        if list_item == self.list_widget.currentItem():
             pixmap = QPixmap(path)
             if not pixmap.isNull():
                 self.cover_label.setPixmap(pixmap.scaled(
                     self.cover_label.size(),
                     Qt.AspectRatioMode.KeepAspectRatio,
                     Qt.TransformationMode.SmoothTransformation
                 ))

        # Update PendingGame
        if list_item:
            pg = list_item.data(Qt.ItemDataRole.UserRole)
            pg.icon_path = path

    def get_selected_games(self):
        selected = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                selected.append(item.data(Qt.ItemDataRole.UserRole))
        return selected

class ProcessSelectorDialog(QDialog):
    PROCESS_PID_ROLE = int(Qt.ItemDataRole.UserRole) + 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("手动选择游戏进程")
        self.resize(500, 600)
        self.selected_process_name = None
        self._process_item_cache = {}
        self.setup_ui()
        self.load_processes()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("监控丢失。请从当前运行的进程中选择游戏本体："))

        # Filter
        filter_layout = QHBoxLayout()
        filter_layout.addWidget(QLabel("搜索:"))
        self.filter_edit = QLineEdit()
        self.filter_edit.textChanged.connect(self.filter_list)
        filter_layout.addWidget(self.filter_edit)
        layout.addLayout(filter_layout)

        self.list_widget = QListWidget()
        self.list_widget.itemDoubleClicked.connect(self.on_confirm)
        layout.addWidget(self.list_widget)

        btn_layout = QHBoxLayout()
        btn_refresh = QPushButton("刷新")
        btn_refresh.clicked.connect(self.load_processes)
        btn_ok = QPushButton("确定")
        btn_ok.clicked.connect(self.on_confirm)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)

        btn_layout.addWidget(btn_refresh)
        btn_layout.addStretch()
        btn_layout.addWidget(btn_ok)
        btn_layout.addWidget(btn_cancel)
        layout.addLayout(btn_layout)

    def load_processes(self):
        current_item = self.list_widget.currentItem()
        current_pid = current_item.data(self.PROCESS_PID_ROLE) if current_item else None
        process_entries = []
        try:
            for proc in psutil.process_iter(['pid', 'name', 'exe']):
                try:
                    info = proc.info
                    pid = info.get('pid')
                    name = info.get('name') or "Unknown"
                    if pid is None:
                        continue
                    process_entries.append((pid, name))
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except Exception as e:
            print(f"Error listing processes: {e}")

        process_entries.sort(key=lambda x: (x[1].lower(), x[0]))
        desired_pids = []

        self.list_widget.setUpdatesEnabled(False)
        for target_row, (pid, name) in enumerate(process_entries):
            desired_pids.append(pid)
            item_text = f"{name} (PID: {pid})"
            item = self._process_item_cache.get(pid)
            if item is None:
                item = QListWidgetItem(item_text)
                self._process_item_cache[pid] = item
            elif item.text() != item_text:
                item.setText(item_text)

            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setData(self.PROCESS_PID_ROLE, pid)

            current_row = self.list_widget.row(item)
            if current_row == -1:
                self.list_widget.insertItem(target_row, item)
            elif current_row != target_row:
                moved = self.list_widget.takeItem(current_row)
                self.list_widget.insertItem(target_row, moved)

        stale_pids = set(self._process_item_cache.keys()) - set(desired_pids)
        for pid in stale_pids:
            stale_item = self._process_item_cache.pop(pid, None)
            if stale_item is None:
                continue
            stale_row = self.list_widget.row(stale_item)
            if stale_row != -1:
                self.list_widget.takeItem(stale_row)

        if current_pid in self._process_item_cache:
            self.list_widget.setCurrentItem(self._process_item_cache[current_pid])

        self.list_widget.setUpdatesEnabled(True)
        self.filter_list(self.filter_edit.text())

    def filter_list(self, text):
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            item.setHidden(text.lower() not in item.text().lower())

    def on_confirm(self):
        current = self.list_widget.currentItem()
        if current:
            self.selected_process_name = current.data(Qt.ItemDataRole.UserRole)
            self.accept()

class GameRunnerWorker(QThread):
    game_started = pyqtSignal()           # 游戏成功启动时发出
    game_finished = pyqtSignal(str)       # 游戏结束时发出，并附带游戏标题
    session_finished = pyqtSignal(float)  # Duration in seconds (kept for backward compatibility)
    session_data_ready = pyqtSignal(dict)  # Full session data: {start_time, end_time, duration}
    tracking_lost_signal = pyqtSignal()   # Signal when tracking is lost early

    def __init__(self, game):
        super().__init__()
        self.game = game
        self.process = None
        self.config = ConfigManager()
        self.is_running = True
        self._last_mute_state = False  # False = Unmuted
        self._session_start_time = None  # Track session start datetime

    def stop(self):
        self.is_running = False
        self.requestInterruption()

    def run(self):
        try:
            exe_path = self.game.exe_path
            cwd = self.game.working_dir
            env = os.environ.copy()

            if self.game.high_dpi_scaling:
                env["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"
                env["QT_SCALE_FACTOR"] = "1.5"

            if self.game.use_magpie:
                self.ensure_magpie_running()

            # Initialize COM in this thread for audio controls
            if PYCAW_AVAILABLE:
                try:
                    comtypes.CoInitialize()
                except Exception as e:
                    print(f"Audio utility init failed: {e}")

            # Record session start time (datetime for PlaySession)
            self._session_start_time = datetime.datetime.now()
            start_time = time.time()

            # Start Process Logic
            self.process = self.start_game_process(env)
            if self.process:
                self.game_started.emit()
            if not self.process:
                self.session_finished.emit(0)
                return

            # Monitoring Logic using psutil
            try:
                main_pid = self.process.pid
                target_process_name = self.game.target_process_name

                monitored_process = psutil.Process(main_pid)

                # If target process name is already known, try to find it
                if target_process_name:
                    # Give it a moment to spawn
                    time.sleep(2)
                    found = self.find_process_by_name(target_process_name)
                    if found:
                        monitored_process = found

                # Polling Loop
                while self.is_running:
                    try:
                        if monitored_process.is_running():
                            if monitored_process.status() == psutil.STATUS_ZOMBIE:
                                raise psutil.NoSuchProcess(monitored_process.pid)

                            # Audio Logic
                            if PYCAW_AVAILABLE:
                                self._handle_background_mute(monitored_process)

                            time.sleep(1)
                            continue
                        else:
                            raise psutil.NoSuchProcess(monitored_process.pid)
                    except psutil.NoSuchProcess:
                        # Process died
                        # 1. Check for children of original process (if we were monitoring original)
                        # Only applicable if we were monitoring the launcher and it wasn't the target yet
                        if monitored_process.pid == main_pid:
                            children = self.get_children_recursive(main_pid)
                            if children:
                                # Pick the first alive child
                                found_child = False
                                for child in children:
                                    if child.is_running() and child.status() != psutil.STATUS_ZOMBIE:
                                        monitored_process = child
                                        found_child = True
                                        print(f"Switching monitor to child process: {child.name()} ({child.pid})")
                                        break
                                if found_child:
                                    continue

                        # 2. Check for ANY new process in the working dir (Broad Search)
                        # Only if we lost track quickly, or just as a general fallback
                        new_proc = self.find_new_process_in_dir(cwd, start_time)
                        if new_proc:
                             monitored_process = new_proc
                             print(f"Switching monitor to discovered process: {new_proc.name()} ({new_proc.pid})")
                             continue

                        # 3. Give up
                        break

                # Check for "Tracking Lost" scenario
                duration = time.time() - start_time
                if duration < 5:
                    # If game ended very quickly, it might be a launcher issue
                    self.tracking_lost_signal.emit()

            except Exception as e:
                print(f"Monitoring error: {e}")

            end_time = time.time()
            duration = end_time - start_time

            # Record session end time
            session_end_time = datetime.datetime.now()

            # Emit both signals for compatibility and new functionality
            self.session_finished.emit(duration)

            # Emit full session data
            session_data = {
                'start_time': self._session_start_time.isoformat(),
                'end_time': session_end_time.isoformat(),
                'duration': duration
            }
            self.session_data_ready.emit(session_data)
            self.game_finished.emit(self.game.title)
            # Ensure unmuted on exit
            if PYCAW_AVAILABLE and self._last_mute_state:
                # We can try to unmute if we still have reference, assuming process is closing
                pass

        except Exception as e:
            print(f"Error running game: {e}")
            self.session_finished.emit(0)

    def start_game_process(self, env):
        exe_path = self.game.exe_path
        cwd = self.game.working_dir
        command = executable_command(exe_path, self.game.command_args) if exe_path else []
        command_args = command[1:] if command else []

        if self.game.should_launch_via_steam:
            os.startfile(steam_run_uri(self.game.steam_app_id))
            return self._wait_for_process_in_dir(cwd, timeout=20.0)

        le_path = self.game.le_path
        if self.game.use_locale_emulator and not le_path:
            le_path = self.config.get("le_default_path")

        if self.game.use_locale_emulator and le_path and os.path.exists(le_path):
            cmd = [le_path, exe_path, *command_args]
            return subprocess.Popen(cmd, cwd=cwd, shell=False, env=env)

        elif self.game.run_as_admin:
            parameters = subprocess.list2cmdline(command_args) if command_args else None
            result = ctypes.windll.shell32.ShellExecuteW(
                None,
                "runas",
                exe_path,
                parameters,
                cwd,
                1,
            )
            if result <= 32:
                return None
            return self._wait_for_process_in_dir(cwd, timeout=12.0)

        else:
            return subprocess.Popen(command, cwd=cwd, shell=False, env=env)

    def _wait_for_process_in_dir(self, directory, timeout=15.0):
        started_at = time.time()
        while self.is_running and time.time() - started_at < timeout:
            process = self.find_new_process_in_dir(directory, started_at)
            if process:
                return process
            time.sleep(0.5)
        return None

    def find_process_by_name(self, name):
        for proc in psutil.process_iter(['name', 'exe', 'cwd']):
            try:
                if proc.name().lower() == name.lower():
                    return proc
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
        return None

    def find_new_process_in_dir(self, directory, after_time):
        # Scan for processes running from this directory created after start_time
        # Note: creation_time is not always perfect, so we just look for active processes in that dir
        for proc in psutil.process_iter(['name', 'exe', 'create_time', 'cwd']):
            try:
                if proc.create_time() >= after_time - 5: # Allow slight drift
                    proc_exe = proc.exe()
                    if (
                        proc_exe
                        and os.path.normcase(os.path.commonpath([directory, proc_exe]))
                        == os.path.normcase(os.path.normpath(directory))
                    ):
                         return proc
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, ValueError):
                pass
        return None

    def get_children_recursive(self, pid):
        try:
            parent = psutil.Process(pid)
            return parent.children(recursive=True)
        except psutil.NoSuchProcess:
            return []

    def ensure_magpie_running(self):
        """Check if Magpie is running, if not start it using Global Config path if available."""
        try:
            # Check if tasklist contains Magpie.exe
            # psutil is better here
            found = False
            for proc in psutil.process_iter(['name']):
                if proc.info['name'] == 'Magpie.exe':
                    found = True
                    break

            if not found:
                # 1. Try Global Path
                magpie_path = self.config.get("magpie_path")

                # 2. Try Default Relative Path
                if not magpie_path or not os.path.exists(magpie_path):
                     magpie_path = os.path.join(APP_BASE_DIR, 'tools', 'Magpie', 'Magpie.exe')

                if magpie_path and os.path.exists(magpie_path):
                    subprocess.Popen([magpie_path], cwd=os.path.dirname(magpie_path), shell=False)
                    time.sleep(2)
                else:
                    print(f"Magpie executable not found. Configured path: {magpie_path}")
        except Exception as e:
            print(f"Magpie check failed: {e}")

    def is_magpie_scaling_active(self):
        """
        检查 Magpie 是否正在缩放。
        通过查找 Magpie 缩放窗口的固定类名来判断。
        参考: Magpie API 文档
        """
        try:
            # Magpie 缩放窗口的固定类名
            MAGPIE_SCALING_WINDOW_CLASS = "Window_Magpie_967EB565-6F73-4E94-AE53-00CC42592A22"
            hwnd = ctypes.windll.user32.FindWindowW(MAGPIE_SCALING_WINDOW_CLASS, None)
            return hwnd != 0
        except Exception as e:
            print(f"Error checking Magpie scaling status: {e}")
            return False

    def get_magpie_scaling_window(self):
        """
        获取 Magpie 缩放窗口句柄。
        参考: Magpie API 文档 - 通过类名查找缩放窗口
        """
        try:
            MAGPIE_SCALING_WINDOW_CLASS = "Window_Magpie_967EB565-6F73-4E94-AE53-00CC42592A22"
            hwnd = ctypes.windll.user32.FindWindowW(MAGPIE_SCALING_WINDOW_CLASS, None)
            return hwnd if hwnd != 0 else None
        except Exception:
            return None

    def get_magpie_scaling_info(self, hwnd_scaling):
        """
        获取 Magpie 缩放信息。
        参考: Magpie API 文档 - 通过窗口属性获取缩放信息

        返回字典包含:
        - src_hwnd: 源窗口句柄
        - is_windowed: 是否窗口模式缩放
        - src_rect: 源区域 (left, top, right, bottom)
        - dest_rect: 目标区域 (left, top, right, bottom)
        """
        if not hwnd_scaling:
            return None

        try:
            GetPropW = ctypes.windll.user32.GetPropW
            GetPropW.restype = ctypes.c_void_p

            info = {
                'src_hwnd': GetPropW(hwnd_scaling, "Magpie.SrcHWND"),
                'is_windowed': bool(GetPropW(hwnd_scaling, "Magpie.Windowed")),
                'src_rect': (
                    ctypes.c_long(GetPropW(hwnd_scaling, "Magpie.SrcLeft") or 0).value,
                    ctypes.c_long(GetPropW(hwnd_scaling, "Magpie.SrcTop") or 0).value,
                    ctypes.c_long(GetPropW(hwnd_scaling, "Magpie.SrcRight") or 0).value,
                    ctypes.c_long(GetPropW(hwnd_scaling, "Magpie.SrcBottom") or 0).value,
                ),
                'dest_rect': (
                    ctypes.c_long(GetPropW(hwnd_scaling, "Magpie.DestLeft") or 0).value,
                    ctypes.c_long(GetPropW(hwnd_scaling, "Magpie.DestTop") or 0).value,
                    ctypes.c_long(GetPropW(hwnd_scaling, "Magpie.DestRight") or 0).value,
                    ctypes.c_long(GetPropW(hwnd_scaling, "Magpie.DestBottom") or 0).value,
                ),
            }
            return info
        except Exception as e:
            print(f"Error getting Magpie scaling info: {e}")
            return None

    def _handle_background_mute(self, process):
        """
        Check if game process is foreground. If not, mute it.
        """
        try:
            is_foreground = self._is_process_foreground(process)

            # Mute if NOT foreground
            should_mute = not is_foreground

            if should_mute != self._last_mute_state:
                self._set_game_mute(process, should_mute)
                self._last_mute_state = should_mute

        except Exception as e:
            # Avoid spamming log
            pass

    def _is_process_foreground(self, process):
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return False

        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        foreground_pid = pid.value

        # 1. Direct Match against monitored process
        if foreground_pid == process.pid:
            return True

        # 2. Check children (sometimes launcher is parent, game is child, or vice versa if we monitor child)
        # Getting children recursively every second might be expensive, so we do shallow check
        # or maybe we should optimize this.
        # However, for typical VN usage, it's usually fine.
        try:
            # Check immediate children of monitored process
            children = process.children(recursive=True)
            for child in children:
                if child.pid == foreground_pid:
                    return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

        return False

    def _set_game_mute(self, root_process, is_muted):
         if not PYCAW_AVAILABLE:
            return

         # Identify target PIDs (Main + Children)
         target_pids = {root_process.pid}
         try:
             for child in root_process.children(recursive=True):
                 target_pids.add(child.pid)
         except:
             pass

         try:
            sessions = AudioUtilities.GetAllSessions()
            for session in sessions:
                if session.Process and session.ProcessId in target_pids:
                    volume = session._ctl.QueryInterface(ISimpleAudioVolume)
                    # 1 = Mute, 0 = Unmute
                    volume.SetMute(1 if is_muted else 0, None)
         except Exception as e:
            print(f"Audio mute error: {e}")

class GameDetailsPage(QWidget):
    back_clicked = pyqtSignal()

    def __init__(self, game_manager, main_window=None):
        super().__init__()
        self.game_manager = game_manager
        self.main_window = main_window
        self.game = None
        self.runner_thread = None
        self._header_downloader = None
        self._background_pixmap = None
        self.setup_ui()

    def setup_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        self.details_scroll = QScrollArea()
        self.details_scroll.setWidgetResizable(True)
        self.details_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.details_scroll.setStyleSheet(
            "QScrollArea { background: transparent; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        details_content = QWidget()
        details_content.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.layout = QVBoxLayout(details_content)
        self.layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.details_scroll.setWidget(details_content)
        root_layout.addWidget(self.details_scroll)

        # Header (Back Button + Steam Button)
        top_bar = QHBoxLayout()
        btn_back = QPushButton("← 返回")
        btn_back.clicked.connect(self.on_back_clicked)
        btn_back.setFixedWidth(80)
        btn_back.setStyleSheet("""
            QPushButton {
                border: none;
                font-weight: bold;
                color: #555;
                font-size: 14px;
                padding: 5px;
            }
            QPushButton:hover { color: #0078d7; background-color: #f0f0f0; border-radius: 4px; }
        """)
        top_bar.addWidget(btn_back)
        top_bar.addStretch()

        # Steam 集成按钮
        self.btn_steam = QPushButton("🎮 Steam")
        self.btn_steam.setToolTip("获取 Steam 头图背景")
        self.btn_steam.setStyleSheet("""
            QPushButton {
                background-color: #1b2838;
                color: #c7d5e0;
                border: none;
                border-radius: 4px;
                padding: 5px 12px;
                font-weight: bold;
            }
            QPushButton:hover { background-color: #2a475e; }
        """)
        self.btn_steam.clicked.connect(self.on_steam_clicked)
        top_bar.addWidget(self.btn_steam)

        self.layout.addLayout(top_bar)

        # Content
        content_layout = QHBoxLayout()
        content_layout.setContentsMargins(20, 10, 20, 20)
        self.layout.addLayout(content_layout)

        # Left: Cover
        self.cover_label = QLabel()
        self.cover_label.setMinimumSize(200, 300)
        self.cover_label.setMaximumSize(300, 450)
        self.cover_label.resize(300, 450)
        self.cover_label.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Preferred,
        )
        self.cover_label.setStyleSheet("""
            QLabel {
                background-color: #f0f0f0;
                border-radius: 12px;
                border: 1px solid #ddd;
            }
        """)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Add shadow effect to cover
        from PyQt6.QtWidgets import QGraphicsDropShadowEffect
        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(20)
        shadow.setColor(Qt.GlobalColor.gray)
        shadow.setOffset(0, 0)
        self.cover_label.setGraphicsEffect(shadow)

        content_layout.addWidget(self.cover_label)
        content_layout.addSpacing(30)

        # Right: Info
        info_layout = QVBoxLayout()
        info_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        content_layout.addLayout(info_layout)

        self.title_label = QLabel("Title")
        self.title_label.setStyleSheet("font-size: 32px; font-weight: bold; margin-bottom: 5px; color: #333;")
        self.title_label.setWordWrap(True)
        info_layout.addWidget(self.title_label)

        self.developer_label = QLabel("Developer")
        self.developer_label.setStyleSheet("font-size: 16px; color: #0078d7; margin-bottom: 10px; font-weight: 500;")
        info_layout.addWidget(self.developer_label)

        # Metadata Source Badge
        self.source_badge = QLabel("本地")
        self.source_badge.setFixedHeight(24)
        self.source_badge.setStyleSheet("""
            QLabel {
                background-color: #f8f9fa;
                color: #6c757d;
                padding: 4px 12px;
                border-radius: 12px;
                font-size: 12px;
                font-weight: 500;
            }
        """)
        info_layout.addWidget(self.source_badge)
        info_layout.addSpacing(10)

        self.path_label = QLabel("Path")
        self.path_label.setWordWrap(True)
        self.path_label.setStyleSheet("color: #888; font-size: 12px; margin-bottom: 10px;")
        info_layout.addWidget(self.path_label)

        # Stats Box
        stats_frame = QFrame()
        stats_frame.setMinimumHeight(80)  # Ensure minimum height
        stats_frame.setFixedHeight(80)  # Fixed height to prevent squeezing
        stats_frame.setStyleSheet("""
            QFrame {
                background-color: #f9f9f9;
                border-radius: 8px;
                border: 1px solid #eee;
            }
        """)
        stats_layout = QVBoxLayout(stats_frame)
        stats_layout.setContentsMargins(12, 10, 12, 10)
        stats_layout.setSpacing(6)
        self.time_label = QLabel("游玩时长: 0 分钟")
        self.time_label.setStyleSheet("font-weight: bold; font-size: 16px; color: #444; border: none;")
        self.time_label.setMinimumHeight(24)
        self.time_label.setFixedHeight(24)
        stats_layout.addWidget(self.time_label)

        self.last_played_label = QLabel("最后运行: 从未")
        self.last_played_label.setStyleSheet("color: #666; border: none;")
        self.last_played_label.setMinimumHeight(20)
        self.last_played_label.setFixedHeight(20)
        stats_layout.addWidget(self.last_played_label)

        info_layout.addWidget(stats_frame)

        # ===== Tags Section =====
        self.tags_section = QWidget()
        self.tags_section.setMinimumHeight(60)  # Minimum height for tags
        self.tags_section.setMaximumHeight(180)  # Increased max height to prevent squeezing
        tags_section_layout = QVBoxLayout(self.tags_section)
        tags_section_layout.setContentsMargins(0, 8, 0, 0)
        tags_section_layout.setSpacing(6)

        tags_title = QLabel("🏷️ 标签")
        tags_title.setStyleSheet("font-size: 14px; font-weight: bold; color: #333;")
        tags_section_layout.addWidget(tags_title)

        # Flow layout for tags (using a widget with wrap)
        self.tags_flow_widget = QWidget()
        self.tags_flow_layout = FlowLayout(self.tags_flow_widget, margin=0, h_spacing=8, v_spacing=8)
        tags_section_layout.addWidget(self.tags_flow_widget)

        info_layout.addWidget(self.tags_section)
        self.tags_section.setVisible(False)  # Hidden by default

        info_layout.addStretch()

        # Action Buttons
        self.btn_start = QPushButton("开始游戏")
        self.btn_start.setMinimumHeight(60)
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start.setStyleSheet("""
            QPushButton {
                background-color: #28a745;
                color: white;
                font-size: 22px;
                font-weight: bold;
                border-radius: 8px;
                border: none;
                padding: 10px;
            }
            QPushButton:hover {
                background-color: #34ce57;
                margin-top: -2px; /* Lift effect */
                border-bottom: 2px solid #1e7e34;
            }
            QPushButton:pressed {
                background-color: #1e7e34;
                margin-top: 2px;
                border-bottom: none;
            }
            QPushButton:disabled {
                background-color: #94d3a2;
                color: #e0e0e0;
                margin-top: 0px;
                border: none;
            }
        """)
        self.btn_start.clicked.connect(self.on_start_clicked)
        info_layout.addWidget(self.btn_start)

        info_layout.addSpacing(10)

        self.btn_settings = QPushButton("⚙  设  置")
        self.btn_settings.setMinimumHeight(45)
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.setStyleSheet("""
            QPushButton {
                background-color: #ffffff;
                color: #555;
                border: 1px solid #ccc;
                border-radius: 8px;
                font-size: 15px;
                font-weight: 500;
            }
            QPushButton:hover {
                background-color: #f5f5f5;
                color: #333;
                border-color: #bbb;
            }
            QPushButton:pressed {
                background-color: #e0e0e0;
            }
        """)
        self.btn_settings.clicked.connect(self.on_settings_clicked)
        info_layout.addWidget(self.btn_settings)

        info_layout.addSpacing(20)

        # Footer Note
        self.note_label = QLabel("注: 游戏可能需要额外配置才能正常运行。")
        self.note_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.note_label.setStyleSheet("color: #888; font-size: 12px; margin-top: 10px;")
        self.layout.addWidget(self.note_label)

        # ===== Characters Section =====
        self.characters_section = QWidget()
        characters_section_layout = QVBoxLayout(self.characters_section)
        characters_section_layout.setContentsMargins(20, 10, 20, 10)
        characters_section_layout.setSpacing(8)

        # Section title
        characters_title = QLabel("🎭 游戏角色")
        characters_title.setStyleSheet("""
            QLabel {
                font-size: 16px;
                font-weight: bold;
                color: #333;
                padding-bottom: 5px;
            }
        """)
        characters_section_layout.addWidget(characters_title)

        # Horizontal scroll area for character cards
        self.characters_scroll = QScrollArea()
        self.characters_scroll.setWidgetResizable(True)
        self.characters_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.characters_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.characters_scroll.setFixedHeight(175)  # Increased for portrait-style cards
        self.characters_scroll.setStyleSheet("""
            QScrollArea {
                background-color: transparent;
                border: none;
            }
            QScrollArea > QWidget > QWidget {
                background-color: transparent;
            }
            QScrollBar:horizontal {
                height: 8px;
                background: #f0f0f0;
                border-radius: 4px;
            }
            QScrollBar::handle:horizontal {
                background: #c0c0c0;
                border-radius: 4px;
                min-width: 30px;
            }
            QScrollBar::handle:horizontal:hover {
                background: #a0a0a0;
            }
        """)

        # Container widget for character cards
        self.characters_container = QWidget()
        self.characters_layout = QHBoxLayout(self.characters_container)
        self.characters_layout.setContentsMargins(0, 0, 0, 0)
        self.characters_layout.setSpacing(12)
        self.characters_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)

        self.characters_scroll.setWidget(self.characters_container)
        characters_section_layout.addWidget(self.characters_scroll)

        self.layout.addWidget(self.characters_section)

        # Initially hide the characters section
        self.characters_section.setVisible(False)

        self.achievements_section = QGroupBox("🏆 Steam 成就")
        achievements_layout = QVBoxLayout(self.achievements_section)
        self.achievements_summary = QLabel("")
        self.achievements_list = QListWidget()
        self.achievements_list.setMinimumHeight(120)
        self.achievements_list.setMaximumHeight(240)
        achievements_layout.addWidget(self.achievements_summary)
        achievements_layout.addWidget(self.achievements_list)
        self.layout.addWidget(self.achievements_section)
        self.achievements_section.setVisible(False)

        self.layout.addStretch()

    def set_game(self, game):
        self.game = game
        self.title_label.setText(game.title)
        self.developer_label.setText(game.developer if game.developer else "Unknown Developer")
        self.path_label.setText(game.exe_path)
        self._update_source_badge(game.source)
        self.update_stats_ui()

        # Update button text based on whether it's an archive
        if game.is_archive:
            self.btn_start.setText("📦 解压并安装")
            self.btn_start.setStyleSheet("""
                QPushButton {
                    background-color: #ff9800;
                    color: white;
                    font-size: 22px;
                    font-weight: bold;
                    border-radius: 8px;
                    border: none;
                    padding: 10px;
                }
                QPushButton:hover {
                    background-color: #ffb74d;
                    margin-top: -2px;
                    border-bottom: 2px solid #e65100;
                }
                QPushButton:pressed {
                    background-color: #e65100;
                    margin-top: 2px;
                    border-bottom: none;
                }
                QPushButton:disabled {
                    background-color: #ffcc80;
                    color: #e0e0e0;
                    margin-top: 0px;
                    border: none;
                }
            """)
        else:
            self.btn_start.setText("开始游戏")
            self.btn_start.setStyleSheet("""
                QPushButton {
                    background-color: #28a745;
                    color: white;
                    font-size: 22px;
                    font-weight: bold;
                    border-radius: 8px;
                    border: none;
                    padding: 10px;
                }
                QPushButton:hover {
                    background-color: #34ce57;
                    margin-top: -2px;
                    border-bottom: 2px solid #1e7e34;
                }
                QPushButton:pressed {
                    background-color: #1e7e34;
                    margin-top: 2px;
                    border-bottom: none;
                }
                QPushButton:disabled {
                    background-color: #94d3a2;
                    color: #e0e0e0;
                    margin-top: 0px;
                    border: none;
                }
            """)

        if game.icon_path and os.path.exists(game.icon_path):
             pixmap = QPixmap(game.icon_path)
             if not pixmap.isNull():
                 self.cover_label.setPixmap(pixmap.scaled(
                     self.cover_label.size(),
                     Qt.AspectRatioMode.KeepAspectRatio,
                     Qt.TransformationMode.SmoothTransformation
                 ))
        else:
             self.cover_label.setText("No Image")
             self.cover_label.setPixmap(QPixmap())

        # Populate tags section
        self._populate_tags(game.tags)

        # Load Steam header background
        self._load_steam_header_background()

        # Populate characters section
        self._populate_characters(game.characters)
        self._populate_achievements(game.achievements)

    def _populate_tags(self, tags):
        """Populate the tags display with clickable tag badges."""
        # Clear existing tags
        while self.tags_flow_layout.count():
            item = self.tags_flow_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not tags:
            self.tags_section.setVisible(False)
            return

        self.tags_section.setVisible(True)

        # Colors for tag badges
        colors = ["#667eea", "#764ba2", "#f093fb", "#f5576c", "#4facfe",
                  "#43e97b", "#38f9d7", "#fa709a", "#fee140", "#30cfd0",
                  "#11998e", "#fc4a1a", "#6a11cb", "#2575fc", "#c471ed"]

        for i, tag in enumerate(tags[:15]):  # Limit to 15 tags
            color = colors[i % len(colors)]
            tag_btn = QPushButton(tag)
            tag_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            tag_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {color};
                    color: white;
                    border: none;
                    border-radius: 12px;
                    padding: 5px 12px;
                    font-size: 12px;
                    font-weight: 500;
                }}
                QPushButton:hover {{
                    opacity: 0.8;
                    background-color: {color}dd;
                }}
            """)
            tag_btn.setToolTip(f"点击筛选标签: {tag}")
            # Connect to filter by this tag
            tag_btn.clicked.connect(lambda checked, t=tag: self._on_tag_clicked(t))
            self.tags_flow_layout.addWidget(tag_btn)

    def _on_tag_clicked(self, tag):
        """Handle tag click - navigate back to library with tag filter."""
        # Emit back signal and set filter
        # We need to communicate with parent GameLibraryWidget
        parent = self.parent()
        while parent:
            if hasattr(parent, 'current_filter') and hasattr(parent, 'refresh_game_list'):
                # Check if tag exists, if not add it to the game
                if tag not in self.game.tags:
                    self.game.tags.append(tag)
                    self.game_manager.save_games()

                # Set filter and navigate back
                parent.current_filter = ('tag', tag)
                parent.refresh_category_list()
                parent.refresh_game_list()
                parent.show_library()
                break
            parent = parent.parent()

    def _load_steam_header_background(self):
        """加载 Steam header 作为背景"""
        if not self.game:
            return

        self._background_pixmap = None

        # 如果已有缓存的 header 图片
        if self.game.steam_header_path and os.path.exists(self.game.steam_header_path):
            self._background_pixmap = QPixmap(self.game.steam_header_path)
            self.update()
        elif self.game.steam_app_id:
            # 异步下载
            self._download_steam_header(self.game.steam_app_id)

    def _download_steam_header(self, app_id):
        """异步下载 Steam header"""
        cache_dir = os.path.join(DATA_DIR, 'steam_headers')

        self._header_downloader = SteamHeaderDownloader(self.game.id, app_id, cache_dir)
        self._header_downloader.finished.connect(self._on_steam_header_downloaded)
        self._header_downloader.start()

    def _on_steam_header_downloaded(self, game_id, local_path):
        """Steam header 下载完成回调"""
        if self.game and self.game.id == game_id and local_path:
            self.game.steam_header_path = local_path
            self.game_manager.save_games()
            self._background_pixmap = QPixmap(local_path)
            self.update()

    def on_steam_clicked(self):
        """Steam 按钮点击处理"""
        if not self.game:
            return

        # 创建菜单
        menu = QMenu(self)

        # 搜索 Steam AppID
        search_action = menu.addAction("🔍 搜索 Steam AppID")
        search_action.triggered.connect(self._search_steam_app_id)

        # 手动输入 AppID
        manual_action = menu.addAction("✏️ 手动输入 AppID")
        manual_action.triggered.connect(self._manual_steam_app_id)

        # 如果有 AppID，显示更多选项
        if self.game.steam_app_id:
            menu.addSeparator()

            # 下载/刷新 header
            refresh_action = menu.addAction("🖼️ 刷新背景图")
            refresh_action.triggered.connect(lambda: self._download_steam_header(self.game.steam_app_id))

            achievements_action = menu.addAction("🏆 同步 Steam 成就")
            achievements_action.triggered.connect(self._sync_steam_achievements)

            # 通过 Steam 启动
            launch_action = menu.addAction("🚀 通过 Steam 启动")
            launch_action.triggered.connect(lambda: SteamHelper.launch_steam_game(self.game.steam_app_id))

            # 打开 Steam 商店页面
            store_action = menu.addAction("🛒 打开 Steam 商店页")
            store_action.triggered.connect(lambda: os.startfile(f"https://store.steampowered.com/app/{self.game.steam_app_id}"))

        menu.exec(self.btn_steam.mapToGlobal(self.btn_steam.rect().bottomLeft()))

    def _sync_steam_achievements(self):
        api_key = self.game_manager.config.get_secret("steam_api_key")
        steam_id = str(self.game_manager.config.get("steam_id", "") or "")
        if not api_key or not steam_id:
            QMessageBox.warning(self, "缺少配置", "请先在“Steam 导入”中配置 API Key 和 SteamID64。")
            return
        self._achievement_worker = SteamAchievementsWorker(
            api_key,
            steam_id,
            self.game.steam_app_id,
            self,
        )
        self._achievement_worker.finished_signal.connect(self._on_steam_achievements)
        self._achievement_worker.error_signal.connect(
            lambda message: QMessageBox.warning(self, "同步失败", message)
        )
        self._achievement_worker.start()

    def _on_steam_achievements(self, achievements):
        if not self.game:
            return
        self.game.achievements = list(achievements or [])
        self.game.steam_last_synced = (
            datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        )
        self.game_manager.save_games()
        self._populate_achievements(self.game.achievements)
        unlocked = sum(1 for item in achievements if item.get("achieved"))
        QMessageBox.information(
            self,
            "成就同步完成",
            f"已解锁 {unlocked}/{len(achievements)} 项成就。",
        )

    def _search_steam_app_id(self):
        """搜索 Steam AppID"""
        if not self.game:
            return
        self._steam_search_worker = self.game_manager.create_metadata_worker(
            self.game.title,
            self.game.exe_path,
            "Steam",
            media_kind="game",
        )
        self._steam_search_worker.search_finished.connect(self._on_steam_app_results)
        self._steam_search_worker.start()

    def _on_steam_app_results(self, results):
        if not results:
            message = self.game_manager.metadata_manager.source_status.get(
                "Steam",
                f"未能在 Steam 上找到“{self.game.title}”",
            )
            QMessageBox.warning(self, "未找到", message)
            return
        choices = [{
            "title": item.title,
            "year": "",
            "developer": "",
            "score": item.match_score or item.score,
            "cover_url": "",
            "summary": f"Steam AppID: {item.source_id}",
            "source": "Steam",
            "scraped_id": item.source_id,
            "_obj": item,
        } for item in results]
        dialog = GameSearchResultsDialog(choices, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.selected_item:
            return
        selected = dialog.selected_item
        app_id = str(selected.get("scraped_id") or "")
        if not app_id.isdigit():
            return
        self.game.steam_app_id = app_id
        self.game.source_refs["steam"] = app_id
        self.game.media_kind = "game"
        self.game_manager.save_games()
        self._download_steam_header(app_id)

    def _manual_steam_app_id(self):
        """手动输入 Steam AppID"""
        if not self.game:
            return

        current_id = self.game.steam_app_id or ""
        app_id, ok = QInputDialog.getText(
            self, "输入 Steam AppID",
            "请输入游戏的 Steam AppID:\n(可在 Steam 商店页面 URL 中找到)",
            text=current_id
        )

        if ok and app_id.strip():
            app_id = app_id.strip()
            if not app_id.isdigit():
                QMessageBox.warning(self, "格式错误", "Steam AppID 必须为数字。")
                return
            self.game.steam_app_id = app_id
            self.game.source_refs["steam"] = app_id
            self.game.media_kind = "game"
            self.game_manager.save_games()
            self._download_steam_header(app_id)

    def paintEvent(self, event):
        """绘制 Steam header 背景（淡化效果）"""
        super().paintEvent(event)

        if self._background_pixmap and not self._background_pixmap.isNull():
            from PyQt6.QtGui import QPainter, QLinearGradient, QBrush

            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

            # 计算绘制区域（顶部区域）
            header_height = min(300, self.height() // 2)
            target_rect = QRect(0, 0, self.width(), header_height)

            # 缩放图片以覆盖区域
            scaled_pixmap = self._background_pixmap.scaled(
                self.width(), header_height,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            )

            # 居中裁剪
            x_offset = (scaled_pixmap.width() - self.width()) // 2
            y_offset = (scaled_pixmap.height() - header_height) // 2
            source_rect = QRect(x_offset, y_offset, self.width(), header_height)

            # 绘制图片（半透明）
            painter.setOpacity(0.15)
            painter.drawPixmap(target_rect, scaled_pixmap, source_rect)

            # 添加渐变遮罩
            painter.setOpacity(1.0)
            gradient = QLinearGradient(0, 0, 0, header_height)
            gradient.setColorAt(0, Qt.GlobalColor.transparent)
            gradient.setColorAt(0.7, Qt.GlobalColor.transparent)
            gradient.setColorAt(1.0, self.palette().window().color())

            painter.fillRect(target_rect, QBrush(gradient))
            painter.end()

    def _populate_characters(self, characters):
        """Populate the characters scroll area with character cards."""
        # Clear existing character cards
        while self.characters_layout.count():
            item = self.characters_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # Check if there are characters to display
        if not characters:
            self.characters_section.setVisible(False)
            return

        # Show the section
        self.characters_section.setVisible(True)

        # Add character cards
        for i, char_data in enumerate(characters):
            # Handle both dict and object types
            if hasattr(char_data, 'to_dict'):
                char_dict = char_data.to_dict()
            elif isinstance(char_data, dict):
                char_dict = char_data
            else:
                continue

            card = CharacterCard(char_dict)
            card.double_clicked.connect(self._on_character_double_clicked)
            self.characters_layout.addWidget(card)

        # Add stretch at the end
        self.characters_layout.addStretch()

    def _populate_achievements(self, achievements):
        rows = list(achievements or [])
        self.achievements_list.clear()
        if not rows:
            self.achievements_section.setVisible(False)
            return
        unlocked = sum(1 for item in rows if item.get("achieved"))
        self.achievements_summary.setText(f"已解锁 {unlocked}/{len(rows)}")
        for achievement in rows:
            marker = "✓" if achievement.get("achieved") else "○"
            name = achievement.get("name") or achievement.get("api_name") or "未命名成就"
            item = QListWidgetItem(f"{marker} {name}")
            item.setToolTip(str(achievement.get("description") or ""))
            if not achievement.get("achieved"):
                item.setForeground(Qt.GlobalColor.gray)
            self.achievements_list.addItem(item)
        self.achievements_section.setVisible(True)

    def _on_character_double_clicked(self, character_data):
        """Show character detail dialog when a character card is double-clicked."""
        dialog = CharacterDetailDialog(character_data, self)
        dialog.exec()

    def _update_source_badge(self, source):
        """Update source badge with appropriate text and styling based on source type."""
        source_config = {
            "local": ("📁 本地", "#6c757d", "#f8f9fa"),
            "bangumi": ("🎌 Bangumi", "#f09199", "#fff5f6"),
            "vndb": ("📚 VNDB", "#1a73e8", "#e8f4fd"),
            "dlsite": ("🛒 DLsite", "#ff6b35", "#fff4f0"),
            "getchu": ("🎮 Getchu", "#28a745", "#f0fff4"),
            "steam": ("🎮 Steam", "#1b2838", "#c7d5e0"),
        }

        display_name, text_color, bg_color = source_config.get(
            source.lower() if source else "local",
            (f"📄 {source}" if source else "📁 本地", "#6c757d", "#f8f9fa")
        )

        self.source_badge.setText(display_name)
        self.source_badge.setStyleSheet(f"""
            QLabel {{
                background-color: {bg_color};
                color: {text_color};
                padding: 4px 12px;
                border-radius: 12px;
                font-size: 12px;
                font-weight: 500;
            }}
        """)

    def update_stats_ui(self):
        if not self.game:
            return

        hours = int(self.game.play_time // 3600)
        minutes = int((self.game.play_time % 3600) // 60)
        time_text = f"本地 {hours}h {minutes}m"
        if self.game.steam_playtime_minutes:
            steam_hours, steam_minutes = divmod(self.game.steam_playtime_minutes, 60)
            time_text += f" · Steam {steam_hours}h {steam_minutes}m"
        self.time_label.setText(time_text)

        last = self.game.last_played if self.game.last_played else "从未"
        self.last_played_label.setText(f"最后运行: {last}")

    def on_back_clicked(self):
        self.back_clicked.emit()

    def on_start_clicked(self):
        if not self.game:
            return

        # Handle archive games - prompt for extraction
        if self.game.is_archive:
            self._start_archive_extraction()
            return

        # Check Executable Confirmation
        if not self.game.should_launch_via_steam and not self.game.executable_confirmed:
            # Check files in directory
            try:
                files = os.listdir(self.game.working_dir)
                exes = [f for f in files if f.lower().endswith('.exe')]

                if len(exes) == 0:
                    QMessageBox.warning(self, "错误", "在游戏目录中找不到可执行文件。")
                    return
                elif len(exes) == 1:
                    # Auto confirm
                    self.game.exe_path = os.path.join(self.game.working_dir, exes[0])
                    self.game.executable_confirmed = True
                    self.game_manager.save_games()
                    # Refresh UI path label
                    self.path_label.setText(f"路径: {self.game.exe_path}")
                else:
                    # Multiple exes, check if current exe_path is valid and in list
                    current_exe_name = os.path.basename(self.game.exe_path)

                    # Open Selector
                    dialog = ExecutableSelectorDialog(self.game.working_dir, self)
                    if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_path:
                        self.game.exe_path = dialog.selected_path
                        self.game.executable_confirmed = True
                        self.game_manager.save_games()
                        # Refresh UI path label
                        self.path_label.setText(f"路径: {self.game.exe_path}")
                    else:
                        # Cancelled
                        return
            except OSError:
                QMessageBox.warning(self, "错误", "无法访问游戏目录。")
                return

        self.btn_start.setEnabled(False)
        self.btn_start.setText("运行中...")

        # Track session start time for play history
        self.session_start_time = datetime.datetime.now()

        self.runner_thread = GameRunnerWorker(self.game)
        self.runner_thread.session_finished.connect(self.on_session_finished)
        self.runner_thread.session_data_ready.connect(self.on_session_data_ready)
        self.runner_thread.tracking_lost_signal.connect(self.on_tracking_lost)
        self.runner_thread.game_started.connect(self._on_game_started_action)
        self.runner_thread.game_finished.connect(self._on_game_finished_action)
        self.runner_thread.start()

    def _start_archive_extraction(self):
        """Handle extraction of archive game files."""
        if not self.game or not self.game.is_archive:
            return

        archive_path = self.game.exe_path
        if not os.path.exists(archive_path):
            QMessageBox.warning(self, "错误", "压缩文件不存在。")
            return

        # Default extract path: same directory as archive, folder name = archive name without extension
        archive_dir = os.path.dirname(archive_path)
        archive_name = os.path.splitext(os.path.basename(archive_path))[0]
        default_extract_dir = os.path.join(archive_dir, archive_name)

        # Show dialog to choose extract directory
        dialog = QDialog(self)
        dialog.setWindowTitle("解压设置")
        dialog.setFixedSize(500, 150)

        layout = QVBoxLayout(dialog)

        layout.addWidget(QLabel("请选择解压路径："))

        path_layout = QHBoxLayout()
        path_input = QLineEdit(default_extract_dir)
        btn_browse = QPushButton("浏览...")
        btn_browse.setFixedWidth(80)

        def browse_folder():
            folder = QFileDialog.getExistingDirectory(dialog, "选择解压目录", archive_dir)
            if folder:
                path_input.setText(folder)

        btn_browse.clicked.connect(browse_folder)
        path_layout.addWidget(path_input)
        path_layout.addWidget(btn_browse)
        layout.addLayout(path_layout)

        # Buttons
        btn_layout = QHBoxLayout()
        btn_ok = QPushButton("开始解压")
        btn_ok.setStyleSheet("background-color: #ff9800; color: white; font-weight: bold; padding: 8px 16px;")
        btn_cancel = QPushButton("取消")
        btn_cancel.setStyleSheet("padding: 8px 16px;")

        btn_layout.addStretch()
        btn_layout.addWidget(btn_ok)
        btn_layout.addWidget(btn_cancel)
        layout.addLayout(btn_layout)

        btn_ok.clicked.connect(dialog.accept)
        btn_cancel.clicked.connect(dialog.reject)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        extract_dir = path_input.text().strip()
        if not extract_dir:
            QMessageBox.warning(self, "错误", "请指定解压路径。")
            return

        # Start extraction in background
        self.btn_start.setEnabled(False)
        self.btn_start.setText("解压中...")

        # Create progress dialog
        self.unpack_progress = QProgressDialog("正在解压...", "取消", 0, 100, self)
        self.unpack_progress.setWindowTitle("解压进度")
        self.unpack_progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.unpack_progress.setAutoClose(False)
        self.unpack_progress.setAutoReset(False)
        self.unpack_progress.show()

        # Start UnpackWorker
        self.unpack_worker = UnpackWorker(archive_path, extract_dir)
        self.unpack_worker.progress_signal.connect(self._on_unpack_progress)
        self.unpack_worker.status_signal.connect(self._on_unpack_status)
        self.unpack_worker.finished_signal.connect(self._on_unpack_finished)

        self.unpack_progress.canceled.connect(self.unpack_worker.cancel)

        self.unpack_worker.start()

    def _on_unpack_progress(self, current, total):
        if hasattr(self, 'unpack_progress') and self.unpack_progress:
            percent = int((current / total) * 100) if total > 0 else 0
            self.unpack_progress.setValue(percent)

    def _on_unpack_status(self, status):
        if hasattr(self, 'unpack_progress') and self.unpack_progress:
            self.unpack_progress.setLabelText(status)

    def _on_unpack_finished(self, success, result):
        if hasattr(self, 'unpack_progress') and self.unpack_progress:
            self.unpack_progress.close()

        self.btn_start.setEnabled(True)

        if not success:
            QMessageBox.critical(self, "解压失败", result)
            self.set_game(self.game)  # Reset button state
            return

        extract_dir = result

        # Update game object
        self.game.is_archive = False
        self.game.working_dir = extract_dir
        self.game.text_folder_path = extract_dir

        # Find executables in extracted directory
        try:
            files = os.listdir(extract_dir)
            exes = [f for f in files if f.lower().endswith('.exe')]

            if len(exes) == 0:
                # Check subdirectories (some archives have a single root folder)
                subdirs = [d for d in files if os.path.isdir(os.path.join(extract_dir, d))]
                if len(subdirs) == 1:
                    # Check the subdirectory
                    subdir_path = os.path.join(extract_dir, subdirs[0])
                    sub_files = os.listdir(subdir_path)
                    exes = [f for f in sub_files if f.lower().endswith('.exe')]
                    if exes:
                        extract_dir = subdir_path
                        self.game.working_dir = extract_dir
                        self.game.text_folder_path = extract_dir
                        files = sub_files

            if len(exes) == 0:
                QMessageBox.warning(self, "提示", "解压完成，但未找到可执行文件。请手动设置游戏路径。")
                self.game.executable_confirmed = False
            elif len(exes) == 1:
                self.game.exe_path = os.path.join(extract_dir, exes[0])
                self.game.executable_confirmed = True
                QMessageBox.information(self, "解压完成", f"游戏已解压完成！\n已自动选择: {exes[0]}")
            else:
                # Multiple exes - show selector
                dialog = ExecutableSelectorDialog(extract_dir, self)
                if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_path:
                    self.game.exe_path = dialog.selected_path
                    self.game.executable_confirmed = True
                else:
                    self.game.exe_path = os.path.join(extract_dir, exes[0])
                    self.game.executable_confirmed = False
                QMessageBox.information(self, "解压完成", "游戏已解压完成！")

        except OSError as e:
            QMessageBox.warning(self, "警告", f"解压完成，但读取目录时出错: {e}")
            self.game.executable_confirmed = False

        # Save changes
        self.game_manager.save_games()

        # Refresh UI
        self.set_game(self.game)
        self.path_label.setText(self.game.exe_path)

    def on_tracking_lost(self):
        # Allow manual selection
        dialog = ProcessSelectorDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_process_name:
            self.game.target_process_name = dialog.selected_process_name
            self.game_manager.save_games()
            QMessageBox.information(self, "进程更新", f"已绑定游戏进程: {self.game.target_process_name}\n下次启动将优先监控此进程。")

    def on_settings_clicked(self):
        if not self.game:
            return

        dialog = GameSettingsDialog(self.game, self.game_manager)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.set_game(self.game) # Refresh UI

    def on_session_finished(self, duration):
        """Called when game session ends - resets UI state."""
        self.btn_start.setEnabled(True)
        self.btn_start.setText("开始游戏")
        self.update_stats_ui()

    def on_session_data_ready(self, session_data):
        """Called with full session data from GameRunnerWorker."""
        if not self.game:
            return

        # Add the play session to game history
        self.game.play_history.append(session_data)
        self.game.play_time += session_data.get('duration', 0)
        self.game.last_played = session_data.get('end_time', datetime.datetime.now().isoformat())

        # Save changes
        self.game_manager.save_games()

        # Update UI
        self.update_stats_ui()


    def _on_game_started_action(self):
        """游戏启动时，根据配置执行主窗口操作"""
        if not self.main_window:
            return

        action = self.game_manager.config.get("window_on_game_launch", "keep")

        if action == "minimize":
            self.main_window.showMinimized()
        elif action == "minimize_tray" or action == "hide":
            self.main_window.hide()

        if self.main_window.tray_icon and self.game_manager.config.get("tray_notifications", True):
            self.main_window.tray_icon.showMessage(
                "游戏已启动",
                f"'{self.game.title}' 正在运行...",
                QSystemTrayIcon.MessageIcon.Information,
                2000
            )

    def _on_game_finished_action(self, game_title):
        """游戏结束时，根据配置执行主窗口操作"""
        if not self.main_window:
            return

        if self.game_manager.config.get("restore_after_game", True):
            if self.main_window.isHidden():
                self.main_window.show_and_raise()

        if self.main_window.tray_icon and self.game_manager.config.get("tray_notifications", True):
            self.main_window.tray_icon.showMessage(
                "游戏已结束",
                f"'{game_title}' 已结束运行。",
                QSystemTrayIcon.MessageIcon.Information,
                3000
            )
class GamePropertiesPanel(QWidget):
    """Side panel for editing game details directly."""
    def __init__(self, game_manager, parent=None):
        super().__init__(parent)
        self.game_manager = game_manager
        self.current_game = None
        self.setMinimumWidth(260)
        self.setMaximumWidth(440)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.setObjectName("PropertiesPanel")
        self.setStyleSheet("""
            #PropertiesPanel {
                background-color: #f9f9f9;
                border-left: 1px solid #dcdcdc;
            }
            QLabel {
                color: #555;
            }
            QLineEdit, QTextEdit {
                border: 1px solid #ccc;
                border-radius: 4px;
                padding: 4px;
                background-color: white;
            }
            QLineEdit:focus, QTextEdit:focus {
                border-color: #0078d7;
            }
        """)
        self.init_ui()
        self.setEnabled(False)  # Disabled until a game is selected

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 20, 15, 20)
        layout.setSpacing(15)

        # Title Header
        lbl_header = QLabel("游戏属性")
        lbl_header.setStyleSheet("font-size: 16px; font-weight: bold; color: #333;")
        layout.addWidget(lbl_header)

        # Form Layout
        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)

        self.edit_title = QLineEdit()
        self.edit_title.editingFinished.connect(self.save_changes)
        form.addRow("标题:", self.edit_title)

        self.edit_dev = QLineEdit()
        self.edit_dev.editingFinished.connect(self.save_changes)
        form.addRow("开发商:", self.edit_dev)

        self.edit_cmd = QLineEdit()
        self.edit_cmd.setPlaceholderText("例如: -opengl")
        self.edit_cmd.editingFinished.connect(self.save_changes)
        form.addRow("启动参数:", self.edit_cmd)

        # Metadata Source Label with change button
        source_layout = QHBoxLayout()
        source_layout.setSpacing(8)

        self.lbl_source = QLabel("本地")
        self.lbl_source.setStyleSheet("""
            QLabel {
                background-color: #e8f4fd;
                color: #0078d7;
                padding: 4px 8px;
                border-radius: 4px;
                font-size: 12px;
                font-weight: 500;
            }
        """)
        source_layout.addWidget(self.lbl_source)

        self.btn_change_source = QPushButton("🔄")
        self.btn_change_source.setToolTip("重新搜索元数据")
        self.btn_change_source.setFixedSize(28, 28)
        self.btn_change_source.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_change_source.setStyleSheet("""
            QPushButton {
                background-color: #f0f0f0;
                border: 1px solid #ddd;
                border-radius: 4px;
                font-size: 12px;
            }
            QPushButton:hover {
                background-color: #e0e0e0;
                border-color: #ccc;
            }
        """)
        self.btn_change_source.clicked.connect(self.on_change_source_clicked)
        source_layout.addWidget(self.btn_change_source)
        source_layout.addStretch()

        form.addRow("数据来源:", source_layout)

        layout.addLayout(form)

        # Description
        layout.addWidget(QLabel("简介:"))
        self.edit_desc = QTextEdit() # Fixed import and usage of QTextEdit.
        self.edit_desc.setPlaceholderText("游戏简介或说明")
        self.edit_desc.setFixedHeight(100)
        self.edit_desc.textChanged.connect(self.save_changes) # Direct connect to save_changes
        layout.addWidget(self.edit_desc)

        self.check_lock_metadata = QCheckBox("保护手工字段，自动更新时不覆盖")
        self.check_lock_metadata.setToolTip("保护标题、开发商和简介；再次取消可恢复自动更新。")
        self.check_lock_metadata.toggled.connect(self._toggle_metadata_lock)
        layout.addWidget(self.check_lock_metadata)

        # Tools / Actions
        layout.addSpacing(10)
        grp_actions = QGroupBox("操作")
        vbox_actions = QVBoxLayout(grp_actions)

        self.btn_open_folder = QPushButton("📂 打开所在文件夹")
        self.btn_open_folder.clicked.connect(self.open_folder)
        vbox_actions.addWidget(self.btn_open_folder)

        self.btn_rescan = QPushButton("🔄 重新获取元数据")
        self.btn_rescan.clicked.connect(self.rescan_metadata)
        vbox_actions.addWidget(self.btn_rescan)

        layout.addWidget(grp_actions)
        layout.addStretch()

    def set_game(self, game):
        self.current_game = game
        if game:
            self.setEnabled(True)
            # Ensure we unblock signals before setting text if we want to avoid loops,
            # OR make sure our save_changes logic checks for redundant saves.
            # Assuming editingFinished only triggers on user interaction or losing focus, which is fine.
            self.edit_title.setText(game.title)
            self.edit_dev.setText(game.developer)
            self.edit_cmd.setText(game.command_args)
            self.edit_desc.blockSignals(True) # Prevent textChanged during programmatic set
            self.edit_desc.setText(game.description)
            self.edit_desc.blockSignals(False)
            self.check_lock_metadata.blockSignals(True)
            self.check_lock_metadata.setChecked(
                bool({"title", "developer", "description"} & game.metadata_locked_fields)
            )
            self.check_lock_metadata.blockSignals(False)
            # Update source label with friendly name and styling
            self._update_source_label(game.source)
            refs = ", ".join(
                f"{name}: {source_id}"
                for name, source_id in sorted(game.source_refs.items())
            )
            self.lbl_source.setToolTip(refs or "本地记录")
        else:
            self.setEnabled(False)
            self.edit_title.clear()
            self.edit_dev.clear()
            self.edit_cmd.clear()
            self.edit_desc.blockSignals(True)
            self.edit_desc.clear()
            self.edit_desc.blockSignals(False)
            self.check_lock_metadata.blockSignals(True)
            self.check_lock_metadata.setChecked(False)
            self.check_lock_metadata.blockSignals(False)
            self.lbl_source.setText("本地")
            self._update_source_label("local")

    def _update_source_label(self, source):
        """Update source label with appropriate text and styling based on source type."""
        source_config = {
            "local": ("本地", "#6c757d", "#f8f9fa"),
            "bangumi": ("Bangumi", "#f09199", "#fff5f6"),
            "vndb": ("VNDB", "#1a73e8", "#e8f4fd"),
            "dlsite": ("DLsite", "#ff6b35", "#fff4f0"),
            "getchu": ("Getchu", "#28a745", "#f0fff4"),
            "steam": ("Steam", "#1b2838", "#c7d5e0"),
        }

        display_name, text_color, bg_color = source_config.get(
            source.lower() if source else "local",
            (source or "本地", "#6c757d", "#f8f9fa")
        )

        self.lbl_source.setText(display_name)
        self.lbl_source.setStyleSheet(f"""
            QLabel {{
                background-color: {bg_color};
                color: {text_color};
                padding: 4px 8px;
                border-radius: 4px;
                font-size: 12px;
                font-weight: 500;
            }}
        """)

    def save_changes(self):
        if not self.current_game:
            return

        changed = False
        changed_fields = set()
        if self.edit_title.text() != self.current_game.title:
            self.current_game.title = self.edit_title.text()
            changed = True
            changed_fields.add("title")

        if self.edit_dev.text() != self.current_game.developer:
            self.current_game.developer = self.edit_dev.text()
            changed = True
            changed_fields.add("developer")

        if self.edit_cmd.text() != self.current_game.command_args:
            self.current_game.command_args = self.edit_cmd.text()
            changed = True

        if self.edit_desc.toPlainText() != self.current_game.description:
            self.current_game.description = self.edit_desc.toPlainText()
            changed = True
            changed_fields.add("description")

        if changed:
            self.current_game.metadata_locked_fields.update(changed_fields)
            for field in changed_fields:
                self.current_game.field_sources[field] = "user"
            self.game_manager.save_games_debounced(600)

    def _toggle_metadata_lock(self, checked):
        if not self.current_game:
            return
        protected = {"title", "developer", "description"}
        if checked:
            self.current_game.metadata_locked_fields.update(protected)
        else:
            self.current_game.metadata_locked_fields.difference_update(protected)
        self.game_manager.save_games_debounced(300)

    def open_folder(self):
        if self.current_game and os.path.exists(self.current_game.working_dir):
            if not ShellGateway.open_folder(self.current_game.working_dir):
                QApplication.clipboard().setText(self.current_game.working_dir)

    def rescan_metadata(self):
        if self.current_game:
            # Trigger metadata fetch
             if self.game_manager.auto_scheduler:
                self.game_manager.auto_scheduler.queue_game(self.current_game)
                QMessageBox.information(self, "请求已提交", "已将该游戏加入元数据获取队列。")

    def on_change_source_clicked(self):
        """Open a dialog to search and change the metadata source."""
        if not self.current_game:
            return

        # Create a search dialog
        dialog = QDialog(self)
        dialog.setWindowTitle("搜索元数据")
        dialog.setMinimumSize(500, 300)

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(12)

        # Search input
        search_layout = QHBoxLayout()

        self.search_input = QLineEdit()
        self.search_input.setText(self.current_game.title)
        self.search_input.setPlaceholderText("输入游戏名称搜索...")
        self.search_input.setStyleSheet("""
            QLineEdit {
                padding: 8px 12px;
                border: 1px solid #ccc;
                border-radius: 6px;
                font-size: 14px;
            }
        """)
        search_layout.addWidget(self.search_input)

        self.source_combo = QComboBox()
        self.game_manager.populate_metadata_source_combo(self.source_combo)
        self.source_combo.setMinimumWidth(110)
        self.source_combo.setMaximumWidth(160)
        self.source_combo.setStyleSheet("""
            QComboBox {
                padding: 6px 10px;
                border: 1px solid #ccc;
                border-radius: 6px;
            }
        """)
        search_layout.addWidget(self.source_combo)

        btn_search = QPushButton("搜索")
        btn_search.setStyleSheet("""
            QPushButton {
                background-color: #0078d7;
                color: white;
                padding: 8px 16px;
                border-radius: 6px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #1084e3;
            }
        """)
        btn_search.clicked.connect(lambda: self._do_source_search(dialog))
        search_layout.addWidget(btn_search)

        layout.addLayout(search_layout)

        # Progress bar
        self.search_progress = QProgressBar()
        self.search_progress.setRange(0, 0)
        self.search_progress.setFixedHeight(4)
        self.search_progress.setTextVisible(False)
        self.search_progress.hide()
        layout.addWidget(self.search_progress)

        # Results list
        self.results_list = QListWidget()
        self.results_list.setStyleSheet("""
            QListWidget {
                border: 1px solid #ddd;
                border-radius: 6px;
                background: white;
            }
            QListWidget::item {
                padding: 10px;
                border-bottom: 1px solid #eee;
            }
            QListWidget::item:selected {
                background-color: #e3f2fd;
                color: #333;
            }
            QListWidget::item:hover {
                background-color: #f5f5f5;
            }
        """)
        layout.addWidget(self.results_list)

        # Buttons
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(dialog.reject)
        btn_layout.addWidget(btn_cancel)

        btn_apply = QPushButton("应用选中")
        btn_apply.setStyleSheet("""
            QPushButton {
                background-color: #28a745;
                color: white;
                padding: 8px 16px;
                border-radius: 6px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #34ce57;
            }
        """)
        btn_apply.clicked.connect(lambda: self._apply_selected_source(dialog))
        btn_layout.addWidget(btn_apply)

        layout.addLayout(btn_layout)

        # Store results for later
        self._search_results = []

        dialog.exec()

    def _do_source_search(self, dialog):
        """Perform the metadata search."""
        keyword = self.search_input.text().strip()
        if not keyword:
            return

        source = self.source_combo.currentData() or self.source_combo.currentText()
        self.search_progress.show()
        self.results_list.clear()

        # Create worker
        self._search_worker = self.game_manager.create_metadata_worker(
            keyword,
            self.current_game.exe_path,
            source,
            media_kind=self.current_game.media_kind,
        )
        self._search_worker.search_finished.connect(
            lambda results: self._on_source_search_finished(results, dialog)
        )
        self._search_worker.start()

    def _on_source_search_finished(self, results, dialog):
        """Handle search results."""
        self.search_progress.hide()
        self._search_results = results or []

        self.results_list.clear()
        if not results:
            item = QListWidgetItem("未找到结果")
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.results_list.addItem(item)
            return

        for r in results:
            text = f"[{r.source}] {r.title}"
            if r.developer:
                text += f"\n开发商: {r.developer}"
            if r.release_date:
                text += f" | {r.release_date}"

            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, r)
            self.results_list.addItem(item)

    def _apply_selected_source(self, dialog):
        """Apply the selected metadata to the game."""
        current_item = self.results_list.currentItem()
        if not current_item:
            QMessageBox.warning(dialog, "提示", "请先选择一个结果")
            return

        meta = current_item.data(Qt.ItemDataRole.UserRole)
        if not meta:
            return

        # Store dialog and meta for later use
        self._pending_dialog = dialog
        self._pending_meta = meta

        # Fetch details to get characters
        if meta.source and meta.source_id:
            self.search_progress.show()
            self._details_worker = MetadataWorker(self.game_manager.metadata_manager)
            self._details_worker.details_finished.connect(self._on_details_for_apply)
            self._details_worker.get_details(meta.source, meta.source_id)
        else:
            # No details to fetch, apply directly
            self._apply_metadata_to_game(meta)
            dialog.accept()
            QMessageBox.information(self, "成功", "元数据已更新！")

    def _on_details_for_apply(self, detailed_meta):
        """Handle details fetch for applying metadata."""
        self.search_progress.hide()

        if detailed_meta:
            self._apply_metadata_to_game(detailed_meta)
        else:
            # Fall back to search result
            self._apply_metadata_to_game(self._pending_meta)

        if hasattr(self, '_pending_dialog') and self._pending_dialog:
            self._pending_dialog.accept()
        QMessageBox.information(self, "成功", "元数据已更新！")

    def _apply_metadata_to_game(self, meta):
        """Apply metadata to current game."""
        apply_metadata_to_record(self.current_game, meta, overwrite=True)

        # Download cover if available
        if meta.cover_url:
            cache_dir = os.path.join(DATA_DIR, 'covers')
            os.makedirs(cache_dir, exist_ok=True)
            filename = f"manual_{uuid.uuid4().hex}.jpg"
            save_path = os.path.join(cache_dir, filename)

            self._cover_worker = ImageDownloaderWorker(meta.cover_url, save_path)
            self._cover_worker.finished.connect(self._on_new_cover_downloaded)
            self._cover_worker.start()

        # Update UI
        self.set_game(self.current_game)
        self.game_manager.save_games()


    def _on_new_cover_downloaded(self, url, local_path):
        """Handle cover download completion."""
        if local_path and os.path.exists(local_path):
            self.current_game.icon_path = local_path
            self.game_manager.save_games()


class FlowLayout(QLayout):
    """A standard FlowLayout implementation for PyQt6."""
    def __init__(self, parent=None, margin=0, h_spacing=10, v_spacing=10):
        super().__init__(parent)
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self._items = []
        self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self):
        item = self.takeAt(0)
        while item:
            item = self.takeAt(0)

    def addItem(self, item):
        self._items.append(item)

    def horizontalSpacing(self):
        return self._h_spacing

    def verticalSpacing(self):
        return self._v_spacing

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        size += QSize(2 * self.contentsMargins().top(), 2 * self.contentsMargins().top())
        return size

    def _do_layout(self, rect, test_only):
        left, top, right, bottom = self.getContentsMargins()
        effective_rect = rect.adjusted(+left, +top, -right, -bottom)
        x = effective_rect.x()
        y = effective_rect.y()
        line_height = 0

        for item in self._items:
            wid = item.widget()
            space_x = self.horizontalSpacing()
            space_y = self.verticalSpacing()

            next_x = x + item.sizeHint().width() + space_x
            if next_x - space_x > effective_rect.right() and line_height > 0:
                x = effective_rect.x()
                y = y + line_height + space_y
                next_x = x + item.sizeHint().width() + space_x
                line_height = 0

            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), item.sizeHint()))

            x = next_x
            line_height = max(line_height, item.sizeHint().height())

        return y + line_height - rect.y() + bottom

class GameCard(QFrame):
    clicked = pyqtSignal(object)
    delete_requested = pyqtSignal(str) # New signal for delete request
    card_clicked = pyqtSignal(object, object) # Custom signal for card click with modifiers (use object for Qt.KeyboardModifiers)
    double_clicked = pyqtSignal(object) # For double click to details
    favorite_toggled = pyqtSignal(str, bool) # game_id, is_favorite
    tags_changed = pyqtSignal(str) # game_id

    def __init__(self, game, game_manager=None):
        super().__init__()
        self.game = game
        self.game_manager = game_manager
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(160, 240) # Standard DVD cover ratio approximation
        self.setObjectName("GameCard") # For QSS ID selector if needed

        # Different styling for archive games
        if game.is_archive:
            self.setStyleSheet("""
                GameCard {
                    background-color: #fff8e1;
                    border-radius: 12px;
                    border: 1px solid #ffe082;
                }
                GameCard:hover {
                    border: 2px solid #ffa000;
                    background-color: #fff8e1;
                }
            """)
        else:
            self.setStyleSheet("""
                GameCard {
                    background-color: white;
                    border-radius: 12px;
                    border: 1px solid #e5e5e5;
                }
                GameCard:hover {
                    border: 2px solid #0078d7;
                    background-color: #ffffff;
                }
            """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Cover Image Placeholder
        self.image_label = QLabel()
        self.image_label.setFixedSize(138, 180) # Adjusted for new card size
        self.image_label.setStyleSheet("background-color: #f0f0f0; border-radius: 8px; color: #aaa;")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Make label transparent for mouse events so clicks pass through to GameCard
        self.image_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        # Try to load icon if available
        if game.icon_path and os.path.exists(game.icon_path):
             pixmap = QPixmap(game.icon_path)
             if not pixmap.isNull():
                 self.image_label.setPixmap(pixmap.scaled(self.image_label.size(),
                                                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                        Qt.TransformationMode.SmoothTransformation))
        else:
             self.image_label.setText("No Image")

        # Favorite indicator (star overlay) - top left
        self.favorite_indicator = QLabel("⭐", self.image_label)
        self.favorite_indicator.setStyleSheet("""
            QLabel {
                background-color: rgba(255, 215, 0, 0.9);
                color: white;
                font-size: 14px;
                padding: 2px 5px;
                border-radius: 4px;
            }
        """)
        self.favorite_indicator.move(5, 5)
        self.favorite_indicator.setVisible(game.is_favorite)

        # Archive indicator (zip icon overlay) - top right
        self.archive_indicator = QLabel("📦", self.image_label)
        self.archive_indicator.setStyleSheet("""
            QLabel {
                background-color: rgba(255, 152, 0, 0.95);
                color: white;
                font-size: 14px;
                padding: 2px 6px;
                border-radius: 4px;
            }
        """)
        self.archive_indicator.adjustSize()
        self.archive_indicator.move(self.image_label.width() - self.archive_indicator.width() - 5, 5)
        self.archive_indicator.setVisible(game.is_archive)

        # Title
        self.title_label = QLabel(game.title)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setWordWrap(True)
        self.title_label.setStyleSheet("font-weight: 600; color: #333; font-size: 13px; border: none; background: transparent;")
        # Limit title height/lines
        self.title_label.setFixedHeight(32)
        # Make label transparent for mouse events so clicks pass through to GameCard
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        layout.addWidget(self.image_label)
        layout.addWidget(self.title_label)

        # Context Menu for GameCard
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_context_menu)

    def update_favorite_indicator(self):
        self.favorite_indicator.setVisible(self.game.is_favorite)

    def refresh_from_game(self):
        """Refresh card UI when underlying game data changes."""
        self.title_label.setText(self.game.title)
        self.update_favorite_indicator()
        self.archive_indicator.setVisible(self.game.is_archive)

        if self.game.icon_path and os.path.exists(self.game.icon_path):
            pixmap = QPixmap(self.game.icon_path)
            if not pixmap.isNull():
                self.image_label.setPixmap(
                    pixmap.scaled(
                        self.image_label.size(),
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                self.image_label.setText("")
                return
        self.image_label.setPixmap(QPixmap())
        self.image_label.setText("No Image")

    def enterEvent(self, event):
        # Programmatic shadow enhancement on hover
        pass

    def leaveEvent(self, event):
        pass

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.game)
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            # Emit custom signal with modifiers
            self.card_clicked.emit(self.game, event.modifiers())
        super().mousePressEvent(event)

    def set_selected(self, selected):
        if selected:
            self.setStyleSheet("""
                GameCard {
                    background-color: #e3f2fd;
                    border-radius: 12px;
                    border: 3px solid #0078d7;
                }
            """)
        else:
            # Restore appropriate styling based on archive status
            if self.game.is_archive:
                self.setStyleSheet("""
                    GameCard {
                        background-color: #fff8e1;
                        border-radius: 12px;
                        border: 1px solid #ffe082;
                    }
                    GameCard:hover {
                        border: 2px solid #ffa000;
                        background-color: #fff8e1;
                    }
                """)
            else:
                self.setStyleSheet("""
                    GameCard {
                        background-color: white;
                        border-radius: 12px;
                        border: 1px solid #e5e5e5;
                    }
                    GameCard:hover {
                        border: 2px solid #0078d7;
                        background-color: #ffffff;
                    }
                """)

    def show_context_menu(self, pos):
        menu = QMenu(self)
        menu.setStyleSheet("""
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
            QMenu::separator {
                height: 1px;
                background: #e0e0e0;
                margin: 5px 10px;
            }
        """)

        # 1. Launch Game or Extract Archive
        if self.game.is_archive:
            action_launch = QAction("📦 解压并安装", self)
            action_launch.triggered.connect(self.request_unpack)
        else:
            action_launch = QAction("直接启动", self)
            action_launch.triggered.connect(self.launch_game)
        menu.addAction(action_launch)

        # 2. Open Folder
        action_folder = QAction("打开所在文件夹", self)
        action_folder.triggered.connect(self.open_folder)
        menu.addAction(action_folder)

        menu.addSeparator()

        # 3. Toggle Favorite
        if self.game.is_favorite:
            action_favorite = QAction("★ 取消收藏", self)
        else:
            action_favorite = QAction("☆ 添加到收藏夹", self)
        action_favorite.triggered.connect(self.toggle_favorite)
        menu.addAction(action_favorite)

        # 4. Manage Tags submenu
        tags_menu = QMenu("🏷 管理分类", self)
        tags_menu.setStyleSheet("""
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
            QMenu::separator {
                height: 1px;
                background: #e0e0e0;
                margin: 5px 10px;
            }
        """)

        # Add new tag option
        action_add_tag = QAction("添加新分类...", self)
        action_add_tag.triggered.connect(self.add_new_tag)
        tags_menu.addAction(action_add_tag)

        # Show existing tags with checkmarks
        if self.game_manager:
            all_tags = self.game_manager.get_all_tags()
            if all_tags:
                tags_menu.addSeparator()
                for tag in sorted(all_tags):
                    action_tag = QAction(tag, self)
                    action_tag.setCheckable(True)
                    action_tag.setChecked(tag in self.game.tags)
                    action_tag.triggered.connect(lambda checked, t=tag: self.toggle_tag(t, checked))
                    tags_menu.addAction(action_tag)

        menu.addMenu(tags_menu)

        menu.addSeparator()

        # 5. Edit Game Info
        action_edit = QAction("编辑游戏信息", self)
        action_edit.triggered.connect(self.edit_game_info)
        menu.addAction(action_edit)

        # 6. Delete Game
        action_delete = QAction("删除游戏", self)
        action_delete.triggered.connect(self.delete_game)
        menu.addAction(action_delete)

        menu.exec(self.mapToGlobal(pos))

    def open_folder(self):
        if self.game.working_dir and os.path.exists(self.game.working_dir):
            if not ShellGateway.open_folder(self.game.working_dir):
                QApplication.clipboard().setText(self.game.working_dir)

    def launch_game(self):
        # Directly launch the game without any checks
        try:
            subprocess.Popen([self.game.exe_path], cwd=self.game.working_dir)
        except Exception as e:
            QMessageBox.critical(self, "启动失败", f"无法启动游戏: {e}")

    def request_unpack(self):
        """Request to unpack an archive game - triggers double click to go to details page."""
        # Emit double click signal to navigate to details page where unpack can be handled
        self.double_clicked.emit(self.game)

    def toggle_favorite(self):
        self.game.is_favorite = not self.game.is_favorite
        self.update_favorite_indicator()
        self.favorite_toggled.emit(self.game.id, self.game.is_favorite)

    def add_new_tag(self):
        from PyQt6.QtWidgets import QInputDialog
        tag, ok = QInputDialog.getText(self, "添加分类", "请输入新分类名称:")
        if ok and tag.strip():
            tag = tag.strip()
            if tag not in self.game.tags:
                self.game.tags.append(tag)
                self.tags_changed.emit(self.game.id)

    def toggle_tag(self, tag, checked):
        if checked and tag not in self.game.tags:
            self.game.tags.append(tag)
        elif not checked and tag in self.game.tags:
            self.game.tags.remove(tag)
        self.tags_changed.emit(self.game.id)

    def edit_game_info(self):
        # Open game settings dialog
        dialog = GameSettingsDialog(self.game, self.game_manager)
        dialog.exec()

    def delete_game(self):
        # Confirm and delete the game
        reply = QMessageBox.question(self, "确认删除", "确定要删除该游戏吗？", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            # Emit delete request signal to parent widget
            # Since GameCard is inside scroll area -> flow layout, getting to GameManager is tricky directly safely
            # We can emit custom signal 'delete_requested' which we haven't defined yet on class GameCard.
            # But wait, I added the slot implementation but not the signal definition in previous turn?
            # I need to check GameCard definition again.
            self.delete_requested.emit(self.game.id)

class GameLibraryWidget(QWidget):
    game_started = pyqtSignal()
    game_finished = pyqtSignal(str)
    def __init__(self, main_window=None):
        super().__init__()
        self.main_window = main_window
        self.game_manager = GameManager()
        self.setAcceptDrops(True)
        # Track selected game IDs
        self.selected_game_ids = set()
        self.last_selected_id = None # For Shift selection range
        self._game_card_cache = {}
        self._category_item_cache = {}
        self._category_separator_key = ('_separator', None)
        # Current filter
        self.current_filter = ('all', None)  # (filter_type, filter_value)

        # Connect auto scheduler updates
        if self.game_manager.auto_scheduler:
            self.game_manager.auto_scheduler.game_updated.connect(self.on_game_updated)
            self.game_manager.auto_scheduler.status_changed.connect(self._show_task_status)

        # Setup UI (moved from showEvent to avoid re-initialization)
        self._setup_main_ui()

    def _setup_main_ui(self):
        """Initialize main UI components - called once from __init__."""
        # Main Layout
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)

        self.stacked_widget = QStackedWidget()

        # Page 1: Library (Grid + Property Panel)
        self.library_page = QWidget()
        self.setup_library_ui()

        # Page 2: Details (Full Page)
        self.details_page = GameDetailsPage(self.game_manager, main_window=self.main_window)
        self.details_page.back_clicked.connect(self.show_library)

        self.stacked_widget.addWidget(self.library_page)
        self.stacked_widget.addWidget(self.details_page)

        self.main_layout.addWidget(self.stacked_widget)

    def hideEvent(self, event):
        """隐藏时暂停后台元数据获取"""
        super().hideEvent(event)
        if hasattr(self, 'game_manager') and self.game_manager.auto_scheduler:
            # 暂停处理（不清空队列，只是暂停）
            self.game_manager.auto_scheduler.pause()

    def showEvent(self, event):
        """显示时恢复后台元数据获取并刷新界面"""
        super().showEvent(event)
        if hasattr(self, 'game_manager') and self.game_manager.auto_scheduler:
            self.game_manager.auto_scheduler.resume()

        # Ensure the stacked widget shows the correct page after window restore
        # This fixes the back button issue after minimize/restore
        if hasattr(self, 'stacked_widget'):
            current_widget = self.stacked_widget.currentWidget()
            if current_widget:
                current_widget.update()
                current_widget.repaint()

    def can_close(self):
        runner = getattr(self.details_page, "runner_thread", None)
        if runner and runner.isRunning():
            answer = QMessageBox.question(
                self,
                "游戏仍在运行",
                "关闭游戏库会停止本次游玩时长跟踪，但不会强制结束游戏。是否继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
            runner.stop()
            if runner.isRunning():
                return False
        self._shutdown_background_tasks()
        return not any(
            getattr(self, name, None) is not None
            and getattr(self, name).isRunning()
            for name in ("scan_thread", "steam_scan_thread", "account_sync_thread")
        ) and not any(
            worker.isRunning()
            for worker in list(getattr(self, "_steam_downloaders", []))
            if worker is not None
        )

    def _shutdown_background_tasks(self):
        scheduler = getattr(self.game_manager, "auto_scheduler", None)
        if scheduler:
            scheduler.stop()
        for name in ("scan_thread", "steam_scan_thread"):
            worker = getattr(self, name, None)
            if worker and worker.isRunning():
                cancel = getattr(worker, "cancel", None)
                if callable(cancel):
                    cancel()
                worker.requestInterruption()
                worker.quit()
        account_worker = getattr(self, "account_sync_thread", None)
        if account_worker and account_worker.isRunning():
            account_worker.requestInterruption()
            account_worker.quit()
        for worker in list(getattr(self, "_steam_downloaders", [])):
            if worker.isRunning():
                worker.cancel()
                worker.requestInterruption()
                worker.quit()
        self._steam_download_queue = []

    def closeEvent(self, event):
        if self.can_close():
            event.accept()
        else:
            event.ignore()

    def keyPressEvent(self, event):
        # Handle shortcuts when Library Page is active
        if self.stacked_widget.currentWidget() == self.library_page:
            if event.key() == Qt.Key.Key_Delete:
                self.delete_selected_games()
            elif event.modifiers() & Qt.KeyboardModifier.ControlModifier and event.key() == Qt.Key.Key_A:
                self.select_all_games()

        super().keyPressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        splitter = getattr(self, "library_splitter", None)
        if splitter is None:
            return
        compact = self.width() < 900
        was_compact = getattr(self, "_compact_library_layout", False)
        if compact and not was_compact:
            self._wide_splitter_sizes = splitter.sizes()
            center_width = max(320, self.width() - 170)
            splitter.setSizes([160, center_width, 0])
            self._compact_library_layout = True
        elif not compact and was_compact and self.width() >= 1000:
            saved = getattr(self, "_wide_splitter_sizes", [180, 760, 300])
            splitter.setSizes(saved)
            self._compact_library_layout = False

    def on_game_updated(self, game_id):
        # Refresh logic
        if self.stacked_widget.currentWidget() == self.library_page:
             # Just update the specific card if existing, else refresh
             # For simplicity, full refresh or find child
             self.refresh_game_list(maintain_selection=True)
        elif self.stacked_widget.currentWidget() == self.details_page:
            if self.details_page.game and self.details_page.game.id == game_id:
                self.details_page.set_game(self.details_page.game)

    def setup_library_ui(self):
        # Master Layout for Library Page
        master_layout = QHBoxLayout(self.library_page)
        master_layout.setContentsMargins(0,0,0,0)
        master_layout.setSpacing(0)
        self.library_splitter = QSplitter(Qt.Orientation.Horizontal, self.library_page)
        self.library_splitter.setChildrenCollapsible(True)

        # Left Side: Category Navigation + Buttons
        left_sidebar = QWidget()
        left_sidebar.setMinimumWidth(150)
        left_sidebar.setMaximumWidth(260)
        left_sidebar.setStyleSheet("""
            QWidget {
                background-color: #f5f5f5;
                border-right: 1px solid #ddd;
            }
        """)
        sidebar_layout = QVBoxLayout(left_sidebar)
        sidebar_layout.setContentsMargins(10, 10, 10, 10)
        sidebar_layout.setSpacing(10)

        # Action buttons at top
        self.btn_add_game = QPushButton("添加游戏")
        self.btn_add_game.setStyleSheet("""
            QPushButton { background-color: #0078d7; color: white; border-radius: 4px; padding: 8px; font-weight: bold; }
            QPushButton:hover { background-color: #1084e3; }
        """)
        self.btn_add_game.clicked.connect(self.on_add_game_clicked)
        sidebar_layout.addWidget(self.btn_add_game)

        self.btn_import_games = QPushButton("导入库")
        self.btn_import_games.setStyleSheet("""
            QPushButton { background-color: #28a745; color: white; border-radius: 4px; padding: 8px; font-weight: bold; }
            QPushButton:hover { background-color: #34ce57; }
        """)
        self.btn_import_games.clicked.connect(self.on_import_games_clicked)
        sidebar_layout.addWidget(self.btn_import_games)

        # Steam 扫描按钮
        self.btn_steam_scan = QPushButton("🎮 Steam 导入")
        self.btn_steam_scan.setStyleSheet("""
            QPushButton { background-color: #1b2838; color: #c7d5e0; border-radius: 4px; padding: 8px; font-weight: bold; }
            QPushButton:hover { background-color: #2a475e; }
        """)
        self.btn_steam_scan.clicked.connect(self.on_steam_scan_clicked)
        sidebar_layout.addWidget(self.btn_steam_scan)

        sidebar_layout.addSpacing(15)

        # Category Navigation
        cat_label = QLabel("分类")
        cat_label.setStyleSheet("font-weight: bold; color: #333; font-size: 13px; background: transparent; border: none;")
        sidebar_layout.addWidget(cat_label)

        self.category_list = QListWidget()
        self.category_list.setStyleSheet("""
            QListWidget {
                background-color: transparent;
                border: none;
                outline: none;
            }
            QListWidget::item {
                padding: 8px 12px;
                border-radius: 4px;
                margin: 2px 0;
            }
            QListWidget::item:selected {
                background-color: #0078d7;
                color: white;
            }
            QListWidget::item:hover:!selected {
                background-color: #e5e5e5;
            }
        """)
        self.category_list.currentItemChanged.connect(self.on_category_changed)
        sidebar_layout.addWidget(self.category_list)

        # Settings button at bottom
        sidebar_layout.addStretch()

        # Annual Report button
        self.btn_annual_report = QPushButton("📊 年度报告")
        self.btn_annual_report.setStyleSheet("""
            QPushButton {
                padding: 8px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #667eea, stop:1 #764ba2);
                color: white;
                border: none;
                border-radius: 4px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #5a6fd6, stop:1 #6a4190);
            }
        """)
        self.btn_annual_report.clicked.connect(self.on_annual_report_clicked)
        sidebar_layout.addWidget(self.btn_annual_report)

        sidebar_layout.addSpacing(5)

        # Batch update button
        self.btn_batch_update = QPushButton("🔄 批量更新元数据")
        self.btn_batch_update.setStyleSheet("""
            QPushButton {
                padding: 8px;
                background: white;
                border: 1px solid #ccc;
                border-radius: 4px;
            }
            QPushButton:hover {
                background: #f0f0f0;
            }
            QPushButton:disabled {
                color: #aaa;
                background: #f5f5f5;
            }
        """)
        self.btn_batch_update.setEnabled(False)
        self.btn_batch_update.clicked.connect(self.on_batch_update_clicked)
        sidebar_layout.addWidget(self.btn_batch_update)

        self.task_status_label = QLabel("")
        self.task_status_label.setWordWrap(True)
        self.task_status_label.setStyleSheet(
            "color:#666; font-size:11px; background:transparent; border:none;"
        )
        sidebar_layout.addWidget(self.task_status_label)

        self.library_splitter.addWidget(left_sidebar)

        # Center: Game Grid
        center_container = QWidget()
        center_container.setMinimumWidth(320)
        center_layout = QVBoxLayout(center_container)
        center_layout.setContentsMargins(10, 10, 10, 10)
        center_layout.setSpacing(8)

        # Metadata access mode. Keep the controls on one compact row and the
        # explanatory status on its own row so narrow windows remain readable.
        self.metadata_mode_bar = QFrame()
        self.metadata_mode_bar.setObjectName("metadataModeBar")
        self.metadata_mode_bar.setStyleSheet("""
            QFrame#metadataModeBar {
                background-color: #f7f9fc;
                border: 1px solid #d8dee9;
                border-radius: 6px;
            }
        """)
        metadata_bar_layout = QVBoxLayout(self.metadata_mode_bar)
        metadata_bar_layout.setContentsMargins(8, 6, 8, 6)
        metadata_bar_layout.setSpacing(4)

        metadata_controls = QHBoxLayout()
        metadata_controls.setSpacing(8)
        metadata_title = QLabel("元数据")
        metadata_title.setStyleSheet(
            "font-weight:600; color:#344054; background:transparent;"
            "border:none;"
        )
        metadata_controls.addWidget(metadata_title)

        self.btn_metadata_mode = QPushButton()
        self.btn_metadata_mode.setCheckable(True)
        self.btn_metadata_mode.setMinimumWidth(92)
        self.btn_metadata_mode.setChecked(
            bool(self.game_manager.metadata_offline)
        )
        metadata_controls.addWidget(self.btn_metadata_mode)

        self.combo_offline_source = QComboBox()
        self.combo_offline_source.setMinimumWidth(125)
        self.combo_offline_source.setMaximumWidth(170)
        for label, source in self.game_manager.OFFLINE_METADATA_SOURCES:
            self.combo_offline_source.addItem(label, source)
        source_index = self.combo_offline_source.findData(
            self.game_manager.metadata_offline_source
        )
        self.combo_offline_source.setCurrentIndex(max(0, source_index))
        metadata_controls.addWidget(self.combo_offline_source)
        metadata_controls.addStretch()
        metadata_bar_layout.addLayout(metadata_controls)

        self.metadata_mode_status_label = QLabel()
        self.metadata_mode_status_label.setWordWrap(True)
        self.metadata_mode_status_label.setStyleSheet(
            "color:#667085; font-size:11px; background:transparent;"
            "border:none;"
        )
        metadata_bar_layout.addWidget(self.metadata_mode_status_label)
        center_layout.addWidget(self.metadata_mode_bar)

        self.btn_metadata_mode.toggled.connect(
            self._on_metadata_mode_toggled
        )
        self.combo_offline_source.currentIndexChanged.connect(
            self._on_offline_source_changed
        )
        self._refresh_metadata_mode_ui()

        # Game List Area
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setStyleSheet("QScrollArea { background-color: transparent; }")

        self.scroll_content = QWidget()
        # Ensure scroll content accepts clicks for clearing selection
        self.scroll_content.mousePressEvent = self.on_bg_clicked
        self.scroll_content.setStyleSheet("background-color: transparent;")

        self.flow_layout = FlowLayout(self.scroll_content, margin=10, h_spacing=15, v_spacing=15)

        self.scroll_area.setWidget(self.scroll_content)
        center_layout.addWidget(self.scroll_area)

        self.library_splitter.addWidget(center_container)

        # Right Side: Properties Panel
        self.properties_panel = GamePropertiesPanel(self.game_manager)
        # Hide initially? Or just disabled. It's disabled by default.
        self.library_splitter.addWidget(self.properties_panel)
        self.library_splitter.setStretchFactor(0, 0)
        self.library_splitter.setStretchFactor(1, 1)
        self.library_splitter.setStretchFactor(2, 0)
        self.library_splitter.setSizes([180, 760, 300])
        master_layout.addWidget(self.library_splitter)

        # Initial populate
        self.refresh_category_list()
        self.refresh_game_list()

    def _show_task_status(self, message):
        self.task_status_label.setText(str(message or ""))

    def _refresh_metadata_mode_ui(self):
        offline = bool(self.game_manager.metadata_offline)
        self.btn_metadata_mode.blockSignals(True)
        self.btn_metadata_mode.setChecked(offline)
        self.btn_metadata_mode.blockSignals(False)
        self.btn_metadata_mode.setText("📴 离线" if offline else "🌐 在线")
        self.btn_metadata_mode.setToolTip(
            "离线模式只读取 data/banguimi 与 data/YMGAL，不访问网络"
            if offline
            else "在线模式按游戏类型查询可用网络数据源和本地缓存"
        )
        background = "#475467" if offline else "#1570ef"
        hover_background = "#344054" if offline else "#175cd3"
        self.btn_metadata_mode.setStyleSheet(f"""
            QPushButton {{
                padding: 5px 10px;
                border-radius: 4px;
                background: {background};
                color: white;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background: {hover_background};
            }}
        """)
        self.combo_offline_source.setEnabled(offline)
        self.combo_offline_source.setToolTip(
            "选择要查询的本地离线数据库"
            if offline
            else "切换到离线模式后可选择本地数据库"
        )
        self.metadata_mode_status_label.setText(
            self.game_manager.metadata_mode_status_text()
        )

    def _on_metadata_mode_toggled(self, offline):
        source = self.combo_offline_source.currentData() or "全部"
        self.game_manager.set_metadata_mode(offline, source)
        self._refresh_metadata_mode_ui()

    def _on_offline_source_changed(self, _index):
        source = self.combo_offline_source.currentData() or "全部"
        self.game_manager.set_metadata_offline_source(source)
        self._refresh_metadata_mode_ui()

    def refresh_category_list(self):
        """Refresh the category navigation list."""
        self.category_list.blockSignals(True)
        self.category_list.setUpdatesEnabled(False)
        current_filter = self.current_filter

        desired_items = [
            (('all', None), "📁 所有游戏", True),
            (('favorites', None), "⭐ 收藏夹", True),
        ]

        steam_count = len([g for g in self.game_manager.games if g.steam_app_id])
        desired_items.append((
            ('steam', None),
            f"🎮 Steam ({steam_count})" if steam_count > 0 else "🎮 Steam",
            True
        ))

        archive_count = len([g for g in self.game_manager.games if g.is_archive])
        desired_items.append((
            ('archives', None),
            f"📦 待解压 ({archive_count})" if archive_count > 0 else "📦 待解压",
            True
        ))

        all_tags = sorted(self.game_manager.get_all_tags())
        if all_tags:
            desired_items.append((self._category_separator_key, "─────────", False))
            for tag in all_tags:
                desired_items.append((('tag', tag), f"🏷 {tag}", True))

        desired_keys = [key for key, _, _ in desired_items]

        for target_row, (key, text, enabled) in enumerate(desired_items):
            item = self._category_item_cache.get(key)
            if item is None:
                item = QListWidgetItem(text)
                self._category_item_cache[key] = item
            elif item.text() != text:
                item.setText(text)

            if enabled:
                item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled |
                    Qt.ItemFlag.ItemIsSelectable
                )
                item.setData(Qt.ItemDataRole.UserRole, key)
            else:
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                item.setData(Qt.ItemDataRole.UserRole, None)

            current_row = self.category_list.row(item)
            if current_row == -1:
                self.category_list.insertItem(target_row, item)
            elif current_row != target_row:
                moved = self.category_list.takeItem(current_row)
                self.category_list.insertItem(target_row, moved)

        stale_keys = set(self._category_item_cache.keys()) - set(desired_keys)
        for stale_key in stale_keys:
            stale_item = self._category_item_cache.pop(stale_key, None)
            if stale_item is None:
                continue
            stale_row = self.category_list.row(stale_item)
            if stale_row != -1:
                self.category_list.takeItem(stale_row)

        # Restore selection
        for i in range(self.category_list.count()):
            item = self.category_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == current_filter:
                self.category_list.setCurrentItem(item)
                break
        else:
            # Default to first item (All Games)
            if self.category_list.count() > 0:
                self.category_list.setCurrentRow(0)

        self.category_list.setUpdatesEnabled(True)
        self.category_list.blockSignals(False)

    def on_category_changed(self, current, previous):
        if not current:
            return
        filter_data = current.data(Qt.ItemDataRole.UserRole)
        if filter_data is None:
            # Separator clicked, ignore
            if previous:
                self.category_list.setCurrentItem(previous)
            return
        self.current_filter = filter_data
        self.refresh_game_list()

    def on_bg_clicked(self, event):
        # Clear selection ONLY if clicking on empty space (not on a GameCard)
        # Check if click is on a child widget (GameCard)
        click_pos = event.pos()
        child = self.scroll_content.childAt(click_pos)
        if child is None:
            # Clicked on empty space, clear selection
            self.clear_selection()
        # 调用原始事件处理以确保事件正确传递
        QWidget.mousePressEvent(self.scroll_content, event)

    def show_game_details_page(self, game):
        # Triggered by Double Click
        self.details_page.set_game(game)
        self.stacked_widget.setCurrentWidget(self.details_page)

    def on_card_clicked(self, game, modifiers):
        # Handle selection logic
        game_id = game.id

        # Check for Ctrl modifier (toggle selection)
        ctrl_pressed = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        # Check for Shift modifier (range selection)
        shift_pressed = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)

        if ctrl_pressed:
            # Toggle Selection
            if game_id in self.selected_game_ids:
                self.selected_game_ids.remove(game_id)
                if self.last_selected_id == game_id:
                    self.last_selected_id = None
            else:
                self.selected_game_ids.add(game_id)
                self.last_selected_id = game_id

        elif shift_pressed:
            # Range Selection
            if self.last_selected_id and self.last_selected_id != game_id:
                # Find indices
                try:
                    all_ids = [g.id for g in self.game_manager.games]
                    start = all_ids.index(self.last_selected_id)
                    end = all_ids.index(game_id)
                    low, high = min(start, end), max(start, end)

                    for i in range(low, high + 1):
                        self.selected_game_ids.add(all_ids[i])
                except ValueError:
                    # Fallback
                    self.selected_game_ids.add(game_id)
            else:
                 self.selected_game_ids.add(game_id)

            self.last_selected_id = game_id

        else:
            # Single Selection
            self.selected_game_ids.clear()
            self.selected_game_ids.add(game_id)
            self.last_selected_id = game_id

        self.update_selection_ui()

    def update_selection_ui(self):
        # 1. Update visual state of cards
        for i in range(self.flow_layout.count()):
            item = self.flow_layout.itemAt(i)
            if item and item.widget():
                card = item.widget()
                is_selected = card.game.id in self.selected_game_ids
                card.set_selected(is_selected)

        # 2. Update Property Panel
        if len(self.selected_game_ids) == 1:
            # Find the game object
            gid = list(self.selected_game_ids)[0]
            game = next((g for g in self.game_manager.games if g.id == gid), None)
            self.properties_panel.set_game(game)
        else:
            # If multiple or none, disable panel or show "Multiple items selected"
            self.properties_panel.set_game(None)

        # 3. Update batch update button state
        if hasattr(self, 'btn_batch_update'):
            self.btn_batch_update.setEnabled(len(self.selected_game_ids) > 0)

    def select_all_games(self):
        self.selected_game_ids = {g.id for g in self.game_manager.games}
        self.update_selection_ui()

    def clear_selection(self):
        self.selected_game_ids.clear()
        self.last_selected_id = None
        self.update_selection_ui()

    def show_library(self):
        self.stacked_widget.setCurrentWidget(self.library_page)
        # Delay refresh to ensure scroll_area has correct geometry after page switch
        QTimer.singleShot(0, lambda: self._delayed_refresh_library())

    def _delayed_refresh_library(self):
        """Refresh library with proper layout after page switch."""
        self.refresh_game_list(maintain_selection=True)
        # Force geometry update for FlowLayout
        self.scroll_content.updateGeometry()
        self.flow_layout.invalidate()
        self.scroll_area.widget().adjustSize()

    def _create_game_card(self, game):
        game_card = GameCard(game, self.game_manager)
        game_card.card_clicked.connect(self.on_card_clicked)
        game_card.double_clicked.connect(self.show_game_details_page)
        game_card.delete_requested.connect(self.handle_game_deletion)
        game_card.favorite_toggled.connect(self.on_favorite_toggled)
        game_card.tags_changed.connect(self.on_tags_changed)
        return game_card

    def refresh_game_list(self, maintain_selection=False):
        if not maintain_selection:
            self.clear_selection()
        self.scroll_content.setUpdatesEnabled(False)

        # Get filtered games
        filter_type, filter_value = self.current_filter
        games = self.game_manager.get_games_by_filter(filter_type, filter_value)

        # Sort Games (Stable sort by Title)
        games_sorted = sorted(games, key=lambda x: x.title)
        target_game_map = {g.id: g for g in games_sorted}
        target_ids = [g.id for g in games_sorted]
        target_id_set = set(target_ids)

        # Remove cards no longer needed.
        for game_id in list(self._game_card_cache.keys()):
            if game_id in target_id_set:
                continue
            card = self._game_card_cache.pop(game_id)
            card.setParent(None)
            card.deleteLater()
            self.selected_game_ids.discard(game_id)

        # Detach all current flow items (do not delete reused widgets).
        while self.flow_layout.count():
            self.flow_layout.takeAt(0)

        # Populate incrementally: reuse existing cards and only create for new IDs.
        for game_id in target_ids:
            game = target_game_map[game_id]
            game_card = self._game_card_cache.get(game_id)
            if game_card is None:
                game_card = self._create_game_card(game)
                self._game_card_cache[game_id] = game_card
            else:
                game_card.game = game
                game_card.refresh_from_game()

            game_card.set_selected(game_id in self.selected_game_ids)
            self.flow_layout.addWidget(game_card)

        self.scroll_content.adjustSize()
        self.scroll_content.update()
        self.scroll_content.setUpdatesEnabled(True)
        self.update_selection_ui()

    def on_favorite_toggled(self, game_id, is_favorite):
        """Handle favorite toggle from GameCard."""
        self.game_manager.save_games()
        # Refresh category list to update counts (if showing favorites, might need to refresh grid too)
        self.refresh_category_list()
        if self.current_filter[0] == 'favorites' and not is_favorite:
            # Game was unfavorited while viewing favorites, refresh to remove it
            self.refresh_game_list(maintain_selection=True)

    def on_tags_changed(self, game_id):
        """Handle tag changes from GameCard."""
        self.game_manager.save_games()
        # Refresh category list to show new tags
        self.refresh_category_list()
        # If filtering by a tag, might need to refresh
        if self.current_filter[0] == 'tag':
            self.refresh_game_list(maintain_selection=True)

    def delete_selected_games(self):
        if not self.selected_game_ids:
            return

        count = len(self.selected_game_ids)
        reply = QMessageBox.question(
            self,
            "确认删除",
            f"确定要删除选中的 {count} 个游戏吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )

        if reply == QMessageBox.StandardButton.Yes:
            self.game_manager.delete_games(list(self.selected_game_ids))
            self.selected_game_ids.clear()
            self.refresh_game_list()

    def handle_game_deletion(self, game_id):
        # This comes from a single card context menu.
        # Check if this card is part of selection.
        # If user right clicks a selected card and clicks delete, we should delete ALL selected.
        if game_id in self.selected_game_ids and len(self.selected_game_ids) > 1:
            self.delete_selected_games()
        else:
            # Just delete this one
             reply = QMessageBox.question(self, "确认删除", "确定要删除该游戏吗？", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
             if reply == QMessageBox.StandardButton.Yes:
                self.game_manager.delete_games([game_id])
                self.selected_game_ids.discard(game_id)
                self.refresh_game_list()

    def on_annual_report_clicked(self):
        """Show the annual gaming report dialog."""
        dialog = AnnualReportDialog(self.game_manager.games, self)
        dialog.exec()

    def on_batch_update_clicked(self):
        """Handle batch metadata update for selected games."""
        if not self.selected_game_ids:
            return

        count = len(self.selected_game_ids)
        reply = QMessageBox.question(
            self,
            "批量更新元数据",
            f"确定要为选中的 {count} 个游戏批量更新元数据吗？\n\n这将在后台依次获取每个游戏的元数据信息。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )

        if reply != QMessageBox.StandardButton.Yes:
            return

        # Queue all selected games for metadata update
        queued_count = 0
        for game_id in self.selected_game_ids:
            game = next((g for g in self.game_manager.games if g.id == game_id), None)
            if game and self.game_manager.auto_scheduler:
                self.game_manager.auto_scheduler.queue_game(game)
                queued_count += 1

        QMessageBox.information(
            self,
            "批量更新已提交",
            f"已将 {queued_count} 个游戏加入元数据获取队列。\n\n更新将在后台陆续完成，完成后游戏卡片会自动刷新。"
        )

    def on_add_game_clicked(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择游戏可执行文件",
            "",
            "Executables (*.exe *.bat);;All Files (*)"
        )
        if file_path:
            # --- 新增逻辑：使用GameImportDialog提供交互式添加 ---
            # 1. 创建一个 PendingGame 对象
            parent_dir = os.path.dirname(file_path)
            title = os.path.basename(parent_dir)
            if not title: # 如果父目录是根目录，则使用文件名
                title = os.path.splitext(os.path.basename(file_path))[0]

            pending_game = PendingGame(
                title=title,
                exe_path=file_path,
                working_dir=parent_dir
            )

            # 2. 使用 GameImportDialog 进行交互式确认和元数据搜索
            dialog = GameImportDialog(self.game_manager, [pending_game], self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                selected_games = dialog.get_selected_games()
                count = 0
                # 虽然只有一个，但保持和批量导入逻辑一致
                for pg in selected_games:
                    if self.game_manager.add_game_from_pending(pg):
                        count += 1

                if count > 0:
                    self.refresh_game_list()
                    QMessageBox.information(self, "添加成功", f"成功添加游戏: {selected_games[0].title}")


    def on_import_games_clicked(self):
        folder_path = QFileDialog.getExistingDirectory(self, "选择游戏库文件夹")
        if not folder_path:
            return

        default_recursive = self.game_manager.config.get("recursive_search", False)

        btn = QMessageBox.question(
            self,
            "扫描选项",
            "是否递归扫描子目录的子目录？\n(通常用于深层文件夹结构，扫描时间较长)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes if default_recursive else QMessageBox.StandardButton.No
        )
        recursive = (btn == QMessageBox.StandardButton.Yes)

        self.progress_dialog = QProgressDialog("正在准备扫描...", "取消", 0, 0, self)
        self.progress_dialog.setWindowTitle("扫描中")
        self.progress_dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress_dialog.setMinimumDuration(0)
        self.progress_dialog.setRange(0, 0)
        self.progress_dialog.show()

        self.scan_thread = ScanWorker(folder_path, recursive, self.game_manager)
        self.scan_thread.progress_signal.connect(self.update_scan_progress)
        self.scan_thread.finished_signal.connect(self.on_scan_finished)
        self.progress_dialog.canceled.connect(self.scan_thread.cancel)
        self.scan_thread.start()

    def update_scan_progress(self, message):
        self.progress_dialog.setLabelText(message)

    def on_scan_finished(self, found_games):
        self.progress_dialog.close()

        if not found_games:
            QMessageBox.information(self, "扫描结果", "未发现可导入的游戏。")
            return

        dialog = GameImportDialog(self.game_manager, found_games, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected_games = dialog.get_selected_games()
            count = 0
            for pg in selected_games:
                if self.game_manager.add_game_from_pending(pg):
                    count += 1

            self.refresh_game_list()
            if count > 0:
                QMessageBox.information(self, "导入完成", f"成功导入 {count} 个新游戏。")

    def on_steam_scan_clicked(self):
        """Open the two supported Steam import modes."""
        source_dialog = SteamSourceDialog(self.game_manager.config, self)
        if source_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if source_dialog.mode == "account":
            self._start_steam_account_sync()
        else:
            self._start_steam_local_scan()

    def _start_steam_local_scan(self):
        self._steam_import_mode = "local"
        steam_path = SteamHelper.find_steam_path()
        if not steam_path:
            QMessageBox.warning(
                self, "未找到 Steam",
                "未能自动检测到 Steam 安装路径。\n\n请确保 Steam 已正确安装。"
            )
            return

        # 显示进度对话框
        self.progress_dialog = QProgressDialog("正在扫描 Steam 游戏库...", "取消", 0, 0, self)
        self.progress_dialog.setWindowTitle("Steam 扫描")
        self.progress_dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress_dialog.setMinimumDuration(0)
        self.progress_dialog.show()

        self.steam_scan_thread = SteamScanWorker(steam_path, self)
        self.steam_scan_thread.progress_signal.connect(self.progress_dialog.setLabelText)
        self.steam_scan_thread.finished_signal.connect(self._on_steam_scan_finished)
        self.steam_scan_thread.error_signal.connect(self._on_steam_scan_error)
        self.progress_dialog.canceled.connect(self.steam_scan_thread.cancel)
        self.steam_scan_thread.start()

    def _start_steam_account_sync(self):
        self._steam_import_mode = "account"
        api_key = self.game_manager.config.get_secret("steam_api_key")
        steam_id = str(self.game_manager.config.get("steam_id", "") or "")
        self.progress_dialog = QProgressDialog(
            "正在通过 Steam 官方 Web API 同步账号游戏...",
            "取消",
            0,
            0,
            self,
        )
        self.progress_dialog.setWindowTitle("Steam 账号同步")
        self.progress_dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress_dialog.setMinimumDuration(0)
        self.account_sync_thread = SteamAccountSyncWorker(api_key, steam_id, self)
        self.account_sync_thread.finished_signal.connect(self._on_steam_scan_finished)
        self.account_sync_thread.error_signal.connect(self._on_steam_scan_error)
        self.progress_dialog.canceled.connect(self.account_sync_thread.requestInterruption)
        self.progress_dialog.show()
        self.account_sync_thread.start()

    def _on_steam_scan_error(self, message):
        self.progress_dialog.close()
        QMessageBox.warning(self, "Steam 扫描失败", message)

    def _on_steam_scan_finished(self, steam_games):
        self.progress_dialog.close()
        if self.progress_dialog.wasCanceled():
            return
        if not steam_games:
            message = (
                "Steam 没有返回可见的账号游戏。请确认 SteamID64 正确，"
                "并将“游戏详情”设为公开。"
                if getattr(self, "_steam_import_mode", "local") == "account"
                else "未发现已安装的 Steam 游戏。"
            )
            QMessageBox.information(self, "Steam 导入", message)
            return

        # 显示选择对话框
        dialog = SteamGameImportDialog(steam_games, self.game_manager, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected = dialog.get_selected_games()
            count = 0
            updated_count = 0
            for sg in selected:
                existing = next(
                    (
                        game for game in self.game_manager.games
                        if game.steam_app_id == sg["app_id"]
                        or (
                            game.working_dir
                            and sg.get("install_path")
                            and os.path.normpath(game.working_dir)
                            == os.path.normpath(sg["install_path"])
                        )
                    ),
                    None,
                )
                if existing:
                    if sg.get("account_sync"):
                        existing.steam_playtime_minutes = int(sg.get("playtime_minutes") or 0)
                        existing.steam_last_synced = (
                            datetime.datetime.now().astimezone().isoformat(timespec="seconds")
                        )
                        existing.source_refs["steam"] = str(sg["app_id"])
                        updated_count += 1
                    elif sg.get("install_path"):
                        existing.working_dir = os.path.normpath(sg["install_path"])
                        if not existing.exe_path:
                            existing.exe_path = self._find_steam_game_exe(sg["install_path"]) or ""
                        updated_count += 1
                    continue

                # 查找 exe 文件
                exe_path = self._find_steam_game_exe(sg['install_path'])

                # 添加游戏
                game = Game(
                    title=sg['name'],
                    exe_path=exe_path or "",
                    working_dir=sg['install_path'],
                    steam_app_id=sg['app_id'],
                    source="steam",
                    media_kind="game",
                    source_refs={"steam": sg["app_id"]},
                    executable_confirmed=True,
                    launch_mode="steam",
                    play_time=int(sg.get("playtime_minutes") or 0) * 60,
                    steam_playtime_minutes=int(sg.get("playtime_minutes") or 0),
                    steam_last_synced=datetime.datetime.now().astimezone().isoformat(timespec="seconds")
                    if sg.get("account_sync") else None,
                )
                self.game_manager.games.append(game)
                count += 1

                self._queue_steam_header_download(game.id, sg["app_id"])

            if count > 0 or updated_count > 0:
                self.game_manager.save_games()
                self.refresh_game_list()
                self.refresh_category_list()
                QMessageBox.information(
                    self,
                    "导入完成",
                    f"新增 {count} 个，更新 {updated_count} 个 Steam 游戏。",
                )
            else:
                QMessageBox.information(self, "导入结果", "未导入任何新游戏（可能已存在）。")

    def _find_steam_game_exe(self, install_path):
        """在 Steam 游戏目录中查找主 exe 文件"""
        return SteamLocalScanner.find_executable(install_path)

    def _queue_steam_header_download(self, game_id, app_id):
        if not hasattr(self, "_steam_download_queue"):
            self._steam_download_queue = []
        if not hasattr(self, "_steam_downloaders"):
            self._steam_downloaders = []
        self._steam_download_queue.append((game_id, app_id))
        self._start_queued_steam_downloads()

    def _start_queued_steam_downloads(self):
        header_dir = os.path.join(DATA_DIR, "steam_headers")
        while self._steam_download_queue and len(self._steam_downloaders) < 4:
            game_id, app_id = self._steam_download_queue.pop(0)
            downloader = SteamHeaderDownloader(game_id, app_id, header_dir)
            downloader.finished.connect(self._on_steam_game_header_downloaded)
            self._steam_downloaders.append(downloader)
            downloader.start()

    def _on_steam_game_header_downloaded(self, game_id, local_path):
        """Steam 游戏 header 下载完成"""
        if local_path:
            game = next((g for g in self.game_manager.games if g.id == game_id), None)
            if game:
                game.steam_header_path = local_path
                self.game_manager.save_games_debounced(800)
        worker = self.sender()
        if hasattr(self, "_steam_downloaders") and worker in self._steam_downloaders:
            self._steam_downloaders.remove(worker)
        if isinstance(worker, QThread):
            worker.deleteLater()
        self._start_queued_steam_downloads()

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent):
        pending_games_to_import = []

        for url in event.mimeData().urls():
            file_path = url.toLocalFile()
            if os.path.exists(file_path):
                if os.path.isfile(file_path):
                    if file_path.lower().endswith(('.exe', '.bat')):
                        filename = os.path.basename(file_path)
                        title = os.path.splitext(filename)[0]
                        working_dir = os.path.dirname(file_path)
                        pg = PendingGame(title, file_path, working_dir, None)
                        pending_games_to_import.append(pg)

                elif os.path.isdir(file_path):
                    pg = self.game_manager.identify_game(file_path)
                    if pg:
                        pending_games_to_import.append(pg)

        if pending_games_to_import:
            dialog = GameImportDialog(self.game_manager, pending_games_to_import, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                selected_games = dialog.get_selected_games()
                count = 0
                for pg in selected_games:
                    if self.game_manager.add_game_from_pending(pg):
                        count += 1

                self.refresh_game_list()
                if count > 0:
                    QMessageBox.information(self, "导入完成", f"成功导入 {count} 个新游戏。")
        else:
             QMessageBox.information(self, "提示", "未检测到有效的游戏文件或目录。")

def get_feature():
    return {
        'name': '游戏库',
        'icon': 'assets/icons/gamepad.png',
        'category': '娱乐',
        'widget': GameLibraryWidget
    }
