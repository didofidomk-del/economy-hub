"""Common collector contracts and fault-isolation helpers."""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Callable, Iterable

from economy_hub.db import ObservationRow, SeriesMeta
from economy_hub.utils import redact


@dataclass
class CollectorBatch:
    series: list[SeriesMeta] = field(default_factory=list)
    observations: list[ObservationRow] = field(default_factory=list)


@dataclass
class CollectorOutcome:
    source_name: str
    is_core: bool
    status: str  # 'ok' | 'failed' | 'skipped'
    batch: CollectorBatch | None = None
    duration_ms: int = 0
    error_message: str | None = None


def run_isolated(
    source_name: str,
    is_core: bool,
    fn: Callable[[], CollectorBatch],
    *,
    secrets: Iterable[str] = (),
) -> CollectorOutcome:
    start = time.monotonic()
    try:
        batch = fn()
        elapsed = int((time.monotonic() - start) * 1000)
        return CollectorOutcome(
            source_name=source_name,
            is_core=is_core,
            status="ok",
            batch=batch,
            duration_ms=elapsed,
        )
    except Exception as exc:
        elapsed = int((time.monotonic() - start) * 1000)
        msg = redact(f"{type(exc).__name__}: {exc}", secrets)
        return CollectorOutcome(
            source_name=source_name,
            is_core=is_core,
            status="failed",
            batch=None,
            duration_ms=elapsed,
            error_message=msg[:500],
        )
