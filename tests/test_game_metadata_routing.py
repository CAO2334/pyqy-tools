import asyncio
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

try:
    from modules.metadata.base import SourceCapabilities
    from modules.metadata.manager import MetadataManager
    from modules.metadata.models import GameMetadata
except ImportError:
    MetadataManager = None


def _record(source):
    return GameMetadata(
        source=source,
        source_id=f"{source}-1",
        title="Example",
        cover_url="",
        developer="",
        release_date="",
        summary="",
        score=0,
        media_kind="game",
    )


@unittest.skipIf(MetadataManager is None, "metadata dependencies are unavailable")
class GameMetadataRoutingTests(unittest.TestCase):
    def test_general_games_use_steam_bangumi_and_local_not_vn_sources(self):
        calls = []

        class Fetcher:
            def __init__(self, name, kinds):
                self.name = name
                self.capabilities = SourceCapabilities(media_kinds=kinds)
                self.last_error = ""

            async def search(self, keyword, media_kind):
                calls.append((self.name, media_kind))
                return [_record(self.name)]

        with tempfile.TemporaryDirectory() as directory:
            manager = MetadataManager(directory)
            manager.sources = {
                "Steam": Fetcher("Steam", ("game",)),
                "Bangumi": Fetcher("Bangumi", ("game", "visual_novel")),
                "VNDB": Fetcher("VNDB", ("visual_novel",)),
                "Ymgal": Fetcher("Ymgal", ("visual_novel",)),
                "Local": Fetcher("Local", ("game", "visual_novel")),
            }
            rows = asyncio.run(manager.search_all("Example", media_kind="game"))
        self.assertEqual(
            {name for name, _kind in calls},
            {"Steam", "Bangumi", "Local"},
        )
        self.assertEqual({row.source for row in rows}, {"Steam", "Bangumi", "Local"})

    def test_offline_mode_only_queries_local_snapshots(self):
        source_filters = []

        class Local:
            capabilities = SourceCapabilities(media_kinds=("game", "visual_novel"))

            async def search(self, keyword, media_kind, source_filter):
                source_filters.append(source_filter)
                return [_record("Local")]

        with tempfile.TemporaryDirectory() as directory:
            manager = MetadataManager(directory)
            manager.local = Local()
            manager.set_offline_mode(True)
            rows = asyncio.run(
                manager.search_all(
                    "Example",
                    source_filter="Bangumi",
                    media_kind="game",
                )
            )
        self.assertEqual([row.source for row in rows], ["Local"])
        self.assertEqual(source_filters, ["Bangumi"])
        self.assertIn("未访问网络", manager.source_status["Steam"])


if __name__ == "__main__":
    unittest.main()
