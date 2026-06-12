import os
import re

from PyQt6.QtCore import Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QShortcut,
    QTextCharFormat,
    QSyntaxHighlighter,
)
from PyQt6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .config_manager import StateManager


SPACE_CHAR_SET = {" ", "\u3000", "\u00A0"}


def sanitize_for_xml(text):
    if not text:
        return ""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"[\ud800-\udfff\ufffe\uffff]", "", text)
    return text


def show_python_docx_missing(parent=None):
    QMessageBox.warning(
        parent,
        "依赖缺失",
        "未检测到 python-docx 库。\n\n"
        "请在当前 Python 环境中运行：\n"
        "python -m pip install python-docx\n\n"
        "安装后重新打开本工具再导入或导出 .docx 文件。",
    )


def split_indent_and_body(text):
    if not text:
        return "", ""

    index = 0
    while index < len(text) and (text[index] in SPACE_CHAR_SET or text[index] == "\t"):
        index += 1
    return text[:index], text[index:]


def count_spaces(text):
    total = 0
    for line in (text or "").split("\n"):
        _, body = split_indent_and_body(line)
        total += sum(1 for ch in body if ch in SPACE_CHAR_SET)
    return total


def remove_spaces(text):
    if not text:
        return ""
    cleaned_lines = []
    for line in text.split("\n"):
        indent, body = split_indent_and_body(line)
        cleaned_body = "".join(ch for ch in body if ch not in SPACE_CHAR_SET)
        cleaned_lines.append(f"{indent}{cleaned_body}")
    return "\n".join(cleaned_lines)


def build_visible_preview(text):
    if not text:
        return ""
    return (
        text.replace("\u3000", "□")
        .replace("\u00A0", "⍽")
        .replace(" ", "·")
    )


class SpaceHighlighter(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.normal_space_format = QTextCharFormat()
        self.normal_space_format.setBackground(QColor("#ffe58f"))

        self.fullwidth_space_format = QTextCharFormat()
        self.fullwidth_space_format.setBackground(QColor("#ffccc7"))

        self.nbsp_space_format = QTextCharFormat()
        self.nbsp_space_format.setBackground(QColor("#b7eb8f"))

    def highlightBlock(self, text):
        indent, _ = split_indent_and_body(text)
        for index, ch in enumerate(text):
            if index < len(indent):
                continue
            if ch == " ":
                self.setFormat(index, 1, self.normal_space_format)
            elif ch == "\u3000":
                self.setFormat(index, 1, self.fullwidth_space_format)
            elif ch == "\u00A0":
                self.setFormat(index, 1, self.nbsp_space_format)


def get_feature():
    return {
        "name": "论文编辑",
        "icon": "assets/icon.png",
        "category": "文件工具",
        "widget": PaperEditorWidget,
    }


class PaperEditorWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.current_file_path = None
        self.current_paragraph_index = -1
        self.paragraphs = []
        self._loading_paragraph = False
        self._dirty = False

        self._setup_ui()
        self._create_empty_document(mark_dirty=False)

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        toolbar_widget = QFrame()
        toolbar_widget.setStyleSheet(
            """
            QFrame {
                background-color: #f5f5f5;
                border: 1px solid #e0e0e0;
                border-radius: 6px;
            }
            QPushButton {
                background-color: white;
                border: 1px solid #d0d0d0;
                border-radius: 4px;
                padding: 5px 10px;
                color: #333;
                font-family: "Microsoft YaHei";
            }
            QPushButton:hover {
                background-color: #e6f7ff;
                border-color: #1890ff;
                color: #1890ff;
            }
            QPushButton:pressed {
                background-color: #bae7ff;
            }
            """
        )
        toolbar = QHBoxLayout(toolbar_widget)
        toolbar.setContentsMargins(10, 5, 10, 5)

        btn_new = QPushButton("新建")
        btn_new.clicked.connect(self.new_document)
        toolbar.addWidget(btn_new)

        btn_open = QPushButton("导入")
        btn_open.clicked.connect(self.open_docx)
        toolbar.addWidget(btn_open)

        btn_save = QPushButton("导出")
        btn_save.clicked.connect(self.save_docx)
        toolbar.addWidget(btn_save)

        btn_undo = QPushButton("撤回")
        btn_undo.clicked.connect(self.undo_current_edit)
        toolbar.addWidget(btn_undo)

        btn_redo = QPushButton("重做")
        btn_redo.clicked.connect(self.redo_current_edit)
        toolbar.addWidget(btn_redo)

        btn_next = QPushButton("下一段含空格")
        btn_next.clicked.connect(self.jump_to_next_space_paragraph)
        toolbar.addWidget(btn_next)

        btn_clean_current = QPushButton("删除当前段空格")
        btn_clean_current.clicked.connect(self.remove_current_paragraph_spaces)
        toolbar.addWidget(btn_clean_current)

        btn_clean_all = QPushButton("一键删除全部空格")
        btn_clean_all.setStyleSheet(
            """
            QPushButton {
                background-color: #ff7875;
                color: white;
                border: none;
                padding: 5px 12px;
                border-radius: 4px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #ff4d4f;
            }
            QPushButton:pressed {
                background-color: #d9363e;
            }
            """
        )
        btn_clean_all.clicked.connect(self.remove_all_spaces)
        toolbar.addWidget(btn_clean_all)

        toolbar.addStretch()
        layout.addWidget(toolbar_widget)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(splitter, 1)

        left_panel = QFrame()
        left_panel.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border: 1px solid #e8e8e8;
                border-radius: 6px;
            }
            QListWidget {
                border: none;
                padding: 4px;
                font-family: "Microsoft YaHei";
                font-size: 13px;
            }
            QListWidget::item {
                padding: 8px 10px;
                border-radius: 4px;
                margin: 2px 0;
            }
            QListWidget::item:selected {
                background-color: #e6f7ff;
                color: #0050b3;
            }
            """
        )
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(10, 10, 10, 10)
        left_layout.setSpacing(8)

        left_title = QLabel("段落列表")
        left_title.setStyleSheet("font-size: 15px; font-weight: bold; color: #333; border: none;")
        left_layout.addWidget(left_title)

        self.list_summary_label = QLabel("共 0 段")
        self.list_summary_label.setStyleSheet("color: #666; font-size: 12px; border: none;")
        left_layout.addWidget(self.list_summary_label)

        self.paragraph_list = QListWidget()
        self.paragraph_list.currentItemChanged.connect(self.on_paragraph_selected)
        left_layout.addWidget(self.paragraph_list, 1)

        splitter.addWidget(left_panel)

        right_panel = QFrame()
        right_panel.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border: 1px solid #e8e8e8;
                border-radius: 6px;
            }
            QLabel {
                border: none;
            }
            QPlainTextEdit {
                background-color: white;
                border: 1px solid #E0E0E0;
                border-radius: 6px;
                padding: 12px;
                font-family: "Microsoft YaHei";
                font-size: 14px;
                selection-background-color: #b3d7ff;
            }
            """
        )
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(10)

        info_bar = QHBoxLayout()
        self.current_label = QLabel("当前段落：未选择")
        self.current_label.setStyleSheet("font-size: 14px; font-weight: bold; color: #333;")
        self.current_space_label = QLabel("可删空格数：0")
        self.current_space_label.setStyleSheet("font-size: 12px; color: #666;")
        info_bar.addWidget(self.current_label)
        info_bar.addStretch()
        info_bar.addWidget(self.current_space_label)
        right_layout.addLayout(info_bar)

        legend_label = QLabel("高亮说明：黄色=半角空格，红色=全角空格，绿色=不间断空格；段首缩进与换行不会被删除")
        legend_label.setStyleSheet("font-size: 12px; color: #666;")
        right_layout.addWidget(legend_label)

        self.editor = QPlainTextEdit()
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.editor.setUndoRedoEnabled(True)
        editor_font = QFont("Microsoft YaHei")
        editor_font.setPointSize(11)
        self.editor.setFont(editor_font)
        self.editor.textChanged.connect(self.on_editor_text_changed)
        self.highlighter = SpaceHighlighter(self.editor.document())
        right_layout.addWidget(self.editor, 1)

        preview_title = QLabel("可视化预览")
        preview_title.setStyleSheet("font-size: 13px; font-weight: bold; color: #333;")
        right_layout.addWidget(preview_title)

        self.preview_edit = QPlainTextEdit()
        self.preview_edit.setReadOnly(True)
        self.preview_edit.setFixedHeight(120)
        self.preview_edit.setStyleSheet(
            """
            QPlainTextEdit {
                background-color: #fafafa;
                border: 1px dashed #d9d9d9;
                border-radius: 6px;
                padding: 10px;
                color: #555;
                font-family: Consolas, "Microsoft YaHei";
                font-size: 13px;
            }
            """
        )
        right_layout.addWidget(self.preview_edit)

        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 5)

        footer_widget = QWidget()
        footer_layout = QHBoxLayout(footer_widget)
        footer_layout.setContentsMargins(0, 0, 0, 0)

        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #666; font-size: 12px;")
        self.stats_label = QLabel("段落: 0 | 含可删空格段落: 0 | 可删空格总数: 0")
        self.stats_label.setStyleSheet("color: #666; font-size: 12px;")

        footer_layout.addWidget(self.status_label)
        footer_layout.addStretch()
        footer_layout.addWidget(self.stats_label)
        layout.addWidget(footer_widget)

        save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        save_shortcut.activated.connect(self.quick_save)
        undo_shortcut = QShortcut(QKeySequence("Ctrl+Z"), self)
        undo_shortcut.activated.connect(self.undo_current_edit)
        redo_shortcut = QShortcut(QKeySequence("Ctrl+Y"), self)
        redo_shortcut.activated.connect(self.redo_current_edit)

    def _ensure_python_docx_available(self, show_message=True):
        try:
            import docx  # noqa: F401
            return True
        except ImportError:
            if show_message:
                show_python_docx_missing(self)
            return False

    def _set_dirty(self, dirty=True):
        self._dirty = bool(dirty)

    def _create_empty_document(self, mark_dirty=False):
        self.paragraphs = [{"text": "", "style_name": "", "alignment": None}]
        self.current_file_path = None
        self._set_dirty(mark_dirty)
        self.refresh_paragraph_list(select_index=0)
        self.status_label.setText("已新建空白论文")

    def _safe_dialog_dir(self, path):
        if not path:
            return ""
        if os.path.isfile(path):
            path = os.path.dirname(path)
        return path if os.path.isdir(path) else ""

    def _confirm_discard_changes(self):
        if not self._dirty:
            return True
        reply = QMessageBox.question(
            self,
            "提示",
            "当前内容尚未导出，是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _paragraph_preview_text(self, text, limit=28):
        visible = build_visible_preview(text).replace("\n", "\\n")
        return visible[:limit] + "..." if len(visible) > limit else visible

    def _make_list_item_label(self, index):
        text = self.paragraphs[index].get("text", "")
        space_count = count_spaces(text)
        preview = self._paragraph_preview_text(text) or "(空段落)"
        return f"第 {index + 1} 段 | 可删空格 {space_count} 个 | {preview}"

    def _refresh_statistics(self):
        paragraph_total = len(self.paragraphs)
        paragraphs_with_spaces = 0
        total_spaces = 0
        for paragraph in self.paragraphs:
            space_count = count_spaces(paragraph.get("text", ""))
            total_spaces += space_count
            if space_count > 0:
                paragraphs_with_spaces += 1

        self.list_summary_label.setText(f"共 {paragraph_total} 段，含可删空格 {paragraphs_with_spaces} 段")
        self.stats_label.setText(
            f"段落: {paragraph_total} | 含可删空格段落: {paragraphs_with_spaces} | 可删空格总数: {total_spaces}"
        )

    def _update_list_item(self, index):
        if index < 0 or index >= self.paragraph_list.count():
            return
        item = self.paragraph_list.item(index)
        if item is None:
            return
        space_count = count_spaces(self.paragraphs[index].get("text", ""))
        item.setText(self._make_list_item_label(index))
        if space_count > 0:
            item.setBackground(QColor("#fff7e6"))
        else:
            item.setBackground(QColor("transparent"))

    def refresh_paragraph_list(self, select_index=None):
        if select_index is None:
            select_index = self.current_paragraph_index if self.current_paragraph_index >= 0 else 0

        self.paragraph_list.blockSignals(True)
        self.paragraph_list.clear()

        for index, paragraph in enumerate(self.paragraphs):
            text = paragraph.get("text", "")
            space_count = count_spaces(text)
            item = QListWidgetItem(self._make_list_item_label(index))
            item.setData(Qt.ItemDataRole.UserRole, index)
            if space_count > 0:
                item.setBackground(QColor("#fff7e6"))
            self.paragraph_list.addItem(item)

        paragraph_total = len(self.paragraphs)
        self._refresh_statistics()

        if paragraph_total <= 0:
            self.paragraph_list.blockSignals(False)
            self.current_paragraph_index = -1
            self._loading_paragraph = True
            self.editor.clear()
            self.preview_edit.clear()
            self._loading_paragraph = False
            self.current_label.setText("当前段落：未选择")
            self.current_space_label.setText("可删空格数：0")
            return

        select_index = max(0, min(select_index, paragraph_total - 1))
        self.current_paragraph_index = select_index
        self.paragraph_list.setCurrentRow(select_index)
        self.paragraph_list.blockSignals(False)
        self._load_paragraph_into_editor(select_index)

    def _load_paragraph_into_editor(self, index):
        if index < 0 or index >= len(self.paragraphs):
            return
        paragraph_text = self.paragraphs[index].get("text", "")
        self._loading_paragraph = True
        self.editor.setPlainText(paragraph_text)
        self.preview_edit.setPlainText(build_visible_preview(paragraph_text))
        self._loading_paragraph = False
        self._update_current_labels(index)

    def _update_current_labels(self, index):
        if index < 0 or index >= len(self.paragraphs):
            self.current_label.setText("当前段落：未选择")
            self.current_space_label.setText("可删空格数：0")
            return
        space_count = count_spaces(self.paragraphs[index].get("text", ""))
        self.current_label.setText(f"当前段落：第 {index + 1} 段")
        self.current_space_label.setText(f"可删空格数：{space_count}")

    def on_paragraph_selected(self, current, previous):
        del previous
        if current is None:
            return
        index = current.data(Qt.ItemDataRole.UserRole)
        if index is None:
            return
        self.current_paragraph_index = int(index)
        self._load_paragraph_into_editor(self.current_paragraph_index)
        self.status_label.setText(f"已切换到第 {self.current_paragraph_index + 1} 段")

    def on_editor_text_changed(self):
        if self._loading_paragraph:
            return
        if self.current_paragraph_index < 0 or self.current_paragraph_index >= len(self.paragraphs):
            return

        new_text = self.editor.toPlainText()
        self.paragraphs[self.current_paragraph_index]["text"] = new_text
        self.preview_edit.setPlainText(build_visible_preview(new_text))
        self._set_dirty(True)
        self._update_list_item(self.current_paragraph_index)
        self._refresh_statistics()
        self._update_current_labels(self.current_paragraph_index)
        self.status_label.setText(f"第 {self.current_paragraph_index + 1} 段已更新")

    def new_document(self):
        if not self._confirm_discard_changes():
            return
        self._create_empty_document(mark_dirty=False)

    def open_docx(self):
        if not self._ensure_python_docx_available():
            return
        if not self._confirm_discard_changes():
            return

        import docx

        initial_dir = StateManager().get_last_path("paper_editor_open", "")
        initial_dir = self._safe_dialog_dir(initial_dir) or self._safe_dialog_dir(self.current_file_path)
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 Word 文件",
            initial_dir,
            "Word Documents (*.docx)",
        )
        if not file_path:
            return

        try:
            document = docx.Document(file_path)
            paragraphs = []
            for paragraph in document.paragraphs:
                paragraphs.append(
                    {
                        "text": paragraph.text or "",
                        "style_name": getattr(paragraph.style, "name", "") if paragraph.style else "",
                        "alignment": paragraph.alignment,
                    }
                )
            if not paragraphs:
                paragraphs = [{"text": "", "style_name": "", "alignment": None}]

            self.paragraphs = paragraphs
            self.current_file_path = file_path
            self._set_dirty(False)
            StateManager().set_last_path("paper_editor_open", file_path)
            self.refresh_paragraph_list(select_index=0)
            self.status_label.setText(f"已导入: {os.path.basename(file_path)}")
            QMessageBox.information(self, "成功", "论文文档导入成功。")
        except Exception as exc:
            QMessageBox.critical(self, "错误", f"无法打开文件:\n{exc}")

    def save_docx(self):
        if not self._ensure_python_docx_available():
            return

        suggested_name = (
            os.path.basename(self.current_file_path)
            if self.current_file_path
            else "paper_cleaned.docx"
        )
        initial_dir = StateManager().get_last_path("paper_editor_save", "")
        initial_path = os.path.join(initial_dir, suggested_name) if initial_dir else suggested_name

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出 Word 文件",
            initial_path,
            "Word Documents (*.docx)",
        )
        if not file_path:
            return

        try:
            self._write_docx(file_path)
            self.current_file_path = file_path
            self._set_dirty(False)
            StateManager().set_last_path("paper_editor_save", file_path)
            self.status_label.setText(f"已导出: {os.path.basename(file_path)}")
            QMessageBox.information(self, "成功", "论文文档导出成功。")
        except Exception as exc:
            QMessageBox.critical(self, "错误", f"导出失败:\n{exc}")

    def quick_save(self):
        if self.current_file_path:
            self._save_to_existing_path(self.current_file_path)
            return
        self.save_docx()

    def undo_current_edit(self):
        if self.editor.isUndoAvailable():
            self.editor.undo()
            self.status_label.setText("已撤回当前编辑")

    def redo_current_edit(self):
        if self.editor.isRedoAvailable():
            self.editor.redo()
            self.status_label.setText("已恢复当前编辑")

    def _save_to_existing_path(self, file_path):
        if not self._ensure_python_docx_available():
            return

        try:
            self._write_docx(file_path)
            self.current_file_path = file_path
            self._set_dirty(False)
            StateManager().set_last_path("paper_editor_save", file_path)
            self.status_label.setText(f"已保存: {os.path.basename(file_path)}")
        except Exception as exc:
            QMessageBox.critical(self, "错误", f"保存失败:\n{exc}")

    def _write_docx(self, file_path):
        import docx

        document = docx.Document()
        for paragraph_info in self.paragraphs:
            paragraph = document.add_paragraph()
            style_name = paragraph_info.get("style_name") or ""
            if style_name:
                try:
                    paragraph.style = style_name
                except Exception:
                    pass
            alignment = paragraph_info.get("alignment")
            if alignment is not None:
                try:
                    paragraph.alignment = alignment
                except Exception:
                    pass
            paragraph.add_run(sanitize_for_xml(paragraph_info.get("text", "")))

        document.save(file_path)

    def remove_current_paragraph_spaces(self):
        index = self.current_paragraph_index
        if index < 0 or index >= len(self.paragraphs):
            QMessageBox.information(self, "提示", "请先选择一个段落。")
            return

        original_text = self.paragraphs[index].get("text", "")
        original_count = count_spaces(original_text)
        if original_count <= 0:
            self.status_label.setText("当前段落没有可删除的正文空格")
            return

        self.paragraphs[index]["text"] = remove_spaces(original_text)
        self._set_dirty(True)
        self.refresh_paragraph_list(select_index=index)
        self.status_label.setText(f"已删除第 {index + 1} 段中的 {original_count} 个正文空格")

    def remove_all_spaces(self):
        reply = QMessageBox.question(
            self,
            "确认处理",
            "将删除当前文档所有段落中的空格，是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        total_removed = 0
        affected_count = 0
        for paragraph in self.paragraphs:
            space_count = count_spaces(paragraph.get("text", ""))
            if space_count <= 0:
                continue
            paragraph["text"] = remove_spaces(paragraph.get("text", ""))
            total_removed += space_count
            affected_count += 1

        if total_removed <= 0:
            self.status_label.setText("当前文档没有可删除的正文空格")
            return

        self._set_dirty(True)
        self.refresh_paragraph_list(select_index=self.current_paragraph_index)
        QMessageBox.information(
            self,
            "处理完成",
            f"已处理 {affected_count} 个段落，共删除 {total_removed} 个正文空格。\n\n段首缩进和换行已保留。",
        )
        self.status_label.setText(f"已一键删除正文空格，共 {total_removed} 个")

    def jump_to_next_space_paragraph(self):
        if not self.paragraphs:
            return

        start_index = self.current_paragraph_index + 1 if self.current_paragraph_index >= 0 else 0
        for index in range(start_index, len(self.paragraphs)):
            if count_spaces(self.paragraphs[index].get("text", "")) > 0:
                self.paragraph_list.setCurrentRow(index)
                self.status_label.setText(f"已定位到第 {index + 1} 段")
                return

        for index in range(0, start_index):
            if count_spaces(self.paragraphs[index].get("text", "")) > 0:
                self.paragraph_list.setCurrentRow(index)
                self.status_label.setText(f"已回到第 {index + 1} 段")
                return

        self.status_label.setText("没有找到包含空格的段落")
