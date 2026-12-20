"""Official monthly CPI/PPI YoY collectors for Taiwan (DGBAS ODS) and China (NBS JSON API)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import io
import json
import math
import re
from typing import Callable
import xml.etree.ElementTree as ET
import zipfile

from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow, SeriesMeta
from economy_hub.registry import ASIA_PRICE_SPECS
from economy_hub.utils import http_get_bytes, http_post_json, today_kst

DGBAS_BASE = "https://ws.dgbas.gov.tw/001/Upload/463/relfile/10315/2729/"
NBS_BASE = "https://data.stats.gov.cn/dg/website/"
NBS_ROOT = "fc982599aa684be7969d7b90b1bd0e84"
NBS_TABLES = [
    ("CN_CPI", "5c7452825c7c4dcba391db5ca7f335c5", "53180dfb9c14411ba4b762307c85920c", "202601", None),
    ("CN_CPI", "809d2522b0fe4be89142650341b19083", "4ae9047687934a6390984c21d6ddab96", "202101", "202512"),
    ("CN_PPI", "60e8b361f11c4a878c652a6487a25561", "150633e52b9a470a9a9fd1b296dd6c5b", "202101", None),
]


def _make_meta(code: str, url: str) -> SeriesMeta:
    org, country, ko, en, comp_group = ASIA_PRICE_SPECS[code]
    return SeriesMeta(
        series_id=f"{org}:{code}",
        org=org,
        code=code,
        country=country,
        category="inflation",
        label_ko=ko,
        label_en=en,
        freq="M",
        unit="% YoY",
        seasonal_adj="NSA",
        comparable_group=comp_group,
        source_url=url,
        is_core=False,
    )


def parse_dgbas_ods(raw_ods: bytes, code: str) -> list[ObservationRow]:
    expected_name = {"TW_CPI": "消費者物價指數", "TW_PPI": "生產者物價指數"}[code]
    with zipfile.ZipFile(io.BytesIO(raw_ods)) as zf:
        info = zf.getinfo("content.xml")
        if info.file_size > 12_000_000:
            raise ValueError("Unexpected DGBAS ODS content.xml size")
        xml_bytes = zf.read(info)
    if b"<!ENTITY" in xml_bytes.upper():
        raise ValueError("Unsafe XML in DGBAS ODS")
    root = ET.fromstring(xml_bytes)
    sheets = [
        t
        for t in root.findall(".//{*}table")
        if t.get("{urn:oasis:names:tc:opendocument:xmlns:table:1.0}name") == "年增率"
    ]
    if len(sheets) != 1:
        raise ValueError(f"Expected single 年增率 sheet in DGBAS ODS for {code}")
    sheet = sheets[0]
    if expected_name + "年增率" not in "".join(sheet.itertext()):
        raise ValueError(f"Unexpected DGBAS sheet title for {code}")

    sid = f"DGBAS:{code}"
    header_found = False
    rows: list[ObservationRow] = []
    seen: set[str] = set()
    for tr in sheet.findall(".//{*}table-row"):
        cells = ["".join(c.itertext()).strip() for c in tr[:13]]
        if not cells:
            continue
        if cells[0] == "民國年":
            header_found = cells[1:] == [f"{m}月" for m in range(1, 13)]
            continue
        if header_found and cells[0].isdigit():
            year = int(cells[0]) + 1911
            for month, raw_val in enumerate(cells[1:], 1):
                if not raw_val:
                    continue
                if not re.fullmatch(r"-?\d+(?:\.\d+)?", raw_val):
                    raise ValueError(f"Invalid DGBAS value {raw_val!r} for {code} {year}-{month:02d}")
                period = f"{year:04d}-{month:02d}"
                if period not in seen:
                    seen.add(period)
                    rows.append(ObservationRow(series_id=sid, period=period, value=float(raw_val)))
    if not rows:
        raise ValueError(f"No observations parsed from DGBAS ODS for {code}")
    return rows


def collect_taiwan_prices(*, get_bytes: Callable[[str], bytes] = http_get_bytes) -> CollectorBatch:
    metas: list[SeriesMeta] = []
    obs: list[ObservationRow] = []
    for code in ("TW_CPI", "TW_PPI"):
        url = DGBAS_BASE + code[3:].lower() + "spl.ods"
        metas.append(_make_meta(code, url))
        obs.extend(parse_dgbas_ods(get_bytes(url), code))
    return CollectorBatch(series=metas, observations=obs)


def collect_china_prices(
    *,
    today: date | None = None,
    post_json: Callable[[str, bytes], bytes] = http_post_json,
) -> CollectorBatch:
    as_of = today or today_kst()
    end_ym = as_of.strftime("%Y%m")
    endpoint = NBS_BASE + "publicrelease/web/external/stream/esData"
    source_url = NBS_BASE + "page.html#/pc/national/monthData"

    metas = [_make_meta("CN_CPI", source_url), _make_meta("CN_PPI", source_url)]
    obs_map: dict[tuple[str, str], ObservationRow] = {}
    label_map = {"CN_CPI": "居民消费价格指数", "CN_PPI": "工业生产者出厂价格指数"}

    for code, cid, indicator, start_ym, stop_ym in NBS_TABLES:
        if start_ym > end_ym:
            continue
        stop = min(stop_ym or end_ym, end_ym)
        payload = json.dumps(
            {
                "cid": cid,
                "indicatorIds": [indicator],
                "daCatalogId": "",
                "das": [{"text": "全国", "value": "000000000000"}],
                "showType": "1",
                "dts": [f"{start_ym}MM-{stop}MM"],
                "rootId": NBS_ROOT,
            }
        ).encode("utf-8")
        result = json.loads(post_json(endpoint, payload).decode("utf-8-sig"))
        if not result.get("success"):
            raise ValueError(f"NBS API returned success=False for {code}")
        sid = f"NBS:{code}"
        for item in result.get("data", []):
            month = str(item["code"])[:6]
            values = item.get("values") or []
            if len(values) != 1:
                continue
            r = values[0]
            if r.get("i_showname", "").strip() != label_map[code] + " (上年同月=100)":
                raise ValueError(f"Unexpected NBS indicator label for {code}: {r.get('i_showname')!r}")
            raw_v = r.get("value")
            if raw_v in ("", None):
                continue
            val = float(Decimal(str(raw_v)) - Decimal("100"))
            if not math.isfinite(val):
                raise ValueError(f"Non-finite NBS value for {code} {month}")
            period = f"{month[:4]}-{month[4:6]}"
            obs_map[(sid, period)] = ObservationRow(series_id=sid, period=period, value=val)

    if not obs_map:
        raise ValueError("No China NBS observations parsed")
    return CollectorBatch(series=metas, observations=[obs_map[k] for k in sorted(obs_map)])
