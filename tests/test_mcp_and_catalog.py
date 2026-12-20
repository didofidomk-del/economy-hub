"""Tests for Tier-2 catalog FTS5 search, on-demand cache, and MCP JSON-RPC server."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from economy_hub.briefing import generate_briefing_files
from economy_hub.catalog import build_catalog_db, search_catalog
from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow, SeriesMeta
from economy_hub.mcp_server import EconomyHubService, handle_rpc
from economy_hub.on_demand import fetch_and_cache
from economy_hub.pipeline import SourceSpec, run_pipeline


class TestMCPAndCatalog(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.hub_root = Path(self.tmp.name)
        (self.hub_root / "data").mkdir()
        (self.hub_root / "reports").mkdir()

        # Seed Tier-1 DB with 2 comparable countries
        def multi_country() -> CollectorBatch:
            metas = [
                SeriesMeta("IMF:CPI:KOR", "IMF", "CPI:KOR", "KOR", "inflation", "한국 소비자물가 전년동월비", "Korea CPI YoY", "M", "% YoY", "https://api.imf.org", "NSA", "cpi_yoy_m", False),
                SeriesMeta("IMF:CPI:USA", "IMF", "CPI:USA", "USA", "inflation", "미국 소비자물가 전년동월비", "US CPI YoY", "M", "% YoY", "https://api.imf.org", "NSA", "cpi_yoy_m", False),
            ]
            obs = [
                ObservationRow("IMF:CPI:KOR", "2026-10", 2.1),
                ObservationRow("IMF:CPI:KOR", "2026-11", 2.3),
                ObservationRow("IMF:CPI:USA", "2026-10", 2.6),
                ObservationRow("IMF:CPI:USA", "2026-11", 2.7),
            ]
            return CollectorBatch(series=metas, observations=obs)

        db_path = self.hub_root / "data" / "economy.sqlite3"
        run_pipeline(db_path, [SourceSpec("imf", True, multi_country)], today=date(2026, 12, 20))
        files = generate_briefing_files(db_path, self.hub_root / "reports", as_of=date(2026, 12, 20), with_pdf=False)
        (self.hub_root / "data" / "summary.json").write_bytes(files["summary"].read_bytes())

        # Build synthetic Catalog ZIP + ECOS catalog
        cat_zip = self.hub_root / "cat.zip"
        with zipfile.ZipFile(cat_zip, "w") as zf:
            zf.writestr(
                "dataflows.csv",
                "포털,제공자,통계표 코드,버전,통계표명,출처\n"
                "BIS,BIS,WS_CBPOL,1.0,Central bank policy rates,https://stats.bis.org\n",
            )
            zf.writestr(
                "BOJ-series.csv",
                "DB,계열 코드,계열명,단위,주기,시작,끝,갱신일,출처\n"
                "FM01,STRDCLUCON,Uncollateralized Overnight Call Rate Average,percent per annum,DAILY,19850701,20261218,20261218,https://boj.or.jp\n",
            )
        build_catalog_db(cat_zip, self.hub_root / "data" / "catalog.sqlite3")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_catalog_fts_and_korean_search(self) -> None:
        cat_db = self.hub_root / "data" / "catalog.sqlite3"
        bis = search_catalog(cat_db, "policy rates", portal="BIS")
        self.assertEqual(len(bis), 1)
        self.assertEqual(bis[0]["code"], "WS_CBPOL")

        boj = search_catalog(cat_db, "Overnight Call", portal="BOJ")
        self.assertEqual(len(boj), 1)
        self.assertEqual(boj[0]["code"], "FM01:STRDCLUCON")

        ecos = search_catalog(cat_db, "가계신용", portal="ECOS")
        self.assertEqual(len(ecos), 1)
        self.assertEqual(ecos[0]["code"], "151Y001/1000000")

    def test_on_demand_fetch_and_local_cache_hit(self) -> None:
        cache_db = self.hub_root / "data" / "cache.sqlite3"
        calls = []

        def fake_fred(url: str) -> str:
            calls.append(url)
            return "observation_date,DFF\n2026-12-17,4.33\n2026-12-18,4.33\n"

        first = fetch_and_cache(cache_db, "FRED", "DFF", freq="D", get_text=fake_fred)
        self.assertEqual(first["source"], "official_api")
        self.assertEqual(first["count"], 2)
        self.assertEqual(len(calls), 1)

        # Second call hits local cache without any network call
        second = fetch_and_cache(cache_db, "FRED", "DFF", freq="D", get_text=fake_fred)
        self.assertEqual(second["source"], "cache")
        self.assertEqual(len(calls), 1)

    def test_mcp_jsonrpc_endpoints(self) -> None:
        svc = EconomyHubService(self.hub_root)

        init_resp = handle_rpc(svc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "economy-hub")

        list_resp = handle_rpc(svc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tool_names = [t["name"] for t in list_resp["result"]["tools"]]
        self.assertEqual(len(tool_names), 6)

        cmp_resp = handle_rpc(
            svc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "compare_countries", "arguments": {"comparable_group": "cpi_yoy_m"}},
            },
        )
        self.assertFalse(cmp_resp["result"]["isError"])
        payload = json.loads(cmp_resp["result"]["content"][0]["text"])
        self.assertEqual(payload["warnings"], [])
        self.assertEqual(len(payload["rows"]), 2)
        self.assertEqual(payload["rows"][-1]["KOR (IMF)"], 2.3)
        self.assertEqual(payload["rows"][-1]["USA (IMF)"], 2.7)

        brief_resp = handle_rpc(
            svc,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_latest_briefing", "arguments": {"include_markdown": True}},
            },
        )
        brief_payload = json.loads(brief_resp["result"]["content"][0]["text"])
        self.assertIn("데일리 경제 브리핑", brief_payload["markdown"])


if __name__ == "__main__":
    unittest.main()
