from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List
from .models import GameMetadata

@dataclass(frozen=True)
class SourceCapabilities:
    search: bool = True
    details: bool = True
    characters: bool = False
    staff: bool = False
    episodes: bool = False
    relations: bool = False
    calendar: bool = False
    media_kinds: tuple = ("visual_novel",)


class BaseMetadataFetcher(ABC):
    source_name = "Unknown"
    capabilities = SourceCapabilities()
    last_error = ""

    @abstractmethod
    async def search(self, keyword: str, media_kind: str = "visual_novel") -> List[GameMetadata]:
        pass

    @abstractmethod
    async def get_details(self, id: str, media_kind: str = "visual_novel") -> GameMetadata:
        pass

