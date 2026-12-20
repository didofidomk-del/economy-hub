"""Tests for the lightweight local web dashboard API and HTML serving."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request

from economy_hub.briefing import generate_briefing_files
from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow, SeriesMeta
from economy_hub.pipeline import SourceSpec, run_pipeline
from economy_hub.web import create_server


class TestWebDashboard(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.hub_root = Path(self.tmp.name)
        (self.hub_root / "data").mkdir()
        (self.hub_root / "reports").mkdir()

        def sample_batch() -> CollectorBatch:
            metas = [
                SeriesMeta("ECOS:731Y001/0000001", "ECOS", "731Y001/0000001", "KOR", "fx", "원·달러 환율", "KRW/USD", "D", "원", "https://ecos.bok.or.kr", "NSA", "fx_krw_usd_d", True),
                SeriesMeta("FRED:DEXKOUS", "FRED", "DEXKOUS", "KOR", "fx", "원·달러 (FRED)", "KRW/USD FRED", "D", "원", "https://fred.stlouisfed.org", "NSA", "fx_krw_usd_d", False),
            ]
            obs = [
                ObservationRow("ECOS:731Y001/0000001", "2026-12-17", 1350.0),
                ObservationRow("ECOS:731Y001/0000001", "2026-12-18", 1349.9),
                ObservationRow("FRED:DEXKOUS", "2026-12-17", 1348.5),
                ObservationRow("FRED:DEXKOUS", "2026-12-18", 1349.0),
            ]
            return CollectorBatch(series=metas, observations=obs)

        db_path = self.hub_root / "data" / "economy.sqlite3"
        run_pipeline(db_path, [SourceSpec("mock", True, sample_batch)], today=date(2026, 12, 20))
        generate_briefing_files(db_path, self.hub_root / "reports", as_of=date(2026, 12, 20), with_pdf=False)

        self.server = create_server(self.hub_root, host="127.0.0.1", port=0)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _open(self, path: str):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(f"http://127.0.0.1:{self.port}{path}", timeout=5)

    def _get_json(self, path: str) -> dict:
        with self._open(path) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def test_dashboard_html_and_api_endpoints(self) -> None:
        with self._open("/") as resp:
            html = resp.read().decode("utf-8")
            self.assertIn("Economy Hub · 로컬 경제 데이터 대시보드", html)

        health = self._get_json("/api/health")
        self.assertTrue(health["ok"])

        inds = self._get_json("/api/indicators")
        self.assertEqual(inds["count"], 2)

        groups = self._get_json("/api/groups")
        self.assertEqual(groups["groups"][0]["group"], "fx_krw_usd_d")
        self.assertEqual(groups["groups"][0]["series_count"], 2)

        series = self._get_json("/api/series?ids=ECOS:731Y001/0000001,FRED:DEXKOUS&start=2026-12-17")
        self.assertEqual(len(series["series"]), 2)
        self.assertEqual(len(series["rows"]), 2)
        self.assertEqual(series["rows"][-1]["ECOS:731Y001/0000001"], 1349.9)

        briefs = self._get_json("/api/briefings")
        self.assertIn("briefing-2026-12-20.md", briefs["files"])
        self.assertIn("데일리 경제 브리핑", briefs["latest_markdown"])


if __name__ == "__main__":
    unittest.main()
