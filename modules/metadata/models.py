from dataclasses import dataclass, field
from typing import Optional, List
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
            "birthday": self.birthday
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
            birthday=data.get("birthday")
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
            "tags": self.tags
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
            tags=data.get("tags", [])
        )
