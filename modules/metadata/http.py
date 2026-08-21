import asyncio
import contextvars
import hashlib
import json
import os
import random
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

import aiohttp

from ..config_manager import CACHE_DIR, get_proxy_config


_CURRENT_CANCEL_EVENT = contextvars.ContextVar(
    "metadata_cancel_event",
    default=None,
)


def set_cancel_event(cancel_event):
    """Bind a worker cancellation event to the current async context."""
    return _CURRENT_CANCEL_EVENT.set(cancel_event)


def reset_cancel_event(token):
    _CURRENT_CANCEL_EVENT.reset(token)


@dataclass
class MetadataHttpError(RuntimeError):
    source: str
    status: int
    message: str
    retryable: bool = False
    retry_after: float = 0.0

    def __str__(self) -> str:
        status = f"HTTP {self.status}" if self.status else "网络错误"
        return f"{self.source}: {status} - {self.message}"


class MetadataResponseCache:
    """Small JSON response cache shared by metadata adapters."""

    def __init__(self, source: str, cache_dir: Optional[str] = None):
        safe_source = "".join(
            char if char.isalnum() else "_"
            for char in str(source or "metadata").casefold()
        )
        self.cache_dir = cache_dir or os.path.join(
            CACHE_DIR,
            "metadata_http",
            safe_source,
        )
        self._lock = threading.Lock()

    @staticmethod
    def build_key(method: str, url: str, kwargs: Dict[str, Any]) -> str:
        identity = {
            "method": str(method).upper(),
            "url": str(url),
            "params": kwargs.get("params"),
            "json": kwargs.get("json"),
        }
        raw = json.dumps(
            identity,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _path(self, key: str) -> str:
        return os.path.join(self.cache_dir, f"{key}.json")

    def load(self, key: str) -> Optional[Dict[str, Any]]:
        path = self._path(key)
        try:
            with self._lock, open(path, "r", encoding="utf-8") as handle:
                value = json.load(handle)
            return value if isinstance(value, dict) else None
        except (OSError, ValueError, TypeError):
            return None

    def save(
        self,
        key: str,
        *,
        status: int,
        data: Any,
        message: str = "",
        etag: str = "",
        last_modified: str = "",
    ):
        os.makedirs(self.cache_dir, exist_ok=True)
        path = self._path(key)
        temp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        payload = {
            "status": int(status or 0),
            "data": data,
            "message": str(message or ""),
            "etag": str(etag or ""),
            "last_modified": str(last_modified or ""),
            "fetched_at": time.time(),
        }
        try:
            with self._lock:
                with open(temp_path, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False)
                os.replace(temp_path, path)
        finally:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass

    def touch(self, key: str, entry: Dict[str, Any]):
        self.save(
            key,
            status=int(entry.get("status", 200) or 200),
            data=entry.get("data"),
            message=entry.get("message", ""),
            etag=entry.get("etag", ""),
            last_modified=entry.get("last_modified", ""),
        )


class AsyncRateLimiter:
    """Small per-source limiter; callers can reuse one instance across requests."""

    def __init__(self, minimum_interval: float = 0.0):
        self.minimum_interval = max(0.0, float(minimum_interval))
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    async def wait(self):
        if not self.minimum_interval:
            return
        async with self._lock:
            loop = asyncio.get_running_loop()
            remaining = self.minimum_interval - (loop.time() - self._last_request)
            if remaining > 0:
                await asyncio.sleep(remaining)
            self._last_request = loop.time()


class MetadataHttpClient:
    def __init__(
        self,
        source: str,
        *,
        minimum_interval: float = 0.0,
        retries: int = 2,
        timeout_seconds: float = 18.0,
        cache_dir: Optional[str] = None,
    ):
        self.source = source
        self.retries = max(0, retries)
        self.timeout = aiohttp.ClientTimeout(
            total=timeout_seconds,
            connect=min(8.0, timeout_seconds),
            sock_read=timeout_seconds,
        )
        self.limiter = AsyncRateLimiter(minimum_interval)
        self.cache = MetadataResponseCache(source, cache_dir)

    @staticmethod
    def _proxy_url() -> Optional[str]:
        proxies = get_proxy_config() or {}
        return proxies.get("https") or proxies.get("http")

    @staticmethod
    def _raise_if_cancelled():
        cancel_event = _CURRENT_CANCEL_EVENT.get()
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("元数据请求已取消")

    async def _await_or_cancel(self, awaitable):
        cancel_event = _CURRENT_CANCEL_EVENT.get()
        if cancel_event is None:
            return await awaitable
        task = asyncio.create_task(awaitable)
        while not task.done():
            if cancel_event.is_set():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise asyncio.CancelledError("元数据请求已取消")
            await asyncio.wait({task}, timeout=0.1)
        return await task

    async def _sleep(self, delay: float):
        if delay <= 0:
            return
        await self._await_or_cancel(asyncio.sleep(delay))

    async def request_json(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: str,
        *,
        expected_status: int = 200,
        cache_ttl: float = 0.0,
        negative_ttl: float = 0.0,
        **kwargs,
    ) -> Any:
        self._raise_if_cancelled()
        method = str(method or "GET").upper()
        cache_key = self.cache.build_key(method, url, kwargs)
        cached = self.cache.load(cache_key) if (cache_ttl or negative_ttl) else None
        cached_age = (
            max(0.0, time.time() - float(cached.get("fetched_at", 0) or 0))
            if cached else None
        )
        if cached and int(cached.get("status", 0) or 0) == expected_status:
            if cache_ttl > 0 and cached_age is not None and cached_age <= cache_ttl:
                return cached.get("data")
        elif cached and negative_ttl > 0:
            if cached_age is not None and cached_age <= negative_ttl:
                raise MetadataHttpError(
                    self.source,
                    int(cached.get("status", 0) or 0),
                    cached.get("message") or "缓存的无结果响应",
                    False,
                )

        request_kwargs = dict(kwargs)
        request_headers = dict(request_kwargs.get("headers") or {})
        if cached and method == "GET":
            if cached.get("etag"):
                request_headers.setdefault("If-None-Match", cached["etag"])
            if cached.get("last_modified"):
                request_headers.setdefault(
                    "If-Modified-Since",
                    cached["last_modified"],
                )
        if request_headers:
            request_kwargs["headers"] = request_headers

        last_error: Optional[Exception] = None
        proxy = self._proxy_url()
        if proxy and "proxy" not in request_kwargs:
            request_kwargs["proxy"] = proxy

        for attempt in range(self.retries + 1):
            self._raise_if_cancelled()
            await self.limiter.wait()
            self._raise_if_cancelled()

            async def perform_request():
                async with session.request(
                    method,
                    url,
                    timeout=self.timeout,
                    **request_kwargs,
                ) as response:
                    headers = getattr(response, "headers", {}) or {}
                    if response.status == expected_status:
                        data = await response.json(content_type=None)
                        if cache_ttl > 0:
                            self.cache.save(
                                cache_key,
                                status=response.status,
                                data=data,
                                etag=headers.get("ETag", ""),
                                last_modified=headers.get("Last-Modified", ""),
                            )
                        return data
                    if response.status == 304 and cached:
                        self.cache.touch(cache_key, cached)
                        return cached.get("data")

                    body = (await response.text())[:500]
                    retryable = response.status == 429 or response.status >= 500
                    if negative_ttl > 0 and response.status in {400, 404, 410}:
                        self.cache.save(
                            cache_key,
                            status=response.status,
                            data=None,
                            message=body or getattr(response, "reason", ""),
                        )
                    retry_after = headers.get("Retry-After", "")
                    try:
                        retry_after = float(retry_after) if retry_after else 0.0
                    except (TypeError, ValueError):
                        retry_after = 0.0
                    raise MetadataHttpError(
                        self.source,
                        response.status,
                        body or getattr(response, "reason", "未知错误"),
                        retryable,
                        retry_after,
                    )

            try:
                return await self._await_or_cancel(perform_request())
            except asyncio.CancelledError:
                raise
            except MetadataHttpError as error:
                if not error.retryable or attempt >= self.retries:
                    raise
                await self._sleep(
                    max(
                        error.retry_after,
                        (2 ** attempt) + random.random() * 0.25,
                    )
                )
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt >= self.retries:
                    raise MetadataHttpError(
                        self.source,
                        0,
                        str(error) or error.__class__.__name__,
                        True,
                    ) from error
                await self._sleep((2 ** attempt) + random.random() * 0.25)

        raise MetadataHttpError(self.source, 0, str(last_error or "未知错误"), True)
