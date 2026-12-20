"""Tier-2 on-demand official API fetcher with isolated local cache (cache.sqlite3)."""
from __future__ import annotations

from contextlib import closing
import csv
from datetime import datetime
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable
import xml.etree.ElementTree as ET

from economy_hub.collectors.ecos import build_ecos_url, parse_ecos_response
from economy_hub.collectors.fred import FRED_API_URL, parse_fred_csv, parse_fred_json
from economy_hub.db import ObservationRow, SeriesMeta, connect, init_db, save_observations, upsert_series
from economy_hub.registry import ECOS_BASE_URL, FRED_BASE_URL
from economy_hub.utils import http_get_bytes, http_get_text, now_utc_iso, today_kst, validate_ecos_key
from urllib.parse import quote


def _fetch_fred_on_demand(
    code: str,
    *,
    freq: str = "D",
    get_text: Callable[[str], str] | None = None,
) -> tuple[SeriesMeta, list[ObservationRow]]:
    clean = code.strip().upper()
    if not re.fullmatch(r"[A-Z0-9_]+", clean):
        raise ValueError(f"Invalid FRED series code: {code!r}")
    api_key = os.getenv("FRED_API_KEY", "").strip()
    fetcher = get_text or (lambda u: http_get_text(u, secrets=(api_key,) if api_key else ()))
    if api_key and get_text is None:
        api_url = f"{FRED_API_URL}?series_id={clean}&api_key={quote(api_key, safe='')}&file_type=json"
        obs = parse_fred_json(fetcher(api_url), clean, freq=freq, signed=True, today=today_kst())
    else:
        url = FRED_BASE_URL + clean
        obs = parse_fred_csv(fetcher(url), clean, freq=freq, signed=True, today=today_kst())
    meta = SeriesMeta(
        series_id=f"FRED:{clean}",
        org="FRED",
        code=clean,
        country="USA",
        category="on_demand",
        label_ko=f"FRED {clean}",
        label_en=f"FRED {clean}",
        freq=freq,
        unit="native",
        source_url=FRED_BASE_URL + clean,
        seasonal_adj="NA",
        comparable_group=None,
        is_core=False,
    )
    return meta, obs


def _fetch_ecos_on_demand(
    path: str,
    *,
    freq: str = "M",
    start_period: str | None = None,
    end_period: str | None = None,
    api_key: str | None = None,
    get_text: Callable[[str], str] | None = None,
) -> tuple[SeriesMeta, list[ObservationRow]]:
    key = validate_ecos_key(api_key or os.getenv("ECOS_API_KEY"))
    fetcher = get_text or (lambda u: http_get_text(u, secrets=(key,)))
    as_of = today_kst()
    default_start = {"D": "20000101", "M": "199001", "Q": "1990Q1", "A": "1980"}[freq]
    default_end = {
        "D": as_of.strftime("%Y%m%d"),
        "M": as_of.strftime("%Y%m"),
        "Q": f"{as_of.year}Q{(as_of.month - 1) // 3 + 1}",
        "A": str(as_of.year),
    }[freq]
    s_bound = (start_period or default_start).replace("-", "")
    e_bound = (end_period or default_end).replace("-", "")
    sid = f"ECOS:{path}"
    url = build_ecos_url(key, path, freq, s_bound, e_bound, 1, 1000)
    _, obs = parse_ecos_response(fetcher(url), path=path, freq=freq, expected_unit="", series_id=sid)
    if not obs:
        raise ValueError(f"No ECOS observations returned for {path}")
    meta = SeriesMeta(
        series_id=sid,
        org="ECOS",
        code=path,
        country="KOR",
        category="on_demand",
        label_ko=f"ECOS {path}",
        label_en=f"ECOS {path}",
        freq=freq,
        unit="native",
        source_url=ECOS_BASE_URL,
        seasonal_adj="NA",
        comparable_group=None,
        is_core=False,
    )
    return meta, obs


def _fetch_boj_on_demand(
    code_spec: str,
    *,
    start_period: str | None = None,
    get_bytes: Callable[[str], bytes] = http_get_bytes,
) -> tuple[SeriesMeta, list[ObservationRow]]:
    if ":" not in code_spec:
        raise ValueError("BOJ code must be in '<DB>:<SERIES_CODE>' format (e.g., FM01:STRDCLUCON)")
    db_name, s_code = code_spec.split(":", 1)
    url = (
        "https://www.stat-search.boj.or.jp/api/v1/getDataCode"
        f"?format=json&lang=en&db={db_name}&code={s_code}"
    )
    if start_period:
        url += f"&startDate={start_period.replace('-', '')[:6]}"
    payload = json.loads(get_bytes(url).decode("utf-8-sig"))
    if str(payload.get("STATUS")) != "200" or not payload.get("RESULTSET"):
        raise ValueError(f"BOJ API returned status={payload.get('STATUS')} for {code_spec}")
    entry = payload["RESULTSET"][0]
    raw_freq = str(entry.get("FREQUENCY") or "MONTHLY").upper()
    freq_char = "D" if "DAILY" in raw_freq else ("W" if "WEEKLY" in raw_freq else ("Q" if "QUARTERLY" in raw_freq else ("A" if "ANNUAL" in raw_freq else "M")))
    unit = str(entry.get("UNIT") or "native")
    name = str(entry.get("NAME_OF_TIME_SERIES") or code_spec)
    sid = f"BOJ:{db_name}:{s_code}"

    obs: list[ObservationRow] = []
    values = entry.get("VALUES") or {}
    for raw_d, raw_v in zip(values.get("SURVEY_DATES") or [], values.get("VALUES") or [], strict=True):
        if raw_d is None and raw_v is None:
            continue
        if raw_d is None:
            raise ValueError(f"BOJ row missing date for {sid}")
        ds = str(raw_d)
        if len(ds) == 8:
            period = datetime.strptime(ds, "%Y%m%d").strftime("%Y-%m-%d")
        elif len(ds) == 6:
            period = f"{ds[:4]}-{ds[4:6]}" if freq_char == "M" else f"{ds[:4]}Q{int(ds[4:6])}"
        else:
            period = ds
        if raw_v is None:
            obs.append(ObservationRow(series_id=sid, period=period, value=None, status="missing"))
        else:
            val = float(raw_v)
            if not math.isfinite(val):
                continue
            obs.append(ObservationRow(series_id=sid, period=period, value=val, status="observed"))
    if not obs:
        raise ValueError(f"BOJ returned empty series for {code_spec}")
    meta = SeriesMeta(
        series_id=sid,
        org="BOJ",
        code=code_spec,
        country="JPN",
        category="on_demand",
        label_ko=f"BOJ {name}",
        label_en=name,
        freq=freq_char,
        unit=unit,
        source_url=url,
        seasonal_adj="NA",
        comparable_group=None,
        is_core=False,
    )
    return meta, obs


def _fetch_sdmx_on_demand(
    provider: str,
    flow_and_key: str,
    *,
    start_period: str | None = None,
    get_bytes: Callable[[str], bytes] | None = None,
) -> tuple[SeriesMeta, list[ObservationRow]]:
    """Fetch a single SDMX series query from IMF, OECD, or BIS.

    flow_and_key format: '<FLOW>/<KEY>' e.g. 'BIS,WS_CBPOL,1.0/M.KR' or 'IMF.RES,WEO,9.0.0/KOR.NGDP_RPCH.A'
    """
    if "/" not in flow_and_key:
        raise ValueError("SDMX code must be '<FLOW>/<KEY>' (e.g., 'BIS,WS_CBPOL,1.0/M.KR')")
    flow, key = flow_and_key.split("/", 1)
    roots = {
        "IMF": "https://api.imf.org/external/sdmx/2.1/data/",
        "OECD": "https://sdmx.oecd.org/public/rest/data/",
        "BIS": "https://stats.bis.org/api/v1/data/",
    }
    url = f"{roots[provider]}{flow}/{key}"
    if start_period:
        url += f"?startPeriod={start_period}"
    fetcher = get_bytes or (
        lambda u: http_get_bytes(u, headers={"Accept": "text/csv"} if provider != "BIS" else None, timeout=60)
    )
    raw = fetcher(url)
    sid = f"{provider}:{flow}:{key}"
    obs_map: dict[str, ObservationRow] = {}

    if provider == "BIS":
        if b"<!ENTITY" in raw.upper():
            raise ValueError("Unsafe BIS XML")
        root = ET.fromstring(raw)
        for s in root.findall(".//{*}Series"):
            for o in s.findall("{*}Obs"):
                p = str(o.attrib["TIME_PERIOD"]).replace("-M", "-").replace("-Q", "Q")
                v = o.attrib.get("OBS_VALUE")
                obs_map[p] = ObservationRow(sid, p, None if v in (None, "") else float(v), "missing" if v in (None, "") else "observed")
    else:
        csv.field_size_limit(4_000_000)
        for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
            p = str(row["TIME_PERIOD"]).replace("-M", "-").replace("-Q", "Q")
            v = row.get("OBS_VALUE")
            obs_map[p] = ObservationRow(sid, p, None if v in (None, "", "NaN") else float(v), "missing" if v in (None, "", "NaN") else "observed")

    if not obs_map:
        raise ValueError(f"No SDMX observations returned for {provider} {flow_and_key}")
    sample_p = next(iter(obs_map))
    freq = "D" if len(sample_p) == 10 else ("M" if "-" in sample_p else ("Q" if "Q" in sample_p else "A"))
    meta = SeriesMeta(
        series_id=sid,
        org=provider,
        code=flow_and_key,
        country="INTL",
        category="on_demand",
        label_ko=f"{provider} {flow_and_key}",
        label_en=f"{provider} {flow_and_key}",
        freq=freq,
        unit="native",
        source_url=url,
        seasonal_adj="NA",
        comparable_group=None,
        is_core=False,
    )
    return meta, [obs_map[p] for p in sorted(obs_map)]


def fetch_and_cache(
    cache_db: Path,
    provider: str,
    code: str,
    *,
    freq: str = "M",
    start_period: str | None = None,
    end_period: str | None = None,
    refresh: bool = False,
    get_text: Callable[[str], str] | None = None,
    get_bytes: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """Return official series from cache.sqlite3 or fetch once from official API and cache it."""
    prov = provider.strip().upper()
    if prov not in ("FRED", "ECOS", "BOJ", "IMF", "OECD", "BIS"):
        raise ValueError(f"Unsupported provider {provider!r}. Choose from FRED, ECOS, BOJ, IMF, OECD, BIS.")

    init_db(cache_db)
    # Build deterministic series_id to check cache first
    if prov == "BOJ" and ":" in code:
        db_n, sc = code.split(":", 1)
        target_sid = f"BOJ:{db_n}:{sc}"
    elif prov in ("IMF", "OECD", "BIS") and "/" in code:
        fl, ky = code.split("/", 1)
        target_sid = f"{prov}:{fl}:{ky}"
    else:
        target_sid = f"{prov}:{code.strip().upper() if prov == 'FRED' else code.strip()}"

    if not refresh:
        with closing(connect(cache_db, readonly=True)) as conn:
            meta_row = conn.execute("SELECT * FROM series WHERE series_id = ?", (target_sid,)).fetchone()
            if meta_row is not None:
                obs_rows = conn.execute(
                    "SELECT period, value, status, revision FROM latest_observations WHERE series_id = ? ORDER BY period",
                    (target_sid,),
                ).fetchall()
                if obs_rows:
                    return {
                        "source": "cache",
                        "series": dict(meta_row),
                        "count": len(obs_rows),
                        "observations": [dict(r) for r in obs_rows],
                    }

    if prov == "FRED":
        meta, obs = _fetch_fred_on_demand(code, freq=freq, get_text=get_text or http_get_text)
    elif prov == "ECOS":
        meta, obs = _fetch_ecos_on_demand(code, freq=freq, start_period=start_period, end_period=end_period, get_text=get_text)
    elif prov == "BOJ":
        meta, obs = _fetch_boj_on_demand(code, start_period=start_period, get_bytes=get_bytes or http_get_bytes)
    else:
        meta, obs = _fetch_sdmx_on_demand(prov, code, start_period=start_period, get_bytes=get_bytes)

    stamp = now_utc_iso()
    with closing(connect(cache_db)) as conn, conn:
        upsert_series(conn, [meta], stamp=stamp)
        inserted, revised = save_observations(conn, obs, stamp=stamp)
        obs_rows = conn.execute(
            "SELECT period, value, status, revision FROM latest_observations WHERE series_id = ? ORDER BY period",
            (meta.series_id,),
        ).fetchall()

    return {
        "source": "official_api",
        "inserted": inserted,
        "revised": revised,
        "series": meta.__dict__,
        "count": len(obs_rows),
        "observations": [dict(r) for r in obs_rows],
    }
