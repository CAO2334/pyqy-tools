import asyncio
import json
import os
import re
import threading
import unicodedata
from typing import Dict, Iterable, List, Optional, Tuple

from .base import BaseMetadataFetcher, SourceCapabilities
from .models import GameMetadata
from .offline_snapshots import OfflineSnapshotStore


def normalize_search_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)


class LocalFetcher(BaseMetadataFetcher):
    source_name = "Local"
    capabilities = SourceCapabilities(
        characters=True,
        staff=True,
        episodes=True,
        relations=True,
        media_kinds=("anime", "visual_novel", "game", "unknown"),
    )

    def __init__(
        self,
        bangumi_path: Optional[str] = None,
        ymgal_path: Optional[str] = None,
        *,
        data_path: Optional[str] = None,
        vndb_path: Optional[str] = None,
        bangumi_dir: Optional[str] = None,
        ymgal_dir: Optional[str] = None,
        index_path: Optional[str] = None,
    ):
        base_dir = os.path.dirname(bangumi_path or ymgal_path or data_path or "")
        self.data_path = data_path or os.path.join(base_dir or ".", "metadata_records.jsonl")
        self.legacy_paths = {
            "Bangumi": bangumi_path,
            "Ymgal": ymgal_path,
            "VNDB": vndb_path,
        }
        self._records: Dict[Tuple[str, str], GameMetadata] = {}
        self._search_index: Dict[Tuple[str, str], List[str]] = {}
        self._signature = None
        self._lock = threading.RLock()
        self.corrupt_line_count = 0
        self.last_error = ""
        self.snapshot_store = None
        if bangumi_dir or ymgal_dir:
            snapshot_base = os.path.dirname(
                index_path or self.data_path or bangumi_dir or ymgal_dir or "."
            )
            self.snapshot_store = OfflineSnapshotStore(
                bangumi_dir or os.path.join(snapshot_base, "banguimi"),
                ymgal_dir or os.path.join(snapshot_base, "YMGAL"),
                index_path or os.path.join(
                    snapshot_base,
                    "offline_metadata_index.sqlite",
                ),
            )

    def _paths(self) -> Iterable[Tuple[str, str]]:
        yield "Local", self.data_path
        for source, path in self.legacy_paths.items():
            if path and os.path.normcase(path) != os.path.normcase(self.data_path):
                yield source, path

    def _file_signature(self):
        signature = []
        for source, path in self._paths():
            if path and os.path.exists(path):
                stat = os.stat(path)
                signature.append((source, path, stat.st_mtime_ns, stat.st_size))
        return tuple(signature)

    def _ensure_index(self):
        signature = self._file_signature()
        if signature == self._signature:
            return
        with self._lock:
            signature = self._file_signature()
            if signature == self._signature:
                return
            records: Dict[Tuple[str, str], GameMetadata] = {}
            corrupt_count = 0
            for legacy_source, path in self._paths():
                if not path or not os.path.exists(path):
                    continue
                try:
                    with open(path, "r", encoding="utf-8") as file:
                        for line in file:
                            if not line.strip():
                                continue
                            try:
                                data = json.loads(line)
                                metadata = self._parse_record(data, legacy_source)
                                if metadata.source_id:
                                    records[(metadata.source.lower(), metadata.source_id)] = metadata
                            except (TypeError, ValueError, json.JSONDecodeError):
                                corrupt_count += 1
                except OSError as error:
                    self.last_error = str(error)

            self._records = records
            self._search_index = {
                key: self._record_terms(metadata)
                for key, metadata in records.items()
            }
            self.corrupt_line_count = corrupt_count
            self._signature = signature

    @staticmethod
    def _record_terms(metadata: GameMetadata) -> List[str]:
        values = [metadata.title, metadata.title_cn, *metadata.aliases]
        values.extend(
            title.get("text", "")
            for title in metadata.titles
            if isinstance(title, dict)
        )
        return [normalize_search_text(value) for value in values if value]

    @staticmethod
    def _parse_record(data: dict, legacy_source: str) -> GameMetadata:
        if data.get("source") or data.get("source_id"):
            metadata = GameMetadata.from_dict(data)
        else:
            migrated = dict(data)
            migrated["source"] = legacy_source
            migrated["source_id"] = str(data.get("id") or "")
            migrated.setdefault(
                "media_kind",
                "anime" if data.get("type") == 2 else "visual_novel",
            )
            migrated.setdefault("schema_version", 1)
            metadata = GameMetadata.from_dict(migrated)
        if metadata.source.lower() == "local":
            source_refs = metadata.source_refs
            if source_refs:
                source, source_id = next(iter(source_refs.items()))
                metadata.source = source.title() if source != "vndb" else "VNDB"
                metadata.source_id = str(source_id)
        return metadata

    async def search(
        self,
        keyword: str,
        media_kind: str = "visual_novel",
        source_filter: str = "全部",
    ) -> List[GameMetadata]:
        return await asyncio.to_thread(
            self._search_sync,
            keyword,
            media_kind,
            source_filter,
        )

    def _search_sync(
        self,
        keyword: str,
        media_kind: str,
        source_filter: str = "全部",
    ) -> List[GameMetadata]:
        results = []
        if self.snapshot_store and self.snapshot_store.available:
            try:
                results.extend(
                    self.snapshot_store.search(
                        keyword,
                        media_kind,
                        source_filter,
                    )
                )
            except Exception as error:
                self.last_error = str(error)
        self._ensure_index()
        needle = normalize_search_text(keyword)
        if not needle:
            return results[:100]
        requested = str(source_filter or "").casefold()
        for key, terms in self._search_index.items():
            metadata = self._records[key]
            if requested in {"bangumi", "班固米"} and metadata.source.casefold() != "bangumi":
                continue
            if requested in {"ymgal", "月幕"} and metadata.source.casefold() != "ymgal":
                continue
            if requested == "vndb" and metadata.source.casefold() != "vndb":
                continue
            if media_kind not in {"auto", "all", ""} and metadata.media_kind != media_kind:
                if not (
                    media_kind == "visual_novel"
                    and metadata.media_kind == "game"
                ):
                    continue
            if any(needle in term for term in terms):
                copy = GameMetadata.from_dict(metadata.to_dict())
                copy.field_sources.setdefault("cache", "local")
                if not any(
                    existing.source.casefold() == copy.source.casefold()
                    and existing.source_id == copy.source_id
                    for existing in results
                ):
                    results.append(copy)
        return results[:100]

    async def get_details(
        self,
        id: str,
        media_kind: str = "visual_novel",
    ) -> GameMetadata:
        return await asyncio.to_thread(self._get_details_sync, id, media_kind)

    def _get_details_sync(self, id: str, media_kind: str) -> GameMetadata:
        value = str(id or "")
        requested_source = ""
        requested_id = value
        if ":" in value:
            requested_source, requested_id = value.split(":", 1)
            requested_source = requested_source.lower()

        if self.snapshot_store and self.snapshot_store.available:
            snapshot_sources = (
                [requested_source]
                if requested_source in {"bangumi", "ymgal"}
                else ["bangumi", "ymgal"]
            )
            for source in snapshot_sources:
                try:
                    return self.snapshot_store.get_details(
                        source,
                        requested_id,
                        media_kind,
                    )
                except ValueError:
                    continue

        self._ensure_index()

        for (source, source_id), metadata in self._records.items():
            if source_id != requested_id:
                continue
            if requested_source and source != requested_source:
                continue
            if media_kind not in {"auto", "all", ""} and metadata.media_kind not in {
                media_kind,
                "game" if media_kind == "visual_novel" else media_kind,
            }:
                continue
            return GameMetadata.from_dict(metadata.to_dict())
        raise ValueError(f"本地缓存中未找到 {value}")

    async def upsert(self, metadata: GameMetadata):
        await asyncio.to_thread(self._upsert_sync, metadata)

    def _upsert_sync(self, metadata: GameMetadata):
        if not metadata or not metadata.source_id:
            return
        os.makedirs(os.path.dirname(self.data_path) or ".", exist_ok=True)
        with self._lock:
            self._ensure_index()
            key = (metadata.source.lower(), str(metadata.source_id))
            self._records[key] = GameMetadata.from_dict(metadata.to_dict())
            temp_path = f"{self.data_path}.tmp"
            with open(temp_path, "w", encoding="utf-8") as file:
                for record_key in sorted(self._records):
                    record = self._records[record_key]
                    file.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
            os.replace(temp_path, self.data_path)
            self._signature = None
            self._ensure_index()
