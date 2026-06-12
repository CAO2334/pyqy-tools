import ctypes
import os
import platform

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
)

class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def get_feature():
    return {
        "name": "窗口置顶工具",
        "widget": FeatureWindowTopmostWidget,
        "category": "系统管理",
        "icon": "",
    }


class FeatureWindowTopmostWidget(QWidget):
    feature_name = "窗口置顶工具"

    def __init__(self):
        super().__init__()
        self._is_windows = platform.system().lower().startswith("win")
        self._pick_mode = False
        self._last_left_down = False
        self._last_highlighted_hwnd = 0
        self._selected_hwnd = 0
        self._hwnd_cache = []
        self._managed_windows = set()
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._poll_pick_click)
        self._managed_timer = QTimer(self)
        self._managed_timer.setInterval(2000)
        self._managed_timer.timeout.connect(self._prune_managed_windows)
        self._managed_timer.start()
        self._setup_ui()
        self._refresh_windows()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._stop_pick_mode()

    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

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
        desc = QLabel("用小图标拾取任意窗口信息，并可一键设置为始终置顶。")
        desc.setStyleSheet("font-size: 13px; color: #666;")
        header_layout.addWidget(title)
        header_layout.addWidget(desc)
        root.addWidget(header)

        card = QFrame()
        card.setStyleSheet(
            """
            QFrame { background-color: white; border: 1px solid #EAEAEA; border-radius: 10px; }
            QLabel { font-weight: bold; border: none; color: #444; }
            QListWidget { border: 1px solid #ddd; border-radius: 6px; background-color: #fafafa; padding: 4px; }
            QListWidget:focus { border: 1px solid #2196F3; background-color: #fff; }
            """
        )
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(10)

        row_pick = QHBoxLayout()
        row_pick.addWidget(QLabel("窗口拾取:"))
        self.pick_btn = QPushButton("🎯")
        self.pick_btn.setToolTip("点击后，在目标窗口上单击左键进行拾取")
        self.pick_btn.setFixedSize(34, 34)
        self.pick_btn.clicked.connect(self._toggle_pick_mode)
        row_pick.addWidget(self.pick_btn)
        self.refresh_btn = QPushButton("刷新窗口列表")
        self.refresh_btn.clicked.connect(self._refresh_windows)
        row_pick.addWidget(self.refresh_btn)
        row_pick.addStretch()
        card_layout.addLayout(row_pick)

        row_windows = QHBoxLayout()
        row_windows.addWidget(QLabel("已管理置顶窗口:"))
        card_layout.addLayout(row_windows)
        self.managed_list = QListWidget()
        self.managed_list.setMinimumHeight(90)
        self.managed_list.itemClicked.connect(self._on_managed_item_clicked)
        card_layout.addWidget(self.managed_list)

        info_frame = QFrame()
        info_frame.setStyleSheet("QFrame { background-color: #fafafa; border: 1px solid #eee; border-radius: 8px; }")
        info_layout = QVBoxLayout(info_frame)
        info_layout.setContentsMargins(10, 10, 10, 10)
        info_layout.setSpacing(4)
        self.title_label = QLabel("标题: -")
        self.hwnd_label = QLabel("句柄: -")
        self.class_label = QLabel("类名: -")
        self.pid_label = QLabel("进程: -")
        self.rect_label = QLabel("坐标: -")
        for lb in (self.title_label, self.hwnd_label, self.class_label, self.pid_label, self.rect_label):
            lb.setStyleSheet("font-weight: normal; color: #444;")
            info_layout.addWidget(lb)
        card_layout.addWidget(info_frame)

        row_actions = QHBoxLayout()
        self.top_btn = QPushButton("置于顶层")
        self.top_btn.clicked.connect(self._set_topmost)
        row_actions.addWidget(self.top_btn)
        self.untop_btn = QPushButton("取消顶层")
        self.untop_btn.clicked.connect(self._unset_topmost)
        row_actions.addWidget(self.untop_btn)
        self.clear_all_btn = QPushButton("全部取消")
        self.clear_all_btn.clicked.connect(self._unset_all_topmost)
        row_actions.addWidget(self.clear_all_btn)
        row_actions.addStretch()
        card_layout.addLayout(row_actions)
        root.addWidget(card)

        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #777; margin-left: 4px;")
        root.addWidget(self.status_label)

        if not self._is_windows:
            self.pick_btn.setEnabled(False)
            self.refresh_btn.setEnabled(False)
            self.managed_list.setEnabled(False)
            self.top_btn.setEnabled(False)
            self.untop_btn.setEnabled(False)
            self.clear_all_btn.setEnabled(False)
            self._set_status("仅支持 Windows。")

    def _set_status(self, text):
        self.status_label.setText(text)

    def _toggle_pick_mode(self):
        if not self._is_windows:
            return
        if self._pick_mode:
            self._stop_pick_mode()
            return
        self._pick_mode = True
        self._last_left_down = False
        self.pick_btn.setText("❌")
        self._set_status("拾取模式: 请在目标窗口上点击左键。")
        self._timer.start()

    def _stop_pick_mode(self):
        self._pick_mode = False
        self.pick_btn.setText("🎯")
        if self._timer.isActive():
            self._timer.stop()
        self._clear_pick_highlight()

    def _poll_pick_click(self):
        if not self._pick_mode or not self._is_windows:
            return
        current_hwnd = self._window_from_cursor()
        if current_hwnd:
            root_hwnd = self._user32().GetAncestor(current_hwnd, 2)  # GA_ROOT
            current_hwnd = int(root_hwnd or current_hwnd)
        self._update_pick_highlight(current_hwnd)

        left_down = bool(self._user32().GetAsyncKeyState(0x01) & 0x8000)
        if left_down and not self._last_left_down:
            hwnd = int(current_hwnd or 0)
            if hwnd:
                self._select_hwnd(hwnd, source="拾取")
            else:
                self._set_status("拾取失败: 未找到窗口。")
            self._stop_pick_mode()
        self._last_left_down = left_down

    @staticmethod
    def _gdi32():
        return ctypes.windll.gdi32

    def _update_pick_highlight(self, current_hwnd):
        current_hwnd = int(current_hwnd or 0)
        last_hwnd = int(self._last_highlighted_hwnd or 0)
        if current_hwnd == last_hwnd:
            return
        if last_hwnd:
            self._clear_highlight_border(last_hwnd)
        if current_hwnd:
            self._draw_highlight_border(current_hwnd)
        self._last_highlighted_hwnd = current_hwnd

    def _clear_pick_highlight(self):
        hwnd = int(self._last_highlighted_hwnd or 0)
        if hwnd:
            self._clear_highlight_border(hwnd)
        self._last_highlighted_hwnd = 0

    def _draw_highlight_border(self, hwnd):
        user32 = self._user32()
        gdi32 = self._gdi32()
        rect = self._get_window_rect(hwnd)
        width = max(1, int(rect[2] - rect[0]))
        height = max(1, int(rect[3] - rect[1]))
        if width <= 1 or height <= 1:
            return

        hdc = user32.GetWindowDC(hwnd)
        if not hdc:
            return

        # 红色高亮边框（BGR: 0x0000FF），空画刷保证只描边不填充
        pen = gdi32.CreatePen(0, 3, 0x0000FF)
        null_brush = gdi32.GetStockObject(5)  # NULL_BRUSH
        old_pen = gdi32.SelectObject(hdc, pen)
        old_brush = gdi32.SelectObject(hdc, null_brush)
        try:
            gdi32.Rectangle(hdc, 0, 0, width, height)
        finally:
            gdi32.SelectObject(hdc, old_pen)
            gdi32.SelectObject(hdc, old_brush)
            gdi32.DeleteObject(pen)
            user32.ReleaseDC(hwnd, hdc)

    def _clear_highlight_border(self, hwnd):
        user32 = self._user32()
        RDW_INVALIDATE = 0x0001
        RDW_UPDATENOW = 0x0100
        RDW_ERASE = 0x0004
        RDW_FRAME = 0x0400
        user32.RedrawWindow(
            hwnd,
            0,
            0,
            RDW_INVALIDATE | RDW_UPDATENOW | RDW_ERASE | RDW_FRAME,
        )

    def _refresh_windows(self):
        if not self._is_windows:
            return
        hwnd_items = self._enum_visible_windows()
        self._hwnd_cache = hwnd_items
        if hwnd_items and not any(int(self._selected_hwnd) == int(x[0]) for x in hwnd_items):
            self._select_hwnd(hwnd_items[0][0], source="列表")
            self._set_status(f"已加载 {len(hwnd_items)} 个窗口。")
        elif not hwnd_items:
            self._selected_hwnd = 0
            self._set_info_labels(None)
            self._set_status("未发现可见窗口。")

    def _on_managed_item_clicked(self, item):
        if item is None:
            return
        hwnd = item.data(Qt.ItemDataRole.UserRole)
        if hwnd:
            self._select_hwnd(int(hwnd), source="管理列表")

    def _select_hwnd(self, hwnd, source=""):
        if not hwnd:
            return
        self._selected_hwnd = int(hwnd)
        info = self._get_window_info(self._selected_hwnd)
        self._set_info_labels(info)
        source_text = f"{source} " if source else ""
        self._set_status(f"{source_text}已选窗口: {self._selected_hwnd}")

    def _set_info_labels(self, info):
        if not info:
            self.title_label.setText("标题: -")
            self.hwnd_label.setText("句柄: -")
            self.class_label.setText("类名: -")
            self.pid_label.setText("进程: -")
            self.rect_label.setText("坐标: -")
            return
        self.title_label.setText(f"标题: {info.get('title', '') or '(无标题)'}")
        self.hwnd_label.setText(f"句柄: {info.get('hwnd', 0)}")
        self.class_label.setText(f"类名: {info.get('class_name', '')}")
        self.pid_label.setText(f"进程: pid={info.get('pid', 0)}  name={info.get('process_name', '')}")
        rect = info.get("rect", (0, 0, 0, 0))
        self.rect_label.setText(f"坐标: ({rect[0]}, {rect[1]}) - ({rect[2]}, {rect[3]})")

    def _set_topmost(self):
        if self._set_window_topmost(True):
            hwnd = int(self._selected_hwnd or 0)
            if hwnd > 0:
                self._managed_windows.add(hwnd)
                self._refresh_managed_list(select_hwnd=hwnd)

    def _unset_topmost(self):
        hwnd = int(self._selected_hwnd or 0)
        if self._set_window_topmost(False):
            self._managed_windows.discard(hwnd)
            self._refresh_managed_list()

    def _unset_all_topmost(self):
        if not self._managed_windows:
            self._set_status("没有可取消置顶的窗口。")
            return
        fail_count = 0
        failed_hwnds = set()
        for hwnd in list(self._managed_windows):
            if not self._unset_one_topmost_silent(hwnd):
                fail_count += 1
                failed_hwnds.add(int(hwnd))
        self._managed_windows = failed_hwnds
        self._refresh_managed_list()
        if fail_count > 0:
            self._set_status(f"全部取消完成，{fail_count} 个窗口取消失败（可能已关闭）。")
        else:
            self._set_status("已全部取消置顶。")

    def _set_window_topmost(self, topmost: bool):
        if not self._is_windows:
            return False
        hwnd = int(self._selected_hwnd or 0)
        if hwnd <= 0:
            QMessageBox.warning(self, "提示", "请先选择或拾取目标窗口。")
            return False
        user32 = self._user32()
        HWND_TOPMOST = -1
        HWND_NOTOPMOST = -2
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        ok = user32.SetWindowPos(
            hwnd,
            HWND_TOPMOST if topmost else HWND_NOTOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
        if ok:
            self._set_status("已设置置顶。" if topmost else "已取消置顶。")
            return True
        else:
            self._set_status("操作失败：窗口可能已关闭或权限不足。")
            return False

    def _unset_one_topmost_silent(self, hwnd):
        if not self._is_windows:
            return False
        hwnd = int(hwnd or 0)
        if hwnd <= 0:
            return False
        user32 = self._user32()
        HWND_NOTOPMOST = -2
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        ok = user32.SetWindowPos(
            hwnd,
            HWND_NOTOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
        return bool(ok)

    def _refresh_managed_list(self, select_hwnd=0):
        self.managed_list.setUpdatesEnabled(False)
        self.managed_list.clear()
        sorted_hwnds = sorted(int(h) for h in self._managed_windows if int(h) > 0)
        for hwnd in sorted_hwnds:
            title = self._get_window_title(hwnd) or "(无标题)"
            item = QListWidgetItem(f"[{hwnd}] {title}")
            item.setData(Qt.ItemDataRole.UserRole, hwnd)
            self.managed_list.addItem(item)
            if int(select_hwnd or 0) == hwnd:
                self.managed_list.setCurrentItem(item)
        self.managed_list.setUpdatesEnabled(True)

    def _prune_managed_windows(self):
        if not self._is_windows or not self._managed_windows:
            return
        removed = False
        user32 = self._user32()
        for hwnd in list(self._managed_windows):
            if not user32.IsWindow(int(hwnd)):
                self._managed_windows.discard(int(hwnd))
                removed = True
        if removed:
            self._refresh_managed_list()

    @staticmethod
    def _user32():
        return ctypes.windll.user32

    def _window_from_cursor(self):
        pt = _POINT()
        if not self._user32().GetCursorPos(ctypes.byref(pt)):
            return 0
        return int(self._user32().WindowFromPoint(pt))

    def _enum_visible_windows(self):
        user32 = self._user32()
        items = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_proc(hwnd, lparam):
            hwnd_int = int(hwnd)
            if not user32.IsWindowVisible(hwnd_int):
                return True
            title = self._get_window_title(hwnd_int)
            if not title:
                return True
            items.append((hwnd_int, title))
            return True

        user32.EnumWindows(enum_proc, 0)
        return items

    def _get_window_info(self, hwnd):
        title = self._get_window_title(hwnd)
        class_name = self._get_class_name(hwnd)
        pid = ctypes.c_ulong(0)
        self._user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rect = self._get_window_rect(hwnd)
        process_name = self._get_process_name(pid.value)
        return {
            "hwnd": int(hwnd),
            "title": title,
            "class_name": class_name,
            "pid": int(pid.value),
            "process_name": process_name,
            "rect": rect,
        }

    def _get_window_title(self, hwnd):
        user32 = self._user32()
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()

    def _get_class_name(self, hwnd):
        buf = ctypes.create_unicode_buffer(256)
        self._user32().GetClassNameW(hwnd, buf, 256)
        return buf.value.strip()

    def _get_window_rect(self, hwnd):
        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        rc = RECT()
        ok = self._user32().GetWindowRect(hwnd, ctypes.byref(rc))
        if not ok:
            return (0, 0, 0, 0)
        return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))

    @staticmethod
    def _get_process_name(pid):
        if not pid:
            return ""
        try:
            import psutil

            return psutil.Process(pid).name()
        except Exception:
            return os.path.basename(str(pid))
