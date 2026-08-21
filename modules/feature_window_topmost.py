from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QRect,
    QRegularExpression,
    QSortFilterProxyModel,
    QThread,
    QTimer,
    Qt,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QColor, QKeyEvent, QPaintEvent, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from modules.window_topmost_backend import (
    ManagedWindowIdentity,
    VK_ESCAPE,
    VK_LBUTTON,
    WindowSnapshot,
    WindowTopmostBackend,
    identity_matches,
)


def get_feature():
    return {
        "name": "窗口置顶工具",
        "widget": FeatureWindowTopmostWidget,
        "category": "系统管理",
        "icon": "assets/icons/window_topmost.png",
    }


class WindowTableModel(QAbstractTableModel):
    HEADERS = ("标题", "进程", "PID", "句柄", "置顶状态")
    SORT_ROLE = int(Qt.ItemDataRole.UserRole) + 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self._snapshots: list[WindowSnapshot] = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._snapshots)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
            and 0 <= section < len(self.HEADERS)
        ):
            return self.HEADERS[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._snapshots)):
            return None
        snapshot = self._snapshots[index.row()]
        column = index.column()
        values = (
            snapshot.title or "(无标题)",
            snapshot.process_name or "不可读取",
            snapshot.pid,
            f"0x{snapshot.hwnd:X}",
            "已置顶" if snapshot.is_topmost else "普通",
        )
        if role == Qt.ItemDataRole.DisplayRole:
            return values[column]
        if role == self.SORT_ROLE:
            if column == 2:
                return snapshot.pid
            if column == 3:
                return snapshot.hwnd
            if column == 4:
                return int(snapshot.is_topmost)
            return str(values[column]).casefold()
        if role == Qt.ItemDataRole.UserRole:
            return snapshot
        if role == Qt.ItemDataRole.ForegroundRole and snapshot.is_topmost:
            return QColor("#1565C0")
        return None

    def replace_snapshots(self, snapshots: list[WindowSnapshot]) -> None:
        self.beginResetModel()
        self._snapshots = list(snapshots)
        self.endResetModel()

    def snapshot_at(self, row: int) -> Optional[WindowSnapshot]:
        if 0 <= row < len(self._snapshots):
            return self._snapshots[row]
        return None

    def find_identity(
        self,
        identity_key: tuple[int, int, int, Optional[float], str],
    ) -> int:
        for row, snapshot in enumerate(self._snapshots):
            if snapshot.identity_key == identity_key:
                return row
        return -1

    @property
    def snapshots(self) -> tuple[WindowSnapshot, ...]:
        return tuple(self._snapshots)


class WindowRefreshWorker(QObject):
    completed = pyqtSignal(int, object, str)

    def __init__(self, backend: WindowTopmostBackend):
        super().__init__()
        self._backend = backend

    @pyqtSlot(int, bool, bool, object)
    def refresh(
        self,
        generation: int,
        include_tool_windows: bool,
        include_titleless: bool,
        excluded_hwnds,
    ) -> None:
        thread = QThread.currentThread()
        try:
            snapshots = self._backend.enumerate_windows(
                excluded_hwnds=excluded_hwnds,
                include_tool_windows=include_tool_windows,
                include_titleless=include_titleless,
                cancelled=thread.isInterruptionRequested,
            )
            self.completed.emit(generation, snapshots, "")
        except Exception as exc:
            self.completed.emit(generation, [], str(exc) or type(exc).__name__)


class PickHighlightOverlay(QWidget):
    BORDER_WIDTH = 3

    def __init__(self, parent=None):
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        super().__init__(parent, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)

    def show_rect(self, rect: tuple[int, int, int, int]) -> None:
        left, top, right, bottom = rect
        width = max(0, int(right - left))
        height = max(0, int(bottom - top))
        if width <= self.BORDER_WIDTH or height <= self.BORDER_WIDTH:
            self.hide()
            return
        geometry = QRect(int(left), int(top), width, height)
        if self.geometry() != geometry:
            self.setGeometry(geometry)
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        pen = QPen(QColor("#F44336"), self.BORDER_WIDTH)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        inset = self.BORDER_WIDTH // 2
        painter.drawRect(self.rect().adjusted(inset, inset, -inset - 1, -inset - 1))


class FeatureWindowTopmostWidget(QWidget):
    feature_name = "窗口置顶工具"
    request_refresh = pyqtSignal(int, bool, bool, object)

    def __init__(self, backend: Optional[WindowTopmostBackend] = None):
        super().__init__()
        self._backend = backend or WindowTopmostBackend()
        self._is_windows = bool(self._backend.is_supported)
        self._pick_mode = False
        self._last_left_down = False
        self._picked_snapshot: Optional[WindowSnapshot] = None
        self._selected_snapshot: Optional[WindowSnapshot] = None
        self._managed_windows: dict[int, ManagedWindowIdentity] = {}
        self._closed = False
        self._refresh_in_flight = False
        self._refresh_pending = False
        self._refresh_generation = 0
        self._last_applied_generation = 0

        self._pick_timer = QTimer(self)
        self._pick_timer.setInterval(40)
        self._pick_timer.timeout.connect(self._poll_pick_click)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(2000)
        self._refresh_timer.timeout.connect(self._request_refresh)

        self._overlay = PickHighlightOverlay(self)
        self._refresh_thread: Optional[QThread] = None
        self._refresh_worker: Optional[WindowRefreshWorker] = None
        self._setup_ui()
        self._setup_refresh_worker()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._cleanup)
        self._update_supported_state()

    def _setup_refresh_worker(self) -> None:
        if not self._is_windows:
            return
        thread = QThread(self)
        worker = WindowRefreshWorker(self._backend)
        worker.moveToThread(thread)
        self.request_refresh.connect(worker.refresh)
        worker.completed.connect(self._on_refresh_completed)
        thread.finished.connect(worker.deleteLater)
        self._refresh_thread = thread
        self._refresh_worker = worker
        thread.start()

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        header = QFrame(self)
        header.setStyleSheet(
            """
            QFrame { background-color: white; border: 1px solid #EAEAEA; border-radius: 10px; }
            QLabel { border: none; }
            """
        )
        header_layout = QVBoxLayout(header)
        title = QLabel(self.feature_name)
        title.setStyleSheet("font-size: 20px; font-weight: bold; color: #333;")
        desc = QLabel("查看桌面窗口的真实置顶状态，并可安全拾取、置顶或取消置顶。")
        desc.setStyleSheet("font-size: 13px; color: #666;")
        header_layout.addWidget(title)
        header_layout.addWidget(desc)
        root.addWidget(header)

        card = QFrame(self)
        card.setStyleSheet(
            """
            QFrame { background-color: white; border: 1px solid #EAEAEA; border-radius: 10px; }
            QLabel { font-weight: bold; border: none; color: #444; }
            QListWidget, QTableView {
                border: 1px solid #ddd; border-radius: 6px;
                background-color: #fafafa;
            }
            QListWidget:focus, QTableView:focus {
                border: 1px solid #2196F3; background-color: #fff;
            }
            """
        )
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 16, 16, 16)
        card_layout.setSpacing(10)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("窗口拾取:"))
        self.pick_btn = QPushButton("🎯")
        self.pick_btn.setToolTip("点击后，在目标窗口上单击左键；按 Esc 可退出")
        self.pick_btn.setFixedSize(34, 34)
        self.pick_btn.clicked.connect(self._toggle_pick_mode)
        controls.addWidget(self.pick_btn)
        self.refresh_btn = QPushButton("刷新窗口列表")
        self.refresh_btn.clicked.connect(lambda: self._request_refresh(force=True))
        controls.addWidget(self.refresh_btn)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("筛选标题、进程、PID 或句柄")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filter)
        controls.addWidget(self.search_edit, 1)
        card_layout.addLayout(controls)

        options = QHBoxLayout()
        self.show_tool_checkbox = QCheckBox("显示工具窗口")
        self.show_titleless_checkbox = QCheckBox("显示无标题窗口")
        self.show_tool_checkbox.toggled.connect(self._on_window_options_changed)
        self.show_titleless_checkbox.toggled.connect(self._on_window_options_changed)
        options.addWidget(self.show_tool_checkbox)
        options.addWidget(self.show_titleless_checkbox)
        options.addStretch()
        card_layout.addLayout(options)

        self.window_model = WindowTableModel(self)
        self.window_proxy = QSortFilterProxyModel(self)
        self.window_proxy.setSourceModel(self.window_model)
        self.window_proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.window_proxy.setFilterKeyColumn(-1)
        self.window_proxy.setSortRole(WindowTableModel.SORT_ROLE)

        self.window_table = QTableView()
        self.window_table.setModel(self.window_proxy)
        self.window_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.window_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.window_table.setToolTip(
            "Windows 8 及更高版本的顶层窗口枚举可能不会完整显示所有 UWP 界面；"
            "遇到遗漏时可使用窗口拾取。"
        )
        self.window_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.window_table.setSortingEnabled(True)
        self.window_table.verticalHeader().setVisible(False)
        self.window_table.horizontalHeader().setStretchLastSection(False)
        self.window_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        for column in range(1, len(WindowTableModel.HEADERS)):
            self.window_table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        self.window_table.selectionModel().currentRowChanged.connect(
            self._on_table_current_changed
        )
        card_layout.addWidget(self.window_table, 1)

        card_layout.addWidget(QLabel("本次会话由工具设置的窗口:"))
        self.managed_list = QListWidget()
        self.managed_list.setMaximumHeight(100)
        self.managed_list.itemClicked.connect(self._on_managed_item_clicked)
        card_layout.addWidget(self.managed_list)

        info_frame = QFrame()
        info_frame.setStyleSheet(
            "QFrame { background-color: #fafafa; border: 1px solid #eee; border-radius: 8px; }"
        )
        info_layout = QVBoxLayout(info_frame)
        info_layout.setContentsMargins(10, 10, 10, 10)
        info_layout.setSpacing(4)
        self.title_label = QLabel("标题: -")
        self.hwnd_label = QLabel("句柄: -")
        self.class_label = QLabel("类名: -")
        self.pid_label = QLabel("进程: -")
        self.rect_label = QLabel("坐标: -")
        self.topmost_label = QLabel("置顶状态: -")
        for label in (
            self.title_label,
            self.hwnd_label,
            self.class_label,
            self.pid_label,
            self.rect_label,
            self.topmost_label,
        ):
            label.setStyleSheet("font-weight: normal; color: #444;")
            info_layout.addWidget(label)
        card_layout.addWidget(info_frame)

        actions = QHBoxLayout()
        self.top_btn = QPushButton("置于顶层")
        self.top_btn.clicked.connect(self._set_topmost)
        actions.addWidget(self.top_btn)
        self.untop_btn = QPushButton("取消顶层")
        self.untop_btn.clicked.connect(self._unset_topmost)
        actions.addWidget(self.untop_btn)
        self.clear_all_btn = QPushButton("全部取消")
        self.clear_all_btn.clicked.connect(self._unset_all_topmost)
        actions.addWidget(self.clear_all_btn)
        actions.addStretch()
        card_layout.addLayout(actions)
        root.addWidget(card, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #777; margin-left: 4px;")
        root.addWidget(self.status_label)

    def _update_supported_state(self) -> None:
        for widget in (
            self.pick_btn,
            self.refresh_btn,
            self.search_edit,
            self.show_tool_checkbox,
            self.show_titleless_checkbox,
            self.window_table,
            self.managed_list,
            self.top_btn,
            self.untop_btn,
            self.clear_all_btn,
        ):
            widget.setEnabled(self._is_windows)
        if not self._is_windows:
            self._set_status("仅支持 Windows 10/11 桌面环境。")

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _excluded_hwnds(self) -> tuple[int, ...]:
        values = []
        try:
            values.append(int(self.winId()))
        except (RuntimeError, TypeError):
            pass
        try:
            top_level = self.window()
            if top_level is not None:
                values.append(int(top_level.winId()))
        except (RuntimeError, TypeError):
            pass
        try:
            values.append(int(self._overlay.winId()))
        except (RuntimeError, TypeError):
            pass
        return tuple(dict.fromkeys(hwnd for hwnd in values if hwnd))

    def _apply_filter(self, text: str) -> None:
        expression = QRegularExpression(QRegularExpression.escape(text.strip()))
        self.window_proxy.setFilterRegularExpression(expression)

    def _on_window_options_changed(self, _checked: bool) -> None:
        self._request_refresh(force=True)

    def _request_refresh(self, force: bool = False) -> None:
        if (
            not self._is_windows
            or self._closed
            or self._refresh_thread is None
            or (not force and not self.isVisible())
        ):
            return
        if self._refresh_in_flight:
            self._refresh_pending = True
            return
        self._refresh_generation += 1
        generation = self._refresh_generation
        self._refresh_in_flight = True
        self.refresh_btn.setEnabled(False)
        self._set_status("正在刷新窗口列表…")
        self.request_refresh.emit(
            generation,
            self.show_tool_checkbox.isChecked(),
            self.show_titleless_checkbox.isChecked(),
            self._excluded_hwnds(),
        )

    @pyqtSlot(int, object, str)
    def _on_refresh_completed(
        self,
        generation: int,
        snapshots,
        error: str,
    ) -> None:
        if self._closed:
            return
        self._refresh_in_flight = False
        self.refresh_btn.setEnabled(self._is_windows)
        if generation >= self._last_applied_generation:
            self._last_applied_generation = generation
            if error:
                self._set_status(f"刷新失败: {error}")
            else:
                self._apply_snapshots(list(snapshots))
        if self._refresh_pending and self.isVisible():
            self._refresh_pending = False
            self._request_refresh(force=True)
        else:
            self._refresh_pending = False

    def _apply_snapshots(self, snapshots: list[WindowSnapshot]) -> None:
        selected_key = (
            self._selected_snapshot.identity_key
            if self._selected_snapshot is not None
            else None
        )
        self.window_model.replace_snapshots(snapshots)

        restored = False
        if selected_key is not None:
            source_row = self.window_model.find_identity(selected_key)
            if source_row >= 0:
                source_index = self.window_model.index(source_row, 0)
                proxy_index = self.window_proxy.mapFromSource(source_index)
                if proxy_index.isValid():
                    flags = (
                        QItemSelectionModel.SelectionFlag.ClearAndSelect
                        | QItemSelectionModel.SelectionFlag.Rows
                    )
                    self.window_table.selectionModel().setCurrentIndex(
                        proxy_index, flags
                    )
                    self._selected_snapshot = self.window_model.snapshot_at(source_row)
                    self._set_info_labels(self._selected_snapshot)
                    restored = True
        if not restored:
            self.window_table.clearSelection()
            self.window_table.setCurrentIndex(QModelIndex())
            if self._selected_snapshot is not None:
                current = self._backend.snapshot_window(
                    self._selected_snapshot.hwnd
                )
                if current is None:
                    self._selected_snapshot = None
                    self._set_info_labels(None)
                else:
                    self._selected_snapshot = current
                    self._set_info_labels(current)

        self._refresh_managed_list(snapshots)
        self._set_status(f"已加载 {len(snapshots)} 个窗口。")

    def _on_table_current_changed(self, current: QModelIndex, _previous) -> None:
        if not current.isValid():
            return
        source_index = self.window_proxy.mapToSource(current)
        snapshot = self.window_model.snapshot_at(source_index.row())
        if snapshot is not None:
            self._select_snapshot(snapshot, source="列表")

    def _select_snapshot(self, snapshot: WindowSnapshot, source: str = "") -> None:
        self._selected_snapshot = snapshot
        self._set_info_labels(snapshot)
        prefix = f"{source} " if source else ""
        self._set_status(f"{prefix}已选窗口: 0x{snapshot.hwnd:X}")

    def _set_info_labels(self, snapshot: Optional[WindowSnapshot]) -> None:
        if snapshot is None:
            self.title_label.setText("标题: -")
            self.hwnd_label.setText("句柄: -")
            self.class_label.setText("类名: -")
            self.pid_label.setText("进程: -")
            self.rect_label.setText("坐标: -")
            self.topmost_label.setText("置顶状态: -")
            return
        self.title_label.setText(f"标题: {snapshot.title or '(无标题)'}")
        self.hwnd_label.setText(
            f"句柄: 0x{snapshot.hwnd:X} ({snapshot.hwnd})"
        )
        self.class_label.setText(f"类名: {snapshot.class_name or '不可读取'}")
        self.pid_label.setText(
            f"进程: pid={snapshot.pid}  name={snapshot.process_name or '不可读取'}"
        )
        left, top, right, bottom = snapshot.rect
        suffix = "（最小化）" if snapshot.minimized else ""
        self.rect_label.setText(
            f"坐标: ({left}, {top}) - ({right}, {bottom}) {suffix}"
        )
        self.topmost_label.setText(
            "置顶状态: 已置顶" if snapshot.is_topmost else "置顶状态: 普通"
        )

    def _toggle_pick_mode(self) -> None:
        if not self._is_windows:
            return
        if self._pick_mode:
            self._stop_pick_mode("已退出拾取模式。")
            return
        self._pick_mode = True
        self._picked_snapshot = None
        self._last_left_down = self._backend.is_key_down(VK_LBUTTON)
        self.pick_btn.setText("❌")
        self._set_status("拾取模式: 请在目标窗口上点击左键，按 Esc 退出。")
        self._pick_timer.start()

    def _stop_pick_mode(self, status: Optional[str] = None) -> None:
        self._pick_mode = False
        self._picked_snapshot = None
        self.pick_btn.setText("🎯")
        self._pick_timer.stop()
        self._overlay.hide()
        if status:
            self._set_status(status)

    def _poll_pick_click(self) -> None:
        if not self._pick_mode or not self._is_windows:
            return
        if self._backend.is_key_down(VK_ESCAPE):
            self._stop_pick_mode("已按 Esc 退出拾取模式。")
            return

        snapshot = self._backend.pick_window(excluded_hwnds=self._excluded_hwnds())
        self._picked_snapshot = snapshot
        if snapshot is None:
            self._overlay.hide()
        else:
            self._overlay.show_rect(snapshot.rect)

        left_down = self._backend.is_key_down(VK_LBUTTON)
        if left_down and not self._last_left_down:
            if snapshot is None:
                self._stop_pick_mode("拾取失败: 未找到有效窗口。")
            else:
                self._select_snapshot(snapshot, source="拾取")
                self._stop_pick_mode()
        self._last_left_down = left_down

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self._pick_mode:
            self._stop_pick_mode("已按 Esc 退出拾取模式。")
            event.accept()
            return
        super().keyPressEvent(event)

    def _require_selected_snapshot(self) -> Optional[WindowSnapshot]:
        if self._selected_snapshot is None:
            QMessageBox.warning(self, "提示", "请先从列表选择或拾取目标窗口。")
            return None
        current = self._backend.snapshot_window(self._selected_snapshot.hwnd)
        if current is None:
            self._set_status("目标窗口已关闭或句柄无效。")
            return None
        self._selected_snapshot = current
        self._set_info_labels(current)
        return current

    def _set_topmost(self) -> None:
        snapshot = self._require_selected_snapshot()
        if snapshot is None:
            return
        if snapshot.is_topmost:
            self._set_status("该窗口已由其他程序或系统置顶，本工具不会认领。")
            return
        if snapshot.process_create_time is None:
            self._set_status("无法读取进程创建时间，为避免句柄复用风险已拒绝操作。")
            return

        result = self._backend.set_topmost(snapshot.hwnd, True)
        self._set_status(result.message)
        if not result.ok:
            return
        identity = ManagedWindowIdentity.from_snapshot(
            snapshot, changed_by_tool=True
        )
        self._managed_windows[snapshot.hwnd] = identity
        if result.snapshot is not None:
            self._selected_snapshot = result.snapshot
            self._set_info_labels(result.snapshot)
        self._refresh_managed_list()
        self._request_refresh(force=True)

    def _unset_topmost(self) -> None:
        snapshot = self._require_selected_snapshot()
        if snapshot is None:
            return
        identity = self._managed_windows.get(snapshot.hwnd)
        if identity is None:
            identity = ManagedWindowIdentity.from_snapshot(
                snapshot, changed_by_tool=False
            )
        validation = self._backend.validate_identity(identity)
        if not validation.ok:
            self._set_status(validation.message)
            return
        if validation.snapshot is not None and not validation.snapshot.is_topmost:
            self._managed_windows.pop(snapshot.hwnd, None)
            self._refresh_managed_list()
            self._set_status("该窗口当前并未置顶。")
            return

        result = self._backend.set_topmost(snapshot.hwnd, False)
        self._set_status(result.message)
        if result.ok:
            self._managed_windows.pop(snapshot.hwnd, None)
            if result.snapshot is not None:
                self._selected_snapshot = result.snapshot
                self._set_info_labels(result.snapshot)
            self._refresh_managed_list()
            self._request_refresh(force=True)

    def _unset_all_topmost(self) -> None:
        candidates = [
            identity
            for identity in self._managed_windows.values()
            if identity.changed_by_tool
        ]
        if not candidates:
            self._set_status("没有由本工具设置、可批量取消的窗口。")
            return
        answer = QMessageBox.question(
            self,
            "确认全部取消",
            f"将取消本次会话中由工具设置的 {len(candidates)} 个窗口，是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        failures: list[str] = []
        for identity in candidates:
            validation = self._backend.validate_identity(identity)
            if not validation.ok:
                failures.append(f"0x{identity.hwnd:X}: {validation.message}")
                continue
            result = self._backend.set_topmost(identity.hwnd, False)
            if result.ok:
                self._managed_windows.pop(identity.hwnd, None)
            else:
                failures.append(f"0x{identity.hwnd:X}: {result.message}")
        self._refresh_managed_list()
        self._request_refresh(force=True)
        if failures:
            self._set_status(
                f"批量取消完成，{len(failures)} 个失败；失败项已保留。"
            )
            QMessageBox.warning(
                self,
                "部分窗口取消失败",
                "\n".join(failures),
            )
        else:
            self._set_status("已取消本次会话中由工具设置的全部窗口。")

    def _refresh_managed_list(
        self,
        snapshots: Optional[list[WindowSnapshot]] = None,
    ) -> None:
        snapshot_map = {
            snapshot.hwnd: snapshot for snapshot in (snapshots or [])
        }
        self.managed_list.setUpdatesEnabled(False)
        self.managed_list.clear()
        for hwnd, identity in sorted(self._managed_windows.items()):
            snapshot = snapshot_map.get(hwnd)
            if snapshot is not None and not identity_matches(identity, snapshot):
                snapshot = None
            title = snapshot.title if snapshot is not None else identity.class_name
            item = QListWidgetItem(f"[0x{hwnd:X}] {title or '(窗口不可读取)'}")
            item.setData(Qt.ItemDataRole.UserRole, identity)
            self.managed_list.addItem(item)
        self.managed_list.setUpdatesEnabled(True)

    def _on_managed_item_clicked(self, item: QListWidgetItem) -> None:
        if item is None:
            return
        identity = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(identity, ManagedWindowIdentity):
            return
        validation = self._backend.validate_identity(identity)
        if not validation.ok or validation.snapshot is None:
            self._set_status(validation.message)
            return
        self._select_snapshot(validation.snapshot, source="管理列表")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._is_windows and not self._closed:
            self._refresh_timer.start()
            self._request_refresh(force=True)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DeferredDelete:
            self._cleanup()
        return super().event(event)

    def hideEvent(self, event) -> None:
        self._refresh_timer.stop()
        self._refresh_pending = False
        self._stop_pick_mode()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        if not self._cleanup():
            event.ignore()
            QTimer.singleShot(150, self.close)
            return
        super().closeEvent(event)

    def _cleanup(self) -> None:
        if self._closed:
            try:
                return not self._refresh_thread or not self._refresh_thread.isRunning()
            except RuntimeError:
                return True
        self._closed = True
        self._refresh_timer.stop()
        self._stop_pick_mode()
        self._overlay.close()
        if self._refresh_thread is not None:
            self._refresh_thread.requestInterruption()
            self._refresh_thread.quit()
            try:
                if self._refresh_thread.isRunning():
                    return False
            except RuntimeError:
                return True
        self._refresh_worker = None
        self._refresh_thread = None
        return True

    def can_close(self):
        return self._cleanup()

    cleanup = _cleanup


__all__ = [
    "FeatureWindowTopmostWidget",
    "PickHighlightOverlay",
    "WindowRefreshWorker",
    "WindowTableModel",
    "get_feature",
]
