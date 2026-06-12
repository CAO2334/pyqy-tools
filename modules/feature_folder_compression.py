import os
import subprocess
import sys
import tempfile
import threading
import uuid
import zipfile
import zlib

from PyQt6.QtCore import QObject, QThread, Qt, pyqtSignal, pyqtSlot, QTimer, QRunnable, QThreadPool
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QHeaderView,
    QApplication,
)

from .config_manager import StateManager


MODE_DISK_ZIP = "disk_zip"
MODE_STREAM = "stream"


class NumericTableWidgetItem(QTableWidgetItem):
    def __lt__(self, other):
        if not isinstance(other, QTableWidgetItem):
            return super().__lt__(other)
        left = self._to_float(self.data(Qt.ItemDataRole.DisplayRole))
        right = self._to_float(other.data(Qt.ItemDataRole.DisplayRole))
        if left is None or right is None:
            return super().__lt__(other)
        return left < right

    @staticmethod
    def _to_float(value):
        try:
            if value is None:
                return None
            return float(value)
        except Exception:
            return None


class TaskSignals(QObject):
    result = pyqtSignal(dict)
    warning = pyqtSignal(str)
    done = pyqtSignal(bool)


class FolderAnalyzerTask(QRunnable):
    def __init__(self, folder_path, compression_mode, stop_event, signals):
        super().__init__()
        self.folder_path = folder_path
        self.compression_mode = compression_mode
        self.stop_event = stop_event
        self.signals = signals
        self.setAutoDelete(True)

    def run(self):
        folder_name = os.path.basename(self.folder_path)

        if self.stop_event.is_set():
            self.signals.done.emit(False)
            return

        if self.compression_mode == MODE_STREAM:
            stats = Worker.get_stream_compressed_size(self.folder_path, self.stop_event)
        else:
            stats = Worker.get_zip_size_on_disk(self.folder_path, self.stop_event)

        if self.stop_event.is_set():
            self.signals.done.emit(False)
            return

        if not stats:
            self.signals.warning.emit(f"警告: {folder_name} 压缩失败，已跳过。")
            self.signals.done.emit(False)
            return

        original_size = stats["original_size"]
        compressed_size = stats["compressed_size"]
        ratio = (compressed_size / original_size) * 100 if original_size > 0 else 0.0

        self.signals.result.emit(
            {
                "name": folder_name,
                "original_size": original_size,
                "compressed_size": compressed_size,
                "ratio": ratio,
                "path": self.folder_path,
            }
        )
        self.signals.done.emit(True)


class Worker(QObject):
    progress_update = pyqtSignal(str)
    folder_result = pyqtSignal(dict)
    finished = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._is_running = False
        self._stop_event = threading.Event()
        self._pool = QThreadPool()
        self._cpu_count = max(1, os.cpu_count() or 1)
        self._pool.setMaxThreadCount(self._cpu_count)
        self._task_signal_refs = []
        self._total_tasks = 0
        self._completed_tasks = 0
        self._processed_count = 0

    @pyqtSlot(str, str)
    def start_new_task(self, parent_folder, compression_mode):
        if self._is_running:
            return

        self._is_running = True
        self._stop_event.clear()
        self._task_signal_refs.clear()
        self._total_tasks = 0
        self._completed_tasks = 0
        self._processed_count = 0

        if not os.path.isdir(parent_folder):
            self.finished.emit("错误: 请选择有效的文件夹。")
            self._is_running = False
            return

        try:
            subfolders = [
                os.path.join(parent_folder, item)
                for item in os.listdir(parent_folder)
                if os.path.isdir(os.path.join(parent_folder, item))
            ]
        except Exception as exc:
            self.finished.emit(f"错误: 无法读取子文件夹。{exc}")
            self._is_running = False
            return

        subfolders.sort(key=lambda p: os.path.basename(p).lower())

        if not subfolders:
            self.finished.emit("扫描完成：未找到子文件夹。")
            self._is_running = False
            return

        if compression_mode == MODE_DISK_ZIP:
            # 磁盘模式受 IO 约束，适当降低并发可减少抖动。
            self._pool.setMaxThreadCount(min(4, self._cpu_count))
        else:
            self._pool.setMaxThreadCount(self._cpu_count)

        mode_name = "真实 ZIP" if compression_mode == MODE_DISK_ZIP else "流式压缩统计"
        self._total_tasks = len(subfolders)
        self.progress_update.emit(
            f"开始扫描，共 {self._total_tasks} 个子文件夹，模式: {mode_name}，并发线程: {self._pool.maxThreadCount()}..."
        )

        submitted = 0
        for folder_path in subfolders:
            if self._stop_event.is_set():
                break
            task_signals = TaskSignals()
            task_signals.result.connect(self._on_task_result)
            task_signals.warning.connect(self.progress_update.emit)
            task_signals.done.connect(self._on_task_done)
            self._task_signal_refs.append(task_signals)
            self._pool.start(FolderAnalyzerTask(folder_path, compression_mode, self._stop_event, task_signals))
            submitted += 1
        self._total_tasks = submitted
        if self._total_tasks == 0:
            self._finalize_scan()

    @staticmethod
    def iter_folder_files(folder_path, stop_event):
        for root, _, files in os.walk(folder_path):
            if stop_event.is_set():
                return
            for filename in files:
                if stop_event.is_set():
                    return
                file_path = os.path.join(root, filename)
                if not os.path.isfile(file_path):
                    continue
                try:
                    file_size = os.path.getsize(file_path)
                except OSError:
                    continue
                arcname = os.path.relpath(file_path, folder_path)
                yield file_path, arcname, file_size, filename

    @staticmethod
    def get_zip_size_on_disk(folder_path, stop_event):
        tmp_zip_path = os.path.join(tempfile.gettempdir(), f"folder_ratio_{uuid.uuid4().hex}.zip")
        try:
            original_size = 0
            with zipfile.ZipFile(tmp_zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for file_path, arcname, file_size, _ in Worker.iter_folder_files(folder_path, stop_event):
                    if stop_event.is_set():
                        return None
                    original_size += file_size
                    try:
                        zf.write(file_path, arcname)
                    except OSError:
                        continue

            if not os.path.exists(tmp_zip_path):
                return None

            return {
                "original_size": original_size,
                "compressed_size": os.path.getsize(tmp_zip_path),
            }
        except Exception:
            return None
        finally:
            try:
                if os.path.exists(tmp_zip_path):
                    os.remove(tmp_zip_path)
            except OSError:
                pass

    @staticmethod
    def get_stream_compressed_size(folder_path, stop_event):
        total_original_size = 0
        total_compressed_size = 0
        chunk_size = 1024 * 1024

        for file_path, _, file_size, filename in Worker.iter_folder_files(folder_path, stop_event):
            if stop_event.is_set():
                return None
            total_original_size += file_size
            try:
                compressor = zlib.compressobj(level=6, method=zlib.DEFLATED, wbits=-15)
                compressed_len = 0

                with open(file_path, "rb") as fh:
                    while True:
                        if stop_event.is_set():
                            return None
                        chunk = fh.read(chunk_size)
                        if not chunk:
                            break
                        compressed_part = compressor.compress(chunk)
                        if compressed_part:
                            compressed_len += len(compressed_part)

                tail = compressor.flush()
                if tail:
                    compressed_len += len(tail)

                # 近似计入 zip 每文件的结构开销，避免结果过分乐观
                overhead = 120 + len(filename.encode("utf-8", errors="ignore"))
                total_compressed_size += compressed_len + overhead
            except OSError:
                continue

        return {
            "original_size": total_original_size,
            "compressed_size": total_compressed_size,
        }

    @pyqtSlot(dict)
    def _on_task_result(self, row_data):
        if not self._is_running:
            return
        self._processed_count += 1
        self.folder_result.emit(row_data)
        self.progress_update.emit(f"进度: {self._completed_tasks + 1}/{self._total_tasks}")

    @pyqtSlot(bool)
    def _on_task_done(self, _ok):
        if not self._is_running:
            return
        self._completed_tasks += 1
        if self._completed_tasks >= self._total_tasks:
            self._finalize_scan()

    def _finalize_scan(self):
        if not self._is_running:
            return
        if self._stop_event.is_set():
            self.finished.emit(f"任务已停止。已分析 {self._processed_count} 个子文件夹。")
        else:
            self.finished.emit(f"扫描完成！成功分析 {self._processed_count} 个子文件夹。")
        self._is_running = False
        self._task_signal_refs.clear()

    def stop_task(self):
        if not self._is_running:
            return
        self._stop_event.set()
        self._pool.clear()
        self.progress_update.emit("正在停止...等待运行中的任务结束。")
        active = max(0, int(self._pool.activeThreadCount()))
        self._total_tasks = min(self._total_tasks, self._completed_tasks + active)
        if self._completed_tasks >= self._total_tasks:
            self._finalize_scan()


class FeatureFolderCompressionWidget(QWidget):
    feature_name = "子文件夹压缩率扫描"

    trigger_scan = pyqtSignal(str, str)
    trigger_stop = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._pending_rows = []
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(80)
        self._flush_timer.setSingleShot(False)
        self._flush_timer.timeout.connect(self._flush_pending_rows)
        self._setup_ui()
        self._setup_worker_thread()

    def hideEvent(self, event):
        super().hideEvent(event)
        if hasattr(self, "worker"):
            self.trigger_stop.emit()
        if self._flush_timer.isActive():
            self._flush_timer.stop()

    def _setup_worker_thread(self):
        self.worker = Worker()
        self.thread = QThread()
        self.worker.moveToThread(self.thread)

        self.worker.progress_update.connect(self.update_status)
        self.worker.folder_result.connect(self.add_result_row)
        self.worker.finished.connect(self.on_scan_finished)

        self.trigger_scan.connect(self.worker.start_new_task)
        self.trigger_stop.connect(self.worker.stop_task)

        self.thread.finished.connect(self.thread.deleteLater)
        self.destroyed.connect(self.thread.quit)

        self.thread.start()

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(30, 30, 30, 30)
        main_layout.setSpacing(20)
        main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        header_frame = QFrame()
        header_frame.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
        """
        )
        header_layout = QVBoxLayout(header_frame)
        title_label = QLabel(self.feature_name)
        title_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #333; border: none;")
        header_layout.addWidget(title_label)
        desc_label = QLabel("扫描指定文件夹的一级子文件夹，计算模拟 ZIP 压缩率。")
        desc_label.setStyleSheet("color: #666; font-size: 13px; border: none;")
        header_layout.addWidget(desc_label)
        main_layout.addWidget(header_frame)

        config_frame = QFrame()
        config_frame.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border-radius: 10px;
                border: 1px solid #EAEAEA;
            }
            QLabel {
                font-weight: bold;
                color: #444;
                border: none;
            }
            QLineEdit, QComboBox {
                padding: 8px;
                border: 1px solid #ddd;
                border-radius: 4px;
                background-color: #fafafa;
            }
            QLineEdit:focus, QComboBox:focus {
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
        """
        )

        config_layout = QVBoxLayout(config_frame)
        config_layout.setContentsMargins(20, 20, 20, 20)
        config_layout.setSpacing(15)

        folder_layout = QHBoxLayout()
        folder_layout.addWidget(QLabel("父文件夹:"))
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("请选择需要扫描其子文件夹的目录")
        folder_layout.addWidget(self.folder_edit)

        browse_btn = QPushButton("浏览...")
        browse_btn.clicked.connect(self._select_folder)
        folder_layout.addWidget(browse_btn)
        config_layout.addLayout(folder_layout)

        mode_layout = QHBoxLayout()
        mode_layout.addWidget(QLabel("压缩统计模式:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("真实 ZIP（落盘，较慢但最准确）", MODE_DISK_ZIP)
        self.mode_combo.addItem("流式压缩统计（不落盘，推荐）", MODE_STREAM)
        mode_layout.addWidget(self.mode_combo)
        mode_layout.addStretch()
        config_layout.addLayout(mode_layout)

        tip_label = QLabel("说明：流式模式按块读取文件，不会把大文件一次性读入内存。")
        tip_label.setStyleSheet("font-weight: normal; color: #666; font-size: 12px; border: none;")
        config_layout.addWidget(tip_label)

        main_layout.addWidget(config_frame)

        table_frame = QFrame()
        table_frame.setStyleSheet(
            """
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
        """
        )
        table_layout = QVBoxLayout(table_frame)
        table_layout.setContentsMargins(1, 1, 1, 1)

        self.result_table = QTableWidget()
        self.result_table.setColumnCount(5)
        self.result_table.setHorizontalHeaderLabels([
            "子文件夹",
            "原始大小 (MB)",
            "压缩后大小 (MB)",
            "压缩率 (%)",
            "完整路径",
        ])
        self.result_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.result_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result_table.setShowGrid(False)
        self.result_table.setSortingEnabled(True)
        self.result_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.result_table.customContextMenuRequested.connect(self._on_result_table_context_menu)
        table_layout.addWidget(self.result_table)

        main_layout.addWidget(table_frame)

        action_layout = QHBoxLayout()

        self.scan_button = QPushButton("开始扫描")
        self.scan_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_button.setStyleSheet(
            """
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
        """
        )
        self.scan_button.clicked.connect(self.start_scan)
        action_layout.addWidget(self.scan_button)

        self.stop_button = QPushButton("停止")
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.setEnabled(False)
        self.stop_button.setStyleSheet(
            """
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
        """
        )
        self.stop_button.clicked.connect(self.stop_scan)
        action_layout.addWidget(self.stop_button)

        action_layout.addStretch()
        main_layout.addLayout(action_layout)

        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #777; margin-left: 5px;")
        main_layout.addWidget(self.status_label)

    def _select_folder(self):
        init_dir = self.folder_edit.text()
        if not init_dir:
            init_dir = StateManager().get_last_path("feature_folder_compression_parent")

        folder = QFileDialog.getExistingDirectory(self, "选择父文件夹", init_dir)
        if folder:
            self.folder_edit.setText(folder)
            StateManager().set_last_path("feature_folder_compression_parent", folder)

    def start_scan(self):
        parent_folder = self.folder_edit.text().strip()
        if not parent_folder or not os.path.isdir(parent_folder):
            self.update_status("错误: 请选择有效的文件夹。")
            return

        compression_mode = self.mode_combo.currentData()

        self.result_table.setSortingEnabled(False)
        self.result_table.setRowCount(0)
        self._pending_rows.clear()
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        self.scan_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.update_status("正在准备...")

        self.trigger_scan.emit(parent_folder, compression_mode)

    def stop_scan(self):
        if self.worker:
            self.trigger_stop.emit()
            self.stop_button.setEnabled(False)

    def update_status(self, message):
        self.status_label.setText(message)

    def add_result_row(self, row_data):
        self._pending_rows.append(row_data)
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_pending_rows(self):
        if not self._pending_rows:
            self._flush_timer.stop()
            return

        batch_size = min(120, len(self._pending_rows))
        batch = self._pending_rows[:batch_size]
        del self._pending_rows[:batch_size]

        old_count = self.result_table.rowCount()
        self.result_table.setUpdatesEnabled(False)
        self.result_table.setRowCount(old_count + len(batch))

        for idx, row_data in enumerate(batch):
            row = old_count + idx
            original_mb = row_data["original_size"] / (1024 * 1024)
            compressed_mb = row_data["compressed_size"] / (1024 * 1024)
            ratio_value = row_data["ratio"]

            name_item = QTableWidgetItem(row_data["name"])

            original_item = NumericTableWidgetItem()
            original_item.setData(Qt.ItemDataRole.DisplayRole, round(original_mb, 2))

            compressed_item = NumericTableWidgetItem()
            compressed_item.setData(Qt.ItemDataRole.DisplayRole, round(compressed_mb, 2))

            ratio_item = NumericTableWidgetItem()
            ratio_item.setData(Qt.ItemDataRole.DisplayRole, round(ratio_value, 2))

            path_item = QTableWidgetItem(row_data["path"])
            path_item.setData(Qt.ItemDataRole.UserRole, row_data["path"])
            path_item.setToolTip(row_data["path"])

            self.result_table.setItem(row, 0, name_item)
            self.result_table.setItem(row, 1, original_item)
            self.result_table.setItem(row, 2, compressed_item)
            self.result_table.setItem(row, 3, ratio_item)
            self.result_table.setItem(row, 4, path_item)

        self.result_table.setUpdatesEnabled(True)

    def on_scan_finished(self, message):
        while self._pending_rows:
            self._flush_pending_rows()
        if self._flush_timer.isActive():
            self._flush_timer.stop()
        self.update_status(message)
        self.scan_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.result_table.setSortingEnabled(True)

    def _on_result_table_context_menu(self, pos):
        index = self.result_table.indexAt(pos)
        if not index.isValid():
            return

        row = index.row()
        self.result_table.selectRow(row)
        path_item = self.result_table.item(row, 4)
        if path_item is None:
            return
        folder_path = str(path_item.data(Qt.ItemDataRole.UserRole) or path_item.text() or "").strip()
        if not folder_path:
            return

        menu = QMenu(self)
        open_action = menu.addAction("打开文件夹")
        copy_action = menu.addAction("复制完整路径")
        chosen = menu.exec(self.result_table.viewport().mapToGlobal(pos))

        if chosen == copy_action:
            QApplication.clipboard().setText(folder_path)
            self.update_status("已复制路径到剪贴板。")
            return

        if chosen == open_action:
            if not os.path.isdir(folder_path):
                self.update_status("路径不存在，无法打开。")
                return
            try:
                if os.name == "nt" and hasattr(os, "startfile"):
                    os.startfile(folder_path)
                elif sys.platform == "darwin":
                    subprocess.run(["open", folder_path], check=False)
                else:
                    subprocess.run(["xdg-open", folder_path], check=False)
                self.update_status("已打开文件夹。")
            except Exception as exc:
                self.update_status(f"打开文件夹失败: {exc}")


def get_feature():
    return {
        "name": FeatureFolderCompressionWidget.feature_name,
        "widget": FeatureFolderCompressionWidget,
        "category": "工具集",
        "icon": "",
    }

