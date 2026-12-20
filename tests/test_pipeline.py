"""Tests for pipeline fault isolation, secret redaction, and hidden subprocess execution."""
from __future__ import annotations

from contextlib import closing
from datetime import date
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow, SeriesMeta, connect
from economy_hub.pipeline import SourceSpec, run_pipeline
from economy_hub.utils import run_hidden


def _dummy_batch(sid: str, val: float) -> CollectorBatch:
    meta = SeriesMeta(
        series_id=sid,
        org=sid.split(":")[0],
        code=sid.split(":")[1],
        country="KOR",
        category="fx",
        label_ko="테스트 지표",
        label_en="Test Series",
        freq="D",
        unit="KRW/USD",
        source_url="https://example.org",
        is_core=True,
    )
    return CollectorBatch(series=[meta], observations=[ObservationRow(sid, "2026-12-18", val)])


class TestPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "economy.sqlite3"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_auxiliary_failure_does_not_fail_core_run(self) -> None:
        secret = "MY_PRIVATE_API_KEY_1234"

        def broken_aux() -> CollectorBatch:
            raise RuntimeError(f"Connection refused with key {secret}")

        sources = [
            SourceSpec("fred", True, lambda: _dummy_batch("FRED:DEXKOUS", 1420.0)),
            SourceSpec("ecos_core", True, lambda: _dummy_batch("ECOS:731Y001/0000001", 1421.5)),
            SourceSpec("cn_prices", False, broken_aux),
        ]
        summary = run_pipeline(self.db_path, sources, today=date(2026, 12, 20), secrets=(secret,))

        self.assertTrue(summary.core_ok)
        self.assertEqual(summary.status, "partial")
        self.assertEqual(summary.inserted_rows, 2)

        with closing(connect(self.db_path, readonly=True)) as conn:
            row = conn.execute(
                "SELECT status, error_message FROM source_status WHERE source_name='cn_prices'"
            ).fetchone()
            self.assertEqual(row["status"], "failed")
            self.assertIn("RuntimeError", row["error_message"])
            self.assertNotIn(secret, row["error_message"])
            self.assertIn("***", row["error_message"])

            obs_count = conn.execute("SELECT COUNT(*) FROM latest_observations").fetchone()[0]
            self.assertEqual(obs_count, 2)

    def test_core_failure_preserves_prior_good_data(self) -> None:
        # First run succeeds
        good = [SourceSpec("fred", True, lambda: _dummy_batch("FRED:DEXKOUS", 1420.0))]
        first = run_pipeline(self.db_path, good, today=date(2026, 12, 19))
        self.assertEqual(first.status, "ok")

        # Second run fails on core
        def fail_core() -> CollectorBatch:
            raise RuntimeError("FRED 503 Service Unavailable")

        bad = [SourceSpec("fred", True, fail_core)]
        second = run_pipeline(self.db_path, bad, today=date(2026, 12, 20))
        self.assertFalse(second.core_ok)
        self.assertEqual(second.status, "failed")

        # Prior observation remains intact
        with closing(connect(self.db_path, readonly=True)) as conn:
            val = conn.execute(
                "SELECT value FROM latest_observations WHERE series_id='FRED:DEXKOUS'"
            ).fetchone()[0]
            self.assertEqual(val, 1420.0)

    def test_run_hidden_sets_create_no_window_on_windows(self) -> None:
        with patch("economy_hub.utils.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(["echo"], 0, b"", b"")
            run_hidden(["echo", "hi"])
            _, kwargs = mock_run.call_args
            if os.name == "nt":
                self.assertEqual(kwargs.get("creationflags"), subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    unittest.main()
