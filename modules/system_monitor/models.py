from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any


VALID_STATUSES = {"ok", "warming", "partial", "unavailable", "error"}


@dataclass(slots=True)
class CollectionResult:
    """Result returned by a single monitoring data source."""

    data: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    message: str = ""

    def __post_init__(self) -> None:
        if self.status not in VALID_STATUSES:
            raise ValueError(f"Unsupported monitor status: {self.status}")


@dataclass(slots=True)
class MonitorSnapshot:
    """Thread-safe payload sent from the collector worker to the UI."""

    page: str
    generation: int
    data: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    message: str = ""
    sampled_at: float = field(default_factory=time.time)
    duration_ms: float = 0.0

    def __post_init__(self) -> None:
        if self.status not in VALID_STATUSES:
            raise ValueError(f"Unsupported monitor status: {self.status}")
