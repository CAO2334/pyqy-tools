import aiohttp
from typing import List
from .base import BaseMetadataFetcher
from .models import GameMetadata, GameCharacter

class BangumiFetcher(BaseMetadataFetcher):
    BASE_URL = "https://api.bgm.tv/v0"
    ACCESS_TOKEN = "orZWIXaBWr0BqtGW2zRUW7MEdXDOw8efjsAxWbqR"

    # User-Agent is required by Bangumi API
    HEADERS = {
        "User-Agent": "PotatoVN/1.0 (https://github.com/yourrepo)",
        "Authorization": f"Bearer {ACCESS_TOKEN}",
        "Content-Type": "application/json",
        "Accept": "application/json"
    }

    async def search(self, keyword: str) -> List[GameMetadata]:
        url = f"{self.BASE_URL}/search/subjects"
        params = {
            "limit": 10,
            "offset": 0
        }
        # Bangumi v0 search uses POST body for keywords and filters
        payload = {
            "keyword": keyword,
            "filter": {
                "type": [4]  # 4 = Game
            },
            "sort": "match"
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, headers=self.HEADERS, json=payload, params=params) as response:
                    if response.status != 200:
                        print(f"Bangumi search failed: {response.status}")
                        return []

                    data = await response.json()
                    subjects = data.get("data", [])
                    return [self._map_subject_to_metadata(s) for s in subjects]
        except Exception as e:
            print(f"Bangumi search error: {e}")
            return []

    async def get_details(self, id: str) -> GameMetadata:
        url = f"{self.BASE_URL}/subjects/{id}"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=self.HEADERS) as response:
                    if response.status != 200:
                        raise ValueError(f"Bangumi details failed: {response.status}")

                    subject = await response.json()
                    metadata = self._map_subject_to_metadata(subject)

                    # Fetch characters for this subject
                    characters = await self._fetch_characters(id)
                    metadata.characters = characters

                    return metadata
        except Exception as e:
            print(f"Bangumi details error: {e}")
            raise e

    async def _fetch_characters(self, subject_id: str) -> List[GameCharacter]:
        """Fetch characters associated with a subject from Bangumi API."""
        url = f"{self.BASE_URL}/subjects/{subject_id}/characters"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=self.HEADERS) as response:
                    if response.status != 200:
                        print(f"Bangumi characters fetch failed: {response.status}")
                        return []

                    characters_data = await response.json()
                    # The response is a list of character relations
                    characters = []
                    for char_rel in characters_data[:15]:  # Limit to 15 characters
                        char = await self._map_to_character_detailed(char_rel, session)
                        if char:
                            characters.append(char)
                    return characters
        except Exception as e:
            print(f"Bangumi characters fetch error: {e}")
            return []

    async def _map_to_character_detailed(self, char_rel: dict, session: aiohttp.ClientSession) -> GameCharacter:
        """Map Bangumi character relation data to GameCharacter with detailed info."""
        # Get character ID for detailed fetch
        char_id = char_rel.get("id")
        if not char_id:
            return self._map_to_character(char_rel)

        # Try to fetch detailed character info
        try:
            url = f"{self.BASE_URL}/characters/{char_id}"
            async with session.get(url, headers=self.HEADERS) as response:
                if response.status == 200:
                    detail = await response.json()
                    return self._parse_character_detail(detail, char_rel)
        except Exception as e:
            print(f"Failed to fetch character detail {char_id}: {e}")

        # Fall back to basic info
        return self._map_to_character(char_rel)

    def _parse_character_detail(self, detail: dict, char_rel: dict) -> GameCharacter:
        """Parse detailed character info from Bangumi API."""
        name = detail.get("name", "")

        # Get relation type from char_rel
        relation = char_rel.get("relation", "")
        role = self._map_relation_to_role(relation)

        # Get CV from char_rel (actors are in the relation data)
        actors = char_rel.get("actors", [])
        cv = None
        if actors:
            cv_names = [a.get("name") for a in actors if a.get("name")]
            cv = cv_names[0] if cv_names else None

        # Get images
        images = detail.get("images", {}) or {}
        image_url = images.get("medium", "") or images.get("large", "") or images.get("small", "")

        # Get summary
        summary = detail.get("summary", "")

        # Get gender
        gender = detail.get("gender")
        gender_str = None
        if gender == "male":
            gender_str = "男"
        elif gender == "female":
            gender_str = "女"

        # Get blood type (1=A, 2=B, 3=AB, 4=O)
        blood_type_map = {1: "A", 2: "B", 3: "AB", 4: "O"}
        blood_type = blood_type_map.get(detail.get("blood_type"))

        # Get birthday
        birth_year = detail.get("birth_year")
        birth_month = detail.get("birth_mon")
        birth_day = detail.get("birth_day")

        # Parse infobox for additional info
        height = None
        weight = None
        bust = None
        age = None  # Add age parsing
        infobox = detail.get("infobox", []) or []
        if isinstance(infobox, list):
            for item in infobox:
                key = item.get("key", "").lower()
                value = item.get("value", "")
                if isinstance(value, list):
                    value = ", ".join([v.get("v", str(v)) if isinstance(v, dict) else str(v) for v in value])

                if "身高" in key or "height" in key:
                    height = str(value)
                elif "体重" in key or "weight" in key:
                    weight = str(value)
                elif "bwh" in key or "三围" in key:
                    bust = str(value)
                elif "年齢" in key or "年龄" in key or "age" in key:
                    age = str(value)

        return GameCharacter(
            name=name,
            name_jp=None,
            cv=cv,
            summary=summary[:500] if summary else None,  # Limit summary length
            image_url=image_url,
            role=role,
            gender=gender_str,
            blood_type=blood_type,
            birth_year=birth_year,
            birth_month=birth_month,
            birth_day=birth_day,
            height=height,
            weight=weight,
            bust=bust,
            age=age,  # Pass parsed age
            source_id=str(detail.get("id")),
            source="bangumi"
        )

    def _map_to_character(self, char_rel: dict) -> GameCharacter:
        """Map Bangumi character relation data to GameCharacter."""
        # char_rel contains: id, type, relation, actors[], name (from character itself)
        # The API returns character info directly in the relation object

        # Get character name
        name = char_rel.get("name", "")

        # Get relation type (主角, 配角, etc.)
        relation = char_rel.get("relation", "")
        role = self._map_relation_to_role(relation)

        # Get actors/CV info
        actors = char_rel.get("actors", [])
        cv = None
        if actors:
            # Get first actor's name
            cv_names = [a.get("name") for a in actors if a.get("name")]
            cv = cv_names[0] if cv_names else None

        # Get character images
        images = char_rel.get("images", {}) or {}
        image_url = images.get("medium", "") or images.get("small", "") or images.get("grid", "")

        # Summary is not available in the relation endpoint, would need separate character fetch
        # For now, we leave it empty or could do another API call

        return GameCharacter(
            name=name,
            name_jp=None,  # Bangumi doesn't separate Japanese name in this endpoint
            cv=cv,
            summary=None,  # Would require additional API call to /characters/{id}
            image_url=image_url,
            role=role
        )

    def _map_relation_to_role(self, relation: str) -> str:
        """Map Bangumi relation type to standardized role."""
        relation_map = {
            "主角": "main",
            "配角": "side",
            "客串": "appears"
        }
        return relation_map.get(relation, relation)

    def _map_subject_to_metadata(self, subject: dict) -> GameMetadata:
        # Extract developer from infobox if available
        developer = "Unknown"
        infobox = subject.get("infobox", [])
        if isinstance(infobox, list):
            for item in infobox:
                key = item.get("key", "")
                if "开发" in key or "Developer" in key:
                    val = item.get("value")
                    if isinstance(val, list): # Sometimes it's a list
                         developer = ", ".join([v.get("v", "") for v in val if isinstance(v, dict)]) or str(val)
                    else:
                        developer = str(val)
                    break

        # Images
        images = subject.get("images", {}) or {}
        cover_url = images.get("medium", "") or images.get("common", "") or images.get("large", "")

        # Rating
        rating = subject.get("rating", {})
        score = float(rating.get("score", 0.0))

        # Tags - extract from subject tags array
        tags = subject.get("tags", [])
        tag_list = []
        if isinstance(tags, list):
            # Sort by count (most popular tags first) and get names
            sorted_tags = sorted(tags, key=lambda x: x.get("count", 0), reverse=True)
            tag_list = [t.get("name") for t in sorted_tags[:15] if t.get("name")]

        return GameMetadata(
            source="Bangumi",
            source_id=str(subject.get("id")),
            title=subject.get("name", ""),
            title_cn=subject.get("name_cn") or None,
            cover_url=cover_url,
            developer=developer,
            release_date=subject.get("date", ""),
            summary=subject.get("summary", ""),
            score=score,
            characters=[],  # Will be populated in get_details
            tags=tag_list  # Extracted tags
        )
