import importlib.util
import os
import sys
import tempfile
import types
import unittest
from unittest import mock


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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
    if "PyQt6" in sys.modules:
        return

    pyqt6 = types.ModuleType("PyQt6")
    qtwidgets = types.ModuleType("PyQt6.QtWidgets")
    qtgui = types.ModuleType("PyQt6.QtGui")
    qtcore = types.ModuleType("PyQt6.QtCore")

    for name in [
        "QWidget", "QVBoxLayout", "QHBoxLayout", "QPushButton", "QTreeWidget",
        "QTreeWidgetItem", "QHeaderView", "QFileDialog", "QMessageBox", "QLabel",
        "QAbstractItemView", "QMenu", "QLineEdit", "QInputDialog", "QDialog",
        "QComboBox", "QFormLayout", "QDialogButtonBox", "QSplitter",
        "QTextBrowser", "QScrollArea", "QTabWidget", "QListWidget",
        "QListWidgetItem", "QGridLayout", "QGroupBox", "QStyledItemDelegate",
        "QFrame", "QSizePolicy", "QTableWidget", "QTableWidgetItem",
    ]:
        setattr(qtwidgets, name, _DummyBase)

    qtgui.QAction = _DummyBase
    qtgui.QIcon = _DummyBase
    qtgui.QPixmap = _DummyBase
    qtgui.QImage = _DummyBase
    qtgui.QPainter = _DummyBase

    qtcore.QThread = _DummyBase
    qtcore.pyqtSignal = lambda *args, **kwargs: _DummySignal()
    qtcore.QSize = _DummyBase
    qtcore.Qt = types.SimpleNamespace(
        AlignmentFlag=_DummyEnum(),
        AspectRatioMode=_DummyEnum(),
        TransformationMode=_DummyEnum(),
        ItemDataRole=_DummyEnum(),
        FocusPolicy=_DummyEnum(),
        TextElideMode=_DummyEnum(),
        CursorShape=_DummyEnum(),
    )

    sys.modules["PyQt6"] = pyqt6
    sys.modules["PyQt6.QtWidgets"] = qtwidgets
    sys.modules["PyQt6.QtGui"] = qtgui
    sys.modules["PyQt6.QtCore"] = qtcore


def load_anime_module():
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

    anime_spec = importlib.util.spec_from_file_location(
        "modules.feature_anime_manager",
        os.path.join(PROJECT_ROOT, "modules", "feature_anime_manager.py"),
    )
    anime_module = importlib.util.module_from_spec(anime_spec)
    sys.modules["modules.feature_anime_manager"] = anime_module
    anime_spec.loader.exec_module(anime_module)
    return anime_module


anime = load_anime_module()


class CalendarImageTests(unittest.TestCase):
    def test_calendar_image_jobs_include_every_item_with_image(self):
        data = [{
            "weekday": {"id": 1},
            "items": [
                {"id": idx, "images": {"common": f"https://img.example/{idx}.jpg"}}
                for idx in range(30)
            ],
        }]

        jobs = list(anime.iter_calendar_image_jobs(data))

        self.assertEqual(len(jobs), 30)
        self.assertEqual(jobs[0][0]["id"], 0)
        self.assertEqual(jobs[-1][1], "https://img.example/29.jpg")

    def test_bangumi_headers_omit_authorization_without_token(self):
        headers = anime.build_bangumi_headers("")

        self.assertNotIn("Authorization", headers)
        self.assertEqual(headers["Accept"], "application/json")

    def test_bangumi_headers_include_authorization_with_token(self):
        headers = anime.build_bangumi_headers("abc123")

        self.assertEqual(headers["Authorization"], "Bearer abc123")

    def test_background_worker_registry_keeps_multiple_running_workers(self):
        owner = types.SimpleNamespace()
        first = object()
        second = object()

        anime.register_background_worker(owner, first)
        anime.register_background_worker(owner, second)

        self.assertEqual(getattr(owner, "_background_workers"), {first, second})
        anime.cleanup_background_worker(owner, first)
        self.assertEqual(getattr(owner, "_background_workers"), {second})

    def test_unified_metadata_payload_preserves_all_source_links(self):
        metadata = types.SimpleNamespace(
            source="Bangumi",
            source_id="1",
            source_refs={"bangumi": "1", "vndb": "v1", "ymgal": "9"},
            scores={
                "bangumi": {"score": 7.8},
                "vndb": {"score": 8.2},
            },
            score=7.8,
            title="Original",
            title_cn="中文",
            cover_url="cover.jpg",
            summary="Summary",
            release_date="2024",
            episodes=[],
            developer="Studio",
            platforms=["win"],
            languages=["ja"],
            aliases=["Alias"],
            tags=["ADV"],
            characters=[],
            staff=[],
            relations=[],
            media_kind="visual_novel",
            external_urls=[],
            field_sources={"title_cn": "bangumi"},
            schema_version=2,
        )

        payload = anime.unified_metadata_to_folder_payload(metadata)

        self.assertEqual(payload["source_refs"]["vndb"], "v1")
        self.assertEqual(payload["bgm_id"], "1")
        self.assertEqual(payload["meta_scores"]["vndb"]["score"], 8.2)
        self.assertEqual(payload["media_kind"], "visual_novel")

    def test_calendar_generation_blocks_stale_image_updates(self):
        current_generation = 2

        self.assertTrue(anime.should_apply_calendar_image_update(current_generation, 2, object()))
        self.assertFalse(anime.should_apply_calendar_image_update(current_generation, 1, object()))
        self.assertFalse(anime.should_apply_calendar_image_update(current_generation, 2, None))

    def test_character_image_jobs_include_every_character_with_image(self):
        characters = [
            {"id": idx, "image": f"https://img.example/char/{idx}.jpg"}
            for idx in range(30)
        ]

        jobs = list(anime.iter_character_image_jobs(characters))

        self.assertEqual(len(jobs), 30)
        self.assertEqual(jobs[0][0]["id"], 0)
        self.assertEqual(jobs[-1][1], "https://img.example/char/29.jpg")

    def test_image_request_headers_include_user_agent(self):
        headers = anime.build_image_request_headers()

        self.assertIn("User-Agent", headers)
        self.assertIn("AnimeManager", headers["User-Agent"])

    def test_mother_folder_discovery_does_not_count_videos(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            os.mkdir(os.path.join(tmpdir, "Anime A"))
            os.mkdir(os.path.join(tmpdir, "Anime B"))
            existing = {os.path.normpath(os.path.join(tmpdir, "Anime B")).lower()}

            entries = anime.discover_mother_folder_entries(tmpdir, existing)

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["name"], "Anime A")
        self.assertEqual(entries[0]["count"], 0)

    def test_replace_data_file_atomically_uses_os_replace(self):
        with mock.patch.object(anime.os, "replace") as replace_mock:
            anime.replace_data_file_atomically("anime.json.tmp", "anime.json")

        replace_mock.assert_called_once_with("anime.json.tmp", "anime.json")

    def test_calendar_cache_ttl_is_at_most_one_day(self):
        self.assertLessEqual(anime.CALENDAR_CACHE_TTL_SECONDS, 24 * 60 * 60)

    def test_optional_fetch_failures_are_logged(self):
        with self.assertLogs("AnimeManager", level="WARNING") as logs:
            anime.log_optional_fetch_failure("characters", RuntimeError("network down"))

        self.assertTrue(any("characters" in line and "network down" in line for line in logs.output))

    def test_legacy_anime_record_migrates_bangumi_id_to_source_refs(self):
        original = {
            "name": "Legacy Work",
            "path": "D:/Library/Legacy Work",
            "bgm_id": 123,
        }

        migrated = anime.migrate_anime_folder_record(original)

        self.assertEqual(migrated["source_refs"], {"bangumi": "123"})
        self.assertEqual(migrated["primary_source"], "Bangumi")
        self.assertEqual(migrated["media_kind"], "anime")
        self.assertEqual(migrated["metadata_version"], 2)
        self.assertNotIn("source_refs", original)

    def test_linked_record_builder_normalizes_vndb_and_bangumi(self):
        records = anime.build_linked_metadata_records({
            "name": "Work",
            "media_kind": "visual_novel",
            "source_refs": {
                "bangumi": "10",
                "vndb": "v20",
                "unsupported": "30",
            },
        })

        self.assertEqual(
            [(record.source, record.source_id) for record in records],
            [("Bangumi", "10"), ("VNDB", "v20")],
        )


if __name__ == "__main__":
    unittest.main()
