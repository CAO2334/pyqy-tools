"""Atomic game-library and module-setting persistence."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from typing import Iterable

from .models import CURRENT_GAME_SCHEMA_VERSION, Game
from .secrets import protect_text, unprotect_text


def _atomic_json_write(path: str, payload, *, create_backup: bool = True) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.",
        suffix=".tmp",
        dir=directory,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        if create_backup and os.path.exists(path):
            shutil.copy2(path, f"{path}.bak")
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


class GameRepository:
    """Load old list-shaped files and save a versioned, recoverable library."""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self._lock = threading.RLock()
        self.recovered_from_backup = False
        self.last_error = ""

    def load(self) -> list[Game]:
        with self._lock:
            self.recovered_from_backup = False
            self.last_error = ""
            if not os.path.exists(self.path):
                return []
            try:
                payload = self._read(self.path)
            except (OSError, ValueError, json.JSONDecodeError) as error:
                self.last_error = str(error)
                backup_path = f"{self.path}.bak"
                if not os.path.exists(backup_path):
                    return []
                try:
                    payload = self._read(backup_path)
                    self.recovered_from_backup = True
                except (OSError, ValueError, json.JSONDecodeError) as backup_error:
                    self.last_error = f"{error}; backup: {backup_error}"
                    return []
            records = payload.get("games", []) if isinstance(payload, dict) else payload
            if not isinstance(records, list):
                self.last_error = "游戏库根节点既不是列表也不是包含 games 的对象"
                return []
            return [Game.from_dict(item) for item in records if isinstance(item, dict)]

    @staticmethod
    def _read(path: str):
        with open(path, "r", encoding="utf-8-sig") as stream:
            return json.load(stream)

    def save(self, games: Iterable[Game]) -> None:
        payload = {
            "schema_version": CURRENT_GAME_SCHEMA_VERSION,
            "games": [game.to_dict() for game in games],
        }
        with self._lock:
            _atomic_json_write(
                self.path,
                payload,
                create_backup=not self.recovered_from_backup,
            )
            self.recovered_from_backup = False


class GameLibraryConfig:
    DEFAULTS = {
        "schema_version": 1,
        "search_extensions": [
            ".xp3", ".arc", ".dat", ".ini", ".dll", ".txt",
            ".pac", ".noa", ".sh", ".bin", ".pck",
        ],
        "recursive_search": False,
        "magpie_path": "",
        "le_default_path": "",
        "overwrite_names": False,
        "steam_api_key_protected": "",
        "steam_id": "",
        "steam_catalog_updated_at": 0,
        "metadata_offline": False,
        "metadata_offline_source": "全部",
    }

    def __init__(self, path: str, legacy_path: str | None = None):
        self.path = os.path.abspath(path)
        self.legacy_path = os.path.abspath(legacy_path) if legacy_path else None
        self.config = dict(self.DEFAULTS)
        self._lock = threading.RLock()
        self.load_config()

    def load_config(self):
        source = self.path
        if not os.path.exists(source) and self.legacy_path and os.path.exists(self.legacy_path):
            source = self.legacy_path
        if not os.path.exists(source):
            return
        try:
            with open(source, "r", encoding="utf-8-sig") as stream:
                value = json.load(stream)
            if isinstance(value, dict):
                allowed = set(self.DEFAULTS) | {"steam_api_key"}
                self.config.update({
                    key: item
                    for key, item in value.items()
                    if key in allowed
                })
                legacy_key = str(self.config.pop("steam_api_key", "") or "")
                if legacy_key and not self.config.get("steam_api_key_protected"):
                    self.config["steam_api_key_protected"] = protect_text(legacy_key)
        except (OSError, ValueError, json.JSONDecodeError):
            return
        if source != self.path:
            self.save_config()

    def save_config(self):
        with self._lock:
            _atomic_json_write(self.path, self.config)

    def get(self, key, default=None):
        return self.config.get(key, default)

    def set(self, key, value):
        self.config[key] = value
        self.save_config()

    def get_secret(self, key: str) -> str:
        return unprotect_text(self.config.get(f"{key}_protected", ""))

    def set_secret(self, key: str, value: str):
        self.config[f"{key}_protected"] = protect_text(value)
        self.save_config()
