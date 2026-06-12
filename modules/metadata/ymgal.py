import aiohttp
import asyncio
import time
from typing import List, Optional, Dict, Any
from .base import BaseMetadataFetcher
from .models import GameMetadata, GameCharacter

class YmgalFetcher(BaseMetadataFetcher):
    BASE_URL = "https://www.ymgal.games"
    CLIENT_ID = "ymgal"
    CLIENT_SECRET = "luna0327"

    def __init__(self):
        self._access_token: Optional[str] = None
        self._token_expiry: float = 0
        self._token_lock = asyncio.Lock()

    async def _get_token(self) -> str:
        async with self._token_lock:
            if self._access_token and time.time() < self._token_expiry:
                return self._access_token

            url = f"{self.BASE_URL}/oauth/token"
            params = {
                "grant_type": "client_credentials",
                "client_id": self.CLIENT_ID,
                "client_secret": self.CLIENT_SECRET,
                "scope": "public"
            }

            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(url, params=params) as response:
                        if response.status != 200:
                            print(f"Ymgal token fetch failed: {response.status}")
                            # fallback or raise, but maybe retry logic is needed?
                            # For now return empty string which will cause auth error later
                            return ""

                        data = await response.json()
                        self._access_token = data.get("access_token")
                        expires_in = data.get("expires_in", 3600)
                        # buffer time 60s
                        self._token_expiry = time.time() + expires_in - 60
                        return self._access_token
            except Exception as e:
                print(f"Ymgal token error: {e}")
                return ""

    async def _get_headers(self) -> Dict[str, str]:
        token = await self._get_token()
        return {
            "Authorization": f"Bearer {token}",
            "version": "1",
            "Accept": "application/json"
        }

    async def search(self, keyword: str) -> List[GameMetadata]:
        url = f"{self.BASE_URL}/open/archive/search-game"
        params = {
            "mode": "list",
            "keyword": keyword,
            "pageNum": 1,
            "pageSize": 20
        }

        try:
            headers = await self._get_headers()
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers, params=params) as response:
                    if response.status != 200:
                        print(f"Ymgal search failed: {response.status}")
                        return []

                    data = await response.json()
                    # The format of list mode search response:
                    # data is a Page object, "result" key holds the array?
                    # Docs: "默认返回值的 data 格式如下所示... 请求的列表会作为数组保存在 result 字段中"
                    # But the global response object wraps this 'data'.
                    # So response.json() -> { success, code, data: { result: [...] } }

                    if not data.get("success"):
                        return []

                    page_data = data.get("data", {})
                    # If page_data is None or empty
                    if not page_data:
                        return []

                    results = page_data.get("result", [])
                    return [self._map_search_result_to_metadata(item) for item in results]

        except Exception as e:
            print(f"Ymgal search error: {e}")
            return []

    async def get_details(self, id: str) -> GameMetadata:
        url = f"{self.BASE_URL}/open/archive"
        params = {"gid": id}

        try:
            headers = await self._get_headers()
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers, params=params) as response:
                    if response.status != 200:
                        raise ValueError(f"Ymgal details failed: {response.status}")

                    data = await response.json()
                    if not data.get("success"):
                         raise ValueError(f"Ymgal details error: {data.get('msg')}")

                    game_data = data.get("data", {}).get("game", {})
                    # Get characters from the same response if available
                    characters_data = data.get("data", {}).get("characters", [])

                    metadata = self._map_detail_to_metadata(game_data, str(id))

                    # Map characters
                    if characters_data:
                        metadata.characters = [self._map_to_character(c) for c in characters_data[:25]]

                    return metadata

        except Exception as e:
            print(f"Ymgal get_details error: {e}")
            raise e

    def _map_to_character(self, char: Dict[str, Any]) -> GameCharacter:
        """Map Ymgal character data to GameCharacter."""
        # Ymgal character fields: cid, name, chineseName, description, mainImg, cv
        return GameCharacter(
            name=char.get("chineseName") or char.get("name", ""),
            name_jp=char.get("name") if char.get("chineseName") else None,
            cv=char.get("cv"),
            summary=char.get("description"),
            image_url=char.get("mainImg"),
            role=char.get("role")  # May not be present
        )

    def _map_search_result_to_metadata(self, item: Dict[str, Any]) -> GameMetadata:
        # Search List Items have: id, name, chineseName, releaseDate, mainImg, score, orgName
        score_raw = item.get("score", 0)
        try:
            score = float(score_raw or 0.0)
        except (ValueError, TypeError):
            score = 0.0

        return GameMetadata(
            source="Ymgal",
            source_id=str(item.get("id", "")),
            title=item.get("name", ""),
            title_cn=item.get("chineseName") or None,
            cover_url=item.get("mainImg", ""),
            developer=item.get("orgName", ""),
            release_date=item.get("releaseDate", ""),
            summary="", # List mode doesn't have summary
            score=score,
            characters=[]
        )

    def _map_detail_to_metadata(self, item: Dict[str, Any], id: str) -> GameMetadata:
        # Detail 'game' object: gid, name, chineseName, introduction, mainImg, releaseDate
        # developerId is present.
        return GameMetadata(
            source="Ymgal",
            source_id=str(item.get("gid", id)),
            title=item.get("name", ""),
            title_cn=item.get("chineseName") or None,
            cover_url=item.get("mainImg", ""),
            developer=str(item.get("developerId", "")), # Using ID as name is missing in game obj
            release_date=item.get("releaseDate", ""),
            summary=item.get("introduction", ""),
            score=0.0, # Detail 'game' object might not strictly list score in docs?
            characters=[]  # Will be populated after this call
        )

