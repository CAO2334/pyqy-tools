"""Metadata adapters with lazy imports for optional GUI dependencies."""

from .base import SourceCapabilities
from .models import GameCharacter, GameMetadata, PlaySession

__all__ = [
    "GameMetadata",
    "GameCharacter",
    "PlaySession",
    "MetadataManager",
    "MetadataWorker",
    "BangumiFetcher",
    "VndbFetcher",
    "YmgalFetcher",
    "LocalFetcher",
    "SteamFetcher",
    "SourceCapabilities",
    "MetadataHttpError",
]


def __getattr__(name):
    modules = {
        "MetadataManager": (".manager", "MetadataManager"),
        "MetadataWorker": (".manager", "MetadataWorker"),
        "BangumiFetcher": (".bangumi", "BangumiFetcher"),
        "VndbFetcher": (".vndb", "VndbFetcher"),
        "YmgalFetcher": (".ymgal", "YmgalFetcher"),
        "LocalFetcher": (".local", "LocalFetcher"),
        "SteamFetcher": (".steam", "SteamFetcher"),
        "MetadataHttpError": (".http", "MetadataHttpError"),
    }
    if name not in modules:
        raise AttributeError(name)
    module_name, attribute = modules[name]
    from importlib import import_module

    return getattr(import_module(module_name, __name__), attribute)
