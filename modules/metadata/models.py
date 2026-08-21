from dataclasses import dataclass, field
from typing import Any, Dict, Optional, List
from datetime import datetime


@dataclass
class GameCharacter:
    """Represents a game character with metadata."""
    name: str  # Character name (usually romanized or English)
    name_jp: Optional[str] = None  # Japanese name (or original language)
    cv: Optional[str] = None  # Voice actor/actress
    summary: Optional[str] = None  # Character description/bio
    image_url: Optional[str] = None  # Character portrait URL
    role: Optional[str] = None  # Role type: "main", "side", "appears" etc.
    # Enhanced fields from Bangumi API
    gender: Optional[str] = None  # "male", "female", or None
    blood_type: Optional[str] = None  # A, B, AB, O
    birth_year: Optional[int] = None
    birth_month: Optional[int] = None
    birth_day: Optional[int] = None
    height: Optional[str] = None  # Height in cm or description
    weight: Optional[str] = None  # Weight in kg or description
    bust: Optional[str] = None  # BWH measurements
    source_id: Optional[str] = None  # ID in the source database
    source: Optional[str] = None  # Source name (bangumi, vndb, etc.)
    # VNDB specific fields
    traits: Optional[List[str]] = None  # Character traits (translated)
    sex: Optional[str] = None  # Sex: 男/女/双性
    age: Optional[str] = None  # Age as string
    birthday: Optional[str] = None  # Birthday string (e.g., "3月14日")
    aliases: List[str] = field(default_factory=list)
    source_refs: Dict[str, str] = field(default_factory=dict)
    waist: Optional[str] = None
    hips: Optional[str] = None
    cup: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "name_jp": self.name_jp,
            "cv": self.cv,
            "summary": self.summary,
            "image_url": self.image_url,
            "role": self.role,
            "gender": self.gender,
            "blood_type": self.blood_type,
            "birth_year": self.birth_year,
            "birth_month": self.birth_month,
            "birth_day": self.birth_day,
            "height": self.height,
            "weight": self.weight,
            "bust": self.bust,
            "source_id": self.source_id,
            "source": self.source,
            "traits": self.traits,
            "sex": self.sex,
            "age": self.age,
            "birthday": self.birthday,
            "aliases": self.aliases,
            "source_refs": self.source_refs,
            "waist": self.waist,
            "hips": self.hips,
            "cup": self.cup,
        }

    @staticmethod
    def from_dict(data: dict) -> "GameCharacter":
        return GameCharacter(
            name=data.get("name", ""),
            name_jp=data.get("name_jp"),
            cv=data.get("cv"),
            summary=data.get("summary"),
            image_url=data.get("image_url"),
            role=data.get("role"),
            gender=data.get("gender"),
            blood_type=data.get("blood_type"),
            birth_year=data.get("birth_year"),
            birth_month=data.get("birth_month"),
            birth_day=data.get("birth_day"),
            height=data.get("height"),
            weight=data.get("weight"),
            bust=data.get("bust"),
            source_id=data.get("source_id"),
            source=data.get("source"),
            traits=data.get("traits"),
            sex=data.get("sex"),
            age=data.get("age"),
            birthday=data.get("birthday"),
            aliases=list(data.get("aliases") or []),
            source_refs={
                str(key): str(value)
                for key, value in (data.get("source_refs") or {}).items()
            },
            waist=data.get("waist"),
            hips=data.get("hips"),
            cup=data.get("cup"),
        )

    def get_birthday_str(self) -> Optional[str]:
        """Get formatted birthday string."""
        parts = []
        if self.birth_month:
            parts.append(f"{self.birth_month}月")
        if self.birth_day:
            parts.append(f"{self.birth_day}日")
        return "".join(parts) if parts else None


@dataclass
class PlaySession:
    """Represents a single play session with start/end times."""
    start_time: datetime
    end_time: datetime
    duration: float  # Duration in seconds

    def to_dict(self) -> dict:
        return {
            "start_time": self.start_time.isoformat() if self.start_time else None,
            "end_time": self.end_time.isoformat() if self.end_time else None,
            "duration": self.duration
        }

    @staticmethod
    def from_dict(data: dict) -> "PlaySession":
        start_time = None
        end_time = None

        if data.get("start_time"):
            try:
                start_time = datetime.fromisoformat(data["start_time"])
            except (ValueError, TypeError):
                pass

        if data.get("end_time"):
            try:
                end_time = datetime.fromisoformat(data["end_time"])
            except (ValueError, TypeError):
                pass

        return PlaySession(
            start_time=start_time,
            end_time=end_time,
            duration=data.get("duration", 0.0)
        )


@dataclass
class GameMetadata:
    """Metadata for a game fetched from external sources."""
    source: str
    source_id: str
    title: str
    cover_url: str
    developer: str
    release_date: str
    summary: str
    score: float
    title_cn: Optional[str] = None
    characters: List[GameCharacter] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)  # Translated tags
    media_kind: str = "visual_novel"
    aliases: List[str] = field(default_factory=list)
    source_refs: Dict[str, str] = field(default_factory=dict)
    titles: List[Dict[str, Any]] = field(default_factory=list)
    developers: List[str] = field(default_factory=list)
    platforms: List[str] = field(default_factory=list)
    languages: List[str] = field(default_factory=list)
    scores: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    staff: List[Dict[str, Any]] = field(default_factory=list)
    episodes: List[Dict[str, Any]] = field(default_factory=list)
    relations: List[Dict[str, Any]] = field(default_factory=list)
    external_urls: List[Dict[str, str]] = field(default_factory=list)
    content_flags: Dict[str, Any] = field(default_factory=dict)
    field_sources: Dict[str, str] = field(default_factory=dict)
    fetched_at: Optional[str] = None
    schema_version: int = 2
    match_score: float = 0.0

    def __post_init__(self):
        self.source = str(self.source or "")
        self.source_id = str(self.source_id or "")
        if not self.source_refs and self.source and self.source_id:
            self.source_refs = {self.source.lower(): self.source_id}
        if not self.developers and self.developer:
            self.developers = [part.strip() for part in self.developer.split(",") if part.strip()]
        if not self.titles:
            self.titles = [{"text": self.title, "lang": "original"}] if self.title else []
            if self.title_cn and self.title_cn != self.title:
                self.titles.append({"text": self.title_cn, "lang": "zh"})
        if not self.fetched_at:
            self.fetched_at = datetime.now().astimezone().isoformat(timespec="seconds")

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "source_id": self.source_id,
            "title": self.title,
            "cover_url": self.cover_url,
            "developer": self.developer,
            "release_date": self.release_date,
            "summary": self.summary,
            "score": self.score,
            "title_cn": self.title_cn,
            "characters": [c.to_dict() for c in self.characters],
            "tags": self.tags,
            "media_kind": self.media_kind,
            "aliases": self.aliases,
            "source_refs": self.source_refs,
            "titles": self.titles,
            "developers": self.developers,
            "platforms": self.platforms,
            "languages": self.languages,
            "scores": self.scores,
            "staff": self.staff,
            "episodes": self.episodes,
            "relations": self.relations,
            "external_urls": self.external_urls,
            "content_flags": self.content_flags,
            "field_sources": self.field_sources,
            "fetched_at": self.fetched_at,
            "schema_version": self.schema_version,
            "match_score": self.match_score,
        }

    @staticmethod
    def from_dict(data: dict) -> "GameMetadata":
        characters = []
        if data.get("characters"):
            characters = [GameCharacter.from_dict(c) for c in data["characters"]]

        return GameMetadata(
            source=data.get("source", ""),
            source_id=data.get("source_id", ""),
            title=data.get("title", ""),
            cover_url=data.get("cover_url", ""),
            developer=data.get("developer", ""),
            release_date=data.get("release_date", ""),
            summary=data.get("summary", ""),
            score=data.get("score", 0.0),
            title_cn=data.get("title_cn"),
            characters=characters,
            tags=data.get("tags", []),
            media_kind=data.get("media_kind", "visual_novel"),
            aliases=list(data.get("aliases") or []),
            source_refs={
                str(key): str(value)
                for key, value in (data.get("source_refs") or {}).items()
            },
            titles=list(data.get("titles") or []),
            developers=list(data.get("developers") or []),
            platforms=list(data.get("platforms") or []),
            languages=list(data.get("languages") or []),
            scores=dict(data.get("scores") or {}),
            staff=list(data.get("staff") or []),
            episodes=list(data.get("episodes") or []),
            relations=list(data.get("relations") or []),
            external_urls=list(data.get("external_urls") or []),
            content_flags=dict(data.get("content_flags") or {}),
            field_sources=dict(data.get("field_sources") or {}),
            fetched_at=data.get("fetched_at"),
            schema_version=int(data.get("schema_version", 2) or 2),
            match_score=float(data.get("match_score", 0.0) or 0.0),
        )
