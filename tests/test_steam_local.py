import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from modules.game_library.steam_local import SteamLocalScanner, parse_vdf


class SteamLocalTests(unittest.TestCase):
    def test_parse_nested_keyvalues_and_escaped_path(self):
        parsed = parse_vdf(
            '"libraryfolders" { "0" { "path" "D:\\\\SteamLibrary" } }'
        )
        self.assertEqual(
            parsed["libraryfolders"]["0"]["path"],
            r"D:\SteamLibrary",
        )

    def test_manifest_parser(self):
        with tempfile.TemporaryDirectory() as directory:
            common = os.path.join(directory, "common", "Example")
            os.makedirs(common)
            manifest = os.path.join(directory, "appmanifest_480.acf")
            with open(manifest, "w", encoding="utf-8") as stream:
                stream.write(
                    '"AppState" { "appid" "480" "name" "Example Game" '
                    '"installdir" "Example" }'
                )
            game = SteamLocalScanner.parse_manifest(manifest, directory)
            self.assertIsNotNone(game)
            self.assertEqual(game.app_id, "480")
            self.assertEqual(game.name, "Example Game")
            self.assertEqual(game.install_path, os.path.normpath(common))

    def test_recursive_executable_selection_prefers_named_binary(self):
        with tempfile.TemporaryDirectory() as directory:
            nested = os.path.join(directory, "Binaries", "Win64")
            os.makedirs(nested)
            named = os.path.join(nested, f"{os.path.basename(directory)}.exe")
            helper = os.path.join(directory, "launcher.exe")
            with open(named, "wb") as stream:
                stream.write(b"x" * 1024)
            with open(helper, "wb") as stream:
                stream.write(b"x" * 8192)
            selected = SteamLocalScanner.find_executable(directory)
            self.assertEqual(selected, os.path.normpath(named))


if __name__ == "__main__":
    unittest.main()
