from abc import ABC, abstractmethod
from typing import List
from .models import GameMetadata

class BaseMetadataFetcher(ABC):
    @abstractmethod
    async def search(self, keyword: str) -> List[GameMetadata]:
        pass

    @abstractmethod
    async def get_details(self, id: str) -> GameMetadata:
        pass

