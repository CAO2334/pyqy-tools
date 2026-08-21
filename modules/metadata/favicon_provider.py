from __future__ import annotations

import os
import tempfile
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

from PyQt6.QtGui import QImage


HTML_LIMIT_BYTES = 512 * 1024
IMAGE_LIMIT_BYTES = 1024 * 1024
MAX_IMAGE_DIMENSION = 4096
FAVICON_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60
REQUEST_TIMEOUT = (3.05, 5.0)
MAX_REDIRECTS = 5


def _is_allowed_http_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except (TypeError, ValueError):
        return False
    return (
        parsed.scheme.lower() in {"http", "https"}
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
    )


def _site_root(url: str) -> str:
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))


def _parse_sizes(value: str) -> int:
    if not value:
        return 0
    if value.strip().lower() == "any":
        return MAX_IMAGE_DIMENSION
    best = 0
    for token in value.lower().split():
        try:
            width, height = token.split("x", 1)
            best = max(best, min(int(width), int(height)))
        except (TypeError, ValueError):
            continue
    return best


class _IconLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[int, int, str]] = []
        self.base_href = ""
        self._order = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        tag_name = tag.lower()
        values = {str(key).lower(): value or "" for key, value in attrs}
        if tag_name == "base" and not self.base_href:
            self.base_href = values.get("href", "").strip()
            return
        if tag_name != "link":
            return
        rel_tokens = {token.lower() for token in values.get("rel", "").split()}
        href = values.get("href", "").strip()
        if "icon" not in rel_tokens or not href:
            return
        self.links.append((_parse_sizes(values.get("sizes", "")), self._order, href))
        self._order += 1


def discover_favicon_candidates(html: str, page_url: str) -> list[str]:
    """Return standard HTML-declared icon URLs followed by /favicon.ico."""
    if not _is_allowed_http_url(page_url):
        return []

    parser = _IconLinkParser()
    try:
        parser.feed(html or "")
    except Exception:
        parser.links = []

    candidates: list[str] = []
    seen: set[str] = set()
    document_base = urljoin(page_url, parser.base_href) if parser.base_href else page_url
    for _size, _order, href in sorted(parser.links, key=lambda item: (-item[0], item[1])):
        absolute = urljoin(document_base, href)
        if _is_allowed_http_url(absolute) and absolute not in seen:
            candidates.append(absolute)
            seen.add(absolute)

    fallback = urljoin(_site_root(page_url), "/favicon.ico")
    if fallback not in seen:
        candidates.append(fallback)
    return candidates


def favicon_cache_is_fresh(
    path: str,
    *,
    now: float | None = None,
    ttl_seconds: int = FAVICON_CACHE_TTL_SECONDS,
) -> bool:
    if not path or not os.path.isfile(path):
        return False
    try:
        current = time.time() if now is None else now
        return current - os.path.getmtime(path) <= ttl_seconds
    except OSError:
        return False


def _read_limited(response, limit: int, stop_requested) -> bytes:
    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            declared_size = int(content_length)
        except (TypeError, ValueError):
            declared_size = None
        if declared_size is not None and declared_size > limit:
            raise ValueError("响应内容超过大小限制")

    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_content(chunk_size=16 * 1024):
        if stop_requested():
            raise InterruptedError
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            raise ValueError("响应内容超过大小限制")
        chunks.append(chunk)
    return b"".join(chunks)


def _download_bytes(session, url: str, limit: int, stop_requested) -> tuple[bytes, str, str]:
    if not _is_allowed_http_url(url):
        raise ValueError("仅支持不含凭据的 HTTP/HTTPS 地址")
    with session.get(
        url,
        timeout=REQUEST_TIMEOUT,
        allow_redirects=True,
        stream=True,
        headers={"User-Agent": "EtifTools/1.0 favicon fetcher"},
    ) as response:
        response.raise_for_status()
        final_url = response.url
        if not _is_allowed_http_url(final_url):
            raise ValueError("重定向到了不受支持的地址")
        content_type = response.headers.get("Content-Type", "")
        return _read_limited(response, limit, stop_requested), final_url, content_type


def _decode_html(data: bytes, content_type: str) -> str:
    charset = "utf-8"
    for part in content_type.split(";")[1:]:
        key, _, value = part.strip().partition("=")
        if key.lower() == "charset" and value:
            charset = value.strip("\"'")
            break
    try:
        return data.decode(charset, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def _save_png_atomically(image: QImage, save_path: str) -> None:
    directory = os.path.dirname(save_path)
    os.makedirs(directory, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(prefix=".favicon-", suffix=".png", dir=directory)
    os.close(fd)
    try:
        if not image.save(temporary_path, "PNG"):
            raise ValueError("无法编码 favicon")
        os.replace(temporary_path, save_path)
    finally:
        if os.path.exists(temporary_path):
            try:
                os.remove(temporary_path)
            except OSError:
                pass


def fetch_favicon_png(page_url: str, save_path: str, stop_requested=lambda: False) -> str:
    """Fetch a site's declared favicon, validate it, and atomically cache it as PNG."""
    import requests

    if not _is_allowed_http_url(page_url):
        raise ValueError("书签网址无效")

    session = requests.Session()
    session.max_redirects = MAX_REDIRECTS
    try:
        root_url = _site_root(page_url)
        html = ""
        resolved_page_url = root_url
        if not stop_requested():
            try:
                html_bytes, resolved_page_url, content_type = _download_bytes(
                    session, root_url, HTML_LIMIT_BYTES, stop_requested
                )
                html = _decode_html(html_bytes, content_type)
            except InterruptedError:
                raise
            except Exception:
                html = ""

        for icon_url in discover_favicon_candidates(html, resolved_page_url):
            if stop_requested():
                raise InterruptedError
            try:
                data, final_url, _content_type = _download_bytes(
                    session, icon_url, IMAGE_LIMIT_BYTES, stop_requested
                )
                image = QImage.fromData(data)
                if (
                    image.isNull()
                    or image.width() <= 0
                    or image.height() <= 0
                    or image.width() > MAX_IMAGE_DIMENSION
                    or image.height() > MAX_IMAGE_DIMENSION
                ):
                    continue
                _save_png_atomically(image, save_path)
                return final_url
            except InterruptedError:
                raise
            except Exception:
                continue
    finally:
        session.close()

    raise ValueError("站点未提供可用的 favicon")
