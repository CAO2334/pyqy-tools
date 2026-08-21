"""Non-destructive metadata application with per-field provenance."""

from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Any


def _present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


def _character_dicts(value) -> list[dict]:
    return [
        item.to_dict() if hasattr(item, "to_dict") else dict(item)
        for item in (value or [])
        if hasattr(item, "to_dict") or isinstance(item, dict)
    ]


def metadata_match_score(game, metadata) -> float:
    def normalize(value):
        text = unicodedata.normalize("NFKC", str(value or "")).casefold()
        return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)

    expected = normalize(getattr(game, "title", ""))
    if not expected:
        return 0.0
    candidates = [
        getattr(metadata, "title", ""),
        getattr(metadata, "title_cn", ""),
        *(getattr(metadata, "aliases", []) or []),
    ]
    scores = [
        difflib.SequenceMatcher(None, expected, normalize(candidate)).ratio()
        for candidate in candidates
        if normalize(candidate)
    ]
    return max(scores, default=0.0)


def apply_metadata(game, metadata, *, overwrite: bool = True) -> set[str]:
    """Apply only meaningful values and never erase a field with an empty result."""

    if not game or not metadata:
        return set()
    source = str(getattr(metadata, "source", "") or "").casefold()
    source_id = str(getattr(metadata, "source_id", "") or "")
    changed: set[str] = set()

    mappings = {
        "title": getattr(metadata, "title", ""),
        "developer": getattr(metadata, "developer", ""),
        "description": getattr(metadata, "summary", ""),
        "release_date": getattr(metadata, "release_date", ""),
        "platforms": getattr(metadata, "platforms", []),
        "languages": getattr(metadata, "languages", []),
        "developers": getattr(metadata, "developers", []),
        "external_links": getattr(metadata, "external_urls", []),
        "tags": getattr(metadata, "tags", []),
        "characters": _character_dicts(getattr(metadata, "characters", [])),
    }

    locked = set(getattr(game, "metadata_locked_fields", set()) or set())
    for field, value in mappings.items():
        if field in locked or not _present(value):
            continue
        current = getattr(game, field, None)
        if overwrite or not _present(current):
            if field == "release_date":
                normalized = str(value)
            elif field in {
                "platforms", "languages", "developers", "external_links",
                "tags", "characters",
            }:
                normalized = list(value)
            else:
                normalized = value
            if current != normalized:
                setattr(game, field, normalized)
                changed.add(field)
            if source:
                game.field_sources[field] = source

    if source_id and source:
        game.source_refs[source] = source_id
        game.scraped_id = source_id
        game.source = source
        changed.update({"source_refs", "scraped_id", "source"})
    for ref_source, ref_id in (getattr(metadata, "source_refs", {}) or {}).items():
        if ref_id not in (None, ""):
            game.source_refs[str(ref_source).casefold()] = str(ref_id)
            changed.add("source_refs")
    return changed
