import os
import sys
import tempfile
import unittest


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

try:
    from PyQt6.QtCore import QMimeData, Qt, QUrl
    from PyQt6.QtGui import QImage, QTextCursor
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication

    REAL_QT = QApplication.__module__.startswith("PyQt6")
except ImportError:
    REAL_QT = False

if REAL_QT:
    from modules.feature_docx_editor import (
        DocxEditorWidget,
        PasteableTextEdit,
        save_docx_from_data,
    )


@unittest.skipUnless(REAL_QT, "真实 PyQt6 环境不可用")
class DocxEditorGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        QApplication.clipboard().clear()

    @staticmethod
    def _clipboard_image():
        image = QImage(16, 12, QImage.Format.Format_ARGB32)
        image.fill(0xFF336699)
        QApplication.clipboard().setImage(image)

    def test_ctrl_v_image_is_inserted_at_exact_middle_cursor(self):
        editor = PasteableTextEdit()
        editor.resize(480, 320)
        editor.show()
        editor.setFocus()
        editor.setPlainText("AAA\nBBB\nCCC")

        cursor = editor.textCursor()
        cursor.setPosition(5)
        editor.setTextCursor(cursor)
        self._clipboard_image()

        QTest.keyClick(
            editor,
            Qt.Key.Key_V,
            Qt.KeyboardModifier.ControlModifier,
        )
        self.app.processEvents()

        plain_text = editor.document().toPlainText()
        self.assertEqual(plain_text.find("\ufffc"), 5)
        self.assertLess(
            plain_text.find("\ufffc"),
            editor.document().characterCount() - 2,
        )
        self.assertEqual(editor.textCursor().position(), 6)
        editor.close()

    def test_ctrl_v_image_replaces_current_selection(self):
        editor = PasteableTextEdit()
        editor.resize(480, 320)
        editor.show()
        editor.setFocus()
        editor.setPlainText("before\nreplace-me\nafter")

        cursor = editor.document().find("replace-me")
        self.assertFalse(cursor.isNull())
        editor.setTextCursor(cursor)
        self._clipboard_image()

        QTest.keyClick(
            editor,
            Qt.Key.Key_V,
            Qt.KeyboardModifier.ControlModifier,
        )
        self.app.processEvents()

        self.assertEqual(
            editor.document().toPlainText(),
            "before\n\ufffc\nafter",
        )
        editor.close()

    def test_local_image_file_is_inserted_instead_of_pasting_its_path(self):
        editor = PasteableTextEdit()
        editor.setPlainText("left-right")
        cursor = editor.textCursor()
        cursor.setPosition(4)
        editor.setTextCursor(cursor)

        with tempfile.TemporaryDirectory() as directory:
            image_path = os.path.join(directory, "clipboard.png")
            image = QImage(16, 12, QImage.Format.Format_ARGB32)
            image.fill(0xFF336699)
            self.assertTrue(image.save(image_path))
            mime_data = QMimeData()
            mime_data.setUrls([QUrl.fromLocalFile(image_path)])
            editor.insertFromMimeData(mime_data)

        plain_text = editor.document().toPlainText()
        self.assertEqual(plain_text, "left\ufffc-right")
        self.assertNotIn("clipboard.png", plain_text)
        editor.close()

    def test_middle_image_keeps_its_position_in_exported_docx(self):
        try:
            from docx import Document
        except ImportError:
            self.skipTest("python-docx is not installed")

        class Extractor:
            _extract_block_items = DocxEditorWidget._extract_block_items
            _extract_qtext_table = DocxEditorWidget._extract_qtext_table
            extract_document_data = DocxEditorWidget.extract_document_data

        editor = PasteableTextEdit()
        editor.setPlainText("first\nmiddle\nlast")
        cursor = editor.document().find("middle")
        cursor.setPosition(
            cursor.selectionStart() + 3,
            QTextCursor.MoveMode.MoveAnchor,
        )
        editor.setTextCursor(cursor)
        image = QImage(16, 12, QImage.Format.Format_ARGB32)
        image.fill(0xFF336699)
        editor._insert_image(image)

        extractor = Extractor()
        extractor.editor = editor
        data = extractor.extract_document_data()

        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "middle-image.docx")
            save_docx_from_data(data, output)
            document = Document(output)
            paragraphs = [
                (paragraph.text, len(paragraph._element.xpath(".//a:blip")))
                for paragraph in document.paragraphs
            ]

        self.assertEqual(
            paragraphs,
            [("first", 0), ("middle", 1), ("last", 0)],
        )
        editor.close()


if __name__ == "__main__":
    unittest.main()
