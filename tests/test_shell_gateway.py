import os
import tempfile
import unittest

from modules.shell_gateway import ShellGateway


class ShellGatewayTests(unittest.TestCase):
    def test_normalize_rejects_missing_path_and_normalizes_existing_path(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            file_path = os.path.join(temp_dir, "sample.txt")
            with open(file_path, "w", encoding="utf-8") as stream:
                stream.write("ok")

            self.assertIsNone(ShellGateway._normalize(os.path.join(temp_dir, "missing.txt")))
            normalized = ShellGateway._normalize(file_path)
            self.assertEqual(os.path.normpath(os.path.abspath(file_path)), normalized)

    def test_duplicate_request_is_debounced(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            file_path = os.path.join(temp_dir, "sample.txt")
            with open(file_path, "w", encoding="utf-8") as stream:
                stream.write("ok")

            ShellGateway._last_request.clear()
            self.assertTrue(ShellGateway._allow_request(file_path, True))
            self.assertFalse(ShellGateway._allow_request(file_path, True))
            self.assertTrue(ShellGateway._allow_request(file_path, False))


if __name__ == "__main__":
    unittest.main()
