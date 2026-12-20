"""Bank of Korea ECOS official API collector (core + supplemental specs)."""
from __future__ import annotations

from datetime import date, timedelta
import json
import math
import re
from typing import Callable
from urllib.parse import quote

from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow, SeriesMeta
from economy_hub.registry import ECOS_BASE_URL, ECOS_CORE_SPECS
from economy_hub.utils import http_get_text, shift_months, today_kst, validate_ecos_key


def _format_ecos_bound(day: date, freq: str) -> str:
    if freq == "D":
        return day.strftime("%Y%m%d")
    if freq == "M":
        return day.strftime("%Y%m")
    if freq == "Q":
        return f"{day.year}Q{(day.month - 1) // 3 + 1}"
    return str(day.year)


def _normalize_ecos_time(raw: str, freq: str) -> str:
    if freq == "D" and re.fullmatch(r"\d{8}", raw):
        return date.fromisoformat(raw).isoformat()
    if freq == "M" and re.fullmatch(r"\d{6}", raw):
        return date.fromisoformat(raw + "01").strftime("%Y-%m")
    if freq == "Q" and re.fullmatch(r"\d{4}Q[1-4]", raw):
        return raw
    if freq == "A" and re.fullmatch(r"\d{4}", raw):
        return raw
    raise ValueError(f"Unexpected ECOS TIME format {raw!r} for freq {freq}")


def build_ecos_url(
    api_key: str,
    path: str,
    freq: str,
    start_bound: str,
    end_bound: str,
    first_row: int,
    last_row: int,
) -> str:
    table, items = path.split("/", 1)
    safe_key = quote(api_key, safe="")
    return (
        f"{ECOS_BASE_URL}/{safe_key}/json/kr/{first_row}/{last_row}/"
        f"{table}/{freq}/{start_bound}/{end_bound}/{items}"
    )


def parse_ecos_response(
    body: str,
    *,
    path: str,
    freq: str,
    expected_unit: str,
    series_id: str,
    divisor: float = 1.0,
) -> tuple[int, list[ObservationRow]]:
    payload = json.loads(body)
    if "StatisticSearch" not in payload:
        result_msg = payload.get("RESULT", {}).get("MESSAGE", "Missing StatisticSearch")
        raise ValueError(f"ECOS API error for {path}: {result_msg}")
    block = payload["StatisticSearch"]
    total_count = int(block["list_total_count"])
    raw_rows = block.get("row", [])
    rows: list[ObservationRow] = []

    for row in raw_rows:
        actual_path = "/".join(
            filter(None, [row.get("STAT_CODE")] + [row.get(f"ITEM_CODE{i}") for i in range(1, 5)])
        )
        if actual_path != path:
            raise ValueError(f"ECOS series mismatch: expected {path}, got {actual_path}")
        actual_unit = (row.get("UNIT_NAME") or "").strip()
        if expected_unit and actual_unit != expected_unit:
            raise ValueError(
                f"ECOS unit mismatch for {path}: expected {expected_unit!r}, got {actual_unit!r}"
            )
        period = _normalize_ecos_time(row["TIME"], freq)
        raw_val = row.get("DATA_VALUE")
        if raw_val in (None, "", "-", ".."):
            rows.append(ObservationRow(series_id=series_id, period=period, value=None, status="missing"))
            continue
        val = float(str(raw_val).replace(",", "")) / divisor
        if not math.isfinite(val):
            raise ValueError(f"Non-finite ECOS value {raw_val!r} for {path} on {period}")
        rows.append(ObservationRow(series_id=series_id, period=period, value=val, status="observed"))
    return total_count, rows


def _window_bounds(spec: dict, today: date, sample: bool) -> tuple[str, str, int]:
    freq = spec["freq"]
    if freq == "D":
        days = 9 if sample else spec.get("window_days", 365)
        start_day = today - timedelta(days=days)
        return _format_ecos_bound(start_day, "D"), _format_ecos_bound(today, "D"), 10 if sample else days + 5
    step = 3 if freq == "Q" else 1
    end_day = date(today.year, today.month - (today.month - 1) % step, 1)
    periods = 10 if sample else spec.get("window_periods", 120)
    start_day = shift_months(end_day, -(periods - 1) * step)
    return _format_ecos_bound(start_day, freq), _format_ecos_bound(end_day, freq), periods


def collect_ecos_specs(
    specs: list[dict],
    *,
    api_key: str,
    today: date | None = None,
    sample: bool = False,
    get_text: Callable[[str], str] | None = None,
) -> CollectorBatch:
    if not sample:
        validate_ecos_key(api_key)
    as_of = today or today_kst()
    fetcher = get_text or (lambda url: http_get_text(url, secrets=(api_key,)))

    metas: list[SeriesMeta] = []
    observations: list[ObservationRow] = []

    for spec in specs:
        series_id = f"ECOS:{spec['path']}"
        metas.append(
            SeriesMeta(
                series_id=series_id,
                org="ECOS",
                code=spec["path"],
                country="KOR",
                category=spec["category"],
                label_ko=spec["label_ko"],
                label_en=spec["label_en"],
                freq=spec["freq"],
                unit=spec["unit"],
                seasonal_adj=spec["seasonal_adj"],
                comparable_group=spec["comparable_group"],
                source_url=ECOS_BASE_URL,
                is_core=spec["is_core"],
            )
        )
        start_b, end_b, page_size = _window_bounds(spec, as_of, sample)
        collected: dict[str, ObservationRow] = {}
        first = 1
        total: int | None = None
        while total is None or first <= total:
            last = first + min(page_size, 1000) - 1
            url = build_ecos_url(api_key, spec["path"], spec["freq"], start_b, end_b, first, last)
            body = fetcher(url)
            count, page_rows = parse_ecos_response(
                body,
                path=spec["path"],
                freq=spec["freq"],
                expected_unit=spec["expected_unit"],
                series_id=series_id,
            )
            if total is None:
                total = count
            elif total != count:
                raise ValueError(f"ECOS total count changed mid-pagination for {spec['path']}")
            if not page_rows:
                break
            for row in page_rows:
                collected[row.period] = row
            if sample or len(page_rows) < (last - first + 1):
                break
            first = last + 1
        if sum(1 for r in collected.values() if r.value is not None) < 2:
            raise ValueError(f"Insufficient valid ECOS observations for {spec['path']}")
        observations.extend(collected[p] for p in sorted(collected))

    return CollectorBatch(series=metas, observations=observations)


def collect_ecos_core(
    *,
    api_key: str,
    today: date | None = None,
    sample: bool = False,
    get_text: Callable[[str], str] | None = None,
) -> CollectorBatch:
    core_specs = [s for s in ECOS_CORE_SPECS if s["is_core"]]
    return collect_ecos_specs(core_specs, api_key=api_key, today=today, sample=sample, get_text=get_text)


def collect_ecos_supplemental(
    *,
    api_key: str,
    today: date | None = None,
    sample: bool = False,
    get_text: Callable[[str], str] | None = None,
) -> CollectorBatch:
    extra_specs = [s for s in ECOS_CORE_SPECS if not s["is_core"]]
    return collect_ecos_specs(extra_specs, api_key=api_key, today=today, sample=sample, get_text=get_text)
