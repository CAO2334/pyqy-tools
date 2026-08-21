import os
import sys
import types
import unittest
from unittest import mock


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

RUN_GUI_TESTS = os.environ.get("RUN_ANIME_METADATA_GUI_TESTS") == "1"
try:
    if RUN_GUI_TESTS:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        try:
            import aiohttp  # noqa: F401
        except ImportError:
            aiohttp = types.ModuleType("aiohttp")

            class ClientTimeout:
                def __init__(self, **kwargs):
                    self.kwargs = kwargs

            class ClientSession:
                pass

            class ClientError(Exception):
                pass

            aiohttp.ClientTimeout = ClientTimeout
            aiohttp.ClientSession = ClientSession
            aiohttp.ClientError = ClientError
            sys.modules["aiohttp"] = aiohttp

        from modules.feature_anime_manager import (
            AnimeManagerWidget,
            CharacterCache,
            SourceLinksDialog,
            SubjectCache,
        )
        GUI_AVAILABLE = True
    else:
        GUI_AVAILABLE = False
except ImportError:
    GUI_AVAILABLE = False


@unittest.skipUnless(
    RUN_GUI_TESTS and GUI_AVAILABLE,
    "设置 RUN_ANIME_METADATA_GUI_TESTS=1 且安装 PyQt6 后运行界面布局测试",
)
class AnimeMetadataGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_narrow_main_window_keeps_search_and_mode_controls_readable(self):
        with (
            mock.patch.object(AnimeManagerWidget, "load_data", lambda _self: None),
            mock.patch.object(CharacterCache, "load", lambda: None),
            mock.patch.object(SubjectCache, "load", lambda: None),
        ):
            widget = AnimeManagerWidget()
        widget.resize(760, 600)
        widget.show()
        self.app.processEvents()

        self.assertGreaterEqual(widget.search_bar.width(), 180)
        self.assertGreaterEqual(widget.btn_metadata_mode.width(), 88)
        self.assertEqual(widget.action_scroll.height(), 52)
        self.assertTrue(
            widget.action_scroll.horizontalScrollBar().maximum() >= 0
        )
        widget.close()

    def test_source_link_dialog_has_room_for_form_rows(self):
        dialog = SourceLinksDialog(
            {"bangumi": "1", "vndb": "v2"},
            "Bangumi",
        )

        self.assertGreaterEqual(dialog.minimumWidth(), 520)
        self.assertGreaterEqual(dialog.minimumHeight(), 320)
        for edit in dialog.edits.values():
            self.assertGreaterEqual(edit.minimumHeight(), 34)
        dialog.close()


if __name__ == "__main__":
    unittest.main()
