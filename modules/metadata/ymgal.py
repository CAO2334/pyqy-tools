import asyncio
import os
import time
from typing import Any, Dict, List, Optional

import aiohttp

from .base import BaseMetadataFetcher, SourceCapabilities
from .http import MetadataHttpClient, MetadataHttpError
from .models import GameCharacter, GameMetadata


class YmgalFetcher(BaseMetadataFetcher):
    source_name = "Ymgal"
    BASE_URL = "https://www.ymgal.games"
    capabilities = SourceCapabilities(
        characters=True,
        staff=True,
        relations=True,
        media_kinds=("visual_novel",),
    )

    def __init__(self):
        self.client_id = os.environ.get("YMGAL_CLIENT_ID", "ymgal").strip()
        self.client_secret = os.environ.get("YMGAL_CLIENT_SECRET", "luna0327").strip()
        self._access_token: Optional[str] = None
        self._token_expiry = 0.0
        self._token_lock = asyncio.Lock()
        self.http = MetadataHttpClient(self.source_name, minimum_interval=0.45)
        self.last_error = ""

    async def _get_token(
        self,
        session: aiohttp.ClientSession,
        *,
        force_refresh: bool = False,
    ) -> str:
        async with self._token_lock:
            if (
                not force_refresh
                and self._access_token
                and time.time() < self._token_expiry
            ):
                return self._access_token

            data = await self.http.request_json(
                session,
                "GET",
                f"{self.BASE_URL}/oauth/token",
                params={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "scope": "public",
                },
            )
            token = str(data.get("access_token") or "")
            if not token:
                raise ValueError("Ymgal 鉴权响应中缺少 access_token")
            self._access_token = token
            self._token_expiry = time.time() + max(60, int(data.get("expires_in", 3600) or 3600) - 60)
            return token

    async def _headers(
        self,
        session: aiohttp.ClientSession,
        *,
        force_refresh: bool = False,
    ) -> Dict[str, str]:
        token = await self._get_token(session, force_refresh=force_refresh)
        return {
            "Authorization": f"Bearer {token}",
            "version": "1",
            "Accept": "application/json;charset=utf-8",
        }

    async def _authorized_get(
        self,
        session: aiohttp.ClientSession,
        path: str,
        params: Dict[str, Any],
        *,
        cache_ttl: float = 0.0,
        negative_ttl: float = 0.0,
    ) -> Dict[str, Any]:
        try:
            headers = await self._headers(session)
            return await self.http.request_json(
                session,
                "GET",
                f"{self.BASE_URL}{path}",
                headers=headers,
                params=params,
                cache_ttl=cache_ttl,
                negative_ttl=negative_ttl,
            )
        except MetadataHttpError as error:
            if error.status != 401:
                raise
            self._access_token = None
            self._token_expiry = 0
            headers = await self._headers(session, force_refresh=True)
            return await self.http.request_json(
                session,
                "GET",
                f"{self.BASE_URL}{path}",
                headers=headers,
                params=params,
                cache_ttl=cache_ttl,
                negative_ttl=negative_ttl,
            )

    @staticmethod
    def _unwrap(data: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError("Ymgal 返回了无效响应")
        if data.get("success") is False:
            code = data.get("code", "")
            message = data.get("msg") or data.get("message") or "未知业务错误"
            raise ValueError(f"Ymgal {code}: {message}")
        value = data.get("data")
        return value if isinstance(value, dict) else {}

    async def search(self, keyword: str, media_kind: str = "visual_novel") -> List[GameMetadata]:
        if media_kind == "anime":
            return []
        keyword = str(keyword or "").strip()
        if not keyword:
            return []
        try:
            async with aiohttp.ClientSession() as session:
                response = await self._authorized_get(
                    session,
                    "/open/archive/search-game",
                    {
                        "mode": "list",
                        "keyword": keyword[:95],
                        "pageNum": 1,
                        "pageSize": 20,
                    },
                    cache_ttl=30 * 60,
                )
            page = self._unwrap(response)
            self.last_error = ""
            return [
                self._map_search_result_to_metadata(item)
                for item in page.get("result", [])
                if isinstance(item, dict)
            ]
        except Exception as error:
            self.last_error = str(error)
            return []

    async def get_details(
        self,
        id: str,
        media_kind: str = "visual_novel",
    ) -> GameMetadata:
        game_id = str(id or "")
        async with aiohttp.ClientSession() as session:
            response = await self._authorized_get(
                session,
                "/open/archive",
                {"gid": game_id},
                cache_ttl=24 * 60 * 60,
                negative_ttl=10 * 60,
            )
            detail = self._unwrap(response)
            game = detail.get("game") or {}
            if not game:
                raise ValueError(f"Ymgal 未找到作品 {game_id}")
            developer_name = await self._fetch_organization_name(
                session,
                game.get("developerId"),
            )

        metadata = self._map_detail_to_metadata(game, game_id, developer_name)
        metadata.characters = self._map_characters(
            game.get("characters") or [],
            detail.get("cidMapping") or {},
            detail.get("pidMapping") or {},
        )
        metadata.staff = self._map_staff(
            game.get("staff") or [],
            detail.get("pidMapping") or {},
        )
        self.last_error = ""
        return metadata

    async def _fetch_organization_name(
        self,
        session: aiohttp.ClientSession,
        organization_id: Any,
    ) -> str:
        if organization_id in (None, ""):
            return ""
        try:
            response = await self._authorized_get(
                session,
                "/open/archive",
                {"orgId": str(organization_id)},
                cache_ttl=24 * 60 * 60,
                negative_ttl=10 * 60,
            )
            data = self._unwrap(response)
            organization = data.get("organization") or data.get("org") or data
            if isinstance(organization, dict):
                return (
                    organization.get("chineseName")
                    or organization.get("name")
                    or ""
                )
        except Exception:
            return ""
        return ""

    @staticmethod
    def _mapping_value(mapping: Any, key: Any) -> Dict[str, Any]:
        if not isinstance(mapping, dict):
            return {}
        value = mapping.get(str(key))
        if value is None:
            value = mapping.get(key)
        return value if isinstance(value, dict) else {}

    def _map_characters(
        self,
        relations: List[Dict[str, Any]],
        character_mapping: Dict[str, Any],
        person_mapping: Dict[str, Any],
    ) -> List[GameCharacter]:
        result = []
        for relation in relations:
            if not isinstance(relation, dict):
                continue
            character_id = str(relation.get("cid") or "")
            character = self._mapping_value(character_mapping, character_id)
            cv_id = str(relation.get("cvId") or "")
            person = self._mapping_value(person_mapping, cv_id)
            position = relation.get("characterPosition")
            role = {1: "main", 2: "side", "1": "main", "2": "side"}.get(position, "appears")
            images = character.get("mainImg") or character.get("image") or ""
            aliases = character.get("aliases") or character.get("alias") or []
            if isinstance(aliases, str):
                aliases = [aliases]
            gender = {0: None, 1: "男", 2: "女", 3: "双性", "1": "男", "2": "女", "3": "双性"}.get(
                character.get("gender")
            )
            result.append(GameCharacter(
                name=character.get("chineseName") or character.get("name") or "",
                name_jp=character.get("name") if character.get("chineseName") else None,
                aliases=[str(value) for value in aliases if value],
                cv=person.get("chineseName") or person.get("name") or None,
                summary=character.get("introduction") or character.get("description"),
                image_url=images,
                role=role,
                gender=gender,
                source_id=character_id,
                source="ymgal",
                source_refs={"ymgal": character_id} if character_id else {},
            ))
        return result

    def _map_staff(
        self,
        rows: List[Dict[str, Any]],
        person_mapping: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        result = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            person_id = str(row.get("pid") or "")
            person = self._mapping_value(person_mapping, person_id)
            result.append({
                "id": person_id,
                "name": (
                    row.get("emp_name")
                    or person.get("chineseName")
                    or person.get("name")
                    or ""
                ),
                "relation": row.get("job_name") or "",
                "source": "ymgal",
            })
        return result

    def _map_search_result_to_metadata(self, item: Dict[str, Any]) -> GameMetadata:
        source_id = str(item.get("id") or item.get("gid") or "")
        try:
            score = float(item.get("score", 0) or 0)
        except (TypeError, ValueError):
            score = 0.0
        developer = item.get("orgName") or ""
        return GameMetadata(
            source=self.source_name,
            source_id=source_id,
            title=item.get("name") or "",
            title_cn=item.get("chineseName") or None,
            cover_url=item.get("mainImg") or "",
            developer=developer,
            release_date=item.get("releaseDate") or "",
            summary="",
            score=score,
            media_kind="visual_novel",
            developers=[developer] if developer else [],
            source_refs={"ymgal": source_id},
            scores={"ymgal": {"score": score, "scale": 10}} if score else {},
            field_sources={
                "title": "ymgal",
                "title_cn": "ymgal",
                "developers": "ymgal",
            },
        )

    def _map_detail_to_metadata(
        self,
        item: Dict[str, Any],
        id: str,
        developer_name: str,
    ) -> GameMetadata:
        source_id = str(item.get("gid") or id)
        aliases = item.get("aliases") or item.get("alias") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        releases = item.get("releases") or []
        platforms = []
        languages = []
        relations = []
        for release in releases:
            if not isinstance(release, dict):
                continue
            platform = release.get("platform") or release.get("platformName")
            language = release.get("language") or release.get("languageName")
            if platform and platform not in platforms:
                platforms.append(str(platform))
            if language and language not in languages:
                languages.append(str(language))
            relations.append({
                "id": str(release.get("releaseId") or release.get("id") or ""),
                "name": release.get("releaseName") or release.get("name") or "",
                "relation": "发行版本",
                "source": "ymgal",
            })
        return GameMetadata(
            source=self.source_name,
            source_id=source_id,
            title=item.get("name") or "",
            title_cn=item.get("chineseName") or None,
            cover_url=item.get("mainImg") or "",
            developer=developer_name,
            release_date=item.get("releaseDate") or "",
            summary=item.get("introduction") or "",
            score=float(item.get("score", 0) or 0),
            media_kind="visual_novel",
            aliases=[str(value) for value in aliases if value],
            developers=[developer_name] if developer_name else [],
            platforms=platforms,
            languages=languages,
            source_refs={"ymgal": source_id},
            relations=relations,
            content_flags={
                "restricted": bool(item.get("restricted", False)),
                "country": item.get("country"),
                "type": item.get("typeDesc"),
            },
            field_sources={
                "title": "ymgal",
                "title_cn": "ymgal",
                "summary": "ymgal",
                "developers": "ymgal",
                "characters": "ymgal",
            },
        )
