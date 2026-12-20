"""Unit tests for normalized SQLite schema, revision history, and integrity checks."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from economy_hub.db import (
    ObservationRow,
    SeriesMeta,
    check_integrity,
    connect,
    init_db,
    save_observations,
    upsert_series,
)


class TestDB(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "economy.sqlite3"
        init_db(self.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _sample_meta(self, sid: str = "FRED:DEXKOUS", country: str = "KOR") -> SeriesMeta:
        return SeriesMeta(
            series_id=sid,
            org="FRED",
            code=sid.split(":", 1)[1],
            country=country,
            category="fx",
            label_ko="원·달러 환율",
            label_en="KRW/USD",
            freq="D",
            unit="KRW/USD",
            source_url="https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXKOUS",
            seasonal_adj="NSA",
            comparable_group="fx_krw_usd_d",
            is_core=True,
        )

    def test_idempotent_upsert_and_revision_history(self) -> None:
        meta = self._sample_meta()
        with closing(connect(self.db_path)) as conn:
            with conn:
                upsert_series(conn, [meta], stamp="2026-12-20T00:00:00+00:00")
                ins, rev = save_observations(
                    conn,
                    [
                        ObservationRow("FRED:DEXKOUS", "2026-12-17", 1420.5),
                        ObservationRow("FRED:DEXKOUS", "2026-12-18", None, status="missing"),
                    ],
                    stamp="2026-12-20T00:00:00+00:00",
                )
            self.assertEqual((ins, rev), (2, 0))

            # Re-running identical observations must be a no-op
            with conn:
                ins2, rev2 = save_observations(
                    conn,
                    [
                        ObservationRow("FRED:DEXKOUS", "2026-12-17", 1420.5),
                        ObservationRow("FRED:DEXKOUS", "2026-12-18", None, status="missing"),
                    ],
                    stamp="2026-12-20T01:00:00+00:00",
                )
            self.assertEqual((ins2, rev2), (0, 0))

            # Revising a value preserves revision 1 and adds revision 2
            with conn:
                ins3, rev3 = save_observations(
                    conn,
                    [
                        ObservationRow("FRED:DEXKOUS", "2026-12-17", 1421.0),
                        ObservationRow("FRED:DEXKOUS", "2026-12-18", 1425.25),
                    ],
                    stamp="2026-12-20T02:00:00+00:00",
                )
            self.assertEqual((ins3, rev3), (0, 2))

            all_revs = conn.execute(
                "SELECT period, revision, value, status FROM observations ORDER BY period, revision"
            ).fetchall()
            self.assertEqual(
                [tuple(r) for r in all_revs],
                [
                    ("2026-12-17", 1, 1420.5, "observed"),
                    ("2026-12-17", 2, 1421.0, "observed"),
                    ("2026-12-18", 1, None, "missing"),
                    ("2026-12-18", 2, 1425.25, "observed"),
                ],
            )

            latest = conn.execute(
                "SELECT period, revision, value, status FROM latest_observations ORDER BY period"
            ).fetchall()
            self.assertEqual(
                [tuple(r) for r in latest],
                [
                    ("2026-12-17", 2, 1421.0, "observed"),
                    ("2026-12-18", 2, 1425.25, "observed"),
                ],
            )
            check_integrity(conn)

    def test_rejects_invalid_observations(self) -> None:
        meta = self._sample_meta()
        with closing(connect(self.db_path)) as conn:
            with conn:
                upsert_series(conn, [meta])
            with self.assertRaises(ValueError):
                save_observations(conn, [ObservationRow("FRED:DEXKOUS", "2026-12-17", float("nan"))])
            with self.assertRaises(ValueError):
                save_observations(conn, [ObservationRow("FRED:DEXKOUS", "2026-12-17", None, status="observed")])
            with self.assertRaises(ValueError):
                save_observations(
                    conn,
                    [
                        ObservationRow("FRED:DEXKOUS", "2026-12-17", 1400.0),
                        ObservationRow("FRED:DEXKOUS", "2026-12-17", 1401.0),
                    ],
                )


if __name__ == "__main__":
    unittest.main()
