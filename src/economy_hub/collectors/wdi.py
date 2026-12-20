"""World Bank WDI collector for 10 major economies x 9 macro indicators."""
from __future__ import annotations

from datetime import date
import json
import math
from typing import Callable

from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow, SeriesMeta
from economy_hub.registry import WDI_COUNTRIES, WDI_INDICATORS
from economy_hub.utils import http_get_bytes, today_kst


def collect_wdi(
    *,
    today: date | None = None,
    years: int = 10,
    get_bytes: Callable[[str], bytes] = http_get_bytes,
) -> CollectorBatch:
    as_of = today or today_kst()
    start_year = as_of.year - years
    end_year = as_of.year - 1
    country_param = ";".join(WDI_COUNTRIES)

    metas: dict[str, SeriesMeta] = {}
    obs: list[ObservationRow] = []
    seen: set[tuple[str, str]] = set()

    for code, (ko_name, en_name, unit, category, comp_group) in WDI_INDICATORS.items():
        url = (
            f"https://api.worldbank.org/v2/country/{country_param}/indicator/{code}"
            f"?format=json&date={start_year}:{end_year}&per_page=500"
        )
        payload = json.loads(get_bytes(url).decode("utf-8-sig"))
        if not isinstance(payload, list) or len(payload) < 2:
            raise ValueError(f"Unexpected World Bank payload for {code}")
        meta_info, data_rows = payload[0], payload[1]
        if int(meta_info["pages"]) != 1:
            raise ValueError(f"Unexpected multi-page World Bank response for {code}")

        for country, (c_ko, c_en) in WDI_COUNTRIES.items():
            sid = f"WDI:{country}.{code}"
            metas[sid] = SeriesMeta(
                series_id=sid,
                org="WDI",
                code=f"{country}.{code}",
                country=country,
                category=category,
                label_ko=f"{c_ko} {ko_name} (WDI)",
                label_en=f"{c_en} {en_name} (WDI)",
                freq="A",
                unit=unit,
                seasonal_adj="NA",
                comparable_group=comp_group,
                source_url=url,
                is_core=False,
            )

        for row in data_rows or []:
            country = row.get("countryiso3code")
            if country not in WDI_COUNTRIES or row.get("indicator", {}).get("id") != code:
                continue
            period = str(row["date"])
            sid = f"WDI:{country}.{code}"
            if (sid, period) in seen:
                continue
            seen.add((sid, period))
            raw_val = row.get("value")
            if raw_val is None:
                obs.append(ObservationRow(series_id=sid, period=period, value=None, status="missing"))
            else:
                val = float(raw_val)
                if not math.isfinite(val):
                    raise ValueError(f"Non-finite WDI value for {sid} {period}")
                obs.append(ObservationRow(series_id=sid, period=period, value=val, status="observed"))

    if not any(o.value is not None for o in obs):
        raise ValueError("No valid World Bank observations parsed")
    return CollectorBatch(series=list(metas.values()), observations=obs)
