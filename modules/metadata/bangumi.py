import asyncio
import os
from typing import Any, Dict, List, Optional

import aiohttp

from .base import BaseMetadataFetcher, SourceCapabilities
from .http import MetadataHttpClient, MetadataHttpError
from .models import GameCharacter, GameMetadata


class BangumiFetcher(BaseMetadataFetcher):
    source_name = "Bangumi"
    BASE_URL = "https://api.bgm.tv/v0"
    capabilities = SourceCapabilities(
        characters=True,
        staff=True,
        episodes=True,
        relations=True,
        calendar=True,
        media_kinds=("anime", "visual_novel", "game"),
    )

    def __init__(self):
        self.http = MetadataHttpClient(self.source_name, minimum_interval=0.12)
        self.last_error = ""

    @staticmethod
    def get_headers() -> Dict[str, str]:
        headers = {
            "User-Agent": os.environ.get(
                "BANGUMI_USER_AGENT",
                "PotatoToolbox-AnimeManager/2.0 (Windows desktop metadata client)",
            ).strip(),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        access_token = os.environ.get("BANGUMI_ACCESS_TOKEN", "").strip()
        if access_token:
            headers["Authorization"] = f"Bearer {access_token}"
        return headers

    @staticmethod
    def _subject_types(media_kind: str) -> List[int]:
        if media_kind == "anime":
            return [2]
        if media_kind in {"visual_novel", "game"}:
            return [4]
        return [2, 4]

    async def search(self, keyword: str, media_kind: str = "visual_novel") -> List[GameMetadata]:
        keyword = str(keyword or "").strip()
        if not keyword:
            return []
        payload = {
            "keyword": keyword,
            "sort": "match",
            "filter": {"type": self._subject_types(media_kind)},
        }
        params = {"limit": 20, "offset": 0}
        try:
            async with aiohttp.ClientSession() as session:
                data = await self.http.request_json(
                    session,
                    "POST",
                    f"{self.BASE_URL}/search/subjects",
                    headers=self.get_headers(),
                    params=params,
                    json=payload,
                    cache_ttl=10 * 60,
                )
            self.last_error = ""
            return [
                self._map_subject_to_metadata(subject, requested_kind=media_kind)
                for subject in data.get("data", [])
                if isinstance(subject, dict)
            ]
        except Exception as error:
            self.last_error = str(error)
            return []

    async def get_details(
        self,
        id: str,
        media_kind: str = "visual_novel",
    ) -> GameMetadata:
        subject_id = str(id)
        headers = self.get_headers()
        async with aiohttp.ClientSession() as session:
            subject = await self.http.request_json(
                session,
                "GET",
                f"{self.BASE_URL}/subjects/{subject_id}",
                headers=headers,
                cache_ttl=24 * 60 * 60,
                negative_ttl=10 * 60,
            )
            actual_kind = self._media_kind(subject, media_kind)
            tasks = [
                self._optional_get(session, f"/subjects/{subject_id}/characters", []),
                self._optional_get(session, f"/subjects/{subject_id}/persons", []),
                self._optional_get(session, f"/subjects/{subject_id}/subjects", []),
            ]
            if actual_kind == "anime":
                tasks.append(self._fetch_episodes(session, subject_id))
            else:
                tasks.append(asyncio.sleep(0, result=[]))
            characters_data, staff, relations, episodes = await asyncio.gather(*tasks)

        metadata = self._map_subject_to_metadata(subject, requested_kind=actual_kind)
        metadata.characters = [
            self._map_to_character(item)
            for item in characters_data
            if isinstance(item, dict)
        ]
        metadata.staff = self._map_staff(staff)
        metadata.relations = self._map_relations(relations)
        metadata.episodes = [dict(item) for item in episodes if isinstance(item, dict)]
        self.last_error = ""
        return metadata

    async def _optional_get(
        self,
        session: aiohttp.ClientSession,
        path: str,
        default: Any,
    ) -> Any:
        try:
            return await self.http.request_json(
                session,
                "GET",
                f"{self.BASE_URL}{path}",
                headers=self.get_headers(),
                cache_ttl=6 * 60 * 60,
                negative_ttl=10 * 60,
            )
        except MetadataHttpError:
            return default

    async def _fetch_episodes(
        self,
        session: aiohttp.ClientSession,
        subject_id: str,
    ) -> List[Dict[str, Any]]:
        offset = 0
        collected: List[Dict[str, Any]] = []
        while True:
            data = await self._optional_get(
                session,
                f"/episodes?subject_id={subject_id}&limit=200&offset={offset}",
                {},
            )
            if not isinstance(data, dict):
                break
            page = data.get("data") or []
            collected.extend(item for item in page if isinstance(item, dict))
            total = int(data.get("total", len(collected)) or len(collected))
            offset += len(page)
            if not page or offset >= total:
                break
        return collected

    @staticmethod
    def _media_kind(subject: Dict[str, Any], requested_kind: str) -> str:
        subject_type = subject.get("type")
        if subject_type == 2:
            return "anime"
        if subject_type == 4:
            return "visual_novel" if requested_kind == "visual_novel" else "game"
        return requested_kind if requested_kind != "auto" else "unknown"

    @staticmethod
    def _infobox_values(subject: Dict[str, Any]) -> Dict[str, str]:
        result: Dict[str, str] = {}
        for item in subject.get("infobox") or []:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            value = item.get("value")
            if isinstance(value, list):
                parts = []
                for entry in value:
                    if isinstance(entry, dict):
                        text = entry.get("v") or entry.get("k")
                    else:
                        text = entry
                    if text:
                        parts.append(str(text))
                value = ", ".join(parts)
            if key and value not in (None, ""):
                result[key] = str(value)
        return result

    @classmethod
    def _find_infobox_value(
        cls,
        subject: Dict[str, Any],
        candidates: tuple,
    ) -> str:
        for key, value in cls._infobox_values(subject).items():
            lowered = key.casefold()
            if any(candidate.casefold() in lowered for candidate in candidates):
                return value
        return ""

    def _map_subject_to_metadata(
        self,
        subject: Dict[str, Any],
        *,
        requested_kind: str,
    ) -> GameMetadata:
        images = subject.get("images") or {}
        rating = subject.get("rating") or {}
        tags_data = subject.get("tags") or []
        tags_data = sorted(
            (tag for tag in tags_data if isinstance(tag, dict)),
            key=lambda tag: tag.get("count", 0) or 0,
            reverse=True,
        )
        aliases = []
        alias_text = self._find_infobox_value(subject, ("别名", "alias"))
        if alias_text:
            aliases = [part.strip() for part in alias_text.replace("；", ",").split(",") if part.strip()]

        developer = self._find_infobox_value(
            subject,
            ("开发", "制作", "developer", "发行", "publisher"),
        )
        platforms_text = self._find_infobox_value(subject, ("平台", "platform"))
        platforms = [
            part.strip()
            for part in platforms_text.replace("、", ",").replace("/", ",").split(",")
            if part.strip()
        ]
        source_id = str(subject.get("id") or "")
        score = float(rating.get("score", 0.0) or 0.0)
        kind = self._media_kind(subject, requested_kind)
        return GameMetadata(
            source=self.source_name,
            source_id=source_id,
            title=subject.get("name") or "",
            title_cn=subject.get("name_cn") or None,
            cover_url=(
                images.get("large")
                or images.get("common")
                or images.get("medium")
                or ""
            ),
            developer=developer,
            release_date=subject.get("date") or "",
            summary=subject.get("summary") or "",
            score=score,
            tags=[tag.get("name") for tag in tags_data[:20] if tag.get("name")],
            media_kind=kind,
            aliases=aliases,
            platforms=platforms,
            source_refs={"bangumi": source_id},
            scores={
                "bangumi": {
                    "score": score,
                    "votes": int(rating.get("total", 0) or 0),
                    "scale": 10,
                }
            },
            external_urls=[
                {"label": "Bangumi", "url": f"https://bgm.tv/subject/{source_id}"}
            ] if source_id else [],
            content_flags={"nsfw": bool(subject.get("nsfw", False))},
            field_sources={
                "title": "bangumi",
                "title_cn": "bangumi",
                "summary": "bangumi",
                "tags": "bangumi",
                "score": "bangumi",
            },
        )

    def _map_to_character(self, item: Dict[str, Any]) -> GameCharacter:
        images = item.get("images") or {}
        actors = item.get("actors") or []
        cv_names = [
            actor.get("name")
            for actor in actors
            if isinstance(actor, dict) and actor.get("name")
        ]
        source_id = str(item.get("id") or "")
        relation = item.get("relation") or ""
        return GameCharacter(
            name=item.get("name") or "",
            cv=", ".join(cv_names) or None,
            image_url=images.get("large") or images.get("medium") or images.get("grid") or "",
            role={"主角": "main", "配角": "side", "客串": "appears"}.get(relation, relation),
            source_id=source_id,
            source="bangumi",
            source_refs={"bangumi": source_id} if source_id else {},
        )

    @staticmethod
    def _map_staff(items: Any) -> List[Dict[str, Any]]:
        result = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            result.append({
                "id": str(item.get("id") or ""),
                "name": item.get("name") or "",
                "relation": item.get("relation") or "",
                "images": item.get("images") or {},
                "source": "bangumi",
            })
        return result

    @staticmethod
    def _map_relations(items: Any) -> List[Dict[str, Any]]:
        result = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            result.append({
                "id": str(item.get("id") or ""),
                "name": item.get("name_cn") or item.get("name") or "",
                "name_orig": item.get("name") or "",
                "relation": item.get("relation") or "",
                "type": item.get("type"),
                "source": "bangumi",
            })
        return result
