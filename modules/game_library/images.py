"""Validated, bounded and atomic remote image caching."""

from __future__ import annotations

import os
import tempfile
import urllib.request
from typing import Callable, Optional


_MAGIC_PREFIXES = (
    b"\xff\xd8\xff",          # JPEG
    b"\x89PNG\r\n\x1a\n",     # PNG
    b"GIF87a",
    b"GIF89a",
)


def _looks_like_image(value: bytes) -> bool:
    return (
        any(value.startswith(prefix) for prefix in _MAGIC_PREFIXES)
        or (value.startswith(b"RIFF") and value[8:12] == b"WEBP")
    )


def download_image(
    url: str,
    save_path: str,
    *,
    timeout: float = 20.0,
    max_bytes: int = 20 * 1024 * 1024,
    cancelled: Optional[Callable[[], bool]] = None,
) -> str:
    if not url or not save_path:
        return ""
    directory = os.path.dirname(os.path.abspath(save_path))
    os.makedirs(directory, exist_ok=True)
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "image/*",
            "User-Agent": "PotatoToolbox/2.0 (image cache)",
        },
    )
    fd, temporary = tempfile.mkstemp(prefix=".image-", suffix=".tmp", dir=directory)
    total = 0
    first = b""
    try:
        with os.fdopen(fd, "wb") as output, urllib.request.urlopen(request, timeout=timeout) as response:
            content_type = str(response.headers.get("Content-Type") or "").casefold()
            if content_type and not content_type.startswith("image/"):
                return ""
            while True:
                if cancelled and cancelled():
                    return ""
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                if not first:
                    first = chunk[:16]
                total += len(chunk)
                if total > max_bytes:
                    return ""
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if total < 64 or not _looks_like_image(first):
            return ""
        os.replace(temporary, save_path)
        return save_path
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
