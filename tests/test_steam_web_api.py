import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from modules.game_library.steam_web import (
    SteamCatalog,
    SteamWebApiClient,
    SteamWebApiError,
)


class SteamWebApiTests(unittest.TestCase):
    def test_owned_games_uses_official_player_service_contract(self):
        calls = []

        def request(url, params, timeout):
            calls.append((url, params, timeout))
            return {
                "response": {
                    "game_count": 1,
                    "games": [{
                        "appid": 480,
                        "name": "Spacewar",
                        "playtime_forever": 125,
                        "playtime_2weeks": 5,
                        "img_icon_url": "hash",
                    }],
                }
            }

        client = SteamWebApiClient("key", request_json=request)
        games = client.get_owned_games("76561198000000000")
        self.assertEqual(games[0].app_id, "480")
        self.assertEqual(games[0].playtime_minutes, 125)
        self.assertTrue(calls[0][0].endswith("/IPlayerService/GetOwnedGames/v1/"))
        self.assertEqual(calls[0][1]["include_appinfo"], "true")
        self.assertEqual(calls[0][1]["key"], "key")

    def test_store_catalog_follows_official_last_appid_pagination(self):
        requested_last_ids = []

        def request(url, params, timeout):
            requested_last_ids.append(params["last_appid"])
            if params["last_appid"] == 0:
                return {
                    "response": {
                        "apps": [{"appid": 10, "name": "Ten"}],
                        "have_more_results": True,
                        "last_appid": 10,
                    }
                }
            return {
                "response": {
                    "apps": [{"appid": 20, "name": "Twenty"}],
                    "have_more_results": False,
                }
            }

        client = SteamWebApiClient("key", request_json=request)
        rows = list(client.iter_store_apps())
        self.assertEqual([row["appid"] for row in rows], [10, 20])
        self.assertEqual(requested_last_ids, [0, 10])

    def test_catalog_sync_and_ranked_search(self):
        class FakeClient:
            def iter_store_apps(self, **kwargs):
                yield {"appid": 480, "name": "Spacewar", "last_modified": 1}
                yield {"appid": 620, "name": "Portal 2", "last_modified": 2}

        with tempfile.TemporaryDirectory() as directory:
            catalog = SteamCatalog(os.path.join(directory, "steam.sqlite"))
            self.assertEqual(catalog.sync(FakeClient()), 2)
            self.assertEqual(catalog.search("Portal")[0]["app_id"], "620")
            self.assertEqual(catalog.get("480")["name"], "Spacewar")
            self.assertGreater(catalog.last_sync, 0)

    def test_missing_key_is_reported_before_network(self):
        client = SteamWebApiClient("")
        with self.assertRaises(SteamWebApiError):
            client.get_owned_games("76561198000000000")


if __name__ == "__main__":
    unittest.main()
