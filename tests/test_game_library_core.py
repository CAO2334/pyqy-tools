import json
import os
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from modules.game_library.launcher import executable_command, steam_run_uri
from modules.game_library.metadata_merge import apply_metadata
from modules.game_library.models import Game
from modules.game_library.repository import GameLibraryConfig, GameRepository
from modules.metadata.models import GameMetadata


class GameLibraryCoreTests(unittest.TestCase):
    def test_old_record_migrates_to_multisource_model(self):
        game = Game.from_dict({
            "id": "old",
            "title": "Example",
            "exe_path": r"C:\Games\Example\game.exe",
            "source": "VNDB",
            "scraped_id": "v17",
            "steam_app_id": "480",
        })
        self.assertEqual(game.source_refs["vndb"], "v17")
        self.assertEqual(game.source_refs["steam"], "480")
        self.assertEqual(game.media_kind, "game")
        self.assertEqual(game.schema_version, 2)

    def test_repository_reads_legacy_list_and_writes_versioned_envelope(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "games.json")
            with open(path, "w", encoding="utf-8") as stream:
                json.dump([{"title": "Legacy", "exe_path": "legacy.exe"}], stream)
            repository = GameRepository(path)
            games = repository.load()
            self.assertEqual([game.title for game in games], ["Legacy"])
            repository.save(games)
            with open(path, "r", encoding="utf-8") as stream:
                payload = json.load(stream)
            self.assertEqual(payload["schema_version"], 2)
            self.assertEqual(payload["games"][0]["schema_version"], 2)
            self.assertTrue(os.path.exists(f"{path}.bak"))

    def test_repository_recovers_from_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "games.json")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write("{broken")
            with open(f"{path}.bak", "w", encoding="utf-8") as stream:
                json.dump([{"title": "Recovered", "exe_path": "ok.exe"}], stream)
            repository = GameRepository(path)
            games = repository.load()
            self.assertTrue(repository.recovered_from_backup)
            self.assertEqual(games[0].title, "Recovered")

    def test_empty_metadata_does_not_destroy_user_data(self):
        game = Game(
            "Old title",
            "game.exe",
            tags=["用户标签"],
            characters=[{"name": "角色"}],
            description="用户简介",
        )
        meta = GameMetadata(
            source="Bangumi",
            source_id="42",
            title="New title",
            cover_url="",
            developer="",
            release_date="",
            score=0,
            source_refs={"bangumi": "42", "vndb": "v42"},
            tags=[],
            characters=[],
            summary="",
        )
        changed = apply_metadata(game, meta)
        self.assertEqual(game.title, "New title")
        self.assertEqual(game.tags, ["用户标签"])
        self.assertEqual(game.characters, [{"name": "角色"}])
        self.assertEqual(game.description, "用户简介")
        self.assertEqual(game.source_refs["bangumi"], "42")
        self.assertEqual(game.source_refs["vndb"], "v42")
        self.assertIn("title", changed)

    def test_locked_metadata_field_is_preserved(self):
        game = Game(
            "Manual",
            "game.exe",
            metadata_locked_fields=["title"],
        )
        meta = GameMetadata(
            source="VNDB",
            source_id="v1",
            title="Remote",
            cover_url="",
            developer="",
            release_date="",
            summary="",
            score=0,
        )
        apply_metadata(game, meta)
        self.assertEqual(game.title, "Manual")

    def test_launch_helpers_validate_and_forward_arguments(self):
        with mock.patch("modules.game_library.launcher.os.name", "posix"):
            command = executable_command("game.exe", '--profile "User One"')
        self.assertEqual(command, [os.path.normpath("game.exe"), "--profile", "User One"])
        self.assertEqual(steam_run_uri("480"), "steam://run/480")
        with self.assertRaises(ValueError):
            steam_run_uri("not-an-id")

    def test_steam_api_key_is_not_saved_as_plain_text(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "game_config.json")
            config = GameLibraryConfig(path)
            config.set_secret("steam_api_key", "secret-value")
            self.assertEqual(config.get_secret("steam_api_key"), "secret-value")
            with open(path, "r", encoding="utf-8") as stream:
                raw = stream.read()
            self.assertNotIn("secret-value", raw)

    def test_metadata_offline_selection_is_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "game_config.json")
            config = GameLibraryConfig(path)
            config.set("metadata_offline", True)
            config.set("metadata_offline_source", "Ymgal")

            restored = GameLibraryConfig(path)
            self.assertTrue(restored.get("metadata_offline"))
            self.assertEqual(
                restored.get("metadata_offline_source"),
                "Ymgal",
            )


if __name__ == "__main__":
    unittest.main()
