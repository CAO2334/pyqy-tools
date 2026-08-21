import asyncio
import os
import sys
import tempfile
import types
import unittest


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

RUN_LIVE_TESTS = os.environ.get("RUN_METADATA_LIVE_TESTS") == "1"
try:
    if RUN_LIVE_TESTS:
        import aiohttp  # noqa: F401
        try:
            from PyQt6.QtCore import QThread  # noqa: F401
        except ImportError:
            pyqt6 = types.ModuleType("PyQt6")
            qtcore = types.ModuleType("PyQt6.QtCore")

            class QThread:
                pass

            class Signal:
                def connect(self, *_args, **_kwargs):
                    return None

                def emit(self, *_args, **_kwargs):
                    return None

            qtcore.QThread = QThread
            qtcore.pyqtSignal = lambda *_args, **_kwargs: Signal()
            sys.modules["PyQt6"] = pyqt6
            sys.modules["PyQt6.QtCore"] = qtcore
        from modules.metadata.bangumi import BangumiFetcher
        from modules.metadata.http import MetadataResponseCache
        from modules.metadata.vndb import VndbFetcher
        from modules.metadata.ymgal import YmgalFetcher
        LIVE_DEPS_AVAILABLE = True
    else:
        LIVE_DEPS_AVAILABLE = False
except ImportError:
    LIVE_DEPS_AVAILABLE = False


@unittest.skipUnless(
    RUN_LIVE_TESTS and LIVE_DEPS_AVAILABLE,
    "设置 RUN_METADATA_LIVE_TESTS=1 后运行真实接口冒烟测试",
)
class MetadataLiveSmokeTests(unittest.TestCase):
    def _assert_search_and_details(self, fetcher, source):
        with tempfile.TemporaryDirectory() as temp_dir:
            fetcher.http.cache = MetadataResponseCache(source, temp_dir)
            results = asyncio.run(
                fetcher.search("CLANNAD", media_kind="visual_novel")
            )
            self.assertTrue(results, getattr(fetcher, "last_error", ""))
            details = asyncio.run(
                fetcher.get_details(
                    results[0].source_id,
                    media_kind="visual_novel",
                )
            )
        self.assertTrue(details.title)
        self.assertEqual(details.source_id, results[0].source_id)

    def test_bangumi_search(self):
        self._assert_search_and_details(BangumiFetcher(), "Bangumi")

    def test_vndb_search(self):
        self._assert_search_and_details(VndbFetcher(), "VNDB")

    def test_ymgal_search(self):
        self._assert_search_and_details(YmgalFetcher(), "Ymgal")


if __name__ == "__main__":
    unittest.main()
