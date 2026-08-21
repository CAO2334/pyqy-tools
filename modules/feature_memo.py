import datetime
import json
import os
import uuid

import markdown2
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QListWidget,
    QListWidgetItem,
    QLineEdit,
    QTextEdit,
    QTextBrowser,
    QTabWidget,
    QMessageBox,
    QSplitter,
    QComboBox,
)

from .config_manager import DATA_DIR


MEMO_DIR = os.path.join(DATA_DIR, "memos")
MEMO_FILE = os.path.join(MEMO_DIR, "notes.json")
MEMO_BAK_FILE = MEMO_FILE + ".bak"

SORT_UPDATED_DESC = "updated_desc"
SORT_CREATED_DESC = "created_desc"
SORT_TITLE_ASC = "title_asc"


def get_feature():
    return {
        "name": "备忘录",
        "widget": MemoWidget,
        "category": "工具集",
        "icon": "assets/icons/memo.png",
    }


class MemoWidget(QWidget):
    feature_name = "备忘录"

    def __init__(self):
        super().__init__()
        self.notes = []
        self.notes_by_id = {}
        self.current_note_id = None
        self._item_cache = {}
        self._is_loading_note = False
        self._dirty = False
        self._preview_dirty = False

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(450)
        self._save_timer.timeout.connect(self._save_data)

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(120)
        self._filter_timer.timeout.connect(self._refresh_note_list)

        # Markdown 预览防抖，避免用户快速输入时频繁渲染
        self._markdown_timer = QTimer(self)
        self._markdown_timer.setSingleShot(True)
        self._markdown_timer.setInterval(350)
        self._markdown_timer.timeout.connect(self._render_markdown_preview)

        self._setup_ui()
        self._load_data()
        self._refresh_note_list()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._save_timer.isActive():
            self._save_timer.stop()
        if self._filter_timer.isActive():
            self._filter_timer.stop()
        if self._markdown_timer.isActive():
            self._markdown_timer.stop()
        if self._dirty:
            self._save_data()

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
        title = QLabel("备忘录")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        desc = QLabel("支持多备忘录的新增、查看、编辑、删除，自动保存到本地。")
        desc.setStyleSheet("font-size: 13px; color: #666;")
        header_layout.addWidget(title)
        header_layout.addWidget(desc)
        main_layout.addWidget(header)

        toolbar = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索标题、内容或 #标签...")
        self.search_input.textChanged.connect(self._on_filter_changed)
        toolbar.addWidget(self.search_input, 1)

        self.sort_combo = QComboBox()
        self.sort_combo.addItem("按更新时间排序 (最新)", SORT_UPDATED_DESC)
        self.sort_combo.addItem("按创建时间排序 (最新)", SORT_CREATED_DESC)
        self.sort_combo.addItem("按标题排序 (A-Z)", SORT_TITLE_ASC)
        self.sort_combo.currentIndexChanged.connect(lambda _=0: self._refresh_note_list())
        toolbar.addWidget(self.sort_combo)

        self.add_btn = QPushButton("新建")
        self.add_btn.clicked.connect(self._create_note)
        toolbar.addWidget(self.add_btn)

        self.delete_btn = QPushButton("删除")
        self.delete_btn.clicked.connect(self._delete_current_note)
        toolbar.addWidget(self.delete_btn)
        main_layout.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        left_panel = QFrame()
        left_panel.setStyleSheet("QFrame { background: white; border: 1px solid #EAEAEA; border-radius: 10px; }")
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(6, 6, 6, 6)
        left_layout.setSpacing(6)

        self.note_list = QListWidget()
        self.note_list.setFrameShape(QFrame.Shape.NoFrame)
        self.note_list.currentItemChanged.connect(self._on_note_selected)
        left_layout.addWidget(self.note_list)

        right_panel = QFrame()
        right_panel.setStyleSheet(
            """
            QFrame { background: white; border: 1px solid #EAEAEA; border-radius: 10px; }
            QLineEdit, QTextEdit, QTextBrowser {
                border: 1px solid #ddd;
                border-radius: 6px;
                background: #fff;
                padding: 8px;
            }
            QLabel {
                color: #666;
                border: none;
            }
            """
        )
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("标题")
        self.title_edit.textEdited.connect(self._on_note_edited)
        right_layout.addWidget(self.title_edit)

        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("标签（逗号或空格分隔，例如：work, python）")
        self.tags_edit.textEdited.connect(self._on_tags_edited)
        right_layout.addWidget(self.tags_edit)

        self.content_tabs = QTabWidget()

        edit_tab = QWidget()
        edit_layout = QVBoxLayout(edit_tab)
        edit_layout.setContentsMargins(0, 0, 0, 0)
        self.content_edit = QTextEdit()
        self.content_edit.setPlaceholderText("在这里输入备忘内容（支持 Markdown）...")
        self.content_edit.textChanged.connect(self._on_note_edited)
        self.content_edit.textChanged.connect(self._on_content_changed_for_preview)
        edit_layout.addWidget(self.content_edit)

        preview_tab = QWidget()
        preview_layout = QVBoxLayout(preview_tab)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        self.preview_browser = QTextBrowser()
        self.preview_browser.setOpenExternalLinks(True)
        preview_layout.addWidget(self.preview_browser)

        self.content_tabs.addTab(edit_tab, "编辑")
        self.content_tabs.addTab(preview_tab, "预览")
        self.content_tabs.currentChanged.connect(self._on_content_tab_changed)
        right_layout.addWidget(self.content_tabs, 1)

        self.meta_label = QLabel("未选择备忘录")
        self.meta_label.setStyleSheet("font-size: 12px; color: #888;")
        right_layout.addWidget(self.meta_label)

        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 28)
        splitter.setStretchFactor(1, 72)

        main_layout.addWidget(splitter, 1)

        self._set_editor_enabled(False)

    def _set_editor_enabled(self, enabled):
        self.title_edit.setEnabled(enabled)
        self.tags_edit.setEnabled(enabled)
        self.content_edit.setEnabled(enabled)
        self.content_tabs.setEnabled(enabled)
        self.delete_btn.setEnabled(enabled)

    def _load_data(self):
        os.makedirs(MEMO_DIR, exist_ok=True)

        # 读取主文件失败时，自动尝试备份文件，提升容灾能力
        raw = self._load_json_file(MEMO_FILE)
        if raw is None:
            raw = self._load_json_file(MEMO_BAK_FILE)
            if raw is not None:
                QMessageBox.information(self, "备忘录", "主数据文件损坏，已从备份恢复读取。")

        if not isinstance(raw, list):
            raw = []

        loaded_notes = []
        for idx, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            note_id = str(item.get("id") or uuid.uuid4().hex)
            title = str(item.get("title") or f"未命名备忘录 {idx + 1}")
            content = str(item.get("content") or "")
            created_at = str(item.get("created_at") or self._now_str())
            updated_at = str(item.get("updated_at") or created_at)

            raw_tags = item.get("tags", [])
            if isinstance(raw_tags, str):
                tags = self._parse_tags_text(raw_tags)
            elif isinstance(raw_tags, list):
                tags = [str(t).strip() for t in raw_tags if str(t).strip()]
            else:
                tags = []

            loaded_notes.append(
                {
                    "id": note_id,
                    "title": title,
                    "content": content,
                    "tags": tags,
                    "created_at": created_at,
                    "updated_at": updated_at,
                }
            )

        self.notes = loaded_notes
        self.notes_by_id = {n["id"]: n for n in self.notes}

    def _load_json_file(self, path):
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def _save_data(self):
        os.makedirs(MEMO_DIR, exist_ok=True)

        original_exists = os.path.exists(MEMO_FILE)
        backup_made = False

        try:
            # 安全保存流程：先把旧文件变为 .bak，再写入新文件。
            if original_exists:
                if os.path.exists(MEMO_BAK_FILE):
                    os.remove(MEMO_BAK_FILE)
                os.replace(MEMO_FILE, MEMO_BAK_FILE)
                backup_made = True

            with open(MEMO_FILE, "w", encoding="utf-8") as f:
                json.dump(self.notes, f, ensure_ascii=False, indent=2)

            self._dirty = False
        except Exception as e:
            # 写入失败时尽力回滚，确保至少保留上一个有效版本。
            try:
                if os.path.exists(MEMO_FILE):
                    os.remove(MEMO_FILE)
            except Exception:
                pass

            if backup_made and os.path.exists(MEMO_BAK_FILE):
                try:
                    os.replace(MEMO_BAK_FILE, MEMO_FILE)
                except Exception:
                    pass

            QMessageBox.warning(self, "保存失败", f"备忘录保存失败，已尝试恢复备份：{e}")

    def _schedule_save(self):
        self._dirty = True
        self._save_timer.start()

    def _on_filter_changed(self, _text):
        self._filter_timer.start()

    def _on_content_changed_for_preview(self):
        self._preview_dirty = True
        if self.content_tabs.currentIndex() == 1:
            self._markdown_timer.start()

    def _on_content_tab_changed(self, index):
        if index == 1 and self._preview_dirty:
            self._markdown_timer.start()

    def _render_markdown_preview(self):
        self._preview_dirty = False
        md_text = self.content_edit.toPlainText()
        try:
            html = markdown2.markdown(md_text)
        except Exception as e:
            html = f"<pre>Markdown 渲染失败: {e}</pre>"
        self.preview_browser.setHtml(html)

    def _update_current_item_fast(self):
        note = self.notes_by_id.get(self.current_note_id) if self.current_note_id else None
        if not note:
            return False
        filter_text = self.search_input.text().strip().lower()
        sort_mode = self.sort_combo.currentData() if hasattr(self, "sort_combo") else SORT_UPDATED_DESC
        if filter_text or sort_mode != SORT_UPDATED_DESC:
            return False
        item = self._item_cache.get(self.current_note_id)
        if item is None or self.note_list.row(item) == -1:
            return False

        tag_prefix = ""
        if note.get("tags"):
            tag_prefix = "[" + ", ".join(note.get("tags", [])) + "] "
        display_text = f"{tag_prefix}{note.get('title', '未命名')}\n{self._note_summary_text(note)}"
        if item.text() != display_text:
            item.setText(display_text)

        current_row = self.note_list.row(item)
        if current_row > 0:
            moved = self.note_list.takeItem(current_row)
            self.note_list.insertItem(0, moved)
        self.note_list.setCurrentItem(item)
        return True

    def _note_summary_text(self, note):
        content = (note.get("content") or "").replace("\n", " ").strip()
        if len(content) > 28:
            content = content[:28] + "..."
        return content or "（空内容）"

    def _note_tags_text(self, note):
        tags = note.get("tags", []) or []
        return ", ".join(tags)

    def _refresh_note_list(self):
        filter_text = self.search_input.text().strip().lower()
        selected_id = self.current_note_id

        sorted_notes = self._get_sorted_notes()

        visible_notes = []
        for note in sorted_notes:
            if not filter_text or self._matches_filter(note, filter_text):
                visible_notes.append(note)

        self.note_list.setUpdatesEnabled(False)

        desired_ids = []
        for target_row, note in enumerate(visible_notes):
            note_id = note["id"]
            desired_ids.append(note_id)
            item = self._item_cache.get(note_id)

            tag_prefix = ""
            if note.get("tags"):
                tag_prefix = "[" + ", ".join(note.get("tags", [])) + "] "
            display_text = f"{tag_prefix}{note.get('title', '未命名')}\n{self._note_summary_text(note)}"

            if item is None:
                item = QListWidgetItem(display_text)
                item.setData(Qt.ItemDataRole.UserRole, note_id)
                self._item_cache[note_id] = item
            elif item.text() != display_text:
                item.setText(display_text)

            current_row = self.note_list.row(item)
            if current_row == -1:
                self.note_list.insertItem(target_row, item)
            elif current_row != target_row:
                moved = self.note_list.takeItem(current_row)
                self.note_list.insertItem(target_row, moved)

        desired_id_set = set(desired_ids)
        for row in range(self.note_list.count() - 1, -1, -1):
            item = self.note_list.item(row)
            if not item:
                continue
            item_id = item.data(Qt.ItemDataRole.UserRole)
            if item_id not in desired_id_set:
                self.note_list.takeItem(row)

        stale_ids = set(self._item_cache.keys()) - set(self.notes_by_id.keys())
        for stale_id in stale_ids:
            self._item_cache.pop(stale_id, None)

        self.note_list.setUpdatesEnabled(True)

        if selected_id and selected_id in desired_id_set:
            self._select_note_in_list(selected_id)
        elif self.note_list.count() > 0:
            self.note_list.setCurrentRow(0)
        else:
            self.current_note_id = None
            self._set_editor_enabled(False)
            self._is_loading_note = True
            self.title_edit.clear()
            self.tags_edit.clear()
            self.content_edit.clear()
            self.preview_browser.clear()
            self._is_loading_note = False
            self.meta_label.setText("暂无备忘录，点击“新建”创建。")

    def _get_sorted_notes(self):
        sort_mode = self.sort_combo.currentData() if hasattr(self, "sort_combo") else SORT_UPDATED_DESC

        if sort_mode == SORT_CREATED_DESC:
            return sorted(self.notes, key=lambda n: self._parse_time_str(n.get("created_at")), reverse=True)
        if sort_mode == SORT_TITLE_ASC:
            return sorted(self.notes, key=lambda n: str(n.get("title", "")).lower())
        return sorted(self.notes, key=lambda n: self._parse_time_str(n.get("updated_at")), reverse=True)

    def _matches_filter(self, note, filter_text):
        title = str(note.get("title", "")).lower()
        content = str(note.get("content", "")).lower()
        tags = [str(t).lower() for t in (note.get("tags", []) or [])]

        # 保持原有标题/内容搜索体验
        if "#" not in filter_text:
            return filter_text in title or filter_text in content

        tokens = [t.strip() for t in filter_text.split() if t.strip()]
        if not tokens:
            return True

        tag_terms = [t[1:].strip() for t in tokens if t.startswith("#") and len(t) > 1]
        text_terms = [t for t in tokens if not t.startswith("#")]

        for term in tag_terms:
            if not any(term in tg for tg in tags):
                return False

        haystack = f"{title} {content}"
        for term in text_terms:
            if term not in haystack:
                return False

        return bool(tag_terms or text_terms)

    def _select_note_in_list(self, note_id):
        item = self._item_cache.get(note_id)
        if item is not None and self.note_list.row(item) != -1:
            self.note_list.setCurrentItem(item)

    def _create_note(self):
        now = self._now_str()
        note = {
            "id": uuid.uuid4().hex,
            "title": self._generate_new_title(),
            "content": "",
            "tags": [],
            "created_at": now,
            "updated_at": now,
        }
        self.notes.insert(0, note)
        self.notes_by_id[note["id"]] = note
        self._schedule_save()
        self._refresh_note_list()
        self._select_note_in_list(note["id"])

    def _generate_new_title(self):
        base = "新建备忘录"
        used = {n.get("title", "") for n in self.notes}
        if base not in used:
            return base
        idx = 2
        while f"{base} {idx}" in used:
            idx += 1
        return f"{base} {idx}"

    def _delete_current_note(self):
        if not self.current_note_id:
            return
        note = self.notes_by_id.get(self.current_note_id)
        if not note:
            return

        reply = QMessageBox.question(
            self,
            "确认删除",
            f"确定删除备忘录“{note.get('title', '未命名')}”吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.notes = [n for n in self.notes if n.get("id") != self.current_note_id]
        self.notes_by_id.pop(self.current_note_id, None)
        self._item_cache.pop(self.current_note_id, None)
        self.current_note_id = None
        self._schedule_save()
        self._refresh_note_list()

    def _on_note_selected(self, current, _previous):
        if not current:
            return
        note_id = current.data(Qt.ItemDataRole.UserRole)
        note = self.notes_by_id.get(note_id)
        if not note:
            return

        self.current_note_id = note_id
        self._set_editor_enabled(True)
        self._is_loading_note = True
        self.title_edit.setText(note.get("title", ""))
        self.tags_edit.setText(self._note_tags_text(note))
        self.content_edit.setPlainText(note.get("content", ""))
        self._is_loading_note = False
        self._preview_dirty = True
        if self.content_tabs.currentIndex() == 1:
            self._render_markdown_preview()
        self.meta_label.setText(
            f"创建: {note.get('created_at', '-')}   最近更新: {note.get('updated_at', '-')}"
        )

    def _on_note_edited(self):
        if self._is_loading_note or not self.current_note_id:
            return
        note = self.notes_by_id.get(self.current_note_id)
        if not note:
            return

        new_title = self.title_edit.text().strip() or "未命名备忘录"
        new_content = self.content_edit.toPlainText()

        changed = False
        if note.get("title") != new_title:
            note["title"] = new_title
            changed = True
        if note.get("content") != new_content:
            note["content"] = new_content
            changed = True

        if not changed:
            return

        note["updated_at"] = self._now_str()
        self.meta_label.setText(
            f"创建: {note.get('created_at', '-')}   最近更新: {note.get('updated_at', '-')}"
        )
        self._schedule_save()
        if not self._update_current_item_fast():
            self._refresh_note_list()
            self._select_note_in_list(self.current_note_id)

    def _on_tags_edited(self, text):
        if self._is_loading_note or not self.current_note_id:
            return
        note = self.notes_by_id.get(self.current_note_id)
        if not note:
            return

        new_tags = self._parse_tags_text(text)
        if note.get("tags", []) == new_tags:
            return

        note["tags"] = new_tags
        note["updated_at"] = self._now_str()
        self.meta_label.setText(
            f"创建: {note.get('created_at', '-')}   最近更新: {note.get('updated_at', '-')}"
        )
        self._schedule_save()
        if not self._update_current_item_fast():
            self._refresh_note_list()
            self._select_note_in_list(self.current_note_id)

    @staticmethod
    def _parse_tags_text(text):
        raw_parts = str(text or "").replace(",", " ").split()
        out = []
        seen = set()
        for p in raw_parts:
            tag = p.strip().lstrip("#")
            if not tag:
                continue
            key = tag.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(tag)
        return out

    @staticmethod
    def _parse_time_str(text):
        try:
            return datetime.datetime.strptime(str(text), "%Y-%m-%d %H:%M:%S")
        except Exception:
            return datetime.datetime.min

    @staticmethod
    def _now_str():
        return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
