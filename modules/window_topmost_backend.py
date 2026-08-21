from __future__ import annotations

import ctypes
import os
import platform
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from ctypes import wintypes


GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
GA_ROOT = 2
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
VK_LBUTTON = 0x01
VK_ESCAPE = 0x1B

LONG_PTR = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
LRESULT = LONG_PTR


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


if hasattr(ctypes, "WINFUNCTYPE"):
    WNDENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HWND,
        wintypes.LPARAM,
    )
else:  # pragma: no cover - only used so the module imports outside Windows
    WNDENUMPROC = ctypes.CFUNCTYPE(
        wintypes.BOOL,
        wintypes.HWND,
        wintypes.LPARAM,
    )


@dataclass(frozen=True)
class WindowSnapshot:
    hwnd: int
    title: str
    class_name: str
    pid: int
    thread_id: int
    process_name: str
    process_create_time: Optional[float]
    rect: tuple[int, int, int, int]
    minimized: bool
    is_topmost: bool

    @property
    def identity_key(self) -> tuple[int, int, int, Optional[float], str]:
        return (
            int(self.hwnd),
            int(self.pid),
            int(self.thread_id),
            self.process_create_time,
            self.class_name,
        )


@dataclass(frozen=True)
class ManagedWindowIdentity:
    hwnd: int
    pid: int
    thread_id: int
    process_create_time: Optional[float]
    class_name: str
    was_topmost: bool
    changed_by_tool: bool

    @classmethod
    def from_snapshot(
        cls,
        snapshot: WindowSnapshot,
        *,
        changed_by_tool: bool,
    ) -> "ManagedWindowIdentity":
        return cls(
            hwnd=snapshot.hwnd,
            pid=snapshot.pid,
            thread_id=snapshot.thread_id,
            process_create_time=snapshot.process_create_time,
            class_name=snapshot.class_name,
            was_topmost=snapshot.is_topmost,
            changed_by_tool=changed_by_tool,
        )


@dataclass(frozen=True)
class OperationResult:
    ok: bool
    message: str
    error_code: int = 0
    snapshot: Optional[WindowSnapshot] = None


def format_windows_error(error_code: int) -> str:
    code = int(error_code or 0)
    if not code:
        return "未知 Windows 错误"
    try:
        detail = ctypes.FormatError(code).strip()
    except (AttributeError, OSError, ValueError):
        detail = ""
    return f"Win32 错误 {code}" + (f": {detail}" if detail else "")


def identity_matches(
    identity: ManagedWindowIdentity,
    snapshot: WindowSnapshot,
) -> bool:
    if (
        int(identity.hwnd) != int(snapshot.hwnd)
        or int(identity.pid) != int(snapshot.pid)
        or int(identity.thread_id) != int(snapshot.thread_id)
        or identity.class_name != snapshot.class_name
    ):
        return False
    if (
        identity.process_create_time is None
        or snapshot.process_create_time is None
    ):
        return False
    return abs(identity.process_create_time - snapshot.process_create_time) < 0.01


def _set_signature(function, argtypes, restype) -> None:
    function.argtypes = argtypes
    function.restype = restype


class Win32Api:
    """Typed, minimal Win32 surface used by the window-topmost feature."""

    supported = platform.system().lower().startswith("win") and hasattr(
        ctypes, "WinDLL"
    )

    def __init__(self) -> None:
        if not self.supported:
            raise OSError("Win32 API is only available on Windows")

        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._configure_signatures()

    def _configure_signatures(self) -> None:
        _set_signature(
            self.user32.EnumWindows,
            [WNDENUMPROC, wintypes.LPARAM],
            wintypes.BOOL,
        )
        _set_signature(
            self.user32.IsWindow,
            [wintypes.HWND],
            wintypes.BOOL,
        )
        _set_signature(
            self.user32.IsWindowVisible,
            [wintypes.HWND],
            wintypes.BOOL,
        )
        _set_signature(
            self.user32.IsIconic,
            [wintypes.HWND],
            wintypes.BOOL,
        )
        _set_signature(
            self.user32.GetWindowTextLengthW,
            [wintypes.HWND],
            ctypes.c_int,
        )
        _set_signature(
            self.user32.GetWindowTextW,
            [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int],
            ctypes.c_int,
        )
        _set_signature(
            self.user32.GetClassNameW,
            [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int],
            ctypes.c_int,
        )
        _set_signature(
            self.user32.GetWindowThreadProcessId,
            [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)],
            wintypes.DWORD,
        )
        _set_signature(
            self.user32.GetWindowRect,
            [wintypes.HWND, ctypes.POINTER(RECT)],
            wintypes.BOOL,
        )
        _set_signature(
            self.user32.GetWindowLongPtrW,
            [wintypes.HWND, ctypes.c_int],
            LONG_PTR,
        )
        _set_signature(
            self.user32.SetWindowPos,
            [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ],
            wintypes.BOOL,
        )
        _set_signature(
            self.user32.GetCursorPos,
            [ctypes.POINTER(POINT)],
            wintypes.BOOL,
        )
        _set_signature(
            self.user32.WindowFromPoint,
            [POINT],
            wintypes.HWND,
        )
        _set_signature(
            self.user32.GetAncestor,
            [wintypes.HWND, wintypes.UINT],
            wintypes.HWND,
        )
        _set_signature(
            self.user32.GetAsyncKeyState,
            [ctypes.c_int],
            wintypes.SHORT,
        )
        _set_signature(
            self.dwmapi.DwmGetWindowAttribute,
            [wintypes.HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD],
            wintypes.LONG,
        )
        _set_signature(
            self.kernel32.OpenProcess,
            [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD],
            wintypes.HANDLE,
        )
        _set_signature(
            self.kernel32.CloseHandle,
            [wintypes.HANDLE],
            wintypes.BOOL,
        )
        _set_signature(
            self.kernel32.QueryFullProcessImageNameW,
            [
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ],
            wintypes.BOOL,
        )
        _set_signature(
            self.kernel32.GetProcessTimes,
            [
                wintypes.HANDLE,
                ctypes.POINTER(FILETIME),
                ctypes.POINTER(FILETIME),
                ctypes.POINTER(FILETIME),
                ctypes.POINTER(FILETIME),
            ],
            wintypes.BOOL,
        )

    @staticmethod
    def _hwnd(value: int):
        return wintypes.HWND(int(value))

    def enumerate_hwnds(self) -> list[int]:
        result: list[int] = []

        @WNDENUMPROC
        def callback(hwnd, _lparam):
            result.append(int(hwnd or 0))
            return True

        ctypes.set_last_error(0)
        ok = self.user32.EnumWindows(callback, 0)
        if not ok:
            code = ctypes.get_last_error()
            if code:
                raise OSError(code, format_windows_error(code))
        return result

    def is_window(self, hwnd: int) -> bool:
        return bool(self.user32.IsWindow(self._hwnd(hwnd)))

    def is_visible(self, hwnd: int) -> bool:
        return bool(self.user32.IsWindowVisible(self._hwnd(hwnd)))

    def is_minimized(self, hwnd: int) -> bool:
        return bool(self.user32.IsIconic(self._hwnd(hwnd)))

    def get_window_title(self, hwnd: int) -> str:
        length = int(self.user32.GetWindowTextLengthW(self._hwnd(hwnd)))
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        self.user32.GetWindowTextW(self._hwnd(hwnd), buffer, len(buffer))
        return buffer.value.strip()

    def get_class_name(self, hwnd: int) -> str:
        buffer = ctypes.create_unicode_buffer(256)
        self.user32.GetClassNameW(self._hwnd(hwnd), buffer, len(buffer))
        return buffer.value.strip()

    def get_thread_process_id(self, hwnd: int) -> tuple[int, int]:
        pid = wintypes.DWORD()
        thread_id = int(
            self.user32.GetWindowThreadProcessId(
                self._hwnd(hwnd),
                ctypes.byref(pid),
            )
        )
        return thread_id, int(pid.value)

    def get_ex_style(self, hwnd: int) -> int:
        ctypes.set_last_error(0)
        style = int(self.user32.GetWindowLongPtrW(self._hwnd(hwnd), GWL_EXSTYLE))
        code = ctypes.get_last_error()
        if style == 0 and code:
            raise OSError(code, format_windows_error(code))
        return style

    def is_cloaked(self, hwnd: int) -> bool:
        cloaked = wintypes.DWORD()
        result = int(
            self.dwmapi.DwmGetWindowAttribute(
                self._hwnd(hwnd),
                DWMWA_CLOAKED,
                ctypes.byref(cloaked),
                ctypes.sizeof(cloaked),
            )
        )
        return result == 0 and bool(cloaked.value)

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        rect = RECT()
        result = int(
            self.dwmapi.DwmGetWindowAttribute(
                self._hwnd(hwnd),
                DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
        )
        if result != 0:
            ctypes.set_last_error(0)
            if not self.user32.GetWindowRect(self._hwnd(hwnd), ctypes.byref(rect)):
                code = ctypes.get_last_error()
                raise OSError(code, format_windows_error(code))
        return (rect.left, rect.top, rect.right, rect.bottom)

    def cursor_window(self) -> int:
        point = POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)):
            return 0
        return int(self.user32.WindowFromPoint(point) or 0)

    def root_window(self, hwnd: int) -> int:
        return int(self.user32.GetAncestor(self._hwnd(hwnd), GA_ROOT) or hwnd)

    def is_key_down(self, virtual_key: int) -> bool:
        return bool(int(self.user32.GetAsyncKeyState(int(virtual_key))) & 0x8000)

    def set_window_pos(self, hwnd: int, topmost: bool) -> tuple[bool, int]:
        ctypes.set_last_error(0)
        insert_after = wintypes.HWND(HWND_TOPMOST if topmost else HWND_NOTOPMOST)
        ok = bool(
            self.user32.SetWindowPos(
                self._hwnd(hwnd),
                insert_after,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        )
        return ok, int(ctypes.get_last_error() if not ok else 0)

    def _open_process(self, pid: int):
        return self.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            int(pid),
        )

    def process_image_name(self, pid: int) -> str:
        handle = self._open_process(pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not self.kernel32.QueryFullProcessImageNameW(
                handle,
                0,
                buffer,
                ctypes.byref(size),
            ):
                return ""
            return os.path.basename(buffer.value)
        finally:
            self.kernel32.CloseHandle(handle)

    def process_create_time(self, pid: int) -> Optional[float]:
        handle = self._open_process(pid)
        if not handle:
            return None
        try:
            creation = FILETIME()
            exit_time = FILETIME()
            kernel = FILETIME()
            user = FILETIME()
            if not self.kernel32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                return None
            ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            return (ticks / 10_000_000.0) - 11_644_473_600.0
        finally:
            self.kernel32.CloseHandle(handle)


_AUTO_PSUTIL = object()


class WindowTopmostBackend:
    def __init__(self, api=None, psutil_module=_AUTO_PSUTIL) -> None:
        self.api = api
        if self.api is None and Win32Api.supported:
            self.api = Win32Api()
        self.is_supported = self.api is not None

        if psutil_module is _AUTO_PSUTIL:
            try:
                import psutil

                self._psutil = psutil
            except ImportError:
                self._psutil = None
        else:
            self._psutil = psutil_module

    def _process_details(self, pid: int) -> tuple[str, Optional[float]]:
        name = ""
        create_time: Optional[float] = None
        if self._psutil is not None:
            try:
                process = self._psutil.Process(int(pid))
                if process.is_running():
                    name = process.name() or ""
                    create_time = float(process.create_time())
            except (
                self._psutil.NoSuchProcess,
                self._psutil.AccessDenied,
                getattr(self._psutil, "ZombieProcess", self._psutil.NoSuchProcess),
            ):
                pass
            except (OSError, ValueError):
                pass

        if not name:
            name = self.api.process_image_name(pid) or "不可读取"
        if create_time is None:
            create_time = self.api.process_create_time(pid)
        return name, create_time

    def snapshot_window(self, hwnd: int) -> Optional[WindowSnapshot]:
        if not self.is_supported:
            return None
        hwnd = int(hwnd or 0)
        if hwnd <= 0 or not self.api.is_window(hwnd):
            return None
        try:
            thread_id, pid = self.api.get_thread_process_id(hwnd)
            name, create_time = self._process_details(pid)
            return WindowSnapshot(
                hwnd=hwnd,
                title=self.api.get_window_title(hwnd),
                class_name=self.api.get_class_name(hwnd),
                pid=pid,
                thread_id=thread_id,
                process_name=name,
                process_create_time=create_time,
                rect=self.api.get_window_rect(hwnd),
                minimized=self.api.is_minimized(hwnd),
                is_topmost=bool(self.api.get_ex_style(hwnd) & WS_EX_TOPMOST),
            )
        except (OSError, ValueError):
            return None

    def enumerate_windows(
        self,
        *,
        excluded_hwnds: Iterable[int] = (),
        include_tool_windows: bool = False,
        include_titleless: bool = False,
        cancelled: Optional[Callable[[], bool]] = None,
    ) -> list[WindowSnapshot]:
        if not self.is_supported:
            return []
        excluded = {int(hwnd) for hwnd in excluded_hwnds if int(hwnd or 0)}
        snapshots: list[WindowSnapshot] = []
        for hwnd in self.api.enumerate_hwnds():
            if cancelled is not None and cancelled():
                break
            hwnd = int(hwnd or 0)
            if not hwnd or hwnd in excluded:
                continue
            try:
                if not self.api.is_visible(hwnd) or self.api.is_cloaked(hwnd):
                    continue
                style = self.api.get_ex_style(hwnd)
                if not include_tool_windows and style & WS_EX_TOOLWINDOW:
                    continue
                snapshot = self.snapshot_window(hwnd)
                if snapshot is None:
                    continue
                if not include_titleless and not snapshot.title:
                    continue
                snapshots.append(snapshot)
            except (OSError, ValueError):
                continue
        return snapshots

    def pick_window(
        self,
        *,
        excluded_hwnds: Iterable[int] = (),
    ) -> Optional[WindowSnapshot]:
        if not self.is_supported:
            return None
        hwnd = self.api.cursor_window()
        if hwnd:
            hwnd = self.api.root_window(hwnd)
        if not hwnd or int(hwnd) in {int(value) for value in excluded_hwnds}:
            return None
        return self.snapshot_window(hwnd)

    def is_key_down(self, virtual_key: int) -> bool:
        return bool(self.is_supported and self.api.is_key_down(virtual_key))

    def query_topmost(self, hwnd: int) -> Optional[bool]:
        snapshot = self.snapshot_window(hwnd)
        return None if snapshot is None else snapshot.is_topmost

    def validate_identity(
        self,
        identity: ManagedWindowIdentity,
    ) -> OperationResult:
        snapshot = self.snapshot_window(identity.hwnd)
        if snapshot is None:
            return OperationResult(False, "窗口已关闭或句柄无效。")
        if not identity_matches(identity, snapshot):
            return OperationResult(
                False,
                "窗口身份已变化，可能发生句柄或 PID 复用，已拒绝操作。",
                snapshot=snapshot,
            )
        return OperationResult(True, "窗口身份验证通过。", snapshot=snapshot)

    def set_topmost(self, hwnd: int, topmost: bool) -> OperationResult:
        if not self.is_supported:
            return OperationResult(False, "仅支持 Windows。")
        snapshot = self.snapshot_window(hwnd)
        if snapshot is None:
            return OperationResult(False, "窗口已关闭或句柄无效。")
        ok, error_code = self.api.set_window_pos(int(hwnd), bool(topmost))
        if not ok:
            if error_code == 5:
                message = (
                    "访问被拒绝；目标窗口可能具有更高权限，"
                    "或位于当前进程无法控制的 Windows 会话。"
                )
            elif error_code == 1400:
                message = "窗口句柄无效，目标窗口可能已关闭。"
            else:
                message = format_windows_error(error_code)
            return OperationResult(False, message, error_code, snapshot)

        verified = self.snapshot_window(hwnd)
        if verified is None:
            return OperationResult(False, "操作后窗口失效，无法复核状态。")
        if verified.is_topmost != bool(topmost):
            return OperationResult(
                False,
                "Windows 未应用请求的置顶状态，可能受到权限或会话限制。",
                snapshot=verified,
            )
        return OperationResult(
            True,
            "已设置置顶。" if topmost else "已取消置顶。",
            snapshot=verified,
        )


__all__ = [
    "DWMWA_CLOAKED",
    "GWL_EXSTYLE",
    "HWND_NOTOPMOST",
    "HWND_TOPMOST",
    "LONG_PTR",
    "ManagedWindowIdentity",
    "OperationResult",
    "RECT",
    "SWP_NOACTIVATE",
    "SWP_NOMOVE",
    "SWP_NOSIZE",
    "VK_ESCAPE",
    "VK_LBUTTON",
    "WNDENUMPROC",
    "WS_EX_TOOLWINDOW",
    "WS_EX_TOPMOST",
    "WindowSnapshot",
    "WindowTopmostBackend",
    "Win32Api",
    "format_windows_error",
    "identity_matches",
]
