import importlib.util
import os
import sys
import tempfile
import types
import unittest


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _DummyBase:
    def __init__(self, *args, **kwargs):
        pass


class _DummySignal:
    def connect(self, *_args, **_kwargs):
        return None


class _DummyEnum:
    def __getattr__(self, name):
        return name


def install_pyqt_stubs():
    pyqt6 = sys.modules.get("PyQt6") or types.ModuleType("PyQt6")
    qtwidgets = sys.modules.get("PyQt6.QtWidgets") or types.ModuleType("PyQt6.QtWidgets")
    qtcore = sys.modules.get("PyQt6.QtCore") or types.ModuleType("PyQt6.QtCore")
    qtgui = sys.modules.get("PyQt6.QtGui") or types.ModuleType("PyQt6.QtGui")

    qtcore.QObject = _DummyBase
    qtcore.QThread = _DummyBase
    qtcore.QTimer = _DummyBase
    qtcore.QAbstractTableModel = _DummyBase
    qtcore.QSortFilterProxyModel = _DummyBase
    qtcore.QModelIndex = _DummyBase
    qtcore.QMimeData = _DummyBase
    qtcore.QUrl = _DummyBase
    qtcore.pyqtSignal = lambda *args, **kwargs: _DummySignal()
    qtcore.pyqtSlot = lambda *args, **kwargs: (lambda fn: fn)
    qtcore.Qt = types.SimpleNamespace(
        ItemDataRole=_DummyEnum(),
        AlignmentFlag=_DummyEnum(),
        Orientation=_DummyEnum(),
    )

    for name in [
        "QWidget", "QVBoxLayout", "QHBoxLayout", "QLabel", "QPushButton",
        "QLineEdit", "QFileDialog", "QCheckBox", "QComboBox", "QTableView",
        "QHeaderView", "QFrame", "QMessageBox", "QAbstractItemView",
    ]:
        setattr(qtwidgets, name, _DummyBase)
    qtwidgets.QHeaderView.ResizeMode = _DummyEnum()
    qtwidgets.QAbstractItemView.DragDropMode = _DummyEnum()
    qtwidgets.QAbstractItemView.SelectionBehavior = _DummyEnum()
    qtwidgets.QAbstractItemView.SelectionMode = _DummyEnum()
    qtwidgets.QAbstractItemView.EditTrigger = _DummyEnum()
    qtwidgets.QMessageBox.StandardButton = _DummyEnum()

    qtgui.QDrag = _DummyBase
    qtgui.QColor = _DummyBase

    sys.modules["PyQt6"] = pyqt6
    sys.modules["PyQt6.QtWidgets"] = qtwidgets
    sys.modules["PyQt6.QtCore"] = qtcore
    sys.modules["PyQt6.QtGui"] = qtgui


def load_module():
    install_pyqt_stubs()
    package = types.ModuleType("modules")
    package.__path__ = [os.path.join(PROJECT_ROOT, "modules")]
    sys.modules.setdefault("modules", package)

    config_spec = importlib.util.spec_from_file_location(
        "modules.config_manager",
        os.path.join(PROJECT_ROOT, "modules", "config_manager.py"),
    )
    config_module = importlib.util.module_from_spec(config_spec)
    sys.modules["modules.config_manager"] = config_module
    config_spec.loader.exec_module(config_module)

    feature_spec = importlib.util.spec_from_file_location(
        "modules.feature_subtitle_checker",
        os.path.join(PROJECT_ROOT, "modules", "feature_subtitle_checker.py"),
    )
    feature_module = importlib.util.module_from_spec(feature_spec)
    sys.modules["modules.feature_subtitle_checker"] = feature_module
    feature_spec.loader.exec_module(feature_module)
    return feature_module


module = load_module()


class MediaKindTests(unittest.TestCase):
    def test_video_audio_and_other_extensions(self):
        self.assertEqual(module.media_kind("a.mkv"), "video")
        self.assertEqual(module.media_kind("b.MP4"), "video")
        self.assertEqual(module.media_kind("c.mp3"), "audio")
        self.assertEqual(module.media_kind("d.txt"), None)
        self.assertTrue(module.is_video_file("a.mkv"))
        self.assertFalse(module.is_video_file("a.mp3"))
        self.assertTrue(module.is_audio_file("a.flac"))
        self.assertFalse(module.is_audio_file("a.mkv"))

    def test_subtitle_extension_detection(self):
        for name in ("a.srt", "b.ass", "c.sub", "d.vtt", "e.lrc", "f.idx"):
            self.assertTrue(module.is_subtitle_file(name), name)
        self.assertFalse(module.is_subtitle_file("a.mp4"))
        self.assertFalse(module.is_subtitle_file("a.txt"))


class ExternalSubtitleMatchTests(unittest.TestCase):
    def setUp(self):
        self.media = os.path.join("D:\\", "movies", "星际穿越.mkv")

    def test_exact_stem_match(self):
        index = module.build_subtitle_index(
            [os.path.join("D:\\", "movies", "星际穿越.srt")]
        )
        matches = module.match_external_subtitles(self.media, index)
        self.assertEqual(len(matches), 1)
        self.assertTrue(matches[0].endswith("星际穿越.srt"))

    def test_language_suffix_match(self):
        index = module.build_subtitle_index([
            os.path.join("D:\\", "movies", "星际穿越.zh-cn.srt"),
            os.path.join("D:\\", "movies", "星际穿越.en.ass"),
        ])
        matches = module.match_external_subtitles(self.media, index)
        self.assertEqual(len(matches), 2)

    def test_no_false_positive_on_name_prefix(self):
        index = module.build_subtitle_index([
            os.path.join("D:\\", "movies", "星际穿越2.srt"),
            os.path.join("D:\\", "movies", "other.srt"),
        ])
        matches = module.match_external_subtitles(self.media, index)
        self.assertEqual(matches, [])

    def test_other_language_subtitle_only(self):
        media = os.path.join("D:\\", "movies", "movie.mkv")
        index = module.build_subtitle_index(
            [os.path.join("D:\\", "movies", "movie.jpn.ass")]
        )
        matches = module.match_external_subtitles(media, index)
        self.assertEqual(len(matches), 1)


class FfprobeTests(unittest.TestCase):
    def test_command_shape(self):
        command = module.build_ffprobe_subtitle_command(
            "ffprobe", os.path.join("D:\\", "m.mkv")
        )
        self.assertEqual(command[0], "ffprobe")
        self.assertIn("-select_streams", command)
        self.assertEqual(command[command.index("-select_streams") + 1], "s")
        self.assertTrue(command[-1].endswith("m.mkv"))

    def test_parse_output(self):
        self.assertTrue(module.parse_ffprobe_subtitle_output("0,ass\n1,srt\n"))
        self.assertFalse(module.parse_ffprobe_subtitle_output(""))
        self.assertFalse(module.parse_ffprobe_subtitle_output("   \n"))


class ClassifyAndRowTests(unittest.TestCase):
    def test_classify_variants(self):
        self.assertEqual(
            module.classify_subtitle_state(["a.srt"], False),
            (module.STATE_HAS, module.SOURCE_EXTERNAL, ["a.srt"]),
        )
        self.assertEqual(
            module.classify_subtitle_state([], True),
            (module.STATE_HAS, module.SOURCE_EMBEDDED, []),
        )
        self.assertEqual(
            module.classify_subtitle_state(["a.srt"], True),
            (module.STATE_HAS, module.SOURCE_BOTH, ["a.srt"]),
        )
        self.assertEqual(
            module.classify_subtitle_state([], False),
            (module.STATE_MISSING, module.SOURCE_NONE, []),
        )

    def test_build_result_row(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            media = os.path.join(tmpdir, "clip.mkv")
            with open(media, "wb") as stream:
                stream.write(b"\x00" * 2048)
            row = module.build_result_row(
                media, module.STATE_HAS, module.SOURCE_EXTERNAL, ["clip.srt"]
            )
        self.assertEqual(row["kind"], "视频")
        self.assertEqual(row["state"], module.STATE_HAS)
        self.assertEqual(row["source"], module.SOURCE_EXTERNAL)
        self.assertAlmostEqual(row["size_mb"], 2048.0 / (1024.0 * 1024.0), places=6)
        self.assertEqual(row["subtitle_files"], "clip.srt")
        self.assertEqual(row["path"], os.path.normpath(media))


class SnapshotPersistenceTests(unittest.TestCase):
    def test_snapshot_roundtrip_preserves_rows_and_options(self):
        rows = [
            {
                "name": "a.mkv", "kind": "视频", "size_mb": 1.5,
                "state": module.STATE_HAS, "source": module.SOURCE_EXTERNAL,
                "subtitle_files": "a.srt", "path": os.path.join("D:\\", "a.mkv"),
            },
            {
                "name": "b.mp3", "kind": "音频", "size_mb": 0.2,
                "state": module.STATE_MISSING, "source": module.SOURCE_NONE,
                "subtitle_files": "", "path": os.path.join("D:\\", "b.mp3"),
            },
        ]
        snapshot = module.build_result_snapshot(
            r"D:\media", include_audio=False, rows=rows
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "snapshot.json")
            module.save_result_snapshot_file(snapshot, path)
            loaded = module.load_result_snapshot_file(path)
            restored = module.rows_from_result_snapshot(loaded)

        self.assertEqual(loaded["folder_path"], os.path.normpath(r"D:\media"))
        self.assertFalse(loaded["include_audio"])
        self.assertEqual(restored, rows)

    def test_bad_snapshot_returns_empty_rows(self):
        self.assertEqual(module.rows_from_result_snapshot(None), [])
        self.assertEqual(module.rows_from_result_snapshot({"rows": "oops"}), [])
        self.assertEqual(module.rows_from_result_snapshot({}), [])

    def test_normalize_row_fills_defaults(self):
        normalized = module.normalize_result_row({"path": r"C:\x.mp4"})
        self.assertEqual(normalized["state"], module.STATE_MISSING)
        self.assertEqual(normalized["source"], module.SOURCE_NONE)
        self.assertEqual(normalized["size_mb"], 0.0)
        self.assertEqual(normalized["path"], r"C:\x.mp4")


if __name__ == "__main__":
    unittest.main()
