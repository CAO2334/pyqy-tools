"""Pure helpers for safe Windows game-launch command construction."""

from __future__ import annotations

import ctypes
import os
import shlex
from ctypes import wintypes


def split_command_args(value: str) -> list[str]:
    """Split a user-entered Windows command line without invoking a shell."""

    text = str(value or "").strip()
    if not text:
        return []
    if os.name != "nt":
        return shlex.split(text)

    command_line_to_argv = ctypes.windll.shell32.CommandLineToArgvW
    command_line_to_argv.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    command_line_to_argv.restype = ctypes.POINTER(wintypes.LPWSTR)
    argc = ctypes.c_int()
    argv = command_line_to_argv(text, ctypes.byref(argc))
    if not argv:
        raise ValueError("无法解析启动参数")
    try:
        return [argv[index] for index in range(argc.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(argv)


def executable_command(exe_path: str, command_args: str = "") -> list[str]:
    if not exe_path:
        raise ValueError("游戏可执行文件路径为空")
    return [os.path.normpath(exe_path), *split_command_args(command_args)]


def steam_run_uri(app_id: str) -> str:
    value = str(app_id or "").strip()
    if not value.isdigit():
        raise ValueError("Steam AppID 必须为数字")
    return f"steam://run/{value}"
