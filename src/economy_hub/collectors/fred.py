"""FRED official CSV collector (daily FX/yields + monthly/quarterly US macro)."""
from __future__ import annotations

import csv
from datetime import date
import io
import math
from typing import Callable

from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow
from economy_hub.registry import FRED_BASE_URL, FRED_SPECS, fred_series_meta
from economy_hub.utils import http_get_text, shift_months, today_kst


def _normalize_period(obs_date: date, freq: str) -> str:
    if freq == "D":
        return obs_date.isoformat()
    if freq == "M":
        return obs_date.strftime("%Y-%m")
    if freq == "Q":
        quarter = (obs_date.month - 1) // 3 + 1
        return f"{obs_date.year}Q{quarter}"
    return str(obs_date.year)


def parse_fred_csv(
    body: str,
    code: str,
    *,
    freq: str,
    signed: bool,
    today: date,
) -> list[ObservationRow]:
    reader = csv.DictReader(io.StringIO(body))
    if not reader.fieldnames or code not in reader.fieldnames:
        raise ValueError(f"FRED CSV missing expected column {code}")

    series_id = f"FRED:{code}"
    rows: list[ObservationRow] = []
    seen: set[str] = set()
    valid_count = 0

    for raw_row in reader:
        raw_date = (raw_row.get("observation_date") or raw_row.get("DATE") or "").strip()
        if not raw_date:
            continue
        obs_date = date.fromisoformat(raw_date)
        if freq == "D":
            if obs_date > today:
                raise ValueError(f"Future FRED observation date {obs_date} for {code}")
        elif freq == "M":
            if obs_date.day != 1 or shift_months(obs_date, 1) > today:
                continue
        elif freq == "Q":
            if obs_date.day != 1 or (obs_date.month - 1) % 3 != 0 or shift_months(obs_date, 3) > today:
                continue

        period = _normalize_period(obs_date, freq)
        if period in seen:
            raise ValueError(f"Duplicate FRED period {period} for {code}")
        seen.add(period)

        raw_val = (raw_row.get(code) or "").strip()
        if raw_val in ("", "."):
            rows.append(ObservationRow(series_id=series_id, period=period, value=None, status="missing"))
            continue

        val = float(raw_val)
        if not math.isfinite(val) or (not signed and val <= 0):
            raise ValueError(f"Invalid FRED value {raw_val!r} for {code} on {period}")
        rows.append(ObservationRow(series_id=series_id, period=period, value=val, status="observed"))
        valid_count += 1

    if valid_count < 2:
        raise ValueError(f"Insufficient valid FRED observations for {code} ({valid_count})")
    return rows


def collect_fred(
    *,
    today: date | None = None,
    get_text: Callable[[str], str] = http_get_text,
) -> CollectorBatch:
    as_of = today or today_kst()
    metas = fred_series_meta()
    observations: list[ObservationRow] = []
    for spec in FRED_SPECS:
        url = FRED_BASE_URL + spec["code"]
        body = get_text(url)
        observations.extend(
            parse_fred_csv(
                body,
                spec["code"],
                freq=spec["freq"],
                signed=spec["signed"],
                today=as_of,
            )
        )
    return CollectorBatch(series=metas, observations=observations)
