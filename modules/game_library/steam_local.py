"""Steam desktop-client discovery and tolerant KeyValues parsing."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional


_TOKEN_RE = re.compile(
    r"""
    \s+
    |//[^\r\n]*
    |(?P<brace>[{}])
    |"(?P<quoted>(?:\\.|[^"\\])*)"
    |(?P<bare>[^\s{}"]+)
    """,
    re.VERBOSE,
)


def _decode_vdf_string(value: str) -> str:
    return value.replace(r"\"", '"').replace(r"\\", "\\")


def _tokens(text: str) -> list[str]:
    output = []
    position = 0
    while position < len(text):
        match = _TOKEN_RE.match(text, position)
        if not match:
            position += 1
            continue
        position = match.end()
        raw = match.group(0)
        if raw.isspace() or raw.startswith("//"):
            continue
        if match.group("brace"):
            output.append(match.group("brace"))
        elif match.group("quoted") is not None:
            output.append(_decode_vdf_string(match.group("quoted")))
        elif match.group("bare") is not None:
            output.append(match.group("bare"))
    return output


def parse_vdf(text: str) -> dict[str, Any]:
    """Parse the subset of Valve KeyValues used by library and manifest files."""

    tokens = _tokens(text)
    index = 0

    def parse_object(expect_close: bool = False) -> dict[str, Any]:
        nonlocal index
        result: dict[str, Any] = {}
        while index < len(tokens):
            token = tokens[index]
            if token == "}":
                if not expect_close:
                    raise ValueError("意外的 VDF 结束括号")
                index += 1
                return result
            if token == "{":
                raise ValueError("VDF 对象缺少键")
            key = token
            index += 1
            if index >= len(tokens):
                result[key] = ""
                break
            if tokens[index] == "{":
                index += 1
                value = parse_object(expect_close=True)
            else:
                value = tokens[index]
                index += 1
            if key in result:
                previous = result[key]
                result[key] = previous + [value] if isinstance(previous, list) else [previous, value]
            else:
                result[key] = value
        if expect_close:
            raise ValueError("VDF 对象缺少结束括号")
        return result

    return parse_object()


def read_vdf(path: str) -> dict[str, Any]:
    last_error = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            with open(path, "r", encoding=encoding) as stream:
                return parse_vdf(stream.read())
        except UnicodeDecodeError as error:
            last_error = error
    if last_error:
        raise last_error
    return {}


@dataclass(frozen=True)
class SteamInstall:
    app_id: str
    name: str
    install_path: str
    steamapps_folder: str
    manifest_path: str

    def to_dict(self) -> dict[str, str]:
        return {
            "app_id": self.app_id,
            "name": self.name,
            "install_path": self.install_path,
            "steamapps_folder": self.steamapps_folder,
            "manifest_path": self.manifest_path,
        }


class SteamLocalScanner:
    EXCLUDED_EXECUTABLE_PARTS = {
        "unins", "setup", "install", "crash", "report", "update",
        "vc_redist", "directx", "dxsetup", "easyanticheat",
        "unitycrashhandler", "unrealcefsubprocess",
    }

    @staticmethod
    def find_steam_path() -> Optional[str]:
        candidates: list[str] = []
        try:
            import winreg

            locations = [
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            ]
            for hive, key_name, value_name in locations:
                try:
                    with winreg.OpenKey(hive, key_name) as key:
                        value, _ = winreg.QueryValueEx(key, value_name)
                    candidates.append(str(value))
                except OSError:
                    continue
        except ImportError:
            pass
        candidates.extend([
            r"C:\Program Files (x86)\Steam",
            r"C:\Program Files\Steam",
            r"D:\Steam",
            r"E:\Steam",
        ])
        for candidate in candidates:
            normalized = os.path.normpath(os.path.expandvars(candidate))
            if os.path.isdir(os.path.join(normalized, "steamapps")):
                return normalized
        return None

    @staticmethod
    def library_folders(steam_path: str) -> list[str]:
        primary = os.path.normpath(os.path.join(steam_path, "steamapps"))
        folders = [primary] if os.path.isdir(primary) else []
        path = os.path.join(primary, "libraryfolders.vdf")
        if not os.path.isfile(path):
            return folders
        try:
            data = read_vdf(path)
        except (OSError, ValueError, UnicodeError):
            return folders
        root = data.get("libraryfolders", data)
        if isinstance(root, dict):
            for value in root.values():
                if isinstance(value, dict):
                    candidate = value.get("path")
                else:
                    candidate = value if isinstance(value, str) and (":" in value or value.startswith("/")) else None
                if not candidate:
                    continue
                steamapps = os.path.normpath(os.path.join(str(candidate), "steamapps"))
                if os.path.isdir(steamapps) and os.path.normcase(steamapps) not in {
                    os.path.normcase(item) for item in folders
                }:
                    folders.append(steamapps)
        return folders

    @staticmethod
    def parse_manifest(path: str, steamapps_folder: str) -> Optional[SteamInstall]:
        try:
            data = read_vdf(path)
        except (OSError, ValueError, UnicodeError):
            return None
        state = data.get("AppState", data.get("appstate", data))
        if not isinstance(state, dict):
            return None
        app_id = str(state.get("appid") or "")
        install_dir = str(state.get("installdir") or "")
        if not app_id.isdigit() or not install_dir:
            return None
        install_path = os.path.normpath(os.path.join(steamapps_folder, "common", install_dir))
        if not os.path.isdir(install_path):
            return None
        return SteamInstall(
            app_id=app_id,
            name=str(state.get("name") or f"Steam Game {app_id}"),
            install_path=install_path,
            steamapps_folder=os.path.normpath(steamapps_folder),
            manifest_path=os.path.normpath(path),
        )

    def scan(
        self,
        steam_path: Optional[str] = None,
        *,
        cancelled: Optional[Callable[[], bool]] = None,
        progress: Optional[Callable[[str], None]] = None,
    ) -> list[SteamInstall]:
        root = steam_path or self.find_steam_path()
        if not root:
            return []
        found: list[SteamInstall] = []
        seen: set[str] = set()
        for folder in self.library_folders(root):
            if cancelled and cancelled():
                break
            if progress:
                progress(f"正在扫描 {folder}")
            try:
                manifests = sorted(Path(folder).glob("appmanifest_*.acf"))
            except OSError:
                continue
            for manifest in manifests:
                if cancelled and cancelled():
                    return found
                game = self.parse_manifest(str(manifest), folder)
                if game and game.app_id not in seen:
                    seen.add(game.app_id)
                    found.append(game)
        return found

    @classmethod
    def find_executable(cls, install_path: str, title: str = "", max_depth: int = 4) -> Optional[str]:
        root = Path(install_path)
        if not root.is_dir():
            return None
        normalized_names = {
            re.sub(r"[\W_]+", "", value.casefold())
            for value in (root.name, title)
            if value
        }
        candidates: list[tuple[float, str]] = []
        for current_root, dirs, files in os.walk(root):
            relative = Path(current_root).relative_to(root)
            depth = len(relative.parts)
            if depth >= max_depth:
                dirs[:] = []
            dirs[:] = [
                item for item in dirs
                if item.casefold() not in {"redist", "_commonredist", "support", "installer"}
            ]
            for filename in files:
                lower = filename.casefold()
                if not lower.endswith(".exe") or any(part in lower for part in cls.EXCLUDED_EXECUTABLE_PARTS):
                    continue
                full_path = os.path.join(current_root, filename)
                try:
                    size = os.path.getsize(full_path)
                except OSError:
                    continue
                stem = re.sub(r"[\W_]+", "", Path(filename).stem.casefold())
                score = min(size / (1024 * 1024), 200)
                if stem in normalized_names:
                    score += 250
                if any(piece in lower for piece in ("shipping", "win64", "x64")):
                    score += 40
                score -= depth * 4
                candidates.append((score, os.path.normpath(full_path)))
        return max(candidates, default=(0.0, None), key=lambda item: item[0])[1]
