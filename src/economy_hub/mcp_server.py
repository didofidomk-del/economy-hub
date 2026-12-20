"""Lightweight stdio MCP server (JSON-RPC 2.0, stdlib only) for Economy Hub."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

from economy_hub.briefing import compute_long_term_stats
from economy_hub.catalog import search_catalog as _search_catalog
from economy_hub.db import connect
from economy_hub.on_demand import fetch_and_cache

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_indicators",
        "description": "Tier-1 핵심 정선 경제 DB(economy.sqlite3)에서 한국어·영어 키워드, 국가(KOR/USA/JPN/CHN 등), 카테고리, 기관으로 검증된 지표를 검색합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "검색어 (예: '환율', 'CPI', '금리', 'GDP', '부채')"},
                "country": {"type": "string", "description": "선택 ISO3 국가 코드 (예: KOR, USA, JPN, CHN, EUR)"},
                "org": {"type": "string", "description": "선택 기관 코드 (ECOS, FRED, ECB, UST, WDI, NBS, DGBAS, IMF, OECD, BIS, BOJ)"},
                "category": {"type": "string", "description": "선택 카테고리 (fx, rates, inflation, growth, labor, external, credit, money, sentiment)"},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "get_series",
        "description": "1계층 핵심 DB(또는 2계층 로컬 캐시)에서 지정 지표의 시계열 관측값, 최근 변동, 직전 5년·10년 장기 통계를 반환합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "series_id": {"type": "string", "description": "지표 ID (예: ECOS:731Y001/0000001, FRED:DGS10)"},
                "start_period": {"type": "string", "description": "시작 기간 (예: 2020-01-01, 2020-01, 2020Q1, 2015)"},
                "end_period": {"type": "string", "description": "종료 기간"},
                "limit": {"type": "integer", "default": 500, "description": "최대 반환 행 수 (최근 기준)"},
            },
            "required": ["series_id"],
        },
    },
    {
        "name": "compare_countries",
        "description": "동일 비교 기준(comparable_group)을 공유하는 국가별 지표를 기간별로 나란히 비교합니다. 단위·조정방식 메타데이터를 함께 반환해 비교 오류를 방지합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "comparable_group": {
                    "type": "string",
                    "description": "비교 그룹 ID (예: cpi_yoy_m, policy_rate_m, wdi_gdp_growth_a, imf_weo_gdp_a, oecd_cli_m, bis_eer_real_m). 빈 값이면 사용 가능한 그룹 목록을 반환합니다.",
                },
                "countries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "선택 ISO3 국가 목록 (예: ['KOR', 'USA', 'JPN'])",
                },
                "start_period": {"type": "string"},
                "end_period": {"type": "string"},
                "limit": {"type": "integer", "default": 60},
            },
        },
    },
    {
        "name": "get_latest_briefing",
        "description": "클라우드가 생성해 백업한 최신 정형 경제 브리핑(Markdown 및 구조화 요약 JSON, 미갱신 소스 현황)을 반환합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_markdown": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "search_catalog",
        "description": "Tier-2 경량 카탈로그(catalog.sqlite3 FTS5)에서 IMF·OECD·BIS·BOJ·ECOS의 수만 개 공식 통계표·계열 코드를 검색합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "검색어 (예: 'call rate', 'exchange', '가계신용', 'credit gap')"},
                "portal": {"type": "string", "description": "선택 포털 필터 (ECOS, IMF, OECD, BIS, BOJ)"},
                "freq": {"type": "string", "description": "선택 주기 필터 (D, M, Q, A, DAILY, MONTHLY 등)"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "fetch_official_series",
        "description": "1계층에 없는 희귀 지표를 공식 기관 API(FRED, ECOS, BOJ, IMF, OECD, BIS)에서 1회 직접 조회해 반환하고 로컬 cache.sqlite3에 자동 캐싱합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["FRED", "ECOS", "BOJ", "IMF", "OECD", "BIS"]},
                "code": {
                    "type": "string",
                    "description": "기관별 공식 코드 (FRED: 'DFF', ECOS: '817Y002/010200001', BOJ: 'FM01:STRDCLUCON', SDMX: 'BIS,WS_CBPOL,1.0/M.KR')",
                },
                "freq": {"type": "string", "default": "M", "description": "FRED/ECOS 주기 (D, M, Q, A)"},
                "start_period": {"type": "string"},
                "end_period": {"type": "string"},
                "refresh": {"type": "boolean", "default": False, "description": "true이면 캐시를 무시하고 공식 API를 재호출"},
            },
            "required": ["provider", "code"],
        },
    },
]


class EconomyHubService:
    def __init__(self, hub_root: Path | None = None) -> None:
        self.hub_root = (hub_root or Path(os.getenv("ECONOMY_HUB_ROOT", PROJECT_ROOT))).resolve()
        self.db_path = self.hub_root / "data" / "economy.sqlite3"
        self.catalog_path = self.hub_root / "data" / "catalog.sqlite3"
        self.cache_path = self.hub_root / "data" / "cache.sqlite3"
        self.reports_dir = self.hub_root / "reports"

    def _open_core(self) -> sqlite3.Connection:
        if not self.db_path.is_file():
            raise FileNotFoundError(f"Core DB not found at {self.db_path}. Run pipeline or sync_pc first.")
        return connect(self.db_path, readonly=True)

    def search_indicators(self, args: dict[str, Any]) -> dict[str, Any]:
        query = (args.get("query") or "").strip()
        country = (args.get("country") or "").strip().upper()
        org = (args.get("org") or "").strip().upper()
        category = (args.get("category") or "").strip().lower()
        limit = max(1, min(int(args.get("limit") or 25), 100))

        where = ["1=1"]
        params: list[Any] = []
        if query:
            for token in query.split():
                pat = f"%{token}%"
                where.append(
                    "(series_id LIKE ? OR code LIKE ? OR label_ko LIKE ? OR label_en LIKE ? OR comparable_group LIKE ?)"
                )
                params.extend([pat, pat, pat, pat, pat])
        if country:
            where.append("country = ?")
            params.append(country)
        if org:
            where.append("org = ?")
            params.append(org)
        if category:
            where.append("category = ?")
            params.append(category)
        params.append(limit)

        with closing(self._open_core()) as conn:
            rows = conn.execute(
                f"""
                SELECT s.series_id, s.org, s.country, s.category, s.label_ko, s.label_en,
                       s.freq, s.unit, s.seasonal_adj, s.comparable_group, s.is_core,
                       MIN(o.period) AS first_period, MAX(o.period) AS last_period, COUNT(o.period) AS obs_count
                FROM series s
                LEFT JOIN latest_observations o ON o.series_id = s.series_id AND o.status = 'observed'
                WHERE {' AND '.join(where)}
                GROUP BY s.series_id
                ORDER BY s.is_core DESC, s.org, s.series_id
                LIMIT ?
                """,
                params,
            ).fetchall()
        return {"count": len(rows), "indicators": [dict(r) for r in rows]}

    def get_series(self, args: dict[str, Any]) -> dict[str, Any]:
        sid = str(args["series_id"]).strip()
        start_p = args.get("start_period")
        end_p = args.get("end_period")
        limit = max(1, min(int(args.get("limit") or 500), 5000))

        db_candidates = [(self.db_path, "tier1_core"), (self.cache_path, "tier2_cache")]
        for path, tier in db_candidates:
            if not path.is_file():
                continue
            with closing(connect(path, readonly=True)) as conn:
                meta = conn.execute("SELECT * FROM series WHERE series_id = ?", (sid,)).fetchone()
                if meta is None:
                    continue
                all_obs = conn.execute(
                    "SELECT period, value, status, revision FROM latest_observations WHERE series_id = ? ORDER BY period",
                    (sid,),
                ).fetchall()
                obs_dicts = [dict(r) for r in all_obs]
                observed_map = {r["period"]: float(r["value"]) for r in obs_dicts if r["status"] == "observed" and r["value"] is not None}

                long_term: dict[str, Any] = {}
                if observed_map and meta["freq"] == "D":
                    last_p = max(observed_map)
                    long_term["prior_5y"] = compute_long_term_stats(observed_map, last_p, 5)
                    long_term["prior_10y"] = compute_long_term_stats(observed_map, last_p, 10)

                filtered = [
                    r for r in obs_dicts
                    if (not start_p or r["period"] >= start_p) and (not end_p or r["period"] <= end_p)
                ]
                if len(filtered) > limit:
                    filtered = filtered[-limit:]
                return {
                    "tier": tier,
                    "series": dict(meta),
                    "total_observations": len(obs_dicts),
                    "returned_count": len(filtered),
                    "long_term": long_term or None,
                    "observations": filtered,
                }
        raise ValueError(f"Series not found in Tier-1 DB or Tier-2 cache: {sid}")

    def compare_countries(self, args: dict[str, Any]) -> dict[str, Any]:
        group = (args.get("comparable_group") or "").strip()
        countries = [c.strip().upper() for c in (args.get("countries") or []) if c.strip()]
        start_p = args.get("start_period")
        end_p = args.get("end_period")
        limit = max(1, min(int(args.get("limit") or 60), 500))

        with closing(self._open_core()) as conn:
            if not group:
                groups = conn.execute(
                    """
                    SELECT comparable_group, COUNT(*) AS series_count,
                           GROUP_CONCAT(DISTINCT country) AS countries,
                           GROUP_CONCAT(DISTINCT unit) AS units
                    FROM series
                    WHERE comparable_group IS NOT NULL AND comparable_group != ''
                    GROUP BY comparable_group
                    ORDER BY comparable_group
                    """
                ).fetchall()
                return {"available_groups": [dict(r) for r in groups]}

            where = ["comparable_group = ?"]
            params: list[Any] = [group]
            if countries:
                where.append(f"country IN ({','.join('?' for _ in countries)})")
                params.extend(countries)
            series_rows = conn.execute(
                f"SELECT * FROM series WHERE {' AND '.join(where)} ORDER BY country, org, series_id",
                params,
            ).fetchall()
            if not series_rows:
                raise ValueError(f"No series found for comparable_group={group!r}")

            units = sorted({r["unit"] for r in series_rows})
            freqs = sorted({r["freq"] for r in series_rows})
            warnings: list[str] = []
            if len(units) > 1:
                warnings.append(f"Multiple units present in group: {units}")
            if len(freqs) > 1:
                warnings.append(f"Multiple frequencies present in group: {freqs}")

            series_meta = [dict(r) for r in series_rows]
            by_period: dict[str, dict[str, Any]] = {}
            for s in series_meta:
                obs_rows = conn.execute(
                    """
                    SELECT period, value, status
                    FROM latest_observations
                    WHERE series_id = ? AND status IN ('observed', 'forecast')
                    ORDER BY period
                    """,
                    (s["series_id"],),
                ).fetchall()
                col_key = f"{s['country']} ({s['org']})"
                for o in obs_rows:
                    p = o["period"]
                    if (start_p and p < start_p) or (end_p and p > end_p):
                        continue
                    slot = by_period.setdefault(p, {"period": p})
                    slot[col_key] = o["value"]

            periods = sorted(by_period)
            if len(periods) > limit:
                periods = periods[-limit:]
            return {
                "comparable_group": group,
                "warnings": warnings,
                "series": [
                    {
                        "series_id": s["series_id"],
                        "country": s["country"],
                        "org": s["org"],
                        "label_ko": s["label_ko"],
                        "unit": s["unit"],
                        "freq": s["freq"],
                        "seasonal_adj": s["seasonal_adj"],
                        "source_url": s["source_url"],
                    }
                    for s in series_meta
                ],
                "rows": [by_period[p] for p in periods],
            }

    def get_latest_briefing(self, args: dict[str, Any]) -> dict[str, Any]:
        include_md = bool(args.get("include_markdown", True))
        summary_path = self.hub_root / "data" / "summary.json"
        latest_path = self.hub_root / "data" / "latest.json"

        result: dict[str, Any] = {}
        if latest_path.is_file():
            result["latest_manifest"] = json.loads(latest_path.read_text(encoding="utf-8"))
        if summary_path.is_file():
            result["summary"] = json.loads(summary_path.read_text(encoding="utf-8"))

        if include_md and self.reports_dir.is_dir():
            md_files = sorted(self.reports_dir.glob("briefing-*.md"), reverse=True)
            if md_files:
                result["markdown_file"] = str(md_files[0])
                result["markdown"] = md_files[0].read_text(encoding="utf-8")

        if not result:
            raise FileNotFoundError("No briefing files found locally yet. Run daily pipeline or sync_pc first.")
        return result

    def search_catalog(self, args: dict[str, Any]) -> dict[str, Any]:
        results = _search_catalog(
            self.catalog_path,
            str(args["query"]),
            portal=args.get("portal"),
            freq=args.get("freq"),
            limit=int(args.get("limit") or 20),
        )
        return {"count": len(results), "results": results}

    def fetch_official_series(self, args: dict[str, Any]) -> dict[str, Any]:
        return fetch_and_cache(
            self.cache_path,
            provider=str(args["provider"]),
            code=str(args["code"]),
            freq=str(args.get("freq") or "M"),
            start_period=args.get("start_period"),
            end_period=args.get("end_period"),
            refresh=bool(args.get("refresh", False)),
        )

    def dispatch_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        handlers = {
            "search_indicators": self.search_indicators,
            "get_series": self.get_series,
            "compare_countries": self.compare_countries,
            "get_latest_briefing": self.get_latest_briefing,
            "search_catalog": self.search_catalog,
            "fetch_official_series": self.fetch_official_series,
        }
        if name not in handlers:
            raise ValueError(f"Unknown tool: {name}")
        return handlers[name](arguments or {})


def handle_rpc(service: EconomyHubService, msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "economy-hub", "version": "0.1.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        try:
            data = service.dispatch_tool(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error ({type(exc).__name__}): {exc}"}],
                    "isError": True,
                },
            }

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(hub_root: Path | None = None) -> None:
    service = EconomyHubService(hub_root=hub_root)
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_rpc(service, msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    serve_stdio()
