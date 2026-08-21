# modules/feature_c.py
"""Responsive local system monitor with background data collection."""

from __future__ import annotations

from datetime import datetime
import time
from typing import Any

from PyQt6.QtCore import (
    QEvent,
    QObject,
    QThread,
    QTimer,
    Qt,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from modules.system_monitor import MonitorSnapshot, SystemMonitorCollector


def get_feature():
    return {
        "name": "系统监控",
        "icon": "assets/icons/system_monitor.png",
        "category": "系统管理",
        "widget": FeatureCWidget,
    }


def _format_bytes(value: int | float | None, *, per_second: bool = False) -> str:
    if value is None:
        return "N/A"
    amount = max(0.0, float(value))
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    unit = units[0]
    for candidate in units:
        unit = candidate
        if amount < 1024.0 or candidate == units[-1]:
            break
        amount /= 1024.0
    precision = 0 if unit == "B" else 1
    suffix = "/s" if per_second else ""
    return f"{amount:.{precision}f} {unit}{suffix}"


def _format_percent(value: int | float | None) -> str:
    return "N/A" if value is None else f"{float(value):.1f}%"


class MonitorCard(QFrame):
    """Shared visual container for a monitor section."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setStyleSheet(
            """
            QFrame {
                background-color: white;
                border: 1px solid #E2E8F0;
                border-radius: 12px;
                padding: 5px;
            }
            QLabel {
                border: none;
                background: transparent;
            }
            """
        )
        self.card_layout = QVBoxLayout(self)
        self.card_layout.setContentsMargins(20, 18, 20, 18)
        self.card_layout.setSpacing(10)

        title_label = QLabel(title)
        title_font = QFont("Microsoft YaHei", 11)
        title_font.setBold(True)
        title_label.setFont(title_font)
        title_label.setStyleSheet("color: #475569; margin-bottom: 4px;")
        self.card_layout.addWidget(title_label)


class ProcessRankingWidget(QWidget):
    """Reusable non-additive process ranking display."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows_layout = QVBoxLayout(self)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(8)
        self.empty_label = QLabel("暂无可显示的进程数据")
        self.empty_label.setStyleSheet("color: #94A3B8; padding: 8px 0;")
        self.rows_layout.addWidget(self.empty_label)
        self._rows: list[dict[str, Any]] = []

    def _create_row(self) -> dict[str, Any]:
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)

        header = QHBoxLayout()
        name_label = QLabel("")
        name_label.setStyleSheet("color: #334155; font-size: 12px;")
        value_label = QLabel("")
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        value_label.setStyleSheet("color: #64748B; font-size: 12px;")
        header.addWidget(name_label, stretch=1)
        header.addWidget(value_label)
        layout.addLayout(header)

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setStyleSheet(
            """
            QProgressBar { background: #E2E8F0; border: none; border-radius: 3px; }
            QProgressBar::chunk { background: #6366F1; border-radius: 3px; }
            """
        )
        layout.addWidget(bar)
        self.rows_layout.addWidget(container)
        row = {
            "container": container,
            "name": name_label,
            "value": value_label,
            "bar": bar,
        }
        self._rows.append(row)
        return row

    def set_entries(
        self,
        entries: list[dict[str, Any]] | None,
        *,
        denominator: int | float | None = None,
    ) -> None:
        values = list(entries or [])[:8]
        self.empty_label.setVisible(not values)
        while len(self._rows) < len(values):
            self._create_row()

        maximum = float(denominator or 0)
        if maximum <= 0 and values:
            maximum = max(float(item.get("bytes") or 0) for item in values)
        maximum = maximum or 1.0

        for index, entry in enumerate(values):
            row = self._rows[index]
            row["container"].show()
            pid = int(entry.get("pid") or 0)
            name = str(entry.get("name") or f"PID {pid}")
            label = f"{name}  ·  PID {pid}" if pid else name
            row["name"].setText(label)
            byte_value = max(0, int(entry.get("bytes") or 0))
            row["value"].setText(_format_bytes(byte_value))
            row["bar"].setValue(
                max(0, min(100, int(byte_value / maximum * 100.0)))
            )

        for index in range(len(values), len(self._rows)):
            self._rows[index]["container"].hide()


class SystemMonitorWorker(QObject):
    """Runs blocking local telemetry calls outside the GUI thread."""

    result_ready = pyqtSignal(object)

    def __init__(self, collector=None):
        super().__init__()
        self.collector = collector or SystemMonitorCollector()

    @pyqtSlot(str, int)
    def collect_page(self, page: str, generation: int) -> None:
        thread = QThread.currentThread()
        if thread.isInterruptionRequested():
            return

        started = time.perf_counter()
        try:
            result = self.collector.collect(
                page,
                should_stop=thread.isInterruptionRequested,
            )
            snapshot = MonitorSnapshot(
                page=page,
                generation=generation,
                data=result.data,
                status=result.status,
                message=result.message,
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )
        except Exception as exc:
            snapshot = MonitorSnapshot(
                page=page,
                generation=generation,
                status="error",
                message=f"采集失败：{exc}",
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )

        if not thread.isInterruptionRequested():
            self.result_ready.emit(snapshot)


class FeatureCWidget(QWidget):
    """System monitoring UI. All source access is delegated to one worker."""

    feature_name = "系统监控"
    collect_requested = pyqtSignal(str, int)

    def __init__(self, main_window=None, collector=None):
        super().__init__()
        self.main_window = main_window
        self.current_page: str | None = None
        self._is_visible = False
        self._closed = False
        self._request_in_flight = False
        self._generation = 0
        self._page_intervals = {
            "cpu": 2500,
            "memory": 5000,
            "gpu": 3500,
            "disk": 7000,
            "network": 2000,
        }

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._request_current_page)

        self.init_ui()

        self.worker_thread = QThread(self)
        self.worker = SystemMonitorWorker(collector)
        self.worker.moveToThread(self.worker_thread)
        self.collect_requested.connect(self.worker.collect_page)
        self.worker.result_ready.connect(self._handle_snapshot)
        self.worker_thread.finished.connect(self.worker.deleteLater)
        self.worker_thread.start()

    def showEvent(self, event):
        super().showEvent(event)
        if self._closed:
            return
        self._is_visible = True
        self._start_timer_for_current_page()
        self._request_current_page()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._is_visible = False
        self.timer.stop()
        self._generation += 1

    def event(self, event):
        if event.type() == QEvent.Type.DeferredDelete and not self.shutdown():
            # Keeping the widget alive is safer than deleting a running QThread.
            return True
        return super().event(event)

    def closeEvent(self, event):
        if not self.shutdown():
            event.ignore()
            QTimer.singleShot(150, self.close)
            return
        super().closeEvent(event)

    def shutdown(self):
        try:
            thread_running = self.worker_thread.isRunning()
        except (AttributeError, RuntimeError):
            thread_running = False
        if self._closed and not thread_running:
            return True

        self._closed = True
        self._is_visible = False
        self.timer.stop()
        self._generation += 1
        try:
            self.collect_requested.disconnect(self.worker.collect_page)
        except (AttributeError, RuntimeError, TypeError):
            pass

        if thread_running:
            self.worker_thread.requestInterruption()
            self.worker_thread.quit()
            self._set_status_text(
                "后台采集正在停止，请稍后再次关闭此页面。",
                "#B45309",
                "#FFFBEB",
            )
            return False

        # MainWindow inspects widget attributes after calling shutdown().
        # Do not leave a Python wrapper pointing at a QObject deleted by Qt.
        self.worker = None
        self._request_in_flight = False
        return True

    cleanup = shutdown

    def can_close(self):
        """Only allow the tab owner to delete us after the worker has stopped."""

        return self.shutdown()

    def init_ui(self):
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        left_panel = QWidget()
        left_panel.setFixedWidth(200)
        left_panel.setStyleSheet(
            """
            QWidget {
                background-color: #F8FAFC;
                border-right: 1px solid #E2E8F0;
            }
            """
        )
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 20, 0, 20)
        left_layout.setSpacing(5)

        title = QLabel("📊 系统监控")
        title.setStyleSheet(
            """
            font-size: 18px;
            font-weight: bold;
            color: #1E293B;
            padding: 10px 20px;
            border: none;
            """
        )
        left_layout.addWidget(title)

        self.menu_list = QListWidget()
        self.menu_list.setStyleSheet(
            """
            QListWidget { background: transparent; border: none; outline: none; }
            QListWidget::item {
                padding: 12px 20px;
                color: #334155;
            }
            QListWidget::item:selected {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 #6366F1, stop:1 #7C3AED
                );
                color: white;
            }
            QListWidget::item:hover:!selected { background-color: #E2E8F0; }
            """
        )
        for text, page_id in [
            ("🖥️ CPU 处理器", "cpu"),
            ("💾 内存", "memory"),
            ("🎮 GPU 显卡", "gpu"),
            ("💽 磁盘存储", "disk"),
            ("🌐 网络", "network"),
        ]:
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, page_id)
            self.menu_list.addItem(item)
        self.menu_list.currentItemChanged.connect(self.on_menu_changed)
        left_layout.addWidget(self.menu_list)
        left_layout.addStretch()
        main_layout.addWidget(left_panel)

        right_panel = QWidget()
        right_panel.setStyleSheet("background-color: #F1F5F9;")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(20, 16, 20, 20)
        right_layout.setSpacing(10)

        self.status_label = QLabel("等待开始采样")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(
            """
            color: #64748B;
            background: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-radius: 8px;
            padding: 8px 12px;
            """
        )
        right_layout.addWidget(self.status_label)

        self.content_stack = QStackedWidget()
        self.content_stack.setStyleSheet("background: transparent;")
        self.placeholder_page = self._create_placeholder_page()
        self.content_stack.addWidget(self.placeholder_page)
        self.pages: dict[str, QWidget] = {}
        right_layout.addWidget(self.content_stack)
        main_layout.addWidget(right_panel, stretch=1)

        self.menu_list.setCurrentRow(0)

    @staticmethod
    def _create_placeholder_page():
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label = QLabel("请从左侧选择要查看的监控项目")
        label.setStyleSheet("font-size: 16px; color: #64748B;")
        layout.addWidget(label)
        return page

    def on_menu_changed(self, current, previous):
        if current:
            self._show_page(current.data(Qt.ItemDataRole.UserRole))

    def _show_page(self, page_id: str):
        if page_id not in self.pages:
            page = self._create_page(page_id)
            self.pages[page_id] = page
            self.content_stack.addWidget(page)

        self.current_page = page_id
        self._generation += 1
        self.content_stack.setCurrentWidget(self.pages[page_id])
        self._start_timer_for_current_page()
        if self._request_in_flight:
            self._set_status_text("等待当前采样结束后刷新此页面", "#92400E", "#FFFBEB")
        else:
            self._request_current_page()

    def _create_page(self, page_id: str):
        factories = {
            "cpu": self._create_cpu_page,
            "memory": self._create_memory_page,
            "gpu": self._create_gpu_page,
            "disk": self._create_disk_page,
            "network": self._create_network_page,
        }
        return factories.get(page_id, QWidget)()

    def _start_timer_for_current_page(self):
        if not self._is_visible or not self.current_page or self._closed:
            return
        self.timer.setInterval(self._page_intervals.get(self.current_page, 3000))
        if not self.timer.isActive():
            self.timer.start()

    @pyqtSlot()
    def _request_current_page(self):
        if (
            self._closed
            or not self._is_visible
            or not self.current_page
            or self._request_in_flight
            or not self.worker_thread.isRunning()
        ):
            return
        self._request_in_flight = True
        page_name = {
            "cpu": "CPU",
            "memory": "内存",
            "gpu": "GPU",
            "disk": "磁盘",
            "network": "网络",
        }.get(self.current_page, self.current_page)
        self._set_status_text(f"正在刷新 {page_name} 数据…", "#1D4ED8", "#EFF6FF")
        self.collect_requested.emit(self.current_page, self._generation)

    @pyqtSlot(object)
    def _handle_snapshot(self, snapshot: MonitorSnapshot):
        self._request_in_flight = False
        if self._closed:
            return
        if (
            snapshot.generation != self._generation
            or snapshot.page != self.current_page
        ):
            self._request_current_page()
            return

        apply_method = getattr(self, f"_apply_{snapshot.page}", None)
        try:
            if apply_method:
                apply_method(snapshot.data)
        except Exception as exc:
            snapshot.status = "error"
            snapshot.message = f"界面更新失败：{exc}"
        self._update_status(snapshot)

    def _set_status_text(self, text: str, color: str, background: str):
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            f"""
            color: {color};
            background: {background};
            border: 1px solid #E2E8F0;
            border-radius: 8px;
            padding: 8px 12px;
            """
        )

    def _update_status(self, snapshot: MonitorSnapshot):
        style = {
            "ok": ("●", "#166534", "#F0FDF4"),
            "warming": ("◐", "#1D4ED8", "#EFF6FF"),
            "partial": ("▲", "#92400E", "#FFFBEB"),
            "unavailable": ("○", "#475569", "#F8FAFC"),
            "error": ("×", "#B91C1C", "#FEF2F2"),
        }
        icon, color, background = style.get(snapshot.status, style["error"])
        sampled = datetime.fromtimestamp(snapshot.sampled_at).strftime("%H:%M:%S")
        message = snapshot.message or "更新完成"
        text = f"{icon} {message} · {sampled} · {snapshot.duration_ms:.0f} ms"
        self._set_status_text(text, color, background)

    @staticmethod
    def _set_label_if_changed(label: QLabel, text: str):
        if label.text() != text:
            label.setText(text)

    @staticmethod
    def _set_bar_if_changed(
        bar: QProgressBar,
        value: int | float | None,
        text_format: str | None = None,
    ):
        bounded = 0 if value is None else max(0, min(100, int(value)))
        if bar.value() != bounded:
            bar.setValue(bounded)
        if text_format is not None and bar.format() != text_format:
            bar.setFormat(text_format)

    @staticmethod
    def _scroll_page():
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(16)
        page.setWidget(content)
        return page, content, layout

    # CPU
    def _create_cpu_page(self):
        page, _, layout = self._scroll_page()
        card = MonitorCard("CPU 处理器")

        header = QHBoxLayout()
        self.cpu_usage_label = QLabel("采样中…")
        self.cpu_usage_label.setStyleSheet(
            "font-size: 42px; font-weight: bold; color: #15803D;"
        )
        header.addWidget(self.cpu_usage_label)
        info = QVBoxLayout()
        info.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.cpu_name_label = QLabel("正在读取处理器型号…")
        self.cpu_name_label.setStyleSheet(
            "color: #334155; font-size: 14px; font-weight: bold;"
        )
        self.cpu_freq_label = QLabel("频率: N/A")
        self.cpu_freq_label.setStyleSheet("color: #1D4ED8; font-size: 13px;")
        info.addWidget(self.cpu_name_label)
        info.addWidget(self.cpu_freq_label)
        header.addLayout(info)
        card.card_layout.addLayout(header)

        self.cpu_progress = QProgressBar()
        self.cpu_progress.setRange(0, 100)
        self.cpu_progress.setTextVisible(False)
        self.cpu_progress.setFixedHeight(10)
        self.cpu_progress.setStyleSheet(
            """
            QProgressBar { border: none; background: #DCFCE7; border-radius: 5px; }
            QProgressBar::chunk { background: #22C55E; border-radius: 5px; }
            """
        )
        card.card_layout.addWidget(self.cpu_progress)

        self.cpu_core_label = QLabel("核心数: 读取中…")
        self.cpu_core_label.setStyleSheet("color: #64748B; font-size: 13px;")
        card.card_layout.addWidget(self.cpu_core_label)

        self.cores_widget = QWidget()
        self.cores_grid = QGridLayout(self.cores_widget)
        self.cores_grid.setSpacing(4)
        self.core_bars: list[QProgressBar] = []
        card.card_layout.addWidget(self.cores_widget)
        layout.addWidget(card)
        layout.addStretch()
        return page

    def _ensure_core_bars(self, count: int):
        if len(self.core_bars) == count:
            return
        while self.cores_grid.count():
            item = self.cores_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.core_bars = []
        for index in range(count):
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setTextVisible(False)
            bar.setFixedHeight(7)
            bar.setToolTip(f"逻辑处理器 {index + 1}")
            bar.setStyleSheet(
                """
                QProgressBar { background: #E2E8F0; border: none; border-radius: 3px; }
                QProgressBar::chunk { background: #22C55E; border-radius: 3px; }
                """
            )
            self.core_bars.append(bar)
            self.cores_grid.addWidget(bar, index // 8, index % 8)

    def _apply_cpu(self, data: dict[str, Any]):
        usage = data.get("usage_percent")
        self._set_label_if_changed(
            self.cpu_usage_label,
            "采样中…" if usage is None else _format_percent(usage),
        )
        self._set_bar_if_changed(self.cpu_progress, usage)
        self._set_label_if_changed(
            self.cpu_name_label,
            str(data.get("name") or "处理器型号不可用"),
        )
        frequency = data.get("frequency_mhz")
        frequency_text = (
            "频率: N/A"
            if frequency is None
            else f"系统报告频率: {float(frequency):.0f} MHz"
        )
        self._set_label_if_changed(self.cpu_freq_label, frequency_text)
        logical = int(data.get("logical_count") or 0)
        physical = int(data.get("physical_count") or 0)
        self._set_label_if_changed(
            self.cpu_core_label,
            f"核心数: {logical} 逻辑 / {physical} 物理",
        )
        per_cpu = list(data.get("per_cpu_percent") or [])
        self._ensure_core_bars(logical)
        for index, bar in enumerate(self.core_bars):
            self._set_bar_if_changed(
                bar,
                per_cpu[index] if index < len(per_cpu) else None,
            )

    # Memory
    def _create_memory_page(self):
        page, _, layout = self._scroll_page()

        ram_card = MonitorCard("物理内存 RAM")
        ram_header = QHBoxLayout()
        self.mem_usage_label = QLabel("N/A")
        self.mem_usage_label.setStyleSheet(
            "font-size: 42px; font-weight: bold; color: #1D4ED8;"
        )
        ram_header.addWidget(self.mem_usage_label)
        ram_header.addStretch()
        ram_card.card_layout.addLayout(ram_header)
        self.mem_progress = QProgressBar()
        self.mem_progress.setRange(0, 100)
        self.mem_progress.setTextVisible(False)
        self.mem_progress.setFixedHeight(10)
        self.mem_progress.setStyleSheet(
            """
            QProgressBar { border: none; background: #DBEAFE; border-radius: 5px; }
            QProgressBar::chunk { background: #3B82F6; border-radius: 5px; }
            """
        )
        ram_card.card_layout.addWidget(self.mem_progress)
        self.mem_details_label = QLabel("等待采样…")
        self.mem_details_label.setStyleSheet("color: #334155; font-size: 13px;")
        ram_card.card_layout.addWidget(self.mem_details_label)
        layout.addWidget(ram_card)

        commit_card = MonitorCard("系统提交内存")
        self.commit_progress = QProgressBar()
        self.commit_progress.setRange(0, 100)
        self.commit_progress.setTextVisible(True)
        self.commit_progress.setFixedHeight(18)
        self.commit_progress.setStyleSheet(
            """
            QProgressBar {
                border: none; background: #F3E8FF; border-radius: 4px;
                text-align: center;
            }
            QProgressBar::chunk { background: #A855F7; border-radius: 4px; }
            """
        )
        commit_card.card_layout.addWidget(self.commit_progress)
        self.commit_details_label = QLabel("等待采样…")
        self.commit_details_label.setStyleSheet("color: #334155; font-size: 13px;")
        commit_card.card_layout.addWidget(self.commit_details_label)
        commit_hint = QLabel(
            "Windows GetPerformanceInfo：已提交页 / 当前提交上限，不等同于页面文件占用。"
        )
        commit_hint.setWordWrap(True)
        commit_hint.setStyleSheet("color: #64748B; font-size: 11px;")
        commit_card.card_layout.addWidget(commit_hint)
        layout.addWidget(commit_card)

        pagefile_card = MonitorCard("页面文件")
        self.pagefile_progress = QProgressBar()
        self.pagefile_progress.setRange(0, 100)
        self.pagefile_progress.setTextVisible(True)
        self.pagefile_progress.setFixedHeight(18)
        self.pagefile_progress.setStyleSheet(
            """
            QProgressBar {
                border: none; background: #FEF3C7; border-radius: 4px;
                text-align: center;
            }
            QProgressBar::chunk { background: #F59E0B; border-radius: 4px; }
            """
        )
        pagefile_card.card_layout.addWidget(self.pagefile_progress)
        self.pagefile_details_label = QLabel("等待采样…")
        self.pagefile_details_label.setWordWrap(True)
        self.pagefile_details_label.setStyleSheet("color: #334155; font-size: 13px;")
        pagefile_card.card_layout.addWidget(self.pagefile_details_label)
        layout.addWidget(pagefile_card)

        working_card = MonitorCard("进程工作集排行 TOP 8")
        working_hint = QLabel("工作集包含共享页，只用于排行，不将各进程相加为总内存。")
        working_hint.setWordWrap(True)
        working_hint.setStyleSheet("color: #64748B; font-size: 11px;")
        working_card.card_layout.addWidget(working_hint)
        self.working_set_ranking = ProcessRankingWidget()
        working_card.card_layout.addWidget(self.working_set_ranking)
        layout.addWidget(working_card)

        private_card = MonitorCard("进程专用提交量排行 TOP 8")
        private_hint = QLabel("专用提交量是进程 Commit Charge，不代表实际驻留在页面文件中的字节。")
        private_hint.setWordWrap(True)
        private_hint.setStyleSheet("color: #64748B; font-size: 11px;")
        private_card.card_layout.addWidget(private_hint)
        self.private_commit_ranking = ProcessRankingWidget()
        private_card.card_layout.addWidget(self.private_commit_ranking)
        layout.addWidget(private_card)
        layout.addStretch()
        return page

    def _apply_memory(self, data: dict[str, Any]):
        ram = data.get("ram") or {}
        ram_percent = ram.get("percent")
        self._set_label_if_changed(self.mem_usage_label, _format_percent(ram_percent))
        self._set_bar_if_changed(self.mem_progress, ram_percent)
        self._set_label_if_changed(
            self.mem_details_label,
            (
                f"已使用 {_format_bytes(ram.get('used'))} / "
                f"总计 {_format_bytes(ram.get('total'))} · "
                f"可用 {_format_bytes(ram.get('available'))}"
            ),
        )

        commit = data.get("commit") or {}
        commit_percent = commit.get("percent")
        self._set_bar_if_changed(
            self.commit_progress,
            commit_percent,
            _format_percent(commit_percent),
        )
        if commit.get("used") is None or commit.get("limit") is None:
            commit_text = "系统提交内存数据不可用"
        else:
            commit_text = (
                f"已提交 {_format_bytes(commit.get('used'))} / "
                f"上限 {_format_bytes(commit.get('limit'))}"
            )
        self._set_label_if_changed(self.commit_details_label, commit_text)

        pagefile = data.get("pagefile") or {}
        pagefile_percent = pagefile.get("percent")
        self._set_bar_if_changed(
            self.pagefile_progress,
            pagefile_percent,
            _format_percent(pagefile_percent),
        )
        if pagefile.get("status") == "ok":
            pagefile_text = (
                f"已使用 {_format_bytes(pagefile.get('used'))} / "
                f"总计 {_format_bytes(pagefile.get('total'))} · "
                f"可用 {_format_bytes(pagefile.get('free'))}"
            )
            if pagefile.get("source") == "windows-ntapi":
                pagefile_text += " · Windows 原生数据源"
            elif pagefile.get("source") == "windows-cim":
                pagefile_text += " · Windows CIM 备用数据源"
        else:
            pagefile_text = str(pagefile.get("message") or "页面文件数据不可用")
        self._set_label_if_changed(self.pagefile_details_label, pagefile_text)

        self.working_set_ranking.set_entries(
            data.get("top_working_set"),
            denominator=ram.get("total"),
        )
        self.private_commit_ranking.set_entries(
            data.get("top_private_commit"),
            denominator=commit.get("limit"),
        )

    # GPU
    def _create_gpu_page(self):
        page, _, self.gpu_layout = self._scroll_page()
        self.gpu_cards: dict[str, dict[str, Any]] = {}
        self._gpu_signature = None
        self.gpu_empty_label = QLabel("等待 GPU 数据…")
        self.gpu_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.gpu_empty_label.setStyleSheet(
            "color: #64748B; font-size: 14px; padding: 30px;"
        )
        self.gpu_layout.addWidget(self.gpu_empty_label)
        self.gpu_layout.addStretch()
        return page

    @staticmethod
    def _gpu_key(gpu: dict[str, Any], index: int) -> str:
        return str(gpu.get("uuid") or f"{gpu.get('index', index)}:{gpu.get('name', '')}")

    def _rebuild_gpu_cards(self, gpus: list[dict[str, Any]]):
        while self.gpu_layout.count():
            item = self.gpu_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.gpu_cards = {}

        if not gpus:
            self.gpu_empty_label = QLabel("没有检测到可显示的 GPU")
            self.gpu_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.gpu_empty_label.setStyleSheet(
                "color: #64748B; font-size: 14px; padding: 30px;"
            )
            self.gpu_layout.addWidget(self.gpu_empty_label)
            self.gpu_layout.addStretch()
            return

        for index, gpu in enumerate(gpus):
            key = self._gpu_key(gpu, index)
            card = MonitorCard(str(gpu.get("name") or f"GPU {index}"))
            header = QHBoxLayout()
            usage_label = QLabel("N/A")
            usage_label.setStyleSheet(
                "font-size: 38px; font-weight: bold; color: #7E22CE;"
            )
            temperature_label = QLabel("-- °C")
            temperature_label.setAlignment(Qt.AlignmentFlag.AlignRight)
            temperature_label.setStyleSheet(
                "color: #C2410C; font-size: 16px; font-weight: bold;"
            )
            header.addWidget(usage_label)
            header.addStretch()
            header.addWidget(temperature_label)
            card.card_layout.addLayout(header)

            usage_bar = QProgressBar()
            usage_bar.setRange(0, 100)
            usage_bar.setTextVisible(False)
            usage_bar.setFixedHeight(9)
            usage_bar.setStyleSheet(
                """
                QProgressBar { border: none; background: #F3E8FF; border-radius: 4px; }
                QProgressBar::chunk { background: #A855F7; border-radius: 4px; }
                """
            )
            card.card_layout.addWidget(usage_bar)

            memory_label = QLabel("显存: N/A")
            memory_label.setStyleSheet("color: #334155; font-size: 13px;")
            card.card_layout.addWidget(memory_label)
            memory_bar = QProgressBar()
            memory_bar.setRange(0, 100)
            memory_bar.setTextVisible(False)
            memory_bar.setFixedHeight(7)
            memory_bar.setStyleSheet(
                """
                QProgressBar { border: none; background: #E2E8F0; border-radius: 3px; }
                QProgressBar::chunk { background: #8B5CF6; border-radius: 3px; }
                """
            )
            card.card_layout.addWidget(memory_bar)

            source_label = QLabel("")
            source_label.setWordWrap(True)
            source_label.setStyleSheet("color: #64748B; font-size: 11px;")
            card.card_layout.addWidget(source_label)
            self.gpu_layout.addWidget(card)
            self.gpu_cards[key] = {
                "card": card,
                "usage_label": usage_label,
                "usage_bar": usage_bar,
                "temperature_label": temperature_label,
                "memory_label": memory_label,
                "memory_bar": memory_bar,
                "source_label": source_label,
            }
        self.gpu_layout.addStretch()

    def _apply_gpu(self, data: dict[str, Any]):
        gpus = list(data.get("gpus") or [])
        signature = tuple(
            (self._gpu_key(gpu, index), gpu.get("name"))
            for index, gpu in enumerate(gpus)
        )
        if signature != self._gpu_signature:
            self._gpu_signature = signature
            self._rebuild_gpu_cards(gpus)

        for index, gpu in enumerate(gpus):
            refs = self.gpu_cards.get(self._gpu_key(gpu, index))
            if not refs:
                continue
            utilization = gpu.get("utilization_percent")
            temperature = gpu.get("temperature_c")
            total_mib = gpu.get("memory_total_mib")
            used_mib = gpu.get("memory_used_mib")
            memory_percent = gpu.get("memory_percent")

            self._set_label_if_changed(
                refs["usage_label"],
                _format_percent(utilization),
            )
            self._set_bar_if_changed(refs["usage_bar"], utilization)
            self._set_label_if_changed(
                refs["temperature_label"],
                "-- °C" if temperature is None else f"{float(temperature):.0f} °C",
            )
            if total_mib is None or used_mib is None:
                memory_text = "显存: N/A"
            else:
                memory_text = (
                    f"显存: {float(used_mib):.0f} / "
                    f"{float(total_mib):.0f} MiB"
                )
            self._set_label_if_changed(refs["memory_label"], memory_text)
            self._set_bar_if_changed(refs["memory_bar"], memory_percent)

            source = str(gpu.get("source") or "unknown")
            driver = str(gpu.get("driver_version") or "").strip()
            source_text = (
                "nvidia-smi 实时指标"
                if source == "nvidia-smi"
                else "WMI 基础信息；此设备暂无实时利用率、温度和显存指标"
            )
            if driver:
                source_text += f" · 驱动 {driver}"
            self._set_label_if_changed(refs["source_label"], source_text)

    # Disk
    def _create_disk_page(self):
        page, _, self.disk_layout = self._scroll_page()
        self.disk_cards: dict[str, dict[str, Any]] = {}
        self._disk_signature = None
        self.disk_layout.addStretch()
        return page

    def _rebuild_disk_cards(self, disks: list[dict[str, Any]]):
        while self.disk_layout.count():
            item = self.disk_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.disk_cards = {}

        if not disks:
            empty = QLabel("没有可访问的磁盘分区")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("color: #64748B; padding: 30px;")
            self.disk_layout.addWidget(empty)
            self.disk_layout.addStretch()
            return

        for disk in disks:
            mountpoint = str(disk.get("mountpoint") or "")
            device = str(disk.get("device") or mountpoint)
            card = MonitorCard(f"💽 {device}")
            type_label = QLabel("")
            type_label.setStyleSheet("color: #64748B; font-size: 11px;")
            card.card_layout.addWidget(type_label)
            info_label = QLabel("")
            info_label.setStyleSheet("color: #334155; font-size: 13px;")
            card.card_layout.addWidget(info_label)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setTextVisible(True)
            bar.setFixedHeight(20)
            bar.setStyleSheet(
                """
                QProgressBar {
                    border: none; background: #E2E8F0; border-radius: 4px;
                    text-align: center;
                }
                QProgressBar::chunk { background: #3B82F6; border-radius: 4px; }
                """
            )
            card.card_layout.addWidget(bar)
            self.disk_layout.addWidget(card)
            self.disk_cards[mountpoint] = {
                "type_label": type_label,
                "info_label": info_label,
                "bar": bar,
            }
        self.disk_layout.addStretch()

    def _apply_disk(self, data: dict[str, Any]):
        disks = list(data.get("disks") or [])
        signature = tuple(
            (
                disk.get("mountpoint"),
                disk.get("device"),
                disk.get("fstype"),
            )
            for disk in disks
        )
        if signature != self._disk_signature:
            self._disk_signature = signature
            self._rebuild_disk_cards(disks)

        for disk in disks:
            refs = self.disk_cards.get(str(disk.get("mountpoint") or ""))
            if not refs:
                continue
            self._set_label_if_changed(
                refs["type_label"],
                (
                    f"挂载点 {disk.get('mountpoint') or 'N/A'} · "
                    f"文件系统 {disk.get('fstype') or '未知'}"
                ),
            )
            self._set_label_if_changed(
                refs["info_label"],
                (
                    f"已使用 {_format_bytes(disk.get('used'))} / "
                    f"总计 {_format_bytes(disk.get('total'))} · "
                    f"剩余 {_format_bytes(disk.get('free'))}"
                ),
            )
            percent = disk.get("percent")
            self._set_bar_if_changed(
                refs["bar"],
                percent,
                _format_percent(percent),
            )

    # Network
    def _create_network_page(self):
        page, _, layout = self._scroll_page()
        card = MonitorCard("网络流量")

        up_layout = QHBoxLayout()
        up_icon = QLabel("↑")
        up_icon.setStyleSheet(
            "color: #C2410C; font-size: 20px; font-weight: bold;"
        )
        up_layout.addWidget(up_icon)
        up_layout.addWidget(QLabel("上传"))
        up_layout.addStretch()
        self.net_upload_label = QLabel("采样中…")
        self.net_upload_label.setStyleSheet(
            "font-size: 18px; font-weight: bold; color: #C2410C;"
        )
        up_layout.addWidget(self.net_upload_label)
        card.card_layout.addLayout(up_layout)

        down_layout = QHBoxLayout()
        down_icon = QLabel("↓")
        down_icon.setStyleSheet(
            "color: #15803D; font-size: 20px; font-weight: bold;"
        )
        down_layout.addWidget(down_icon)
        down_layout.addWidget(QLabel("下载"))
        down_layout.addStretch()
        self.net_download_label = QLabel("采样中…")
        self.net_download_label.setStyleSheet(
            "font-size: 18px; font-weight: bold; color: #15803D;"
        )
        down_layout.addWidget(self.net_download_label)
        card.card_layout.addLayout(down_layout)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet("background: #E2E8F0;")
        card.card_layout.addWidget(divider)

        self.net_total_label = QLabel("自系统启动累计: 等待采样…")
        self.net_total_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.net_total_label.setStyleSheet("color: #64748B; font-size: 13px;")
        card.card_layout.addWidget(self.net_total_label)
        self.net_interfaces_label = QLabel("活动接口: 读取中…")
        self.net_interfaces_label.setWordWrap(True)
        self.net_interfaces_label.setStyleSheet("color: #64748B; font-size: 12px;")
        card.card_layout.addWidget(self.net_interfaces_label)

        layout.addWidget(card)
        layout.addStretch()
        return page

    def _apply_network(self, data: dict[str, Any]):
        upload = data.get("upload_bytes_per_sec")
        download = data.get("download_bytes_per_sec")
        self._set_label_if_changed(
            self.net_upload_label,
            "采样中…" if upload is None else _format_bytes(upload, per_second=True),
        )
        self._set_label_if_changed(
            self.net_download_label,
            "采样中…"
            if download is None
            else _format_bytes(download, per_second=True),
        )
        self._set_label_if_changed(
            self.net_total_label,
            (
                f"自系统启动累计: 发送 {_format_bytes(data.get('total_sent'))} · "
                f"接收 {_format_bytes(data.get('total_received'))}"
            ),
        )
        active_interfaces = []
        for item in data.get("interfaces") or []:
            if not item.get("is_up"):
                continue
            speed = int(item.get("speed_mbps") or 0)
            speed_text = f" ({speed} Mbps)" if speed > 0 else ""
            active_interfaces.append(f"{item.get('name')}{speed_text}")
        self._set_label_if_changed(
            self.net_interfaces_label,
            (
                "活动接口: " + "、".join(active_interfaces)
                if active_interfaces
                else "活动接口: 未检测到已连接接口"
            ),
        )
