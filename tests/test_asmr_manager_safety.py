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


def install_stubs():
    pyqt6 = types.ModuleType("PyQt6")
    qtwidgets = types.ModuleType("PyQt6.QtWidgets")
    qtgui = types.ModuleType("PyQt6.QtGui")
    qtcore = types.ModuleType("PyQt6.QtCore")

    for name in [
        "QWidget", "QVBoxLayout", "QHBoxLayout", "QPushButton", "QListWidget",
        "QListWidgetItem", "QLabel", "QLineEdit", "QSplitter", "QFileDialog",
        "QMessageBox", "QMenu", "QScrollArea", "QFormLayout", "QFrame",
        "QDialog", "QDialogButtonBox", "QComboBox", "QProgressBar",
        "QAbstractItemView", "QTreeWidget", "QTreeWidgetItem",
        "QTreeWidgetItemIterator", "QInputDialog",
    ]:
        setattr(qtwidgets, name, _DummyBase)

    qtgui.QIcon = _DummyBase
    qtgui.QPixmap = _DummyBase
    qtgui.QAction = _DummyBase
    qtgui.QDesktopServices = _DummyBase
    qtgui.QPainter = _DummyBase

    qtcore.QThread = _DummyBase
    qtcore.pyqtSignal = lambda *args, **kwargs: _DummySignal()
    qtcore.QUrl = _DummyBase
    qtcore.QSize = _DummyBase
    qtcore.QEvent = _DummyBase
    qtcore.QTimer = _DummyBase
    qtcore.Qt = types.SimpleNamespace(
        MouseButton=_DummyEnum(),
        AlignmentFlag=_DummyEnum(),
        AspectRatioMode=_DummyEnum(),
        TransformationMode=_DummyEnum(),
        Orientation=_DummyEnum(),
        ContextMenuPolicy=_DummyEnum(),
        ItemDataRole=_DummyEnum(),
    )

    sys.modules["PyQt6"] = pyqt6
    sys.modules["PyQt6.QtWidgets"] = qtwidgets
    sys.modules["PyQt6.QtGui"] = qtgui
    sys.modules["PyQt6.QtCore"] = qtcore

    package = types.ModuleType("modules")
    package.__path__ = [os.path.join(PROJECT_ROOT, "modules")]
    sys.modules.setdefault("modules", package)

    config_module = types.ModuleType("modules.config_manager")
    config_module.CACHE_DIR = os.path.join(PROJECT_ROOT, "data", "cache")
    config_module.COVERS_DIR = os.path.join(PROJECT_ROOT, "data", "covers")
    config_module.get_proxy_config = lambda: None

    class StateManager:
        def get_last_path(self, *_args, **_kwargs):
            return ""

        def set_last_path(self, *_args, **_kwargs):
            return None

    config_module.StateManager = StateManager
    sys.modules["modules.config_manager"] = config_module

    flow_layout = types.ModuleType("modules.flow_layout")
    flow_layout.FlowLayout = _DummyBase
    sys.modules["modules.flow_layout"] = flow_layout


def load_asmr_module():
    install_stubs()
    spec = importlib.util.spec_from_file_location(
        "modules.feature_asmr_manager",
        os.path.join(PROJECT_ROOT, "modules", "feature_asmr_manager.py"),
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["modules.feature_asmr_manager"] = module
    spec.loader.exec_module(module)
    return module


asmr = load_asmr_module()


class AsmrManagerSafetyTests(unittest.TestCase):
    def test_metadata_updates_apply_to_target_uuid_only(self):
        data_store = [
            {"uuid": "a", "title": "old a"},
            {"uuid": "b", "title": "old b"},
        ]
        updates = asmr.build_metadata_updates({
            "title": "new a",
            "circle": "circle",
            "cv": "cv",
            "tags": ["tag"],
            "series": "series",
            "age_rating": "18+",
            "languages": "ja",
        }, cover_path="cover.jpg")

        self.assertTrue(asmr.apply_item_updates(data_store, "a", updates))

        self.assertEqual(data_store[0]["title"], "new a")
        self.assertEqual(data_store[0]["cover_path"], "cover.jpg")
        self.assertEqual(data_store[1]["title"], "old b")
        self.assertNotIn("cover_path", data_store[1])

    def test_batch_worker_uses_snapshot_not_live_data_store(self):
        live_store = [{"uuid": "a", "title": "live", "rj_code": "RJ123456"}]

        worker = asmr.BatchFetchWorker(live_store, ["a"])

        self.assertIsNot(worker.data_store, live_store)
        self.assertIsNot(worker.data_store[0], live_store[0])

    def test_pending_cover_paths_are_scoped_by_uuid(self):
        pending = {}

        asmr.set_pending_cover_path(pending, "a", "a.jpg")

        self.assertIsNone(asmr.pop_pending_cover_path(pending, "b"))
        self.assertEqual(asmr.pop_pending_cover_path(pending, "a"), "a.jpg")
        self.assertEqual(pending, {})

    def test_stop_worker_safely_does_not_block_running_worker(self):
        class Worker:
            def __init__(self):
                self.calls = []

            def stop(self):
                self.calls.append("stop")

            def isRunning(self):
                self.calls.append("isRunning")
                return True

            def requestInterruption(self):
                self.calls.append("requestInterruption")

            def quit(self):
                self.calls.append("quit")

            def wait(self, timeout):
                self.calls.append(("wait", timeout))

        worker = Worker()

        asmr.stop_worker_safely(worker, 700)

        self.assertEqual(
            worker.calls,
            ["stop", "isRunning", "requestInterruption", "quit"],
        )

    def test_background_worker_registry_releases_workers(self):
        owner = types.SimpleNamespace()
        worker = object()

        asmr.register_background_worker(owner, worker)
        self.assertEqual(owner._background_workers, {worker})

        asmr.cleanup_background_worker(owner, worker)
        self.assertEqual(owner._background_workers, set())

    def test_save_data_uses_atomic_replace(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "asmr_manager.json")
            with mock.patch.object(asmr.os, "replace", wraps=asmr.os.replace) as replace_mock:
                asmr.write_asmr_data_atomic([{"uuid": "a"}], target)

        self.assertTrue(replace_mock.called)

    def test_scan_entries_deduplicate_normalized_paths(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            existing_dir = os.path.join(tmpdir, "RJ123456")
            new_dir = os.path.join(tmpdir, "RJ654321")
            os.mkdir(existing_dir)
            os.mkdir(new_dir)
            existing = {asmr.normalized_path_key(existing_dir.upper())}

            entries = asmr.discover_scan_entries(tmpdir, existing, lambda _path: None)

        self.assertEqual([entry["title"] for entry in entries], ["RJ654321"])

    def test_no_cover_label_is_cleared_before_text_is_set(self):
        class Label:
            def __init__(self):
                self.calls = []

            def clear(self):
                self.calls.append("clear")

            def setText(self, text):
                self.calls.append(("setText", text))

        label = Label()

        asmr.set_no_cover_label(label)

        self.assertEqual(label.calls, ["clear", ("setText", "No Cover")])

    def test_item_widget_does_not_load_pixmap_synchronously(self):
        with tempfile.NamedTemporaryFile(suffix=".jpg") as img:
            old_pixmap = asmr.QPixmap

            def fail_pixmap(*_args, **_kwargs):
                raise AssertionError("QPixmap should not be loaded during item widget construction")

            try:
                asmr.QPixmap = fail_pixmap
                asmr.ASMRItemWidget({"title": "x", "cover_path": img.name})
            finally:
                asmr.QPixmap = old_pixmap

    def test_cover_download_worker_exists_for_async_cover_downloads(self):
        self.assertTrue(hasattr(asmr, "CoverDownloadWorker"))

    def test_scan_folder_worker_exists_for_background_scans(self):
        self.assertTrue(hasattr(asmr, "ScanFolderWorker"))


if __name__ == "__main__":
    unittest.main()
