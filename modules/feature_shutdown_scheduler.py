import datetime
import platform
import subprocess
import ctypes

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QCursor
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QComboBox,
    QSpinBox,
    QCheckBox,
    QMessageBox,
)


ACTION_SHUTDOWN = "shutdown"
ACTION_REBOOT = "reboot"
ACTION_LOGOFF = "logoff"
ACTION_LOCK = "lock"


def get_feature():
    return {
        "name": "定时关机",
        "widget": FeatureShutdownSchedulerWidget,
        "category": "系统管理",
        "icon": "assets/icons/shutdown_scheduler.png",
        "pinned_tab": True,
    }


class CountdownOverlay(QWidget):
    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.card = QFrame()
        self.card.setStyleSheet(
            """
            QFrame {
                background-color: rgba(33, 33, 33, 225);
                border: 1px solid rgba(255, 255, 255, 45);
                border-radius: 10px;
            }
            QLabel {
                color: #ffffff;
                border: none;
                background: transparent;
            }
            """
        )
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(12, 10, 12, 10)
        card_layout.setSpacing(4)
        self.title_label = QLabel("计划倒计时")
        self.title_label.setStyleSheet("font-size: 13px; font-weight: bold;")
        self.detail_label = QLabel("--:--:--")
        self.detail_label.setStyleSheet("font-size: 18px; font-weight: bold; color: #81D4FA;")
        card_layout.addWidget(self.title_label)
        card_layout.addWidget(self.detail_label)
        root.addWidget(self.card)
        self.resize(250, 84)

    def update_content(self, title, detail):
        self.title_label.setText(title)
        self.detail_label.setText(detail)
        self._move_bottom_right()
        if not self.isVisible():
            self.show()

    def hide_overlay(self):
        self.hide()

    def _move_bottom_right(self):
        screen = QGuiApplication.screenAt(QCursor.pos())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.right() - self.width() - 16
        y = geo.bottom() - self.height() - 16
        self.move(max(0, x), max(0, y))


class FinalConfirmWindow(QWidget):
    cancel_requested = pyqtSignal()

    def __init__(self):
        super().__init__(None)
        self._target_dt = None
        self._action_name = ""
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._on_tick)

        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        card = QFrame()
        card.setStyleSheet(
            """
            QFrame {
                background-color: rgba(255, 250, 240, 245);
                border: 1px solid #F57C00;
                border-radius: 10px;
            }
            QLabel {
                border: none;
                color: #333;
            }
            QPushButton {
                background-color: #E53935;
                color: white;
                border: none;
                border-radius: 6px;
                padding: 8px 12px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #C62828;
            }
            """
        )
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(12, 10, 12, 10)
        card_layout.setSpacing(8)

        self.title_label = QLabel("即将执行计划任务")
        self.title_label.setStyleSheet("font-size: 13px; font-weight: bold;")
        self.detail_label = QLabel("--")
        self.detail_label.setStyleSheet("font-size: 16px; font-weight: bold; color: #E65100;")

        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.cancel_requested.emit)

        card_layout.addWidget(self.title_label)
        card_layout.addWidget(self.detail_label)
        card_layout.addWidget(self.cancel_btn)
        root.addWidget(card)

        self.resize(260, 130)

    def open_for(self, action_name, target_dt):
        self._action_name = str(action_name or "")
        self._target_dt = target_dt
        self._on_tick()
        self._move_top_right()
        first_show = not self.isVisible()
        self.show()
        if first_show:
            self.raise_()
            self.activateWindow()
        if not self._tick.isActive():
            self._tick.start()

    def close_window(self):
        self._tick.stop()
        self.hide()

    def _on_tick(self):
        if not self._target_dt:
            self.detail_label.setText("--")
            return
        remaining = int((self._target_dt - datetime.datetime.now()).total_seconds())
        if remaining < 0:
            remaining = 0
        self.detail_label.setText(f"将在 {remaining} 秒后{self._action_name}")

    def _move_top_right(self):
        screen = QGuiApplication.screenAt(QCursor.pos())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.right() - self.width() - 16
        y = geo.top() + 16
        self.move(max(0, x), max(0, y))


class FeatureShutdownSchedulerWidget(QWidget):
    feature_name = "定时关机"
    tab_pin_changed = pyqtSignal(bool)

    def __init__(self, main_window=None):
        super().__init__()
        self._is_windows = platform.system().lower().startswith("win")
        self._is_tab_pinned = True
        self._target_dt = None
        self._pending_action = ""
        self._local_scheduled = False
        self._overlay = CountdownOverlay()
        self._final_confirm = None
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._update_countdown_text)
        self._setup_ui()
        self.tab_pin_changed.emit(True)

    def is_tab_pinned(self):
        return self._is_tab_pinned

    def hideEvent(self, event):
        super().hideEvent(event)
        if not self.overlay_chk.isChecked():
            self._overlay.hide_overlay()

    def cleanup(self):
        self._tick_timer.stop()
        self._overlay.hide_overlay()
        if self._final_confirm:
            self._final_confirm.close_window()

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(24, 24, 24, 24)
        main_layout.setSpacing(16)

        header = QFrame()
        header.setStyleSheet(
            """
            QFrame { background-color: white; border: 1px solid #EAEAEA; border-radius: 10px; }
            QLabel { border: none; }
            """
        )
        header_layout = QVBoxLayout(header)
        title = QLabel(self.feature_name)
        title.setStyleSheet("font-size: 20px; font-weight: bold; color: #333;")
        desc = QLabel("统一调度关机/重启/注销/锁屏，支持即时锁屏与右下角实时倒计时。")
        desc.setStyleSheet("font-size: 13px; color: #666;")
        header_layout.addWidget(title)
        header_layout.addWidget(desc)
        main_layout.addWidget(header)

        config = QFrame()
        config.setStyleSheet(
            """
            QFrame { background-color: white; border: 1px solid #EAEAEA; border-radius: 10px; }
            QLabel { font-weight: bold; border: none; color: #444; }
            QComboBox, QSpinBox { border: 1px solid #ddd; border-radius: 6px; background-color: #fafafa; padding: 6px 8px; }
            QComboBox:focus, QSpinBox:focus { border: 1px solid #2196F3; background-color: #fff; }
            """
        )
        c_layout = QVBoxLayout(config)
        c_layout.setContentsMargins(16, 16, 16, 16)
        c_layout.setSpacing(10)

        row_pin = QHBoxLayout()
        self.pin_chk = QCheckBox("固定当前页签（取消后才可关闭）")
        self.pin_chk.setChecked(True)
        self.pin_chk.toggled.connect(self._on_pin_toggled)
        row_pin.addWidget(self.pin_chk)
        row_pin.addStretch()
        c_layout.addLayout(row_pin)

        row_action = QHBoxLayout()
        row_action.addWidget(QLabel("目标动作:"))
        self.action_combo = QComboBox()
        self.action_combo.addItem("关机", ACTION_SHUTDOWN)
        self.action_combo.addItem("重启", ACTION_REBOOT)
        self.action_combo.addItem("注销", ACTION_LOGOFF)
        self.action_combo.addItem("锁屏", ACTION_LOCK)
        row_action.addWidget(self.action_combo)
        self.instant_lock_btn = QPushButton("即刻锁屏")
        self.instant_lock_btn.clicked.connect(self._lock_now)
        row_action.addWidget(self.instant_lock_btn)
        row_action.addStretch()
        c_layout.addLayout(row_action)

        row_mode = QHBoxLayout()
        row_mode.addWidget(QLabel("计划模式:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("倒计时（分钟）", "countdown")
        self.mode_combo.addItem("指定时间（今天/明天）", "clock")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        row_mode.addWidget(self.mode_combo)
        row_mode.addStretch()
        c_layout.addLayout(row_mode)

        row_countdown = QHBoxLayout()
        row_countdown.addWidget(QLabel("倒计时分钟:"))
        self.minutes_spin = QSpinBox()
        self.minutes_spin.setRange(1, 24 * 60)
        self.minutes_spin.setValue(30)
        row_countdown.addWidget(self.minutes_spin)
        row_countdown.addStretch()
        self.row_countdown_container = QWidget()
        self.row_countdown_container.setLayout(row_countdown)
        c_layout.addWidget(self.row_countdown_container)

        row_clock = QHBoxLayout()
        row_clock.addWidget(QLabel("目标时间:"))
        self.hour_spin = QSpinBox()
        self.hour_spin.setRange(0, 23)
        self.hour_spin.setValue(23)
        self.minute_spin = QSpinBox()
        self.minute_spin.setRange(0, 59)
        self.minute_spin.setValue(0)
        row_clock.addWidget(self.hour_spin)
        row_clock.addWidget(QLabel(":"))
        row_clock.addWidget(self.minute_spin)
        row_clock.addStretch()
        self.row_clock_container = QWidget()
        self.row_clock_container.setLayout(row_clock)
        c_layout.addWidget(self.row_clock_container)

        row_overlay = QHBoxLayout()
        self.overlay_chk = QCheckBox("右下角悬浮显示倒计时")
        self.overlay_chk.setChecked(True)
        self.overlay_chk.toggled.connect(self._on_overlay_toggled)
        row_overlay.addWidget(self.overlay_chk)
        row_overlay.addStretch()
        c_layout.addLayout(row_overlay)

        row_btns = QHBoxLayout()
        self.schedule_btn = QPushButton("设置计划")
        self.schedule_btn.clicked.connect(self._schedule_action)
        row_btns.addWidget(self.schedule_btn)
        self.cancel_btn = QPushButton("取消计划")
        self.cancel_btn.clicked.connect(self._cancel_action)
        row_btns.addWidget(self.cancel_btn)
        row_btns.addStretch()
        c_layout.addLayout(row_btns)

        self.info_label = QLabel("未设置计划。")
        self.info_label.setStyleSheet("font-weight: normal; color: #424242; margin-top: 4px;")
        c_layout.addWidget(self.info_label)

        main_layout.addWidget(config)
        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #777; margin-left: 4px;")
        main_layout.addWidget(self.status_label)

        self._on_mode_changed(0)
        if not self._is_windows:
            self.schedule_btn.setEnabled(False)
            self.cancel_btn.setEnabled(False)
            self.instant_lock_btn.setEnabled(False)
            self.status_label.setText("仅支持 Windows 的电源控制命令。")

    def _set_status(self, text):
        self.status_label.setText(text)

    def _on_pin_toggled(self, checked):
        self._is_tab_pinned = bool(checked)
        self.tab_pin_changed.emit(self._is_tab_pinned)
        self._set_status("页签已固定。" if checked else "已取消固定，可关闭页签。")

    def _on_mode_changed(self, _idx):
        is_countdown = self.mode_combo.currentData() == "countdown"
        self.row_countdown_container.setVisible(is_countdown)
        self.row_clock_container.setVisible(not is_countdown)

    def _on_overlay_toggled(self, checked):
        if not checked:
            self._overlay.hide_overlay()
        elif self._target_dt is not None:
            self._update_countdown_text()

    def _compute_target_datetime(self):
        now = datetime.datetime.now()
        if self.mode_combo.currentData() == "countdown":
            return now + datetime.timedelta(minutes=int(self.minutes_spin.value()))
        target = now.replace(hour=self.hour_spin.value(), minute=self.minute_spin.value(), second=0, microsecond=0)
        if target <= now:
            target = target + datetime.timedelta(days=1)
        return target

    def _action_name(self, action):
        names = {
            ACTION_SHUTDOWN: "关机",
            ACTION_REBOOT: "重启",
            ACTION_LOGOFF: "注销",
            ACTION_LOCK: "锁屏",
        }
        return names.get(action, action)

    def _schedule_action(self):
        if not self._is_windows:
            return
        target = self._compute_target_datetime()
        seconds = int((target - datetime.datetime.now()).total_seconds())
        seconds = max(1, min(seconds, 315360000))
        action = self.action_combo.currentData()
        action_name = self._action_name(action)

        self._local_scheduled = action in (ACTION_LOGOFF, ACTION_LOCK)
        if action in (ACTION_SHUTDOWN, ACTION_REBOOT):
            cmd = ["/s", "/t", str(seconds)] if action == ACTION_SHUTDOWN else ["/r", "/t", str(seconds)]
            if not self._run_shutdown_command(cmd, f"无法设置定时{action_name}"):
                return
        else:
            # 注销与锁屏使用应用内计时器触发，避免依赖不稳定的系统参数组合
            pass

        self._pending_action = action
        self._target_dt = target
        self._tick_timer.start()
        self._update_countdown_text()
        extra = "（需保持程序运行）" if self._local_scheduled else ""
        self._set_status(f"{action_name}计划已设置{extra}。")

    def _cancel_action(self):
        if not self._is_windows:
            return
        if self._pending_action in (ACTION_SHUTDOWN, ACTION_REBOOT):
            self._run_shutdown_command(["/a"], "无法取消系统计划", silent_fail=True)
        self._clear_plan("已取消计划。")

    def _clear_plan(self, status_text):
        self._target_dt = None
        self._pending_action = ""
        self._local_scheduled = False
        self._tick_timer.stop()
        self.info_label.setText("未设置计划。")
        self._overlay.hide_overlay()
        if self._final_confirm:
            self._final_confirm.close_window()
        self._set_status(status_text)

    def _format_remaining(self, total_seconds):
        h = total_seconds // 3600
        m = (total_seconds % 3600) // 60
        s = total_seconds % 60
        return f"{h:02d}:{m:02d}:{s:02d}"

    def _update_countdown_text(self):
        if not self._target_dt or not self._pending_action:
            self.info_label.setText("未设置计划。")
            if self._final_confirm:
                self._final_confirm.close_window()
            return

        now = datetime.datetime.now()
        remaining = int((self._target_dt - now).total_seconds())
        action_name = self._action_name(self._pending_action)
        if remaining <= 0:
            if self._local_scheduled:
                self._execute_local_action(self._pending_action)
                return
            self.info_label.setText(f"{action_name}时间已到，系统应已进入执行流程。")
            self._tick_timer.stop()
            self._overlay.hide_overlay()
            if self._final_confirm:
                self._final_confirm.close_window()
            return

        remaining_text = self._format_remaining(remaining)
        suffix = "（需保持程序运行）" if self._local_scheduled else ""
        self.info_label.setText(
            f"计划{action_name}时间: {self._target_dt.strftime('%Y-%m-%d %H:%M:%S')}  |  剩余: {remaining_text} {suffix}"
        )
        if self.overlay_chk.isChecked():
            self._overlay.update_content(f"{action_name}倒计时", remaining_text)

        # 剩余 30 秒内弹出最终确认窗口，给用户最后一次取消机会
        if remaining <= 30:
            if self._final_confirm is None:
                self._final_confirm = FinalConfirmWindow()
                self._final_confirm.cancel_requested.connect(self._on_final_confirm_cancel)
            self._final_confirm.open_for(action_name, self._target_dt)
        elif self._final_confirm:
            self._final_confirm.close_window()

    def _on_final_confirm_cancel(self):
        self._cancel_action()
        if self._final_confirm:
            self._final_confirm.close_window()

    def _execute_local_action(self, action):
        if action == ACTION_LOGOFF:
            if self._run_shutdown_command(["/l"], "执行注销失败"):
                self._clear_plan("已触发注销。")
                return
            self._clear_plan("注销执行失败。")
            return
        if action == ACTION_LOCK:
            if self._lock_workstation():
                self._clear_plan("已执行锁屏。")
                return
            self._clear_plan("锁屏执行失败。")
            return
        self._clear_plan("计划执行完成。")

    def _lock_now(self):
        if not self._is_windows:
            return
        if self._lock_workstation():
            self._set_status("已即刻锁屏。")
        else:
            QMessageBox.warning(self, "执行失败", "无法执行锁屏。")
            self._set_status("即刻锁屏失败。")

    @staticmethod
    def _lock_workstation():
        try:
            return bool(ctypes.windll.user32.LockWorkStation())
        except Exception:
            return False

    def _run_shutdown_command(self, args, error_prefix, silent_fail=False):
        try:
            result = subprocess.run(
                ["shutdown"] + list(args),
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                return True
            if not silent_fail:
                err = (result.stderr or result.stdout or "").strip() or "未知错误"
                QMessageBox.warning(self, "执行失败", f"{error_prefix}：{err}")
            return False
        except Exception as e:
            if not silent_fail:
                QMessageBox.warning(self, "执行失败", f"{error_prefix}：{e}")
            return False
