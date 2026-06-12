import aiohttp
from typing import List, Dict, Any
from .base import BaseMetadataFetcher
from .models import GameMetadata, GameCharacter

# Import VNDB translation module
try:
    from ..vndb_translation import (
        translate_vndb_tag,
        translate_vndb_trait,
        translate_tags_list,
        get_all_translations,
    )
except ImportError:
    # Fallback if translation module not available
    def translate_vndb_tag(tag):
        return tag
    def translate_vndb_trait(trait):
        return trait
    def translate_tags_list(tags):
        return tags
    def get_all_translations():
        return {}


class VndbFetcher(BaseMetadataFetcher):
    BASE_URL = "https://api.vndb.org/kana"
    VN_URL = f"{BASE_URL}/vn"
    CHARACTER_URL = f"{BASE_URL}/character"

    # Fields requested for VN: id, title, alttitle, image.url, description, rating, released, developers.name, tags
    QUERY_FIELDS = "id, title, alttitle, image.url, description, rating, released, developers.name, tags.name, tags.rating"

    # Fields for character query - removed invalid voiced.name field (not in VNDB API)
    CHARACTER_FIELDS = "id, name, original, image.url, description, vns.role, vns.id, traits.name, traits.group_name, sex, age, birthday"

    async def search(self, keyword: str) -> List[GameMetadata]:
        payload = {
            "filters": ["search", "=", keyword],
            "fields": self.QUERY_FIELDS
        }
        return await self._fetch_vn(payload)

    async def get_details(self, id: str) -> GameMetadata:
        # id should be something like "v17"
        if not id.startswith("v"):
             # If user passes numeric id, prepend 'v' as per VNDB convention,
             # though API might accept number, standardizing on 'v' prefix is safer for VNDB IDs.
             if id.isdigit():
                 id = f"v{id}"

        payload = {
            "filters": ["id", "=", id],
            "fields": self.QUERY_FIELDS
        }

        results = await self._fetch_vn(payload)
        if results:
            metadata = results[0]
            # Fetch characters for this VN
            characters = await self._fetch_characters(id)
            metadata.characters = characters
            return metadata
        raise ValueError(f"VNDB game with ID {id} not found.")

    async def _fetch_vn(self, payload: dict) -> List[GameMetadata]:
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "PotatoVN/1.0" # Good practice
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(self.VN_URL, json=payload, headers=headers) as response:
                    if response.status != 200:
                        print(f"VNDB fetch failed: {response.status}")
                        return []

                    data = await response.json()
                    results = data.get("results", [])
                    return [self._map_to_metadata(item) for item in results]
        except Exception as e:
            print(f"VNDB fetch error: {e}")
            return []

    async def _fetch_characters(self, vn_id: str) -> List[GameCharacter]:
        """Fetch characters for a specific VN from VNDB."""
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "PotatoVN/1.0"
        }

        # Query characters that appear in this VN
        # Using the vn filter to get characters associated with this VN
        payload = {
            "filters": ["vn", "=", ["id", "=", vn_id]],
            "fields": self.CHARACTER_FIELDS,
            "results": 25  # Limit to 25 characters
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(self.CHARACTER_URL, json=payload, headers=headers) as response:
                    if response.status != 200:
                        print(f"VNDB character fetch failed: {response.status}")
                        return []

                    data = await response.json()
                    results = data.get("results", [])
                    return [self._map_to_character(char, vn_id) for char in results]
        except Exception as e:
            print(f"VNDB character fetch error: {e}")
            return []

    def _map_to_character(self, char: Dict[str, Any], vn_id: str) -> GameCharacter:
        """Map VNDB character data to GameCharacter."""
        # Get role for this specific VN
        role = None
        vns = char.get("vns", [])
        for vn in vns:
            if vn.get("id") == vn_id:
                role = vn.get("role")  # "main", "primary", "side", "appears"
                break

        # Note: CV (voice actor) info requires separate API call to /staff endpoint
        # For now, we leave it as None to avoid complexity
        cv = None

        # Get image
        image = char.get("image", {})
        image_url = image.get("url", "") if image else ""

        # Get traits and translate them
        traits = char.get("traits", [])
        trait_list = []
        for trait in traits:
            trait_name = trait.get("name", "")
            group_name = trait.get("group_name", "")
            if trait_name:
                # Translate trait name
                translated = translate_vndb_trait(trait_name)
                if group_name:
                    translated_group = translate_vndb_trait(group_name)
                    trait_list.append(f"{translated_group}: {translated}")
                else:
                    trait_list.append(translated)

        # Get additional character info
        sex = char.get("sex", [])
        sex_str = None
        if sex:
            sex_map = {"m": "男", "f": "女", "b": "双性"}
            sex_str = sex_map.get(sex[0], sex[0]) if sex else None

        age = char.get("age")
        birthday = char.get("birthday")
        birthday_str = None
        if isinstance(birthday, (list, tuple)) and len(birthday) >= 2:
            month, day = birthday[0], birthday[1]
            if month and day:
                birthday_str = f"{month}月{day}日"

        return GameCharacter(
            name=char.get("name", ""),
            name_jp=char.get("original"),  # Original name (usually Japanese)
            cv=cv,
            summary=char.get("description", ""),
            image_url=image_url,
            role=role,
            traits=trait_list,
            sex=sex_str,
            age=str(age) if age else None,
            birthday=birthday_str
        )

    def _map_to_metadata(self, item: Dict[str, Any]) -> GameMetadata:
        # Developers
        devs = item.get("developers", [])
        dev_names = [d.get("name") for d in devs if d.get("name")]
        developer = ", ".join(dev_names) if dev_names else "Unknown"

        # Image
        image = item.get("image", {})
        cover_url = image.get("url", "") if image else ""

        # Score (VNDB rating is 10-100, mapping to 1-10 implicitly or keeping logical consistency)
        # However, Bangumi is 0-10. Let's divide by 10.
        rating = item.get("rating", 0) or 0
        score = rating / 10.0 if rating else 0.0

        # Tags - translate and filter by rating
        tags = item.get("tags", [])
        tag_names = []
        for tag in tags:
            tag_name = tag.get("name", "")
            tag_rating = tag.get("rating", 0) or 0
            # Only include tags with rating >= 1.5 (fairly relevant)
            if tag_name and tag_rating >= 1.5:
                tag_names.append(tag_name)

        # Reuse translation helpers in batch mode and keep a fast exact-lookup fallback.
        all_translations = get_all_translations()
        translated_tags = translate_tags_list(tag_names)
        tag_list = []
        for idx, raw_name in enumerate(tag_names):
            batch_name = translated_tags[idx] if idx < len(translated_tags) else ""
            tag_list.append(all_translations.get(raw_name, batch_name or translate_vndb_tag(raw_name)))

        # Sort by rating (most relevant first) and take top 15
        if len(tag_list) > 15:
            tag_list = tag_list[:15]

        return GameMetadata(
            source="VNDB",
            source_id=item.get("id", ""),
            title=item.get("title", ""),
            title_cn=item.get("alttitle") or None, # Using alttitle as title_cn/alias
            cover_url=cover_url,
            developer=developer,
            release_date=item.get("released", "TBA"),
            summary=item.get("description", ""),
            score=float(f"{score:.1f}"), # Format to 1 decimal place float
            characters=[],  # Will be populated in get_details
            tags=tag_list  # Translated tags
        )
