from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PyQt6.QtWidgets import QApplication

    import modules.feature_b as feature_b
    from modules.feature_b import FeatureBWidget
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt6 is not available")
class FeatureBFilterPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        with (
            patch.object(FeatureBWidget, "setup_worker_thread"),
            patch.object(FeatureBWidget, "_load_last_results"),
            patch("modules.feature_b.load_scan_history", return_value=[]),
        ):
            self.widget = FeatureBWidget()

    def tearDown(self):
        self.widget.deleteLater()
        self.app.processEvents()

    def test_filter_panel_can_collapse_and_expand(self):
        self.assertFalse(self.widget.filter_panel.isHidden())

        self.widget.filter_toggle_button.click()
        self.assertTrue(self.widget.filter_panel.isHidden())
        self.assertIn("展开", self.widget.filter_toggle_button.text())

        self.widget.filter_toggle_button.click()
        self.assertFalse(self.widget.filter_panel.isHidden())
        self.assertIn("收起", self.widget.filter_toggle_button.text())

    def test_result_table_receives_remaining_vertical_space(self):
        table_index = self.widget.main_layout.indexOf(self.widget.table_frame)

        self.assertGreater(self.widget.main_layout.stretch(table_index), 0)
        self.assertGreaterEqual(self.widget.result_table.minimumHeight(), 260)

    def test_video_mode_hides_redundant_filters_and_keeps_audio_mode(self):
        self.assertEqual(self.widget.mode_combo.currentData(), feature_b.MODE_VIDEO)
        self.assertEqual(self.widget.bitrate_spin.value(), 4000)
        self.assertTrue(self.widget.bitrate_spin.isEnabled())

        self.assertTrue(self.widget.advanced_filter_layout.itemAt(0).widget().isHidden())
        self.assertTrue(self.widget.modified_days_spin.isHidden())
        self.assertTrue(self.widget.target_bitrate_spin.isHidden())
        self.assertTrue(self.widget.size_spin.isHidden())
        self.assertTrue(self.widget.filter_mode_combo.isHidden())
        self.assertFalse(self.widget.preset_combo.isVisible())
        self.assertGreaterEqual(
            self.widget.mode_combo.findData(feature_b.MODE_AUDIO_FLAC), 0
        )


if __name__ == "__main__":
    unittest.main()
