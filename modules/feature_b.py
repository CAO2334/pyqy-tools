import os
import traceback
import shutil
import subprocess
import json
import re
import sys
import ctypes
from .config_manager import StateManager
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                             QLineEdit, QFileDialog, QTableWidget, QTableWidgetItem,
                             QSpinBox, QHeaderView, QFrame, QMessageBox, QAbstractItemView,
                             QComboBox, QCheckBox,
                             QMenu, QApplication)
from PyQt6.QtCore import QObject, QThread, pyqtSignal, Qt, pyqtSlot, QMimeData, QUrl, QTimer, QProcess, QItemSelectionModel
from PyQt6.QtGui import QDrag, QAction, QDesktopServices


# 定义支持的视频文扩展名
VIDEO_EXTENSIONS = ('.mp4', '.mkv', '.avi', '.mov', '.wmv', '.flv', '.webm', '.mpg', '.mpeg', '.av1')
AUDIO_EXTENSIONS = ('.wav',)
MODE_VIDEO = "video"
MODE_AUDIO_FLAC = "audio_flac"


class DragDropTableWidget(QTableWidget):
    """
    支持向外拖拽文件，同时也支持接收外部文件拖入的表格组件。
    """
    # 定义信号：当有文件拖入时触发，传递文件路径列表
    files_dropped = pyqtSignal(list)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.allowed_extensions = VIDEO_EXTENSIONS
        self.setDragEnabled(True)
        # 【修改】改为支持 DragDrop (既能拖出也能拖入)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        # 【修改】显式允许接收 Drop
        self.setAcceptDrops(True)
        # 显示拖放指示器
        self.setDropIndicatorShown(True)

    def dragEnterEvent(self, event):
        """当拖拽进入组件区域时触发"""
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        """当在组件区域内移动时触发"""
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        """当释放鼠标进行放置时触发"""
        # 如果拖拽源是表格自己（比如内部行排序），则忽略
        if event.source() == self:
            event.ignore()
            return

        if event.mimeData().hasUrls():
            files = []
            for url in event.mimeData().urls():
                path = url.toLocalFile()
                # 简单的过滤：必须是文件且后缀名匹配
                if os.path.isfile(path) and path.lower().endswith(self.allowed_extensions):
                    files.append(path)

            if files:
                # 发送信号给主界面处理数据添加
                self.files_dropped.emit(files)
                event.accept()
        else:
            event.ignore()

    def set_allowed_extensions(self, extensions):
        self.allowed_extensions = tuple(ext.lower() for ext in extensions) if extensions else VIDEO_EXTENSIONS

    def startDrag(self, supportedActions):
        """保留原有的向外拖拽功能"""
        selected_items = self.selectedItems()
        if not selected_items:
            return

        mime_data = QMimeData()
        urls = []
        paths = set()
        path_column_index = max(0, self.columnCount() - 1)  # 路径列固定放在最后一列

        for item in selected_items:
            row = item.row()
            path_item = self.item(row, path_column_index)
            if path_item:
                # 优先读取 UserRole 数据
                path = path_item.data(Qt.ItemDataRole.UserRole) or path_item.text()
                if path:
                    paths.add(path)

        for path in paths:
            if os.path.exists(path):
                urls.append(QUrl.fromLocalFile(path))

        if not urls:
            return

        mime_data.setUrls(urls)
        drag = QDrag(self)
        drag.setMimeData(mime_data)
        drag.exec(Qt.DropAction.CopyAction)


class Worker(QObject):
    # 定义信号，用于线程与主线程之间的通信
    progress_update = pyqtSignal(str)  # 更新进度的信号
    row_found = pyqtSignal(dict)  # 找到符合条件的文件时的信号
    finished = pyqtSignal(str)  # 任务完成时的信号

    def __init__(self):
        super().__init__()
        self._is_running = False  # 标记任务是否正在运行

    @pyqtSlot(str, int, int, str, bool)
    def start_new_task(self, folder_path, metric_threshold, size_threshold_mb, scan_mode, analyze_flac):
        """开始新的扫描任务"""
        if self._is_running: return
        self._is_running = True

        ffprobe_path = self._find_binary_path('ffprobe.exe', 'ffprobe')
        ffmpeg_path = self._find_binary_path('ffmpeg.exe', 'ffmpeg')
        if scan_mode == MODE_VIDEO and not ffprobe_path:
            self.finished.emit("错误: 未找到 'ffprobe'。请确保已安装 FFmpeg 并配置了环境变量，或将其放在程序目录下。")
            self._is_running = False
            return
        if scan_mode == MODE_AUDIO_FLAC and analyze_flac and not ffmpeg_path:
            self.finished.emit("错误: 未找到 'ffmpeg'。请确保已安装 FFmpeg 并配置了环境变量，或将其放在程序目录下。")
            self._is_running = False
            return

        self.progress_update.emit("开始扫描...")
        matched_count = 0

        # 【修改】修复 Windows 下 subprocess 参数冲突
        creation_flags = 0
        close_fds_val = True
        if os.name == 'nt':
            creation_flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
            # Windows 下使用重定向管道时，通常不能设置 close_fds=True
            close_fds_val = False

        target_extensions = VIDEO_EXTENSIONS if scan_mode == MODE_VIDEO else AUDIO_EXTENSIONS

        for dirpath, _, filenames in os.walk(folder_path):
            # 遍历文件夹中的所有文件
            if not self._is_running: break
            for filename in filenames:
                # 检查文件是否为目标文件
                if not self._is_running: break
                if filename.lower().endswith(target_extensions):
                    full_path = os.path.join(dirpath, filename)
                    try:
                        file_size_bytes = os.path.getsize(full_path)
                        file_size_mb = round(file_size_bytes / (1024 * 1024), 2)
                        if file_size_mb <= size_threshold_mb: continue
                    except OSError:
                        self.progress_update.emit(f"警告: 无法获取 '{filename}' 的文件大小，已跳过。")
                        continue
                    self.progress_update.emit(f"正在分析: {filename}")
                    if scan_mode == MODE_VIDEO:
                        try:
                            command = [ffprobe_path, '-v', 'quiet', '-print_format', 'json', '-show_format', full_path]
                            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                       creationflags=creation_flags, close_fds=close_fds_val)
                            stdout_bytes, stderr_bytes = process.communicate()
                            if process.returncode == 0:
                                output_str = stdout_bytes.decode('utf-8', errors='ignore')
                                if output_str:
                                    metadata = json.loads(output_str)
                                    if 'format' in metadata and 'bit_rate' in metadata['format']:
                                        bit_rate_bps = int(metadata['format']['bit_rate'])
                                        bit_rate_kbps = round(bit_rate_bps / 1000)
                                        if bit_rate_kbps > metric_threshold:
                                            row_info = {
                                                'name': filename,
                                                'value1': file_size_mb,
                                                'value2': bit_rate_kbps,
                                                'value3': None,
                                                'path': full_path,
                                            }
                                            self.row_found.emit(row_info)
                                            matched_count += 1
                            else:
                                error_message = stderr_bytes.decode('utf-8', errors='ignore').strip()
                                self.progress_update.emit(f"警告: 分析 '{filename}' 失败。ffprobe 错误: {error_message}")
                        except (json.JSONDecodeError, KeyError):
                            self.progress_update.emit(f"警告: 解析 '{filename}' 的元数据失败。")
                        except Exception as e:
                            self.progress_update.emit(f"未知错误在处理 '{filename}': {e}")
                    else:
                        try:
                            if analyze_flac:
                                flac_size_bytes = self._estimate_flac_size_bytes(
                                    ffmpeg_path, full_path, creation_flags, close_fds_val
                                )
                                if flac_size_bytes is None:
                                    continue
                                if file_size_bytes <= 0:
                                    continue
                                compress_ratio = (flac_size_bytes / file_size_bytes) * 100.0
                                if compress_ratio <= metric_threshold:
                                    row_info = {
                                        'name': filename,
                                        'value1': file_size_mb,
                                        'value2': round(compress_ratio, 2),
                                        'value3': round(flac_size_bytes / (1024 * 1024), 2),
                                        'path': full_path,
                                    }
                                    self.row_found.emit(row_info)
                                    matched_count += 1
                            else:
                                row_info = {
                                    'name': filename,
                                    'value1': file_size_mb,
                                    'value2': None,
                                    'value3': None,
                                    'path': full_path,
                                }
                                self.row_found.emit(row_info)
                                matched_count += 1
                        except Exception as e:
                            self.progress_update.emit(f"未知错误在处理 '{filename}': {e}")
        if self._is_running:
            if scan_mode == MODE_VIDEO:
                self.finished.emit(f"扫描完成！共找到 {matched_count} 个符合条件的视频。")
            else:
                if analyze_flac:
                    self.finished.emit(f"扫描完成！共找到 {matched_count} 个可有效压缩为 FLAC 的 WAV。")
                else:
                    self.finished.emit(f"扫描完成！共找到 {matched_count} 个 WAV。")
        else:
            self.finished.emit(f"任务被用户中止。已找到 {matched_count} 个文件。")
        self._is_running = False

    def _find_binary_path(self, local_name, command_name):
        binary_path = shutil.which(command_name)
        if binary_path:
            return binary_path
        possible_paths = [
            os.path.join(os.getcwd(), local_name),
            os.path.join(os.getcwd(), 'bin', local_name),
        ]
        for p in possible_paths:
            if os.path.exists(p):
                return p
        return None

    def _estimate_flac_size_bytes(self, ffmpeg_path, full_path, creation_flags, close_fds_val):
        command = [
            ffmpeg_path,
            '-v', 'error',
            '-i', full_path,
            '-map_metadata', '-1',
            '-c:a', 'flac',
            '-f', 'flac',
            '-'
        ]
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creation_flags,
            close_fds=close_fds_val
        )
        total_size = 0
        try:
            while True:
                if not self._is_running:
                    process.kill()
                    return None
                chunk = process.stdout.read(1024 * 1024)
                if not chunk:
                    break
                total_size += len(chunk)
            _, stderr_bytes = process.communicate()
            if process.returncode != 0:
                error_message = stderr_bytes.decode('utf-8', errors='ignore').strip()
                if error_message:
                    self.progress_update.emit(f"警告: FLAC 分析失败。{error_message}")
                return None
            return total_size
        finally:
            if process.poll() is None:
                process.kill()

    def stop_task(self):
        """停止当前任务"""
        self._is_running = False


class FeatureBWidget(QWidget):
    feature_name = "视频筛选器"  # 功能名称
    trigger_scan = pyqtSignal(str, int, int, str, bool)  # folder, metric_threshold, size_threshold, mode, analyze_flac

    def __init__(self):
        super().__init__()
        self._result_paths = set()
        self._pending_videos = []
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(False)
        self._flush_timer.setInterval(80)
        self._flush_timer.timeout.connect(self._flush_pending_videos)
        self._setup_ui()  # 初始化用户界面
        self.setup_worker_thread()  # 设置后台线程

    def hideEvent(self, event):
        """隐藏时停止正在进行的扫描"""
        super().hideEvent(event)
        if hasattr(self, 'worker'):
            self.worker.stop_task()  # 取消当前任务
        if self._flush_timer.isActive():
            self._flush_timer.stop()

    def setup_worker_thread(self):
        """创建、连接并启动一个可长期重用的后台线程和Worker。"""
        self.worker = Worker()
        self.thread = QThread()
        self.worker.moveToThread(self.thread)

        self.worker.progress_update.connect(self.update_status)
        self.worker.row_found.connect(self.add_video_to_table)
        self.worker.finished.connect(self.on_scan_finished)

        self.trigger_scan.connect(self.worker.start_new_task)

        # 【最终修正】
        # 线程的退出(quit)由主窗口(widget)的销毁(destroyed)信号触发。
        # 线程的删除(deleteLater)由它自己的完成(finished)信号触发。
        # 我们不再连接 worker.finished 到 worker.deleteLater，因为worker需要被重���。
        self.thread.finished.connect(self.thread.deleteLater)
        self.destroyed.connect(self.thread.quit)

        self.thread.start()

    def handle_dropped_files(self, file_paths):
        """处理拖入的文件列表"""
        mode = self._current_mode()
        analyze_flac = self._should_analyze_flac()
        # 尝试获取 ffprobe 路径用于简单分析
        ffprobe_path = shutil.which('ffprobe')
        if not ffprobe_path:
            # 简单回退查找
            if os.path.exists(os.path.join(os.getcwd(), 'ffprobe.exe')):
                ffprobe_path = os.path.join(os.getcwd(), 'ffprobe.exe')
        ffmpeg_path = shutil.which('ffmpeg')
        if not ffmpeg_path and os.path.exists(os.path.join(os.getcwd(), 'ffmpeg.exe')):
            ffmpeg_path = os.path.join(os.getcwd(), 'ffmpeg.exe')

        count = 0
        for raw_path in file_paths:
            full_path = os.path.normpath(raw_path)
            # 1. 查重：避免重复添加
            if full_path in self._result_paths:
                continue

            try:
                # 2. 获取基本信息
                file_size_bytes = os.path.getsize(full_path)
                file_size_mb = round(file_size_bytes / (1024 * 1024), 2)
                filename = os.path.basename(full_path)

                bitrate_kbps = 0
                metric_value = None
                flac_size = None

                if mode == MODE_VIDEO:
                    if ffprobe_path:
                        try:
                            cmd = [ffprobe_path, '-v', 'quiet', '-print_format', 'json', '-show_format', full_path]
                            c_flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0

                            result = subprocess.run(cmd, capture_output=True, creationflags=c_flags)
                            if result.returncode == 0:
                                metadata = json.loads(result.stdout)
                                if 'format' in metadata and 'bit_rate' in metadata['format']:
                                    bitrate_kbps = round(int(metadata['format']['bit_rate']) / 1000)
                            metric_value = bitrate_kbps
                        except Exception:
                            pass
                else:
                    if analyze_flac and ffmpeg_path:
                        try:
                            c_flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
                            flac_size = self._estimate_flac_size_bytes_sync(
                                ffmpeg_path, full_path, c_flags, os.name != 'nt'
                            )
                            if flac_size is not None and file_size_bytes > 0:
                                metric_value = round((flac_size / file_size_bytes) * 100.0, 2)
                        except Exception:
                            pass

                # 4. 构造数据包并添加
                video_info = {
                    'name': filename,
                    'value1': file_size_mb,
                    'value2': metric_value,
                    'value3': round(flac_size / (1024 * 1024), 2) if (mode == MODE_AUDIO_FLAC and flac_size is not None) else None,
                    'path': full_path
                }
                self.add_video_to_table(video_info)
                count += 1

            except Exception as e:
                print(f"处理文件出错 {full_path}: {e}")

        if count > 0:
            self.update_status(f"已添加 {count} 个拖入的文件。")
            self.update_delete_button_state()

    def _setup_ui(self):
        """设置用户界面"""
        # 创建主布局
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(30, 30, 30, 30)
        main_layout.setSpacing(20)
        main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # --- 标题 ---
        header_frame = QFrame()
        header_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
        """)
        header_layout = QVBoxLayout(header_frame)
        title_label = QLabel(self.feature_name)
        title_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #333; border: none;")
        header_layout.addWidget(title_label)
        self.desc_label = QLabel("扫描并筛选高码率或大文件的视频，支持直接拖拽导出或删除。")
        self.desc_label.setStyleSheet("color: #666; font-size: 13px; border: none;")
        header_layout.addWidget(self.desc_label)
        main_layout.addWidget(header_frame)

        # --- 配置卡片 ---
        config_frame = QFrame()
        config_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
            QLabel {
                font-weight: bold;
                color: #444; border: none;
            }
            QLineEdit, QSpinBox {
                padding: 8px;
                border: 1px solid #ddd;
                border-radius: 4px;
                background-color: #fafafa;
            }
            QLineEdit:focus, QSpinBox:focus {
                border: 1px solid #2196F3;
                background-color: #fff;
            }
            QPushButton {
                background-color: #f5f5f5;
                border: 1px solid #ccc;
                border-radius: 4px;
                padding: 6px 12px;
                color: #333;
            }
            QPushButton:hover {
                background-color: #e0e0e0;
            }
        """)
        config_layout = QVBoxLayout(config_frame)
        config_layout.setContentsMargins(20, 20, 20, 20)
        config_layout.setSpacing(15)

        folder_layout = QHBoxLayout()
        # 文件夹选择部分
        folder_layout.addWidget(QLabel("扫描文件夹:"))
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("请选择要扫描的视频文件夹")
        folder_layout.addWidget(self.folder_edit)
        browse_btn = QPushButton("浏览...")
        browse_btn.clicked.connect(self._select_folder)
        folder_layout.addWidget(browse_btn)
        config_layout.addLayout(folder_layout)

        mode_layout = QHBoxLayout()
        mode_layout.addWidget(QLabel("筛选模式:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("视频筛选（高码率）", MODE_VIDEO)
        self.mode_combo.addItem("音频筛选（WAV 可压缩为 FLAC）", MODE_AUDIO_FLAC)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_layout.addWidget(self.mode_combo)
        mode_layout.addStretch()
        config_layout.addLayout(mode_layout)

        filter_layout = QHBoxLayout()
        # 码率阈值
        self.metric_label = QLabel("码率阈值 (Kbps):")
        filter_layout.addWidget(self.metric_label)
        self.bitrate_spin = QSpinBox()
        self.bitrate_spin.setRange(0, 100000)
        self.bitrate_spin.setValue(10000)
        self.bitrate_spin.setSingleStep(1000)
        filter_layout.addWidget(self.bitrate_spin)

        self.flac_analysis_checkbox = QCheckBox("扫描并显示 FLAC 压缩率（较慢）")
        self.flac_analysis_checkbox.setChecked(True)
        self.flac_analysis_checkbox.stateChanged.connect(self._on_flac_analysis_toggled)
        filter_layout.addWidget(self.flac_analysis_checkbox)

        filter_layout.addSpacing(20)

        # 文件大小阈值
        size_label = QLabel("大小阈值 (MB):")
        filter_layout.addWidget(size_label)
        self.size_spin = QSpinBox()
        self.size_spin.setRange(0, 100000)
        self.size_spin.setValue(100)
        self.size_spin.setSingleStep(100)
        filter_layout.addWidget(self.size_spin)
        filter_layout.addStretch()
        config_layout.addLayout(filter_layout)

        main_layout.addWidget(config_frame)

        # --- 结果表格 ---
        table_frame = QFrame()
        table_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
            QTableWidget {
                border: none;
                gridline-color: #f0f0f0;
                selection-background-color: #e3f2fd;
                selection-color: #333;
            }
            QHeaderView::section {
                background-color: #fafafa;
                padding: 5px;
                border: none;
                border-bottom: 1px solid #ddd;
                font-weight: bold;
                color: #555;
            }
        """)
        table_layout = QVBoxLayout(table_frame)
        table_layout.setContentsMargins(1, 1, 1, 1)

        self.result_table = DragDropTableWidget()
        self.result_table.setColumnCount(5)
        self.result_table.setHorizontalHeaderLabels(["文件名称", "大小 (MB)", "码率 (Kbps)", "目标压缩后大小 (MB)", "完整路径"])
        header = self.result_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(120)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.resizeSection(0, 200)
        header.resizeSection(1, 120)
        header.resizeSection(2, 140)
        header.resizeSection(3, 180)
        header.resizeSection(4, 260)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setSortingEnabled(True)
        self.result_table.setAlternatingRowColors(False) # 自定义样式不需要这个默认的交替色
        self.result_table.setShowGrid(False) # 隐藏网格线更现代
        self.result_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.result_table.customContextMenuRequested.connect(self.show_context_menu)
        self.result_table.doubleClicked.connect(self.open_file_folder) # 双击也可以打开
        table_layout.addWidget(self.result_table)
        self.result_table.files_dropped.connect(self.handle_dropped_files) # 处理拖入
        self.result_table.itemSelectionChanged.connect(self.update_delete_button_state) # 处理按钮状态
        main_layout.addWidget(table_frame)
        self._on_mode_changed(0)

        # --- 操作按钮栏 ---
        action_layout = QHBoxLayout()

        self.scan_button = QPushButton("开始扫描")
        self.scan_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_button.setStyleSheet("""
            QPushButton {
                background-color: #2196F3; 
                color: white; 
                border-radius: 20px; 
                font-size: 14px; 
                font-weight: bold; 
                padding: 10px 30px;
                border: none;
            }
            QPushButton:hover { background-color: #1976D2; }
            QPushButton:pressed { background-color: #0D47A1; }
        """)
        self.scan_button.clicked.connect(self.start_scan)
        action_layout.addWidget(self.scan_button)

        self.stop_button = QPushButton("停止")
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.setEnabled(False)
        self.stop_button.setStyleSheet("""
            QPushButton {
                background-color: #FF5252; 
                color: white; 
                border-radius: 20px; 
                font-size: 14px; 
                font-weight: bold; 
                padding: 10px 30px;
                border: none;
            }
            QPushButton:hover { background-color: #D32F2F; }
            QPushButton:disabled { background-color: #FFCDD2; color: #eee; }
        """)
        self.stop_button.clicked.connect(self.stop_scan)
        action_layout.addWidget(self.stop_button)
        action_layout.addSpacing(20)

        # 1. 选中特殊字符文件按钮
        self.select_special_btn = QPushButton("选中特殊符号")
        self.select_special_btn.setToolTip("选中文件名中包含Emoji或非常规字符的文件")
        self.select_special_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.select_special_btn.setStyleSheet("""
            QPushButton { background-color: #FF9800; color: white; border-radius: 20px; font-weight: bold; padding: 10px 20px; border: none; } 
            QPushButton:hover { background-color: #F57C00; }
        """)
        self.select_special_btn.clicked.connect(self.select_special_files)
        action_layout.addWidget(self.select_special_btn)

        # 2. 一键改名按钮
        self.rename_btn = QPushButton("一键改名")
        self.rename_btn.setToolTip("将选中文件重命名（仅保留中英文数字和常用符号）")
        self.rename_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rename_btn.setStyleSheet("""
            QPushButton { background-color: #4CAF50; color: white; border-radius: 20px; font-weight: bold; padding: 10px 20px; border: none; } 
            QPushButton:hover { background-color: #388E3C; }
        """)
        self.rename_btn.clicked.connect(self.rename_selected_files)
        action_layout.addWidget(self.rename_btn)
        action_layout.addStretch()

        self.delete_button = QPushButton("删除选中项")
        self.delete_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_button.setStyleSheet("""
            QPushButton {
                background-color: #fff; 
                color: #d32f2f; 
                border: 1px solid #d32f2f;
                border-radius: 20px; 
                font-size: 14px; 
                padding: 10px 20px;
            }
            QPushButton:hover { background-color: #ffebee; }
        """)
        self.delete_button.clicked.connect(self.delete_selected_videos)
        action_layout.addWidget(self.delete_button)

        main_layout.addLayout(action_layout)

        # --- 状态栏 ---
        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #777; margin-left: 5px;")
        main_layout.addWidget(self.status_label)

    def update_delete_button_state(self):
        """更新删除按钮的状态"""
        self.delete_button.setEnabled(len(self._get_selected_rows()) > 0)

    def delete_selected_videos(self):
        """删除所有选中的文件到回收站"""
        # 1. 检查依赖库
        try:
            import send2trash
        except ImportError:
            QMessageBox.critical(self, "缺少依赖",
                "错误：需要安装 'send2trash' 库才能使用删除到回收站功能。\n\n请在终端运行: pip install send2trash")
            return

        selected_rows = sorted(self._get_selected_rows(), reverse=True)
        if not selected_rows: return

        risky_paths = self._collect_non_recycle_friendly_paths(selected_rows)
        risk_hint = ""
        if risky_paths:
            risk_hint = (
                f"\n\n警告：检测到 {len(risky_paths)} 个文件位于网络路径/非固定磁盘，"
                "这些文件可能不会进入回收站。"
            )

        reply = QMessageBox.question(self, "确认删除", f"您确定要将选中的 {len(selected_rows)} 个文件移动到回收站吗？{risk_hint}",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.No: return

        selected_total = len(selected_rows)
        deleted_count = 0
        missing_count = 0
        failed_count = 0
        path_column_index = self._path_column_index()

        was_sorting = self.result_table.isSortingEnabled()
        if was_sorting:
            self.result_table.setSortingEnabled(False)

        try:
            for row in selected_rows:
                path_item = self.result_table.item(row, path_column_index)
                if not path_item:
                    continue

                # 获取存储在 UserRole 里的完整路径
                full_path = path_item.data(Qt.ItemDataRole.UserRole)
                if not full_path:
                    full_path = path_item.text()

                # 规范化路径
                full_path = os.path.normpath(full_path)

                if os.path.exists(full_path):
                    try:
                        # 【修改】直接使用完整路径删除，不切换目录
                        send2trash.send2trash(full_path)
                        self._result_paths.discard(full_path)
                        self.result_table.removeRow(row)
                        deleted_count += 1
                    except Exception as e:
                        error_msg = f"无法删除 '{os.path.basename(full_path)}': {e}"
                        print(error_msg)
                        self.update_status(f"错误: {error_msg}")
                        failed_count += 1
                else:
                    self.update_status(f"警告: 文件已不存在 '{os.path.basename(full_path)}'")
                    self._result_paths.discard(full_path)
                    self.result_table.removeRow(row)
                    missing_count += 1
        finally:
            if was_sorting:
                self.result_table.setSortingEnabled(True)

        self.update_status(
            f"操作完成：选中 {selected_total}，回收站 {deleted_count}，已不存在 {missing_count}，失败 {failed_count}。"
        )
        self.update_delete_button_state()

    def is_special_filename(self, filename):
        """判断名称是否包含特殊字符（保留中英文、数字、点、下划线、横杠、括号、空格、方括号）。"""
        # 正则匹配：如果包含除了白名单以外的字符，返回 True
        pattern = re.compile(r'[^\u4e00-\u9fa5a-zA-Z0-9\.\-\_\(\)\[\]（）【】\s]')
        return bool(pattern.search(filename))

    def select_special_files(self):
        """选中列表中所有包含特殊字符的文件"""
        self.result_table.clearSelection()
        selected_model = self.result_table.selectionModel()

        for row in range(self.result_table.rowCount()):
            # 获取完整路径
            path_item = self.result_table.item(row, self._path_column_index())
            if not path_item: continue

            full_path = path_item.data(Qt.ItemDataRole.UserRole) or path_item.text()
            filename = os.path.basename(full_path)
            rel_parent = ""
            scan_root = self.folder_edit.text().strip()
            if scan_root:
                try:
                    abs_root = os.path.abspath(scan_root)
                    abs_path = os.path.abspath(full_path)
                    if os.path.commonpath([abs_root, abs_path]) == abs_root:
                        rel_parent = os.path.relpath(os.path.dirname(abs_path), abs_root)
                except Exception:
                    rel_parent = ""
            has_special_in_dirs = False
            if rel_parent and rel_parent not in ("", "."):
                for part in rel_parent.split(os.sep):
                    if self.is_special_filename(part):
                        has_special_in_dirs = True
                        break

            if self.is_special_filename(filename) or has_special_in_dirs:
                if selected_model is not None:
                    model_index = self.result_table.model().index(row, 0)
                    selected_model.select(
                        model_index,
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
                    )

        found_count = len(self._get_selected_rows())
        if found_count > 0:
            self.update_status(f"已选中 {found_count} 个包含特殊字符的文件。")
            self.update_delete_button_state()
        else:
            QMessageBox.information(self, "扫描结果", "未发现包含特殊字符的文件名。")

    def rename_selected_files(self):
        """将选中的文件重命名为安全格式"""
        selected_rows = sorted(list(set(item.row() for item in self.result_table.selectedItems())))
        if not selected_rows:
            QMessageBox.warning(self, "提示", "请先选中要改名的文件。")
            return

        reply = QMessageBox.question(self, "确认改名",
                                     f"即将对 {len(selected_rows)} 个文件进行自动改名。\n"
                                     "改名将移除Emoji和特殊符号，仅保留中英文数字和常用符号。\n\n是否继续？",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)

        if reply == QMessageBox.StandardButton.No: return

        success_count = 0
        folder_rename_count = 0
        # 定义非法字符的正则（与 is_special_filename 保持一致）
        pattern = re.compile(r'[^\u4e00-\u9fa5a-zA-Z0-9\.\-\_\(\)\[\]（）【】\s]')
        scan_root = self.folder_edit.text().strip()
        if scan_root:
            scan_root = os.path.abspath(scan_root)
        else:
            # 未选择扫描目录时，降级为“本次选中文件父目录公共路径”
            selected_dirs = []
            for row in selected_rows:
                path_item = self.result_table.item(row, self._path_column_index())
                if not path_item:
                    continue
                p = path_item.data(Qt.ItemDataRole.UserRole) or path_item.text()
                if p:
                    selected_dirs.append(os.path.abspath(os.path.dirname(os.path.normpath(p))))
            scan_root = os.path.commonpath(selected_dirs) if selected_dirs else ""

        renamed_dir_map = {}
        was_sorting = self.result_table.isSortingEnabled()
        if was_sorting:
            self.result_table.setSortingEnabled(False)

        try:
            for row in selected_rows:
                path_item = self.result_table.item(row, self._path_column_index())
                name_item = self.result_table.item(row, 0)
                if not path_item or not name_item:
                    continue

                old_full_path = path_item.data(Qt.ItemDataRole.UserRole) or path_item.text()
                old_full_path = os.path.normpath(old_full_path)
                old_full_path = self._apply_renamed_dir_map(old_full_path, renamed_dir_map)
                if not os.path.exists(old_full_path):
                    continue

                # 先处理扫描目录内路径上的文件夹名特殊符号
                old_full_path, renamed_dirs = self._sanitize_parent_dirs_in_path(
                    old_full_path, scan_root, pattern, renamed_dir_map
                )
                folder_rename_count += renamed_dirs

                dir_name = os.path.dirname(old_full_path)
                old_filename = os.path.basename(old_full_path)
                name_part, ext_part = os.path.splitext(old_filename)

                # 生成新文件名：将非法字符替换为空
                new_name_part = pattern.sub('', name_part).strip()

                # 防止文件名被删空
                if not new_name_part:
                    new_name_part = "renamed_video"

                new_filename = new_name_part + ext_part

                # 如果名字没变，也要回填可能变化过的目录路径
                if new_filename == old_filename:
                    old_recorded = os.path.normpath(path_item.data(Qt.ItemDataRole.UserRole) or path_item.text())
                    path_item.setText(old_full_path)
                    path_item.setData(Qt.ItemDataRole.UserRole, old_full_path)
                    path_item.setToolTip(old_full_path)
                    self._result_paths.discard(old_recorded)
                    self._result_paths.add(old_full_path)
                    continue

                new_full_path = os.path.join(dir_name, new_filename)

                # 处理重名：如果新名字已存在，加 _1, _2
                counter = 1
                while os.path.exists(new_full_path):
                    new_filename = f"{new_name_part}_{counter}{ext_part}"
                    new_full_path = os.path.join(dir_name, new_filename)
                    counter += 1

                try:
                    os.rename(old_full_path, new_full_path)

                    # 更新表格显示和底层数据
                    name_item.setText(new_filename)
                    path_item.setText(new_full_path)
                    path_item.setData(Qt.ItemDataRole.UserRole, new_full_path)
                    path_item.setToolTip(new_full_path)
                    self._result_paths.discard(old_full_path)
                    self._result_paths.add(new_full_path)

                    success_count += 1
                except Exception as e:
                    print(f"改名失败 {old_filename}: {e}")
        finally:
            if was_sorting:
                self.result_table.setSortingEnabled(True)

        self.update_status(
            f"改名完成：成功修改 {success_count} 个文件，修复 {folder_rename_count} 个文件夹名。"
        )

    def _sanitize_component_name(self, name, pattern):
        clean = pattern.sub('', (name or '')).strip()
        return clean or "renamed_folder"

    def _ensure_unique_dir_path(self, target_dir):
        if not os.path.exists(target_dir):
            return target_dir
        parent = os.path.dirname(target_dir)
        base = os.path.basename(target_dir)
        idx = 1
        while True:
            candidate = os.path.join(parent, f"{base}_{idx}")
            if not os.path.exists(candidate):
                return candidate
            idx += 1

    def _apply_renamed_dir_map(self, path, renamed_dir_map):
        if not path or not renamed_dir_map:
            return path
        norm_path = os.path.normpath(path)
        # 优先匹配最长前缀，确保多级目录映射正确
        for old_dir, new_dir in sorted(renamed_dir_map.items(), key=lambda kv: len(kv[0]), reverse=True):
            old_dir = os.path.normpath(old_dir)
            new_dir = os.path.normpath(new_dir)
            if norm_path == old_dir:
                return new_dir
            prefix = old_dir + os.sep
            if norm_path.startswith(prefix):
                return os.path.join(new_dir, norm_path[len(prefix):])
        return norm_path

    def _sanitize_parent_dirs_in_path(self, file_path, scan_root, pattern, renamed_dir_map=None):
        """清理 file_path 在 scan_root 内部的目录名特殊符号，返回(新路径, 修改目录数)。"""
        try:
            abs_file = os.path.abspath(file_path)
            if not scan_root or not os.path.isdir(scan_root):
                return abs_file, 0

            abs_root = os.path.abspath(scan_root)
            if os.path.normcase(os.path.commonpath([abs_root, abs_file])) != os.path.normcase(abs_root):
                return abs_file, 0

            current_parent = abs_root
            rel_dir = os.path.relpath(os.path.dirname(abs_file), abs_root)
            if rel_dir in ("", "."):
                return abs_file, 0

            renamed_count = 0
            for part in rel_dir.split(os.sep):
                old_dir = os.path.join(current_parent, part)
                new_part = self._sanitize_component_name(part, pattern)
                new_dir = os.path.join(current_parent, new_part)

                if os.path.normcase(old_dir) != os.path.normcase(new_dir):
                    if not os.path.exists(old_dir):
                        # 可能已在前序步骤被改名，按新名继续
                        current_parent = new_dir
                        continue
                    if os.path.exists(new_dir):
                        new_dir = self._ensure_unique_dir_path(new_dir)
                    os.rename(old_dir, new_dir)
                    if renamed_dir_map is not None:
                        renamed_dir_map[os.path.normpath(old_dir)] = os.path.normpath(new_dir)
                    renamed_count += 1
                    current_parent = new_dir
                else:
                    current_parent = old_dir

            new_file_path = os.path.join(current_parent, os.path.basename(abs_file))
            return new_file_path, renamed_count
        except Exception as e:
            print(f"目录名清理失败: {e}")
            return file_path, 0

    def _select_folder(self):
        """打开文件夹选择对话框"""
        init_dir = self.folder_edit.text()
        if not init_dir:
            init_dir = StateManager().get_last_path("feature_b_folder")

        folder = QFileDialog.getExistingDirectory(self, "选择扫描文件夹", init_dir)
        if folder:
            self.folder_edit.setText(folder)
            StateManager().set_last_path("feature_b_folder", folder)

    def start_scan(self):
        """开始扫描任务"""
        folder_path = self.folder_edit.text()
        if not folder_path or not os.path.isdir(folder_path):
            self.status_label.setText("错误: 请选择一个有效的文件夹。")
            return
        self.scan_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.result_table.setRowCount(0)
        self._result_paths.clear()
        self._pending_videos.clear()
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        self.status_label.setText("正在准备...")

        # 修正变量名引用
        metric_threshold = self.bitrate_spin.value()
        size_threshold = self.size_spin.value()
        scan_mode = self._current_mode()
        analyze_flac = self._should_analyze_flac()
        # 关闭 FLAC 压缩率分析时，音频模式按“全量 WAV 列表”处理，不再受大小阈值限制。
        if scan_mode == MODE_AUDIO_FLAC and not analyze_flac:
            size_threshold = 0
            self.status_label.setText("正在准备...（音频全量扫描，不启用压缩率/大小阈值）")
        self.trigger_scan.emit(folder_path, metric_threshold, size_threshold, scan_mode, analyze_flac)

    def stop_scan(self):
        """停止扫描任务"""
        if self.worker:
            self.worker.stop_task()
            self.stop_button.setEnabled(False)

    def update_status(self, message):
        """更新状态栏信息"""
        self.status_label.setText(message)

    def add_video_to_table(self, video_info):
        """向缓冲区添加结果，由定时器批量刷新到表格。"""
        raw_path = os.path.normpath(video_info.get('path', ''))
        if not raw_path or raw_path in self._result_paths:
            return

        self._result_paths.add(raw_path)
        self._pending_videos.append({
            'name': video_info.get('name', ''),
            'value1': video_info.get('value1', 0),
            'value2': video_info.get('value2', None),
            'value3': video_info.get('value3', None),
            'path': raw_path
        })

        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_pending_videos(self):
        if not self._pending_videos:
            self._flush_timer.stop()
            return

        batch_size = min(len(self._pending_videos), 100)
        batch = self._pending_videos[:batch_size]
        del self._pending_videos[:batch_size]

        old_count = self.result_table.rowCount()
        was_sorting = self.result_table.isSortingEnabled()
        if was_sorting:
            self.result_table.setSortingEnabled(False)
        self.result_table.setUpdatesEnabled(False)
        self.result_table.setRowCount(old_count + len(batch))

        for idx, video_info in enumerate(batch):
            row_position = old_count + idx

            name_item = QTableWidgetItem(video_info['name'])
            size_item = QTableWidgetItem()
            bitrate_item = QTableWidgetItem()
            target_size_item = QTableWidgetItem()
            path_item = QTableWidgetItem()

            size_item.setData(Qt.ItemDataRole.DisplayRole, video_info['value1'])
            if video_info.get('value2') is None:
                bitrate_item.setText("-")
            else:
                bitrate_item.setData(Qt.ItemDataRole.DisplayRole, video_info['value2'])
            if video_info.get('value3') is None:
                target_size_item.setText("-")
            else:
                target_size_item.setData(Qt.ItemDataRole.DisplayRole, video_info['value3'])

            raw_path = video_info['path']
            path_item.setText(raw_path)
            path_item.setData(Qt.ItemDataRole.UserRole, raw_path)
            path_item.setToolTip(raw_path)

            self.result_table.setItem(row_position, 0, name_item)
            self.result_table.setItem(row_position, 1, size_item)
            self.result_table.setItem(row_position, 2, bitrate_item)
            self.result_table.setItem(row_position, 3, target_size_item)
            self.result_table.setItem(row_position, 4, path_item)

        self.result_table.setUpdatesEnabled(True)
        if was_sorting:
            self.result_table.setSortingEnabled(True)

    def on_scan_finished(self, message):
        """扫描完成后的处理"""
        while self._pending_videos:
            self._flush_pending_videos()
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        listed_count = self.result_table.rowCount()
        self.status_label.setText(f"{message}（列表实际 {listed_count} 项）")
        self.scan_button.setEnabled(True)
        self.stop_button.setEnabled(False)

    def _current_mode(self):
        return self.mode_combo.currentData() if hasattr(self, "mode_combo") else MODE_VIDEO

    def _should_analyze_flac(self):
        if not hasattr(self, "flac_analysis_checkbox"):
            return False
        return bool(self.flac_analysis_checkbox.isChecked())

    def _resize_table_headers(self):
        try:
            self.result_table.resizeColumnsToContents()
            self.result_table.horizontalHeader().setStretchLastSection(True)
        except Exception:
            pass

    def _on_mode_changed(self, _index):
        mode = self._current_mode()
        self.result_table.setRowCount(0)
        self._result_paths.clear()
        self._pending_videos.clear()
        if self._flush_timer.isActive():
            self._flush_timer.stop()

        if mode == MODE_AUDIO_FLAC:
            self.desc_label.setText("扫描并筛选可有效压缩为 FLAC 的 WAV 文件，支持直接拖拽导出或删除。")
            self.metric_label.setText("最大压缩率 (%)：")
            self.bitrate_spin.setRange(1, 100)
            self.bitrate_spin.setValue(90)
            self.bitrate_spin.setSingleStep(1)
            self.folder_edit.setPlaceholderText("请选择要扫描 WAV 的文件夹")
            self.result_table.setHorizontalHeaderLabels(["音频名称", "大小 (MB)", "FLAC 压缩率 (%)", "目标压缩后大小 (MB)", "完整路径"])
            self.result_table.set_allowed_extensions(AUDIO_EXTENSIONS)
            self.flac_analysis_checkbox.setVisible(True)
            self._on_flac_analysis_toggled()
        else:
            self.desc_label.setText("扫描并筛选高码率或大文件的视频，支持直接拖拽导出或删除。")
            self.metric_label.setText("码率阈值 (Kbps):")
            self.bitrate_spin.setRange(0, 100000)
            self.bitrate_spin.setValue(10000)
            self.bitrate_spin.setSingleStep(1000)
            self.bitrate_spin.setEnabled(True)
            self.folder_edit.setPlaceholderText("请选择要扫描的视频文件夹")
            self.result_table.setHorizontalHeaderLabels(["视频名称", "大小 (MB)", "码率 (Kbps)", "目标压缩后大小 (MB)", "完整路径"])
            self.result_table.set_allowed_extensions(VIDEO_EXTENSIONS)
            self.flac_analysis_checkbox.setVisible(False)

        self._resize_table_headers()

    def _on_flac_analysis_toggled(self, *_args):
        if self._current_mode() != MODE_AUDIO_FLAC:
            return
        enabled = self._should_analyze_flac()
        self.bitrate_spin.setEnabled(enabled)
        if enabled:
            self.metric_label.setText("最大压缩率 (%)：")
        else:
            self.metric_label.setText("最大压缩率 (%)：未启用")

    def _estimate_flac_size_bytes_sync(self, ffmpeg_path, full_path, creation_flags, close_fds_val):
        command = [
            ffmpeg_path,
            '-v', 'error',
            '-i', full_path,
            '-map_metadata', '-1',
            '-c:a', 'flac',
            '-f', 'flac',
            '-'
        ]
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creation_flags,
            close_fds=close_fds_val
        )
        total_size = 0
        try:
            while True:
                chunk = process.stdout.read(1024 * 1024)
                if not chunk:
                    break
                total_size += len(chunk)
            _, stderr_bytes = process.communicate()
            if process.returncode != 0:
                error_message = stderr_bytes.decode('utf-8', errors='ignore').strip()
                if error_message:
                    self.update_status(f"警告: FLAC 分析失败。{error_message}")
                return None
            return total_size
        finally:
            if process.poll() is None:
                process.kill()

    def show_context_menu(self, pos):
        """显示右键菜单"""
        item = self.result_table.itemAt(pos)
        if not item: return

        row = item.row()
        menu = QMenu(self)

        # 添加 "打开所在文件夹" 动作
        open_folder_action = QAction("📂 打开所在文件夹", self)
        open_folder_action.triggered.connect(lambda: self.open_file_folder(row))
        menu.addAction(open_folder_action)

        # 也可以添加 "复制路径"
        copy_path_action = QAction("📄 复制完整路径", self)
        copy_path_action.triggered.connect(lambda: self.copy_file_path(row))
        menu.addAction(copy_path_action)

        menu.exec(self.result_table.viewport().mapToGlobal(pos))

    def copy_file_path(self, row):
        """复制路径到剪贴板"""
        path_item = self.result_table.item(row, self._path_column_index())
        if path_item:
            full_path = path_item.data(Qt.ItemDataRole.UserRole) or path_item.text()
            QApplication.clipboard().setText(full_path)
            self.update_status("路径已复制到剪贴板")

    def open_file_folder(self, row_index=None):
        """打开文件所在的文件夹并选中文件"""
        # 如果是双击触发的，row_index 是 QModelIndex，需要转换
        if hasattr(row_index, 'row'):
            row = row_index.row()
        elif isinstance(row_index, int):
            row = row_index
        else:
            # 如果没有传参，尝试获取当前选中的行
            selected = self.result_table.selectedItems()
            if not selected: return
            row = selected[0].row()

        path_item = self.result_table.item(row, self._path_column_index())
        if not path_item: return

        full_path = path_item.data(Qt.ItemDataRole.UserRole) or path_item.text()
        full_path = os.path.normpath((full_path or "").strip().strip('"'))  # 规范化路径分隔符

        if not os.path.exists(full_path):
            QMessageBox.warning(self, "错误", "文件不存在，可能已被移动或删除。")
            return

        folder_path = os.path.dirname(full_path)
        try:
            # Windows: 优先使用 explorer 选中文件
            if os.name == 'nt':
                try:
                    # 使用分离参数，避免路径中空格/逗号导致 explorer 解析异常后打开默认“文档”
                    ok = QProcess.startDetached('explorer.exe', ['/select,', full_path])
                    if not ok:
                        raise RuntimeError("explorer select failed")
                except Exception:
                    # 回退：直接打开文件夹
                    QProcess.startDetached('explorer.exe', [folder_path])
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', '-R', full_path])
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(folder_path))

            self.update_status(f"已打开文件夹: {folder_path}")
        except Exception as e:
            self.update_status(f"打开文件夹失败: {e}")
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder_path))

    def _path_column_index(self):
        return max(0, self.result_table.columnCount() - 1)

    def _get_selected_rows(self):
        selection_model = self.result_table.selectionModel()
        if selection_model is None:
            return []
        return sorted({index.row() for index in selection_model.selectedRows()})

    def _collect_non_recycle_friendly_paths(self, rows):
        risky = []
        path_col = self._path_column_index()
        for row in rows:
            path_item = self.result_table.item(row, path_col)
            if not path_item:
                continue
            full_path = path_item.data(Qt.ItemDataRole.UserRole) or path_item.text()
            full_path = os.path.normpath(full_path or "")
            if self._is_non_recycle_friendly_path(full_path):
                risky.append(full_path)
        return risky

    def _is_non_recycle_friendly_path(self, full_path):
        if not full_path:
            return False
        if os.name != 'nt':
            return False
        # UNC 网络路径通常不走本地回收站
        if full_path.startswith("\\\\"):
            return True
        drive, _ = os.path.splitdrive(full_path)
        if not drive:
            return False
        root = drive + "\\"
        drive_type = self._get_windows_drive_type(root)
        # DRIVE_FIXED=3，其它类型(可移动/网络/CD等)都标记为高风险
        return drive_type not in (0, 1, 3)

    def _get_windows_drive_type(self, root):
        try:
            return int(ctypes.windll.kernel32.GetDriveTypeW(root))
        except Exception:
            return 0

def get_feature():
    """返回功能的元信息"""
    return {
        'name': FeatureBWidget.feature_name,
        'widget': FeatureBWidget,
        'category': '工具集',
        'icon': 'assets/icons/video_filter.png'
    }
