import re
from typing import Any, Dict, List

import aiohttp

from .base import BaseMetadataFetcher, SourceCapabilities
from .http import MetadataHttpClient
from .models import GameCharacter, GameMetadata

try:
    from ..vndb_translation import (
        get_all_translations,
        translate_tags_list,
        translate_vndb_tag,
        translate_vndb_trait,
    )
except ImportError:
    def translate_vndb_tag(value):
        return value

    def translate_vndb_trait(value):
        return value

    def translate_tags_list(values):
        return values

    def get_all_translations():
        return {}


class VndbFetcher(BaseMetadataFetcher):
    source_name = "VNDB"
    BASE_URL = "https://api.vndb.org/kana"
    capabilities = SourceCapabilities(
        characters=True,
        staff=True,
        relations=True,
        media_kinds=("visual_novel",),
    )
    SEARCH_FIELDS = (
        "id,title,alttitle,titles.title,titles.latin,titles.lang,titles.official,"
        "aliases,image.url,image.sexual,image.violence,released,rating,votecount,"
        "developers.id,developers.name,tags.id,tags.name,tags.rating,tags.spoiler"
    )
    DETAIL_FIELDS = (
        SEARCH_FIELDS
        + ",description,olang,languages,platforms,"
          "relations.id,relations.relation,relations.relation_official,relations.title,"
          "va.character.id,va.staff.id,va.staff.name,va.note"
    )
    CHARACTER_FIELDS = (
        "id,name,original,aliases,image.url,description,"
        "vns.role,vns.id,traits.name,traits.group_name,traits.spoiler,"
        "sex,blood_type,height,weight,bust,waist,hips,cup,age,birthday"
    )

    def __init__(self):
        # VNDB documents 200 requests per five minutes. A shared limiter prevents bursts.
        self.http = MetadataHttpClient(self.source_name, minimum_interval=1.55)
        self.last_error = ""

    @staticmethod
    def _headers() -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "PotatoToolbox/2.0",
        }

    async def search(self, keyword: str, media_kind: str = "visual_novel") -> List[GameMetadata]:
        if media_kind == "anime":
            return []
        payload = {
            "filters": ["search", "=", str(keyword or "").strip()],
            "fields": self.SEARCH_FIELDS,
            "sort": "searchrank",
            "results": 100,
            "page": 1,
        }
        if not payload["filters"][2]:
            return []
        try:
            async with aiohttp.ClientSession() as session:
                rows = await self._fetch_all_pages(
                    session,
                    "/vn",
                    payload,
                    cache_ttl=30 * 60,
                )
            self.last_error = ""
            return [
                self._map_to_metadata(item)
                for item in rows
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
        vn_id = str(id or "")
        if vn_id.isdigit():
            vn_id = f"v{vn_id}"
        payload = {
            "filters": ["id", "=", vn_id],
            "fields": self.DETAIL_FIELDS,
            "results": 1,
        }
        async with aiohttp.ClientSession() as session:
            data = await self.http.request_json(
                session,
                "POST",
                f"{self.BASE_URL}/vn",
                headers=self._headers(),
                json=payload,
                cache_ttl=24 * 60 * 60,
                negative_ttl=10 * 60,
            )
            results = data.get("results") or []
            if not results:
                raise ValueError(f"VNDB 未找到作品 {vn_id}")
            item = results[0]
            metadata = self._map_to_metadata(item)
            metadata.characters = await self._fetch_characters(
                session,
                vn_id,
                self._voice_actor_map(item.get("va") or []),
            )
        self.last_error = ""
        return metadata

    async def _fetch_characters(
        self,
        session: aiohttp.ClientSession,
        vn_id: str,
        voice_actors: Dict[str, str],
    ) -> List[GameCharacter]:
        payload = {
            "filters": ["vn", "=", ["id", "=", vn_id]],
            "fields": self.CHARACTER_FIELDS,
            "results": 100,
            "page": 1,
        }
        rows = await self._fetch_all_pages(
            session,
            "/character",
            payload,
            cache_ttl=24 * 60 * 60,
        )
        return [
            self._map_to_character(item, vn_id, voice_actors)
            for item in rows
            if isinstance(item, dict)
        ]

    async def _fetch_all_pages(
        self,
        session: aiohttp.ClientSession,
        path: str,
        payload: Dict[str, Any],
        *,
        cache_ttl: float,
    ) -> List[Dict[str, Any]]:
        """Follow Kana's documented ``more`` flag until every page is read."""
        page = max(1, int(payload.get("page", 1) or 1))
        collected: List[Dict[str, Any]] = []
        seen_ids = set()
        while True:
            page_payload = dict(payload)
            page_payload["page"] = page
            data = await self.http.request_json(
                session,
                "POST",
                f"{self.BASE_URL}{path}",
                headers=self._headers(),
                json=page_payload,
                cache_ttl=cache_ttl,
            )
            rows = data.get("results") or []
            added = 0
            for item in rows:
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("id") or "")
                if item_id and item_id in seen_ids:
                    continue
                if item_id:
                    seen_ids.add(item_id)
                collected.append(item)
                added += 1
            if not data.get("more") or not rows or not added:
                break
            page += 1
        return collected

    @staticmethod
    def _voice_actor_map(items: List[Dict[str, Any]]) -> Dict[str, str]:
        result: Dict[str, str] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            character = item.get("character") or {}
            staff = item.get("staff") or {}
            character_id = str(character.get("id") or "")
            staff_name = staff.get("name") or ""
            if character_id and staff_name:
                result[character_id] = staff_name
        return result

    @staticmethod
    def _clean_description(value: Any) -> str:
        text = str(value or "")
        text = re.sub(r"\[url=[^\]]+\](.*?)\[/url\]", r"\1", text, flags=re.I | re.S)
        text = re.sub(r"\[(?:b|i|u|s|quote)\](.*?)\[/(?:b|i|u|s|quote)\]", r"\1", text, flags=re.I | re.S)
        text = re.sub(r"\[(?:img|spoiler)[^\]]*\].*?\[/(?:img|spoiler)\]", "", text, flags=re.I | re.S)
        return text.strip()

    def _map_to_character(
        self,
        char: Dict[str, Any],
        vn_id: str,
        voice_actors: Dict[str, str],
    ) -> GameCharacter:
        role = ""
        for vn in char.get("vns") or []:
            if isinstance(vn, dict) and vn.get("id") == vn_id:
                role = vn.get("role") or ""
                break

        trait_rows = sorted(
            (item for item in char.get("traits") or [] if isinstance(item, dict)),
            key=lambda item: float(item.get("spoiler", 0) or 0),
        )
        traits = []
        for trait in trait_rows:
            raw_name = trait.get("name") or ""
            if not raw_name:
                continue
            translated = translate_vndb_trait(raw_name)
            group = trait.get("group_name") or ""
            if group:
                translated = f"{translate_vndb_trait(group)}: {translated}"
            traits.append(translated)

        sex = char.get("sex")
        sex_code = sex[0] if isinstance(sex, list) and sex else sex
        sex_text = {"m": "男", "f": "女", "b": "双性"}.get(sex_code, sex_code)
        birthday = char.get("birthday")
        birthday_text = None
        if isinstance(birthday, list) and len(birthday) >= 2:
            birthday_text = f"{birthday[0]}月{birthday[1]}日"
        image = char.get("image") or {}
        source_id = str(char.get("id") or "")
        aliases = [str(value) for value in (char.get("aliases") or []) if value]
        return GameCharacter(
            name=char.get("name") or "",
            name_jp=char.get("original"),
            aliases=aliases,
            cv=voice_actors.get(source_id),
            summary=self._clean_description(char.get("description")),
            image_url=image.get("url") or "",
            role=role,
            blood_type=char.get("blood_type"),
            height=str(char.get("height")) if char.get("height") is not None else None,
            weight=str(char.get("weight")) if char.get("weight") is not None else None,
            bust=str(char.get("bust")) if char.get("bust") is not None else None,
            waist=str(char.get("waist")) if char.get("waist") is not None else None,
            hips=str(char.get("hips")) if char.get("hips") is not None else None,
            cup=char.get("cup"),
            traits=traits,
            sex=sex_text,
            age=str(char.get("age")) if char.get("age") is not None else None,
            birthday=birthday_text,
            source_id=source_id,
            source="vndb",
            source_refs={"vndb": source_id} if source_id else {},
        )

    def _map_to_metadata(self, item: Dict[str, Any]) -> GameMetadata:
        developers = [
            entry.get("name")
            for entry in item.get("developers") or []
            if isinstance(entry, dict) and entry.get("name")
        ]
        image = item.get("image") or {}
        raw_rating = float(item.get("rating", 0) or 0)
        score = round(raw_rating / 10.0, 1) if raw_rating else 0.0

        tag_rows = sorted(
            (
                tag for tag in item.get("tags") or []
                if isinstance(tag, dict) and float(tag.get("rating", 0) or 0) >= 1.5
            ),
            key=lambda tag: float(tag.get("rating", 0) or 0),
            reverse=True,
        )[:20]
        raw_tags = [tag.get("name") for tag in tag_rows if tag.get("name")]
        translated_batch = translate_tags_list(raw_tags)
        translations = get_all_translations()
        translated_tags = []
        for index, raw_name in enumerate(raw_tags):
            batch_value = translated_batch[index] if index < len(translated_batch) else ""
            translated_tags.append(
                translations.get(raw_name, batch_value or translate_vndb_tag(raw_name))
            )

        titles = [
            {
                "text": title.get("title") or "",
                "latin": title.get("latin"),
                "lang": title.get("lang") or "",
                "official": bool(title.get("official", False)),
            }
            for title in item.get("titles") or []
            if isinstance(title, dict) and title.get("title")
        ]
        aliases = [str(value) for value in item.get("aliases") or [] if value]
        source_id = str(item.get("id") or "")
        relations = [
            {
                "id": str(relation.get("id") or ""),
                "name": relation.get("title") or "",
                "relation": relation.get("relation") or "",
                "official": bool(relation.get("relation_official", False)),
                "source": "vndb",
            }
            for relation in item.get("relations") or []
            if isinstance(relation, dict)
        ]
        staff = []
        seen_staff = set()
        for relation in item.get("va") or []:
            if not isinstance(relation, dict):
                continue
            person = relation.get("staff") or {}
            person_id = str(person.get("id") or "")
            if not person_id or person_id in seen_staff:
                continue
            seen_staff.add(person_id)
            staff.append({
                "id": person_id,
                "name": person.get("name") or "",
                "relation": "配音",
                "source": "vndb",
            })

        return GameMetadata(
            source=self.source_name,
            source_id=source_id,
            title=item.get("title") or "",
            title_cn=item.get("alttitle") or None,
            cover_url=image.get("url") or "",
            developer=", ".join(developers),
            release_date=item.get("released") or "",
            summary=self._clean_description(item.get("description")),
            score=score,
            tags=translated_tags,
            media_kind="visual_novel",
            aliases=aliases,
            titles=titles,
            developers=developers,
            platforms=list(item.get("platforms") or []),
            languages=list(item.get("languages") or []),
            source_refs={"vndb": source_id},
            scores={
                "vndb": {
                    "score": score,
                    "votes": int(item.get("votecount", 0) or 0),
                    "scale": 10,
                }
            },
            staff=staff,
            relations=relations,
            external_urls=[
                {"label": "VNDB", "url": f"https://vndb.org/{source_id}"}
            ] if source_id else [],
            content_flags={
                "image_sexual": image.get("sexual"),
                "image_violence": image.get("violence"),
                "tag_spoilers": {
                    str(tag.get("id") or tag.get("name")): tag.get("spoiler", 0)
                    for tag in tag_rows
                },
            },
            field_sources={
                "title": "vndb",
                "aliases": "vndb",
                "developers": "vndb",
                "platforms": "vndb",
                "languages": "vndb",
                "tags": "vndb",
                "score": "vndb",
            },
        )
