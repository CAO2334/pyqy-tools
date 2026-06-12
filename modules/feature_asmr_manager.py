import os
import json
import shutil
import re
import requests
import logging
import datetime
import hashlib
import html
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                             QListWidget, QListWidgetItem, QLabel, QLineEdit,
                             QSplitter, QFileDialog, QMessageBox, QMenu,
                             QScrollArea, QFormLayout, QFrame, QDialog,
                             QDialogButtonBox, QComboBox, QProgressBar,
                             QAbstractItemView, QTreeWidget, QTreeWidgetItem,
                             QTreeWidgetItemIterator, QInputDialog)
from PyQt6.QtGui import QIcon, QPixmap, QAction, QDesktopServices, QPainter
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QUrl, QSize, QEvent, QTimer
from modules.config_manager import CACHE_DIR, COVERS_DIR, StateManager, get_proxy_config
from .flow_layout import FlowLayout
# Setup Logger
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("ASMRManager")

DATA_FILE = os.path.join(CACHE_DIR, "asmr_manager.json")
# COVERS_DIR is imported from config_manager

# if not os.path.exists(COVERS_DIR):
#     os.makedirs(COVERS_DIR)

def get_feature():
    return {
        'name': 'ASMR管理',
        'icon': 'assets/icons/category_files.png',
        'category': '文件工具',
        'widget': ASMRManagerWidget
    }

class DLsiteScraper(QThread):
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, rj_code):
        super().__init__()
        self.rj_code = rj_code.upper()

    def run(self):
        try:
            # Try Maniax (Male R18) first as it's most common for ASMR, then other site types
            types = ['maniax', 'home', 'girls', 'pro']
            found_data = None

            # Get proxy configuration from global settings
            proxies = get_proxy_config()

            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                'Cookie': 'adult_checked=1; locale=ja_JP'
            }

            for site_type in types:
                url = f"https://www.dlsite.com/{site_type}/work/=/product_id/{self.rj_code}.html"
                try:
                    resp = requests.get(url, headers=headers, proxies=proxies, timeout=10) # Added proxies and increased timeout

                    # 200 OK doesn't always mean it's the product page. It could be a "Age Verification" page or "Not Found" custom page.
                    # We need to verify content.
                    if resp.status_code == 200:
                        # Check if it's actually a product page
                        if 'product_id' in resp.text or 'work_name' in resp.text:
                             parsed = self.parse_html(resp.text, site_type)
                             if parsed:
                                 found_data = parsed
                                 break
                except Exception as e:
                    logger.warning(f"Failed to fetch {url}: {e}")
                    continue

            if found_data:
                self.finished.emit(found_data)
            else:
                self.error.emit(f"未找到作品信息: {self.rj_code}")

        except Exception as e:
            self.error.emit(str(e))

    def parse_html(self, html_source, site_type):
        # 使用 html.unescape 解码 HTML 实体字符
        data = {'rj_code': self.rj_code, 'site_type': site_type}

        # Title
        title_match = re.search(r'<h1 id="work_name"[^>]*>(.*?)</h1>', html_source, re.DOTALL)
        if title_match:
            raw_title = re.sub(r'<[^>]+>', '', title_match.group(1)).strip()
            data['title'] = html.unescape(raw_title)
        else:
            meta_title = re.search(r'<meta property="og:title" content="(.*?)"', html_source)
            if meta_title:
                data['title'] = html.unescape(meta_title.group(1).strip())
            else:
                return None

        # Circle/Maker
        maker_match = re.search(r'<th>(サークル名|ブランド名|Maker)</th>\s*<td>(.*?)</td>', html_source, re.DOTALL)
        if maker_match:
            circle_html = maker_match.group(2)
            raw_circle = re.sub(r'<[^>]+>', '', circle_html).strip()
            data['circle'] = html.unescape(raw_circle)

        # Cover Image
        img_match = re.search(r'property="og:image" content="(.*?)"', html_source)
        if img_match:
            data['cover_url'] = html.unescape(img_match.group(1))

        # CV (Voice Actors)
        cv_match = re.search(r'<th>(CV|声優|Voice Actor)</th>\s*<td>(.*?)</td>', html_source, re.DOTALL)
        if cv_match:
            cv_text = re.sub(r'<[^>]+>', ' ', cv_match.group(2)).strip()
            data['cv'] = html.unescape(" ".join(cv_text.split()))

        # Release Date
        date_match = re.search(r'<th>(販売日|Release Date)</th>\s*<td>(.*?)</td>', html_source, re.DOTALL)
        if date_match:
            date_text = re.sub(r'<[^>]+>', '', date_match.group(2)).strip()
            data['release_date'] = html.unescape(date_text)

        # Tags
        tags = []
        tag_container = re.search(r'<div class="main_genre">(.*?)</div>', html_source, re.DOTALL)
        if tag_container:
            tag_matches = re.findall(r'<a[^>]*>(.*?)</a>', tag_container.group(1), re.DOTALL)
            tags.extend([html.unescape(t.strip()) for t in tag_matches])
        data['tags'] = tags

        # Sales
        sales_match = re.search(r'<th>(販売数|Sales)</th>\s*<td[^>]*>(.*?)</td>', html_source, re.DOTALL)
        if sales_match:
            sales_text = re.sub(r'<[^>]+>', '', sales_match.group(2)).strip()
            sales_num = re.sub(r'[^\d]', '', sales_text)
            if sales_num:
                data['sales'] = int(sales_num)

        # Rating
        rating_match = re.search(r'<span class="point average_count"[^>]*>(\d+\.?\d*)</span>', html_source)
        if rating_match:
            data['rating'] = float(rating_match.group(1))

        # Review Count
        review_match = re.search(r'<span class="point review_count"[^>]*>(\d+)</span>', html_source)
        if review_match:
            data['review_count'] = int(review_match.group(1))

        # Price
        price_match = re.search(r'<span class="price[^"]*"[^>]*>([^<]+)</span>', html_source)
        if price_match:
            data['price'] = html.unescape(price_match.group(1).strip())

        # File Size
        size_match = re.search(r'<th>(ファイル容量|File Size)</th>\s*<td[^>]*>(.*?)</td>', html_source, re.DOTALL)
        if size_match:
            size_text = re.sub(r'<[^>]+>', '', size_match.group(2)).strip()
            data['file_size'] = html.unescape(size_text)

        # Description
        desc_match = re.search(r'<div class="work_parts_container"[^>]*>\s*<p[^>]*>(.*?)</p>', html_source, re.DOTALL)
        if desc_match:
            desc_text = re.sub(r'<br\s*/?>', '\n', desc_match.group(1))
            desc_text = re.sub(r'<[^>]+>', '', desc_text).strip()
            data['description'] = html.unescape(desc_text[:500])

        # Age Rating
        age_match = re.search(r'<th>(年齢指定|Age)</th>\s*<td[^>]*>(.*?)</td>', html_source, re.DOTALL)
        if age_match:
            age_text = re.sub(r'<[^>]+>', '', age_match.group(2)).strip()
            data['age_rating'] = html.unescape(age_text)

        # Series (这里修复了乱码)
        series_match = re.search(r'<th>(シリーズ名|Series)</th>\s*<td[^>]*>(.*?)</td>', html_source, re.DOTALL)
        if series_match:
            series_text = re.sub(r'<[^>]+>', ' ', series_match.group(2)).strip()
            series_text = " ".join(series_text.split())
            data['series'] = html.unescape(series_text)

        # Languages
        languages = []
        lang_matches = re.findall(r'<a[^>]*class="[^"]*work_edition_linklist_item[^"]*"[^>]*>(.*?)</a>', html_source, re.DOTALL)
        if lang_matches:
            languages = [re.sub(r'<[^>]+>', '', lang).strip() for lang in lang_matches if lang.strip()]

        if not languages:
            lang_match_old = re.search(r'<th>(言語|対応言語|Language)</th>\s*<td[^>]*>(.*?)</td>', html_source, re.DOTALL)
            if lang_match_old:
                lang_text = re.sub(r'<[^>]+>', ' ', lang_match_old.group(2)).strip()
                languages = lang_text.split()

        if not languages:
            icon_matches = re.findall(r'<span class="icon_lang[^"]*"></span>\s*<span>(.*?)</span>', html_source, re.DOTALL)
            if icon_matches:
                languages = [l.strip() for l in icon_matches if l.strip()]

        if languages:
            seen = set()
            unique_langs = []
            for l in languages:
                decoded_l = html.unescape(l)
                if decoded_l not in seen:
                    unique_langs.append(decoded_l)
                    seen.add(decoded_l)
            data['languages'] = " / ".join(unique_langs)

        return data



class BatchFetchWorker(QThread):
    item_updated = pyqtSignal(str) # uuid
    finished = pyqtSignal()

    def __init__(self, data_store, uuids):
        super().__init__()
        self.data_store = data_store
        self.uuids = uuids
        self.running = True

    def run(self):
        proxies = get_proxy_config()

        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
            'Cookie': 'adult_checked=1; locale=ja_JP'
        }
        types = ['maniax', 'home', 'girls', 'pro']

        for uuid in self.uuids:
            if not self.running: break

            item = next((x for x in self.data_store if x.get('uuid') == uuid), None)
            if not item: continue

            # Skip if already has full info? No, user requested fetch.
            rj_code = item.get('rj_code')
            if not rj_code: continue

            # Fetch Logic (Simplified synchronous version of DLsiteScraper)
            found_data = None
            try:
                for site_type in types:
                    url = f"https://www.dlsite.com/{site_type}/work/=/product_id/{rj_code}.html"
                    try:
                        resp = requests.get(url, headers=headers, proxies=proxies, timeout=10)

                        if resp.status_code == 200:
                             if 'product_id' in resp.text or 'work_name' in resp.text:
                                 # We need to parse it.
                                 # We can't reuse DLsiteScraper.parse_html easily because it's an instance method and not static.
                                 # I'll just do minimal parsing here or instantiate a scraper object just for parsing?
                                 # Instantiating scraper is lightweight.
                                 scraper = DLsiteScraper(rj_code)
                                 parsed = scraper.parse_html(resp.text, site_type)
                                 if parsed:
                                     found_data = parsed
                                     break
                    except: continue

                if found_data:
                    # Update Item
                    item['title'] = found_data.get('title', item.get('title', ''))
                    item['circle'] = found_data.get('circle', item.get('circle', ''))
                    item['cv'] = found_data.get('cv', item.get('cv', ''))
                    item['tags'] = found_data.get('tags', [])
                    # Save new DLsite fields
                    if found_data.get('series'):
                        item['series'] = found_data['series']
                    if found_data.get('age_rating'):
                        item['age_rating'] = found_data['age_rating']
                    if found_data.get('languages'):
                        item['languages'] = found_data['languages']

                    # Download cover
                    cover_url = found_data.get('cover_url')
                    if cover_url:
                        try:
                            if cover_url.startswith('//'): cover_url = 'https:' + cover_url
                            c_resp = requests.get(cover_url, stream=True, proxies=proxies, timeout=(5, 20))
                            if c_resp.status_code == 200:
                                ext = cover_url.split('.')[-1].split('?')[0]
                                safe_rj = "".join(x for x in rj_code if x.isalnum())
                                filename = f"{safe_rj}.{ext}" if safe_rj else f"temp_{int(datetime.datetime.now().timestamp())}.{ext}"
                                save_path = os.path.join(COVERS_DIR, filename)
                                with open(save_path, 'wb') as f:
                                    c_resp.raw.decode_content = True
                                    shutil.copyfileobj(c_resp.raw, f)
                                item['cover_path'] = save_path
                        except: pass

                    self.item_updated.emit(uuid)

            except Exception as e:
                logger.error(f"Batch fetch error for {rj_code}: {e}")

            # Small delay to be nice
            import time
            time.sleep(1)

        self.finished.emit()

    def stop(self):
        self.running = False


class CoverGeneratoWorker(QThread):
    """
    Background worker to check and generate missing covers for existing items.
    """
    cover_updated = pyqtSignal(str, str) # uuid, new_cover_path
    log_message = pyqtSignal(str)

    def __init__(self, items):
        super().__init__()
        self.items = items
        self.running = True

    def run(self):
        valid_exts_img = {'.jpg', '.jpeg', '.png', '.bmp', '.webp'}

        for item in self.items:
            if not self.running: break

            # Skip if already has valid cover
            current_cover = item.get('cover_path')
            if current_cover and os.path.exists(current_cover):
                continue

            path = item.get('path', '')
            if not os.path.exists(path):
                continue

            uuid = item.get('uuid')
            found_cover = self._find_cover(path)

            if found_cover:
                self.cover_updated.emit(uuid, found_cover)
                self.log_message.emit(f"Found cover for {item.get('title')}: {found_cover}")

    def _find_cover(self, path):
        # Re-implement or call shared logic. For simplicity, duplicating critical logic here
        # or we could make it static. Copying logic is safer for threading than calling Widget methods.

        import hashlib
        valid_exts = {'.jpg', '.jpeg', '.png', '.bmp', '.webp'}

        if os.path.isdir(path):
            common_names = ['cover', 'folder', 'main', 'poster', 'front']
            for name in common_names:
                for ext in valid_exts:
                    attempt = os.path.join(path, name + ext)
                    if os.path.exists(attempt): return attempt
                    attempt = os.path.join(path, name.title() + ext)
                    if os.path.exists(attempt): return attempt

            # First image
            try:
                for entry in os.listdir(path):
                    _, ext = os.path.splitext(entry)
                    if ext.lower() in valid_exts:
                        return os.path.join(path, entry)
            except: pass

        else:
             # File
            base_path = os.path.splitext(path)[0]
            for ext in valid_exts:
                attempt = base_path + ext
                if os.path.exists(attempt): return attempt

            lower_path = path.lower()
            file_hash = hashlib.md5(path.encode('utf-8')).hexdigest()

            # Video
            video_exts = {'.mp4', '.mkv', '.avi', '.mov', '.webm', '.ts', '.m2ts', '.wmv'}
            if any(lower_path.endswith(x) for x in video_exts):
                cache_name = f"thumb_vid_{file_hash}.jpg"
                cache_path = os.path.join(COVERS_DIR, cache_name)

                if os.path.exists(cache_path): return cache_path

                if self._generate_video_thumbnail(path, cache_path):
                    return cache_path

            # Audio
            audio_exts = {'.mp3', '.flac', '.m4a', '.ogg'}
            if any(lower_path.endswith(x) for x in audio_exts):
                cache_name = f"thumb_aud_{file_hash}.jpg"
                cache_path = os.path.join(COVERS_DIR, cache_name)

                if os.path.exists(cache_path): return cache_path

                if self._extract_audio_cover(path, cache_path):
                    return cache_path

        return None

    def _generate_video_thumbnail(self, video_path, save_path):
        try:
            import cv2
            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened(): return False
            frame_count = cap.get(cv2.CAP_PROP_FRAME_COUNT)
            if frame_count > 100:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_count * 0.15))
            ret, frame = cap.read()
            if ret:
                cv2.imwrite(save_path, frame)
            cap.release()
            return ret
        except: return False

    def _extract_audio_cover(self, audio_path, save_path):
        try:
            from mutagen import File
            f = File(audio_path)
            if not f: return False
            artwork_data = None
            if hasattr(f, 'tags') and f.tags:
                for key in f.tags.keys():
                    if key.startswith('APIC:'):
                        artwork_data = f.tags[key].data
                        break
            if not artwork_data and hasattr(f, 'pictures') and f.pictures:
                artwork_data = f.pictures[0].data
            if artwork_data:
                with open(save_path, 'wb') as out_f:
                    out_f.write(artwork_data)
                return True
        except: pass
        return False

    def stop(self):
        self.running = False


class ClickableLabel(QLabel):
    doubleClicked = pyqtSignal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()

class ImageViewerDialog(QDialog):
    def __init__(self, image_path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("查看封面")
        self.resize(800, 600)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        pixmap = QPixmap(image_path)
        if not pixmap.isNull():
            self.image_label.setPixmap(pixmap)

        self.scroll_area.setWidget(self.image_label)
        layout.addWidget(self.scroll_area)

        # Close on click
        self.image_label.mousePressEvent = lambda e: self.close()

class ASMRItemWidget(QWidget):
    def __init__(self, data, parent=None):
        super().__init__(parent)
        self.data = data
        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)

        # Cover (Rectangular aspect ratio, e.g. 16:9 for videos)
        self.cover_lbl = QLabel()
        self.cover_lbl.setFixedSize(120, 68) # ~16:9 ratio
        self.cover_lbl.setStyleSheet("background-color: #eee; border-radius: 4px;")
        self.cover_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        if data.get('cover_path') and os.path.exists(data['cover_path']):
            pix = QPixmap(data['cover_path'])
            if not pix.isNull():
                # Scale keeping aspect ratio
                self.cover_lbl.setPixmap(pix.scaled(
                    self.cover_lbl.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation
                ))
        layout.addWidget(self.cover_lbl)

        # Info
        info_layout = QVBoxLayout()
        title = data.get('title', '未知标题')
        code = data.get('rj_code', '')
        circle = data.get('circle', '')

        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet("font-weight: bold; font-size: 14px;")

        display_sub = ""
        if code:
            display_sub = f"{code} | {circle}" if circle else code
        elif circle:
            display_sub = circle
        else:
            # If no code and no circle, show nothing (cleaner for generic files)
            # or maybe show size/date if we had it easily available/formatted
            display_sub = ""

        self.code_lbl = QLabel(display_sub)
        self.code_lbl.setStyleSheet("color: #666;")

        info_layout.addWidget(self.title_lbl)
        info_layout.addWidget(self.code_lbl)
        layout.addLayout(info_layout)
        layout.addStretch()


class ASMRManagerWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.data_store = []
        self._item_widget_cache = {}
        self._item_widget_signatures = {}
        self._item_list_item_cache = {}
        self._nav_item_cache = {}
        # 默认分类列表
        self.system_categories = ["全部项目", "未分类"]
        self.user_categories = ["听过", "想听", "好用", "收藏"]
        self.current_category_filter = "全部项目"  # 当前选中的分类

        self._load_data()
        self._setup_ui()
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(150)
        self._filter_timer.timeout.connect(self._refresh_items)
        self._refresh_nav()  # 刷新左侧导航
        self._refresh_items()  # 刷新中间列表

        # Start background cover check
        # Pass a copy of data to avoid thread issues
        self.cover_worker = CoverGeneratoWorker([d.copy() for d in self.data_store])
        self.cover_worker.cover_updated.connect(self._on_background_cover_found)
        self.cover_worker.log_message.connect(lambda msg: logger.info(msg))
        self.cover_worker.start()

    def hideEvent(self, event):
        """隐藏时停止后台线程"""
        super().hideEvent(event)
        if hasattr(self, 'cover_worker') and self.cover_worker.isRunning():
            self.cover_worker.stop()
        if hasattr(self, 'batch_worker') and self.batch_worker.isRunning():
            self.batch_worker.stop()

    def showEvent(self, event):
        """显示时恢复刷新"""
        super().showEvent(event)
        # 可以选择不重新启动后台线程，因为通常只需要首次加载时检查封面

    def _on_background_cover_found(self, uuid, new_path):
        # Update data store
        updated = False
        for item in self.data_store:
            if item.get('uuid') == uuid:
                if item.get('cover_path') != new_path:
                    item['cover_path'] = new_path
                    updated = True
                break

        if updated:
            # Save silently
            self._save_data()
            list_item = self._item_list_item_cache.get(uuid)
            data = next((x for x in self.data_store if x.get('uuid') == uuid), None)
            if list_item and data:
                self._item_widget_signatures.pop(uuid, None)
                self.item_list.setItemWidget(list_item, self._ensure_item_widget(uuid, data))

    def _setup_ui(self):
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        # === 1. Left Panel: Category Navigation ===
        nav_panel = QWidget()
        nav_layout = QVBoxLayout(nav_panel)
        nav_layout.setContentsMargins(0, 0, 0, 0)

        nav_header = QLabel("  分类导航")
        nav_header.setStyleSheet("font-weight: bold; padding: 8px; background-color: #f0f0f0;")
        nav_layout.addWidget(nav_header)

        self.nav_list = QListWidget()
        self.nav_list.setFrameShape(QFrame.Shape.NoFrame)
        self.nav_list.setStyleSheet("""
            QListWidget::item { padding: 8px; }
            QListWidget::item:selected { background-color: #e3f2fd; color: #1976d2; }
        """)
        self.nav_list.itemClicked.connect(self._on_nav_selected)
        nav_layout.addWidget(self.nav_list)

        # === 2. Middle Panel: Item List & Toolbar ===
        list_panel = QWidget()
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(5, 5, 5, 5)

        # Toolbar
        toolbar = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索...")
        self.search_input.textChanged.connect(self._filter_list)

        add_btn = QPushButton("+")
        add_btn.setToolTip("添加项目")
        add_btn.setMaximumWidth(30)
        add_btn.clicked.connect(self._add_item_dialog)

        scan_btn = QPushButton("📂")
        scan_btn.setToolTip("扫描文件夹")
        scan_btn.setMaximumWidth(30)
        scan_btn.clicked.connect(self._scan_folder_dialog)

        toolbar.addWidget(self.search_input)
        toolbar.addWidget(add_btn)
        toolbar.addWidget(scan_btn)
        list_layout.addLayout(toolbar)

        # Item List
        self.item_list = QListWidget()
        self.item_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.item_list.itemClicked.connect(self._on_item_selected)
        self.item_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.item_list.customContextMenuRequested.connect(self._show_context_menu)
        list_layout.addWidget(self.item_list)

        # === 3. Right Panel: Details ===
        self.detail_panel = QFrame()
        self.detail_panel.setFrameShape(QFrame.Shape.StyledPanel)
        self.detail_panel.setVisible(False)  # Initially hidden
        self._setup_detail_ui()

        # === Splitter Setup ===
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(nav_panel)
        splitter.addWidget(list_panel)
        splitter.addWidget(self.detail_panel)

        # Set initial sizes (Nav: 15%, List: 45%, Detail: 40%)
        splitter.setStretchFactor(0, 15)
        splitter.setStretchFactor(1, 45)
        splitter.setStretchFactor(2, 40)

        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)

        main_layout.addWidget(splitter)

    def _setup_detail_ui(self):
        layout = QVBoxLayout(self.detail_panel)

        # Top: Cover and Basic Info
        top_layout = QHBoxLayout()

        # Usign ClickableLabel for detail view
        self.detail_cover = ClickableLabel()
        self.detail_cover.setFixedSize(320, 180)  # Widescreen rectangle
        self.detail_cover.setStyleSheet("border: 1px solid #ccc; background-color: #f0f0f0;")
        self.detail_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_cover.setText("No Cover")
        self.detail_cover.doubleClicked.connect(self._show_full_cover)

        # --- Right Side Panel ---
        right_sub = QVBoxLayout()

        # --- Form for Editable Info ---
        form_layout = QFormLayout()
        self.edit_title = QLineEdit()
        self.edit_rj = QLineEdit()
        self.edit_circle = QLineEdit()
        self.edit_cv = QLineEdit()
        self.edit_tags = QLineEdit()
        self.edit_category = QComboBox()
        self.edit_category.setEditable(True)
        self.path_lbl = QLabel("")
        self.path_lbl.setWordWrap(True)

        form_layout.addRow("标题:", self.edit_title)
        form_layout.addRow("RJ号:", self.edit_rj)
        form_layout.addRow("社团:", self.edit_circle)
        form_layout.addRow("CV:", self.edit_cv)

        # 澄清概念：用户自定义的“分类”
        form_layout.addRow("分类:", self.edit_category)

        # 澄清概念：从网站获取的“标签”，设为只读
        self.edit_tags.setReadOnly(True)
        form_layout.addRow("DLsite标签:", self.edit_tags)

        form_layout.addRow("路径:", self.path_lbl)
        right_sub.addLayout(form_layout)

        # --- Buttons ---
        btn_layout = QHBoxLayout()
        fetch_btn = QPushButton("从DLsite抓取信息")
        fetch_btn.clicked.connect(self._fetch_metadata)
        self.open_btn = QPushButton("打开")
        self.open_btn.clicked.connect(self._open_item_path)
        save_btn = QPushButton("保存修改")
        save_btn.clicked.connect(self._save_current_item)
        delete_btn = QPushButton("删除条目")
        delete_btn.setStyleSheet("color: red;")
        delete_btn.clicked.connect(self._delete_selected_items)
        btn_layout.addWidget(fetch_btn)
        btn_layout.addWidget(self.open_btn)
        btn_layout.addWidget(save_btn)
        btn_layout.addWidget(delete_btn)
        right_sub.addLayout(btn_layout)

        # --- Link Buttons ---
        link_layout = QHBoxLayout()
        self.btn_dlsite = QPushButton("🔗 DLsite")
        self.btn_dlsite.setStyleSheet(
            "QPushButton { background-color: #1e88e5; color: white; border: none; padding: 6px 12px; border-radius: 4px; } QPushButton:hover { background-color: #1976d2; } QPushButton:disabled { background-color: #bdbdbd; }")
        self.btn_dlsite.clicked.connect(self._open_dlsite)
        link_layout.addWidget(self.btn_dlsite)
        self.btn_asmr_one = QPushButton("🎧 ASMR.one")
        self.btn_asmr_one.setStyleSheet(
            "QPushButton { background-color: #7b1fa2; color: white; border: none; padding: 6px 12px; border-radius: 4px; } QPushButton:hover { background-color: #6a1b9a; } QPushButton:disabled { background-color: #bdbdbd; }")
        self.btn_asmr_one.clicked.connect(self._open_asmr_one)
        link_layout.addWidget(self.btn_asmr_one)
        link_layout.addStretch()
        right_sub.addLayout(link_layout)

        # === DLsite Info Display Area ===
        self.dlsite_info_widget = QWidget()
        dlsite_info_layout = QVBoxLayout(self.dlsite_info_widget)
        dlsite_info_layout.setContentsMargins(0, 8, 0, 0)
        dlsite_info_layout.setSpacing(6)

        info_badge_style = "QLabel { background-color: #f5f5f5; border: 1px solid #e0e0e0; border-radius: 4px; padding: 4px 8px; font-size: 11px; color: #555; }"

        # Row 1: Circle, Series
        row1_layout = QHBoxLayout()
        self.lbl_circle_badge = QLabel("社团: -")
        self.lbl_circle_badge.setStyleSheet(info_badge_style)
        self.lbl_circle_badge.setWordWrap(True) # 允许换行
        row1_layout.addWidget(self.lbl_circle_badge)
        row1_layout.addStretch()
        dlsite_info_layout.addLayout(row1_layout)

        # Row 2: Series (系列单独一行，防止挤压)
        row_series_layout = QHBoxLayout()
        self.lbl_series_badge = QLabel("系列: -")
        self.lbl_series_badge.setStyleSheet(info_badge_style)
        self.lbl_series_badge.setWordWrap(True) # 允许长标题自动换行
        row_series_layout.addWidget(self.lbl_series_badge)
        row_series_layout.addStretch()
        dlsite_info_layout.addLayout(row_series_layout)

        # Row 2: CV, Age Rating
        row2_layout = QHBoxLayout()
        self.lbl_cv_badge = QLabel("声优: -")
        self.lbl_cv_badge.setStyleSheet(info_badge_style)
        row2_layout.addWidget(self.lbl_cv_badge)
        self.lbl_age_badge = QLabel("年龄指定: -")
        self.lbl_age_badge.setStyleSheet(info_badge_style.replace("#f5f5f5", "#fff3e0").replace("#e0e0e0", "#ffcc80"))
        row2_layout.addWidget(self.lbl_age_badge)
        row2_layout.addStretch()
        dlsite_info_layout.addLayout(row2_layout)

        # Row 3: Language
        self.lbl_lang_badge = QLabel("语言: -")
        self.lbl_lang_badge.setStyleSheet(info_badge_style.replace("#f5f5f5", "#e3f2fd").replace("#e0e0e0", "#90caf9"))
        dlsite_info_layout.addWidget(self.lbl_lang_badge)

        # === Tag Display Area (with FlowLayout for auto-wrapping) ===
        tags_widget_container = QWidget()
        self.tags_layout = FlowLayout(tags_widget_container)  # Apply FlowLayout
        self.tags_layout.setContentsMargins(0, 4, 0, 0)
        self.tags_layout.setSpacing(6)
        dlsite_info_layout.addWidget(tags_widget_container)

        right_sub.addWidget(self.dlsite_info_widget)
        right_sub.addStretch()

        # --- Final Assembly ---
        cover_layout = QVBoxLayout()
        cover_layout.addWidget(self.detail_cover)
        browse_cover_btn = QPushButton("手动选择封面")
        browse_cover_btn.clicked.connect(self._browse_cover)
        cover_layout.addWidget(browse_cover_btn)
        cover_layout.addStretch()

        top_layout.addLayout(cover_layout)
        top_layout.addLayout(right_sub)

        layout.addLayout(top_layout)

        self.current_item_uuid = None

    def _open_dlsite(self):
        """打开 DLsite 页面"""
        rj_code = self.edit_rj.text().strip().upper()
        if not rj_code:
            QMessageBox.warning(self, "提示", "请先填写RJ号")
            return
        url = f"https://www.dlsite.com/maniax/work/=/product_id/{rj_code}.html"
        QDesktopServices.openUrl(QUrl(url))

    def _open_asmr_one(self):
        """打开 ASMR.one (asmr-300.com) 页面"""
        rj_code = self.edit_rj.text().strip().upper()
        if not rj_code:
            QMessageBox.warning(self, "提示", "请先填写RJ号")
            return
        url = f"https://asmr-300.com/work/{rj_code}"
        QDesktopServices.openUrl(QUrl(url))

    def _browse_cover(self):
        # 只需要打开当前文件夹
        init_dir = ""

        # Try to open in the current item's folder
        if self.current_item_uuid:
            item = next((x for x in self.data_store if x.get('uuid') == self.current_item_uuid), None)
            if item:
                path = item.get('path', '')
                if path and os.path.exists(path):
                    if os.path.isdir(path):
                        init_dir = path
                    else:
                        init_dir = os.path.dirname(path)

        file_path, _ = QFileDialog.getOpenFileName(self, "选择封面图片", init_dir, "Images (*.png *.jpg *.jpeg *.bmp)")
        if file_path:
            # Copy to covers dir to keep it self-contained? Or just reference?
            # Better to copy to ensure it doesn't vanish.
            try:
                ext = file_path.split('.')[-1]
                new_filename = f"manual_{int(datetime.datetime.now().timestamp())}.{ext}"
                save_path = os.path.join(COVERS_DIR, new_filename)
                shutil.copy2(file_path, save_path)

                self.current_cover_path = save_path
                self.detail_cover.setPixmap(QPixmap(save_path).scaled(200, 200, Qt.AspectRatioMode.KeepAspectRatio))
            except Exception as e:
                QMessageBox.warning(self, "错误", f"无法复制图片: {e}")

    def _load_data(self):
        self.data_store = []
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, 'r', encoding='utf-8') as f:
                    raw = json.load(f)
                if isinstance(raw, list):
                    for idx, item in enumerate(raw):
                        if not isinstance(item, dict):
                            continue
                        path = item.get('path', '')
                        if not path:
                            continue
                        normalized = dict(item)
                        normalized['uuid'] = str(normalized.get('uuid') or f"legacy_{idx}_{int(datetime.datetime.now().timestamp())}")
                        normalized['title'] = str(normalized.get('title') or os.path.basename(path) or "未命名")
                        normalized['path'] = path
                        normalized.setdefault('rj_code', '')
                        normalized.setdefault('circle', '')
                        normalized.setdefault('cv', '')
                        normalized.setdefault('tags', [])
                        normalized.setdefault('my_category', '未分类')
                        normalized.setdefault('added_date', str(datetime.date.today()))
                        self.data_store.append(normalized)
            except Exception as e:
                logger.error(f"Failed to load data: {e}")

    def _save_data(self):
        try:
            with open(DATA_FILE, 'w', encoding='utf-8') as f:
                json.dump(self.data_store, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"Failed to save data: {e}")

    def _refresh_nav(self):
        """刷新左侧分类导航"""
        self.nav_list.setUpdatesEnabled(False)

        # 1. 统计所有项目的分类计数
        cat_counts = {}
        for item in self.data_store:
            c = item.get('my_category', '未分类')
            if not c: c = '未分类'
            cat_counts[c] = cat_counts.get(c, 0) + 1

        # 2. 构建一个有序且唯一的分类列表
        ordered_cats = []
        seen_cats = set()

        # 先添加系统和预设的用户分类
        for cat in self.system_categories + self.user_categories:
            if cat not in seen_cats:
                ordered_cats.append(cat)
                seen_cats.add(cat)

        # 添加数据中存在但不在预设列表里的动态分类，并排序
        dynamic_cats = []
        for cat in cat_counts.keys():
            if cat not in seen_cats:
                dynamic_cats.append(cat)

        ordered_cats.extend(sorted(dynamic_cats))

        desired = []
        for cat in ordered_cats:
            count = 0
            if cat == "全部项目":
                count = len(self.data_store)
            else:
                count = cat_counts.get(cat, 0)

            # 只显示有项目的分类，或系统/默认分类
            if count == 0 and cat not in self.system_categories and cat not in self.user_categories:
                continue

            desired.append((cat, f"{cat} ({count})"))

        desired_cats = [cat for cat, _ in desired]
        target_item = None
        for target_row, (cat, label_text) in enumerate(desired):
            item = self._nav_item_cache.get(cat)
            if item is None:
                item = QListWidgetItem(label_text)
                self._nav_item_cache[cat] = item
            elif item.text() != label_text:
                item.setText(label_text)

            item.setData(Qt.ItemDataRole.UserRole, cat)

            current_row = self.nav_list.row(item)
            if current_row == -1:
                self.nav_list.insertItem(target_row, item)
            elif current_row != target_row:
                moved = self.nav_list.takeItem(current_row)
                self.nav_list.insertItem(target_row, moved)

            if cat == self.current_category_filter:
                target_item = item

        stale_cats = set(self._nav_item_cache.keys()) - set(desired_cats)
        for cat in stale_cats:
            stale_item = self._nav_item_cache.pop(cat, None)
            if stale_item is None:
                continue
            stale_row = self.nav_list.row(stale_item)
            if stale_row != -1:
                self.nav_list.takeItem(stale_row)

        if target_item is not None:
            self.nav_list.setCurrentItem(target_item)

        # 如果当前过滤器对应的分类已经没有项目了，则切换到“全部项目”
        if self.nav_list.currentItem() is None and self.nav_list.count() > 0:
            self.current_category_filter = "全部项目"
            self.nav_list.setCurrentRow(0)
            self._refresh_items()
        self.nav_list.setUpdatesEnabled(True)

    def _on_nav_selected(self, item):
        cat = item.data(Qt.ItemDataRole.UserRole)
        self.current_category_filter = cat
        self._refresh_items()

    def _refresh_items(self):
        """根据当前选中的分类和搜索词刷新中间列表"""
        self.item_list.setUpdatesEnabled(False)
        filter_text = self.search_input.text().lower()
        visible_uuids = []
        all_uuids = set()

        for item_data in self.data_store:
            item_uuid = item_data.get('uuid')
            if not item_uuid:
                continue
            all_uuids.add(item_uuid)
            # 1. 搜索过滤
            title = item_data.get('title', '').lower()
            rj = item_data.get('rj_code', '').lower()
            cv = item_data.get('cv', '').lower()
            circle = item_data.get('circle', '').lower()

            if filter_text and (
                    filter_text not in title and filter_text not in rj and filter_text not in cv and filter_text not in circle):
                continue

            # 2. 分类过滤
            item_cat = item_data.get('my_category', '未分类')
            if not item_cat: item_cat = '未分类'

            should_show = False
            if self.current_category_filter == "全部项目":
                should_show = True
            elif self.current_category_filter == item_cat:
                should_show = True

            if should_show:
                visible_uuids.append(item_uuid)
                list_item = self._item_list_item_cache.get(item_uuid)
                if list_item is None:
                    list_item = QListWidgetItem()
                    list_item.setSizeHint(QSize(0, 80))  # 固定高度
                    list_item.setData(Qt.ItemDataRole.UserRole, item_uuid)
                    self._item_list_item_cache[item_uuid] = list_item
                else:
                    list_item.setData(Qt.ItemDataRole.UserRole, item_uuid)

                widget = self._ensure_item_widget(item_uuid, item_data)

                target_row = len(visible_uuids) - 1
                current_row = self.item_list.row(list_item)
                if current_row == -1:
                    self.item_list.insertItem(target_row, list_item)
                    self.item_list.setItemWidget(list_item, widget)
                elif current_row != target_row:
                    moved = self.item_list.takeItem(current_row)
                    self.item_list.insertItem(target_row, moved)
                    self.item_list.setItemWidget(moved, widget)
                else:
                    self.item_list.setItemWidget(list_item, widget)

        visible_set = set(visible_uuids)
        for row in range(self.item_list.count() - 1, -1, -1):
            list_item = self.item_list.item(row)
            if not list_item:
                continue
            item_uuid = list_item.data(Qt.ItemDataRole.UserRole)
            if item_uuid not in visible_set:
                self.item_list.takeItem(row)

        stale_all = set(self._item_list_item_cache.keys()) - all_uuids
        for item_uuid in stale_all:
            self._item_list_item_cache.pop(item_uuid, None)
            self._item_widget_cache.pop(item_uuid, None)
            self._item_widget_signatures.pop(item_uuid, None)

        self.item_list.setUpdatesEnabled(True)

    def _item_widget_signature(self, data):
        return (
            data.get('title', ''),
            data.get('rj_code', ''),
            data.get('circle', ''),
            data.get('cover_path', '')
        )

    def _ensure_item_widget(self, item_uuid, data):
        signature = self._item_widget_signature(data)
        if self._item_widget_signatures.get(item_uuid) != signature or item_uuid not in self._item_widget_cache:
            self._item_widget_cache[item_uuid] = ASMRItemWidget(data)
            self._item_widget_signatures[item_uuid] = signature
        return self._item_widget_cache[item_uuid]

    def _filter_list(self):
        if hasattr(self, "_filter_timer"):
            self._filter_timer.start()
        else:
            self._refresh_items()

    def _on_item_selected(self, item):
        # QListWidget的itemClicked信号只发送一个参数: item
        if not item: return # 安全检查
        uuid = item.data(Qt.ItemDataRole.UserRole)
        if not uuid: return

        data = next((x for x in self.data_store if x.get('uuid') == uuid), None)
        if data:
            self._display_detail(data)

    def _display_detail(self, data):
        self.current_item_uuid = data.get('uuid')
        self.detail_panel.setVisible(True)

        self.edit_title.setText(data.get('title', ''))
        self.edit_rj.setText(data.get('rj_code', ''))
        self.edit_circle.setText(data.get('circle', ''))
        self.edit_cv.setText(data.get('cv', ''))
        self.edit_tags.setText(", ".join(data.get('tags', [])))
        self.path_lbl.setText(data.get('path', ''))

        # Populate Category Combo
        current_cat = data.get('my_category', '未分类')
        if not current_cat: current_cat = '未分类'

        # 获取所有可用分类
        all_cats = set(self.user_categories)
        all_cats.add("未分类")
        for item in self.data_store:
            c = item.get('my_category')
            if c: all_cats.add(c)

        self.edit_category.blockSignals(True)
        self.edit_category.clear()
        self.edit_category.addItems(sorted(list(all_cats)))
        self.edit_category.setCurrentText(current_cat)
        self.edit_category.blockSignals(False)

        # Update DLsite info badges
        circle = data.get('circle', '')
        self.lbl_circle_badge.setText(f"社团: {circle}" if circle else "社团: -")
        self.lbl_circle_badge.setToolTip(circle if circle else "")

        series = data.get('series', '')
        self.lbl_series_badge.setText(f"系列: {series}" if series else "系列: -")
        self.lbl_series_badge.setToolTip(series if series else "")

        cv = data.get('cv', '')
        cv_display = cv[:25] + "..." if cv and len(cv) > 25 else cv
        self.lbl_cv_badge.setText(f"声优: {cv_display}" if cv else "声优: -")
        self.lbl_cv_badge.setToolTip(cv if cv else "")

        age_rating = data.get('age_rating', '')
        self.lbl_age_badge.setText(f"年龄指定: {age_rating}" if age_rating else "年龄指定: -")

        languages = data.get('languages', '')
        lang_display = languages[:15] + "..." if languages and len(languages) > 15 else languages
        self.lbl_lang_badge.setText(f"语言: {lang_display}" if languages else "语言: -")
        self.lbl_lang_badge.setToolTip(languages if languages else "")

        tags = data.get('tags', [])
        # === 新的动态创建标签小框的代码 (替换上面的旧代码) ===
        # 1. 清空上一个项目留下的所有旧标签
        while self.tags_layout.count():
            child = self.tags_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        # 2. 获取当前项目的标签列表
        tags = data.get('tags', [])

        # 3. 定义小框的样式
        tag_badge_style = """
            QLabel {
                background-color: #f3e5f5;
                border: 1px solid #ce93d8;
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 11px;
                color: #555;
            }
        """

        # 4. 遍历标签列表，为每个标签创建一个小框
        if tags:
            for tag_text in tags:
                tag_label = QLabel(tag_text)
                tag_label.setStyleSheet(tag_badge_style)
                tag_label.setToolTip(tag_text)  # 鼠标悬浮时显示完整标签名
                self.tags_layout.addWidget(tag_label)
        # === 替换结束 ===

        # Update Open Button Text based on type
        path = data.get('path', '')
        if os.path.isfile(path):
             self.open_btn.setText("打开文件")
        else:
             self.open_btn.setText("打开文件夹")

        cover_path = data.get('cover_path', '')
        self.current_detail_cover_path = cover_path # Store for viewer

        if cover_path and os.path.exists(cover_path):
            pix = QPixmap(cover_path)
            if not pix.isNull():
                self.detail_cover.setPixmap(pix.scaled(
                    self.detail_cover.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation
                ))
            else:
                self.detail_cover.setText("Invalid Image")
        else:
            self.detail_cover.setText("No Cover")
            self.detail_cover.clear() # Clear any previous pixmap

    def _show_full_cover(self):
        if hasattr(self, 'current_detail_cover_path') and self.current_detail_cover_path and os.path.exists(self.current_detail_cover_path):
             dialog = ImageViewerDialog(self.current_detail_cover_path, self)
             dialog.exec()

    def _add_item_dialog(self):
        last_path = StateManager().get_last_path("asmr_add")
        path = QFileDialog.getExistingDirectory(self, "选择ASMR文件夹", last_path)
        if path:
            StateManager().set_last_path("asmr_add", path)
            folder_name = os.path.basename(path)
            # Try detect RJ
            rj_match = re.search(r'(RJ\d+)', folder_name, re.IGNORECASE)
            rj_code = rj_match.group(1).upper() if rj_match else ""

            new_item = {
                'uuid': str(datetime.datetime.now().timestamp()),
                'title': folder_name,
                'path': path,
                'rj_code': rj_code,
                'circle': "",
                'added_date': str(datetime.date.today())
            }

            # Attempt to find local cover
            local_cover = self._find_local_cover(path)
            if local_cover:
                new_item['cover_path'] = local_cover

            # Attempt to parse detailed info from name
            info = self._parse_filename_info(folder_name)
            if info.get('circle'): new_item['circle'] = info['circle']
            if info.get('rj_code') and not new_item['rj_code']: new_item['rj_code'] = info['rj_code']

            self.data_store.append(new_item)
            self._save_data()
            self._refresh_nav()    # 刷新左侧分类计数
            self._refresh_items()  # 刷新中间列表

    def _parse_filename_info(self, filename):
        info = {'circle': '', 'rj_code': ''}

        # 1. RJ Code
        # Extract RJ followed by 6+ digits
        rj_match = re.search(r'(RJ\d{6,})', filename, re.IGNORECASE)
        if rj_match:
            info['rj_code'] = rj_match.group(1).upper()

        # User requested ONLY RJ extraction logic.
        # Previous heuristics for Circle extraction from brackets were too aggressive
        # (e.g. matching tags like [3DASMR] or [ASMR]).
        # So we skip automatic circle extraction now.

        return info

    def _find_local_cover(self, path, extract_media=True):
        """
        Attempt to find a local cover image for the given path (folder or file).
        """
        valid_exts = {'.jpg', '.jpeg', '.png', '.bmp', '.webp'}

        if os.path.isdir(path):
            # Check for common names first
            common_names = ['cover', 'folder', 'main', 'poster', 'front']
            for name in common_names:
                for ext in valid_exts:
                    attempt = os.path.join(path, name + ext)
                    if os.path.exists(attempt):
                        return attempt
                    # Also try capitalized
                    attempt = os.path.join(path, name.title() + ext)
                    if os.path.exists(attempt):
                        return attempt

            # If not found, grab the first valid image file
            try:
                for entry in os.listdir(path):
                    _, ext = os.path.splitext(entry)
                    if ext.lower() in valid_exts:
                        return os.path.join(path, entry)
            except:
                pass

        else:
            # It's a file.

            # 1. Check for sidecar image with same name
            base_path = os.path.splitext(path)[0]
            for ext in valid_exts:
                attempt = base_path + ext
                if os.path.exists(attempt):
                    return attempt

            # 2. Extract from Media (Video/Audio)
            if not extract_media:
                return None
            lower_path = path.lower()
            file_hash = hashlib.md5(path.encode('utf-8')).hexdigest()

            # Video
            video_exts = {'.mp4', '.mkv', '.avi', '.mov', '.webm', '.ts', '.m2ts', '.wmv'}
            if any(lower_path.endswith(x) for x in video_exts):
                cache_name = f"thumb_vid_{file_hash}.jpg"
                cache_path = os.path.join(COVERS_DIR, cache_name)
                if os.path.exists(cache_path):
                    # logger.info(f"Using cached video thumb: {cache_path}")
                    return cache_path

                logger.info(f"Attempting to generate video thumb for: {path}")
                if self._generate_video_thumbnail(path, cache_path):
                    logger.info(f"Generated video thumb: {cache_path}")
                    return cache_path
                else:
                    logger.warning(f"Failed to generate video thumb for: {path}")

            # Audio
            audio_exts = {'.mp3', '.flac', '.m4a', '.ogg'}
            if any(lower_path.endswith(x) for x in audio_exts):
                cache_name = f"thumb_aud_{file_hash}.jpg"
                cache_path = os.path.join(COVERS_DIR, cache_name)
                if os.path.exists(cache_path):
                    return cache_path
                if self._extract_audio_cover(path, cache_path):
                    return cache_path

        return None

    def _generate_video_thumbnail(self, video_path, save_path):
        try:
            import cv2
            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened():
                logger.warning(f"cv2 failed to open video: {video_path}")
                return False

            # Try to grab a frame at 15% to avoid black screens at start
            frame_count = cap.get(cv2.CAP_PROP_FRAME_COUNT)
            if frame_count > 100:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_count * 0.15))

            ret, frame = cap.read()
            worked = False
            if ret:
                cv2.imwrite(save_path, frame)
                worked = True
            else:
                logger.warning(f"cv2 failed to read frame from: {video_path}")

            cap.release()
            return worked
        except ImportError:
            logger.error("opencv-python not found. Please install it with 'pip install opencv-python' to enable video thumbnails.")
            return False
        except Exception as e:
            logger.error(f"Error generating video thumbnail: {e}")
            return False

    def _extract_audio_cover(self, audio_path, save_path):
        try:
            import mutagen
            from mutagen import File

            # Use Mutagen File to auto-detect type
            f = File(audio_path)
            if not f: return False

            artwork_data = None

            # Handle ID3 (MP3, etc)
            if hasattr(f, 'tags') and f.tags:
                for key in f.tags.keys():
                    if key.startswith('APIC:'): # APIC:Frame
                        artwork_data = f.tags[key].data
                        break

            # Handle FLAC / Vorbis comments pictures
            if not artwork_data and hasattr(f, 'pictures') and f.pictures:
                artwork_data = f.pictures[0].data

            # Save if found
            if artwork_data:
                with open(save_path, 'wb') as out_f:
                    out_f.write(artwork_data)
                return True

        except ImportError:
             logger.info("mutagen not found. Skipping audio cover extraction.")
        except Exception as e:
             logger.error(f"Error extracting audio cover: {e}")

        return False

    def _scan_folder_dialog(self):
        last_path = StateManager().get_last_path("asmr_scan")
        root_path = QFileDialog.getExistingDirectory(self, "选择包含多个ASMR的根目录", last_path)
        if not root_path:
            return

        StateManager().set_last_path("asmr_scan", root_path)

        count = 0
        valid_exts = {'.zip', '.rar', '.7z', '.7zip',
                      '.mp4', '.mkv', '.avi', '.mov', '.webm', '.ts', '.m2ts',
                      '.mp3', '.wav', '.flac', '.m4a', '.wma', '.aac', '.ogg'}

        for entry in os.listdir(root_path):
            full_path = os.path.join(root_path, entry)
            is_dir = os.path.isdir(full_path)

            # Determine if we should process this entry
            should_add = False
            if is_dir:
                should_add = True
            else:
                # Check extension
                _, ext = os.path.splitext(entry)
                if ext.lower() in valid_exts:
                    should_add = True

            if should_add:
                # Check if already exists
                if any(x.get('path') == full_path for x in self.data_store):
                    continue

                # Parse info
                info = self._parse_filename_info(entry)

                new_item = {
                    'uuid': str(datetime.datetime.now().timestamp()) + str(count),
                    'title': entry,
                    'path': full_path,
                    'rj_code': info.get('rj_code', ''),
                    'circle': info.get('circle', ''),
                    'added_date': str(datetime.date.today())
                }

                # Attempt to find local cover
                local_cover = self._find_local_cover(full_path, extract_media=False)
                if local_cover:
                    new_item['cover_path'] = local_cover

                self.data_store.append(new_item)
                count += 1

        if count > 0:
            self._save_data()
            self._refresh_nav()    # 刷新左侧分类计数
            self._refresh_items()  # 刷新中间列表
            QMessageBox.information(self, "扫描完成", f"已添加 {count} 个新项目")
        else:
            QMessageBox.information(self, "扫描完成", "未发现新项目")

    def _fetch_metadata(self):
        rj_code = self.edit_rj.text().strip()
        if not rj_code:
            QMessageBox.warning(self, "错误", "请先填写RJ号")
            return

        self.fetch_thread = DLsiteScraper(rj_code)
        self.fetch_thread.finished.connect(self._on_metadata_fetched)
        self.fetch_thread.error.connect(lambda e: QMessageBox.warning(self, "抓取失败", e))
        self.fetch_thread.start()

        # We can add a simple loading indicator
        self.detail_cover.setText("Loading...")

    def _on_metadata_fetched(self, data):
        self.edit_title.setText(data.get('title', ''))
        self.edit_circle.setText(data.get('circle', ''))
        self.edit_cv.setText(data.get('cv', ''))
        self.edit_tags.setText(", ".join(data.get('tags', [])))

        # Update info badges with fetched data
        circle = data.get('circle', '')
        self.lbl_circle_badge.setText(f"社团: {circle}" if circle else "社团: -")
        self.lbl_circle_badge.setToolTip(circle if circle else "")

        series = data.get('series', '')
        self.lbl_series_badge.setText(f"系列: {series}" if series else "系列: -")
        self.lbl_series_badge.setToolTip(series if series else "")

        cv = data.get('cv', '')
        cv_display = cv[:25] + "..." if cv and len(cv) > 25 else cv
        self.lbl_cv_badge.setText(f"声优: {cv_display}" if cv else "声优: -")
        self.lbl_cv_badge.setToolTip(cv if cv else "")

        age_rating = data.get('age_rating', '')
        self.lbl_age_badge.setText(f"年龄指定: {age_rating}" if age_rating else "年龄指定: -")

        languages = data.get('languages', '')
        lang_display = languages[:15] + "..." if languages and len(languages) > 15 else languages
        self.lbl_lang_badge.setText(f"语言: {lang_display}" if languages else "语言: -")
        self.lbl_lang_badge.setToolTip(languages if languages else "")

        # === 新的、正确的标签更新代码 ===
        # 1. 清空上一个项目留下的所有旧标签
        while self.tags_layout.count():
            child = self.tags_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        # 2. 定义小框的样式 (可以复用，但在这里写更清晰)
        tag_badge_style = """
            QLabel {
                background-color: #f3e5f5;
                border: 1px solid #ce93d8;
                border-radius: 4px;
                padding: 2px 6px;
                font-size: 11px;
                color: #555;
            }
        """

        # 3. 获取新抓取的标签列表，并创建小框
        tags = data.get('tags', [])
        if tags:
            for tag_text in tags:
                tag_label = QLabel(tag_text)
                tag_label.setStyleSheet(tag_badge_style)
                tag_label.setToolTip(tag_text)
                self.tags_layout.addWidget(tag_label)
        # === 代码替换结束 ===

        # Store fetched extra fields temporarily for saving
        self._fetched_extra_data = {
            'series': series,
            'age_rating': age_rating,
            'languages': languages
        }

        # Download cover
        if data.get('cover_url'):
            self._download_cover(data['cover_url'], data['rj_code'])

        # Auto-save changes silently
        self._save_current_item(silent=True)

        # Single confirmation
        QMessageBox.information(self, "成功", "抓取成功并已自动保存")

    def _download_cover(self, url, rj_code):
        try:
            # DLsite usually needs https
            if url.startswith('//'):
                url = 'https:' + url

            proxies = get_proxy_config()
            resp = requests.get(url, stream=True, proxies=proxies, timeout=(5, 20))
            if resp.status_code == 200:
                ext = url.split('.')[-1].split('?')[0] # jpg or png
                # Sanitize rj_code
                safe_rj = "".join(x for x in rj_code if x.isalnum())
                filename = f"{safe_rj}.{ext}" if safe_rj else f"temp_{int(datetime.datetime.now().timestamp())}.{ext}"
                save_path = os.path.join(COVERS_DIR, filename)

                with open(save_path, 'wb') as f:
                    resp.raw.decode_content = True
                    shutil.copyfileobj(resp.raw, f)

                self.current_cover_path = save_path
                self.detail_cover.setPixmap(QPixmap(save_path).scaled(200, 200, Qt.AspectRatioMode.KeepAspectRatio))

        except Exception as e:
            logger.error(f"Failed to download cover: {e}")

    def _save_current_item(self, silent=False):
        if not self.current_item_uuid: return

        for item in self.data_store:
            if item.get('uuid') == self.current_item_uuid:
                item['title'] = self.edit_title.text()
                item['rj_code'] = self.edit_rj.text()
                item['circle'] = self.edit_circle.text()
                item['cv'] = self.edit_cv.text()
                item['tags'] = [t.strip() for t in self.edit_tags.text().split(',') if t.strip()]
                item['my_category'] = self.edit_category.currentText().strip()


                # Save extra DLsite fields if available
                if hasattr(self, '_fetched_extra_data') and self._fetched_extra_data:
                    if self._fetched_extra_data.get('series'):
                        item['series'] = self._fetched_extra_data['series']
                    if self._fetched_extra_data.get('age_rating'):
                        item['age_rating'] = self._fetched_extra_data['age_rating']
                    if self._fetched_extra_data.get('languages'):
                        item['languages'] = self._fetched_extra_data['languages']
                    # Clear the temporary data after saving
                    self._fetched_extra_data = None

                if hasattr(self, 'current_cover_path'):
                    item['cover_path'] = self.current_cover_path
                    try:
                         del self.current_cover_path # Reset
                    except: pass

                break

        self._save_data()
        self._refresh_nav() # 刷新数量
        self._refresh_items() # 刷新列表（如果当前分类不再匹配，项目会从列表消失）
        if not silent:
            QMessageBox.information(self, "保存", "修改已保存")


    def _open_item_path(self):
        path = self.path_lbl.text()
        if os.path.exists(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        else:
             QMessageBox.warning(self, "错误", "路径不存在")

    def _delete_current_item(self):
        # Kept for compatibility if called internally, but UI now uses _delete_selected_items
        self._delete_selected_items()

    def _delete_selected_items(self):
        selected_items = self.item_list.selectedItems()
        if not selected_items:
            return

        uuids_to_delete = set()
        for item in selected_items:
            uuid = item.data(Qt.ItemDataRole.UserRole)
            if uuid:
                uuids_to_delete.add(uuid)

        if not uuids_to_delete: return

        count = len(uuids_to_delete)
        msg = f"确定要删除这 {count} 个条目吗？(不会删除本地文件)"
        confirm = QMessageBox.question(self, "确认删除", msg,
                                       QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)

        if confirm == QMessageBox.StandardButton.Yes:
            self.data_store = [x for x in self.data_store if x.get('uuid') not in uuids_to_delete]
            for uid in uuids_to_delete:
                if uid in self._item_widget_cache:
                    del self._item_widget_cache[uid]
                if uid in self._item_widget_signatures:
                    del self._item_widget_signatures[uid]
                if uid in self._item_list_item_cache:
                    del self._item_list_item_cache[uid]
            self._save_data()
            self._refresh_nav()
            self._refresh_items()
            self.detail_panel.setVisible(False)
            self.current_item_uuid = None

    def _show_context_menu(self, position):
        # 使用 item_list 而不是 tree_widget
        selected_items = self.item_list.selectedItems()
        if not selected_items:
            return

        uuids = []
        for item in selected_items:
            uid = item.data(Qt.ItemDataRole.UserRole)
            if uid:
                uuids.append(uid)

        if not uuids:
            return

        menu = QMenu()

        delete_action = QAction("删除选中项目", self)
        delete_action.triggered.connect(self._delete_selected_items)
        menu.addAction(delete_action)

        cat_menu = menu.addMenu("移动到分类")

        # Collect all categories
        all_cats = set(self.user_categories)
        all_cats.add("未分类")
        for item in self.data_store:
            c = item.get('my_category')
            if c: all_cats.add(c)

        for cat in sorted(list(all_cats)):
            action = QAction(cat, self)
            action.triggered.connect(lambda checked, c=cat: self._batch_set_category(uuids, c))
            cat_menu.addAction(action)

        # 允许创建新分类
        new_cat_action = QAction("新建分类并移动...", self)
        new_cat_action.triggered.connect(lambda: self._batch_set_new_category(uuids))
        cat_menu.addAction(new_cat_action)

        menu.addSeparator()

        if len(uuids) == 1:
            # Single item actions
            fetch_action = QAction("抓取信息 (DLsite)", self)
            fetch_action.triggered.connect(self._fetch_metadata_context)
            menu.addAction(fetch_action)
        else:
            batch_fetch_action = QAction(f"批量抓取信息 ({len(uuids)}个)", self)
            batch_fetch_action.triggered.connect(lambda: self._batch_fetch_metadata(uuids))
            menu.addAction(batch_fetch_action)

        menu.exec(self.item_list.viewport().mapToGlobal(position))

    def _batch_set_new_category(self, uuids):
        text, ok = QInputDialog.getText(self, "新建分类", "请输入新分类名称:")
        if ok and text:
            self._batch_set_category(uuids, text.strip())

    def _batch_set_category(self, uuids, category):
        count = 0
        for item in self.data_store:
            if item.get('uuid') in uuids:
                item['my_category'] = category
                count += 1

        if count > 0:
            self._save_data()
            self._refresh_nav()
            self._refresh_items()
            # If detail panel is showing one of these items, update it
            if self.current_item_uuid in uuids:
                self.edit_category.setCurrentText(category)
    def _fetch_metadata_context(self):
        # Trigger fetch for the currently selected single item (which is also displayed in detail panel)
        # Check if detail panel is showing the right item
        if self.current_item_uuid:
             self._fetch_metadata()

    def _batch_fetch_metadata(self, uuids):
        # Simple batch fetch logic
        # Warning: DLsite might rate limit.
        confirm = QMessageBox.question(self, "批量抓取", f"确定要尝试为 {len(uuids)} 个项目抓取信息吗？\n主要基于文件夹名称中的RJ号。", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if confirm != QMessageBox.StandardButton.Yes:
            return

        success_count = 0

        # Create a progress dialog or just run in background?
        # For simplicity, we'll spawn threads but strictly serial to be safe?
        # Or just one worker that does them sequentially.

        # Let's create a BatchFetchWorker class locally or here
        self.batch_worker = BatchFetchWorker(self.data_store, uuids)
        self.batch_worker.item_updated.connect(self._on_batch_item_updated)
        self.batch_worker.finished.connect(self._on_batch_fetch_finished)
        self.batch_worker.start()

    def _on_batch_item_updated(self, uuid):
        # Refresh specific item in tree if visible?
        # Actually just refreshing the whole list is easier or finding the item.
        self._refresh_tree_item(uuid)

    def _on_batch_fetch_finished(self):
        self._save_data()
        QMessageBox.information(self, "完成", "批量抓取完成")

    def _refresh_tree_item(self, uuid):
        item = self._item_list_item_cache.get(uuid)
        if not item:
            return
        data = next((x for x in self.data_store if x.get('uuid') == uuid), None)
        if data:
            # 强制重建对应条目组件
            self._item_widget_signatures.pop(uuid, None)
            widget = self._ensure_item_widget(uuid, data)
            self.item_list.setItemWidget(item, widget)
