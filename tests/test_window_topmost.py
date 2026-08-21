import ctypes
import os
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication, QEvent, QModelIndex, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget

from modules.feature_window_topmost import (
    FeatureWindowTopmostWidget,
    PickHighlightOverlay,
    WindowTableModel,
)
from modules.window_topmost_backend import (
    HWND_NOTOPMOST,
    HWND_TOPMOST,
    LONG_PTR,
    ManagedWindowIdentity,
    OperationResult,
    SWP_NOACTIVATE,
    SWP_NOMOVE,
    SWP_NOSIZE,
    WNDENUMPROC,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WindowSnapshot,
    WindowTopmostBackend,
    Win32Api,
    format_windows_error,
)


def make_snapshot(
    hwnd=100,
    *,
    title="Example",
    class_name="ExampleClass",
    pid=200,
    thread_id=300,
    process_name="example.exe",
    create_time=1234.5,
    rect=(10, 20, 410, 320),
    minimized=False,
    topmost=False,
):
    return WindowSnapshot(
        hwnd=hwnd,
        title=title,
        class_name=class_name,
        pid=pid,
        thread_id=thread_id,
        process_name=process_name,
        process_create_time=create_time,
        rect=rect,
        minimized=minimized,
        is_topmost=topmost,
    )


class FakeApi:
    def __init__(self):
        self.windows = {}
        self.cursor_hwnd = 0
        self.keys = set()
        self.set_calls = []
        self.failures = {}

    def add(self, snapshot, *, visible=True, cloaked=False, style=None):
        self.windows[snapshot.hwnd] = {
            "snapshot": snapshot,
            "visible": visible,
            "cloaked": cloaked,
            "style": (
                style
                if style is not None
                else (WS_EX_TOPMOST if snapshot.is_topmost else 0)
            ),
        }

    def enumerate_hwnds(self):
        return list(self.windows)

    def is_window(self, hwnd):
        return hwnd in self.windows

    def is_visible(self, hwnd):
        return self.windows[hwnd]["visible"]

    def is_minimized(self, hwnd):
        return self.windows[hwnd]["snapshot"].minimized

    def get_window_title(self, hwnd):
        return self.windows[hwnd]["snapshot"].title

    def get_class_name(self, hwnd):
        return self.windows[hwnd]["snapshot"].class_name

    def get_thread_process_id(self, hwnd):
        snapshot = self.windows[hwnd]["snapshot"]
        return snapshot.thread_id, snapshot.pid

    def get_ex_style(self, hwnd):
        return self.windows[hwnd]["style"]

    def is_cloaked(self, hwnd):
        return self.windows[hwnd]["cloaked"]

    def get_window_rect(self, hwnd):
        return self.windows[hwnd]["snapshot"].rect

    def cursor_window(self):
        return self.cursor_hwnd

    def root_window(self, hwnd):
        return hwnd

    def is_key_down(self, virtual_key):
        return virtual_key in self.keys

    def process_image_name(self, pid):
        for item in self.windows.values():
            if item["snapshot"].pid == pid:
                return item["snapshot"].process_name
        return ""

    def process_create_time(self, pid):
        for item in self.windows.values():
            if item["snapshot"].pid == pid:
                return item["snapshot"].process_create_time
        return None

    def set_window_pos(self, hwnd, topmost):
        self.set_calls.append((hwnd, topmost))
        if hwnd in self.failures:
            return False, self.failures[hwnd]
        if hwnd not in self.windows:
            return False, 1400
        if topmost:
            self.windows[hwnd]["style"] |= WS_EX_TOPMOST
        else:
            self.windows[hwnd]["style"] &= ~WS_EX_TOPMOST
        return True, 0


class FakeHighLevelBackend:
    is_supported = True

    def __init__(self, snapshots=()):
        self.snapshots = {item.hwnd: item for item in snapshots}
        self.set_calls = []
        self.fail_hwnds = set()
        self.key_states = set()

    def enumerate_windows(self, **kwargs):
        cancelled = kwargs.get("cancelled")
        if cancelled and cancelled():
            return []
        return list(self.snapshots.values())

    def snapshot_window(self, hwnd):
        return self.snapshots.get(hwnd)

    def pick_window(self, **_kwargs):
        return next(iter(self.snapshots.values()), None)

    def is_key_down(self, key):
        return key in self.key_states

    def validate_identity(self, identity):
        snapshot = self.snapshots.get(identity.hwnd)
        if snapshot is None or snapshot.identity_key != (
            identity.hwnd,
            identity.pid,
            identity.thread_id,
            identity.process_create_time,
            identity.class_name,
        ):
            return OperationResult(False, "身份不匹配")
        return OperationResult(True, "通过", snapshot=snapshot)

    def set_topmost(self, hwnd, topmost):
        self.set_calls.append((hwnd, topmost))
        snapshot = self.snapshots.get(hwnd)
        if snapshot is None:
            return OperationResult(False, "窗口无效", 1400)
        if hwnd in self.fail_hwnds:
            return OperationResult(False, "访问被拒绝", 5, snapshot)
        updated = WindowSnapshot(
            **{
                **snapshot.__dict__,
                "is_topmost": bool(topmost),
            }
        )
        self.snapshots[hwnd] = updated
        return OperationResult(True, "成功", snapshot=updated)


class BackendTests(unittest.TestCase):
    def test_enumeration_filters_visibility_cloaking_tools_self_and_title(self):
        api = FakeApi()
        api.add(make_snapshot(1, title="Normal"))
        api.add(make_snapshot(2, title="Hidden"), visible=False)
        api.add(make_snapshot(3, title="Cloaked"), cloaked=True)
        api.add(make_snapshot(4, title="Tool"), style=WS_EX_TOOLWINDOW)
        api.add(make_snapshot(5, title=""))
        api.add(make_snapshot(6, title="Self"))
        backend = WindowTopmostBackend(api=api, psutil_module=None)

        result = backend.enumerate_windows(excluded_hwnds=(6,))
        self.assertEqual([snapshot.hwnd for snapshot in result], [1])

        result = backend.enumerate_windows(
            excluded_hwnds=(6,),
            include_tool_windows=True,
            include_titleless=True,
        )
        self.assertEqual([snapshot.hwnd for snapshot in result], [1, 4, 5])

    def test_cancelled_enumeration_stops_without_error(self):
        api = FakeApi()
        api.add(make_snapshot(1))
        backend = WindowTopmostBackend(api=api, psutil_module=None)
        self.assertEqual(backend.enumerate_windows(cancelled=lambda: True), [])

    def test_visible_bounds_minimized_and_real_topmost_are_snapshotted(self):
        api = FakeApi()
        expected = make_snapshot(
            7,
            rect=(-20, 5, 300, 200),
            minimized=True,
            topmost=True,
        )
        api.add(expected)
        backend = WindowTopmostBackend(api=api, psutil_module=None)
        actual = backend.snapshot_window(7)
        self.assertEqual(actual.rect, expected.rect)
        self.assertTrue(actual.minimized)
        self.assertTrue(actual.is_topmost)

    def test_handle_or_process_identity_change_refuses_operation(self):
        api = FakeApi()
        original = make_snapshot(8)
        api.add(original)
        backend = WindowTopmostBackend(api=api, psutil_module=None)
        identity = ManagedWindowIdentity.from_snapshot(
            backend.snapshot_window(8), changed_by_tool=True
        )
        api.windows[8]["snapshot"] = make_snapshot(8, thread_id=999)

        result = backend.validate_identity(identity)
        self.assertFalse(result.ok)
        self.assertIn("复用", result.message)

    def test_missing_creation_time_is_not_treated_as_safe_identity(self):
        api = FakeApi()
        snapshot = make_snapshot(9, create_time=None)
        api.add(snapshot)
        backend = WindowTopmostBackend(api=api, psutil_module=None)
        identity = ManagedWindowIdentity.from_snapshot(
            backend.snapshot_window(9), changed_by_tool=True
        )
        self.assertFalse(backend.validate_identity(identity).ok)

    def test_set_topmost_requeries_actual_state(self):
        api = FakeApi()
        api.add(make_snapshot(10))
        backend = WindowTopmostBackend(api=api, psutil_module=None)
        result = backend.set_topmost(10, True)
        self.assertTrue(result.ok)
        self.assertTrue(result.snapshot.is_topmost)
        self.assertEqual(api.set_calls, [(10, True)])

    def test_set_topmost_reports_win32_error(self):
        api = FakeApi()
        api.add(make_snapshot(11))
        api.failures[11] = 5
        backend = WindowTopmostBackend(api=api, psutil_module=None)
        result = backend.set_topmost(11, True)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, 5)
        self.assertIn("访问被拒绝", result.message)

    def test_psutil_missing_and_access_denied_use_win32_fallback(self):
        api = FakeApi()
        api.add(make_snapshot(12, process_name="fallback.exe", create_time=42.0))
        missing = WindowTopmostBackend(api=api, psutil_module=None)
        self.assertEqual(missing.snapshot_window(12).process_name, "fallback.exe")

        class FakePsutil:
            class NoSuchProcess(Exception):
                pass

            class AccessDenied(Exception):
                pass

            class ZombieProcess(NoSuchProcess):
                pass

            @staticmethod
            def Process(_pid):
                raise FakePsutil.AccessDenied()

        denied = WindowTopmostBackend(api=api, psutil_module=FakePsutil)
        snapshot = denied.snapshot_window(12)
        self.assertEqual(snapshot.process_name, "fallback.exe")
        self.assertEqual(snapshot.process_create_time, 42.0)

    def test_process_exit_uses_win32_fallback(self):
        api = FakeApi()
        api.add(make_snapshot(13, process_name="ended.exe", create_time=77.0))

        class FakePsutil:
            class NoSuchProcess(Exception):
                pass

            class AccessDenied(Exception):
                pass

            class ZombieProcess(NoSuchProcess):
                pass

            class Process:
                def __init__(self, _pid):
                    pass

                def is_running(self):
                    return False

        backend = WindowTopmostBackend(api=api, psutil_module=FakePsutil)
        self.assertEqual(backend.snapshot_window(13).process_name, "ended.exe")


@unittest.skipUnless(os.name == "nt", "Win32 signatures require Windows")
class Win32SignatureTests(unittest.TestCase):
    def test_pointer_sized_signatures_and_callback(self):
        api = Win32Api()
        self.assertIs(api.user32.GetWindowLongPtrW.restype, LONG_PTR)
        self.assertEqual(ctypes.sizeof(LONG_PTR), ctypes.sizeof(ctypes.c_void_p))
        self.assertEqual(ctypes.sizeof(WNDENUMPROC), ctypes.sizeof(ctypes.c_void_p))
        self.assertEqual(
            api.user32.WindowFromPoint.restype,
            ctypes.wintypes.HWND,
        )

    def test_set_window_pos_uses_documented_insert_after_and_flags(self):
        calls = []

        class Function:
            def __call__(self, *args):
                calls.append(args)
                return True

        api = Win32Api.__new__(Win32Api)
        api.user32 = types.SimpleNamespace(SetWindowPos=Function())
        ok, error = api.set_window_pos(123, True)
        self.assertTrue(ok)
        self.assertEqual(error, 0)
        args = calls[-1]
        self.assertEqual(args[0].value, 123)
        self.assertEqual(args[1].value, ctypes.c_void_p(HWND_TOPMOST).value)
        self.assertEqual(args[-1], SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

        api.set_window_pos(123, False)
        self.assertEqual(
            calls[-1][1].value,
            ctypes.c_void_p(HWND_NOTOPMOST).value,
        )

    def test_error_formatter_includes_numeric_code(self):
        self.assertIn("5", format_windows_error(5))


class QtWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_widget(self, snapshots=()):
        backend = FakeHighLevelBackend(snapshots)
        widget = FeatureWindowTopmostWidget(backend=backend)

        def close_safely():
            try:
                widget.close()
            except RuntimeError:
                pass

        self.addCleanup(close_safely)
        return widget, backend

    def test_model_filter_sort_and_selection_survive_refresh(self):
        first = make_snapshot(21, title="Alpha", pid=2)
        second = make_snapshot(22, title="Beta", pid=10)
        widget, _backend = self.make_widget((first, second))
        widget._apply_snapshots([first, second])

        source_index = widget.window_model.index(1, 0)
        proxy_index = widget.window_proxy.mapFromSource(source_index)
        widget.window_table.setCurrentIndex(proxy_index)
        self.app.processEvents()
        self.assertEqual(widget._selected_snapshot.hwnd, 22)

        widget._apply_filter("Beta")
        self.assertEqual(widget.window_proxy.rowCount(), 1)
        widget._apply_filter("")
        widget.window_proxy.sort(2, Qt.SortOrder.DescendingOrder)
        top_source = widget.window_proxy.mapToSource(
            widget.window_proxy.index(0, 0)
        )
        self.assertEqual(widget.window_model.snapshot_at(top_source.row()).pid, 10)

        refreshed = make_snapshot(22, title="Beta changed", pid=10)
        widget._apply_snapshots([first, refreshed])
        self.assertEqual(widget._selected_snapshot.hwnd, 22)
        self.assertTrue(widget.window_table.currentIndex().isValid())

    def test_refresh_does_not_auto_select_first_window(self):
        widget, _backend = self.make_widget((make_snapshot(23),))
        widget._apply_snapshots([make_snapshot(23)])
        self.assertIsNone(widget._selected_snapshot)
        self.assertFalse(widget.window_table.currentIndex().isValid())

    def test_preexisting_topmost_is_not_claimed(self):
        snapshot = make_snapshot(24, topmost=True)
        widget, backend = self.make_widget((snapshot,))
        widget._selected_snapshot = snapshot
        widget._set_topmost()
        self.assertEqual(backend.set_calls, [])
        self.assertEqual(widget._managed_windows, {})
        self.assertIn("不会认领", widget.status_label.text())

    def test_bulk_unset_confirms_and_keeps_failed_items(self):
        first = make_snapshot(25, topmost=True)
        second = make_snapshot(26, topmost=True)
        widget, backend = self.make_widget((first, second))
        backend.fail_hwnds.add(26)
        for snapshot in (first, second):
            widget._managed_windows[snapshot.hwnd] = (
                ManagedWindowIdentity.from_snapshot(
                    make_snapshot(snapshot.hwnd),
                    changed_by_tool=True,
                )
            )
        with (
            patch.object(
                QMessageBox,
                "question",
                return_value=QMessageBox.StandardButton.Yes,
            ),
            patch.object(QMessageBox, "warning") as warning,
        ):
            widget._unset_all_topmost()
        self.assertNotIn(25, widget._managed_windows)
        self.assertIn(26, widget._managed_windows)
        warning.assert_called_once()
        self.assertIn("1 个失败", widget.status_label.text())

    def test_identity_change_is_refused_before_single_unset(self):
        original = make_snapshot(27, topmost=True)
        widget, backend = self.make_widget((original,))
        widget._selected_snapshot = original
        widget._managed_windows[27] = ManagedWindowIdentity.from_snapshot(
            make_snapshot(27), changed_by_tool=True
        )
        backend.snapshots[27] = make_snapshot(27, thread_id=999, topmost=True)
        widget._unset_topmost()
        self.assertEqual(backend.set_calls, [])
        self.assertIn("身份不匹配", widget.status_label.text())

    def test_overlay_moves_and_escape_hide_close_clean_up(self):
        overlay = PickHighlightOverlay()
        self.addCleanup(overlay.close)
        overlay.show_rect((10, 20, 210, 120))
        self.app.processEvents()
        self.assertEqual(overlay.geometry().getRect(), (10, 20, 200, 100))
        self.assertTrue(overlay.isVisible())
        overlay.show_rect((30, 40, 330, 240))
        self.assertEqual(overlay.geometry().getRect(), (30, 40, 300, 200))

        widget, _backend = self.make_widget((make_snapshot(28),))
        widget._toggle_pick_mode()
        widget._overlay.show_rect((0, 0, 100, 100))
        event = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_Escape,
            Qt.KeyboardModifier.NoModifier,
        )
        widget.keyPressEvent(event)
        self.assertFalse(widget._pick_mode)
        self.assertFalse(widget._overlay.isVisible())
        widget.hide()
        self.assertFalse(widget._refresh_timer.isActive())
        widget.close()
        self.assertTrue(widget._closed)
        self.assertIsNone(widget._refresh_thread)

    def test_deferred_widget_deletion_stops_worker_thread(self):
        widget, _backend = self.make_widget((make_snapshot(29),))
        thread = widget._refresh_thread
        self.assertTrue(thread.isRunning())
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        try:
            running = thread.isRunning()
        except RuntimeError:
            running = False
        self.assertFalse(running)


@unittest.skipUnless(os.name == "nt", "Windows integration test")
class WindowsIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_only_changes_window_created_by_this_test_process(self):
        window = QWidget()
        window.setWindowTitle("window-topmost integration test")
        window.show()
        self.app.processEvents()
        backend = WindowTopmostBackend()
        hwnd = int(window.winId())
        snapshot = backend.snapshot_window(hwnd)
        if snapshot is None:
            window.close()
            self.skipTest("Qt offscreen platform did not create a Win32 HWND")
        try:
            self.assertTrue(backend.set_topmost(hwnd, True).ok)
            self.assertTrue(backend.query_topmost(hwnd))
            self.assertTrue(backend.set_topmost(hwnd, False).ok)
            self.assertFalse(backend.query_topmost(hwnd))
        finally:
            backend.set_topmost(hwnd, False)
            window.close()


if __name__ == "__main__":
    unittest.main()
