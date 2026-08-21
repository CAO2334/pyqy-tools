import asyncio
import os
import sys
import tempfile
import types
import unittest


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Signal:
    def connect(self, *_args, **_kwargs):
        return None

    def emit(self, *_args, **_kwargs):
        return None


class _Thread:
    def __init__(self, *_args, **_kwargs):
        pass

    def start(self):
        return None


def install_dependency_stubs():
    if "PyQt6.QtCore" not in sys.modules:
        pyqt6 = types.ModuleType("PyQt6")
        qtcore = types.ModuleType("PyQt6.QtCore")
        qtcore.QThread = _Thread
        qtcore.pyqtSignal = lambda *_args, **_kwargs: _Signal()
        sys.modules["PyQt6"] = pyqt6
        sys.modules["PyQt6.QtCore"] = qtcore

    if "aiohttp" not in sys.modules:
        aiohttp = types.ModuleType("aiohttp")

        class ClientTimeout:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        class ClientSession:
            pass

        class ClientError(Exception):
            pass

        aiohttp.ClientTimeout = ClientTimeout
        aiohttp.ClientSession = ClientSession
        aiohttp.ClientError = ClientError
        sys.modules["aiohttp"] = aiohttp

    package = sys.modules.get("modules")
    if package is None:
        package = types.ModuleType("modules")
        package.__path__ = [os.path.join(PROJECT_ROOT, "modules")]
        sys.modules["modules"] = package


install_dependency_stubs()

from modules.metadata.bangumi import BangumiFetcher
from modules.metadata.local import LocalFetcher
from modules.metadata.manager import MetadataManager
from modules.metadata.models import GameCharacter, GameMetadata
from modules.metadata.vndb import VndbFetcher
from modules.metadata.ymgal import YmgalFetcher


class MetadataModelTests(unittest.TestCase):
    def test_round_trip_keeps_multi_source_fields(self):
        metadata = GameMetadata(
            source="Bangumi",
            source_id="42",
            title="Original",
            title_cn="中文",
            cover_url="cover.jpg",
            developer="Studio",
            release_date="2024-01-01",
            summary="Summary",
            score=8.2,
            media_kind="visual_novel",
            source_refs={"bangumi": "42", "vndb": "v42"},
            scores={
                "bangumi": {"score": 8.2, "votes": 100},
                "vndb": {"score": 8.0, "votes": 80},
            },
            platforms=["win"],
            languages=["ja", "zh-Hans"],
            characters=[
                GameCharacter(
                    name="Alice",
                    source="vndb",
                    source_id="c1",
                    source_refs={"vndb": "c1"},
                )
            ],
        )

        restored = GameMetadata.from_dict(metadata.to_dict())

        self.assertEqual(restored.source_refs["vndb"], "v42")
        self.assertEqual(restored.scores["bangumi"]["votes"], 100)
        self.assertEqual(restored.characters[0].source_refs["vndb"], "c1")
        self.assertEqual(restored.platforms, ["win"])


class AdapterMappingTests(unittest.TestCase):
    def test_bangumi_game_is_kept_as_visual_novel_when_requested(self):
        fetcher = BangumiFetcher()
        metadata = fetcher._map_subject_to_metadata(
            {
                "id": 100,
                "type": 4,
                "name": "Game",
                "name_cn": "游戏",
                "date": "2025-02-03",
                "rating": {"score": 7.8, "total": 321},
                "tags": [{"name": "ADV", "count": 20}],
                "infobox": [
                    {"key": "开发", "value": "Studio"},
                    {"key": "平台", "value": "Windows / Switch"},
                ],
            },
            requested_kind="visual_novel",
        )

        self.assertEqual(metadata.media_kind, "visual_novel")
        self.assertEqual(metadata.source_refs, {"bangumi": "100"})
        self.assertEqual(metadata.developer, "Studio")
        self.assertEqual(metadata.platforms, ["Windows", "Switch"])
        self.assertEqual(metadata.scores["bangumi"]["votes"], 321)

    def test_vndb_mapping_keeps_independent_score_and_relations(self):
        fetcher = VndbFetcher()
        metadata = fetcher._map_to_metadata({
            "id": "v17",
            "title": "VN",
            "alttitle": "视觉小说",
            "aliases": ["Alias"],
            "rating": 83,
            "votecount": 1200,
            "platforms": ["win"],
            "languages": ["ja"],
            "developers": [{"name": "Dev"}],
            "tags": [{"id": "g1", "name": "Romance", "rating": 2.8, "spoiler": 0}],
            "relations": [{
                "id": "v18",
                "title": "Sequel",
                "relation": "seq",
                "relation_official": True,
            }],
        })

        self.assertEqual(metadata.score, 8.3)
        self.assertEqual(metadata.scores["vndb"]["votes"], 1200)
        self.assertEqual(metadata.relations[0]["id"], "v18")
        self.assertEqual(metadata.aliases, ["Alias"])

    def test_ymgal_character_uses_cid_and_pid_mappings(self):
        fetcher = YmgalFetcher()
        characters = fetcher._map_characters(
            [{"cid": "9007199254740993", "cvId": "7", "characterPosition": 1}],
            {
                "9007199254740993": {
                    "name": "Alice",
                    "chineseName": "爱丽丝",
                    "mainImg": "alice.jpg",
                }
            },
            {"7": {"name": "Voice Actor"}},
        )

        self.assertEqual(characters[0].name, "爱丽丝")
        self.assertEqual(characters[0].cv, "Voice Actor")
        self.assertEqual(characters[0].role, "main")
        self.assertEqual(characters[0].source_id, "9007199254740993")


class LocalMetadataTests(unittest.TestCase):
    def test_local_cache_uses_source_qualified_ids(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fetcher = LocalFetcher(
                data_path=os.path.join(temp_dir, "metadata_records.jsonl")
            )
            bangumi = GameMetadata(
                source="Bangumi",
                source_id="123",
                title="Shared",
                cover_url="",
                developer="",
                release_date="",
                summary="Bangumi",
                score=0,
                media_kind="visual_novel",
            )
            ymgal = GameMetadata(
                source="Ymgal",
                source_id="123",
                title="Shared",
                cover_url="",
                developer="",
                release_date="",
                summary="Ymgal",
                score=0,
                media_kind="visual_novel",
            )

            asyncio.run(fetcher.upsert(bangumi))
            asyncio.run(fetcher.upsert(ymgal))
            results = asyncio.run(fetcher.search("Shared", "visual_novel"))

            self.assertEqual(len(results), 2)
            self.assertEqual(
                asyncio.run(fetcher.get_details("bangumi:123")).summary,
                "Bangumi",
            )
            self.assertEqual(
                asyncio.run(fetcher.get_details("ymgal:123")).summary,
                "Ymgal",
            )

    def test_merge_keeps_scores_and_source_references(self):
        first = GameMetadata(
            source="Bangumi",
            source_id="1",
            title="作品",
            cover_url="",
            developer="",
            release_date="2024",
            summary="",
            score=7,
            source_refs={"bangumi": "1"},
            scores={"bangumi": {"score": 7}},
        )
        second = GameMetadata(
            source="VNDB",
            source_id="v1",
            title="作品",
            cover_url="cover.jpg",
            developer="Dev",
            release_date="2024",
            summary="Details",
            score=8,
            source_refs={"vndb": "v1"},
            scores={"vndb": {"score": 8}},
        )

        merged = MetadataManager.merge_records([first, second], "Bangumi")

        self.assertEqual(merged.source, "Bangumi")
        self.assertEqual(merged.source_refs["vndb"], "v1")
        self.assertIn("vndb", merged.scores)
        self.assertEqual(merged.summary, "Details")
        self.assertEqual(merged.cover_url, "cover.jpg")

    def test_grouping_uses_aliases_but_rejects_different_years(self):
        first = GameMetadata(
            source="Bangumi",
            source_id="1",
            title="Romanized Title",
            title_cn="中文标题",
            cover_url="",
            developer="Dev",
            release_date="2024-01-01",
            summary="",
            score=0,
        )
        second = GameMetadata(
            source="VNDB",
            source_id="v1",
            title="Original Title",
            cover_url="",
            developer="Dev",
            release_date="2024",
            summary="",
            score=0,
            aliases=["中文标题"],
        )
        third = GameMetadata(
            source="Ymgal",
            source_id="2",
            title="Original Title",
            cover_url="",
            developer="Dev",
            release_date="2020",
            summary="",
            score=0,
            aliases=["中文标题"],
        )
        manager = object.__new__(MetadataManager)

        groups = manager.group_results([first, second, third])

        self.assertEqual(sorted(len(group) for group in groups.values()), [1, 2])

    def test_get_details_many_deduplicates_sources_and_keeps_successes(self):
        manager = object.__new__(MetadataManager)

        async def fake_get_details(_manager, source, source_id, media_kind):
            if source == "Ymgal":
                return None
            return GameMetadata(
                source=source,
                source_id=source_id,
                title=f"{source} title",
                cover_url="",
                developer="",
                release_date="",
                summary="",
                score=0,
                media_kind=media_kind,
            )

        manager.get_details = types.MethodType(fake_get_details, manager)
        records = [
            GameMetadata(
                source="Bangumi",
                source_id="1",
                title="Work",
                cover_url="",
                developer="",
                release_date="",
                summary="",
                score=0,
            ),
            GameMetadata(
                source="Bangumi",
                source_id="1",
                title="Duplicate",
                cover_url="",
                developer="",
                release_date="",
                summary="",
                score=0,
            ),
            GameMetadata(
                source="VNDB",
                source_id="v1",
                title="Work",
                cover_url="",
                developer="",
                release_date="",
                summary="",
                score=0,
            ),
            GameMetadata(
                source="Ymgal",
                source_id="2",
                title="Work",
                cover_url="",
                developer="",
                release_date="",
                summary="",
                score=0,
            ),
        ]

        results = asyncio.run(manager.get_details_many(records))

        self.assertEqual(
            [(record.source, record.source_id) for record in results],
            [("Bangumi", "1"), ("VNDB", "v1")],
        )

    def test_refresh_merge_honors_saved_field_sources(self):
        bangumi = GameMetadata(
            source="Bangumi",
            source_id="1",
            title="Bangumi title",
            cover_url="bangumi.jpg",
            developer="",
            release_date="",
            summary="Bangumi summary",
            score=0,
        )
        vndb = GameMetadata(
            source="VNDB",
            source_id="v1",
            title="VNDB title",
            cover_url="vndb.jpg",
            developer="Studio",
            release_date="",
            summary="VNDB summary",
            score=0,
        )

        merged = MetadataManager.merge_records_with_preferences(
            [bangumi, vndb],
            {"summary": "vndb", "cover_url": "bangumi"},
            "Bangumi",
        )

        self.assertEqual(merged.summary, "VNDB summary")
        self.assertEqual(merged.cover_url, "bangumi.jpg")
        self.assertEqual(merged.field_sources["summary"], "vndb")

    def test_offline_search_only_calls_local_source(self):
        manager = object.__new__(MetadataManager)
        calls = []

        class Fetcher:
            capabilities = types.SimpleNamespace(media_kinds=("visual_novel",))
            last_error = ""

            async def search(self, keyword, media_kind, source_filter="全部"):
                calls.append((keyword, media_kind))
                return []

        manager.sources = {
            "Bangumi": Fetcher(),
            "Ymgal": Fetcher(),
            "VNDB": Fetcher(),
            "Local": Fetcher(),
        }
        manager.source_status = {}
        manager.last_groups = {}
        manager._search_records = {}
        manager.offline_mode = True
        manager.local = manager.sources["Local"]

        asyncio.run(manager.search_all("Work", media_kind="visual_novel"))

        self.assertEqual(calls, [("Work", "visual_novel")])
        self.assertEqual(manager.source_status["Bangumi"], "离线模式：未访问网络")


if __name__ == "__main__":
    unittest.main()
