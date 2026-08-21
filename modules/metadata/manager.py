import asyncio
import difflib
import os
import re
import threading
import unicodedata
from typing import Dict, Iterable, List, Optional

from PyQt6.QtCore import QThread, pyqtSignal

from ..config_manager import CACHE_DIR, DATA_DIR
from .bangumi import BangumiFetcher
from .http import reset_cancel_event, set_cancel_event
from .local import LocalFetcher
from .models import GameMetadata
from .steam import SteamFetcher
from .vndb import VndbFetcher
from .ymgal import YmgalFetcher


def normalize_title(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)


class MetadataManager:
    def __init__(self, data_dir: Optional[str] = None):
        data_dir = data_dir or CACHE_DIR
        os.makedirs(data_dir, exist_ok=True)
        self.bangumi = BangumiFetcher()
        self.ymgal = YmgalFetcher()
        self.vndb = VndbFetcher()
        self.steam = SteamFetcher(data_dir)
        self.local = LocalFetcher(
            data_path=os.path.join(data_dir, "metadata_records.jsonl"),
            bangumi_dir=os.path.join(DATA_DIR, "banguimi"),
            ymgal_dir=os.path.join(DATA_DIR, "YMGAL"),
            index_path=os.path.join(data_dir, "offline_metadata_index.sqlite"),
        )
        self.sources = {
            "Bangumi": self.bangumi,
            "Ymgal": self.ymgal,
            "VNDB": self.vndb,
            "Steam": self.steam,
            "Local": self.local,
        }
        self.source_status: Dict[str, str] = {}
        self.last_groups: Dict[str, List[GameMetadata]] = {}
        self._search_records: Dict[tuple, GameMetadata] = {}
        self.offline_mode = False

    def set_offline_mode(self, enabled: bool):
        self.offline_mode = bool(enabled)

    @staticmethod
    def _source_filter_matches(name: str, source_filter: str) -> bool:
        requested = str(source_filter or "全部").strip().casefold()
        if requested in {"", "全部", "all", "自动"}:
            return True
        aliases = {
            "bangumi": {"bangumi", "班固米"},
            "ymgal": {"ymgal", "月幕"},
            "vndb": {"vndb"},
            "steam": {"steam"},
            "local": {"local", "本地"},
        }
        return requested in aliases.get(name.casefold(), {name.casefold()})

    @staticmethod
    def _source_supports(fetcher, media_kind: str) -> bool:
        if media_kind in {"auto", "all", ""}:
            return True
        return media_kind in fetcher.capabilities.media_kinds

    async def search_all(
        self,
        keyword: str,
        source_filter: str = "全部",
        media_kind: str = "visual_novel",
    ) -> List[GameMetadata]:
        tasks = []
        task_names = []
        self.source_status = {}
        if self.offline_mode:
            for name in ("Bangumi", "Ymgal", "VNDB", "Steam"):
                self.source_status[name] = "离线模式：未访问网络"
            try:
                results = await self.local.search(
                    keyword,
                    media_kind=media_kind,
                    source_filter=source_filter,
                )
                self.source_status["Local"] = f"离线快照：{len(results)} 条"
                sorted_results = self._sort_results(results, keyword)
                self._search_records.update({
                    (item.source.casefold(), str(item.source_id)): item
                    for item in sorted_results
                })
                self.last_groups = self.group_results(sorted_results)
                return sorted_results
            except Exception as error:
                self.source_status["Local"] = str(error)
                return []
        for name, fetcher in self.sources.items():
            if not self._source_filter_matches(name, source_filter):
                continue
            if not self._source_supports(fetcher, media_kind):
                continue
            tasks.append(self._safe_search(name, fetcher, keyword, media_kind))
            task_names.append(name)
        if not tasks:
            return []

        results_list = await asyncio.gather(*tasks)
        all_results = [
            metadata
            for results in results_list
            for metadata in results
        ]
        sorted_results = self._sort_results(all_results, keyword)
        self._search_records.update({
            (item.source.casefold(), str(item.source_id)): item
            for item in sorted_results
        })
        self.last_groups = self.group_results(sorted_results)
        return sorted_results

    async def _safe_search(
        self,
        name: str,
        fetcher,
        keyword: str,
        media_kind: str,
    ) -> List[GameMetadata]:
        try:
            results = await fetcher.search(keyword, media_kind=media_kind)
            error = getattr(fetcher, "last_error", "")
            self.source_status[name] = error or f"完成：{len(results)} 条"
            return results
        except Exception as error:
            self.source_status[name] = str(error)
            return []

    async def get_details(
        self,
        source: str,
        id: str,
        media_kind: str = "visual_novel",
    ) -> Optional[GameMetadata]:
        source_name = self._canonical_source_name(source)
        fetcher = self.sources.get(source_name)
        if self.offline_mode and source_name != "Local":
            self.source_status[source_name] = "离线模式：使用本地缓存"
        elif fetcher and source_name != "Local":
            try:
                metadata = await fetcher.get_details(id, media_kind=media_kind)
                search_hint = self._search_records.get(
                    (source_name.casefold(), str(id))
                )
                if search_hint:
                    if not metadata.developer and search_hint.developer:
                        metadata.developer = search_hint.developer
                        metadata.developers = list(search_hint.developers)
                    if not metadata.score and search_hint.score:
                        metadata.score = search_hint.score
                    metadata.scores.update(search_hint.scores)
                    metadata.source_refs.update(search_hint.source_refs)
                await self.local.upsert(metadata)
                self.source_status[source_name] = "详情获取完成"
                return metadata
            except Exception as error:
                self.source_status[source_name] = str(error)

        try:
            cached_id = str(id)
            if source_name and source_name != "Local":
                cached_id = f"{source_name.lower()}:{id}"
            cached = await self.local.get_details(cached_id, media_kind=media_kind)
            cached.field_sources.setdefault("cache", "local")
            return cached
        except Exception as error:
            self.source_status["Local"] = str(error)
            return None

    async def get_details_many(
        self,
        records: Iterable[GameMetadata],
        media_kind: str = "visual_novel",
    ) -> List[GameMetadata]:
        """Fetch every selected source concurrently and keep successful fallbacks."""
        unique_records = []
        seen = set()
        for record in records:
            if not record:
                continue
            key = (record.source.casefold(), str(record.source_id))
            if not key[1] or key in seen:
                continue
            seen.add(key)
            unique_records.append(record)
        if not unique_records:
            return []

        results = await asyncio.gather(*[
            self.get_details(
                record.source,
                record.source_id,
                record.media_kind or media_kind,
            )
            for record in unique_records
        ])
        return [result for result in results if result is not None]

    async def cache_record(self, metadata: Optional[GameMetadata]):
        if metadata:
            await self.local.upsert(metadata)

    @staticmethod
    def _canonical_source_name(source: str) -> str:
        value = str(source or "").strip().casefold()
        return {
            "bangumi": "Bangumi",
            "ymgal": "Ymgal",
            "vndb": "VNDB",
            "steam": "Steam",
            "local": "Local",
            "本地": "Local",
            "月幕": "Ymgal",
        }.get(value, str(source or ""))

    @staticmethod
    def _titles(item: GameMetadata) -> List[str]:
        values = [item.title, item.title_cn, *item.aliases]
        values.extend(
            title.get("text", "")
            for title in item.titles
            if isinstance(title, dict)
        )
        return [value for value in values if value]

    def _sort_results(
        self,
        results: List[GameMetadata],
        keyword: str,
    ) -> List[GameMetadata]:
        query = normalize_title(keyword)
        for item in results:
            titles = [normalize_title(value) for value in self._titles(item)]
            exact = any(value == query for value in titles)
            starts = any(value.startswith(query) for value in titles if query)
            similarity = max(
                (difflib.SequenceMatcher(None, query, value).ratio() for value in titles),
                default=0.0,
            )
            item.match_score = (
                (1.0 if exact else 0.0)
                + (0.4 if starts else 0.0)
                + similarity
                + min(max(float(item.score or 0.0), 0.0), 10.0) / 100.0
            )
        return sorted(results, key=lambda item: item.match_score, reverse=True)

    @staticmethod
    def candidate_group_key(item: GameMetadata) -> str:
        title = normalize_title(item.title_cn or item.title)
        year_match = re.search(r"\d{4}", str(item.release_date or ""))
        year = year_match.group(0) if year_match else ""
        developer = normalize_title(item.developer.split(",")[0] if item.developer else "")
        return f"{title}|{year}|{developer}"

    @classmethod
    def _same_candidate(
        cls,
        left: GameMetadata,
        right: GameMetadata,
    ) -> bool:
        left_titles = {normalize_title(value) for value in cls._titles(left) if value}
        right_titles = {normalize_title(value) for value in cls._titles(right) if value}
        if not left_titles.intersection(right_titles):
            return False

        left_year = re.search(r"\d{4}", str(left.release_date or ""))
        right_year = re.search(r"\d{4}", str(right.release_date or ""))
        if left_year and right_year and left_year.group(0) != right_year.group(0):
            return False

        left_developer = normalize_title(
            left.developer.split(",")[0] if left.developer else ""
        )
        right_developer = normalize_title(
            right.developer.split(",")[0] if right.developer else ""
        )
        if left_developer and right_developer and left_developer != right_developer:
            return False
        return True

    def group_results(
        self,
        results: Iterable[GameMetadata],
    ) -> Dict[str, List[GameMetadata]]:
        groups: Dict[str, List[GameMetadata]] = {}
        for item in results:
            matched_key = None
            for key, group in groups.items():
                if any(self._same_candidate(item, existing) for existing in group):
                    matched_key = key
                    break
            if matched_key is None:
                matched_key = self.candidate_group_key(item)
                suffix = 2
                base_key = matched_key
                while matched_key in groups:
                    matched_key = f"{base_key}#{suffix}"
                    suffix += 1
                groups[matched_key] = []
            groups[matched_key].append(item)
        return groups

    @staticmethod
    def merge_records(
        records: List[GameMetadata],
        primary_source: Optional[str] = None,
    ) -> Optional[GameMetadata]:
        if not records:
            return None
        primary = next(
            (
                item for item in records
                if item.source.casefold() == str(primary_source or "").casefold()
            ),
            records[0],
        )
        merged = GameMetadata.from_dict(primary.to_dict())
        for item in records:
            merged.source_refs.update(item.source_refs)
            merged.scores.update(item.scores)
            merged.field_sources.update({
                key: value
                for key, value in item.field_sources.items()
                if key not in merged.field_sources
            })
            for attr in (
                "aliases",
                "developers",
                "platforms",
                "languages",
                "tags",
                "staff",
                "episodes",
                "relations",
                "external_urls",
            ):
                current = getattr(merged, attr)
                for value in getattr(item, attr):
                    if value not in current:
                        current.append(value)
            if not merged.title_cn and item.title_cn:
                merged.title_cn = item.title_cn
                merged.field_sources["title_cn"] = item.source.lower()
            if not merged.summary and item.summary:
                merged.summary = item.summary
                merged.field_sources["summary"] = item.source.lower()
            if not merged.cover_url and item.cover_url:
                merged.cover_url = item.cover_url
                merged.field_sources["cover_url"] = item.source.lower()
            existing_ids = {
                (character.source or "", character.source_id or "", character.name)
                for character in merged.characters
            }
            for character in item.characters:
                key = (character.source or "", character.source_id or "", character.name)
                if key not in existing_ids:
                    merged.characters.append(character)
                    existing_ids.add(key)
        return merged

    @classmethod
    def merge_records_with_preferences(
        cls,
        records: List[GameMetadata],
        field_sources: Optional[Dict[str, str]] = None,
        primary_source: Optional[str] = None,
    ) -> Optional[GameMetadata]:
        """Refresh linked records while honoring choices saved by the merge dialog."""
        merged = cls.merge_records(records, primary_source)
        if not merged:
            return None
        preferences = {
            str(field): str(source).casefold()
            for field, source in (field_sources or {}).items()
            if source
        }
        valid_fields = (
            "title_cn",
            "title",
            "summary",
            "cover_url",
            "developer",
            "release_date",
            "tags",
            "platforms",
            "languages",
            "characters",
            "staff",
            "relations",
        )
        for attr in valid_fields:
            preferred = preferences.get(attr, "")
            if not preferred or preferred == "multiple":
                continue
            record = next(
                (
                    item for item in records
                    if item.source.casefold() == preferred
                    and getattr(item, attr) not in (None, "", [], {})
                ),
                None,
            )
            if record is None:
                continue
            value = getattr(record, attr)
            setattr(merged, attr, list(value) if isinstance(value, list) else value)
            merged.field_sources[attr] = preferred
        if merged.developer:
            merged.developers = [
                value.strip()
                for value in merged.developer.split(",")
                if value.strip()
            ]
        return merged


class MetadataWorker(QThread):
    search_finished = pyqtSignal(list)
    details_finished = pyqtSignal(object)
    details_many_finished = pyqtSignal(list)
    status_changed = pyqtSignal(dict)

    def __init__(self, manager: MetadataManager):
        super().__init__()
        self.manager = manager
        self.keywords: List[str] = []
        self.mode = "search"
        self.target_source = ""
        self.target_id = ""
        self.source_filter = "全部"
        self.media_kind = "visual_novel"
        self.target_records: List[GameMetadata] = []
        self._cancel_event = threading.Event()

    def search(
        self,
        keyword: str,
        exe_filename: str = None,
        source: str = "全部",
        media_kind: str = "visual_novel",
    ):
        self.keywords = self._generate_search_keywords(keyword, exe_filename)
        self.mode = "search"
        self.source_filter = source
        self.media_kind = media_kind

    @staticmethod
    def _generate_search_keywords(title: str, exe_path: str) -> List[str]:
        base_title = str(title or "").strip()
        keywords = [base_title] if base_title else []
        if not exe_path:
            return keywords
        filename = os.path.splitext(os.path.basename(exe_path))[0]
        clean_name = filename.replace("_", " ")
        clean_name = re.sub(r"\bv?(\d+\.)+\d+\b", "", clean_name)
        clean_name = re.sub(r"v\d+", "", clean_name, flags=re.IGNORECASE)
        clean_name = re.sub(r"\[.*?\]|\(.*?\)", "", clean_name).strip()
        if not clean_name or len(clean_name) < 2:
            return keywords
        if not base_title:
            return [clean_name]
        ratio = difflib.SequenceMatcher(
            None,
            base_title.casefold(),
            clean_name.casefold(),
        ).ratio()
        if ratio < 0.85:
            keywords.append(clean_name)
        return keywords

    def get_details(
        self,
        source: str,
        id: str,
        media_kind: str = "visual_novel",
    ):
        self.target_source = source
        self.target_id = id
        self.media_kind = media_kind
        self.mode = "details"
        self.start()

    def get_details_many(
        self,
        records: Iterable[GameMetadata],
        media_kind: str = "visual_novel",
    ):
        self.target_records = list(records or [])
        self.media_kind = media_kind
        self.mode = "details_many"
        self.start()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        cancel_token = set_cancel_event(self._cancel_event)
        try:
            if self.mode == "search":
                tasks = [
                    self.manager.search_all(
                        keyword,
                        self.source_filter,
                        self.media_kind,
                    )
                    for keyword in self.keywords
                ]
                results_lists = loop.run_until_complete(asyncio.gather(*tasks)) if tasks else []
                results = [
                    item
                    for result_list in results_lists
                    for item in result_list
                ]
                primary_keyword = self.keywords[0] if self.keywords else ""
                results = self.manager._sort_results(results, primary_keyword)
                self.search_finished.emit(self._deduplicate(results))
            elif self.mode == "details":
                result = loop.run_until_complete(
                    self.manager.get_details(
                        self.target_source,
                        self.target_id,
                        self.media_kind,
                    )
                )
                self.details_finished.emit(result)
            else:
                results = loop.run_until_complete(
                    self.manager.get_details_many(
                        self.target_records,
                        self.media_kind,
                    )
                )
                self.details_many_finished.emit(results)
            self.status_changed.emit(dict(self.manager.source_status))
        except (asyncio.CancelledError, Exception):
            if self.mode == "search":
                self.search_finished.emit([])
            elif self.mode == "details":
                self.details_finished.emit(None)
            else:
                self.details_many_finished.emit([])
            self.status_changed.emit(dict(self.manager.source_status))
        finally:
            reset_cancel_event(cancel_token)
            loop.close()

    @staticmethod
    def _deduplicate(results: Iterable[GameMetadata]) -> List[GameMetadata]:
        seen = set()
        unique = []
        for item in results:
            key = (item.source.casefold(), str(item.source_id))
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        return unique
