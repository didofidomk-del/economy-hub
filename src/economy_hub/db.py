"""Normalized SQLite storage for Tier-1 curated economic series and revision history."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import math
from pathlib import Path
import sqlite3
from typing import Iterable

from economy_hub.utils import now_utc_iso

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS series (
    series_id        TEXT PRIMARY KEY,
    org              TEXT NOT NULL,
    code             TEXT NOT NULL,
    country          TEXT NOT NULL,
    category         TEXT NOT NULL,
    label_ko         TEXT NOT NULL,
    label_en         TEXT NOT NULL,
    freq             TEXT NOT NULL CHECK (freq IN ('D', 'W', 'M', 'Q', 'A')),
    unit             TEXT NOT NULL,
    seasonal_adj     TEXT NOT NULL DEFAULT 'NA' CHECK (seasonal_adj IN ('SA', 'NSA', 'NA')),
    comparable_group TEXT,
    source_url       TEXT NOT NULL,
    is_core          INTEGER NOT NULL DEFAULT 0 CHECK (is_core IN (0, 1)),
    updated_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_series_org ON series(org);
CREATE INDEX IF NOT EXISTS idx_series_country ON series(country);
CREATE INDEX IF NOT EXISTS idx_series_category ON series(category);
CREATE INDEX IF NOT EXISTS idx_series_comparable ON series(comparable_group);

CREATE TABLE IF NOT EXISTS observations (
    series_id    TEXT NOT NULL REFERENCES series(series_id),
    period       TEXT NOT NULL,
    revision     INTEGER NOT NULL CHECK (revision >= 1),
    value        REAL,
    status       TEXT NOT NULL DEFAULT 'observed'
                     CHECK (status IN ('observed', 'missing', 'forecast')),
    released_at  TEXT,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (series_id, period, revision)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_obs_series_period ON observations(series_id, period);

CREATE VIEW IF NOT EXISTS latest_observations AS
WITH ranked AS (
    SELECT
        series_id,
        period,
        revision,
        value,
        status,
        released_at,
        collected_at,
        ROW_NUMBER() OVER (PARTITION BY series_id, period ORDER BY revision DESC) AS rn
    FROM observations
)
SELECT series_id, period, revision, value, status, released_at, collected_at
FROM ranked
WHERE rn = 1;

CREATE TABLE IF NOT EXISTS collection_runs (
    run_id        TEXT PRIMARY KEY,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    as_of_kst     TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('running', 'ok', 'partial', 'failed')),
    core_ok       INTEGER NOT NULL DEFAULT 0 CHECK (core_ok IN (0, 1)),
    total_series  INTEGER NOT NULL DEFAULT 0,
    inserted_rows INTEGER NOT NULL DEFAULT 0,
    revised_rows  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS source_status (
    run_id        TEXT NOT NULL REFERENCES collection_runs(run_id),
    source_name   TEXT NOT NULL,
    is_core       INTEGER NOT NULL CHECK (is_core IN (0, 1)),
    status        TEXT NOT NULL CHECK (status IN ('ok', 'failed', 'skipped')),
    series_count  INTEGER NOT NULL DEFAULT 0,
    obs_count     INTEGER NOT NULL DEFAULT 0,
    inserted_rows INTEGER NOT NULL DEFAULT 0,
    revised_rows  INTEGER NOT NULL DEFAULT 0,
    duration_ms   INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    PRIMARY KEY (run_id, source_name)
);
"""


@dataclass(frozen=True)
class SeriesMeta:
    series_id: str
    org: str
    code: str
    country: str
    category: str
    label_ko: str
    label_en: str
    freq: str
    unit: str
    source_url: str
    seasonal_adj: str = "NA"
    comparable_group: str | None = None
    is_core: bool = False


@dataclass(frozen=True)
class ObservationRow:
    series_id: str
    period: str
    value: float | None
    status: str = "observed"
    released_at: str | None = None


def connect(db_path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path) -> None:
    with closing(connect(db_path)) as conn, conn:
        conn.executescript(SCHEMA_SQL)


def check_integrity(conn: sqlite3.Connection) -> None:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    if [tuple(r) for r in rows] != [("ok",)]:
        raise ValueError(f"SQLite integrity_check failed: {rows}")


def upsert_series(conn: sqlite3.Connection, items: Iterable[SeriesMeta], stamp: str | None = None) -> int:
    ts = stamp or now_utc_iso()
    rows = [
        (
            m.series_id,
            m.org,
            m.code,
            m.country,
            m.category,
            m.label_ko,
            m.label_en,
            m.freq,
            m.unit,
            m.seasonal_adj,
            m.comparable_group,
            m.source_url,
            1 if m.is_core else 0,
            ts,
        )
        for m in items
    ]
    conn.executemany(
        """
        INSERT INTO series (
            series_id, org, code, country, category, label_ko, label_en,
            freq, unit, seasonal_adj, comparable_group, source_url, is_core, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(series_id) DO UPDATE SET
            org = excluded.org,
            code = excluded.code,
            country = excluded.country,
            category = excluded.category,
            label_ko = excluded.label_ko,
            label_en = excluded.label_en,
            freq = excluded.freq,
            unit = excluded.unit,
            seasonal_adj = excluded.seasonal_adj,
            comparable_group = excluded.comparable_group,
            source_url = excluded.source_url,
            is_core = excluded.is_core,
            updated_at = excluded.updated_at
        """,
        rows,
    )
    return len(rows)


def _same_value(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is b
    return a == b


def save_observations(
    conn: sqlite3.Connection,
    observations: Iterable[ObservationRow],
    *,
    stamp: str | None = None,
) -> tuple[int, int]:
    """Append-only upsert preserving revision history.

    Returns (inserted_new_periods, revised_existing_periods).
    """
    ts = stamp or now_utc_iso()
    by_series: dict[str, dict[str, ObservationRow]] = {}
    for obs in observations:
        if obs.value is not None and not math.isfinite(obs.value):
            raise ValueError(f"Non-finite value for {obs.series_id} {obs.period}")
        if obs.status == "observed" and obs.value is None:
            raise ValueError(f"Observed row has None value: {obs.series_id} {obs.period}")
        bucket = by_series.setdefault(obs.series_id, {})
        if obs.period in bucket:
            raise ValueError(f"Duplicate period in batch: {obs.series_id} {obs.period}")
        bucket[obs.period] = obs

    inserted = 0
    revised = 0
    to_insert: list[tuple[str, str, int, float | None, str, str | None, str]] = []

    for series_id, period_map in by_series.items():
        current: dict[str, tuple[int, float | None, str]] = {}
        for row in conn.execute(
            """
            SELECT period, revision, value, status
            FROM latest_observations
            WHERE series_id = ?
            """,
            (series_id,),
        ):
            current[row["period"]] = (row["revision"], row["value"], row["status"])

        for period, obs in sorted(period_map.items()):
            prev = current.get(period)
            if prev is None:
                to_insert.append(
                    (series_id, period, 1, obs.value, obs.status, obs.released_at, ts)
                )
                inserted += 1
            else:
                prev_rev, prev_val, prev_status = prev
                if _same_value(prev_val, obs.value) and prev_status == obs.status:
                    continue
                to_insert.append(
                    (series_id, period, prev_rev + 1, obs.value, obs.status, obs.released_at, ts)
                )
                revised += 1

    if to_insert:
        conn.executemany(
            """
            INSERT INTO observations (
                series_id, period, revision, value, status, released_at, collected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            to_insert,
        )
    return inserted, revised


def record_run_start(conn: sqlite3.Connection, run_id: str, as_of_kst: str, started_at: str) -> None:
    conn.execute(
        """
        INSERT INTO collection_runs (run_id, started_at, as_of_kst, status, core_ok)
        VALUES (?, ?, ?, 'running', 0)
        """,
        (run_id, started_at, as_of_kst),
    )


def record_source_status(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    source_name: str,
    is_core: bool,
    status: str,
    series_count: int = 0,
    obs_count: int = 0,
    inserted_rows: int = 0,
    revised_rows: int = 0,
    duration_ms: int = 0,
    error_message: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO source_status (
            run_id, source_name, is_core, status, series_count, obs_count,
            inserted_rows, revised_rows, duration_ms, error_message
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            source_name,
            1 if is_core else 0,
            status,
            series_count,
            obs_count,
            inserted_rows,
            revised_rows,
            duration_ms,
            error_message,
        ),
    )


def record_run_finish(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    finished_at: str,
    status: str,
    core_ok: bool,
    total_series: int,
    inserted_rows: int,
    revised_rows: int,
) -> None:
    conn.execute(
        """
        UPDATE collection_runs
        SET finished_at = ?, status = ?, core_ok = ?,
            total_series = ?, inserted_rows = ?, revised_rows = ?
        WHERE run_id = ?
        """,
        (
            finished_at,
            status,
            1 if core_ok else 0,
            total_series,
            inserted_rows,
            revised_rows,
            run_id,
        ),
    )
