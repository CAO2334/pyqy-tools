import json
import os
import tempfile
import unittest
from unittest import mock

from tests.test_asmr_manager_safety import PROJECT_ROOT, asmr


def sample_product():
    return {
        "workno": "RJ01060635",
        "work_name": "狐少女と狼少女の恩返し",
        "maker_name": "SWEETHOLIQUE",
        "site_id": "home",
        "series_name": "犬塚いちご音声作品",
        "age_category_string": "general",
        "regist_date": "2023-05-22 00:00:00",
        "intro_s": "作品紹介",
        "price": 1386,
        "official_price": 1540,
        "contents_file_size": 1202774878,
        "contents": [{"file_size_unit": "1.12GB"}],
        "rate_average_star": 50,
        "rate_count_detail": {"5": 287, "4": 23, "3": 7, "2": 0, "1": 0},
        "creaters": {
            "voice_by": [
                {"name": "犬塚いちご"},
                {"name": "こりす"},
            ]
        },
        "genres": [{"name": "ASMR"}, {"name": "耳かき"}],
        "language_editions": [
            {"lang": "JPN", "label": "日本語", "workno": "RJ01060635"},
            {"lang": "ENG", "label": "英語", "workno": "RJ01210969"},
        ],
        "image_main": {
            "url": "//img.dlsite.jp/modpub/images2/work/doujin/example.jpg"
        },
    }


class FakeResponse:
    def __init__(self, *, payload=None, text="", url="", headers=None, chunks=None,
                 json_error=None, status_error=None):
        self.payload = payload
        self.text = text
        self.url = url
        self.headers = headers or {}
        self.chunks = chunks or []
        self.json_error = json_error
        self.status_error = status_error

    def raise_for_status(self):
        if self.status_error:
            raise self.status_error

    def json(self):
        if self.json_error:
            raise self.json_error
        return self.payload

    def iter_content(self, chunk_size=0):
        del chunk_size
        yield from self.chunks

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)

    def close(self):
        self.closed = True


class CaptureSignal:
    def __init__(self):
        self.calls = []

    def emit(self, *args):
        self.calls.append(args)


class AsmrManagerMetadataTests(unittest.TestCase):
    def test_normalize_rj_code_requires_full_valid_value(self):
        self.assertEqual(asmr.normalize_rj_code(" rj01060635 "), "RJ01060635")
        self.assertEqual(asmr.normalize_rj_code("RJ123"), "")
        self.assertEqual(asmr.normalize_rj_code("xRJ01060635"), "")

    def test_metadata_updates_do_not_erase_existing_values_with_empty_data(self):
        updates = asmr.build_metadata_updates({
            "title": "",
            "circle": None,
            "tags": [],
            "rj_code": "RJ01060635",
            "rating": 0,
        })
        self.assertEqual(updates, {"rj_code": "RJ01060635", "rating": 0})

    def test_source_updates_preserve_manual_fields_and_keep_source_snapshot(self):
        store = [{
            "uuid": "a",
            "title": "我的标题",
            "circle": "旧社团",
            "cover_path": "manual.jpg",
            "manual_fields": ["title", "cover_path"],
        }]

        updated = asmr.apply_source_metadata_updates(store, "a", {
            "title": "官方标题",
            "circle": "官方社团",
            "cover_path": "source.jpg",
            "source": "DLsite",
        })

        self.assertTrue(updated)
        self.assertEqual(store[0]["title"], "我的标题")
        self.assertEqual(store[0]["circle"], "官方社团")
        self.assertEqual(store[0]["cover_path"], "manual.jpg")
        self.assertEqual(store[0]["source_metadata"]["title"], "官方标题")
        self.assertEqual(store[0]["source_metadata"]["cover_path"], "source.jpg")

    def test_manual_field_marker_is_removed_when_value_matches_source_again(self):
        item = {
            "title": "我的标题",
            "manual_fields": ["title"],
            "source_metadata": {"title": "官方标题"},
        }

        asmr.update_manual_fields(item, {"title": "官方标题"})

        self.assertEqual(item["title"], "官方标题")
        self.assertEqual(item["manual_fields"], [])

    def test_structured_product_mapping_covers_supported_fields(self):
        data = asmr.parse_dlsite_product([sample_product()], "RJ01060635")

        self.assertEqual(data["title"], "狐少女と狼少女の恩返し")
        self.assertEqual(data["circle"], "SWEETHOLIQUE")
        self.assertEqual(data["cv"], "犬塚いちご / こりす")
        self.assertEqual(data["tags"], ["ASMR", "耳かき"])
        self.assertEqual(data["languages"], "日本語 / 英語")
        self.assertEqual(data["age_rating"], "全年龄")
        self.assertEqual(data["release_date"], "2023-05-22")
        self.assertEqual(data["file_size_bytes"], 1202774878)
        self.assertEqual(data["file_size_display"], "1.12GB")
        self.assertEqual(data["rating"], 5.0)
        self.assertEqual(data["rating_count"], 317)
        self.assertEqual(
            data["source_url"],
            "https://www.dlsite.com/home/work/=/product_id/RJ01060635.html",
        )
        self.assertTrue(data["cover_url"].startswith("https://img.dlsite.jp/"))

    def test_structured_product_rejects_mismatched_work_number(self):
        with self.assertRaises(asmr.MetadataSourceError):
            asmr.parse_dlsite_product([sample_product()], "RJ999999")

    def test_current_dlsite_html_snapshot_is_parsed_without_title_suffix(self):
        snapshot = os.path.join(PROJECT_ROOT, "debug_page_RJ01060635.html")
        with open(snapshot, "r", encoding="utf-8") as source:
            data = asmr.parse_dlsite_html(source.read(), "RJ01060635", "home")

        self.assertEqual(data["title"], "狐少女と狼少女の恩返し")
        self.assertEqual(data["circle"], "SWEETHOLIQUE")
        self.assertEqual(data["cv"], "犬塚いちご / こりす")
        self.assertIn("耳かき", data["tags"])
        self.assertEqual(data["languages"], "日本語 / 英語")
        self.assertEqual(data["file_size_display"], "1.12GB")

    def test_client_prefers_structured_endpoint(self):
        session = FakeSession([FakeResponse(payload=[sample_product()])])
        client = asmr.DLsiteClient(session=session, proxies={})

        data = client.fetch_metadata("RJ01060635")

        self.assertEqual(data["title"], "狐少女と狼少女の恩返し")
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0][1]["params"], {"workno": "RJ01060635"})

    def test_client_falls_back_to_official_product_page(self):
        snapshot = os.path.join(PROJECT_ROOT, "debug_page_RJ01060635.html")
        with open(snapshot, "r", encoding="utf-8") as source:
            html_source = source.read()
        session = FakeSession([
            FakeResponse(payload=None, json_error=ValueError("invalid json")),
            FakeResponse(
                text=html_source,
                url="https://www.dlsite.com/home/work/=/product_id/RJ01060635.html",
            ),
        ])
        client = asmr.DLsiteClient(session=session, proxies={})

        data = client.fetch_metadata("RJ01060635")

        self.assertEqual(data["title"], "狐少女と狼少女の恩返し")
        self.assertEqual(data["source_site_id"], "home")
        self.assertEqual(len(session.calls), 2)

    def test_canonical_url_rejects_unknown_site_id(self):
        self.assertEqual(
            asmr.canonical_dlsite_url("RJ01060635", "../../bad"),
            "https://www.dlsite.com/maniax/work/=/product_id/RJ01060635.html",
        )

    def test_cover_url_allows_only_dlsite_https_host(self):
        self.assertEqual(
            asmr.normalize_cover_url("//img.dlsite.jp/a.jpg"),
            "https://img.dlsite.jp/a.jpg",
        )
        self.assertEqual(asmr.normalize_cover_url("https://example.com/a.jpg"), "")
        self.assertEqual(asmr.normalize_cover_url("http://img.dlsite.jp/a.jpg"), "")

    def test_cover_download_validates_type_and_writes_atomically(self):
        response = FakeResponse(
            headers={"Content-Type": "image/jpeg", "Content-Length": "6"},
            chunks=[b"abc", b"def"],
        )
        session = FakeSession([response])
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(asmr, "COVERS_DIR", tmpdir):
                path = asmr.download_cover_to_cache(
                    "https://img.dlsite.jp/a.jpg",
                    "RJ01060635",
                    session=session,
                    proxies={},
                )
                with open(path, "rb") as source:
                    self.assertEqual(source.read(), b"abcdef")
                self.assertEqual(os.path.basename(path), "RJ01060635.jpg")
                self.assertEqual(
                    [name for name in os.listdir(tmpdir) if name.endswith(".part")],
                    [],
                )

    def test_cover_download_rejects_unsupported_content_type(self):
        response = FakeResponse(
            headers={"Content-Type": "text/html", "Content-Length": "3"},
            chunks=[b"bad"],
        )
        session = FakeSession([response])
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(asmr, "COVERS_DIR", tmpdir):
                with self.assertRaises(asmr.MetadataSourceError):
                    asmr.download_cover_to_cache(
                        "https://img.dlsite.jp/a.jpg",
                        "RJ01060635",
                        session=session,
                        proxies={},
                    )
            self.assertEqual(os.listdir(tmpdir), [])

    def test_cancelled_cover_download_removes_partial_file(self):
        response = FakeResponse(
            headers={"Content-Type": "image/jpeg"},
            chunks=[b"first", b"second"],
        )
        session = FakeSession([response])
        checks = {"count": 0}

        def cancelled():
            checks["count"] += 1
            return checks["count"] >= 3

        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(asmr, "COVERS_DIR", tmpdir):
                with self.assertRaises(asmr.DownloadCancelled):
                    asmr.download_cover_to_cache(
                        "https://img.dlsite.jp/a.jpg",
                        "RJ01060635",
                        session=session,
                        proxies={},
                        cancelled=cancelled,
                    )
            self.assertEqual(os.listdir(tmpdir), [])

    def test_read_data_recovers_from_backup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "asmr_manager.json")
            with open(target, "w", encoding="utf-8") as output:
                output.write("{broken")
            with open(target + ".bak", "w", encoding="utf-8") as output:
                json.dump([{"uuid": "backup"}], output)

            self.assertEqual(asmr.read_asmr_data(target), [{"uuid": "backup"}])

    def test_recursive_scan_finds_nested_rj_folder_without_scanning_inside_it(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            category = os.path.join(tmpdir, "category")
            work = os.path.join(category, "RJ01060635 title")
            os.makedirs(work)
            with open(os.path.join(work, "track.mp3"), "wb") as output:
                output.write(b"x")

            entries = asmr.discover_scan_entries(
                tmpdir,
                set(),
                lambda _path: None,
                recursive=True,
            )

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["rj_code"], "RJ01060635")
        self.assertEqual(entries[0]["path"], os.path.normpath(work))

    def test_batch_worker_reports_success_and_skips_invalid_items(self):
        class Client:
            def __init__(self):
                self.session = object()
                self.proxies = {}

            def fetch_metadata(self, rj_code, cancelled):
                self.assert_not_cancelled = not cancelled()
                result = asmr.parse_dlsite_product([sample_product()], rj_code)
                result["cover_url"] = ""
                return result

            def close(self):
                return None

        worker = asmr.BatchFetchWorker(
            [
                {"uuid": "ok", "rj_code": "RJ01060635"},
                {"uuid": "skip", "rj_code": ""},
            ],
            ["ok", "skip"],
            client_factory=Client,
            delay_seconds=0,
        )
        worker.isInterruptionRequested = lambda: False
        worker.item_updated = CaptureSignal()
        worker.item_failed = CaptureSignal()
        worker.progress_updated = CaptureSignal()
        worker.completed = CaptureSignal()

        worker.run()

        self.assertEqual(len(worker.item_updated.calls), 1)
        summary = worker.completed.calls[0][0]
        self.assertEqual(summary["success"], 1)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["failed"], 0)

    def test_batch_worker_reports_cancelled_before_first_request(self):
        class Client:
            def __init__(self):
                self.session = object()
                self.proxies = {}

            def fetch_metadata(self, *_args):
                raise AssertionError("cancelled worker must not fetch")

            def close(self):
                return None

        worker = asmr.BatchFetchWorker(
            [{"uuid": "a", "rj_code": "RJ01060635"}],
            ["a"],
            client_factory=Client,
            delay_seconds=0,
        )
        worker.running = False
        worker.isInterruptionRequested = lambda: False
        worker.completed = CaptureSignal()
        worker.item_failed = CaptureSignal()

        worker.run()

        summary = worker.completed.calls[0][0]
        self.assertTrue(summary["cancelled"])
        self.assertEqual(summary["success"], 0)


if __name__ == "__main__":
    unittest.main()
