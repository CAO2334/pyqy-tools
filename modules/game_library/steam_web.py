"""Official Steam Web API client and locally indexed public app catalog."""

from __future__ import annotations

import difflib
import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from contextlib import closing
from typing import Callable, Iterable, Optional


PUBLIC_API_BASE = "https://api.steampowered.com"


class SteamWebApiError(RuntimeError):
    def __init__(self, message: str, *, status: int = 0):
        super().__init__(message)
        self.status = status


def _default_request_json(url: str, params: dict, timeout: float = 20.0) -> dict:
    params = dict(params)
    api_key = str(params.pop("key", "") or "")
    query = urllib.parse.urlencode({
        key: value
        for key, value in params.items()
        if value is not None
    })
    headers = {
        "Accept": "application/json",
        "User-Agent": "PotatoToolbox/2.0 (Windows game library)",
    }
    if api_key:
        headers["x-webapi-key"] = api_key
    request = urllib.request.Request(
        f"{url}?{query}",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code in {401, 403}:
            raise SteamWebApiError(
                "Steam Web API Key 无效，或目标资料没有公开",
                status=error.code,
            ) from error
        if error.code == 429:
            raise SteamWebApiError("Steam Web API 请求过于频繁，请稍后重试", status=429) from error
        raise SteamWebApiError(f"Steam Web API HTTP {error.code}", status=error.code) from error
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise SteamWebApiError(f"Steam Web API 请求失败：{error}") from error


@dataclass(frozen=True)
class SteamOwnedGame:
    app_id: str
    name: str
    playtime_minutes: int
    recent_playtime_minutes: int
    icon_hash: str = ""

    @classmethod
    def from_api(cls, value: dict) -> "SteamOwnedGame":
        return cls(
            app_id=str(value.get("appid") or ""),
            name=str(value.get("name") or ""),
            playtime_minutes=int(value.get("playtime_forever") or 0),
            recent_playtime_minutes=int(value.get("playtime_2weeks") or 0),
            icon_hash=str(value.get("img_icon_url") or ""),
        )


class SteamWebApiClient:
    def __init__(
        self,
        api_key: str,
        *,
        request_json: Callable[[str, dict, float], dict] = _default_request_json,
        api_base: str = PUBLIC_API_BASE,
    ):
        self.api_key = str(api_key or "").strip()
        self.request_json = request_json
        self.api_base = api_base.rstrip("/")

    def _request(self, interface: str, method: str, version: int, **params) -> dict:
        if not self.api_key:
            raise SteamWebApiError("尚未配置 Steam User Web API Key")
        params.setdefault("key", self.api_key)
        url = f"{self.api_base}/{interface}/{method}/v{version}/"
        for attempt in range(3):
            try:
                return self.request_json(url, params, 25.0)
            except SteamWebApiError as error:
                if error.status not in {429, 500, 502, 503, 504} or attempt == 2:
                    raise
                time.sleep(1.0 * (2 ** attempt))
        raise SteamWebApiError("Steam Web API 请求失败")

    def get_owned_games(self, steam_id: str) -> list[SteamOwnedGame]:
        steam_id = str(steam_id or "").strip()
        if not steam_id.isdigit():
            raise SteamWebApiError("SteamID64 必须为数字")
        payload = self._request(
            "IPlayerService",
            "GetOwnedGames",
            1,
            steamid=steam_id,
            include_appinfo="true",
            include_played_free_games="true",
        )
        response = payload.get("response") or {}
        rows = response.get("games") or []
        return [
            SteamOwnedGame.from_api(row)
            for row in rows
            if isinstance(row, dict) and row.get("appid") is not None
        ]

    def get_player_achievements(self, steam_id: str, app_id: str, language: str = "schinese") -> list[dict]:
        payload = self._request(
            "ISteamUserStats",
            "GetPlayerAchievements",
            1,
            steamid=str(steam_id),
            appid=str(app_id),
            l=language,
        )
        stats = payload.get("playerstats") or {}
        if stats.get("success") is False:
            return []
        return [
            {
                "api_name": str(item.get("apiname") or ""),
                "achieved": bool(item.get("achieved")),
                "unlock_time": int(item.get("unlocktime") or 0),
                "name": str(item.get("name") or ""),
                "description": str(item.get("description") or ""),
            }
            for item in (stats.get("achievements") or [])
            if isinstance(item, dict)
        ]

    def iter_store_apps(
        self,
        *,
        if_modified_since: int = 0,
        max_results: int = 50000,
        cancelled: Optional[Callable[[], bool]] = None,
    ):
        last_appid = 0
        while True:
            if cancelled and cancelled():
                return
            payload = self._request(
                "IStoreService",
                "GetAppList",
                1,
                if_modified_since=int(if_modified_since or 0),
                include_games="true",
                include_dlc="false",
                include_software="false",
                include_videos="false",
                include_hardware="false",
                last_appid=last_appid,
                max_results=max_results,
            )
            response = payload.get("response") or {}
            apps = response.get("apps") or []
            for app in apps:
                if isinstance(app, dict) and app.get("appid") is not None:
                    yield app
            if not apps or not response.get("have_more_results"):
                return
            next_appid = int(response.get("last_appid") or apps[-1].get("appid") or 0)
            if next_appid <= last_appid:
                return
            last_appid = next_appid


class SteamCatalog:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=20)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self):
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS steam_apps (
                    app_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    last_modified INTEGER NOT NULL DEFAULT 0,
                    price_change_number INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_steam_apps_name
                    ON steam_apps(name COLLATE NOCASE);
                CREATE TABLE IF NOT EXISTS steam_catalog_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def sync(
        self,
        client: SteamWebApiClient,
        *,
        incremental: bool = True,
        cancelled: Optional[Callable[[], bool]] = None,
        progress: Optional[Callable[[int], None]] = None,
    ) -> int:
        since = self.last_sync if incremental else 0
        count = 0
        batch = []
        with closing(self._connect()) as connection, connection:
            for app in client.iter_store_apps(
                if_modified_since=since,
                cancelled=cancelled,
            ):
                batch.append((
                    int(app.get("appid") or 0),
                    str(app.get("name") or app.get("app_name") or ""),
                    int(app.get("last_modified") or 0),
                    int(app.get("price_change_number") or 0),
                ))
                if len(batch) >= 1000:
                    self._upsert(connection, batch)
                    count += len(batch)
                    batch.clear()
                    if progress:
                        progress(count)
            if batch:
                self._upsert(connection, batch)
                count += len(batch)
            if cancelled and cancelled():
                connection.rollback()
                return 0
            now = int(time.time())
            connection.execute(
                "INSERT OR REPLACE INTO steam_catalog_state(key, value) VALUES('last_sync', ?)",
                (str(now),),
            )
        return count

    @staticmethod
    def _upsert(connection, rows: Iterable[tuple]):
        connection.executemany(
            """
            INSERT INTO steam_apps(app_id, name, last_modified, price_change_number)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(app_id) DO UPDATE SET
                name=excluded.name,
                last_modified=excluded.last_modified,
                price_change_number=excluded.price_change_number
            """,
            rows,
        )

    @property
    def last_sync(self) -> int:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT value FROM steam_catalog_state WHERE key='last_sync'"
            ).fetchone()
        return int(row["value"]) if row else 0

    def search(self, keyword: str, limit: int = 20) -> list[dict]:
        query = str(keyword or "").strip()
        if not query:
            return []
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT app_id, name FROM steam_apps
                WHERE name LIKE ? COLLATE NOCASE
                ORDER BY CASE WHEN name = ? COLLATE NOCASE THEN 0 ELSE 1 END, name
                LIMIT ?
                """,
                (f"%{query}%", query, max(limit * 5, 50)),
            ).fetchall()
        ranked = []
        folded = query.casefold()
        for row in rows:
            name = str(row["name"])
            ratio = difflib.SequenceMatcher(None, folded, name.casefold()).ratio()
            ranked.append({
                "app_id": str(row["app_id"]),
                "name": name,
                "match_score": ratio,
            })
        ranked.sort(key=lambda item: item["match_score"], reverse=True)
        return ranked[:limit]

    def get(self, app_id: str) -> Optional[dict]:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT app_id, name FROM steam_apps WHERE app_id=?",
                (int(app_id),),
            ).fetchone()
        if not row:
            return None
        return {
            "app_id": str(row["app_id"]),
            "name": str(row["name"]),
            "match_score": 1.0,
        }
