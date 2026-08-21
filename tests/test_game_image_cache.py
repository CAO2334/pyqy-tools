import os
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from modules.game_library.images import download_image


class _Response:
    def __init__(self, body, content_type):
        self.body = body
        self.offset = 0
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, size):
        chunk = self.body[self.offset:self.offset + size]
        self.offset += len(chunk)
        return chunk


class GameImageCacheTests(unittest.TestCase):
    def test_rejects_html_and_leaves_no_partial_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cover.jpg")
            with mock.patch(
                "modules.game_library.images.urllib.request.urlopen",
                return_value=_Response(b"<html>not an image</html>", "text/html"),
            ):
                self.assertEqual(download_image("https://example.invalid", path), "")
            self.assertFalse(os.path.exists(path))

    def test_valid_image_is_atomically_published(self):
        body = b"\xff\xd8\xff" + b"x" * 100
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cover.jpg")
            with mock.patch(
                "modules.game_library.images.urllib.request.urlopen",
                return_value=_Response(body, "image/jpeg"),
            ):
                self.assertEqual(download_image("https://example.invalid", path), path)
            with open(path, "rb") as stream:
                self.assertEqual(stream.read(), body)


if __name__ == "__main__":
    unittest.main()
