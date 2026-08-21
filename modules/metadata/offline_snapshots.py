import json
import os
import re
import sqlite3
import threading
import unicodedata
from typing import Any, Dict, Iterable, List, Optional

from .models import GameCharacter, GameMetadata


INDEX_VERSION = "1"
BANGUMI_RELATION_NAMES = {
    1: "续集",
    2: "前传",
    3: "不同演绎",
    4: "衍生",
    5: "角色出演",
    6: "主线故事",
    7: "不同版本",
    8: "合集",
    9: "单行本",
}
YMGAL_IMAGE_BASE = "https://static.ymgal.games/"


def normalize_search_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)


def _unique(values: Iterable[Any]) -> List[str]:
    result = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _ymgal_image(value: Any) -> str:
    text = str(value or "").strip()
    if not text or text.startswith(("http://", "https://")):
        return text
    return f"{YMGAL_IMAGE_BASE}{text.lstrip('/')}"


def _extension_names(row: Dict[str, Any]) -> List[str]:
    return _unique(
        item.get("name")
        for item in (row.get("extension_name") or [])
        if isinstance(item, dict)
    )


def _bangumi_infobox(text: Any) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for line in str(text or "").splitlines():
        match = re.match(r"\s*\|([^=]+)=\s*(.*)$", line)
        if not match:
            continue
        key = match.group(1).strip()
        value = match.group(2).strip()
        if value and value != "{":
            result.setdefault(key, value)
    return result


class OfflineSnapshotStore:
    """Indexed reader for the official Bangumi and Ymgal JSONL snapshots."""

    def __init__(
        self,
        bangumi_dir: str,
        ymgal_dir: str,
        index_path: str,
    ):
        self.bangumi_dir = os.path.abspath(bangumi_dir)
        self.ymgal_dir = os.path.abspath(ymgal_dir)
        self.index_path = os.path.abspath(index_path)
        self._lock = threading.RLock()
        self.last_error = ""
        self.corrupt_line_count = 0

    @property
    def available(self) -> bool:
        return (
            os.path.isfile(os.path.join(self.bangumi_dir, "subject.jsonlines"))
            or os.path.isfile(os.path.join(self.ymgal_dir, "game.jsonl"))
        )

    def _source_files(self) -> List[str]:
        files = []
        for base, names in (
            (
                self.bangumi_dir,
                (
                    "subject.jsonlines",
                    "character.jsonlines",
                    "person.jsonlines",
                    "episode.jsonlines",
                    "person-characters.jsonlines",
                    "subject-characters.jsonlines",
                    "subject-persons.jsonlines",
                    "subject-relations.jsonlines",
                ),
            ),
            (
                self.ymgal_dir,
                (
                    "game.jsonl",
                    "character.jsonl",
                    "person.jsonl",
                    "organization.jsonl",
                    "game_character_relation.jsonl",
                    "game_staff.jsonl",
                    "game_releases.jsonl",
                ),
            ),
        ):
            for name in names:
                path = os.path.join(base, name)
                if os.path.isfile(path):
                    files.append(path)
        return files

    def _signature(self) -> str:
        values = []
        for path in self._source_files():
            stat = os.stat(path)
            values.append(
                (
                    os.path.normcase(path),
                    stat.st_size,
                    stat.st_mtime_ns,
                )
            )
        return json.dumps(values, ensure_ascii=False, separators=(",", ":"))

    def ensure_index(self):
        if not self.available:
            return
        signature = self._signature()
        if self._index_matches(signature):
            return
        with self._lock:
            if self._index_matches(signature):
                return
            self._build_index(signature)

    def _index_matches(self, signature: str) -> bool:
        if not os.path.isfile(self.index_path):
            return False
        connection = None
        try:
            connection = sqlite3.connect(self.index_path)
            values = dict(connection.execute("SELECT key, value FROM meta"))
            return (
                values.get("version") == INDEX_VERSION
                and values.get("signature") == signature
            )
        except (OSError, sqlite3.Error):
            return False
        finally:
            if connection is not None:
                connection.close()

    @staticmethod
    def _schema(connection: sqlite3.Connection):
        connection.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE works (
                source TEXT NOT NULL,
                id TEXT NOT NULL,
                title TEXT NOT NULL,
                title_cn TEXT,
                media_kind TEXT NOT NULL,
                search_text TEXT NOT NULL,
                raw_file TEXT NOT NULL,
                raw_offset INTEGER NOT NULL,
                raw_length INTEGER NOT NULL,
                developer_id TEXT,
                PRIMARY KEY (source, id)
            );
            CREATE TABLE entities (
                source TEXT NOT NULL,
                kind TEXT NOT NULL,
                id TEXT NOT NULL,
                raw_file TEXT NOT NULL,
                raw_offset INTEGER NOT NULL,
                raw_length INTEGER NOT NULL,
                PRIMARY KEY (source, kind, id)
            );
            CREATE TABLE bg_episode (
                subject_id TEXT NOT NULL, episode_id TEXT NOT NULL,
                raw_offset INTEGER NOT NULL, raw_length INTEGER NOT NULL
            );
            CREATE TABLE bg_character (
                subject_id TEXT NOT NULL, character_id TEXT NOT NULL,
                relation_type TEXT, sort_order INTEGER
            );
            CREATE TABLE bg_person (
                subject_id TEXT NOT NULL, person_id TEXT NOT NULL,
                position TEXT, appear_eps TEXT
            );
            CREATE TABLE bg_voice (
                subject_id TEXT NOT NULL, character_id TEXT NOT NULL,
                person_id TEXT NOT NULL, summary TEXT
            );
            CREATE TABLE bg_relation (
                subject_id TEXT NOT NULL, related_id TEXT NOT NULL,
                relation_type TEXT, sort_order INTEGER
            );
            CREATE TABLE ym_character (
                gid TEXT NOT NULL, cid TEXT NOT NULL,
                cv_id TEXT, position TEXT
            );
            CREATE TABLE ym_staff (
                gid TEXT NOT NULL, pid TEXT,
                emp_name TEXT, emp_desc TEXT, job_name TEXT
            );
            CREATE TABLE ym_release (
                id TEXT NOT NULL, gid TEXT NOT NULL, release_name TEXT,
                platform TEXT, release_date TEXT, release_language TEXT,
                restriction_level TEXT, related_link TEXT
            );
            """
        )

    @staticmethod
    def _iter_jsonlines(path: str):
        with open(path, "rb") as handle:
            while True:
                offset = handle.tell()
                line = handle.readline()
                if not line:
                    break
                try:
                    row = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
                    yield offset, len(line), None
                    continue
                yield offset, len(line), row if isinstance(row, dict) else None

    @staticmethod
    def _flush(
        connection: sqlite3.Connection,
        sql: str,
        batch: List[tuple],
    ):
        if batch:
            connection.executemany(sql, batch)
            batch.clear()

    def _build_index(self, signature: str):
        os.makedirs(os.path.dirname(self.index_path) or ".", exist_ok=True)
        temp_path = f"{self.index_path}.{os.getpid()}.tmp"
        connection = None
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            connection = sqlite3.connect(temp_path)
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute("PRAGMA temp_store=MEMORY")
            self._schema(connection)
            corrupt = 0
            bangumi_ids = self._index_bangumi_works(connection)
            ymgal_ids = self._index_ymgal_works(connection)
            corrupt += self._index_entities(connection)
            corrupt += self._index_bangumi_relations(connection, bangumi_ids)
            corrupt += self._index_ymgal_relations(connection, ymgal_ids)
            connection.executescript(
                """
                CREATE INDEX works_search ON works(search_text);
                CREATE INDEX bg_episode_subject ON bg_episode(subject_id);
                CREATE INDEX bg_character_subject ON bg_character(subject_id);
                CREATE INDEX bg_person_subject ON bg_person(subject_id);
                CREATE INDEX bg_voice_subject_char ON bg_voice(subject_id, character_id);
                CREATE INDEX bg_relation_subject ON bg_relation(subject_id);
                CREATE INDEX ym_character_game ON ym_character(gid);
                CREATE INDEX ym_staff_game ON ym_staff(gid);
                CREATE INDEX ym_release_game ON ym_release(gid);
                """
            )
            connection.executemany(
                "INSERT INTO meta(key, value) VALUES (?, ?)",
                (
                    ("version", INDEX_VERSION),
                    ("signature", signature),
                    ("corrupt_lines", str(corrupt)),
                ),
            )
            connection.commit()
            connection.close()
            os.replace(temp_path, self.index_path)
            self.corrupt_line_count = corrupt
            self.last_error = ""
        except Exception as error:
            self.last_error = str(error)
            try:
                connection.close()
            except Exception:
                pass
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass
            raise

    def _index_bangumi_works(self, connection) -> set:
        path = os.path.join(self.bangumi_dir, "subject.jsonlines")
        allowed = set()
        if not os.path.isfile(path):
            return allowed
        batch = []
        sql = "INSERT OR REPLACE INTO works VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        for offset, length, row in self._iter_jsonlines(path):
            if not row or row.get("type") not in {2, 4}:
                continue
            source_id = str(row.get("id") or "")
            if not source_id:
                continue
            media_kind = "anime" if row.get("type") == 2 else "visual_novel"
            title = str(row.get("name") or "")
            title_cn = str(row.get("name_cn") or "")
            search_text = normalize_search_text(f"{title} {title_cn}")
            batch.append((
                "bangumi", source_id, title, title_cn, media_kind,
                search_text, path, offset, length, None,
            ))
            allowed.add(source_id)
            if len(batch) >= 5000:
                self._flush(connection, sql, batch)
        self._flush(connection, sql, batch)
        return allowed

    def _index_ymgal_works(self, connection) -> set:
        path = os.path.join(self.ymgal_dir, "game.jsonl")
        allowed = set()
        if not os.path.isfile(path):
            return allowed
        batch = []
        sql = "INSERT OR REPLACE INTO works VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        for offset, length, row in self._iter_jsonlines(path):
            if not row:
                continue
            source_id = str(row.get("gid") or "")
            if not source_id:
                continue
            title = str(row.get("name") or "")
            title_cn = str(row.get("chinese_name") or "")
            aliases = _extension_names(row)
            search_text = normalize_search_text(
                " ".join((title, title_cn, *aliases))
            )
            batch.append((
                "ymgal", source_id, title, title_cn, "visual_novel",
                search_text, path, offset, length,
                str(row.get("developer_id") or ""),
            ))
            allowed.add(source_id)
            if len(batch) >= 5000:
                self._flush(connection, sql, batch)
        self._flush(connection, sql, batch)
        return allowed

    def _index_entities(self, connection) -> int:
        corrupt = 0
        definitions = (
            ("bangumi", "character", self.bangumi_dir, "character.jsonlines", "id"),
            ("bangumi", "person", self.bangumi_dir, "person.jsonlines", "id"),
            ("ymgal", "character", self.ymgal_dir, "character.jsonl", "cid"),
            ("ymgal", "person", self.ymgal_dir, "person.jsonl", "pid"),
            ("ymgal", "organization", self.ymgal_dir, "organization.jsonl", "org_id"),
        )
        sql = "INSERT OR REPLACE INTO entities VALUES (?, ?, ?, ?, ?, ?)"
        for source, kind, base, filename, id_key in definitions:
            path = os.path.join(base, filename)
            if not os.path.isfile(path):
                continue
            batch = []
            for offset, length, row in self._iter_jsonlines(path):
                if not row:
                    corrupt += 1
                    continue
                source_id = str(row.get(id_key) or "")
                if not source_id:
                    continue
                batch.append((source, kind, source_id, path, offset, length))
                if len(batch) >= 5000:
                    self._flush(connection, sql, batch)
            self._flush(connection, sql, batch)
        return corrupt

    def _index_bangumi_relations(self, connection, allowed: set) -> int:
        corrupt = 0
        definitions = (
            (
                "episode.jsonlines",
                "INSERT INTO bg_episode VALUES (?, ?, ?, ?)",
                lambda row, offset, length: (
                    str(row.get("subject_id") or ""),
                    str(row.get("id") or ""),
                    offset,
                    length,
                ),
            ),
            (
                "subject-characters.jsonlines",
                "INSERT INTO bg_character VALUES (?, ?, ?, ?)",
                lambda row, _offset, _length: (
                    str(row.get("subject_id") or ""),
                    str(row.get("character_id") or ""),
                    str(row.get("type") or ""),
                    int(row.get("order", 0) or 0),
                ),
            ),
            (
                "subject-persons.jsonlines",
                "INSERT INTO bg_person VALUES (?, ?, ?, ?)",
                lambda row, _offset, _length: (
                    str(row.get("subject_id") or ""),
                    str(row.get("person_id") or ""),
                    str(row.get("position") or ""),
                    str(row.get("appear_eps") or ""),
                ),
            ),
            (
                "person-characters.jsonlines",
                "INSERT INTO bg_voice VALUES (?, ?, ?, ?)",
                lambda row, _offset, _length: (
                    str(row.get("subject_id") or ""),
                    str(row.get("character_id") or ""),
                    str(row.get("person_id") or ""),
                    str(row.get("summary") or ""),
                ),
            ),
            (
                "subject-relations.jsonlines",
                "INSERT INTO bg_relation VALUES (?, ?, ?, ?)",
                lambda row, _offset, _length: (
                    str(row.get("subject_id") or ""),
                    str(row.get("related_subject_id") or ""),
                    str(row.get("relation_type") or ""),
                    int(row.get("order", 0) or 0),
                ),
            ),
        )
        for filename, sql, mapper in definitions:
            path = os.path.join(self.bangumi_dir, filename)
            if not os.path.isfile(path):
                continue
            batch = []
            for offset, length, row in self._iter_jsonlines(path):
                if not row:
                    corrupt += 1
                    continue
                subject_id = str(row.get("subject_id") or "")
                if subject_id not in allowed:
                    continue
                batch.append(mapper(row, offset, length))
                if len(batch) >= 10000:
                    self._flush(connection, sql, batch)
            self._flush(connection, sql, batch)
        return corrupt

    def _index_ymgal_relations(self, connection, allowed: set) -> int:
        corrupt = 0
        definitions = (
            (
                "game_character_relation.jsonl",
                "INSERT INTO ym_character VALUES (?, ?, ?, ?)",
                lambda row: (
                    str(row.get("gid") or ""),
                    str(row.get("cid") or ""),
                    str(row.get("cv_id") or ""),
                    str(row.get("character_position") or ""),
                ),
            ),
            (
                "game_staff.jsonl",
                "INSERT INTO ym_staff VALUES (?, ?, ?, ?, ?)",
                lambda row: (
                    str(row.get("gid") or ""),
                    str(row.get("pid") or ""),
                    str(row.get("emp_name") or ""),
                    str(row.get("emp_desc") or ""),
                    str(row.get("job_name") or ""),
                ),
            ),
            (
                "game_releases.jsonl",
                "INSERT INTO ym_release VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                lambda row: (
                    str(row.get("id") or ""),
                    str(row.get("gid") or ""),
                    str(row.get("release_name") or ""),
                    str(row.get("platform") or ""),
                    str(row.get("release_date") or ""),
                    str(row.get("release_language") or ""),
                    str(row.get("restriction_level") or ""),
                    str(row.get("related_link") or ""),
                ),
            ),
        )
        for filename, sql, mapper in definitions:
            path = os.path.join(self.ymgal_dir, filename)
            if not os.path.isfile(path):
                continue
            batch = []
            for _offset, _length, row in self._iter_jsonlines(path):
                if not row:
                    corrupt += 1
                    continue
                if str(row.get("gid") or "") not in allowed:
                    continue
                batch.append(mapper(row))
                if len(batch) >= 10000:
                    self._flush(connection, sql, batch)
            self._flush(connection, sql, batch)
        return corrupt

    @staticmethod
    def _read_raw(path: str, offset: int, length: int) -> Dict[str, Any]:
        with open(path, "rb") as handle:
            handle.seek(int(offset))
            return json.loads(handle.read(int(length)))

    def _entity(self, connection, source: str, kind: str, source_id: str):
        row = connection.execute(
            """
            SELECT raw_file, raw_offset, raw_length FROM entities
            WHERE source=? AND kind=? AND id=?
            """,
            (source, kind, str(source_id)),
        ).fetchone()
        return self._read_raw(*row) if row else {}

    def search(
        self,
        keyword: str,
        media_kind: str,
        source_filter: str = "全部",
    ) -> List[GameMetadata]:
        self.ensure_index()
        if not os.path.isfile(self.index_path):
            return []
        needle = normalize_search_text(keyword)
        if not needle:
            return []
        source_value = str(source_filter or "").casefold()
        source = ""
        if source_value in {"bangumi", "班固米"}:
            source = "bangumi"
        elif source_value in {"ymgal", "月幕"}:
            source = "ymgal"
        elif source_value in {"vndb"}:
            return []
        clauses = ["search_text LIKE ?"]
        params: List[Any] = [f"%{needle}%"]
        if source:
            clauses.append("source=?")
            params.append(source)
        if media_kind not in {"", "auto", "all"}:
            clauses.append("media_kind=?")
            params.append(
                "visual_novel" if media_kind == "game" else media_kind
            )
        sql = f"""
            SELECT source,id,title,title_cn,media_kind FROM works
            WHERE {' AND '.join(clauses)}
            ORDER BY
              CASE WHEN search_text=? THEN 0 ELSE 1 END,
              length(search_text), id
            LIMIT 100
        """
        params.append(needle)
        connection = sqlite3.connect(self.index_path)
        try:
            rows = connection.execute(sql, params).fetchall()
        finally:
            connection.close()
        return [
            GameMetadata(
                source="Bangumi" if row[0] == "bangumi" else "Ymgal",
                source_id=row[1],
                title=row[2],
                title_cn=row[3] or None,
                cover_url="",
                developer="",
                release_date="",
                summary="",
                score=0,
                media_kind=row[4],
                source_refs={row[0]: row[1]},
                field_sources={"cache": "local", "title": row[0]},
            )
            for row in rows
        ]

    def get_details(
        self,
        source: str,
        source_id: str,
        media_kind: str,
    ) -> GameMetadata:
        self.ensure_index()
        source = str(source or "").casefold()
        connection = sqlite3.connect(self.index_path)
        try:
            row = connection.execute(
                """
                SELECT source,id,title,title_cn,media_kind,raw_file,
                       raw_offset,raw_length,developer_id
                FROM works WHERE source=? AND id=?
                """,
                (source, str(source_id)),
            ).fetchone()
            if not row:
                raise ValueError(f"离线快照中未找到 {source}:{source_id}")
            raw = self._read_raw(row[5], row[6], row[7])
            if source == "bangumi":
                return self._bangumi_details(connection, raw, row[4])
            return self._ymgal_details(connection, raw)
        finally:
            connection.close()

    def _bangumi_details(self, connection, raw, media_kind):
        source_id = str(raw.get("id") or "")
        infobox = _bangumi_infobox(raw.get("infobox"))
        developer = (
            infobox.get("开发")
            or infobox.get("开发商")
            or infobox.get("动画制作")
            or infobox.get("制作")
            or ""
        )
        tags = _unique(
            item.get("name")
            for item in (raw.get("tags") or [])
            if isinstance(item, dict)
        )
        score = float(raw.get("score", 0) or 0)
        score_details = raw.get("score_details") or {}
        votes = sum(
            int(value or 0)
            for value in score_details.values()
            if isinstance(value, (int, float, str)) and str(value).isdigit()
        )
        metadata = GameMetadata(
            source="Bangumi",
            source_id=source_id,
            title=raw.get("name") or "",
            title_cn=raw.get("name_cn") or None,
            cover_url="",
            developer=developer,
            release_date=raw.get("date") or "",
            summary=raw.get("summary") or "",
            score=score,
            tags=tags,
            media_kind=media_kind,
            source_refs={"bangumi": source_id},
            scores={
                "bangumi": {"score": score, "votes": votes, "scale": 10}
            } if score else {},
            external_urls=[
                {"label": "Bangumi", "url": f"https://bgm.tv/subject/{source_id}"}
            ],
            content_flags={"nsfw": bool(raw.get("nsfw", False))},
            field_sources={"cache": "local", "title": "bangumi"},
        )
        metadata.characters = self._bangumi_characters(connection, source_id)
        metadata.staff = self._bangumi_staff(connection, source_id)
        metadata.relations = self._bangumi_relations(connection, source_id)
        if media_kind == "anime":
            metadata.episodes = self._bangumi_episodes(connection, source_id)
        return metadata

    def _bangumi_characters(self, connection, subject_id):
        rows = connection.execute(
            """
            SELECT character_id,relation_type FROM bg_character
            WHERE subject_id=? ORDER BY sort_order
            """,
            (subject_id,),
        ).fetchall()
        result = []
        for character_id, relation_type in rows:
            raw = self._entity(connection, "bangumi", "character", character_id)
            if not raw:
                continue
            voice_row = connection.execute(
                """
                SELECT person_id FROM bg_voice
                WHERE subject_id=? AND character_id=? LIMIT 1
                """,
                (subject_id, character_id),
            ).fetchone()
            voice = (
                self._entity(connection, "bangumi", "person", voice_row[0])
                if voice_row else {}
            )
            info = _bangumi_infobox(raw.get("infobox"))
            result.append(GameCharacter(
                name=raw.get("name") or "",
                name_jp=raw.get("name") or None,
                cv=voice.get("name") or None,
                summary=raw.get("summary") or "",
                image_url="",
                role=relation_type,
                gender=info.get("性别"),
                blood_type=info.get("血型"),
                height=info.get("身高"),
                weight=info.get("体重"),
                birthday=info.get("生日"),
                source_id=character_id,
                source="bangumi",
                source_refs={"bangumi": character_id},
            ))
        return result

    def _bangumi_staff(self, connection, subject_id):
        rows = connection.execute(
            """
            SELECT person_id,position FROM bg_person
            WHERE subject_id=? ORDER BY rowid
            """,
            (subject_id,),
        ).fetchall()
        result = []
        for person_id, position in rows:
            person = self._entity(connection, "bangumi", "person", person_id)
            if person:
                result.append({
                    "id": person_id,
                    "name": person.get("name") or "",
                    "relation": position,
                    "source": "bangumi",
                })
        return result

    def _bangumi_relations(self, connection, subject_id):
        rows = connection.execute(
            """
            SELECT r.related_id,r.relation_type,w.title,w.title_cn
            FROM bg_relation r
            LEFT JOIN works w ON w.source='bangumi' AND w.id=r.related_id
            WHERE r.subject_id=? ORDER BY r.sort_order
            """,
            (subject_id,),
        ).fetchall()
        return [
            {
                "id": related_id,
                "name": title_cn or title or "",
                "relation": BANGUMI_RELATION_NAMES.get(
                    int(relation_type or 0),
                    relation_type,
                ),
                "source": "bangumi",
            }
            for related_id, relation_type, title, title_cn in rows
        ]

    def _bangumi_episodes(self, connection, subject_id):
        path = os.path.join(self.bangumi_dir, "episode.jsonlines")
        rows = connection.execute(
            """
            SELECT raw_offset,raw_length FROM bg_episode
            WHERE subject_id=? ORDER BY rowid
            """,
            (subject_id,),
        ).fetchall()
        return [self._read_raw(path, offset, length) for offset, length in rows]

    def _ymgal_details(self, connection, raw):
        source_id = str(raw.get("gid") or "")
        developer_id = str(raw.get("developer_id") or "")
        developer_row = self._entity(
            connection,
            "ymgal",
            "organization",
            developer_id,
        )
        developer = (
            developer_row.get("chinese_name")
            or developer_row.get("name")
            or ""
        )
        aliases = _extension_names(raw)
        releases = connection.execute(
            """
            SELECT id,release_name,platform,release_date,release_language,
                   restriction_level,related_link
            FROM ym_release WHERE gid=? ORDER BY release_date
            """,
            (source_id,),
        ).fetchall()
        platforms = _unique(row[2] for row in releases)
        languages = _unique(row[4] for row in releases)
        release_date = raw.get("release_date") or ""
        if not release_date:
            release_date = next((row[3] for row in releases if row[3]), "")
        metadata = GameMetadata(
            source="Ymgal",
            source_id=source_id,
            title=raw.get("name") or "",
            title_cn=raw.get("chinese_name") or None,
            cover_url=_ymgal_image(raw.get("main_img")),
            developer=developer,
            release_date=release_date,
            summary=raw.get("introduction") or "",
            score=0,
            media_kind="visual_novel",
            aliases=aliases,
            developers=[developer] if developer else [],
            platforms=platforms,
            languages=languages,
            source_refs={"ymgal": source_id},
            relations=[
                {
                    "id": row[0],
                    "name": row[1],
                    "relation": "发行版本",
                    "source": "ymgal",
                    "url": row[6],
                }
                for row in releases
            ],
            external_urls=[
                {"label": "Ymgal", "url": f"https://www.ymgal.games/ga{source_id}"}
            ],
            content_flags={
                "restricted": bool(raw.get("restricted", False)),
                "country": raw.get("country"),
                "type": raw.get("type_desc"),
            },
            field_sources={"cache": "local", "title": "ymgal"},
        )
        metadata.characters = self._ymgal_characters(connection, source_id)
        metadata.staff = self._ymgal_staff(connection, source_id)
        return metadata

    def _ymgal_characters(self, connection, gid):
        rows = connection.execute(
            "SELECT cid,cv_id,position FROM ym_character WHERE gid=?",
            (gid,),
        ).fetchall()
        result = []
        for cid, cv_id, position in rows:
            character = self._entity(connection, "ymgal", "character", cid)
            if not character:
                continue
            voice = self._entity(connection, "ymgal", "person", cv_id) if cv_id else {}
            result.append(GameCharacter(
                name=character.get("chinese_name") or character.get("name") or "",
                name_jp=character.get("name") if character.get("chinese_name") else None,
                aliases=_extension_names(character),
                cv=voice.get("chinese_name") or voice.get("name") or None,
                summary=character.get("introduction") or "",
                image_url=_ymgal_image(character.get("main_img")),
                role={"1": "main", "2": "side"}.get(position, "appears"),
                gender={1: "男", 2: "女", 3: "双性"}.get(character.get("gender")),
                birthday=character.get("birthday"),
                source_id=cid,
                source="ymgal",
                source_refs={"ymgal": cid},
            ))
        return result

    def _ymgal_staff(self, connection, gid):
        rows = connection.execute(
            """
            SELECT pid,emp_name,emp_desc,job_name FROM ym_staff
            WHERE gid=? ORDER BY rowid
            """,
            (gid,),
        ).fetchall()
        result = []
        for pid, emp_name, emp_desc, job_name in rows:
            person = self._entity(connection, "ymgal", "person", pid) if pid else {}
            result.append({
                "id": pid,
                "name": emp_name or person.get("chinese_name") or person.get("name") or "",
                "relation": job_name or emp_desc or "",
                "source": "ymgal",
            })
        return result
