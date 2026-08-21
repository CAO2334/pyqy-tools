"""Register the existing game library with the feature-module dashboard."""

from .game_manager import GameLibraryWidget


def get_feature():
    return {
        "name": "游戏库",
        "icon": "assets/icons/gamepad.png",
        "category": "娱乐",
        "widget": GameLibraryWidget,
    }
