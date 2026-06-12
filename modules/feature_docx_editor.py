import os
import re
import uuid
import traceback
import base64
from io import BytesIO

import datetime
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                             QFileDialog, QTextEdit, QMessageBox, QInputDialog,
                             QColorDialog, QComboBox, QProgressBar, QLabel, QLineEdit, QCheckBox)
from PyQt6.QtGui import QFont, QTextCursor, QImage, QTextDocument, QTextCharFormat, QShortcut, QKeySequence, QPainter, QPen, QColor, QTextTable

from PyQt6.QtCore import Qt, QUrl, QBuffer, QIODevice, QByteArray, QTimer, QThread, pyqtSignal
# from requests.auth import HTTPBasicAuth # Moved inside
import time
from .config_manager import DATA_DIR

# Lazy load docx and requests
from PyQt6.QtCore import QSettings

# --- 新增：清洗非法 XML 字符，防止保存崩溃 ---
def sanitize_for_xml(text):
    """
    深度清洗文本，移除所有 XML 不允许的字符，防止保存崩溃。
    1. 移除 ASCII 控制字符 (0x00-0x1F)，保留 \t, \n, \r
    2. 移除 Unicode 代理对 (Surrogates: 0xD800-0xDFFF) - 常见于复制粘贴的乱码
    3. 移除 Unicode 非字符 (Non-characters: 0xFFFE, 0xFFFF)
    """
    if not text:
        return ""

    # 1. 移除 ASCII 控制字符 (保留 \n \r \t)
    # 0x0b 是垂直制表符 VT, 0x0c 是换页符 FF，这些在 Word XML 中通常是非法的或会导致问题
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)

    # 2. 移除代理区字符 (Surrogates) 和非字符
    # Python 3 的字符串是 Unicode，但在转换为 XML 时，独立的代理对是非法的
    # 这通常能解决 "ValueError: All strings must be XML compatible" 错误
    text = re.sub(r'[\ud800-\udfff\ufffe\uffff]', '', text)

    return text


class StateManager:
    def __init__(self):
        # "MyEditor" 是组织名，"DocxTool" 是应用名，会在注册表或ini中保存配置
        self.settings = QSettings("MyEditor", "DocxTool")

    def get_last_path(self, key, default=""):
        return self.settings.value(key, default)

    def set_last_path(self, key, path):
        if path:
            # 只保存目录路径
            self.settings.setValue(key, os.path.dirname(path))


def show_python_docx_missing(parent=None):
    QMessageBox.warning(
        parent,
        "依赖缺失",
        "未检测到 python-docx 库。\n\n"
        "请在当前 Python 环境中运行：\n"
        "python -m pip install python-docx\n\n"
        "安装后重新打开本工具再导入 .docx 文件。",
    )


def get_feature():
    return {
        'name': 'Docx 编辑器',
        'icon': 'assets/icons/docx_icon.png',  # 假设有一个图标，如果没有会显示默认或空白
        'category': '文件工具',
        'widget': DocxEditorWidget
    }

class PasteableTextEdit(QTextEdit):
    """
    支持直接粘贴图片和拖拽图片的富文本编辑器。
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        # requests 可能未安装，不能让编辑器在初始化时直接崩溃
        try:
            from requests.auth import HTTPBasicAuth
            # 用于缓存不同域名的认证信息，避免重复弹窗
            self.auth_cache = {
                ('http', '127.0.0.1', 8000): HTTPBasicAuth('user', 'password'),
                ('http', 'localhost', 8000): HTTPBasicAuth('user', 'password')
            }
        except Exception:
            self.auth_cache = {}
        # 用固定位置记录保存线，避免 QTextCursor 随编辑漂移
        self.save_mark_position = None
        self._save_mark_flash_until = 0.0

    def clear_save_mark(self):
        self.save_mark_position = None
        self._save_mark_flash_until = 0.0
        self.viewport().update()


    def canInsertFromMimeData(self, source):
        if source.hasImage():
            return True
        return super().canInsertFromMimeData(source)

    def _ensure_paste_starts_at_line_start(self):
        """粘贴前将光标移动到新行行首，避免内容接在当前行中间。"""
        cursor = self.textCursor()
        # 若光标/选区在保存线之前，自动跳到文末，确保新内容不会插到旧保存线之上
        selection_before_mark = cursor.hasSelection() and (
            cursor.selectionStart() <= (self.save_mark_position if self.save_mark_position is not None else -1)
        )
        if self.save_mark_position is not None and (
            cursor.position() <= self.save_mark_position or selection_before_mark
        ):
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.clearSelection()
            self.setTextCursor(cursor)
            cursor = self.textCursor()
        # 有选区时尊重原有替换行为，不额外插入换行
        if cursor.hasSelection():
            return
        if cursor.position() > 0 and cursor.positionInBlock() != 0:
            cursor.insertBlock()
            self.setTextCursor(cursor)

    def insertFromMimeData(self, source):
        try:
            print("=" * 40)
            print("Debug: insertFromMimeData called")
            print(f"Debug: MimeData Formats: {source.formats()}")

            # 统一处理：粘贴内容自动从新行行首开始
            if source and (source.hasText() or source.hasHtml() or source.hasImage() or source.hasUrls()):
                self._ensure_paste_starts_at_line_start()

            # 优先处理图片数据 (单一图片复制的情况)
            if source.hasImage():
                print("Debug: Source has image (Native)")
                image = QImage(source.imageData())
                if not image.isNull():
                    self._insert_image(image)
                    return
            else:
                print("Debug: Source.hasImage() is False")

            # 处理 HTML (网页复制的富文本，可能包含文字+图片)
            if source.hasHtml():
                print("Debug: Source has HTML")
                html = source.html()
                # print(f"Debug: HTML preview: {html[:200]}...")

                # --- 1. 格式清洗 (去除背景色、各种无关样式) ---
                html = re.sub(r'\s+style\s*=\s*("[^"]*"|\'[^\']*\')', '', html, flags=re.IGNORECASE | re.DOTALL)
                html = re.sub(r'\s+class\s*=\s*("[^"]*"|\'[^\']*\')', '', html, flags=re.IGNORECASE | re.DOTALL)
                html = re.sub(r'\s+(bgcolor|text|color|face|size)\s*=\s*("[^"]*"|\'[^\']*\')', '', html, flags=re.IGNORECASE | re.DOTALL)

                # --- 2. 处理 HTML 中的图片 ---

                # 使用更稳健的方式提取 img 标签中的 src
                def replace_img_tag(match):
                    full_tag = match.group(0)

                    # 优先查找懒加载属性 (data-src, data-original, data-url)
                    # 很多现代网页使用懒加载，src 可能只是一个 base64 的占位符
                    real_src = None
                    for attr in ['data-src', 'data-original', 'data-url']:
                        lazy_match = re.search(fr'{attr}\s*=\s*(["\'])(.*?)\1', full_tag, flags=re.IGNORECASE | re.DOTALL)
                        if lazy_match:
                            candidate = lazy_match.group(2)
                            # 简单的过滤：如果 candidate 不是 base64 或者是较长的 URL，则认为是真实地址
                            if candidate and not candidate.startswith("data:image/gif;base64"):
                                real_src = candidate
                                print(f"Debug: Detected lazy loading attribute '{attr}', using value: {real_src}")
                                break

                    # 尝试提取 src 属性（支持双引号和单引号）
                    src_match = re.search(r'src\s*=\s*(["\'])(.*?)\1', full_tag, flags=re.IGNORECASE | re.DOTALL)

                    if not src_match and not real_src:
                        return full_tag # 没有 src 也没有懒加载属性，保持原样

                    # 如果找到了 lazy load 的地址，就用它；否则用 src
                    src = real_src if real_src else src_match.group(2)

                    print(f"Debug: Found image src: {src}")

                    if src.startswith("blob:") or src.startswith("file:"):
                        print("Debug: Skipping blob/file protocol")
                        return full_tag

                    if src.startswith("data:"):
                        try:
                            if ',' in src:
                                _, b64_data = src.split(',', 1)
                                img_data = base64.b64decode(b64_data)
                                image = QImage.fromData(img_data)
                                if not image.isNull():
                                    name = f"image_{uuid.uuid4().hex}.png"
                                    # 必须确保资源添加到当前文档
                                    self.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
                                    width_attr = ""
                                    if image.width() > 600:
                                        width_attr = ' width="600"'
                                    print(f"Debug: Base64 image cached as {name}")
                                    return f'<img src="{name}"{width_attr}>'
                            return ""
                        except Exception as e:
                            print(f"Debug: Base64 error: {e}")
                            return ""

                    # 非 data: 远程图片不在 UI 线程下载，保留原始标签避免粘贴卡死
                    return full_tag

                # 关键修复：确保所有标签都被处理
                # 使用 re.sub 时，如果回调函数耗时较长，或者 html 字符串很长，有时会出现意外行为吗？
                # 通常不会。
                # 但是，如果 replace_img_tag 返回了包含 <img> 的字符串，而正则又是匹配 <img...>，
                # 不会发生递归替换，因为 re.sub 是一次性扫描。

                # 修改正则：
                # 之前的正则 html = re.sub(r'<img\s+[^>]+>', replace_img_tag, html, flags=re.IGNORECASE | re.DOTALL)
                # 这里的 <img\s+[^>]+> 是贪婪匹配吗？ [^>]+ 会匹配到直到最后一个 >。
                # 如果 HTML 里有多个 <img ... > <img ... >，并且它们在一行或者被当做一个块？
                # 比如 <img src="1"> text <img src="2">
                # [^>]+ 会匹配直到遇到 >。
                # 如果有嵌套或者复杂属性，可能匹配不准确。
                # 为了安全，改用非贪婪匹配 [^>]+?

                # 更健壮的正则：匹配 <img ... >，且不包含 > 在属性引号外的情况
                # 但 re 不支持平衡组。
                # 简单的非贪婪匹配应该足够处理绝大多数情况

                print("Debug: Starting regex substitution for images...")
                # 使用findall先看一下有多少个匹配，帮助调试
                matches = re.findall(r'<img\s+[^>]+?>', html, flags=re.IGNORECASE | re.DOTALL)
                print(f"Debug: Found {len(matches)} image tags to process.")

                html = re.sub(r'<img\s+[^>]+?>', replace_img_tag, html, flags=re.IGNORECASE | re.DOTALL)

                print("Debug: Inserting cleaned HTML")
                if re.search(r"<\s*table\b", html, flags=re.IGNORECASE):
                    self._insert_html_with_tables(html)
                else:
                    self.insertHtml(html)
                return

            print("Debug: Delegating to super().insertFromMimeData")
            super().insertFromMimeData(source)

        except Exception as e:
            print(f"CRITICAL ERROR in insertFromMimeData: {e}")
            traceback.print_exc()
            QMessageBox.critical(self, "粘贴错误", f"粘贴时发生错误:\n{str(e)}")
            # super().insertFromMimeData(source)

    def _insert_html_with_tables(self, html):
        """将包含 table 的 HTML 转为 QTextTable，其他节点按 HTML 插入。"""
        try:
            from bs4 import BeautifulSoup
        except Exception:
            self.insertHtml(html)
            return

        soup = BeautifulSoup(html or "", "html.parser")
        container = soup.body if soup.body else soup
        cursor = self.textCursor()
        cursor.beginEditBlock()
        try:
            for node in container.children:
                if getattr(node, "name", None) == "table":
                    self._insert_bs4_table(cursor, node)
                    cursor.insertBlock()
                    continue
                text = str(node)
                if text.strip():
                    cursor.insertHtml(text)
            self.setTextCursor(cursor)
        finally:
            cursor.endEditBlock()

    def _insert_bs4_table(self, cursor, table_tag):
        rows = table_tag.find_all("tr")
        if not rows:
            return

        max_cols = 0
        parsed_rows = []
        for row in rows:
            cells = row.find_all(["td", "th"], recursive=False)
            if not cells:
                cells = row.find_all(["td", "th"])
            parsed_rows.append(cells)
            count = 0
            for cell in cells:
                try:
                    colspan = max(1, int(cell.get("colspan", 1)))
                except Exception:
                    colspan = 1
                count += colspan
            max_cols = max(max_cols, count)

        if max_cols <= 0:
            max_cols = 1

        qtable = cursor.insertTable(len(parsed_rows), max_cols)
        occupied = [[False for _ in range(max_cols)] for _ in range(len(parsed_rows))]

        for r_idx, cells in enumerate(parsed_rows):
            c_idx = 0
            for cell in cells:
                while c_idx < max_cols and occupied[r_idx][c_idx]:
                    c_idx += 1
                if c_idx >= max_cols:
                    break

                try:
                    row_span = max(1, int(cell.get("rowspan", 1)))
                except Exception:
                    row_span = 1
                try:
                    col_span = max(1, int(cell.get("colspan", 1)))
                except Exception:
                    col_span = 1

                row_span = min(row_span, len(parsed_rows) - r_idx)
                col_span = min(col_span, max_cols - c_idx)
                qt_cell = qtable.cellAt(r_idx, c_idx)
                cell_cursor = qt_cell.firstCursorPosition()
                inner_html = "".join(str(x) for x in cell.contents).strip()
                if inner_html:
                    cell_cursor.insertHtml(inner_html)
                else:
                    cell_cursor.insertText(cell.get_text(" ", strip=True))

                if row_span > 1 or col_span > 1:
                    qtable.mergeCells(r_idx, c_idx, row_span, col_span)

                for rr in range(r_idx, r_idx + row_span):
                    for cc in range(c_idx, c_idx + col_span):
                        occupied[rr][cc] = True
                c_idx += col_span

    def _insert_image(self, image):
        """将 QImage 转换为内部资源并插入"""
        # 生成唯一名称
        import uuid
        name = f"image_{uuid.uuid4().hex}.png"

        self.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)

        cursor = self.textCursor()
        image_format = self.document().resource(QTextDocument.ResourceType.ImageResource, QUrl(name))

        # 缩放图片以适应编辑器宽度 (可选，这里简单限制最大宽度)
        if image.width() > 600:
            image = image.scaledToWidth(600, Qt.TransformationMode.SmoothTransformation)
            self.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)

        cursor.insertImage(name)
        # cursor.insertBlock() # 图片后换行

    def update_save_mark(self):
        """记录“最后一行非空内容末尾”为已保存位置，并重绘界面。"""
        doc = self.document()
        block = doc.lastBlock()
        # 从末尾向前找到最后一个包含可见文本的块（忽略纯空白/空行）
        while block.isValid() and not block.text().strip() and block.previous().isValid():
            block = block.previous()

        if block.isValid():
            text = block.text()
            trimmed = len(text.rstrip())
            # block.position() 为块起始位置；+ trimmed 定位到最后可见字符之后
            # 若该块为空，则回退到块起始，避免落在文档虚拟尾分隔符。
            self.save_mark_position = int(block.position() + (trimmed if trimmed > 0 else 0))
        else:
            self.save_mark_position = 0
        # 保存后短暂强制显示一次，便于用户确认“已保存到此”
        self._save_mark_flash_until = time.time() + 2.0

        # 强制触发重绘事件
        self.viewport().update()

    def paintEvent(self, event):
        """重写绘制事件，在文本层之上绘制虚线"""
        # 1. 必须先调用父类方法绘制原本的文本和图片
        super().paintEvent(event)

        # 2. 如果存在保存标记，则绘制虚线
        if self.save_mark_position is not None:
            doc = self.document()
            char_count = doc.characterCount()
            # 简单的防崩溃检查
            if self.save_mark_position < 0 or self.save_mark_position > char_count:
                self.save_mark_position = None
                return
            # 空文档不显示保存线
            if char_count <= 1:
                return

            painter = QPainter(self.viewport())

            # --- 【修改点】改成红色、实线、宽度2，确保你能看见 ---
            pen = QPen(Qt.GlobalColor.red)
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setWidth(2)  # 加粗
            painter.setPen(pen)

            try:
                # 获取光标在当前视图中的几何位置
                mark_cursor = QTextCursor(doc)
                mark_cursor.setPosition(self.save_mark_position)
                rect = self.cursorRect(mark_cursor)

                # 线条画在光标所在行附近，并在越界时改为边缘指示，不再“直接消失”
                viewport_width = self.viewport().width()
                viewport_height = self.viewport().height()
                line_y = rect.bottom()
                if line_y < 2 or line_y > viewport_height - 2:
                    if line_y < 2:
                        line_y = 4
                    else:
                        # 文末保存时 cursorRect 可能在视口外，固定到可见底部
                        line_y = max(2, viewport_height - 8)

                # 绘制横穿整个编辑器的虚线
                painter.drawLine(0, line_y, viewport_width, line_y)

                # 在右侧绘制提示文字
                font = painter.font()
                font.setPointSize(9)
                font.setBold(True)
                painter.setFont(font)
                painter.setPen(Qt.GlobalColor.red)  # 文字也用红色
                painter.drawText(viewport_width - 150, line_y - 4, "--- 草稿已保存至此 ---")

                # 调试打印，如果你在控制台看到这个，说明代码运行了但你可能没看见线
                # print(f"Debug: Drawing line at Y={line_y}")

            except Exception as e:
                print(f"Paint error: {e}")


def save_docx_from_data(data, file_path, progress_callback=None):
    """
    独立函数：将提取的数据保存为 docx 文件 (可在子线程运行)
    增加了 progress_callback 用于更新进度条，增加了字符清洗防止崩溃
    """
    try:
        import docx
        from docx.shared import Pt, RGBColor, Inches
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml.ns import qn

        # 【关键修改】必须用 from ... import ...
        from datetime import datetime

    except ImportError:
        raise ImportError("python-docx module not found")

    doc = docx.Document()
    now = datetime.now()
    doc.core_properties.created = datetime.now()
    doc.core_properties.modified = datetime.now()
    doc.core_properties.last_modified_by = "Docx Editor" # 可选：设置最后修改人
    total_blocks = len(data)

    def append_paragraph_items(paragraph, items):
        for item in items:
            try:  # 单个元素出错不影响整体保存
                if item.get('type') == 'image':
                    img_bytes = None
                    if 'bytes' in item:
                        img_bytes = item['bytes']
                    elif 'qimage' in item:
                        try:
                            qimage = item['qimage']
                            if not qimage.isNull():
                                byte_array = QByteArray()
                                buffer = QBuffer(byte_array)
                                buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                                qimage.save(buffer, 'PNG')
                                img_bytes = bytes(byte_array.data())
                        except Exception as e:
                            print(f"Error encoding image in worker: {e}")

                    if img_bytes:
                        bai = BytesIO(img_bytes)
                        try:
                            paragraph.add_run().add_picture(bai, width=Inches(4.0))
                        except Exception as e:
                            print(f"Error adding picture to docx: {e}")
                elif item.get('type') == 'text':
                    clean_text = sanitize_for_xml(item.get('text', ''))
                    if not clean_text:
                        continue
                    try:
                        run = paragraph.add_run(clean_text)
                        if item.get('bold'):
                            run.bold = True
                        if item.get('italic'):
                            run.italic = True
                        if item.get('underline'):
                            run.underline = True
                        run.font.name = 'SimSun'
                        run._element.rPr.rFonts.set(qn('w:eastAsia'), 'SimSun')
                        if 'color' in item:
                            r, g, b = item['color']
                            run.font.color.rgb = RGBColor(r, g, b)
                    except ValueError as ve:
                        print(f"Warning: Skipped text segment due to XML error: {ve}")
            except Exception as item_err:
                print(f"Skipping invalid item: {item_err}")

    def add_table_from_element(table_element):
        rows = table_element.get('rows', []) if isinstance(table_element, dict) else []
        if not rows:
            doc.add_paragraph("")
            return
        max_cols = 1
        for row in rows:
            col_count = 0
            for cell in row or []:
                if isinstance(cell, dict):
                    col_count += max(1, int(cell.get('colspan', 1)))
                else:
                    col_count += 1
            max_cols = max(max_cols, col_count)

        table = doc.add_table(rows=len(rows), cols=max_cols)
        occupied = [[False for _ in range(max_cols)] for _ in range(len(rows))]
        for r_idx, row in enumerate(rows):
            c_idx = 0
            for cell in row or []:
                while c_idx < max_cols and occupied[r_idx][c_idx]:
                    c_idx += 1
                if c_idx >= max_cols:
                    break
                if not isinstance(cell, dict):
                    occupied[r_idx][c_idx] = True
                    c_idx += 1
                    continue
                row_span = max(1, int(cell.get('rowspan', 1)))
                col_span = max(1, int(cell.get('colspan', 1)))
                row_span = min(row_span, len(rows) - r_idx)
                col_span = min(col_span, max_cols - c_idx)
                text = sanitize_for_xml(str(cell.get('text', '') or ''))
                anchor_cell = table.cell(r_idx, c_idx)
                anchor_cell.text = text
                if row_span > 1 or col_span > 1:
                    target_cell = table.cell(r_idx + row_span - 1, c_idx + col_span - 1)
                    try:
                        anchor_cell.merge(target_cell)
                    except Exception:
                        pass
                for rr in range(r_idx, r_idx + row_span):
                    for cc in range(c_idx, c_idx + col_span):
                        occupied[rr][cc] = True
                c_idx += col_span

    for i, element in enumerate(data):
        if progress_callback and total_blocks > 0:
            progress = int((i / total_blocks) * 90)
            progress_callback.emit(progress)

        if isinstance(element, dict):
            element_type = element.get('type')
            if element_type == 'table':
                add_table_from_element(element)
                continue
            if element_type == 'paragraph':
                paragraph = doc.add_paragraph()
                append_paragraph_items(paragraph, element.get('items', []))
                continue

        # 兼容旧结构：每个元素直接是段落 item 列表
        paragraph = doc.add_paragraph()
        if isinstance(element, list):
            append_paragraph_items(paragraph, element)

    # --- 保存阶段 (90% 到 100%) ---
    if progress_callback: progress_callback.emit(95)
    doc.save(file_path)
    if progress_callback: progress_callback.emit(100)


class DocxSaveWorker(QThread):
    """Docx 保存工作线程"""
    finished = pyqtSignal(bool, str) # success, message_or_path
    progress = pyqtSignal(int)       # 新增：进度信号

    def __init__(self, data, file_path):
        super().__init__()
        self.data = data
        self.file_path = file_path

    def run(self):
        try:
            # 将 progress 信号传给保存函数
            save_docx_from_data(self.data, self.file_path, self.progress)
            self.finished.emit(True, self.file_path)
        except Exception as e:
            msg = str(e)
            print(f"Worker Save Error: {msg}")
            traceback.print_exc()
            self.finished.emit(False, msg)


class ImageLoaderWorker(QThread):
    image_loaded = pyqtSignal(str, object)  # rId, QImage
    finished_loading = pyqtSignal()

    def __init__(self, image_queue):
        super().__init__()
        self.image_queue = image_queue or []
        self._running = True

    def stop(self):
        self._running = False

    def run(self):
        for item in self.image_queue:
            if not self._running:
                break
            try:
                rid = str(item.get("rid", ""))
                blob = item.get("blob", b"")
                if not rid or not blob:
                    continue
                image = QImage.fromData(blob)
                if image.isNull():
                    continue
                self.image_loaded.emit(rid, image)
            except Exception:
                continue
        self.finished_loading.emit()


class DocxEditorWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.current_file_path = None
        self.save_worker = None
        self.manual_save_worker = None
        self.general_save_worker = None
        self.image_loader_worker = None
        self._stopping_image_loader_workers = []
        self._image_loader_generation = 0
        self.next_chapter_number = 1
        self.is_saving = False
        self.last_change_time = time.time()
        self.last_save_time = 0
        self._closing = False

        self._setup_ui()

        # 监听内容变化，用于优化自动保存策略
        self.editor.document().contentsChange.connect(self.on_document_changed)
        self.editor.cursorPositionChanged.connect(self._update_word_count_display)

        # 自动保存定时器
        self.autosave_timer = QTimer(self)
        self.autosave_timer.timeout.connect(self.auto_save_draft)
        self.autosave_timer.start(30000) # 每30秒自动保存一次
        self._progress_hide_timer = QTimer(self)
        self._progress_hide_timer.setSingleShot(True)
        self._progress_hide_timer.timeout.connect(self._hide_progress_bar_safe)
        self._status_ready_timer = QTimer(self)
        self._status_ready_timer.setSingleShot(True)
        self._status_ready_timer.timeout.connect(self._set_ready_status_safe)

        # 尝试加载上次的草稿
        self.load_autosave_draft()

        self._ensure_python_docx_available()

    def _ensure_python_docx_available(self, show_message=True):
        try:
            import docx
            return True
        except ImportError:
            if show_message:
                show_python_docx_missing(self)
            return False

    def hideEvent(self, event):
        """仅在主窗口被隐藏（如最小化到托盘）时暂停后台任务。"""
        super().hideEvent(event)
        top_window = self.window()
        # 模块切换也会触发 hideEvent；此时主窗口仍可见，不应停止任务。
        if top_window is not None and not top_window.isVisible():
            if hasattr(self, 'autosave_timer'):
                self.autosave_timer.stop()
            self._stop_image_loader_worker()

    def showEvent(self, event):
        """显示时恢复自动保存定时器。"""
        super().showEvent(event)
        if hasattr(self, 'autosave_timer'):
            self.autosave_timer.start(30000)

    def closeEvent(self, event):
        """关闭时尽量清理后台任务，避免窗口长时间卡在关闭状态。"""
        self._closing = True
        try:
            if hasattr(self, "autosave_timer") and self.autosave_timer is not None:
                self.autosave_timer.stop()
            if hasattr(self, "_progress_hide_timer"):
                self._progress_hide_timer.stop()
            if hasattr(self, "_status_ready_timer"):
                self._status_ready_timer.stop()
            self._stop_image_loader_worker(wait_ms=100)
            for worker_name in ("save_worker", "manual_save_worker", "general_save_worker"):
                worker = getattr(self, worker_name, None)
                if worker and worker.isRunning():
                    try:
                        worker.finished.disconnect()
                    except Exception:
                        pass
                    try:
                        worker.progress.disconnect()
                    except Exception:
                        pass
        except Exception:
            pass
        super().closeEvent(event)

    def _hide_progress_bar_safe(self):
        if self._closing:
            return
        self.progress_bar.hide()

    def _set_ready_status_safe(self):
        if self._closing or self.is_saving:
            return
        self.status_label.setText("就绪")

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        # --- 工具栏 ---
        toolbar_widget = QWidget() # 使用一个容器来包裹工具栏，方便设置背景
        toolbar_widget.setStyleSheet("""
            QWidget {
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
            QComboBox {
                border: 1px solid #d0d0d0;
                border-radius: 4px;
                padding: 3px;
                background: white;
            }
        """)
        toolbar = QHBoxLayout(toolbar_widget)
        toolbar.setContentsMargins(10, 5, 10, 5) # 内部边距

        # 文件操作
        btn_new = QPushButton("新建")
        btn_new.clicked.connect(self.new_docx)
        toolbar.addWidget(btn_new)

        btn_open = QPushButton("导入")
        btn_open.clicked.connect(self.open_docx)
        toolbar.addWidget(btn_open)

        btn_save = QPushButton("导出")
        btn_save.clicked.connect(self.save_docx)
        toolbar.addWidget(btn_save)

        btn_delete_text = QPushButton("批量删除")
        btn_delete_text.clicked.connect(self.batch_delete_text)
        toolbar.addWidget(btn_delete_text)

        btn_find_replace = QPushButton("查找替换")
        btn_find_replace.clicked.connect(self.show_find_replace_panel)
        toolbar.addWidget(btn_find_replace)

        btn_insert_table = QPushButton("插入表格")
        btn_insert_table.clicked.connect(self.insert_table)
        toolbar.addWidget(btn_insert_table)

        btn_insert_chapter = QPushButton("插入章节")
        btn_insert_chapter.clicked.connect(self.insert_chapter_heading)
        toolbar.addWidget(btn_insert_chapter)

        # 手动保存草稿按钮
        btn_save_draft = QPushButton("💾 保存草稿")
        btn_save_draft.setToolTip("立即保存当前内容到草稿文件 (Ctrl+S)")
        btn_save_draft.setStyleSheet("""
            QPushButton {
                background-color: #4CAF50;
                color: white;
                border: none;
                padding: 5px 12px;
                border-radius: 4px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #45a049;
            }
            QPushButton:pressed {
                background-color: #3d8b40;
            }
        """)
        btn_save_draft.clicked.connect(self.manual_save_draft)
        toolbar.addWidget(btn_save_draft)

        toolbar.addSpacing(20)

        # 格式操作
        self.font_combo = QComboBox()
        self.font_combo.addItems(["Microsoft YaHei", "SimSun", "Arial", "Times New Roman"])
        self.font_combo.setFixedWidth(150) # 稍微宽一点
        self.font_combo.currentTextChanged.connect(self.set_font_family)
        toolbar.addWidget(self.font_combo)

        btn_bold = QPushButton("B")
        btn_bold.setFixedWidth(30)
        btn_bold.setToolTip("加粗 (Bold)")
        btn_bold.setStyleSheet("font-weight: bold; font-family: Serif;") # 特殊样式保留
        btn_bold.clicked.connect(self.toggle_bold)
        toolbar.addWidget(btn_bold)

        btn_italic = QPushButton("I")
        btn_italic.setFixedWidth(30)
        btn_italic.setToolTip("斜体 (Italic)")
        btn_italic.setStyleSheet("font-style: italic; font-family: Serif;")
        btn_italic.clicked.connect(self.toggle_italic)
        toolbar.addWidget(btn_italic)

        btn_color = QPushButton("A") # 颜色按钮改成 A 字符
        btn_color.setFixedWidth(30)
        btn_color.setToolTip("字体颜色 (Color)")
        btn_color.setStyleSheet("color: red; font-weight: bold;")
        btn_color.clicked.connect(self.select_color)
        toolbar.addWidget(btn_color)

        toolbar.addStretch()
        layout.addWidget(toolbar_widget) # 添加新的容器而不是直接添加布局

        # --- 编辑器 ---
        # 使用自定义的 PasteableTextEdit 替换普通的 QTextEdit
        self.editor = PasteableTextEdit()

        # 修正字体设置：移除原本单 font-family 的限制，使用 generic-family
        # 并明确设置字体对象
        self.editor.setStyleSheet("""
            QTextEdit {
                background-color: white;
                border: 1px solid #E0E0E0;
                border-radius: 6px;
                padding: 15px;
                font-family: "Microsoft YaHei", "Segoe UI"; 
                font-size: 14px;
                line-height: 1.6;
                selection-background-color: #b3d7ff;
            }
        """)

        # 显式设置一个中文字体列表
        font = QFont("Microsoft YaHei")
        font.setStyleHint(QFont.StyleHint.SansSerif)
        # 尝试设置回退 (Qt6 处理 font falback 较好，但 Explicit is better)
        font.setFamilies(["Microsoft YaHei", "SimHei", "SimSun", "Segoe UI", "Arial"])
        font.setPointSize(11)
        self.editor.setFont(font)

        layout.addWidget(self.editor)
        self.progress_container = QWidget()
        progress_layout = QHBoxLayout(self.progress_container)
        progress_layout.setContentsMargins(0, 0, 0, 0)

        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #666; font-size: 12px;")
        self.word_count_label = QLabel("总字数: 0 | 选中: 0")
        self.word_count_label.setStyleSheet("color: #666; font-size: 12px;")

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFixedHeight(15)
        self.progress_bar.hide()  # 默认隐藏

        progress_layout.addWidget(self.status_label)
        progress_layout.addStretch()
        progress_layout.addWidget(self.word_count_label)
        progress_layout.addWidget(self.progress_bar)
        layout.addWidget(self.progress_container)

        self._create_find_replace_panel()

        # --- 快捷键 ---
        save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        save_shortcut.activated.connect(self.quick_save)
        find_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        find_shortcut.activated.connect(self.show_find_replace_panel)
        self._update_word_count_display()

    def set_font_family(self, family):
        self.editor.setFontFamily(family)
        self.editor.setFocus()

    def toggle_bold(self):
        fmt = QTextCharFormat()
        weight = self.editor.fontWeight()
        fmt.setFontWeight(QFont.Weight.Bold if weight != QFont.Weight.Bold else QFont.Weight.Normal)
        self.editor.mergeCurrentCharFormat(fmt)
        self.editor.setFocus()

    def toggle_italic(self):
        fmt = QTextCharFormat()
        italic = self.editor.fontItalic()
        fmt.setFontItalic(not italic)
        self.editor.mergeCurrentCharFormat(fmt)
        self.editor.setFocus()

    def select_color(self):
        color = QColorDialog.getColor()
        if color.isValid():
            self.editor.setTextColor(color)
        self.editor.setFocus()

    def _create_find_replace_panel(self):
        self.find_replace_panel = QWidget(self, Qt.WindowType.Tool)
        self.find_replace_panel.setWindowTitle("查找与替换")
        self.find_replace_panel.setMinimumWidth(420)

        panel_layout = QVBoxLayout(self.find_replace_panel)
        panel_layout.setContentsMargins(10, 10, 10, 10)
        panel_layout.setSpacing(8)

        row_find = QHBoxLayout()
        row_find.addWidget(QLabel("查找:"))
        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("输入要查找的文本")
        row_find.addWidget(self.find_input, 1)
        panel_layout.addLayout(row_find)

        row_replace = QHBoxLayout()
        row_replace.addWidget(QLabel("替换为:"))
        self.replace_input = QLineEdit()
        self.replace_input.setPlaceholderText("输入替换文本")
        row_replace.addWidget(self.replace_input, 1)
        panel_layout.addLayout(row_replace)

        row_options = QHBoxLayout()
        self.case_sensitive_chk = QCheckBox("区分大小写")
        self.whole_word_chk = QCheckBox("全词匹配")
        row_options.addWidget(self.case_sensitive_chk)
        row_options.addWidget(self.whole_word_chk)
        row_options.addStretch()
        panel_layout.addLayout(row_options)

        row_actions = QHBoxLayout()
        self.find_next_btn = QPushButton("查找下一个")
        self.find_next_btn.clicked.connect(self.find_next)
        row_actions.addWidget(self.find_next_btn)

        self.replace_btn = QPushButton("替换")
        self.replace_btn.clicked.connect(self.replace_current)
        row_actions.addWidget(self.replace_btn)

        self.replace_all_btn = QPushButton("全部替换")
        self.replace_all_btn.clicked.connect(self.replace_all)
        row_actions.addWidget(self.replace_all_btn)
        panel_layout.addLayout(row_actions)

        self.find_input.returnPressed.connect(self.find_next)
        self.replace_input.returnPressed.connect(self.replace_current)

    def show_find_replace_panel(self):
        if not hasattr(self, "find_replace_panel"):
            return
        if not self.find_replace_panel.isVisible():
            pos = self.mapToGlobal(self.rect().topRight())
            self.find_replace_panel.move(pos.x() - self.find_replace_panel.width() - 20, pos.y() + 60)
        self.find_replace_panel.show()
        self.find_replace_panel.raise_()
        self.find_replace_panel.activateWindow()
        self.find_input.setFocus()
        self.find_input.selectAll()

    def _build_find_flags(self):
        flags = QTextDocument.FindFlag(0)
        if self.case_sensitive_chk.isChecked():
            flags |= QTextDocument.FindFlag.FindCaseSensitively
        if self.whole_word_chk.isChecked():
            flags |= QTextDocument.FindFlag.FindWholeWords
        return flags

    def find_next(self):
        target = self.find_input.text()
        if not target:
            self.status_label.setText("请输入查找内容")
            return False

        flags = self._build_find_flags()
        found = self.editor.find(target, flags)
        if not found:
            cursor = self.editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            self.editor.setTextCursor(cursor)
            found = self.editor.find(target, flags)

        if found:
            self.status_label.setText("已定位到下一个匹配项")
            return True

        self.status_label.setText("未找到匹配项")
        return False

    def replace_current(self):
        target = self.find_input.text()
        if not target:
            self.status_label.setText("请输入查找内容")
            return

        cursor = self.editor.textCursor()
        selected = cursor.selectedText()
        is_match = False
        if selected:
            if self.case_sensitive_chk.isChecked():
                is_match = (selected == target)
            else:
                is_match = (selected.lower() == target.lower())
            if self.whole_word_chk.isChecked():
                is_match = is_match and (selected.strip() == selected)

        if not is_match:
            if not self.find_next():
                return
            cursor = self.editor.textCursor()
            selected = cursor.selectedText()
            if self.case_sensitive_chk.isChecked():
                is_match = (selected == target)
            else:
                is_match = (selected.lower() == target.lower())

        if is_match:
            cursor.insertText(self.replace_input.text())
            self.editor.setTextCursor(cursor)
            self.status_label.setText("已替换当前匹配项")
            self.find_next()
        else:
            self.status_label.setText("当前选中内容与查找内容不匹配")

    def replace_all(self):
        target = self.find_input.text()
        if not target:
            self.status_label.setText("请输入查找内容")
            return

        replacement = self.replace_input.text()
        flags = self._build_find_flags()
        doc = self.editor.document()
        count = 0

        edit_cursor = self.editor.textCursor()
        edit_cursor.beginEditBlock()
        try:
            cursor = doc.find(target, 0, flags)
            while not cursor.isNull():
                cursor.insertText(replacement)
                count += 1
                cursor = doc.find(target, cursor.position(), flags)
        finally:
            edit_cursor.endEditBlock()

        self.status_label.setText(f"全部替换完成，共 {count} 处")

    @staticmethod
    def _rid_resource_url(rid):
        return QUrl(f"doc-rid://{rid}")

    def _build_placeholder_image(self):
        image = QImage(180, 32, QImage.Format.Format_ARGB32)
        image.fill(QColor(244, 244, 244))
        painter = QPainter(image)
        painter.setPen(QPen(QColor(180, 180, 180)))
        painter.drawRect(0, 0, image.width() - 1, image.height() - 1)
        painter.setPen(QPen(QColor(120, 120, 120)))
        painter.drawText(image.rect(), Qt.AlignmentFlag.AlignCenter, "图片加载中...")
        painter.end()
        return image

    def _stop_image_loader_worker(self, wait_ms=500):
        worker = self.image_loader_worker
        self.image_loader_worker = None
        self._image_loader_generation += 1
        if worker is None:
            return

        try:
            worker.image_loaded.disconnect()
        except Exception:
            pass
        try:
            worker.finished_loading.disconnect()
        except Exception:
            pass
        try:
            worker.finished.disconnect()
        except Exception:
            pass

        try:
            if worker.isRunning():
                worker.stop()
                if not worker.wait(wait_ms):
                    self._stopping_image_loader_workers.append(worker)
                    try:
                        worker.finished.connect(
                            lambda w=worker: self._release_stopped_image_loader_worker(w)
                        )
                    except RuntimeError:
                        pass
                    try:
                        worker.finished.connect(worker.deleteLater)
                    except RuntimeError:
                        pass
                    return
        except RuntimeError:
            # Qt may already have deleted the C++ object while Python still has
            # a stale wrapper. Treat it as stopped.
            pass

        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _release_stopped_image_loader_worker(self, worker):
        try:
            self._stopping_image_loader_workers.remove(worker)
        except ValueError:
            pass

    def _start_async_image_loading(self, image_queue):
        self._stop_image_loader_worker()

        if not image_queue:
            return

        self._image_loader_generation += 1
        generation = self._image_loader_generation
        worker = ImageLoaderWorker(image_queue)
        self.image_loader_worker = worker
        worker.image_loaded.connect(
            lambda rid, qimage, gen=generation: self._on_async_image_loaded(gen, rid, qimage)
        )
        worker.finished_loading.connect(
            lambda gen=generation: self._on_async_image_finished(gen)
        )
        worker.finished.connect(
            lambda gen=generation, w=worker: self._on_image_loader_thread_finished(gen, w)
        )
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_image_loader_thread_finished(self, generation, worker):
        if generation == self._image_loader_generation and self.image_loader_worker is worker:
            self.image_loader_worker = None

    def _on_async_image_loaded(self, generation, rid, qimage):
        if self._closing or generation != self._image_loader_generation:
            return
        if not rid or qimage is None:
            return
        resource_url = self._rid_resource_url(rid)
        if not qimage.isNull() and qimage.width() > 600:
            qimage = qimage.scaledToWidth(600, Qt.TransformationMode.SmoothTransformation)
        self.editor.document().addResource(QTextDocument.ResourceType.ImageResource, resource_url, qimage)
        self.editor.document().markContentsDirty(0, self.editor.document().characterCount())
        self.editor.viewport().update()

    def _on_async_image_finished(self, generation):
        if self._closing or generation != self._image_loader_generation:
            return
        self.status_label.setText("文档加载完成（图片已异步填充）")

    @staticmethod
    def _count_visible_chars(text):
        if not text:
            return 0
        cleaned = str(text).replace("\u2029", "\n").replace("\ufffc", "")
        cleaned = re.sub(r"\s+", "", cleaned)
        return len(cleaned)

    @staticmethod
    def _int_to_cn(num):
        digits = "零一二三四五六七八九"
        units = ["", "十", "百", "千"]
        if num <= 0:
            return "零"
        if num < 10:
            return digits[num]
        if num < 10000:
            s = str(num)
            out = []
            for idx, ch in enumerate(s):
                n = int(ch)
                unit_idx = len(s) - idx - 1
                if n == 0:
                    if out and out[-1] != "零":
                        out.append("零")
                else:
                    out.append(digits[n] + units[unit_idx])
            result = "".join(out).rstrip("零")
            result = result.replace("一十", "十")
            result = re.sub(r"零+", "零", result)
            return result
        return str(num)

    def _update_word_count_display(self):
        if not hasattr(self, "editor") or not hasattr(self, "word_count_label"):
            return
        total_text = self.editor.toPlainText()
        total_count = self._count_visible_chars(total_text)
        selected_text = self.editor.textCursor().selectedText()
        selected_count = self._count_visible_chars(selected_text)
        self.word_count_label.setText(f"总字数: {total_count} | 选中: {selected_count}")

    def _sync_chapter_counter_from_document(self):
        text = self.editor.toPlainText()
        if not text:
            self.next_chapter_number = 1
            return
        max_num = 0
        for m in re.finditer(r"第\s*([0-9]+)\s*章", text):
            try:
                max_num = max(max_num, int(m.group(1)))
            except Exception:
                pass
        cn_map = {
            "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
            "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
        }

        def cn_to_int(cn):
            cn = cn.strip()
            if not cn:
                return 0
            if "十" not in cn and all(ch in cn_map for ch in cn):
                val = 0
                for ch in cn:
                    val = val * 10 + cn_map[ch]
                return val
            total = 0
            if "十" in cn:
                parts = cn.split("十", 1)
                left = parts[0]
                right = parts[1] if len(parts) > 1 else ""
                tens = cn_map.get(left, 1) if left else 1
                ones = cn_map.get(right, 0) if right else 0
                total = tens * 10 + ones
            return total

        for m in re.finditer(r"第\s*([零〇一二两三四五六七八九十]+)\s*章", text):
            max_num = max(max_num, cn_to_int(m.group(1)))
        self.next_chapter_number = max_num + 1 if max_num > 0 else 1

    def insert_chapter_heading(self):
        cursor = self.editor.textCursor()
        chapter_title = f"第{self._int_to_cn(self.next_chapter_number)}章"
        cursor.beginEditBlock()
        try:
            if cursor.positionInBlock() != 0:
                cursor.insertBlock()
            cursor.insertText(chapter_title)
            cursor.insertBlock()
        finally:
            cursor.endEditBlock()
        self.editor.setTextCursor(cursor)
        self.editor.setFocus()
        self.next_chapter_number += 1
        self.status_label.setText(f"已插入: {chapter_title}")
        self._update_word_count_display()

    def clear_editor(self):
        self.editor.clear()
        self.editor.clear_save_mark()
        self.current_file_path = None
        self.next_chapter_number = 1
        self._update_word_count_display()

    def batch_delete_text(self):
        """批量删除指定文本"""
        text, ok = QInputDialog.getText(self, "批量删除", "请输入要删除的文本:")
        if ok and text:
            cursor = self.editor.textCursor()
            cursor.beginEditBlock()

            doc = self.editor.document()
            search_cursor = QTextCursor(doc)
            search_cursor.movePosition(QTextCursor.MoveOperation.Start)

            count = 0
            while True:
                search_cursor = doc.find(text, search_cursor)
                if search_cursor.isNull():
                    break
                search_cursor.removeSelectedText()
                count += 1

            cursor.endEditBlock()
            QMessageBox.information(self, "完成", f"已删除 {count} 处匹配文本。")

    def insert_table(self):
        rows, ok = QInputDialog.getInt(self, "插入表格", "行数:", 2, 1, 100, 1)
        if not ok:
            return
        cols, ok = QInputDialog.getInt(self, "插入表格", "列数:", 2, 1, 50, 1)
        if not ok:
            return
        cursor = self.editor.textCursor()
        cursor.insertTable(rows, cols)
        self.editor.setTextCursor(cursor)
        self.editor.setFocus()

    def get_draft_path(self):
        old_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "temp_draft.docx")
        new_path = os.path.join(DATA_DIR, "temp_draft.docx")

        # 迁移旧文件
        if os.path.exists(old_path) and not os.path.exists(new_path):
            try:
                import shutil
                shutil.move(old_path, new_path)
            except Exception as e:
                print(f"Error moving draft: {e}")

        return new_path

    @staticmethod
    def _safe_dialog_dir(path_text):
        text = str(path_text or "").strip()
        if not text:
            return ""
        if os.path.isfile(text):
            return os.path.dirname(text)
        if os.path.isdir(text):
            return text
        return ""

    def extract_document_data(self):
        """
        从 QTextDocument 提取所有需要保存的数据结构
        返回: list[{"type":"paragraph","items":[...] } | {"type":"table","rows":[...]}]
        """
        document = self.editor.document()
        extracted_data = []
        root_frame = document.rootFrame()
        it = root_frame.begin()

        while not it.atEnd():
            child_frame = it.currentFrame()
            if child_frame and child_frame is not root_frame and isinstance(child_frame, QTextTable):
                extracted_data.append(self._extract_qtext_table(child_frame))
                it += 1
                continue

            block = it.currentBlock()
            if block.isValid():
                extracted_data.append({
                    "type": "paragraph",
                    "items": self._extract_block_items(document, block),
                })
            it += 1

        # 兼容：空文档时至少返回一个空段落
        if not extracted_data:
            extracted_data.append({"type": "paragraph", "items": []})
        return extracted_data

    def _extract_block_items(self, document, block):
        block_items = []
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid():
                char_format = fragment.charFormat()
                if char_format.isImageFormat():
                    img_fmt = char_format.toImageFormat()
                    name = img_fmt.name()
                    try:
                        image_variant = document.resource(QTextDocument.ResourceType.ImageResource, QUrl(name))
                        if image_variant:
                            qimage = QImage(image_variant)
                            if not qimage.isNull():
                                block_items.append({
                                    'type': 'image',
                                    'qimage': qimage.copy(),
                                })
                    except Exception as e:
                        print(f"Error extracting image {name}: {e}")
                else:
                    text = fragment.text().replace('\ufffc', '')
                    if text:
                        font = char_format.font()
                        item = {
                            'type': 'text',
                            'text': text,
                            'bold': font.bold(),
                            'italic': font.italic(),
                            'underline': font.underline(),
                        }
                        foreground = char_format.foreground().color()
                        if foreground.isValid() and foreground != Qt.GlobalColor.black:
                            item['color'] = (foreground.red(), foreground.green(), foreground.blue())
                        block_items.append(item)
            iterator += 1
        return block_items

    def _extract_qtext_table(self, table):
        rows_data = []
        for r_idx in range(table.rows()):
            row_data = []
            for c_idx in range(table.columns()):
                cell = table.cellAt(r_idx, c_idx)
                if cell.row() != r_idx or cell.column() != c_idx:
                    row_data.append(None)
                    continue
                text_cursor = cell.firstCursorPosition()
                text_cursor.setPosition(
                    cell.lastCursorPosition().position(),
                    QTextCursor.MoveMode.KeepAnchor,
                )
                text = text_cursor.selectedText().replace("\u2029", "\n").replace("\ufffc", "").strip()
                row_data.append({
                    "text": text,
                    "rowspan": max(1, cell.rowSpan()),
                    "colspan": max(1, cell.columnSpan()),
                })
            rows_data.append(row_data)
        return {"type": "table", "rows": rows_data}

    def auto_save_draft(self):
        """静默自动保存草稿 (异步)"""
        if self._closing:
            return
        top_window = self.window()
        # 主窗口隐藏到托盘时不进行自动保存。
        if top_window is not None and not top_window.isVisible():
            return
        if not self._ensure_python_docx_available(show_message=False):
            return

        # 防重入检查
        if self.is_saving:
            return

        # 变更检查
        if self.last_change_time <= self.last_save_time:
            return

        if self.editor.document().isModified():
            try:
                self.is_saving = True  # 标记开始保存

                # --- 修改点 1: 显示进度条并设置状态 ---
                self.status_label.setText("正在自动保存...")
                self.progress_bar.setValue(0)
                self.progress_bar.show()

                draft_path = self.get_draft_path()
                doc_data = self.extract_document_data()

                self.save_worker = DocxSaveWorker(doc_data, draft_path)

                # --- 修改点 2: 连接 worker 的进度信号到进度条 ---
                self.save_worker.progress.connect(self.progress_bar.setValue)

                self.save_worker.finished.connect(self.on_auto_save_finished)
                self.save_worker.finished.connect(self.save_worker.deleteLater)

                self.save_worker.start()

                self.current_attempt_save_time = time.time()

            except Exception as e:
                print(f"Debug: Auto-save setup failed: {e}")
                self.is_saving = False
                self.progress_bar.hide()  # 出错隐藏

    def on_auto_save_finished(self, success, msg):
        if self._closing:
            return
        self.is_saving = False  # 标记保存结束

        if success:
            print(f"Debug: Auto-saved to {msg} (Async)")
            if hasattr(self, 'current_attempt_save_time'):
                self.last_save_time = self.current_attempt_save_time

            # --- 修改点 1: 更新编辑器里的虚线位置 ---
            self.editor.update_save_mark()

            # --- 修改点 2: 更新状态栏 ---
            self.status_label.setText("自动保存完成")
            self.progress_bar.setValue(100)
        else:
            print(f"Debug: Auto-save worker failed: {msg}")
            self.status_label.setText("自动保存失败")

        # --- 修改点 3: 延迟 1.5 秒后隐藏进度条，避免闪烁 ---
        self._progress_hide_timer.start(1500)
        self._status_ready_timer.start(1500)

    def manual_save_draft(self):
        """手动保存草稿，带用户反馈"""
        if not self._ensure_python_docx_available():
            return

        if self.is_saving:
            QMessageBox.information(self, "提示", "正在保存中，请稍候...")
            return

        try:
            self.is_saving = True
            # 显示进度条
            self.status_label.setText("正在保存草稿...")
            self.progress_bar.setValue(0)
            self.progress_bar.show()

            draft_path = self.get_draft_path()
            doc_data = self.extract_document_data()

            self.manual_save_worker = DocxSaveWorker(doc_data, draft_path)

            # 连接进度信号
            self.manual_save_worker.progress.connect(self.progress_bar.setValue)

            self.manual_save_worker.finished.connect(self._on_manual_save_finished)
            self.manual_save_worker.finished.connect(self.manual_save_worker.deleteLater)
            self.manual_save_worker.start()

        except Exception as e:
            self.is_saving = False
            self.progress_bar.hide()
            QMessageBox.critical(self, "保存失败", f"无法保存草稿:\n{e}")

    def _on_manual_save_finished(self, success, msg):
        """手动保存完成回调"""
        if self._closing:
            return
        self.is_saving = False
        # 延迟 1 秒隐藏进度条
        self._progress_hide_timer.start(1000)

        if success:
            self.last_save_time = time.time()

            # --- 【核心修复】手动保存成功后，也要更新虚线 ---
            self.editor.update_save_mark()

            self.status_label.setText("草稿保存成功")
            QMessageBox.information(self, "保存成功", f"草稿已保存到:\n{msg}")
        else:
            self.status_label.setText("保存失败")
            QMessageBox.critical(self, "保存失败", f"保存草稿时出错:\n{msg}")

    def on_document_changed(self):
        self.last_change_time = time.time()
        self._update_word_count_display()

    def load_autosave_draft(self):
        """加载自动保存的草稿"""
        if not self._ensure_python_docx_available(show_message=False):
            return

        draft_path = self.get_draft_path()
        if os.path.exists(draft_path):
            try:
                # 复用 open_docx 的逻辑，稍微修改一下让它接受路径参数
                self.load_docx_from_path(draft_path)
                print(f"Debug: Loaded draft from {draft_path}")
            except Exception as e:
                print(f"Debug: Failed to load draft: {e}")

    # 将原来的 open_docx 逻辑拆分，以便复用
    def load_docx_from_path(self, file_path):
        try:
            import docx
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            from docx.text.paragraph import Paragraph
            from docx.table import Table
        except ImportError:
            show_python_docx_missing(self)
            return

        self._stop_image_loader_worker()

        doc = docx.Document(file_path)
        old_undo_enabled = self.editor.isUndoRedoEnabled()
        self.editor.blockSignals(True)
        self.editor.setUpdatesEnabled(False)
        self.editor.setUndoRedoEnabled(False)
        self.editor.clear()
        # 注意：如果是加载草稿，我们不设置 current_file_path，这样用户点击保存时仍会提示另存为
        # 除非是真正的 open_docx 用户手动选择的文件

        try:
            image_parts = {}
            for rel in doc.part.rels.values():
                if "image" in rel.target_ref:
                    image_parts[rel.rId] = rel.target_part
            image_queue = []
            queued_rids = set()

            namespaces = {
                'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main',
                'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
                'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
                'v': 'urn:schemas-microsoft-com:vml'
            }
            cursor = self.editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start)

            table_idx = 0
            for child in doc.element.body.iterchildren():
                tag = str(child.tag).lower()
                if tag.endswith("}p"):
                    para = Paragraph(child, doc)
                    self._insert_docx_paragraph(
                        cursor,
                        para,
                        namespaces,
                        image_parts,
                        WD_ALIGN_PARAGRAPH,
                        image_queue,
                        queued_rids,
                    )
                    cursor.insertBlock()
                elif tag.endswith("}tbl"):
                    if table_idx < len(doc.tables):
                        table = doc.tables[table_idx]
                    else:
                        table = Table(child, doc)
                    table_idx += 1
                    self._insert_docx_table(cursor, table)
                    cursor.insertBlock()

            self.editor.setTextCursor(cursor)
            self.editor.document().setModified(False)
            self.editor.clear_save_mark()
            self._sync_chapter_counter_from_document()
            self._update_word_count_display()
            self.status_label.setText("文本与表格已加载，图片加载中...")
            self._start_async_image_loading(image_queue)
        finally:
            self.editor.setUndoRedoEnabled(old_undo_enabled)
            self.editor.setUpdatesEnabled(True)
            self.editor.blockSignals(False)

    def _insert_docx_paragraph(
        self,
        cursor,
        para,
        namespaces,
        image_parts,
        wd_align_enum,
        image_queue,
        queued_rids,
    ):
        para_html = "<p>"
        if para.alignment == wd_align_enum.CENTER:
            para_html = '<p align="center">'
        elif para.alignment == wd_align_enum.RIGHT:
            para_html = '<p align="right">'
        elif para.alignment == wd_align_enum.JUSTIFY:
            para_html = '<p align="justify">'

        if not para.text.strip() and not para.runs:
            para_html += "<br>"
        else:
            for run in para.runs:
                rId = None
                ns_map = dict(namespaces)
                if run.element.nsmap:
                    ns_map.update(run.element.nsmap)

                drawing = run.element.find('.//w:drawing', namespaces=ns_map)
                if drawing is not None:
                    blip = drawing.find('.//a:blip', namespaces=ns_map)
                    if blip is not None:
                        rId = blip.get(f"{{{ns_map['r']}}}embed")

                if rId is None:
                    imagedata = run.element.find('.//v:imagedata', namespaces=ns_map)
                    if imagedata is not None:
                        rId = imagedata.get(f"{{{ns_map['r']}}}id")

                if rId and rId in image_parts:
                    resource_url = self._rid_resource_url(rId)
                    if rId not in queued_rids:
                        queued_rids.add(rId)
                        image_queue.append({"rid": rId, "blob": image_parts[rId].blob})
                        self.editor.document().addResource(
                            QTextDocument.ResourceType.ImageResource,
                            resource_url,
                            self._build_placeholder_image(),
                        )
                    para_html += f'<img src="{resource_url.toString()}" data-doc-rid="{rId}">'
                    continue

                text = run.text
                if not text:
                    continue
                text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

                style_tag_start = ""
                style_tag_end = ""
                if run.bold:
                    style_tag_start += "<b>"
                    style_tag_end = "</b>" + style_tag_end
                if run.italic:
                    style_tag_start += "<i>"
                    style_tag_end = "</i>" + style_tag_end
                if run.underline:
                    style_tag_start += "<u>"
                    style_tag_end = "</u>" + style_tag_end
                if run.font.color and run.font.color.rgb:
                    color_hex = str(run.font.color.rgb)
                    style_tag_start += f'<span style="color:#{color_hex}">'
                    style_tag_end = "</span>" + style_tag_end
                para_html += f"{style_tag_start}{text}{style_tag_end}"

        para_html += "</p>"
        cursor.insertHtml(para_html)

    def _insert_docx_table(self, cursor, table):
        row_count = len(table.rows)
        col_count = max((len(row.cells) for row in table.rows), default=0)
        if row_count <= 0 or col_count <= 0:
            return
        qtable = cursor.insertTable(row_count, col_count)
        occupied = [[False for _ in range(col_count)] for _ in range(row_count)]

        for r_idx in range(row_count):
            for c_idx in range(col_count):
                if occupied[r_idx][c_idx]:
                    continue
                cell = table.cell(r_idx, c_idx)
                # 通过 XML 网格跨度信息重建合并
                row_span = 1
                col_span = 1
                try:
                    tc = cell._tc
                    tc_pr = tc.tcPr
                    if tc_pr is not None and tc_pr.gridSpan is not None and tc_pr.gridSpan.val:
                        col_span = max(1, int(tc_pr.gridSpan.val))
                    below = tc.xpath(".//w:vMerge", namespaces={"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"})
                    if below:
                        rr = r_idx + 1
                        while rr < row_count:
                            next_cell = table.cell(rr, c_idx)
                            next_vmerge = next_cell._tc.xpath(".//w:vMerge", namespaces={"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"})
                            if not next_vmerge:
                                break
                            row_span += 1
                            rr += 1
                except Exception:
                    row_span = 1
                    col_span = 1

                row_span = min(row_span, row_count - r_idx)
                col_span = min(col_span, col_count - c_idx)
                qt_cell = qtable.cellAt(r_idx, c_idx)
                cell_cursor = qt_cell.firstCursorPosition()
                cell_cursor.insertText((cell.text or "").strip())
                if row_span > 1 or col_span > 1:
                    qtable.mergeCells(r_idx, c_idx, row_span, col_span)
                for rr in range(r_idx, r_idx + row_span):
                    for cc in range(c_idx, c_idx + col_span):
                        occupied[rr][cc] = True

    def new_docx(self):
        """新建文档（清空编辑器）"""
        if self.editor.document().isModified():
            reply = QMessageBox.question(self, "新建文档", "当前文档未保存，确定要新建吗？",
                                         QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if reply == QMessageBox.StandardButton.No:
                return
        self.clear_editor()

    def insert_image_from_url(self):
        # 弹窗让用户输入URL
        url, ok = QInputDialog.getText(self, "插入图片", "请输入图片 URL:", text="http://...")
        if ok and url:
            if url.startswith("blob:"):
                QMessageBox.warning(self, "不支持的链接",
                    "检测到 'blob:' 开头的链接。\n\n"
                    "这种链接仅在浏览器内存中有效，无法直接下载。\n"
                    "请直接在浏览器中【右键复制图片】，然后在编辑器中【粘贴】即可。")
                return

            # 手动调用粘贴编辑器的逻辑（这里虽然无法复用 insertFromMimeData 的正则逻辑，
            # 但我们可以简单模拟一个类似的行为，或者直接在这里实现单纯的图片下载插入）
            # 由于上一步删除了 _download_and_insert_image，这里需要重新实现一个简单的版本
            # 或者直接实例化一个 helper，但最简单的是直接在这里写几行代码。

            try:
                import requests
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
                }
                response = requests.get(url, headers=headers, timeout=10)
                if response.status_code == 200:
                    image_data = response.content
                    image = QImage.fromData(image_data)

                    if not image.isNull():
                        self.editor._insert_image(image)
                        self.editor.append("") # 换行
                    else:
                        QMessageBox.warning(self, "错误", "无法解析图片数据。")
                else:
                    QMessageBox.warning(self, "错误", f"下载失败，状态码: {response.status_code}")
            except Exception as e:
                QMessageBox.warning(self, "错误", f"网络请求出错: {e}")

    def quick_save(self):
        """快捷保存 (覆盖当前文件或另存为) - 已修复崩溃问题"""
        # 如果正在保存，直接返回，防止重复点击
        if self.is_saving:
            return

        if self.current_file_path:
             # 使用线程保存，避免卡死
             self.start_save_thread(self.current_file_path, is_export=False)
        else:
            self.save_docx()

    # ================== Docx 导入逻辑 ==================
    def open_docx(self):
        if not self._ensure_python_docx_available():
            return

        last_dir = StateManager().get_last_path("docx_open", "")
        init_dir = self._safe_dialog_dir(last_dir) or self._safe_dialog_dir(self.current_file_path)
        file_path, _ = QFileDialog.getOpenFileName(self, "选择 Docx 文件", init_dir, "Word Documents (*.docx)")
        if not file_path:
            return

        try:
            self.load_docx_from_path(file_path)
            self.current_file_path = file_path # 只有手动打开才设置这个
            StateManager().set_last_path("docx_open", file_path)
            QMessageBox.information(self, "成功", "文件导入成功 (已包含图片)。")

        except Exception as e:
            QMessageBox.critical(self, "错误", f"无法打开文件: {e}")
            traceback.print_exc()

    # ================== Docx 导出逻辑 ==================
    def save_docx(self):
        """导出 Docx 文件 - 已修复崩溃问题"""
        if self.is_saving:
            QMessageBox.warning(self, "操作繁忙", "后台正在进行自动保存，请稍后几秒再试。")
            return

        if not self._ensure_python_docx_available():
            return

        default_name = "document.docx"

        # 【崩溃修复】删除了 StateManager，因为它未定义会导致闪退
        last_dir = StateManager().get_last_path("docx_save", "")
        init_path = os.path.join(last_dir, default_name) if last_dir else default_name

        file_path, _ = QFileDialog.getSaveFileName(self, "保存 Docx 文件", init_path, "Word Documents (*.docx)")
        if not file_path:
            return

        StateManager().set_last_path("docx_save", file_path)

        # 使用线程保存
        self.start_save_thread(file_path, is_export=True)

    def start_save_thread(self, file_path, is_export=False):
        """启动通用的保存线程"""
        try:
            self.is_saving = True

            # UI 反馈
            self.status_label.setText("正在导出..." if is_export else "正在保存...")
            self.progress_bar.setValue(0)
            self.progress_bar.show()

            # 1. 在主线程提取数据
            doc_data = self.extract_document_data()

            # 2. 创建并启动工作线程
            self.general_save_worker = DocxSaveWorker(doc_data, file_path)

            # 连接进度信号
            self.general_save_worker.progress.connect(self.progress_bar.setValue)

            self.general_save_worker.finished.connect(
                lambda success, msg: self.on_general_save_finished(success, msg, is_export, file_path)
            )

            self.general_save_worker.finished.connect(self.general_save_worker.deleteLater)
            self.general_save_worker.start()

        except Exception as e:
            self.is_saving = False
            self.progress_bar.hide()
            QMessageBox.critical(self, "错误", f"启动保存失败: {e}")

    def on_general_save_finished(self, success, msg, is_export, file_path):
        """通用保存完成后的回调"""
        if self._closing:
            return
        self.is_saving = False
        self._progress_hide_timer.start(1000) # 延迟隐藏

        if success:
            self.editor.document().setModified(False)
            self.current_file_path = file_path
            self.last_save_time = time.time()
            self.status_label.setText("完成")

            if is_export:
                QMessageBox.information(self, "成功", "文件导出成功！(已包含图片和格式)")
            else:
                self.status_label.setText(f"已保存: {os.path.basename(file_path)}")
                QMessageBox.information(self, "保存", f"已保存到:\n{file_path}")
        else:
            self.status_label.setText("出错")
            QMessageBox.critical(self, "错误", f"保存失败: {msg}")




