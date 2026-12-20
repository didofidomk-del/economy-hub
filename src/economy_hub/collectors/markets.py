"""Market collectors: ECB FX reference rates, US Treasury yield curve, Taiwan TAIEX."""
from __future__ import annotations

from datetime import date
import json
import math
import re
from typing import Callable
import xml.etree.ElementTree as ET

from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow, SeriesMeta
from economy_hub.registry import ECB_CURRENCIES, ECB_URL, TWSE_INDEX_URL, UST_TENORS, UST_URL
from economy_hub.utils import http_get_bytes, today_kst


def _safe_xml(raw: bytes) -> ET.Element:
    if b"<!ENTITY" in raw.upper():
        raise ValueError("Rejected XML containing entity declarations")
    return ET.fromstring(raw)


def collect_ecb(*, get_bytes: Callable[[str], bytes] = http_get_bytes) -> CollectorBatch:
    root = _safe_xml(get_bytes(ECB_URL))
    metas = [
        SeriesMeta(
            series_id=f"ECB:{ccy}",
            org="ECB",
            code=ccy,
            country="EUR",
            category="fx",
            label_ko=f"유로 대비 {ccy} 환율 (ECB)",
            label_en=f"EUR/{ccy} Reference Rate (ECB)",
            freq="D",
            unit=f"{ccy}/EUR",
            seasonal_adj="NSA",
            comparable_group="fx_eur_d",
            source_url=ECB_URL,
            is_core=False,
        )
        for ccy in ECB_CURRENCIES
    ]
    seen: set[tuple[str, str]] = set()
    obs: list[ObservationRow] = []
    for node in root.iter():
        day = node.attrib.get("time")
        if not day:
            continue
        date.fromisoformat(day)
        for child in node:
            ccy = child.attrib.get("currency")
            if ccy not in ECB_CURRENCIES:
                continue
            rate = float(child.attrib["rate"])
            if not math.isfinite(rate) or rate <= 0:
                raise ValueError(f"Invalid ECB rate for {ccy} on {day}")
            sid = f"ECB:{ccy}"
            if (sid, day) not in seen:
                seen.add((sid, day))
                obs.append(ObservationRow(series_id=sid, period=day, value=rate))
    if not obs:
        raise ValueError("No ECB observations parsed")
    return CollectorBatch(series=metas, observations=obs)


def collect_ust(
    *,
    today: date | None = None,
    get_bytes: Callable[[str], bytes] = http_get_bytes,
) -> CollectorBatch:
    as_of = today or today_kst()
    url = f"{UST_URL}{as_of.year}"
    root = _safe_xml(get_bytes(url))
    metas = [
        SeriesMeta(
            series_id=f"UST:{tenor}",
            org="UST",
            code=tenor,
            country="USA",
            category="rates",
            label_ko=f"미국 국채 {ko_name} 수익률 (재무부)",
            label_en=f"US Treasury {tenor} Par Yield",
            freq="D",
            unit="%",
            seasonal_adj="NSA",
            comparable_group=f"ust_{tenor.lower()}_d",
            source_url=url,
            is_core=False,
        )
        for tenor, ko_name in UST_TENORS
    ]
    seen: set[tuple[str, str]] = set()
    obs: list[ObservationRow] = []
    for prop in root.findall(".//{*}properties"):
        fields = {e.tag.split("}")[-1]: (e.text or "").strip() for e in prop}
        raw_date = fields.get("NEW_DATE", "")[:10]
        if not raw_date:
            continue
        date.fromisoformat(raw_date)
        for tenor, _ in UST_TENORS:
            raw_val = fields.get("BC_" + tenor, "")
            if not raw_val:
                continue
            val = float(raw_val)
            if not math.isfinite(val):
                raise ValueError(f"Non-finite UST yield for {tenor} on {raw_date}")
            sid = f"UST:{tenor}"
            if (sid, raw_date) not in seen:
                seen.add((sid, raw_date))
                obs.append(ObservationRow(series_id=sid, period=raw_date, value=val))
    if not obs:
        raise ValueError(f"No US Treasury observations parsed for {as_of.year}")
    return CollectorBatch(series=metas, observations=obs)


def _roc_to_iso(raw: str) -> str:
    s = raw.strip()
    if not re.fullmatch(r"\d{7}", s):
        raise ValueError(f"Unexpected ROC date format: {raw!r}")
    year = int(s[:3]) + 1911
    return date.fromisoformat(f"{year:04d}-{s[3:5]}-{s[5:7]}").isoformat()


def collect_twse(*, get_bytes: Callable[[str], bytes] = http_get_bytes) -> CollectorBatch:
    rows = json.loads(get_bytes(TWSE_INDEX_URL).decode("utf-8-sig"))
    meta = SeriesMeta(
        series_id="TWSE:TAIEX",
        org="TWSE",
        code="TAIEX",
        country="TWN",
        category="markets",
        label_ko="대만 가권지수 (TAIEX)",
        label_en="Taiwan TAIEX Closing Index",
        freq="D",
        unit="points",
        seasonal_adj="NSA",
        comparable_group="equity_index_d",
        source_url=TWSE_INDEX_URL,
        is_core=False,
    )
    seen: set[str] = set()
    obs: list[ObservationRow] = []
    for item in rows:
        day = _roc_to_iso(item["Date"])
        val = float(str(item["ClosingIndex"]).replace(",", ""))
        if not math.isfinite(val) or val <= 0:
            raise ValueError(f"Invalid TAIEX close {val} on {day}")
        if day not in seen:
            seen.add(day)
            obs.append(ObservationRow(series_id=meta.series_id, period=day, value=val))
    if not obs:
        raise ValueError("No TWSE TAIEX observations parsed")
    return CollectorBatch(series=[meta], observations=obs)
