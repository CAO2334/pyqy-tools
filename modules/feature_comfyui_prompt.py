from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QTextEdit,
    QComboBox,
    QMessageBox,
    QSplitter,
    QInputDialog,
    QLineEdit,
    QFormLayout,
)

from .comfyui_prompt_converter import (
    STYLE_PRESETS,
    create_or_update_style_preset,
    delete_style_preset,
    get_all_style_presets,
    get_style_template,
    preview_prompt_sections,
)


def get_feature():
    return {
        "name": "ComfyUI 提示词转换",
        "widget": ComfyuiPromptWidget,
        "category": "工具集",
        "icon": "assets/icons/comfyui_prompt.png",
    }


class ComfyuiPromptWidget(QWidget):
    feature_name = "ComfyUI 提示词转换"

    def __init__(self):
        super().__init__()
        self._setup_ui()
        self._reload_presets()

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(14)

        header = QFrame()
        header.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border: 1px solid #EAEAEA;
                border-radius: 10px;
            }
            QLabel {
                border: none;
                color: #333;
            }
            """
        )
        header_layout = QVBoxLayout(header)
        title = QLabel("ComfyUI 提示词转换")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        desc = QLabel("将结构化提示词转换为 ComfyUI 标准字符串，支持预设、调试预览和自定义前置模板。")
        desc.setStyleSheet("font-size: 13px; color: #666;")
        header_layout.addWidget(title)
        header_layout.addWidget(desc)
        main_layout.addWidget(header)

        preset_bar = QHBoxLayout()
        preset_bar.addWidget(QLabel("前置预设:"))

        self.preset_combo = QComboBox()
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        preset_bar.addWidget(self.preset_combo, 1)

        self.new_preset_btn = QPushButton("新建预设")
        self.new_preset_btn.clicked.connect(self._create_preset)
        preset_bar.addWidget(self.new_preset_btn)

        self.save_preset_btn = QPushButton("保存到预设")
        self.save_preset_btn.clicked.connect(self._save_current_preset)
        preset_bar.addWidget(self.save_preset_btn)

        self.delete_preset_btn = QPushButton("删除预设")
        self.delete_preset_btn.clicked.connect(self._delete_current_preset)
        preset_bar.addWidget(self.delete_preset_btn)

        main_layout.addLayout(preset_bar)

        self.style_template_edit = QLineEdit()
        self.style_template_edit.setPlaceholderText("可直接编辑前置提示词模板；有内容时优先于下拉预设")
        main_layout.addWidget(self.style_template_edit)

        action_bar = QHBoxLayout()
        self.convert_btn = QPushButton("生成 ComfyUI 提示词")
        self.convert_btn.clicked.connect(self._generate_prompt)
        action_bar.addWidget(self.convert_btn)

        self.preview_btn = QPushButton("预览拆分结果")
        self.preview_btn.clicked.connect(self._preview_sections)
        action_bar.addWidget(self.preview_btn)

        self.copy_btn = QPushButton("复制最终结果")
        self.copy_btn.clicked.connect(self._copy_output)
        action_bar.addWidget(self.copy_btn)
        action_bar.addStretch()
        main_layout.addLayout(action_bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        left_panel = QFrame()
        left_panel.setStyleSheet(self._panel_stylesheet())
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)

        left_title = QLabel("结构化输入")
        left_title.setStyleSheet("font-size: 15px; font-weight: bold; color: #444;")
        left_layout.addWidget(left_title)

        self.raw_input_edit = QTextEdit()
        self.raw_input_edit.setPlaceholderText("在这里粘贴 image###...### 结构化提示词")
        left_layout.addWidget(self.raw_input_edit, 1)

        right_splitter = QSplitter(Qt.Orientation.Vertical)
        right_splitter.setChildrenCollapsible(False)

        output_panel = QFrame()
        output_panel.setStyleSheet(self._panel_stylesheet())
        output_layout = QVBoxLayout(output_panel)
        output_layout.setContentsMargins(12, 12, 12, 12)
        output_layout.setSpacing(8)

        output_title = QLabel("ComfyUI 输出")
        output_title.setStyleSheet("font-size: 15px; font-weight: bold; color: #444;")
        output_layout.addWidget(output_title)

        self.output_edit = QTextEdit()
        self.output_edit.setReadOnly(True)
        self.output_edit.setPlaceholderText("转换后的 ComfyUI 提示词会显示在这里")
        self.output_edit.setMinimumHeight(260)
        output_layout.addWidget(self.output_edit, 1)

        preview_panel = QFrame()
        preview_panel.setStyleSheet(self._panel_stylesheet())
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(12, 12, 12, 12)
        preview_layout.setSpacing(8)

        preview_title = QLabel("Section 预览")
        preview_title.setStyleSheet("font-size: 15px; font-weight: bold; color: #444;")
        preview_layout.addWidget(preview_title)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.setSpacing(8)

        self.preview_style_edit = self._create_readonly_preview()
        self.preview_scene_edit = self._create_readonly_preview()
        self.preview_char1_edit = self._create_readonly_preview()
        self.preview_char2_edit = self._create_readonly_preview()
        self.preview_background_edit = self._create_readonly_preview()

        form.addRow("前置模板", self.preview_style_edit)
        form.addRow("Scene", self.preview_scene_edit)
        form.addRow("Character 1", self.preview_char1_edit)
        form.addRow("Character 2", self.preview_char2_edit)
        form.addRow("Background", self.preview_background_edit)
        preview_layout.addLayout(form)

        right_splitter.addWidget(output_panel)
        right_splitter.addWidget(preview_panel)
        right_splitter.setStretchFactor(0, 62)
        right_splitter.setStretchFactor(1, 38)

        splitter.addWidget(left_panel)
        splitter.addWidget(right_splitter)
        splitter.setStretchFactor(0, 48)
        splitter.setStretchFactor(1, 52)

        main_layout.addWidget(splitter, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #777; margin-left: 5px;")
        main_layout.addWidget(self.status_label)

    def _panel_stylesheet(self):
        return (
            """
            QFrame {
                background: white;
                border: 1px solid #EAEAEA;
                border-radius: 10px;
            }
            QTextEdit, QLineEdit {
                border: 1px solid #ddd;
                border-radius: 6px;
                background: #fff;
                padding: 8px;
            }
            QLabel {
                border: none;
            }
            """
        )

    def _create_readonly_preview(self):
        widget = QTextEdit()
        widget.setReadOnly(True)
        widget.setMinimumHeight(74)
        return widget

    def _reload_presets(self, selected_name=None):
        presets = get_all_style_presets()
        current_name = selected_name or self.preset_combo.currentData()

        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        for name in presets.keys():
            if name == "none":
                label = "无前置词（内置）"
            else:
                label = f"{name}（内置）" if name in STYLE_PRESETS else f"{name}（自定义）"
            self.preset_combo.addItem(label, name)

        target_index = self.preset_combo.findData(current_name)
        if target_index < 0:
            target_index = self.preset_combo.findData("default")
        if target_index >= 0:
            self.preset_combo.setCurrentIndex(target_index)
        self.preset_combo.blockSignals(False)
        self._on_preset_changed()

    def _on_preset_changed(self):
        preset_name = self.preset_combo.currentData()
        if not preset_name:
            return
        self.style_template_edit.setText(get_style_template(preset_name=preset_name))
        if preset_name == "none":
            self.style_template_edit.setPlaceholderText("当前为无前置词预设；也可以手动输入临时前置提示词")
        else:
            self.style_template_edit.setPlaceholderText("可直接编辑前置提示词模板；有内容时优先于下拉预设")
        is_builtin = preset_name in STYLE_PRESETS
        self.delete_preset_btn.setEnabled(not is_builtin)
        if preset_name == "none":
            self.status_label.setText("当前预设: 无前置词")
        else:
            self.status_label.setText(f"当前预设: {preset_name}")

    def _create_preset(self):
        preset_name, ok = QInputDialog.getText(self, "新建预设", "请输入新预设名称:")
        if not ok:
            return
        try:
            create_or_update_style_preset(preset_name, self.style_template_edit.text())
            self._reload_presets(selected_name=str(preset_name or "").strip().lower())
            self.status_label.setText(f"已创建预设: {preset_name}")
        except Exception as exc:
            QMessageBox.warning(self, "创建失败", str(exc))

    def _save_current_preset(self):
        current_name = self.preset_combo.currentData()
        preset_name = current_name

        if current_name in STYLE_PRESETS or not current_name:
            preset_name, ok = QInputDialog.getText(
                self,
                "保存到预设",
                "请输入要保存的自定义预设名称:",
                text="" if current_name in STYLE_PRESETS else str(current_name or ""),
            )
            if not ok:
                return

        try:
            create_or_update_style_preset(preset_name, self.style_template_edit.text())
            self._reload_presets(selected_name=str(preset_name or "").strip().lower())
            self.status_label.setText(f"已保存预设: {preset_name}")
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))

    def _delete_current_preset(self):
        preset_name = self.preset_combo.currentData()
        if not preset_name:
            return

        reply = QMessageBox.question(
            self,
            "确认删除",
            f"确定要删除自定义预设“{preset_name}”吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            delete_style_preset(preset_name)
            self._reload_presets(selected_name="default")
            self.status_label.setText(f"已删除预设: {preset_name}")
        except Exception as exc:
            QMessageBox.warning(self, "删除失败", str(exc))

    def _build_preview_data(self):
        return preview_prompt_sections(
            self.raw_input_edit.toPlainText(),
            style_template=self.style_template_edit.text(),
        )

    def _preview_sections(self):
        try:
            preview = self._build_preview_data()
        except Exception as exc:
            QMessageBox.warning(self, "解析失败", str(exc))
            return

        self.preview_style_edit.setPlainText(preview.get("style_template", ""))
        self.preview_scene_edit.setPlainText(preview.get("scene_composition", ""))
        self.preview_char1_edit.setPlainText(preview.get("character_1_prompt", ""))
        self.preview_char2_edit.setPlainText(preview.get("character_2_prompt", ""))
        self.preview_background_edit.setPlainText(preview.get("background_elements", ""))
        self.status_label.setText("Section 预览已更新")

    def _generate_prompt(self):
        try:
            preview = self._build_preview_data()
        except Exception as exc:
            QMessageBox.warning(self, "转换失败", str(exc))
            return

        self.output_edit.setPlainText(preview.get("final_prompt", ""))
        self._preview_sections()
        self.status_label.setText("ComfyUI 提示词已生成")

    def _copy_output(self):
        text = self.output_edit.toPlainText().strip()
        if not text:
            QMessageBox.information(self, "提示", "当前没有可复制的结果。")
            return
        QGuiApplication.clipboard().setText(text)
        self.status_label.setText("最终结果已复制到剪贴板")
