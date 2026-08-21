import importlib.util
import os
import sys
import tempfile
import types
import unittest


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
        "QWidget", "QVBoxLayout", "QHBoxLayout", "QPushButton", "QFileDialog",
        "QTextEdit", "QMessageBox", "QInputDialog", "QColorDialog", "QComboBox",
        "QProgressBar", "QLabel", "QLineEdit", "QCheckBox",
    ]:
        setattr(qtwidgets, name, _DummyBase)

    for name in [
        "QFont", "QTextCursor", "QImage", "QTextDocument", "QTextCharFormat",
        "QShortcut", "QKeySequence", "QPainter", "QPen", "QColor", "QTextTable",
    ]:
        setattr(qtgui, name, _DummyBase)

    qtcore.Qt = types.SimpleNamespace(
        TransformationMode=_DummyEnum(),
        AlignmentFlag=_DummyEnum(),
    )
    qtcore.QUrl = _DummyBase
    qtcore.QBuffer = _DummyBase
    qtcore.QIODevice = _DummyBase
    qtcore.QByteArray = _DummyBase
    qtcore.QTimer = _DummyBase
    qtcore.QThread = _DummyBase
    qtcore.pyqtSignal = lambda *args, **kwargs: _DummySignal()
    qtcore.QSettings = _DummyBase

    sys.modules["PyQt6"] = pyqt6
    sys.modules["PyQt6.QtWidgets"] = qtwidgets
    sys.modules["PyQt6.QtGui"] = qtgui
    sys.modules["PyQt6.QtCore"] = qtcore

    package = types.ModuleType("modules")
    package.__path__ = [os.path.join(PROJECT_ROOT, "modules")]
    sys.modules.setdefault("modules", package)

    config_module = types.ModuleType("modules.config_manager")
    config_module.DATA_DIR = os.path.join(PROJECT_ROOT, "data")
    sys.modules["modules.config_manager"] = config_module


def load_docx_module():
    install_stubs()
    spec = importlib.util.spec_from_file_location(
        "modules.feature_docx_editor",
        os.path.join(PROJECT_ROOT, "modules", "feature_docx_editor.py"),
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["modules.feature_docx_editor"] = module
    spec.loader.exec_module(module)
    return module


docx_editor = load_docx_module()


class DocxEditorBehaviorTests(unittest.TestCase):
    def test_paste_before_save_mark_stays_at_cursor(self):
        self.assertFalse(
            docx_editor.should_move_paste_to_document_end(
                save_mark_position=100,
                cursor_position=50,
                has_selection=False,
                selection_start=None,
            )
        )

    def test_selection_before_save_mark_stays_at_selection(self):
        self.assertFalse(
            docx_editor.should_move_paste_to_document_end(
                save_mark_position=100,
                cursor_position=120,
                has_selection=True,
                selection_start=80,
            )
        )

    def test_merged_table_export_does_not_add_placeholder_column(self):
        try:
            from docx import Document
        except ImportError:
            self.skipTest("python-docx is not installed")

        data = [{
            "type": "table",
            "rows": [[
                {"text": "merged", "rowspan": 1, "colspan": 2},
                None,
            ]],
        }]
        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = os.path.join(temp_dir, "merged.docx")
            docx_editor.save_docx_from_data(data, output_path)
            saved = Document(output_path)
            self.assertEqual(2, len(saved.tables[0]._tbl.tblGrid.gridCol_lst))

    def test_docx_table_layout_preserves_row_and_column_spans(self):
        try:
            from docx import Document
        except ImportError:
            self.skipTest("python-docx is not installed")

        document = Document()
        table = document.add_table(rows=3, cols=3)
        table.cell(0, 0).text = "merged"
        table.cell(0, 0).merge(table.cell(1, 1))

        row_count, column_count, cells = docx_editor.get_docx_table_layout(table)
        merged = next(cell for cell in cells if cell["row"] == 0 and cell["column"] == 0)

        self.assertEqual(3, row_count)
        self.assertEqual(3, column_count)
        self.assertEqual(2, merged["rowspan"])
        self.assertEqual(2, merged["colspan"])
        self.assertEqual("merged", merged["text"])

    def test_atomic_save_preserves_existing_file_when_writer_fails(self):
        class BrokenDocument:
            @staticmethod
            def save(path):
                with open(path, "wb") as stream:
                    stream.write(b"partial")
                raise RuntimeError("simulated write failure")

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = os.path.join(temp_dir, "existing.docx")
            original = b"original document bytes"
            with open(output_path, "wb") as stream:
                stream.write(original)

            with self.assertRaisesRegex(RuntimeError, "simulated write failure"):
                docx_editor.atomic_save_docx(BrokenDocument(), output_path)

            with open(output_path, "rb") as stream:
                self.assertEqual(original, stream.read())
            leftovers = [
                name for name in os.listdir(temp_dir)
                if name.startswith(".existing.docx.")
            ]
            self.assertEqual([], leftovers)

    def test_invalid_save_data_does_not_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = os.path.join(temp_dir, "existing.docx")
            original = b"keep me"
            with open(output_path, "wb") as stream:
                stream.write(original)

            invalid_data = [{
                "type": "paragraph",
                "items": [{"type": "unsupported"}],
            }]
            with self.assertRaises(docx_editor.DocxSaveError):
                docx_editor.save_docx_from_data(invalid_data, output_path)

            with open(output_path, "rb") as stream:
                self.assertEqual(original, stream.read())


if __name__ == "__main__":
    unittest.main()
