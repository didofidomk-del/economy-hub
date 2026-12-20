"""One-time safe backfill of historical observations from legacy fx.sqlite3 into Economy-Hub DB.

Only inserts periods that do NOT already exist in target economy.sqlite3,
preserving all freshly collected observations untouched.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date
import math
from pathlib import Path
import sqlite3

from economy_hub.db import (
    ObservationRow,
    SeriesMeta,
    check_integrity,
    connect,
    init_db,
    upsert_series,
)
from economy_hub.registry import (
    ASIA_PRICE_SPECS,
    ECB_CURRENCIES,
    ECB_URL,
    ECOS_CORE_SPECS,
    FRED_SPECS,
    TWSE_INDEX_URL,
    UST_TENORS,
    UST_URL,
    WDI_COUNTRIES,
    WDI_INDICATORS,
    ecos_core_series_meta,
    fred_series_meta,
)
from economy_hub.utils import now_utc_iso


def _ensure_all_tier1_metadata(conn: sqlite3.Connection, stamp: str) -> None:
    metas: list[SeriesMeta] = []
    metas.extend(fred_series_meta())
    metas.extend(ecos_core_series_meta())
    for ccy in ECB_CURRENCIES:
        metas.append(
            SeriesMeta(f"ECB:{ccy}", "ECB", ccy, "EUR", "fx", f"유로 대비 {ccy} 환율 (ECB)", f"EUR/{ccy} Reference Rate (ECB)", "D", f"{ccy}/EUR", ECB_URL, "NSA", "fx_eur_d", False)
        )
    for tenor, ko in UST_TENORS:
        metas.append(
            SeriesMeta(f"UST:{tenor}", "UST", tenor, "USA", "rates", f"미국 국채 {ko} 수익률 (재무부)", f"US Treasury {tenor} Par Yield", "D", "%", UST_URL, "NSA", f"ust_{tenor.lower()}_d", False)
        )
    metas.append(
        SeriesMeta("TWSE:TAIEX", "TWSE", "TAIEX", "TWN", "markets", "대만 가권지수 (TAIEX)", "Taiwan TAIEX Closing Index", "D", "points", TWSE_INDEX_URL, "NSA", "equity_index_d", False)
    )
    for code, (ko_name, en_name, unit, cat, comp) in WDI_INDICATORS.items():
        for country, (c_ko, c_en) in WDI_COUNTRIES.items():
            metas.append(
                SeriesMeta(f"WDI:{country}.{code}", "WDI", f"{country}.{code}", country, cat, f"{c_ko} {ko_name} (WDI)", f"{c_en} {en_name} (WDI)", "A", unit, "https://api.worldbank.org/v2/", "NA", comp, False)
            )
    for code, (org, country, ko, en, comp) in ASIA_PRICE_SPECS.items():
        metas.append(
            SeriesMeta(f"{org}:{code}", org, code, country, "inflation", ko, en, "M", "% YoY", "https://www.stats.gov.cn/" if org == "NBS" else "https://ws.dgbas.gov.tw/", "NSA", comp, False)
        )
    upsert_series(conn, metas, stamp=stamp)


def _norm_macro_period(start_str: str, freq: str) -> str:
    d = date.fromisoformat(start_str)
    if freq == "Q":
        return f"{d.year}Q{(d.month - 1) // 3 + 1}"
    return d.strftime("%Y-%m")


def migrate_legacy_history(legacy_db: Path, target_db: Path) -> dict[str, int]:
    """Copy historical observations for Tier-1 series without overwriting existing periods."""
    init_db(target_db)
    stamp = now_utc_iso()
    legacy_uri = legacy_db.resolve().as_uri() + "?mode=ro"

    fred_freq = {s["code"]: s["freq"] for s in FRED_SPECS}
    ecos_paths = {s["path"] for s in ECOS_CORE_SPECS}
    ust_codes = {t for t, _ in UST_TENORS}
    ecb_codes = set(ECB_CURRENCIES)

    candidates: dict[tuple[str, str], tuple[float | None, str, str]] = {}

    with closing(sqlite3.connect(legacy_uri, uri=True)) as src:
        src.row_factory = sqlite3.Row

        # 1. FRED daily rates & indicators
        for table in ("rates", "indicators"):
            for r in src.execute(
                f"""
                SELECT series, day, value, collected_at FROM {table} a
                WHERE revision = (SELECT MAX(b.revision) FROM {table} b WHERE b.series = a.series AND b.day = a.day)
                """
            ):
                code = r["series"]
                if code in fred_freq:
                    val = float(r["value"])
                    if math.isfinite(val):
                        candidates[(f"FRED:{code}", r["day"])] = (val, "observed", r["collected_at"] or stamp)

        # 2. FRED monthly/quarterly macro
        for r in src.execute(
            """
            SELECT series, start, value, collected_at FROM macro a
            WHERE revision = (SELECT MAX(b.revision) FROM macro b WHERE b.series = a.series AND b.start = a.start)
            """
        ):
            code = r["series"]
            if code in fred_freq:
                val = float(r["value"])
                if math.isfinite(val):
                    p = _norm_macro_period(r["start"], fred_freq[code])
                    candidates[(f"FRED:{code}", p)] = (val, "observed", r["collected_at"] or stamp)

        # 3. ECOS detailed long-run archive for our curated 16 ECOS series
        for r in src.execute(
            """
            SELECT path, period, raw, divisor, collected FROM ecos_archive a
            WHERE revision = (SELECT MAX(b.revision) FROM ecos_archive b WHERE b.code = a.code AND b.period = a.period)
            """
        ):
            path = r["path"]
            if path not in ecos_paths:
                continue
            sid = f"ECOS:{path}"
            if r["raw"] is None:
                candidates[(sid, r["period"])] = (None, "missing", r["collected"] or stamp)
            else:
                val = float(r["raw"]) / float(r["divisor"] or 1)
                if math.isfinite(val):
                    candidates[(sid, r["period"])] = (val, "observed", r["collected"] or stamp)

        # 4. ECB, US Treasury, TWSE, World Bank WDI long-run histories
        for r in src.execute(
            """
            SELECT org, code, period, value, collected FROM economic a
            WHERE org IN ('ECB', 'UST', 'TWSE', 'WB')
              AND revision = (
                  SELECT MAX(b.revision) FROM economic b
                  WHERE b.org = a.org AND b.code = a.code AND b.period = a.period
              )
            """
        ):
            org, code, period, val = r["org"], r["code"], r["period"], float(r["value"])
            if not math.isfinite(val):
                continue
            if org == "ECB" and code in ecb_codes:
                sid = f"ECB:{code}"
            elif org == "UST" and code in ust_codes:
                sid = f"UST:{code}"
            elif org == "TWSE" and code == "TAIEX":
                sid = "TWSE:TAIEX"
            elif org == "WB" and "." in code:
                country, ind = code.split(".", 1)
                if country in WDI_COUNTRIES and ind in WDI_INDICATORS:
                    sid = f"WDI:{code}"
                else:
                    continue
            else:
                continue
            candidates[(sid, period)] = (val, "observed", r["collected"] or stamp)

        # 5. China & Taiwan monthly CPI/PPI long-run histories
        for r in src.execute(
            """
            SELECT series, start, value, collected_at FROM asia a
            WHERE revision = (SELECT MAX(b.revision) FROM asia b WHERE b.series = a.series AND b.start = a.start)
            """
        ):
            code = r["series"]
            if code in ASIA_PRICE_SPECS:
                org = ASIA_PRICE_SPECS[code][0]
                val = float(r["value"])
                if math.isfinite(val):
                    candidates[(f"{org}:{code}", r["start"][:7])] = (val, "observed", r["collected_at"] or stamp)

    inserted_by_org: dict[str, int] = {}
    with closing(connect(target_db)) as dst, dst:
        _ensure_all_tier1_metadata(dst, stamp)
        existing = {
            (r[0], r[1])
            for r in dst.execute("SELECT DISTINCT series_id, period FROM observations").fetchall()
        }
        to_insert: list[tuple[str, str, int, float | None, str, None, str]] = []
        for (sid, period), (val, status, collected) in sorted(candidates.items()):
            if (sid, period) in existing:
                continue
            to_insert.append((sid, period, 1, val, status, None, collected))
            org = sid.split(":", 1)[0]
            inserted_by_org[org] = inserted_by_org.get(org, 0) + 1

        if to_insert:
            dst.executemany(
                """
                INSERT INTO observations (
                    series_id, period, revision, value, status, released_at, collected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                to_insert,
            )
        check_integrity(dst)

    return inserted_by_org


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill historical observations from legacy fx.sqlite3")
    parser.add_argument("--legacy", type=Path, default=Path("backup/legacy/fx-20261213.sqlite3"))
    parser.add_argument("--target", type=Path, default=Path("data/economy.sqlite3"))
    args = parser.parse_args(argv)
    counts = migrate_legacy_history(args.legacy, args.target)
    print(f"Migrated historical observations into {args.target}: {counts} (total={sum(counts.values())})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
