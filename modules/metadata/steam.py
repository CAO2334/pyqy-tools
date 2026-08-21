"""Steam metadata adapter backed by Valve's official Web API catalog."""

from __future__ import annotations

import asyncio
import os
import time
from typing import List

from ..config_manager import CACHE_DIR
from ..game_library.repository import GameLibraryConfig
from ..game_library.steam_web import SteamCatalog, SteamWebApiClient
from .base import BaseMetadataFetcher, SourceCapabilities
from .models import GameMetadata


class SteamFetcher(BaseMetadataFetcher):
    source_name = "Steam"
    capabilities = SourceCapabilities(media_kinds=("game",))

    def __init__(self, data_dir: str = CACHE_DIR):
        self.config = GameLibraryConfig(
            os.path.join(data_dir, "game_library_config.json"),
            legacy_path=os.path.join(data_dir, "config.json"),
        )
        self.catalog = SteamCatalog(os.path.join(data_dir, "steam_catalog.sqlite"))
        self.last_error = ""

    def _client(self) -> SteamWebApiClient:
        api_key = os.environ.get("STEAM_WEB_API_KEY", "").strip()
        if not api_key:
            api_key = self.config.get_secret("steam_api_key")
        return SteamWebApiClient(api_key)

    async def _ensure_catalog(self):
        if self.catalog.last_sync and time.time() - self.catalog.last_sync < 24 * 60 * 60:
            return
        await asyncio.to_thread(self.catalog.sync, self._client())

    @staticmethod
    def _metadata(value: dict) -> GameMetadata:
        app_id = str(value.get("app_id") or "")
        name = str(value.get("name") or f"Steam App {app_id}")
        score = float(value.get("match_score") or 0.0)
        return GameMetadata(
            source="Steam",
            source_id=app_id,
            title=name,
            cover_url="",
            developer="",
            release_date="",
            summary="",
            score=score * 10,
            media_kind="game",
            source_refs={"steam": app_id},
            external_urls=[{
                "label": "Steam",
                "url": f"https://store.steampowered.com/app/{app_id}/",
            }],
            field_sources={"title": "steam"},
            match_score=score,
        )

    async def search(self, keyword: str, media_kind: str = "game") -> List[GameMetadata]:
        if media_kind not in {"game", "auto", "all", ""}:
            return []
        try:
            await self._ensure_catalog()
            rows = await asyncio.to_thread(self.catalog.search, keyword, 20)
            self.last_error = ""
            return [self._metadata(row) for row in rows]
        except Exception as error:
            self.last_error = str(error)
            return []

    async def get_details(self, id: str, media_kind: str = "game") -> GameMetadata:
        app_id = str(id or "")
        if not app_id.isdigit():
            raise ValueError("Steam AppID 必须为数字")
        await self._ensure_catalog()
        exact = await asyncio.to_thread(self.catalog.get, app_id)
        if exact is None:
            exact = {"app_id": app_id, "name": f"Steam App {app_id}", "match_score": 1.0}
        return self._metadata(exact)
