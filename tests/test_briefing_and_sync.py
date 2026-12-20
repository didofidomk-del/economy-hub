"""Tests for briefing generation, atomic cloud publish, and silent PC sync."""
from __future__ import annotations

from contextlib import closing
from datetime import date
from pathlib import Path
import shutil
import tempfile
import unittest

from economy_hub.briefing import generate_briefing_files
from economy_hub.cloud_sync import publish_version, restore_latest_db
from economy_hub.collectors.base import CollectorBatch
from economy_hub.db import ObservationRow, SeriesMeta, connect
from economy_hub.pipeline import SourceSpec, run_pipeline
from economy_hub.sync_pc import sync_once


class FakeRclone:
    """In-memory/filesystem fake rclone supporting mkdir, lsf, cat, copyto."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[tuple[str, ...]] = []

    def _map(self, remote_path: str) -> Path:
        assert remote_path.startswith("economy:")
        rel = remote_path.split(":", 1)[1].lstrip("/")
        return self.root / rel

    def __call__(self, *args: str, **_kwargs) -> bytes:
        self.calls.append(args)
        cmd = args[0]
        if cmd == "mkdir":
            self._map(args[1]).mkdir(parents=True, exist_ok=True)
            return b""
        if cmd == "lsf":
            target = self._map(args[1])
            if not target.exists():
                return b""
            files = sorted(p.name for p in target.iterdir() if p.is_file())
            return ("\n".join(files) + ("\n" if files else "")).encode("utf-8")
        if cmd == "cat":
            return self._map(args[1]).read_bytes()
        if cmd == "copyto":
            src_arg, dst_arg = args[1], args[2]
            src = self._map(src_arg) if src_arg.startswith("economy:") else Path(src_arg)
            dst = self._map(dst_arg) if dst_arg.startswith("economy:") else Path(dst_arg)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            return b""
        raise AssertionError(f"Unsupported fake rclone command: {cmd}")


class TestBriefingAndSync(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.remote_store = self.root / "remote_drive"
        self.hub_local = self.root / "local_hub"
        self.fake = FakeRclone(self.remote_store)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _seed_db(self, db_path: Path) -> None:
        def core_batch() -> CollectorBatch:
            metas = [
                SeriesMeta("ECOS:731Y001/0000001", "ECOS", "731Y001/0000001", "KOR", "fx", "원·달러 매매기준율", "KRW/USD", "D", "원", "https://ecos.bok.or.kr", "NSA", "fx_krw_usd_d", True),
                SeriesMeta("FRED:DGS10", "FRED", "DGS10", "USA", "rates", "미국 국채 10년물", "US 10Y", "D", "%", "https://fred.stlouisfed.org", "NSA", "bond_10y_d", True),
                SeriesMeta("FRED:DGS2", "FRED", "DGS2", "USA", "rates", "미국 국채 2년물", "US 2Y", "D", "%", "https://fred.stlouisfed.org", "NSA", "bond_2y_d", True),
            ]
            obs = [
                ObservationRow("ECOS:731Y001/0000001", "2026-12-17", 1420.0),
                ObservationRow("ECOS:731Y001/0000001", "2026-12-18", 1425.0),
                ObservationRow("FRED:DGS10", "2026-12-17", 4.40),
                ObservationRow("FRED:DGS10", "2026-12-18", 4.45),
                ObservationRow("FRED:DGS2", "2026-12-17", 4.20),
                ObservationRow("FRED:DGS2", "2026-12-18", 4.15),
            ]
            return CollectorBatch(series=metas, observations=obs)

        def broken_aux() -> CollectorBatch:
            raise RuntimeError("CN website timed out")

        summary = run_pipeline(
            db_path,
            [
                SourceSpec("core_mock", True, core_batch),
                SourceSpec("cn_prices", False, broken_aux),
            ],
            today=date(2026, 12, 20),
        )
        self.assertTrue(summary.core_ok)
        self.assertEqual(summary.status, "partial")

    def test_briefing_publish_restore_and_pc_sync_roundtrip(self) -> None:
        cloud_db = self.root / "cloud" / "economy.sqlite3"
        self._seed_db(cloud_db)

        out_dir = self.root / "cloud" / "out"
        files = generate_briefing_files(cloud_db, out_dir, as_of=date(2026, 12, 20), with_pdf=False)
        md_text = files["markdown"].read_text(encoding="utf-8")
        self.assertIn("데일리 경제 브리핑 (2026-12-20)", md_text)
        self.assertIn("미국 국채 10년-2년 금리차", md_text)
        self.assertIn("30.00", md_text)  # (4.45 - 4.15) * 100 = 30.00 bp
        self.assertIn("`cn_prices`", md_text)

        manifest = publish_version(
            "economy:hub",
            cloud_db,
            files,
            as_of_kst="2026-12-20",
            run_id="test-run",
            run_status="partial",
            rclone_fn=self.fake,
        )

        # Cloud restore roundtrip
        restored_db = self.root / "cloud_restored" / "economy.sqlite3"
        restored_manifest = restore_latest_db("economy:hub", restored_db, rclone_fn=self.fake)
        self.assertEqual(restored_manifest["version"], manifest["version"])

        # Pre-create local Tier-2 cache to verify sync_once NEVER overwrites it
        cache_file = self.hub_local / "data" / "cache.sqlite3"
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_bytes(b"KEEP_MY_LOCAL_CACHE")

        # First PC sync updates local DB and reports
        status1 = sync_once(self.hub_local, remote="economy:hub", rclone_fn=self.fake)
        self.assertEqual(status1, f"updated:{manifest['version']}")
        self.assertTrue((self.hub_local / "data" / "economy.sqlite3").is_file())
        self.assertTrue((self.hub_local / "reports" / "briefing-2026-12-20.md").is_file())
        self.assertEqual(cache_file.read_bytes(), b"KEEP_MY_LOCAL_CACHE")

        # Second PC sync must detect up_to_date with zero copyto downloads
        calls_before = len(self.fake.calls)
        status2 = sync_once(self.hub_local, remote="economy:hub", rclone_fn=self.fake)
        self.assertEqual(status2, "up_to_date")
        new_calls = self.fake.calls[calls_before:]
        self.assertFalse(any(c[0] == "copyto" for c in new_calls))

        # Verify restored local DB contents
        with closing(connect(self.hub_local / "data" / "economy.sqlite3", readonly=True)) as conn:
            val = conn.execute(
                "SELECT value FROM latest_observations WHERE series_id='ECOS:731Y001/0000001' AND period='2026-12-18'"
            ).fetchone()[0]
            self.assertEqual(val, 1425.0)


if __name__ == "__main__":
    unittest.main()
