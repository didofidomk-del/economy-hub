"""Curated Tier-1 international collectors: IMF, OECD, BIS, and BOJ."""
from __future__ import annotations

import csv
from datetime import datetime
import io
import json
import math
import re
from typing import Callable
import xml.etree.ElementTree as ET

from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow, SeriesMeta
from economy_hub.registry import BOJ_CORE_SERIES, INTL_SDMX_TABLES
from economy_hub.utils import http_get_bytes

COUNTRY_ISO3 = {
    "KOR": ("KOR", "한국", "South Korea"),
    "USA": ("USA", "미국", "United States"),
    "JPN": ("JPN", "일본", "Japan"),
    "KR": ("KOR", "한국", "South Korea"),
    "US": ("USA", "미국", "United States"),
    "JP": ("JPN", "일본", "Japan"),
    "XM": ("EUR", "유로존", "Euro Area"),
    "CN": ("CHN", "중국", "China"),
    "GB": ("GBR", "영국", "United Kingdom"),
}

WEO_LABELS = {
    "NGDP_RPCH": ("실질 GDP 성장률", "Real GDP Growth", "growth", "imf_weo_gdp_a"),
    "PCPIPCH": ("연평균 소비자물가 상승률", "CPI Inflation Avg", "inflation", "imf_weo_cpi_a"),
    "LUR": ("실업률", "Unemployment Rate", "labor", "imf_weo_unemp_a"),
    "BCA_NGDPD": ("경상수지/GDP", "Current Account % GDP", "external", "imf_weo_cab_a"),
    "GGXWDG_NGDP": ("일반정부 총부채/GDP", "General Gov Gross Debt % GDP", "credit", "imf_weo_debt_a"),
}

OECD_LABELS = {
    "LI": ("경기선행지수 (CLI)", "Composite Leading Indicator", "sentiment", "oecd_cli_m"),
    "BCICP": ("기업신뢰지수 (BCI)", "Business Confidence Index", "sentiment", "oecd_bci_m"),
    "CCICP": ("소비자신뢰지수 (CCI)", "Consumer Confidence Index", "sentiment", "oecd_cci_m"),
}

BIS_SECTORS = {
    "H": ("가계·비영리", "Households"),
    "G": ("정부", "Government"),
    "C": ("전체 비금융", "Total Non-Financial"),
    "P": ("민간 비금융", "Private Non-Financial"),
    "N": ("비금융기업", "Non-Financial Corporations"),
}


def _describe_sdmx(table_key: str, code: str, url: str) -> SeriesMeta:
    spec = INTL_SDMX_TABLES[table_key]
    org = spec["org"]
    parts = code.split(".")
    sid = f"{org}:{table_key}:{code}"

    if table_key == "WEO":
        iso3, c_ko, c_en = COUNTRY_ISO3[parts[0]]
        l_ko, l_en, cat, comp = WEO_LABELS[parts[1]]
        return SeriesMeta(sid, org, f"{table_key}:{code}", iso3, cat, f"{c_ko} {l_ko} (IMF WEO)", f"{c_en} {l_en} (IMF WEO)", "A", "%", url, "NA", comp, False)

    if table_key == "CPI":
        iso3, c_ko, c_en = COUNTRY_ISO3[parts[0]]
        return SeriesMeta(sid, org, f"{table_key}:{code}", iso3, "inflation", f"{c_ko} 소비자물가 전년동월비 (IMF)", f"{c_en} CPI YoY (IMF)", "M", "% YoY", url, "NSA", "cpi_yoy_m", False)

    if table_key == "CLI":
        iso3, c_ko, c_en = COUNTRY_ISO3[parts[0]]
        l_ko, l_en, cat, comp = OECD_LABELS[parts[2]]
        return SeriesMeta(sid, org, f"{table_key}:{code}", iso3, cat, f"{c_ko} {l_ko} (OECD)", f"{c_en} {l_en} (OECD)", "M", "index", url, "SA", comp, False)

    if table_key == "POLICY":
        iso3, c_ko, c_en = COUNTRY_ISO3[parts[1]]
        return SeriesMeta(sid, org, f"{table_key}:{code}", iso3, "rates", f"{c_ko} 중앙은행 정책금리 (BIS)", f"{c_en} Central Bank Policy Rate (BIS)", "M", "%", url, "NA", "policy_rate_m", False)

    if table_key == "EER":
        iso3, c_ko, c_en = COUNTRY_ISO3[parts[3]]
        is_real = parts[1] == "R"
        kind_ko, kind_en = ("실질", "Real") if is_real else ("명목", "Nominal")
        comp = "bis_eer_real_m" if is_real else "bis_eer_nominal_m"
        return SeriesMeta(sid, org, f"{table_key}:{code}", iso3, "fx", f"{c_ko} {kind_ko} 광의 실효환율 (BIS)", f"{c_en} {kind_en} Broad EER (BIS)", "M", "index", url, "NA", comp, False)

    # DSR or TC
    iso3, c_ko, c_en = COUNTRY_ISO3[parts[1]]
    s_ko, s_en = BIS_SECTORS[parts[2]]
    if table_key == "DSR":
        return SeriesMeta(sid, org, f"{table_key}:{code}", iso3, "credit", f"{c_ko} {s_ko} 원리금상환비율 (BIS)", f"{c_en} {s_en} Debt Service Ratio (BIS)", "Q", "%", url, "NA", f"bis_dsr_{parts[2].lower()}_q", False)
    return SeriesMeta(sid, org, f"{table_key}:{code}", iso3, "credit", f"{c_ko} {s_ko} 신용/GDP (BIS)", f"{c_en} {s_en} Credit-to-GDP (BIS)", "Q", "% GDP", url, "NA", f"bis_credit_{parts[2].lower()}_q", False)


def _parse_sdmx_table(table_key: str, raw: bytes, url: str) -> tuple[dict[str, SeriesMeta], list[ObservationRow]]:
    spec = INTL_SDMX_TABLES[table_key]
    org = spec["org"]
    dims = spec["dims"]
    metas: dict[str, SeriesMeta] = {}
    obs: list[ObservationRow] = []
    seen: set[tuple[str, str]] = set()

    if org == "BIS":
        if b"<!ENTITY" in raw.upper():
            raise ValueError("Unsafe BIS XML")
        root = ET.fromstring(raw)
        rows_iter = (
            s.attrib | o.attrib
            for s in root.findall(".//{*}Series")
            for o in s.findall("{*}Obs")
        )
    else:
        csv.field_size_limit(4_000_000)
        rows_iter = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))

    for row in rows_iter:
        if not all(d in row for d in dims):
            continue
        code = ".".join(row[d] for d in dims)
        meta = metas.get(code)
        if meta is None:
            meta = _describe_sdmx(table_key, code, url)
            metas[code] = meta
        period = str(row["TIME_PERIOD"]).replace("-M", "-").replace("-Q", "Q")
        if (meta.series_id, period) in seen:
            continue
        seen.add((meta.series_id, period))

        raw_val = row.get("OBS_VALUE")
        status = "observed"
        if table_key == "WEO":
            cutoff = str(row.get("LATEST_ACTUAL_ANNUAL_DATA") or "")
            if cutoff and re.fullmatch(r"\d{4}", period) and period > cutoff:
                status = "forecast"

        if raw_val in (None, "", "NaN"):
            obs.append(ObservationRow(series_id=meta.series_id, period=period, value=None, status="missing"))
            continue
        val = float(raw_val)
        if not math.isfinite(val):
            raise ValueError(f"Non-finite SDMX value for {meta.series_id} {period}")
        obs.append(ObservationRow(series_id=meta.series_id, period=period, value=val, status=status))

    return metas, obs


def collect_sdmx_org(
    org: str,
    *,
    start_period: str | None = None,
    get_bytes: Callable[[str], bytes] | None = None,
) -> CollectorBatch:
    fetcher = get_bytes or (
        lambda u: http_get_bytes(
            u,
            headers={"Accept": "text/csv"} if org != "BIS" else None,
            timeout=60,
        )
    )
    all_metas: dict[str, SeriesMeta] = {}
    all_obs: list[ObservationRow] = []

    for table_key, spec in INTL_SDMX_TABLES.items():
        if spec["org"] != org:
            continue
        url = spec["base_url"] + spec["key"]
        if start_period:
            url += f"?startPeriod={start_period}"
        raw = fetcher(url)
        metas, obs = _parse_sdmx_table(table_key, raw, url)
        for meta in metas.values():
            all_metas[meta.series_id] = meta
        all_obs.extend(obs)

    if not all_obs:
        raise ValueError(f"No SDMX observations parsed for {org}")
    return CollectorBatch(series=list(all_metas.values()), observations=all_obs)


def collect_boj(
    *,
    start_year: int | None = None,
    get_bytes: Callable[[str], bytes] = http_get_bytes,
) -> CollectorBatch:
    """Collect curated BOJ series, safely handling explicit empty/None survey date rows."""
    metas: list[SeriesMeta] = []
    obs: list[ObservationRow] = []
    seen: set[tuple[str, str]] = set()

    for db_name, items in BOJ_CORE_SERIES.items():
        by_freq: dict[str, list[dict]] = {}
        for item in items:
            by_freq.setdefault(item["freq"], []).append(item)

        for freq, group in by_freq.items():
            codes = ",".join(item["code"] for item in group)
            url = (
                "https://www.stat-search.boj.or.jp/api/v1/getDataCode"
                f"?format=json&lang=en&db={db_name}&code={codes}"
            )
            if start_year is not None:
                url += f"&startDate={start_year}01"

            spec_by_code = {item["code"]: item for item in group}
            for item in group:
                metas.append(
                    SeriesMeta(
                        series_id=f"BOJ:{db_name}:{item['code']}",
                        org="BOJ",
                        code=f"{db_name}:{item['code']}",
                        country="JPN",
                        category=item["category"],
                        label_ko=item["label_ko"],
                        label_en=item["label_en"],
                        freq=item["freq"],
                        unit=item["unit"],
                        seasonal_adj="NSA",
                        comparable_group=item["comparable_group"],
                        source_url=url,
                        is_core=False,
                    )
                )

            payload = json.loads(get_bytes(url).decode("utf-8-sig"))
            if str(payload.get("STATUS")) != "200":
                raise ValueError(f"BOJ API error status={payload.get('STATUS')} for {db_name}")

            for entry in payload.get("RESULTSET") or []:
                code = entry["SERIES_CODE"]
                if code not in spec_by_code:
                    continue
                spec = spec_by_code[code]
                sid = f"BOJ:{db_name}:{code}"
                values = entry.get("VALUES") or {}
                dates = values.get("SURVEY_DATES") or []
                nums = values.get("VALUES") or []
                for raw_d, raw_v in zip(dates, nums, strict=True):
                    # Fix for the legacy BOJ bug: empty series return SURVEY_DATES=[None], VALUES=[None].
                    if raw_d is None and raw_v is None:
                        continue
                    if raw_d is None:
                        raise ValueError(f"BOJ row has value without survey date for {sid}")
                    d_str = str(raw_d)
                    if freq == "M":
                        period = datetime.strptime(d_str, "%Y%m").strftime("%Y-%m")
                    else:
                        period = datetime.strptime(d_str, "%Y%m%d").strftime("%Y-%m-%d")
                    if (sid, period) in seen:
                        continue
                    seen.add((sid, period))
                    if raw_v is None:
                        obs.append(ObservationRow(series_id=sid, period=period, value=None, status="missing"))
                    else:
                        val = float(raw_v)
                        if not math.isfinite(val):
                            raise ValueError(f"Non-finite BOJ value for {sid} {period}")
                        obs.append(ObservationRow(series_id=sid, period=period, value=val, status="observed"))

    if not any(o.value is not None for o in obs):
        raise ValueError("No valid BOJ observations parsed")
    return CollectorBatch(series=metas, observations=obs)
