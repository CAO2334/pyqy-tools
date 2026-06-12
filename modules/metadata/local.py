import json
import os
import asyncio
from typing import List, Optional
from .base import BaseMetadataFetcher
from .models import GameMetadata, GameCharacter

class LocalFetcher(BaseMetadataFetcher):
    def __init__(self, bangumi_path: str, ymgal_path: str):
        self.bangumi_path = bangumi_path
        self.ymgal_path = ymgal_path

    async def search(self, keyword: str) -> List[GameMetadata]:
        # Using asyncio.to_thread to avoid blocking the event loop with file I/O
        return await asyncio.to_thread(self._search_sync, keyword)

    def _search_sync(self, keyword: str) -> List[GameMetadata]:
        results = []
        results.extend(self._search_in_file(self.bangumi_path, keyword, "Bangumi"))
        results.extend(self._search_in_file(self.ymgal_path, keyword, "Ymgal"))
        return results

    def _search_in_file(self, file_path: str, keyword: str, source: str) -> List[GameMetadata]:
        results = []
        if not os.path.exists(file_path):
            return results

        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                        title = data.get('title', '')
                        title_cn = data.get('title_cn', '')

                        # Basic case-insensitive containment search
                        if (keyword.lower() in title.lower()) or \
                           (title_cn and keyword.lower() in title_cn.lower()):
                            results.append(self._parse_metadata(data, source))
                    except json.JSONDecodeError:
                        continue
        except Exception as e:
            print(f"Error reading {file_path}: {e}")

        return results

    async def get_details(self, id: str) -> GameMetadata:
        return await asyncio.to_thread(self._get_details_sync, id)

    def _get_details_sync(self, id: str) -> GameMetadata:
        # Try finding in Bangumi
        res = self._find_by_id(self.bangumi_path, id, "Bangumi")
        if res:
            return res

        # Try finding in Ymgal
        res = self._find_by_id(self.ymgal_path, id, "Ymgal")
        if res:
            return res

        raise ValueError(f"Game with ID {id} not found in local data.")

    def _find_by_id(self, file_path: str, id: str, source: str) -> Optional[GameMetadata]:
        if not os.path.exists(file_path):
            return None

        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                        if str(data.get('id', '')) == str(id):
                            return self._parse_metadata(data, source)
                    except json.JSONDecodeError:
                        continue
        except Exception:
            pass
        return None

    def _parse_metadata(self, data: dict, source: str) -> GameMetadata:
        score_raw = data.get('score', 0)
        try:
            score = float(score_raw or 0.0)
        except (ValueError, TypeError):
            score = 0.0

        # Parse characters if available in local data
        characters = []
        if data.get('characters'):
            for c in data['characters']:
                characters.append(GameCharacter(
                    name=c.get('name', ''),
                    name_jp=c.get('name_jp'),
                    cv=c.get('cv'),
                    summary=c.get('summary'),
                    image_url=c.get('image_url'),
                    role=c.get('role')
                ))

        return GameMetadata(
            source=source,
            source_id=str(data.get('id', '')),
            title=data.get('title', ''),
            title_cn=data.get('title_cn', None),
            cover_url=data.get('cover_url', ''),
            developer=data.get('developer', ''),
            release_date=data.get('release_date', ''),
            summary=data.get('summary', ''),
            score=score,
            characters=characters
        )

