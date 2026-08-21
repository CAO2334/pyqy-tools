"""Game-library domain models with backwards-compatible JSON migration."""

from __future__ import annotations

import os
import uuid
from typing import Any, Dict, Iterable, Optional


CURRENT_GAME_SCHEMA_VERSION = 2


def _string_list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value if str(item or "").strip()]


class Game:
    """Mutable game record used by the existing PyQt views.

    The constructor intentionally keeps the original keyword arguments so old
    callers and saved libraries continue to load while new multi-source fields
    are introduced.
    """

    def __init__(
        self,
        title: str,
        exe_path: str,
        game_id: Optional[str] = None,
        working_dir: Optional[str] = None,
        icon_path: Optional[str] = None,
        play_time: float = 0.0,
        last_played: Optional[str] = None,
        use_locale_emulator: bool = False,
        le_path: str = "",
        command_args: str = "",
        description: str = "",
        run_as_admin: bool = False,
        developer: str = "",
        tags: Optional[Iterable[str]] = None,
        scraped_id: Optional[str] = None,
        source: str = "local",
        executable_confirmed: bool = False,
        use_magpie: bool = False,
        high_dpi_scaling: bool = False,
        text_folder_path: Optional[str] = None,
        target_process_name: Optional[str] = None,
        is_favorite: bool = False,
        is_archive: bool = False,
        characters: Optional[list[dict]] = None,
        play_history: Optional[list[dict]] = None,
        steam_app_id: Optional[str] = None,
        steam_header_path: Optional[str] = None,
        *,
        media_kind: Optional[str] = None,
        source_refs: Optional[Dict[str, str]] = None,
        field_sources: Optional[Dict[str, str]] = None,
        metadata_locked_fields: Optional[Iterable[str]] = None,
        release_date: str = "",
        platforms: Optional[Iterable[str]] = None,
        languages: Optional[Iterable[str]] = None,
        developers: Optional[Iterable[str]] = None,
        external_links: Optional[list[dict]] = None,
        achievements: Optional[list[dict]] = None,
        steam_playtime_minutes: int = 0,
        steam_last_synced: Optional[str] = None,
        launch_mode: str = "auto",
        schema_version: int = CURRENT_GAME_SCHEMA_VERSION,
    ):
        self.id = game_id or str(uuid.uuid4())
        self.title = str(title or "")
        self.exe_path = os.path.normpath(exe_path) if exe_path else ""
        default_dir = os.path.dirname(self.exe_path) if self.exe_path else ""
        self.working_dir = os.path.normpath(working_dir or default_dir)
        self.icon_path = icon_path
        self.play_time = float(play_time or 0.0)
        self.last_played = last_played
        self.use_locale_emulator = bool(use_locale_emulator)
        self.le_path = le_path
        self.command_args = command_args
        self.description = description
        self.run_as_admin = bool(run_as_admin)
        self.developer = developer
        self.tags = _string_list(tags)
        self.is_favorite = bool(is_favorite)
        self.scraped_id = str(scraped_id) if scraped_id not in (None, "") else None
        self.source = str(source or "local")
        self.executable_confirmed = bool(executable_confirmed)
        self.use_magpie = bool(use_magpie)
        self.high_dpi_scaling = bool(high_dpi_scaling)
        self.text_folder_path = os.path.normpath(text_folder_path or self.working_dir)
        self.target_process_name = target_process_name
        self.is_archive = bool(is_archive)
        self.characters = list(characters or [])
        self.play_history = list(play_history or [])
        self.steam_app_id = str(steam_app_id) if steam_app_id not in (None, "") else None
        self.steam_header_path = steam_header_path

        inferred_kind = "game" if self.steam_app_id or self.source.casefold() == "steam" else "visual_novel"
        self.media_kind = str(media_kind or inferred_kind)
        self.source_refs = {
            str(key).casefold(): str(value)
            for key, value in (source_refs or {}).items()
            if value not in (None, "")
        }
        if self.scraped_id and self.source:
            self.source_refs.setdefault(self.source.casefold(), self.scraped_id)
        if self.steam_app_id:
            self.source_refs.setdefault("steam", self.steam_app_id)
        self.field_sources = {
            str(key): str(value)
            for key, value in (field_sources or {}).items()
            if value not in (None, "")
        }
        self.metadata_locked_fields = set(_string_list(metadata_locked_fields))
        self.release_date = str(release_date or "")
        self.platforms = _string_list(platforms)
        self.languages = _string_list(languages)
        self.developers = _string_list(developers)
        if self.developer and self.developer not in self.developers:
            self.developers.insert(0, self.developer)
        self.external_links = list(external_links or [])
        self.achievements = list(achievements or [])
        self.steam_playtime_minutes = int(steam_playtime_minutes or 0)
        self.steam_last_synced = steam_last_synced
        self.launch_mode = launch_mode if launch_mode in {"auto", "steam", "executable"} else "auto"
        self.schema_version = CURRENT_GAME_SCHEMA_VERSION

    @property
    def should_launch_via_steam(self) -> bool:
        return bool(
            self.steam_app_id
            and self.launch_mode in {"auto", "steam"}
        )

    def to_dict(self) -> dict:
        return {
            "schema_version": CURRENT_GAME_SCHEMA_VERSION,
            "id": self.id,
            "title": self.title,
            "exe_path": self.exe_path,
            "working_dir": self.working_dir,
            "icon_path": self.icon_path,
            "play_time": self.play_time,
            "last_played": self.last_played,
            "use_locale_emulator": self.use_locale_emulator,
            "le_path": self.le_path,
            "command_args": self.command_args,
            "description": self.description,
            "run_as_admin": self.run_as_admin,
            "developer": self.developer,
            "developers": self.developers,
            "tags": self.tags,
            "is_favorite": self.is_favorite,
            "scraped_id": self.scraped_id,
            "source": self.source,
            "source_refs": dict(self.source_refs),
            "field_sources": dict(self.field_sources),
            "metadata_locked_fields": sorted(self.metadata_locked_fields),
            "media_kind": self.media_kind,
            "release_date": self.release_date,
            "platforms": self.platforms,
            "languages": self.languages,
            "external_links": self.external_links,
            "executable_confirmed": self.executable_confirmed,
            "use_magpie": self.use_magpie,
            "high_dpi_scaling": self.high_dpi_scaling,
            "text_folder_path": self.text_folder_path,
            "target_process_name": self.target_process_name,
            "is_archive": self.is_archive,
            "characters": self.characters,
            "play_history": self.play_history,
            "steam_app_id": self.steam_app_id,
            "steam_header_path": self.steam_header_path,
            "steam_playtime_minutes": self.steam_playtime_minutes,
            "steam_last_synced": self.steam_last_synced,
            "achievements": self.achievements,
            "launch_mode": self.launch_mode,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Game":
        data = dict(data or {})
        return cls(
            title=data.get("title", ""),
            exe_path=data.get("exe_path", ""),
            game_id=data.get("id"),
            working_dir=data.get("working_dir"),
            icon_path=data.get("icon_path"),
            play_time=data.get("play_time", 0.0),
            last_played=data.get("last_played"),
            use_locale_emulator=data.get("use_locale_emulator", False),
            le_path=data.get("le_path", ""),
            command_args=data.get("command_args", ""),
            description=data.get("description", ""),
            run_as_admin=data.get("run_as_admin", False),
            developer=data.get("developer", ""),
            developers=data.get("developers", []),
            tags=data.get("tags", []),
            is_favorite=data.get("is_favorite", False),
            scraped_id=data.get("scraped_id"),
            source=data.get("source", "local"),
            source_refs=data.get("source_refs", {}),
            field_sources=data.get("field_sources", {}),
            metadata_locked_fields=data.get("metadata_locked_fields", []),
            media_kind=data.get("media_kind"),
            release_date=data.get("release_date", ""),
            platforms=data.get("platforms", []),
            languages=data.get("languages", []),
            external_links=data.get("external_links", []),
            executable_confirmed=data.get("executable_confirmed", False),
            use_magpie=data.get("use_magpie", False),
            high_dpi_scaling=data.get("high_dpi_scaling", False),
            text_folder_path=data.get("text_folder_path"),
            target_process_name=data.get("target_process_name"),
            is_archive=data.get("is_archive", False),
            characters=data.get("characters", []),
            play_history=data.get("play_history", []),
            steam_app_id=data.get("steam_app_id"),
            steam_header_path=data.get("steam_header_path"),
            steam_playtime_minutes=data.get("steam_playtime_minutes", 0),
            steam_last_synced=data.get("steam_last_synced"),
            achievements=data.get("achievements", []),
            launch_mode=data.get("launch_mode", "auto"),
            schema_version=data.get("schema_version", 1),
        )

    def add_play_session(self, start_time, end_time, duration):
        session = {
            "start_time": start_time.isoformat() if hasattr(start_time, "isoformat") else str(start_time),
            "end_time": end_time.isoformat() if hasattr(end_time, "isoformat") else str(end_time),
            "duration": float(duration or 0.0),
        }
        self.play_history.append(session)
        self.play_time += session["duration"]
