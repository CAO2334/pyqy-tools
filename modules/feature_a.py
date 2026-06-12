import os
import re
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                             QLineEdit, QFileDialog, QPlainTextEdit, QFrame)
from PyQt6.QtCore import QObject, QThread, pyqtSignal, Qt, QTimer
from .config_manager import StateManager
# ==================== 后台工作线程 ====================
# 将耗时操作放入独立线程，防止UI卡顿
class Worker(QObject):
    """
    执行文件移动任务的工作���程。
    """
    progress = pyqtSignal(str)  # 信号：报告进度更新
    finished = pyqtSignal(str)  # 信号：报告任务完成

    def __init__(self, src_dir, dst_dir, formats):
        super().__init__()
        self.src_dir = src_dir  # 源文件夹路径
        self.dst_dir = dst_dir  # 目标文件夹路径
        self.formats = formats  # 目标文件格式列表
        self._is_running = True  # 标记任务是否正在运行

    def run(self):
        """主函数，用于执行文件查找和移动操作。"""
        import shutil
        self.progress.emit(f"脚本开始运行...")
        self.progress.emit(f"源文件夹: {self.src_dir}")
        self.progress.emit(f"目标文件夹: {self.dst_dir}")
        self.progress.emit(f"目标文件格式: {self.formats}")
        self.progress.emit("-" * 40)

        # --- 1. 验证和准备 ---
        if not os.path.isdir(self.src_dir):
            # 检查源文件夹是否存在
            self.finished.emit(f"错误：源文件夹 '{self.src_dir}' 不存在或不是一个有效的目录。")
            return

        try:
            os.makedirs(self.dst_dir, exist_ok=True)
            # 创建目标文件夹（如果不存在）
            self.progress.emit(f"目标文件夹 '{self.dst_dir}' 已准备就绪。")
        except OSError as e:
            # 处理目标文件夹创建失败的情���
            self.finished.emit(f"错误：创建目标文件夹 '{self.dst_dir}' 失败。原因: {e}")
            return

        formats_tuple = tuple([f.lower() for f in self.formats])  # 转换文件格式为小写元组
        files_moved_count = 0  # 记录移动的文件数量

        # --- 2. 遍历文件并移动 ---
        for dirpath, dirnames, filenames in os.walk(self.src_dir):
            # 遍历源文件夹中的所有文件
            if not self._is_running:
                break
            for filename in filenames:
                # 检查文件是否符合目标格式
                if not self._is_running:
                    break
                if filename.lower().endswith(formats_tuple):
                    source_path = os.path.join(dirpath, filename)
                    destination_path = os.path.join(self.dst_dir, filename)

                    # --- 3. 处理文件名冲突 ---
                    counter = 1
                    file_base_name, file_extension = os.path.splitext(filename)
                    # 如果目标文件夹中存在同名文件，则重命名
                    while os.path.exists(destination_path):
                        new_filename = f"{file_base_name}_{counter}{file_extension}"
                        destination_path = os.path.join(self.dst_dir, new_filename)
                        counter += 1

                    # --- 4. 移动文件 ---
                    try:
                        shutil.move(source_path, destination_path)
                        # 移动文件到目标文件夹
                        if destination_path.endswith(filename):
                            self.progress.emit(
                                f"移动: '{os.path.basename(source_path)}' -> '{os.path.basename(destination_path)}'")
                        else:
                            self.progress.emit(
                                f"移动并重命名: '{os.path.basename(source_path)}' -> '{os.path.basename(destination_path)}'")
                        files_moved_count += 1
                    except Exception as e:
                        # 处理文件移动失败的情况
                        self.progress.emit(f"错误：移动文件 '{source_path}' 时发生错误。原因: {e}")

        if self._is_running:
            # 如果任务未被中止，报告完成情况
            self.finished.emit(f"脚本执行完毕。总共移动了 {files_moved_count} 个文件。")
        else:
            # 如果任务被中止，报告中止情况
            self.finished.emit(f"任务被用户中止。已移动 {files_moved_count} 个文件。")

    def stop(self):
        """停止当前任务"""
        self._is_running = False


# ==================== 功能UI界面 ====================
class FeatureAWidget(QWidget):
    feature_name = "文件归档器"  # 功能名称

    def __init__(self):
        super().__init__()
        self.thread = None  # 后台线程
        self.worker = None  # 后台工作对象
        self._pending_logs = []
        self._log_flush_timer = QTimer(self)
        self._log_flush_timer.setInterval(80)
        self._log_flush_timer.timeout.connect(self._flush_pending_logs)
        self._setup_ui()  # 初始化用户界面

    def hideEvent(self, event):
        """隐藏时停止正在进行的任务"""
        super().hideEvent(event)
        if self.worker:
            self.worker.stop()

    def _setup_ui(self):
        """设置用户界面"""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(30,30,30,30)
        main_layout.setSpacing(20)
        main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # --- 标题 ---
        # 使用卡片式标题区域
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

        desc_label = QLabel("整理您的文件，将指定格式的文件从一个目录移动到另一个目录。")
        desc_label.setStyleSheet("color: #666; font-size: 13px; border: none;")
        header_layout.addWidget(desc_label)

        main_layout.addWidget(header_frame)

        # --- 配置区域 ---
        config_frame = QFrame()  # 使用一个Frame来组织配置项
        config_frame.setStyleSheet("""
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
            QLineEdit {
                padding: 8px;
                border: 1px solid #ddd;
                border-radius: 4px;
                background-color: #fafafa;
            }
            QLineEdit:focus {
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

        # 源文件夹
        source_label = QLabel("源文件夹 (Source):")
        config_layout.addWidget(source_label)

        source_input_layout = QHBoxLayout()
        self.source_edit = QLineEdit()
        self.source_edit.setPlaceholderText("请选择要整理的文件夹...")
        source_btn = QPushButton("浏览...")
        source_btn.clicked.connect(lambda: self._select_folder(self.source_edit, "选择源文件夹"))
        source_input_layout.addWidget(self.source_edit)
        source_input_layout.addWidget(source_btn)
        config_layout.addLayout(source_input_layout)

        # 目标文件夹
        dest_label = QLabel("目标文件夹 (Destination):")
        config_layout.addWidget(dest_label)

        dest_input_layout = QHBoxLayout()
        self.dest_edit = QLineEdit()
        self.dest_edit.setPlaceholderText("请选择文件要移动到的目标文件夹...")
        dest_btn = QPushButton("浏览...")
        dest_btn.clicked.connect(lambda: self._select_folder(self.dest_edit, "选择目标文件夹"))
        dest_input_layout.addWidget(self.dest_edit)
        dest_input_layout.addWidget(dest_btn)
        config_layout.addLayout(dest_input_layout)

        # 文件格式
        format_label = QLabel("文件格式 (Extensions):")
        config_layout.addWidget(format_label)

        self.format_edit = QLineEdit()
        self.format_edit.setPlaceholderText("例如: .jpg .png .docx (用空格分隔)")
        self.format_edit.setText(".txt .pdf .docx")  # 提供默认值
        config_layout.addWidget(self.format_edit)

        main_layout.addWidget(config_frame)

        # --- 操作按钮 ---
        action_layout = QHBoxLayout()
        self.run_button = QPushButton("开始归档")
        self.run_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_button.setStyleSheet("""
            QPushButton {
                background-color: #2196F3; 
                color: white; 
                border-radius: 20px; 
                font-size: 14px; 
                font-weight: bold; 
                padding: 10px 30px;
                border: none;
            }
            QPushButton:hover {
                background-color: #1976D2;
            }
            QPushButton:pressed {
                background-color: #0D47A1;
            }
        """)
        self.run_button.clicked.connect(self.start_task)

        self.stop_button = QPushButton("停止")
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.setEnabled(False)  # 初始时禁用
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
            QPushButton:hover {
                background-color: #D32F2F;
            }
            QPushButton:disabled {
                background-color: #FFCDD2;
                color: #eee;
            }
        """)
        self.stop_button.clicked.connect(self.stop_task)

        action_layout.addStretch()
        action_layout.addWidget(self.run_button)
        action_layout.addWidget(self.stop_button)
        main_layout.addLayout(action_layout)

        # --- 日志输出区域 ---
        log_label = QLabel("运行日志")
        log_label.setStyleSheet("font-size: 14px; font-weight: bold; color: #555; margin-top: 10px;")
        main_layout.addWidget(log_label)

        self.log_output = QPlainTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setStyleSheet("""
            QPlainTextEdit {
                background-color: #263238; 
                color: #ECEFF1; 
                font-family: 'Consolas', 'Courier New', monospace;
                border-radius: 8px;
                padding: 10px;
                font-size: 12px;
            }
        """)
        main_layout.addWidget(self.log_output)

    def _select_folder(self, line_edit, title):
        """打开文件对话框选择文件夹，并更新QLineEdit。"""
        init_dir = line_edit.text()
        # Create a simple key based on title to distinguish source/dest
        key = "feature_a_" + str(hash(title))

        if not init_dir:
            init_dir = StateManager().get_last_path(key)

        folder = QFileDialog.getExistingDirectory(self, title, init_dir)
        if folder:
            line_edit.setText(folder)
            StateManager().set_last_path(key, folder)

    def start_task(self):
        """开始文件移动任务。"""
        src_dir = self.source_edit.text()
        dst_dir = self.dest_edit.text()

        # 解析文件格式输入
        formats_text = self.format_edit.text()
        # 使用正则表达式替换逗号、分号为空格，然后按空格分割
        formats = [f.strip() for f in re.split(r'[\s,;]+', formats_text) if f.strip().startswith('.')]

        if not src_dir or not dst_dir:
            self.append_log("错误：源文件夹和目标文件夹不能为空。")
            return
        if not formats:
            self.append_log("错误：必须提供至少一个有效的���件格式（以'.'开头）。")
            return

        self.log_output.clear()
        self._pending_logs.clear()
        if self._log_flush_timer.isActive():
            self._log_flush_timer.stop()
        self.run_button.setEnabled(False)
        self.stop_button.setEnabled(True)

        # 创建并启动线程
        self.thread = QThread()
        self.worker = Worker(src_dir, dst_dir, formats)
        self.worker.moveToThread(self.thread)

        # 连接信号与槽
        self.thread.started.connect(self.worker.run)
        self.worker.finished.connect(self.on_task_finished)
        self.worker.progress.connect(self.append_log)

        # 任务完成后清理线程
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)

        self.thread.start()

    def stop_task(self):
        """请求停止后台任务。"""
        if self.worker:
            self.worker.stop()
            self.append_log("...正在发送停止信号...")
            self.stop_button.setEnabled(False)  # 防止重复点击

    def append_log(self, text):
        """向日志区域追加文本。"""
        self._pending_logs.append(text)
        if not self._log_flush_timer.isActive():
            self._log_flush_timer.start()

    def _flush_pending_logs(self):
        if not self._pending_logs:
            self._log_flush_timer.stop()
            return
        self.log_output.appendPlainText("\n".join(self._pending_logs))
        self._pending_logs.clear()

    def on_task_finished(self, final_message):
        """任务完成后的清理工作。"""
        self.append_log("-" * 40)
        self.append_log(final_message)
        self._flush_pending_logs()
        self.run_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.thread = None
        self.worker = None


# --- 模块导出接口 ---
def get_feature():
    """返回功能的元信息"""
    return {
        'name': FeatureAWidget.feature_name,
        'widget': FeatureAWidget,
        'category': '文件工具',  # 功能分类
        'icon': 'assets/icons/file_mover.png'  # 图标路径
    }
