"""Small, guarded gateway for opening local paths through Windows Shell.

Keeping this in one place makes it possible to debounce shell requests and to
fall back without repeatedly launching Explorer when the first request was
accepted but the shell is busy.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Optional

class ShellGateway:
    _lock = threading.Lock()
    _last_request: dict[tuple[str, bool], float] = {}
    _min_interval = 0.8

    @classmethod
    def _normalize(cls, path: str) -> Optional[str]:
        text = str(path or "").strip().strip('"')
        if not text:
            return None
        normalized = os.path.normpath(os.path.abspath(text))
        return normalized if os.path.exists(normalized) else None

    @classmethod
    def _allow_request(cls, path: str, select: bool) -> bool:
        key = (path.casefold(), bool(select))
        now = time.monotonic()
        with cls._lock:
            previous = cls._last_request.get(key, 0.0)
            if now - previous < cls._min_interval:
                return False
            cls._last_request[key] = now
            # Bound the cache so repeated scans cannot retain arbitrary paths.
            if len(cls._last_request) > 256:
                cutoff = now - max(5.0, cls._min_interval * 8)
                cls._last_request = {
                    item: stamp
                    for item, stamp in cls._last_request.items()
                    if stamp >= cutoff
                }
        return True

    @classmethod
    def reveal(cls, path: str, *, select: bool = True) -> bool:
        if os.environ.get("APP_SAFE_MODE") == "1":
            return False
        normalized = cls._normalize(path)
        if normalized is None or not cls._allow_request(normalized, select):
            return False

        if os.name == "nt":
            from PyQt6.QtCore import QProcess

            args = ["/select,", normalized] if select else [normalized]
            try:
                launched = bool(QProcess.startDetached("explorer.exe", args))
            except (OSError, RuntimeError, TypeError):
                launched = False
            if launched:
                return True
            # Only fall back when process creation itself failed.  Do not issue
            # a second request after Explorer accepted the first one.
            if select:
                folder = os.path.dirname(normalized)
                try:
                    return bool(QProcess.startDetached("explorer.exe", [folder]))
                except (OSError, RuntimeError, TypeError):
                    return False
            return False

        target = normalized if os.path.isdir(normalized) else os.path.dirname(normalized)
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices

        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(target)))

    @classmethod
    def open_folder(cls, path: str) -> bool:
        return cls.reveal(path, select=False)


__all__ = ["ShellGateway"]
