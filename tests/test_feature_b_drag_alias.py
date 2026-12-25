from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PyQt6.QtWidgets import QApplication

    import modules.feature_b as feature_b
except ImportError:
    QApplication = None


class BuildAliasFilenameTests(unittest.TestCase):
    def test_uses_video_id_and_strips_decorations(self):
        full_path = (
            r"E:\asmr\【限定ASMR】これぞ王道 👑 リアルすぎる極上耳舐め🤍"
            r"【KU100┊冒頭無料】 [o7z4y37x5zl].mkv"
        )
        self.assertEqual(feature_b.build_alias_filename(full_path), "ff_o7z4y37x5zl.mkv")

    def test_falls_back_to_stable_ascii_hash(self):
        first = feature_b.build_alias_filename(r"E:\asmr\没有方括号编号 🎬.mp4")
        second = feature_b.build_alias_filename(r"E:\asmr\没有方括号编号 🎬.mp4")
        other = feature_b.build_alias_filename(r"E:\asmr\另一个名字.mp4")
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)
        self.assertRegex(first, r"^ff_[0-9a-f]{12}\.mp4$")
        self.assertTrue(first.isascii())

    def test_extension_with_non_ascii_stays_ascii(self):
        name = feature_b.build_alias_filename(r"E:\asmr\clip [abc123].🎬")
        self.assertTrue(name.isascii())
        self.assertTrue(name.startswith("ff_abc123"))


class AliasHardlinkTests(unittest.TestCase):
    def test_creates_reusable_hardlink_without_touching_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_dir = os.path.join(tmp, "【限定ASMR】来源")
            os.makedirs(source_dir)
            source = os.path.join(source_dir, "标题♡ [abc123def45].mkv")
            with open(source, "wb") as handle:
                handle.write(b"video-bytes")
            alias_dir = os.path.join(tmp, "_ff_alias")

            alias = feature_b.ensure_alias_hardlink(source, alias_dir)

            self.assertEqual(os.path.basename(alias), "ff_abc123def45.mkv")
            self.assertTrue(os.path.samefile(source, alias))
            self.assertEqual(os.path.basename(source), "标题♡ [abc123def45].mkv")
            with open(alias, "rb") as handle:
                self.assertEqual(handle.read(), b"video-bytes")

            again = feature_b.ensure_alias_hardlink(source, alias_dir)
            self.assertEqual(again, alias)
            self.assertEqual(len(os.listdir(alias_dir)), 1)

            os.remove(alias)
            self.assertTrue(os.path.exists(source))

    def test_same_video_id_different_files_get_unique_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = os.path.join(tmp, "第一版 [sameid123].mkv")
            second = os.path.join(tmp, "第二版 [sameid123].mkv")
            for path, content in ((first, b"one"), (second, b"two")):
                with open(path, "wb") as handle:
                    handle.write(content)
            alias_dir = os.path.join(tmp, "_ff_alias")

            alias_one = feature_b.ensure_alias_hardlink(first, alias_dir)
            alias_two = feature_b.ensure_alias_hardlink(second, alias_dir)

            self.assertEqual(os.path.basename(alias_one), "ff_sameid123.mkv")
            self.assertEqual(os.path.basename(alias_two), "ff_sameid123_1.mkv")
            self.assertTrue(os.path.samefile(first, alias_one))
            self.assertTrue(os.path.samefile(second, alias_two))


class FormatFactoryAutoReturnTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        map_patcher = patch.object(
            feature_b,
            "FF_ALIAS_MAP_FILE",
            os.path.join(self.tmp.name, "ff_alias_map.json"),
        )
        map_patcher.start()
        self.addCleanup(map_patcher.stop)
        self.root = os.path.join(self.tmp.name, "视频库")
        os.makedirs(self.root)
        self.original = os.path.join(self.root, "原标题♡ [abc123def45].mkv")
        with open(self.original, "wb") as handle:
            handle.write(b"original")
        self.alias = feature_b.ensure_alias_hardlink(self.original)

    def test_backfill_registers_existing_alias_directory(self):
        self.assertEqual(feature_b.register_existing_aliases(self.root), 1)
        registry = feature_b.load_alias_registry()
        self.assertIn(os.path.normpath(self.alias), registry)
        self.assertEqual(
            registry[os.path.normpath(self.alias)]["original"],
            os.path.normpath(self.original),
        )

    def test_finds_and_recovers_output_with_setting_name_suffix(self):
        feature_b.register_alias_mapping(self.alias, self.original)
        output = os.path.join(
            os.path.dirname(self.alias),
            "ff_abc123def45[AV1 最终版].mp4",
        )
        with open(output, "wb") as handle:
            handle.write(b"converted")

        candidates = feature_b.find_formatfactory_outputs(watch_dirs=[])

        self.assertEqual(
            [os.path.normpath(path) for path, _original in candidates],
            [os.path.normpath(output)],
        )
        target = feature_b.recover_formatfactory_output(output, self.original)
        self.assertEqual(target, os.path.join(self.root, "原标题♡ [abc123def45].mp4"))
        self.assertFalse(os.path.exists(output))
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), b"converted")
        self.assertTrue(os.path.exists(self.original))

    def test_find_and_remove_aliases_cleans_registry_without_touching_original(self):
        feature_b.register_alias_mapping(self.alias, self.original)

        found = [
            os.path.normpath(path)
            for path in feature_b.find_alias_paths_for_original(self.original)
        ]

        self.assertIn(os.path.normpath(self.alias), found)
        removed = feature_b.remove_alias_paths(found)
        self.assertEqual(removed, 1)
        self.assertFalse(os.path.exists(self.alias))
        self.assertTrue(os.path.exists(self.original))
        self.assertEqual(feature_b.load_alias_registry(), {})


class AliasScanExclusionTests(unittest.TestCase):
    def test_scanner_ignores_alias_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            real_video = os.path.join(tmp, "正片 [realid123].mkv")
            alias_dir = os.path.join(tmp, feature_b.ALIAS_DIR_NAME)
            os.makedirs(alias_dir)
            alias_video = os.path.join(alias_dir, "ff_realid123.mkv")
            for path in (real_video, alias_video):
                with open(path, "wb") as handle:
                    handle.write(b"x")

            class _Progress:
                def emit(self, _message):
                    pass

            worker = feature_b.Worker()
            candidates = list(
                worker._iter_candidates(
                    tmp,
                    feature_b.VIDEO_EXTENSIONS,
                    0,
                    feature_b.MODE_VIDEO,
                    feature_b.FLAC_MODE_FAST,
                    feature_b.FILTER_METRIC_ONLY,
                    _Progress(),
                )
            )

            self.assertEqual([c["name"] for c in candidates], ["正片 [realid123].mkv"])


@unittest.skipIf(QApplication is None, "PyQt6 is not available")
class DragAliasToggleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        class _FakeState:
            def __init__(self):
                self._state = {}
                self.saved = False

            def save_state(self):
                self.saved = True

        self.fake_state = _FakeState()
        state_patcher = patch.object(
            feature_b, "StateManager", return_value=self.fake_state
        )
        state_patcher.start()
        self.addCleanup(state_patcher.stop)
        with (
            patch.object(feature_b.FeatureBWidget, "setup_worker_thread"),
            patch.object(feature_b.FeatureBWidget, "_load_last_results"),
            patch.object(feature_b, "load_scan_history", return_value=[]),
        ):
            self.widget = feature_b.FeatureBWidget()

    def tearDown(self):
        self.widget.deleteLater()
        self.app.processEvents()

    def test_toggle_switches_outgoing_drag_to_aliases_and_persists(self):
        checkbox = self.widget.drag_alias_checkbox
        table = self.widget.result_table
        self.assertFalse(checkbox.isChecked())
        self.assertFalse(table.drag_alias_enabled)

        checkbox.setChecked(True)
        self.assertTrue(table.drag_alias_enabled)
        self.assertTrue(self.fake_state._state[feature_b.FEATURE_B_DRAG_ALIAS_KEY])
        self.assertTrue(self.fake_state.saved)
        self.assertEqual(table.alias_resolver, self.widget._ensure_drag_alias_link)

        checkbox.setChecked(False)
        self.assertFalse(table.drag_alias_enabled)
        self.assertFalse(self.fake_state._state[feature_b.FEATURE_B_DRAG_ALIAS_KEY])

    def test_duration_completion_recovers_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            map_path = os.path.join(tmp, "ff_alias_map.json")
            with patch.object(feature_b, "FF_ALIAS_MAP_FILE", map_path):
                root = os.path.join(tmp, "视频库")
                os.makedirs(root)
                original = os.path.join(root, "原标题♡ [abc123def45].mkv")
                with open(original, "wb") as handle:
                    handle.write(b"original")
                alias = feature_b.ensure_alias_hardlink(original)
                feature_b.register_alias_mapping(alias, original)
                output = os.path.join(
                    os.path.dirname(alias),
                    "ff_abc123def45[AV1 最终版].mp4",
                )
                with open(output, "wb") as handle:
                    handle.write(b"converted")

                self.widget._on_ff_outputs_probed(
                    [(output, original, 100.0, 100.0, True)]
                )

                target = os.path.join(root, "原标题♡ [abc123def45].mp4")
                self.assertTrue(os.path.exists(target))
                self.assertFalse(os.path.exists(output))

    def test_short_output_duration_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            map_path = os.path.join(tmp, "ff_alias_map.json")
            with patch.object(feature_b, "FF_ALIAS_MAP_FILE", map_path):
                root = os.path.join(tmp, "视频库")
                os.makedirs(root)
                original = os.path.join(root, "原标题♡ [abc123def45].mkv")
                with open(original, "wb") as handle:
                    handle.write(b"original")
                alias = feature_b.ensure_alias_hardlink(original)
                feature_b.register_alias_mapping(alias, original)
                output = os.path.join(
                    os.path.dirname(alias),
                    "ff_abc123def45[AV1 最终版].mp4",
                )
                with open(output, "wb") as handle:
                    handle.write(b"half")

                self.widget._on_ff_outputs_probed(
                    [(output, original, 100.0, 98.5, True)]
                )

                self.assertTrue(os.path.exists(output))
                self.assertFalse(
                    os.path.exists(os.path.join(root, "原标题♡ [abc123def45].mp4"))
                )

    def test_watch_interval_is_half_a_minute(self):
        self.assertEqual(feature_b.FF_OUTPUT_WATCH_INTERVAL_MS, 30000)

    def test_slightly_short_output_recovers_when_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            map_path = os.path.join(tmp, "ff_alias_map.json")
            with patch.object(feature_b, "FF_ALIAS_MAP_FILE", map_path):
                root = os.path.join(tmp, "视频库")
                os.makedirs(root)
                original = os.path.join(root, "原标题♡ [abc123def45].mkv")
                with open(original, "wb") as handle:
                    handle.write(b"original")
                alias = feature_b.ensure_alias_hardlink(original)
                feature_b.register_alias_mapping(alias, original)
                output = os.path.join(
                    os.path.dirname(alias),
                    "ff_abc123def45[AV1 最终版].mp4",
                )
                with open(output, "wb") as handle:
                    handle.write(b"converted")
                self.widget._on_ff_outputs_probed(
                    [(output, original, 3964.032, 3963.089, True)]
                )
                self.assertTrue(
                    os.path.exists(os.path.join(root, "原标题♡ [abc123def45].mp4"))
                )

    def test_file_still_held_by_converter_is_not_recovered(self):
        with tempfile.TemporaryDirectory() as tmp:
            map_path = os.path.join(tmp, "ff_alias_map.json")
            with patch.object(feature_b, "FF_ALIAS_MAP_FILE", map_path):
                root = os.path.join(tmp, "视频库")
                os.makedirs(root)
                original = os.path.join(root, "原标题♡ [abc123def45].mkv")
                with open(original, "wb") as handle:
                    handle.write(b"original")
                alias = feature_b.ensure_alias_hardlink(original)
                feature_b.register_alias_mapping(alias, original)
                output = os.path.join(
                    os.path.dirname(alias),
                    "ff_abc123def45[AV1 最终版].mp4",
                )
                with open(output, "wb") as handle:
                    handle.write(b"still-writing")

                self.widget._on_ff_outputs_probed(
                    [(output, original, 100.0, 99.9, False)]
                )

                self.assertTrue(os.path.exists(output))
                self.assertFalse(
                    os.path.exists(os.path.join(root, "原标题♡ [abc123def45].mp4"))
                )

    @unittest.skipUnless(os.name == "nt", "Windows 独占打开检查")
    def test_released_detects_open_file_handle(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "held.mp4")
            with open(path, "wb") as writer:
                writer.write(b"x")
                writer.flush()
                self.assertFalse(feature_b.is_file_released(path))
            self.assertTrue(feature_b.is_file_released(path))


if __name__ == "__main__":
    unittest.main()
