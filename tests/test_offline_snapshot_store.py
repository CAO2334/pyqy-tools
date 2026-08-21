import asyncio
import json
import os
import tempfile
import unittest

try:
    from tests.test_metadata_multisource import install_dependency_stubs
except ImportError:
    from test_metadata_multisource import install_dependency_stubs


install_dependency_stubs()

from modules.metadata.local import LocalFetcher


def write_jsonlines(path, rows):
    with open(path, "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


class OfflineSnapshotStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.bangumi_dir = os.path.join(self.temp.name, "banguimi")
        self.ymgal_dir = os.path.join(self.temp.name, "YMGAL")
        os.makedirs(self.bangumi_dir)
        os.makedirs(self.ymgal_dir)
        self._write_fixture()
        self.fetcher = LocalFetcher(
            data_path=os.path.join(self.temp.name, "records.jsonl"),
            bangumi_dir=self.bangumi_dir,
            ymgal_dir=self.ymgal_dir,
            index_path=os.path.join(self.temp.name, "offline.sqlite"),
        )

    def tearDown(self):
        self.temp.cleanup()

    def _write_fixture(self):
        bangumi_rows = {
            "subject.jsonlines": [
                {
                    "id": 13,
                    "type": 4,
                    "name": "CLANNAD",
                    "name_cn": "团子大家族",
                    "summary": "Bangumi summary",
                    "date": "2004-04-28",
                    "score": 8.8,
                    "score_details": {"8": 10, "9": 5},
                    "tags": [{"name": "ADV"}],
                    "infobox": "|开发= Key\n|平台= Windows",
                },
                {
                    "id": 14,
                    "type": 2,
                    "name": "CLANNAD Anime",
                    "name_cn": "团子大家族 动画",
                },
            ],
            "character.jsonlines": [
                {
                    "id": 101,
                    "name": "古河渚",
                    "summary": "Heroine",
                    "infobox": "|性别= 女\n|生日= 12月24日",
                }
            ],
            "person.jsonlines": [{"id": 201, "name": "中原麻衣"}],
            "episode.jsonlines": [
                {"id": 301, "subject_id": 14, "name": "第一话", "sort": 1}
            ],
            "person-characters.jsonlines": [
                {
                    "person_id": 201,
                    "subject_id": 13,
                    "character_id": 101,
                    "summary": "",
                }
            ],
            "subject-characters.jsonlines": [
                {"subject_id": 13, "character_id": 101, "type": 1, "order": 0}
            ],
            "subject-persons.jsonlines": [
                {"subject_id": 13, "person_id": 201, "position": 2001}
            ],
            "subject-relations.jsonlines": [
                {
                    "subject_id": 13,
                    "related_subject_id": 14,
                    "relation_type": 3,
                    "order": 0,
                }
            ],
        }
        for name, rows in bangumi_rows.items():
            write_jsonlines(os.path.join(self.bangumi_dir, name), rows)

        ymgal_rows = {
            "game.jsonl": [
                {
                    "gid": 10008,
                    "developer_id": 500,
                    "name": "CLANNAD",
                    "chinese_name": "团子大家族",
                    "extension_name": [{"name": "クラナド"}],
                    "introduction": "Ymgal summary",
                    "release_date": "2004-04-28",
                    "main_img": "archive/clannad.webp",
                }
            ],
            "character.jsonl": [
                {
                    "cid": 401,
                    "name": "古河 渚",
                    "chinese_name": "古河渚",
                    "gender": 2,
                }
            ],
            "person.jsonl": [{"pid": 501, "name": "中原 麻衣"}],
            "organization.jsonl": [
                {"org_id": 500, "name": "Key", "chinese_name": "Key社"}
            ],
            "game_character_relation.jsonl": [
                {"gid": 10008, "cid": 401, "cv_id": 501, "character_position": 1}
            ],
            "game_staff.jsonl": [
                {
                    "sid": 1,
                    "gid": 10008,
                    "pid": 501,
                    "emp_name": "",
                    "job_name": "配音",
                }
            ],
            "game_releases.jsonl": [
                {
                    "id": 601,
                    "gid": 10008,
                    "release_name": "Windows",
                    "platform": "Windows",
                    "release_date": "2004-04-28",
                    "release_language": "Japanese",
                }
            ],
        }
        for name, rows in ymgal_rows.items():
            write_jsonlines(os.path.join(self.ymgal_dir, name), rows)

    def test_search_reads_both_official_snapshots(self):
        results = asyncio.run(
            self.fetcher.search("CLANNAD", "visual_novel", "全部")
        )

        self.assertEqual(
            {(item.source, item.source_id) for item in results},
            {("Bangumi", "13"), ("Ymgal", "10008")},
        )

    def test_source_filter_and_media_kind_are_respected(self):
        bangumi = asyncio.run(
            self.fetcher.search("CLANNAD", "anime", "Bangumi")
        )
        ymgal = asyncio.run(
            self.fetcher.search("CLANNAD", "visual_novel", "Ymgal")
        )

        self.assertEqual([item.source_id for item in bangumi], ["14"])
        self.assertEqual([item.source_id for item in ymgal], ["10008"])

    def test_bangumi_details_include_characters_staff_and_relations(self):
        details = asyncio.run(
            self.fetcher.get_details("bangumi:13", "visual_novel")
        )

        self.assertEqual(details.developer, "Key")
        self.assertEqual(details.characters[0].name, "古河渚")
        self.assertEqual(details.characters[0].cv, "中原麻衣")
        self.assertEqual(details.staff[0]["name"], "中原麻衣")
        self.assertEqual(details.relations[0]["id"], "14")

    def test_ymgal_details_include_developer_release_and_characters(self):
        details = asyncio.run(
            self.fetcher.get_details("ymgal:10008", "visual_novel")
        )

        self.assertEqual(details.developer, "Key社")
        self.assertEqual(details.platforms, ["Windows"])
        self.assertEqual(details.languages, ["Japanese"])
        self.assertEqual(details.characters[0].cv, "中原 麻衣")
        self.assertEqual(details.staff[0]["relation"], "配音")


if __name__ == "__main__":
    unittest.main()
