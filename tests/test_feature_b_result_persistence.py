import json
import os
import importlib.util
import sys
import tempfile
import types
import unittest


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_feature_b_module():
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
        "modules.feature_b",
        os.path.join(PROJECT_ROOT, "modules", "feature_b.py"),
    )
    feature_module = importlib.util.module_from_spec(feature_spec)
    sys.modules["modules.feature_b"] = feature_module
    feature_spec.loader.exec_module(feature_module)
    return feature_module


class _DummySignal:
    def connect(self, *_args, **_kwargs):
        return None

    def emit(self, *_args, **_kwargs):
        return None


class _DummyBase:
    def __init__(self, *_args, **_kwargs):
        pass

    def __getattr__(self, _name):
        return _DummyBase()

    def __call__(self, *_args, **_kwargs):
        return _DummyBase()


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
    qtcore.QMimeData = _DummyBase
    qtcore.QUrl = _DummyBase
    qtcore.QProcess = _DummyBase
    qtcore.QItemSelectionModel = _DummyBase
    qtcore.QItemSelectionModel.SelectionFlag = _DummyEnum()
    qtcore.QAbstractTableModel = _DummyBase
    qtcore.QSortFilterProxyModel = _DummyBase
    qtcore.QModelIndex = _DummyBase
    qtcore.QSize = _DummyBase
    qtcore.pyqtSignal = lambda *args, **kwargs: _DummySignal()
    qtcore.pyqtSlot = lambda *args, **kwargs: (lambda fn: fn)
    qtcore.Qt = types.SimpleNamespace(
        ItemDataRole=_DummyEnum(),
        DropAction=_DummyEnum(),
        AlignmentFlag=_DummyEnum(),
        CursorShape=_DummyEnum(),
        ContextMenuPolicy=_DummyEnum(),
        Orientation=_DummyEnum(),
        AspectRatioMode=_DummyEnum(),
        TransformationMode=_DummyEnum(),
        TextInteractionFlag=_DummyEnum(),
    )

    for name in [
        "QWidget", "QVBoxLayout", "QHBoxLayout", "QLabel", "QPushButton",
        "QLineEdit", "QFileDialog", "QTableWidget", "QTableWidgetItem",
        "QSpinBox", "QHeaderView", "QFrame", "QMessageBox", "QAbstractItemView",
        "QComboBox", "QCheckBox", "QMenu", "QApplication", "QTableView",
        "QProgressBar", "QDoubleSpinBox", "QDialog", "QFormLayout", "QTextEdit",
    ]:
        setattr(qtwidgets, name, _DummyBase)
    qtwidgets.QHeaderView.ResizeMode = _DummyEnum()
    qtwidgets.QAbstractItemView.DragDropMode = _DummyEnum()
    qtwidgets.QAbstractItemView.SelectionBehavior = _DummyEnum()
    qtwidgets.QAbstractItemView.SelectionMode = _DummyEnum()
    qtwidgets.QAbstractItemView.EditTrigger = _DummyEnum()
    qtwidgets.QMessageBox.StandardButton = _DummyEnum()

    qtgui.QDrag = _DummyBase
    qtgui.QAction = _DummyBase
    qtgui.QDesktopServices = _DummyBase
    qtgui.QColor = _DummyBase
    qtgui.QBrush = _DummyBase
    qtgui.QIcon = _DummyBase
    qtgui.QPixmap = _DummyBase

    sys.modules["PyQt6"] = pyqt6
    sys.modules["PyQt6.QtWidgets"] = qtwidgets
    sys.modules["PyQt6.QtCore"] = qtcore
    sys.modules["PyQt6.QtGui"] = qtgui


feature_b = load_feature_b_module()


class FeatureBResultPersistenceTests(unittest.TestCase):
    def test_target_extensions_for_mode(self):
        self.assertEqual(
            feature_b.target_extensions_for_mode(feature_b.MODE_VIDEO),
            feature_b.VIDEO_EXTENSIONS,
        )
        self.assertEqual(
            feature_b.target_extensions_for_mode(feature_b.MODE_DUPLICATE_QUICK),
            feature_b.VIDEO_EXTENSIONS,
        )
        self.assertEqual(
            feature_b.target_extensions_for_mode(feature_b.MODE_AUDIO_FLAC),
            feature_b.AUDIO_EXTENSIONS,
        )
        self.assertEqual(
            feature_b.target_extensions_for_mode(feature_b.MODE_FLAC_FILTER),
            feature_b.FLAC_EXTENSIONS,
        )

    def test_flac_filter_mode_preserved_in_snapshot(self):
        snapshot = feature_b.build_result_snapshot(
            mode=feature_b.MODE_FLAC_FILTER,
            folder_path=r"D:\music",
            metric_threshold=1000,
            size_threshold=50,
            analyze_flac=False,
            rows=[],
            flac_mode=feature_b.FLAC_MODE_FAST,
        )
        self.assertEqual(snapshot["mode"], feature_b.MODE_FLAC_FILTER)
        self.assertEqual(snapshot["folder_path"], os.path.normpath(r"D:\music"))

    def test_video_probe_command_collects_metadata_in_one_json_call(self):
        command = feature_b.build_ffprobe_bitrate_command("ffprobe", os.path.join("D:\\", "media", "movie.mkv"))

        self.assertIn("-show_entries", command)
        entries = command[command.index("-show_entries") + 1]
        self.assertIn("format=bit_rate,duration,size", entries)
        self.assertIn("stream=codec_type,codec_name,bit_rate,width,height", entries)
        self.assertIn("-of", command)
        self.assertIn("json", command)
        self.assertNotIn("-show_format", command)

    def test_video_bitrate_falls_back_to_size_and_duration(self):
        metadata = feature_b.parse_ffprobe_metadata(json.dumps({
            "format": {"size": "10000000", "duration": "10"},
            "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080}],
        }))

        self.assertEqual(8000, metadata["value2"])
        self.assertEqual("h264", metadata["codec"])
        self.assertEqual(1920, metadata["width"])

    def test_cache_key_tracks_path_size_mtime_and_analysis_mode(self):
        key = feature_b.build_analysis_cache_key(
            os.path.join("D:\\", "media", "voice.wav"),
            1234,
            4567.25,
            feature_b.MODE_AUDIO_FLAC,
            feature_b.FLAC_MODE_SAMPLE,
        )

        self.assertEqual(
            key["path"],
            os.path.normcase(os.path.abspath(os.path.normpath(os.path.join("D:\\", "media", "voice.wav")))),
        )
        self.assertEqual(key["size"], 1234)
        self.assertEqual(key["mtime"], 4567)
        self.assertEqual(key["mode"], feature_b.MODE_AUDIO_FLAC)
        self.assertEqual(key["analysis_mode"], feature_b.FLAC_MODE_SAMPLE)
        self.assertEqual(key["version"], feature_b.ANALYZER_VERSION)

    def test_flac_sample_command_limits_input_duration(self):
        command = feature_b.build_ffmpeg_flac_command(
            "ffmpeg",
            os.path.join("D:\\", "media", "voice.wav"),
            sample_seconds=30,
        )

        self.assertLess(command.index("-t"), command.index("-i"))
        self.assertEqual(command[command.index("-t") + 1], "30")
        self.assertEqual(command[-1], "-")

    def test_table_exposes_media_details_without_visible_mark_column(self):
        self.assertEqual(feature_b.NAME_COLUMN, 0)
        self.assertEqual(feature_b.PATH_COLUMN, 12)
        self.assertEqual(feature_b.RESULT_TABLE_COLUMN_COUNT, 13)

    def test_video_filter_relationship_modes(self):
        self.assertTrue(feature_b.matches_video_filters(150, 5000, 100, 10000, feature_b.FILTER_OR))
        self.assertFalse(feature_b.matches_video_filters(150, 5000, 100, 10000, feature_b.FILTER_AND))
        self.assertTrue(feature_b.matches_video_filters(50, 15000, 100, 10000, feature_b.FILTER_METRIC_ONLY))
        self.assertFalse(feature_b.matches_video_filters(50, 15000, 100, 10000, feature_b.FILTER_SIZE_ONLY))

    def test_video_mode_is_fixed_to_bitrate_over_4000_even_for_dropped_files(self):
        worker = feature_b.Worker()
        candidate = {
            "name": "movie.mp4",
            "path": os.path.join("D:\\", "media", "movie.mp4"),
            "size_mb": 10,
            "mtime": 1,
        }
        high_rate = worker._row_from_analysis(
            candidate,
            feature_b.MODE_VIDEO,
            feature_b.FLAC_MODE_FAST,
            4000,
            1,
            feature_b.FILTER_OR,
            {"value2": 4001, "duration": 10},
            {"min_duration": 99999},
            force_include=True,
        )
        low_rate = worker._row_from_analysis(
            candidate,
            feature_b.MODE_VIDEO,
            feature_b.FLAC_MODE_FAST,
            4000,
            1,
            feature_b.FILTER_OR,
            {"value2": 4000, "duration": 10},
            {},
            force_include=True,
        )

        self.assertIsNotNone(high_rate)
        self.assertIsNone(low_rate)
        self.assertIsNone(high_rate["value3"])
        self.assertIsNone(high_rate["savings"])

    def test_ffprobe_parser_uses_stream_duration_and_fallback_file_size(self):
        metadata = feature_b.parse_ffprobe_metadata(
            json.dumps({
                "format": {},
                "streams": [{"codec_type": "video", "duration": "8"}],
            }),
            fallback_size_bytes=8_000_000,
        )

        self.assertIsNotNone(metadata)
        self.assertEqual(8000, metadata["value2"])
        self.assertEqual(8.0, metadata["duration"])

    def test_stop_task_cancels_and_kills_active_processes(self):
        class FakeProcess:
            def __init__(self):
                self.killed = False

            def poll(self):
                return None

            def kill(self):
                self.killed = True

        worker = feature_b.Worker()
        process = FakeProcess()
        worker._active_processes.add(process)
        worker.stop_task()

        self.assertTrue(worker._cancel_event.is_set())
        self.assertTrue(process.killed)

    def test_worker_count_limits_exact_flac_to_one(self):
        worker = feature_b.Worker()
        self.assertEqual(
            feature_b.DEFAULT_VIDEO_WORKERS,
            worker._worker_count(feature_b.MODE_VIDEO, feature_b.FLAC_MODE_FAST, feature_b.FILTER_OR),
        )
        self.assertEqual(
            1,
            worker._worker_count(feature_b.MODE_AUDIO_FLAC, feature_b.FLAC_MODE_EXACT, feature_b.FILTER_AND),
        )

    def test_sqlite_analysis_cache_roundtrip_and_versioned_key(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = os.path.join(temp_dir, "analysis.sqlite3")
            cache = feature_b.AnalysisCache(cache_path)
            key = feature_b.build_analysis_cache_key(
                os.path.join(temp_dir, "movie.mp4"),
                500,
                123456789,
                feature_b.MODE_VIDEO,
                feature_b.VIDEO_ANALYSIS_MODE,
            )
            cache.set(key, {"value2": 12000, "value3": None})
            self.assertEqual({"value2": 12000, "value3": None}, cache.get(key))
            changed_key = dict(key, version=key["version"] + 1)
            self.assertIsNone(cache.get(changed_key))
            cache.close()

    def test_result_snapshot_file_roundtrip_is_separate_from_global_state(self):
        snapshot = feature_b.build_result_snapshot(
            mode=feature_b.MODE_VIDEO,
            folder_path=os.path.join("D:\\", "media"),
            metric_threshold=10000,
            size_threshold=100,
            analyze_flac=False,
            filter_mode=feature_b.FILTER_OR,
            rows=[{
                "name": "movie.mp4",
                "value1": 200,
                "value2": 12000,
                "value3": None,
                "marked": False,
                "path": os.path.join("D:\\", "media", "movie.mp4"),
            }],
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "last-results.json")
            feature_b.save_result_snapshot_file(snapshot, path)
            loaded = feature_b.load_result_snapshot_file(path)

        self.assertEqual(feature_b.FILTER_OR, loaded["filter_mode"])
        self.assertEqual(1, len(loaded["rows"]))

    def test_failed_snapshot_write_preserves_existing_snapshot(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "last-results.json")
            original = {"version": 1, "rows": []}
            feature_b.save_result_snapshot_file(original, path)

            with self.assertRaises(TypeError):
                feature_b.save_result_snapshot_file({"invalid": {object()}}, path)

            self.assertEqual(original, feature_b.load_result_snapshot_file(path))

    def test_snapshot_rows_survive_json_roundtrip_and_drop_duplicates(self):
        rows = [
            {
                "name": "voice.wav",
                "value1": "120.5",
                "value2": "67.25",
                "value3": "80",
                "marked": True,
                "path": os.path.join("D:\\", "media", "voice.wav"),
            },
            {
                "name": "duplicate.wav",
                "value1": 1,
                "value2": 2,
                "value3": 3,
                "marked": False,
                "path": os.path.join("D:\\", "media", "voice.wav"),
            },
            {"name": "missing.wav", "value1": 1, "path": ""},
        ]

        snapshot = feature_b.build_result_snapshot(
            mode=feature_b.MODE_AUDIO_FLAC,
            folder_path=os.path.join("D:\\", "media"),
            metric_threshold=90,
            size_threshold=100,
            analyze_flac=True,
            rows=rows,
        )
        loaded = json.loads(json.dumps(snapshot, ensure_ascii=False))

        self.assertEqual(loaded["mode"], feature_b.MODE_AUDIO_FLAC)
        self.assertEqual(loaded["metric_threshold"], 90)
        self.assertEqual(loaded["size_threshold"], 100)
        self.assertTrue(loaded["analyze_flac"])
        self.assertEqual(loaded["flac_mode"], feature_b.FLAC_MODE_EXACT)
        self.assertEqual(loaded["filter_mode"], feature_b.FILTER_AND)
        restored = feature_b.rows_from_result_snapshot(loaded)
        self.assertEqual(1, len(restored))
        self.assertEqual("voice.wav", restored[0]["name"])
        self.assertEqual(120.5, restored[0]["value1"])
        self.assertEqual(67.25, restored[0]["value2"])
        self.assertEqual(80.0, restored[0]["value3"])
        self.assertTrue(restored[0]["marked"])
        self.assertEqual(
            os.path.normpath(os.path.join("D:\\", "media", "voice.wav")),
            restored[0]["path"],
        )

    def test_metadata_includes_fps_audio_and_aspect_ratio(self):
        metadata = feature_b.parse_ffprobe_metadata(json.dumps({
            "format": {"size": "10000000", "duration": "10"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "width": 3840,
                    "height": 2160,
                    "avg_frame_rate": "60000/1001",
                    "pix_fmt": "yuv420p10le",
                },
                {
                    "codec_type": "audio",
                    "codec_name": "aac",
                    "sample_rate": "48000",
                    "channels": 2,
                },
            ],
        }))

        self.assertAlmostEqual(59.94, metadata["fps"], places=2)
        self.assertEqual("aac", metadata["audio_codec"])
        self.assertEqual("16:9", feature_b.aspect_ratio_label(3840, 2160))

    def test_extended_filters_and_target_savings(self):
        analysis = {
            "codec": "hevc",
            "height": 2160,
            "duration": 7200,
            "fps": 60,
        }
        self.assertTrue(feature_b.matches_extended_video_filters(
            analysis,
            {"codec": "hevc", "min_height": 1080, "min_duration": 3600, "min_fps": 30},
        ))
        self.assertFalse(feature_b.matches_extended_video_filters(
            analysis,
            {"codec": "h264"},
        ))
        self.assertTrue(feature_b.matches_extended_video_filters(
            dict(analysis, width=3840),
            {"aspect_ratio": "16:9"},
        ))
        self.assertFalse(feature_b.matches_extended_video_filters(
            dict(analysis, width=1080),
            {"aspect_ratio": "landscape"},
        ))
        target_size, savings = feature_b.estimate_video_target(1000, 1000, 10000, 6000)
        self.assertAlmostEqual(715.26, target_size, places=2)
        self.assertAlmostEqual(284.74, savings, places=2)

    def test_quick_hash_and_exact_duplicate_grouping(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            first = os.path.join(temp_dir, "first.mp4")
            second = os.path.join(temp_dir, "renamed.mp4")
            third = os.path.join(temp_dir, "other.mp4")
            with open(first, "wb") as stream:
                stream.write(b"same video payload")
            with open(second, "wb") as stream:
                stream.write(b"same video payload")
            with open(third, "wb") as stream:
                stream.write(b"different payload!")
            first_hash = feature_b.calculate_quick_hash(first)
            second_hash = feature_b.calculate_quick_hash(second)
            third_hash = feature_b.calculate_quick_hash(third)

        self.assertEqual(first_hash, second_hash)
        self.assertNotEqual(first_hash, third_hash)
        grouped = feature_b.group_exact_duplicates([
            {
                "size_bytes": 18,
                "quick_hash": first_hash,
                "row": {"name": "first.mp4", "path": first},
            },
            {
                "size_bytes": 18,
                "quick_hash": second_hash,
                "row": {"name": "renamed.mp4", "path": second},
            },
            {
                "size_bytes": 18,
                "quick_hash": third_hash,
                "row": {"name": "other.mp4", "path": third},
            },
        ], feature_b.MODE_DUPLICATE_QUICK)
        self.assertEqual(2, len(grouped))
        self.assertEqual({"重复组 1"}, {row["group"] for row in grouped})

    def test_similar_video_groups_and_scan_comparison(self):
        base_hashes = ["0" * 64] * 3
        close_hashes = [("0" * 63) + "1"] * 3
        items = []
        for name, hashes in (("a.mp4", base_hashes), ("b.mp4", close_hashes)):
            items.append({
                "analysis": {"duration": 100, "width": 1920, "height": 1080},
                "frame_hashes": hashes,
                "row": {"name": name, "path": name},
            })
        grouped = feature_b.group_similar_videos(items, threshold=95)
        self.assertEqual(2, len(grouped))
        self.assertGreaterEqual(min(row["similarity"] for row in grouped), 99)

        comparison = feature_b.compare_scan_records(
            {
                "inventory": [
                    {"path": "a.mp4", "size": 10, "mtime": 1},
                    {"path": "old.mp4", "size": 20, "mtime": 1},
                ],
                "result_paths": ["a.mp4"],
            },
            {
                "inventory": [
                    {"path": "a.mp4", "size": 11, "mtime": 2},
                    {"path": "new.mp4", "size": 20, "mtime": 1},
                ],
                "result_paths": ["new.mp4"],
            },
        )
        self.assertEqual(
            {
                "added": 1,
                "removed": 1,
                "modified": 1,
                "result_added": 1,
                "result_removed": 1,
            },
            comparison,
        )

    def test_export_csv_and_history_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = os.path.join(temp_dir, "results.csv")
            feature_b.export_result_rows([
                {
                    "name": "movie.mp4",
                    "value1": 200,
                    "codec": "h264",
                    "path": os.path.join(temp_dir, "movie.mp4"),
                }
            ], csv_path)
            with open(csv_path, "r", encoding="utf-8-sig") as stream:
                exported = stream.read()
            self.assertIn("movie.mp4", exported)
            self.assertIn("codec", exported)

            history_path = os.path.join(temp_dir, "history.json")
            records = [{"folder_path": temp_dir, "mode": feature_b.MODE_VIDEO}]
            feature_b.save_scan_history(records, history_path)
            self.assertEqual(records, feature_b.load_scan_history(history_path))

            compacted = feature_b.compact_scan_history([
                dict(records[0], inventory=[{"path": "old.mp4"}], result_paths=["old.mp4"]),
                dict(records[0], inventory=[{"path": "new.mp4"}], result_paths=["new.mp4"]),
            ])
            self.assertNotIn("inventory", compacted[0])
            self.assertEqual([{"path": "new.mp4"}], compacted[1]["inventory"])


if __name__ == "__main__":
    unittest.main()
