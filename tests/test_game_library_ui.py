import os
import sys
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

try:
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtWidgets import QLabel
    from CustomWidgets import FeatureButton
    from modules import game_manager as game_module
    from modules.game_library.models import Game
except ImportError:
    QApplication = None
    game_module = None


@unittest.skipIf(QApplication is None, "PyQt6 is not available")
class GameLibraryUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_library_uses_adjustable_three_pane_splitter(self):
        class FakeManager:
            OFFLINE_METADATA_SOURCES = (
                ("全部本地库", "全部"),
                ("Bangumi 本地库", "Bangumi"),
                ("Ymgal 本地库", "Ymgal"),
            )

            def __init__(self):
                self.games = []
                self.auto_scheduler = None
                self.metadata_offline = False
                self.metadata_offline_source = "全部"

            def get_all_tags(self):
                return set()

            def get_games_by_filter(self, *_args):
                return []

            def save_games(self):
                return None

            def set_metadata_mode(self, offline, source=None):
                self.metadata_offline = bool(offline)
                if source:
                    self.metadata_offline_source = source

            def set_metadata_offline_source(self, source):
                self.metadata_offline_source = source

            def metadata_mode_status_text(self):
                if not self.metadata_offline:
                    return "在线数据源：按游戏类型自动选择"
                if self.metadata_offline_source == "全部":
                    return "离线数据库：Bangumi + Ymgal"
                return f"离线数据库：{self.metadata_offline_source}"

        with mock.patch.object(game_module, "GameManager", FakeManager):
            widget = game_module.GameLibraryWidget()
        widget.resize(900, 600)
        widget.show()
        self.app.processEvents()
        self.assertEqual(widget.library_splitter.count(), 3)
        self.assertEqual(widget.btn_metadata_mode.text(), "🌐 在线")
        self.assertFalse(widget.combo_offline_source.isEnabled())
        widget.btn_metadata_mode.setChecked(True)
        self.app.processEvents()
        self.assertTrue(widget.combo_offline_source.isEnabled())
        self.assertEqual(
            widget.metadata_mode_status_label.text(),
            "离线数据库：Bangumi + Ymgal",
        )
        bangumi_index = widget.combo_offline_source.findData("Bangumi")
        widget.combo_offline_source.setCurrentIndex(bangumi_index)
        self.app.processEvents()
        self.assertEqual(
            widget.metadata_mode_status_label.text(),
            "离线数据库：Bangumi",
        )
        sizes = widget.library_splitter.sizes()
        self.assertEqual(len(sizes), 3)
        self.assertGreater(sizes[1], 250)
        self.assertGreaterEqual(widget.library_splitter.widget(0).minimumWidth(), 150)
        self.assertLessEqual(widget.properties_panel.maximumWidth(), 440)
        achievement_game = Game(
            "Spacewar",
            "",
            steam_app_id="480",
            achievements=[{
                "api_name": "FIRST",
                "name": "First",
                "description": "First achievement",
                "achieved": True,
            }],
        )
        widget.details_page.set_game(achievement_game)
        self.assertTrue(widget.details_page.details_scroll.widgetResizable())
        self.assertEqual(widget.details_page.achievements_list.count(), 1)
        self.assertFalse(widget.details_page.achievements_section.isHidden())
        widget.resize(800, 600)
        self.app.processEvents()
        self.assertEqual(widget.library_splitter.sizes()[2], 0)
        widget.resize(1100, 600)
        self.app.processEvents()
        self.assertGreater(widget.library_splitter.sizes()[2], 0)
        widget.close()

    def test_game_settings_can_expand_and_exposes_launch_mode(self):
        class FakeManager:
            def save_games(self):
                return None

            def populate_metadata_source_combo(self, combo):
                combo.addItem("全部", "全部")

        game = Game(
            "Spacewar",
            "",
            working_dir="",
            steam_app_id="480",
            launch_mode="steam",
        )
        dialog = game_module.GameSettingsDialog(game, FakeManager())
        self.assertGreaterEqual(dialog.minimumWidth(), 560)
        self.assertEqual(dialog.launch_mode_combo.currentData(), "steam")
        self.assertTrue(dialog.launch_mode_combo.isEnabled())
        dialog.close()

    def test_steam_source_dialog_keeps_credentials_in_a_separate_form(self):
        class FakeConfig:
            def get_secret(self, _key):
                return ""

            def get(self, _key, default=None):
                return default

            def set_secret(self, *_args):
                return None

            def set(self, *_args):
                return None

        dialog = game_module.SteamSourceDialog(FakeConfig())
        self.assertGreaterEqual(dialog.minimumWidth(), 520)
        self.assertEqual(
            dialog.api_key_input.echoMode(),
            dialog.api_key_input.EchoMode.Password,
        )
        dialog.close()

    def test_game_manager_offline_mode_controls_effective_source(self):
        class FakeConfig:
            def __init__(self):
                self.values = {}

            def set(self, key, value):
                self.values[key] = value

        class FakeMetadataManager:
            def __init__(self):
                self.offline_mode = False

            def set_offline_mode(self, enabled):
                self.offline_mode = bool(enabled)

        manager = game_module.GameManager.__new__(game_module.GameManager)
        manager.config = FakeConfig()
        manager.metadata_manager = FakeMetadataManager()
        manager.metadata_offline = False
        manager.metadata_offline_source = "全部"

        manager.set_metadata_mode(True, "Bangumi")

        self.assertTrue(manager.metadata_manager.offline_mode)
        self.assertEqual(
            manager.effective_metadata_source("Steam"),
            "Bangumi",
        )
        self.assertEqual(
            manager.metadata_mode_status_text(),
            "离线数据库：Bangumi",
        )
        self.assertTrue(manager.config.values["metadata_offline"])
        self.assertEqual(
            manager.config.values["metadata_offline_source"],
            "Bangumi",
        )

    def test_game_feature_button_has_visible_fallback_icon(self):
        button = FeatureButton("游戏库", "")
        labels = button.findChildren(QLabel)
        self.assertIn("🎮", [label.text() for label in labels])
        button.close()


if __name__ == "__main__":
    unittest.main()
