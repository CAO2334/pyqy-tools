import asyncio
import os
import tempfile
import threading
import unittest
from unittest import mock

try:
    from tests.test_metadata_multisource import install_dependency_stubs
except ImportError:
    from test_metadata_multisource import install_dependency_stubs


install_dependency_stubs()

from modules.metadata.bangumi import BangumiFetcher
from modules.metadata.http import (
    MetadataHttpClient,
    MetadataHttpError,
    reset_cancel_event,
    set_cancel_event,
)
from modules.metadata.vndb import VndbFetcher
from modules.metadata.ymgal import YmgalFetcher


class FakeResponse:
    def __init__(self, status, data=None, text="", headers=None):
        self.status = status
        self._data = data
        self._text = text
        self.headers = headers or {}
        self.reason = text or "error"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def json(self, content_type=None):
        return self._data

    async def text(self):
        return self._text


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        return self.responses.pop(0)


class AsyncSessionContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class HttpPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_429_and_5xx_are_retried(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            client = MetadataHttpClient(
                "Test",
                retries=2,
                cache_dir=temp_dir,
            )
            client._sleep = mock.AsyncMock()
            session = FakeSession([
                FakeResponse(429, text="slow down", headers={"Retry-After": "0"}),
                FakeResponse(503, text="temporary"),
                FakeResponse(200, data={"ok": True}),
            ])

            result = await client.request_json(session, "GET", "https://example.test")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(session.requests), 3)
        self.assertEqual(client._sleep.await_count, 2)

    async def test_get_cache_uses_etag_when_entry_expires(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            client = MetadataHttpClient("Test", retries=0, cache_dir=temp_dir)
            first = FakeSession([
                FakeResponse(200, {"version": 1}, headers={"ETag": '"abc"'}),
            ])
            result = await client.request_json(
                first,
                "GET",
                "https://example.test/item",
                cache_ttl=0.001,
            )
            await asyncio.sleep(0.01)
            second = FakeSession([FakeResponse(304)])
            cached = await client.request_json(
                second,
                "GET",
                "https://example.test/item",
                cache_ttl=0.001,
            )

        self.assertEqual(result, cached)
        self.assertEqual(
            second.requests[0][2]["headers"]["If-None-Match"],
            '"abc"',
        )

    async def test_bound_cancel_event_stops_request_before_network(self):
        event = threading.Event()
        event.set()
        token = set_cancel_event(event)
        try:
            client = MetadataHttpClient("Test", retries=0)
            with self.assertRaises(asyncio.CancelledError):
                await client.request_json(
                    FakeSession([FakeResponse(200, {})]),
                    "GET",
                    "https://example.test",
                )
        finally:
            reset_cancel_event(token)


class AdapterContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_bangumi_search_uses_subject_type_filter_and_paging_params(self):
        fetcher = BangumiFetcher()
        calls = []

        async def fake_request(_session, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return {"data": []}

        fetcher.http.request_json = fake_request
        with mock.patch(
            "modules.metadata.bangumi.aiohttp.ClientSession",
            return_value=AsyncSessionContext(),
        ):
            await fetcher.search("作品", media_kind="visual_novel")

        method, url, kwargs = calls[0]
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith("/search/subjects"))
        self.assertEqual(kwargs["params"], {"limit": 20, "offset": 0})
        self.assertEqual(kwargs["json"]["filter"]["type"], [4])
        self.assertEqual(kwargs["json"]["sort"], "match")

    async def test_vndb_follows_more_flag_and_increments_page(self):
        fetcher = VndbFetcher()
        pages = []

        async def fake_request(_session, _method, _url, **kwargs):
            page = kwargs["json"]["page"]
            pages.append(page)
            return {
                "results": [{"id": f"v{page}", "title": f"Page {page}"}],
                "more": page == 1,
            }

        fetcher.http.request_json = fake_request
        rows = await fetcher._fetch_all_pages(
            object(),
            "/vn",
            {"filters": ["search", "=", "x"], "fields": "id", "page": 1},
            cache_ttl=60,
        )

        self.assertEqual(pages, [1, 2])
        self.assertEqual([row["id"] for row in rows], ["v1", "v2"])

    async def test_ymgal_reauthenticates_once_after_401(self):
        fetcher = YmgalFetcher()
        fetcher._access_token = "expired"
        fetcher._token_expiry = 9999999999
        headers_calls = []
        request_calls = []

        async def fake_headers(_session, force_refresh=False):
            headers_calls.append(force_refresh)
            return {
                "Authorization": "Bearer fresh" if force_refresh else "Bearer expired",
                "version": "1",
            }

        async def fake_request(_session, _method, _url, **kwargs):
            request_calls.append(kwargs["headers"]["Authorization"])
            if len(request_calls) == 1:
                raise MetadataHttpError("Ymgal", 401, "expired")
            return {"success": True, "data": {}}

        fetcher._headers = fake_headers
        fetcher.http.request_json = fake_request
        result = await fetcher._authorized_get(
            object(),
            "/open/archive",
            {"gid": "1"},
        )

        self.assertEqual(result["success"], True)
        self.assertEqual(headers_calls, [False, True])
        self.assertEqual(request_calls, ["Bearer expired", "Bearer fresh"])


if __name__ == "__main__":
    unittest.main()
