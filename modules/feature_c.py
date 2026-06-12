# modules/feature_c.py
# 系统监控模块 - 二级菜单结构，按需加载
import subprocess
import platform
import os
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                             QProgressBar, QGridLayout, QScrollArea, QFrame,
                             QStackedWidget, QListWidget, QListWidgetItem,
                             QPushButton, QSplitter)
from PyQt6.QtCore import QTimer, Qt, QRectF
from PyQt6.QtGui import QFont, QPainter, QColor, QPen, QBrush, QIcon


def get_feature():
    return {
        'name': '系统监控',
        'icon': 'assets/icons/system_monitor.png',
        'category': '系统管理',
        'widget': FeatureCWidget
    }


class MonitorCard(QFrame):
    """监控信息卡片基类"""
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setStyleSheet("""
            QFrame {
                background-color: white;
                border: 1px solid #EAEAEA;
                border-radius: 12px;
                padding: 5px;
            }
            QLabel {
                border: none;
                background: transparent;
            }
        """)
        self.card_layout = QVBoxLayout(self)
        self.card_layout.setContentsMargins(20, 20, 20, 20)
        self.card_layout.setSpacing(10)

        title_label = QLabel(title)
        title_font = QFont("Microsoft YaHei", 11)
        title_font.setBold(True)
        title_label.setFont(title_font)
        title_label.setStyleSheet("color: #555; margin-bottom: 5px; border: none;")
        self.card_layout.addWidget(title_label)


class RingChart(QWidget):
    """环形图组件，显示进程内存占用"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(160, 160)
        self.setMaximumSize(180, 180)
        self.data = []
        self.total = 0
        self.colors = [
            QColor("#667eea"), QColor("#764ba2"), QColor("#f093fb"), QColor("#f5576c"),
            QColor("#4facfe"), QColor("#00f2fe"), QColor("#43e97b"), QColor("#fa709a"),
        ]

    def set_data(self, processes, total_memory):
        self.data = []
        self.total = total_memory
        for i, (name, mem) in enumerate(processes[:8]):
            self.data.append((name, mem, self.colors[i % len(self.colors)]))
        used = sum(mem for _, mem, _ in self.data)
        other = total_memory - used
        if other > 0:
            self.data.append(("其他/可用", other, QColor("#e0e0e0")))
        self.update()

    def paintEvent(self, event):
        if not self.data or self.total <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        side = min(self.width(), self.height())
        outer_radius = side / 2 - 8
        inner_radius = outer_radius * 0.6
        center_x, center_y = self.width() / 2, self.height() / 2

        rect = QRectF(center_x - outer_radius, center_y - outer_radius, outer_radius * 2, outer_radius * 2)
        start_angle = 90 * 16

        for name, value, color in self.data:
            span_angle = int((value / self.total) * 360 * 16)
            if span_angle < 1:
                span_angle = 1
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawPie(rect, start_angle, -span_angle)
            start_angle -= span_angle

        inner_rect = QRectF(center_x - inner_radius, center_y - inner_radius, inner_radius * 2, inner_radius * 2)
        painter.setBrush(QBrush(QColor("white")))
        painter.drawEllipse(inner_rect)

        painter.setPen(QColor("#333"))
        font = painter.font()
        font.setPointSize(9)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(inner_rect, Qt.AlignmentFlag.AlignCenter, f"{self.total/1024:.1f} GB")


class ProcessMemoryLegend(QWidget):
    """进程内存图例"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.legend_layout = QVBoxLayout(self)
        self.legend_layout.setContentsMargins(0, 0, 0, 0)
        self.legend_layout.setSpacing(4)
        self.colors = ["#667eea", "#764ba2", "#f093fb", "#f5576c", "#4facfe", "#00f2fe", "#43e97b", "#fa709a"]
        self._rows = []
        self._stretch_added = False

    def set_data(self, processes):
        items = processes[:8]
        needed = len(items)

        while len(self._rows) < needed:
            i = len(self._rows)
            row = QHBoxLayout()
            row.setSpacing(6)

            indicator = QLabel()
            indicator.setFixedSize(10, 10)
            row.addWidget(indicator)

            name_label = QLabel("")
            name_label.setStyleSheet("color: #424242; font-size: 11px; border: none;")
            row.addWidget(name_label, stretch=1)

            mem_label = QLabel("")
            mem_label.setStyleSheet("color: #757575; font-size: 11px; border: none;")
            mem_label.setAlignment(Qt.AlignmentFlag.AlignRight)
            row.addWidget(mem_label)

            container = QWidget()
            container.setLayout(row)

            if self._stretch_added:
                self.legend_layout.insertWidget(self.legend_layout.count() - 1, container)
            else:
                self.legend_layout.addWidget(container)

            self._rows.append({
                "container": container,
                "indicator": indicator,
                "name_label": name_label,
                "mem_label": mem_label,
                "color": ""
            })

        if not self._stretch_added:
            self.legend_layout.addStretch()
            self._stretch_added = True

        for i, (name, mem) in enumerate(items):
            row_refs = self._rows[i]
            container = row_refs["container"]
            if not container.isVisible():
                container.show()

            color = self.colors[i % len(self.colors)]
            if row_refs["color"] != color:
                row_refs["indicator"].setStyleSheet(
                    f"background-color: {color}; border-radius: 5px; border: none;"
                )
                row_refs["color"] = color

            short_name = name[:12] + "..." if len(name) > 12 else name
            if row_refs["name_label"].text() != short_name:
                row_refs["name_label"].setText(short_name)

            mem_text = f"{mem:.0f} MB"
            if row_refs["mem_label"].text() != mem_text:
                row_refs["mem_label"].setText(mem_text)

        for i in range(needed, len(self._rows)):
            self._rows[i]["container"].hide()


class FeatureCWidget(QWidget):
    """系统监控主窗口 - 二级菜单结构"""
    feature_name = "系统监控"

    def __init__(self):
        super().__init__()
        self.current_page = None
        self.timer = None
        self._is_visible = False
        self._page_intervals = {
            "cpu": 2500,
            "memory": 3000,
            "gpu": 3000,
            "disk": 5000,
            "network": 2000,
        }
        self._cpu_tick = 0
        self._memory_tick = 0
        self._memory_chart_signature = None
        self._swap_chart_signature = None
        self.init_ui()

    def showEvent(self, event):
        """当widget显示时启动定时器"""
        super().showEvent(event)
        self._is_visible = True
        # 如果有当前页面且定时器未运行，重新启动
        if self.current_page and (self.timer is None or not self.timer.isActive()):
            self._start_timer_for_page(self.current_page)

    def hideEvent(self, event):
        """当widget隐藏时停止定时器，避免后台CPU占用"""
        super().hideEvent(event)
        self._is_visible = False
        if self.timer:
            self.timer.stop()
            self.timer = None

    def closeEvent(self, event):
        """关闭时清理定时器"""
        if self.timer:
            self.timer.stop()
            self.timer = None
        super().closeEvent(event)

    def init_ui(self):
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 左侧菜单
        left_panel = QWidget()
        left_panel.setFixedWidth(200)
        left_panel.setStyleSheet("""
            QWidget {
                background-color: #f8f9fa;
                border-right: 1px solid #e0e0e0;
            }
        """)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 20, 0, 20)
        left_layout.setSpacing(5)

        # 标题
        title = QLabel("📊 系统监控")
        title.setStyleSheet("""
            font-size: 18px;
            font-weight: bold;
            color: #333;
            padding: 10px 20px;
            background: transparent;
            border: none;
        """)
        left_layout.addWidget(title)

        # 菜单列表
        self.menu_list = QListWidget()
        self.menu_list.setStyleSheet("""
            QListWidget {
                background: transparent;
                border: none;
                outline: none;
            }
            QListWidget::item {
                padding: 12px 20px;
                border-radius: 0;
                color: #333;
            }
            QListWidget::item:selected {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #667eea, stop:1 #764ba2);
                color: white;
            }
            QListWidget::item:hover:!selected {
                background-color: #e9ecef;
            }
        """)

        # 添加菜单项
        menu_items = [
            ("🖥️ CPU 处理器", "cpu"),
            ("💾 内存", "memory"),
            ("🎮 GPU 显卡", "gpu"),
            ("💽 磁盘存储", "disk"),
            ("🌐 网络", "network"),
        ]

        for text, page_id in menu_items:
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, page_id)
            self.menu_list.addItem(item)

        self.menu_list.currentItemChanged.connect(self.on_menu_changed)
        left_layout.addWidget(self.menu_list)
        left_layout.addStretch()

        main_layout.addWidget(left_panel)

        # 右侧内容区
        right_panel = QWidget()
        right_panel.setStyleSheet("background-color: #f0f2f5;")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(20, 20, 20, 20)

        # 内容堆叠
        self.content_stack = QStackedWidget()
        self.content_stack.setStyleSheet("background: transparent;")

        # 创建占位页面
        self.placeholder_page = self._create_placeholder_page()
        self.content_stack.addWidget(self.placeholder_page)

        # 各个监控页面（延迟创建）
        self.pages = {}

        right_layout.addWidget(self.content_stack)
        main_layout.addWidget(right_panel, stretch=1)

        # 默认选中第一项
        self.menu_list.setCurrentRow(0)

    def _create_placeholder_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label = QLabel("请从左侧选择要查看的监控项目")
        label.setStyleSheet("font-size: 16px; color: #666;")
        layout.addWidget(label)
        return page

    def on_menu_changed(self, current, previous):
        if not current:
            return

        page_id = current.data(Qt.ItemDataRole.UserRole)
        self._show_page(page_id)

    def _show_page(self, page_id):
        # 停止当前定时器
        if self.timer:
            self.timer.stop()
            self.timer = None

        # 如果页面不存在，创建它
        if page_id not in self.pages:
            self.pages[page_id] = self._create_page(page_id)
            self.content_stack.addWidget(self.pages[page_id])

        # 切换到该页面
        self.content_stack.setCurrentWidget(self.pages[page_id])
        self.current_page = page_id

        # 启动对应的更新定时器
        self._start_timer_for_page(page_id)

    def _create_page(self, page_id):
        """延迟创建页面"""
        if page_id == "cpu":
            return self._create_cpu_page()
        elif page_id == "memory":
            return self._create_memory_page()
        elif page_id == "gpu":
            return self._create_gpu_page()
        elif page_id == "disk":
            return self._create_disk_page()
        elif page_id == "network":
            return self._create_network_page()
        return QWidget()

    def _start_timer_for_page(self, page_id):
        """为当前页面启动更新定时器"""
        # 只在widget可见时启动定时器
        if not self._is_visible:
            return

        if self.timer:
            self.timer.stop()

        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self._update_page(page_id))
        self.timer.start(self._page_intervals.get(page_id, 2500))
        # 立即更新一次
        QTimer.singleShot(100, lambda: self._update_page(page_id))

    @staticmethod
    def _set_label_if_changed(label, text):
        if label.text() != text:
            label.setText(text)

    @staticmethod
    def _set_bar_if_changed(bar, value, text_format=None):
        if bar.value() != value:
            bar.setValue(value)
        if text_format is not None and bar.format() != text_format:
            bar.setFormat(text_format)

    def _update_page(self, page_id):
        """更新指定页面"""
        # 不可见时跳过更新
        if not self._is_visible:
            return

        try:
            if page_id == "cpu":
                self._update_cpu()
            elif page_id == "memory":
                self._update_memory()
            elif page_id == "gpu":
                self._update_gpu()
            elif page_id == "disk":
                self._update_disk()
            elif page_id == "network":
                self._update_network()
        except Exception as e:
            print(f"Update {page_id} error: {e}")

    # ==================== CPU 页面 ====================
    def _create_cpu_page(self):
        import psutil

        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(20)

        # CPU 卡片
        card = MonitorCard("CPU 处理器")

        # 使用率大数字
        header = QHBoxLayout()
        self.cpu_usage_label = QLabel("0%")
        self.cpu_usage_label.setStyleSheet("""
            font-size: 48px;
            font-weight: bold;
            color: #2E7D32;
        """)
        header.addWidget(self.cpu_usage_label)

        info_layout = QVBoxLayout()
        info_layout.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.cpu_name_label = QLabel("检测中...")
        self.cpu_name_label.setStyleSheet("color: #424242; font-size: 14px; font-weight: bold;")
        self.cpu_freq_label = QLabel("- MHz")
        self.cpu_freq_label.setStyleSheet("color: #1565C0; font-size: 14px;")
        info_layout.addWidget(self.cpu_name_label)
        info_layout.addWidget(self.cpu_freq_label)
        header.addLayout(info_layout)

        card.card_layout.addLayout(header)

        # 进度条
        self.cpu_progress = QProgressBar()
        self.cpu_progress.setRange(0, 100)
        self.cpu_progress.setTextVisible(False)
        self.cpu_progress.setFixedHeight(10)
        self.cpu_progress.setStyleSheet("""
            QProgressBar { border: none; background-color: #E8F5E9; border-radius: 5px; }
            QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #66BB6A, stop:1 #43A047); border-radius: 5px; }
        """)
        card.card_layout.addWidget(self.cpu_progress)

        # 核心数
        cpu_count = psutil.cpu_count(logical=False) or 0
        logical_count = psutil.cpu_count(logical=True) or 0
        core_label = QLabel(f"核心数: {logical_count} (逻辑) / {cpu_count} (物理)")
        core_label.setStyleSheet("color: #757575; font-size: 13px; margin-top: 10px;")
        card.card_layout.addWidget(core_label)

        # 核心使用率
        cores_widget = QWidget()
        self.cores_grid = QGridLayout(cores_widget)
        self.cores_grid.setSpacing(3)
        self.core_bars = []
        cols = 8
        for i in range(logical_count):
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setTextVisible(False)
            bar.setFixedHeight(6)
            bar.setStyleSheet("QProgressBar { background: #E0E0E0; border: none; border-radius: 3px; } QProgressBar::chunk { background: #4CAF50; border-radius: 3px; }")
            self.core_bars.append(bar)
            self.cores_grid.addWidget(bar, i // cols, i % cols)
        card.card_layout.addWidget(cores_widget)

        layout.addWidget(card)
        layout.addStretch()

        page.setWidget(content)
        return page

    def _update_cpu(self):
        import psutil
        self._cpu_tick += 1
        # 总使用率
        usage = psutil.cpu_percent(interval=None)
        usage_text = f"{usage:.1f}%"
        self._set_label_if_changed(self.cpu_usage_label, usage_text)
        self._set_bar_if_changed(self.cpu_progress, int(usage))

        # 频率按较低频率采样，减少系统调用
        if self._cpu_tick % 2 == 1:
            try:
                freq = psutil.cpu_freq()
                if freq:
                    self._set_label_if_changed(self.cpu_freq_label, f"{freq.current:.0f} MHz")
            except Exception:
                pass

        # CPU名称（只获取一次）
        if self.cpu_name_label.text() == "检测中...":
            try:
                cmd = "wmic cpu get Name /value"
                result = subprocess.run(cmd, capture_output=True, text=True, shell=True, timeout=2)
                if result.returncode == 0:
                    for line in result.stdout.splitlines():
                        if "Name=" in line:
                            self.cpu_name_label.setText(line.split("=")[1].strip())
                            break
            except:
                self.cpu_name_label.setText(platform.processor())

        # 核心使用率
        if self._cpu_tick % 2 == 0:
            try:
                per_cpu = psutil.cpu_percent(interval=None, percpu=True)
                for i, pct in enumerate(per_cpu):
                    if i < len(self.core_bars):
                        self._set_bar_if_changed(self.core_bars[i], int(pct))
            except Exception:
                pass

    # ==================== 内存 页面 ====================
    def _create_memory_page(self):
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(20)

        # 物理内存卡片
        card = MonitorCard("物理内存 (RAM)")

        header = QHBoxLayout()
        self.mem_usage_label = QLabel("0%")
        self.mem_usage_label.setStyleSheet("font-size: 48px; font-weight: bold; color: #1565C0;")
        header.addWidget(self.mem_usage_label)
        header.addStretch()
        card.card_layout.addLayout(header)

        self.mem_progress = QProgressBar()
        self.mem_progress.setRange(0, 100)
        self.mem_progress.setTextVisible(False)
        self.mem_progress.setFixedHeight(10)
        self.mem_progress.setStyleSheet("""
            QProgressBar { border: none; background-color: #E3F2FD; border-radius: 5px; }
            QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #42A5F5, stop:1 #1E88E5); border-radius: 5px; }
        """)
        card.card_layout.addWidget(self.mem_progress)

        self.mem_details_label = QLabel("计算中...")
        self.mem_details_label.setStyleSheet("color: #424242; font-size: 14px; font-weight: bold; margin-top: 10px;")
        card.card_layout.addWidget(self.mem_details_label)

        layout.addWidget(card)

        # 虚拟内存卡片
        swap_card = MonitorCard("虚拟内存 (Swap/Pagefile)")
        self.swap_progress = QProgressBar()
        self.swap_progress.setRange(0, 100)
        self.swap_progress.setTextVisible(False)
        self.swap_progress.setFixedHeight(8)
        self.swap_progress.setStyleSheet("""
            QProgressBar { border: none; background-color: #E3F2FD; border-radius: 4px; }
            QProgressBar::chunk { background: #90CAF9; border-radius: 4px; }
        """)
        swap_card.card_layout.addWidget(self.swap_progress)

        self.swap_details_label = QLabel("计算中...")
        self.swap_details_label.setStyleSheet("color: #424242; font-size: 13px; margin-top: 5px;")
        swap_card.card_layout.addWidget(self.swap_details_label)

        swap_hint = QLabel("按进程显示虚拟内存占用 TOP 8（Windows 优先 private bytes）")
        swap_hint.setStyleSheet("color: #78909C; font-size: 12px;")
        swap_card.card_layout.addWidget(swap_hint)

        swap_chart_layout = QHBoxLayout()
        swap_chart_layout.setSpacing(15)
        self.swap_proc_ring_chart = RingChart()
        swap_chart_layout.addWidget(self.swap_proc_ring_chart)

        self.swap_proc_legend = ProcessMemoryLegend()
        self.swap_proc_legend.setMinimumWidth(140)
        swap_chart_layout.addWidget(self.swap_proc_legend, stretch=1)
        swap_card.card_layout.addLayout(swap_chart_layout)

        layout.addWidget(swap_card)

        # 进程内存占用卡片（环形图）
        proc_card = MonitorCard("📊 进程内存占用 TOP 8 (> 500MB)")

        chart_layout = QHBoxLayout()
        chart_layout.setSpacing(15)

        self.memory_ring_chart = RingChart()
        chart_layout.addWidget(self.memory_ring_chart)

        self.memory_legend = ProcessMemoryLegend()
        self.memory_legend.setMinimumWidth(140)
        chart_layout.addWidget(self.memory_legend, stretch=1)

        proc_card.card_layout.addLayout(chart_layout)
        layout.addWidget(proc_card)

        layout.addStretch()

        page.setWidget(content)
        return page

    def _update_memory(self):
        import psutil
        import ctypes
        self._memory_tick += 1
        swap_total_mb = 0.0

        # 物理内存
        try:
            mem = psutil.virtual_memory()
            self._set_label_if_changed(self.mem_usage_label, f"{mem.percent:.1f}%")
            self._set_bar_if_changed(self.mem_progress, int(mem.percent))

            used_gb = mem.used / (1024**3)
            total_gb = mem.total / (1024**3)
            self._set_label_if_changed(
                self.mem_details_label,
                f"已使用: {used_gb:.1f} GB / 总计: {total_gb:.1f} GB"
            )
        except Exception as e:
            print(f"Memory update error: {e}")

        # 虚拟内存 - 使用 Windows API 作为备用
        try:
            swap = psutil.swap_memory()
            if swap.total > 0:
                self._set_bar_if_changed(self.swap_progress, int(swap.percent))
                used_gb = swap.used / (1024**3)
                total_gb = swap.total / (1024**3)
                swap_total_mb = swap.total / (1024 * 1024)
                self._set_label_if_changed(
                    self.swap_details_label,
                    f"已使用: {used_gb:.1f} GB / 总计: {total_gb:.1f} GB"
                )
            else:
                raise Exception("Swap total is 0")
        except:
            # 使用 Windows API 获取提交内存信息
            try:
                class MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                stat = MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(stat)
                ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))

                total_commit = stat.ullTotalPageFile
                avail_commit = stat.ullAvailPageFile
                used_commit = total_commit - avail_commit

                if total_commit > 0:
                    pct = (used_commit / total_commit) * 100
                    self._set_bar_if_changed(self.swap_progress, int(pct))
                    swap_total_mb = total_commit / (1024 * 1024)
                    self._set_label_if_changed(
                        self.swap_details_label,
                        f"提交内存: {used_commit/(1024**3):.1f} GB / {total_commit/(1024**3):.1f} GB"
                    )
                else:
                    self._set_label_if_changed(self.swap_details_label, "虚拟内存信息不可用")
            except Exception as e:
                self._set_label_if_changed(self.swap_details_label, "虚拟内存信息不可用")

        # 进程扫描频率再降一档，避免高开销 process_iter
        if self._memory_tick % 3 == 0:
            try:
                self._update_process_memory_chart()
            except Exception as e:
                print(f"Process memory chart error: {e}")
        if self._swap_chart_signature is None or self._memory_tick % 6 == 0:
            try:
                self._update_swap_process_chart(swap_total_mb)
            except Exception as e:
                print(f"Swap process chart error: {e}")

    def _update_process_memory_chart(self):
        """更新进程内存环形图"""
        import psutil

        processes = []
        for proc in psutil.process_iter(['name', 'memory_info']):
            try:
                mem_info = proc.info.get('memory_info')
                if mem_info:
                    mem_mb = mem_info.rss / (1024 * 1024)
                    if mem_mb > 500:  # 只显示 > 500MB 的进程
                        name = proc.info.get('name', 'Unknown')
                        processes.append((name, mem_mb))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass

        processes.sort(key=lambda x: x[1], reverse=True)
        top_processes = processes[:8]

        memory = psutil.virtual_memory()
        total_mb = memory.total / (1024 * 1024)

        signature = (
            round(total_mb, 0),
            tuple((name, round(mem_mb, 0)) for name, mem_mb in top_processes),
        )
        if signature == self._memory_chart_signature:
            return
        self._memory_chart_signature = signature

        if hasattr(self, 'memory_ring_chart') and hasattr(self, 'memory_legend'):
            self.memory_ring_chart.set_data(top_processes, total_mb)
            self.memory_legend.set_data(top_processes)

    def _update_swap_process_chart(self, swap_total_mb):
        """更新虚拟内存进程环形图（Windows 优先 private bytes，其他平台回退 vms）"""
        import psutil

        processes = []
        for proc in psutil.process_iter(['name', 'memory_info']):
            try:
                mem_info = proc.info.get('memory_info')
                if not mem_info:
                    continue
                vm_bytes = getattr(mem_info, 'private', 0) or getattr(mem_info, 'vms', 0)
                if vm_bytes <= 0:
                    continue
                vm_mb = vm_bytes / (1024 * 1024)
                if vm_mb < 200:
                    continue
                name = proc.info.get('name', 'Unknown')
                processes.append((name, vm_mb))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass

        processes.sort(key=lambda x: x[1], reverse=True)
        top_processes = processes[:8]
        if swap_total_mb <= 0:
            swap_total_mb = sum(x[1] for x in top_processes) * 1.2 if top_processes else 1.0

        signature = (
            round(swap_total_mb, 0),
            tuple((name, round(mem_mb, 0)) for name, mem_mb in top_processes),
        )
        if signature == self._swap_chart_signature:
            return
        self._swap_chart_signature = signature

        if hasattr(self, 'swap_proc_ring_chart') and hasattr(self, 'swap_proc_legend'):
            self.swap_proc_ring_chart.set_data(top_processes, swap_total_mb)
            self.swap_proc_legend.set_data(top_processes)

    # ==================== GPU 页面 ====================
    def _create_gpu_page(self):
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(20)

        card = MonitorCard("GPU 显卡")

        header = QHBoxLayout()
        self.gpu_usage_label = QLabel("0%")
        self.gpu_usage_label.setStyleSheet("font-size: 48px; font-weight: bold; color: #7B1FA2;")
        header.addWidget(self.gpu_usage_label)

        info_layout = QVBoxLayout()
        info_layout.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.gpu_name_label = QLabel("检测中...")
        self.gpu_name_label.setStyleSheet("color: #424242; font-size: 14px; font-weight: bold;")
        self.gpu_temp_label = QLabel("--°C")
        self.gpu_temp_label.setStyleSheet("color: #E65100; font-size: 16px; font-weight: bold;")
        info_layout.addWidget(self.gpu_name_label)
        info_layout.addWidget(self.gpu_temp_label)
        header.addLayout(info_layout)

        card.card_layout.addLayout(header)

        self.gpu_progress = QProgressBar()
        self.gpu_progress.setRange(0, 100)
        self.gpu_progress.setTextVisible(False)
        self.gpu_progress.setFixedHeight(10)
        self.gpu_progress.setStyleSheet("""
            QProgressBar { border: none; background-color: #F3E5F5; border-radius: 5px; }
            QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #AB47BC, stop:1 #8E24AA); border-radius: 5px; }
        """)
        card.card_layout.addWidget(self.gpu_progress)

        # VRAM
        vram_layout = QHBoxLayout()
        vram_layout.addWidget(QLabel("显存 VRAM:"))
        self.gpu_vram_label = QLabel("0 / 0 MB")
        self.gpu_vram_label.setStyleSheet("color: #424242; font-size: 13px;")
        vram_layout.addStretch()
        vram_layout.addWidget(self.gpu_vram_label)
        card.card_layout.addLayout(vram_layout)

        self.gpu_vram_progress = QProgressBar()
        self.gpu_vram_progress.setRange(0, 100)
        self.gpu_vram_progress.setTextVisible(False)
        self.gpu_vram_progress.setFixedHeight(6)
        self.gpu_vram_progress.setStyleSheet("""
            QProgressBar { border: none; background-color: #ECEFF1; border-radius: 3px; }
            QProgressBar::chunk { background-color: #7E57C2; border-radius: 3px; }
        """)
        card.card_layout.addWidget(self.gpu_vram_progress)

        layout.addWidget(card)
        layout.addStretch()

        page.setWidget(content)
        return page

    def _update_gpu(self):
        try:
            cmd = [
                'nvidia-smi',
                '--query-gpu=temperature.gpu,utilization.gpu,memory.total,memory.used,name',
                '--format=csv,noheader,nounits'
            ]
            startupinfo = None
            if hasattr(subprocess, 'STARTUPINFO'):
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

            result = subprocess.run(
                cmd, capture_output=True, text=True,
                startupinfo=startupinfo,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0,
                timeout=2
            )

            if result.returncode == 0:
                output = result.stdout.strip()
                if output:
                    parts = [x.strip() for x in output.split(',')]
                    if len(parts) >= 5:
                        temp, util, mem_total, mem_used, name = parts[0], parts[1], parts[2], parts[3], parts[4]

                        self.gpu_usage_label.setText(f"{util}%")
                        self.gpu_progress.setValue(int(util) if util.isdigit() else 0)
                        self.gpu_temp_label.setText(f"{temp}°C")
                        self.gpu_name_label.setText(name)

                        self.gpu_vram_label.setText(f"{mem_used} / {mem_total} MB")
                        if mem_total.isdigit() and float(mem_total) > 0:
                            pct = (float(mem_used) / float(mem_total)) * 100
                            self.gpu_vram_progress.setValue(int(pct))
        except subprocess.TimeoutExpired:
            pass
        except Exception as e:
            if self.gpu_name_label.text() == "检测中...":
                self.gpu_name_label.setText("GPU 信息不可用")
                self.gpu_usage_label.setText("N/A")

    # ==================== 磁盘 页面 ====================
    def _create_disk_page(self):
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        content = QWidget()
        self.disk_layout = QVBoxLayout(content)
        self.disk_layout.setSpacing(15)
        self.disk_cards = {}
        self._disk_layout_has_stretch = False

        page.setWidget(content)
        return page

    def _rebuild_disk_cards(self, disk_entries):
        while self.disk_layout.count():
            item = self.disk_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.disk_cards = {}
        self._disk_layout_has_stretch = False

        for mountpoint, device, _ in disk_entries:
            card = MonitorCard(f"💽 {device}")

            info_label = QLabel("")
            info_label.setStyleSheet("color: #424242; font-size: 13px;")
            card.card_layout.addWidget(info_label)

            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setTextVisible(True)
            bar.setFixedHeight(20)
            bar.setStyleSheet("""
                QProgressBar { border: none; background-color: #ECEFF1; border-radius: 4px; text-align: center; }
                QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #42A5F5, stop:1 #1976D2); border-radius: 4px; }
            """)
            card.card_layout.addWidget(bar)

            self.disk_layout.addWidget(card)
            self.disk_cards[mountpoint] = {"info_label": info_label, "bar": bar}

        self.disk_layout.addStretch()
        self._disk_layout_has_stretch = True

    def _update_disk(self):
        import psutil
        partitions = psutil.disk_partitions()
        disk_entries = []

        for part in partitions:
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except Exception:
                continue
            disk_entries.append((part.mountpoint, part.device, usage))

        mountpoints = {entry[0] for entry in disk_entries}
        if set(self.disk_cards.keys()) != mountpoints:
            self._rebuild_disk_cards(disk_entries)

        for mountpoint, _, usage in disk_entries:
            card_refs = self.disk_cards.get(mountpoint)
            if not card_refs:
                continue
            pct = usage.percent
            total_gb = usage.total / (1024**3)
            used_gb = usage.used / (1024**3)
            free_gb = usage.free / (1024**3)
            self._set_label_if_changed(
                card_refs["info_label"],
                f"已使用: {used_gb:.1f} GB / 总计: {total_gb:.1f} GB (剩余: {free_gb:.1f} GB)"
            )
            self._set_bar_if_changed(card_refs["bar"], int(pct), f"{pct:.1f}%")

    # ==================== 网络 页面 ====================
    def _create_network_page(self):
        import psutil
        import time

        self.last_net_io = psutil.net_io_counters()
        self.last_net_time = time.time()
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(20)

        card = MonitorCard("网络流量")

        # 上传
        up_layout = QHBoxLayout()
        up_icon = QLabel("↑")
        up_icon.setStyleSheet("color: #E65100; font-size: 20px; font-weight: bold;")
        up_label = QLabel("上传")
        up_label.setStyleSheet("color: #616161; font-size: 14px;")
        self.net_upload_label = QLabel("0 KB/s")
        self.net_upload_label.setStyleSheet("font-size: 18px; font-weight: bold; color: #E65100;")
        self.net_upload_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        up_layout.addWidget(up_icon)
        up_layout.addWidget(up_label)
        up_layout.addStretch()
        up_layout.addWidget(self.net_upload_label)
        card.card_layout.addLayout(up_layout)

        # 下载
        down_layout = QHBoxLayout()
        down_icon = QLabel("↓")
        down_icon.setStyleSheet("color: #2E7D32; font-size: 20px; font-weight: bold;")
        down_label = QLabel("下载")
        down_label.setStyleSheet("color: #616161; font-size: 14px;")
        self.net_download_label = QLabel("0 KB/s")
        self.net_download_label.setStyleSheet("font-size: 18px; font-weight: bold; color: #2E7D32;")
        self.net_download_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        down_layout.addWidget(down_icon)
        down_layout.addWidget(down_label)
        down_layout.addStretch()
        down_layout.addWidget(self.net_download_label)
        card.card_layout.addLayout(down_layout)

        # 分割线
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("background-color: #E0E0E0;")
        card.card_layout.addWidget(line)

        # 总流量
        self.net_total_label = QLabel("总流量: 计算中...")
        self.net_total_label.setStyleSheet("color: #757575; font-size: 13px;")
        self.net_total_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card.card_layout.addWidget(self.net_total_label)

        layout.addWidget(card)
        layout.addStretch()

        page.setWidget(content)
        return page

    def _update_network(self):
        import psutil
        import time  # [新增]
        try:
            current = psutil.net_io_counters()
            current_time = time.time()  # [新增] 获取当前时间

            # [新增] 确保有上一次的时间记录
            if not hasattr(self, 'last_net_time'):
                self.last_net_time = current_time
                self.last_net_io = current
                return

            # [新增] 计算真实的时间间隔
            dt = current_time - self.last_net_time

            # [新增] 逻辑修正：
            # 如果时间间隔太小(刚启动) 或 太大(切换页面导致暂停)，则只更新基准，不计算速度
            # 这里的 3.0 是基于定时器 2.0秒 设置的缓冲
            if dt < 0.1 or dt > 3.0:
                self.last_net_io = current
                self.last_net_time = current_time
                return

            # 计算速度 (使用真实时间差 dt，而不是硬编码的 2)
            sent_speed = (current.bytes_sent - self.last_net_io.bytes_sent) / dt
            recv_speed = (current.bytes_recv - self.last_net_io.bytes_recv) / dt

            self.last_net_io = current
            self.last_net_time = current_time  # [新增] 更新时间戳


            # 格式化速度
            def fmt_speed(bps):
                if bps >= 1024 * 1024:
                    return f"{bps / (1024*1024):.1f} MB/s"
                elif bps >= 1024:
                    return f"{bps / 1024:.1f} KB/s"
                else:
                    return f"{bps:.0f} B/s"

            self.net_upload_label.setText(fmt_speed(sent_speed))
            self.net_download_label.setText(fmt_speed(recv_speed))

            # 总流量
            total_sent_gb = current.bytes_sent / (1024**3)
            total_recv_gb = current.bytes_recv / (1024**3)
            self.net_total_label.setText(f"总发送: {total_sent_gb:.2f} GB | 总接收: {total_recv_gb:.2f} GB")
        except Exception as e:
            print(f"Network update error: {e}")

