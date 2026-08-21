"""Application modules.

Heavy PyQt and optional audio/process dependencies are imported lazily so pure
domain modules and tests remain usable without loading the whole game UI.
"""

__all__ = [
    "GameManager",
    "GameLibraryWidget",
    "Game",
    "GlobalSettingsDialog",
    "ConfigManager",
]


def __getattr__(name):
    if name == "GlobalSettingsDialog":
        from .settings_dialog import GlobalSettingsDialog

        return GlobalSettingsDialog
    if name in {"GameManager", "GameLibraryWidget", "Game", "ConfigManager"}:
        from . import game_manager

        return getattr(game_manager, name)
    raise AttributeError(name)
