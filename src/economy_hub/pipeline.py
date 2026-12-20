"""Tier-1 fault-isolated collection pipeline."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
from datetime import date
import os
from pathlib import Path
from typing import Callable, Iterable
import uuid

from economy_hub.collectors.asia_prices import collect_china_prices, collect_taiwan_prices
from economy_hub.collectors.base import CollectorBatch, CollectorOutcome, run_isolated
from economy_hub.collectors.ecos import collect_ecos_core, collect_ecos_supplemental
from economy_hub.collectors.fred import collect_fred
from economy_hub.collectors.international import collect_boj, collect_sdmx_org
from economy_hub.collectors.markets import collect_ecb, collect_twse, collect_ust
from economy_hub.collectors.wdi import collect_wdi
from economy_hub.db import (
    check_integrity,
    connect,
    init_db,
    record_run_finish,
    record_run_start,
    record_source_status,
    save_observations,
    upsert_series,
)
from economy_hub.utils import now_utc, now_utc_iso, today_kst


@dataclass(frozen=True)
class SourceSpec:
    name: str
    is_core: bool
    fn: Callable[[], CollectorBatch]


@dataclass
class RunSummary:
    run_id: str
    as_of_kst: str
    status: str  # 'ok' | 'partial' | 'failed'
    core_ok: bool
    inserted_rows: int
    revised_rows: int
    outcomes: list[CollectorOutcome]


def default_sources(
    *,
    ecos_key: str,
    today: date,
    sample: bool = False,
) -> list[SourceSpec]:
    return [
        SourceSpec("ecos_core", True, lambda: collect_ecos_core(api_key=ecos_key, today=today, sample=sample)),
        SourceSpec("ust", True, lambda: collect_ust(today=today)),
        SourceSpec("ecos_extra", False, lambda: collect_ecos_supplemental(api_key=ecos_key, today=today, sample=sample)),
        SourceSpec("fred", False, lambda: collect_fred(today=today)),
        SourceSpec("ecb", False, lambda: collect_ecb()),
        SourceSpec("twse", False, lambda: collect_twse()),
        SourceSpec("wdi", False, lambda: collect_wdi(today=today)),
        SourceSpec("tw_prices", False, lambda: collect_taiwan_prices()),
        SourceSpec("cn_prices", False, lambda: collect_china_prices(today=today)),
        SourceSpec("imf", False, lambda: collect_sdmx_org("IMF")),
        SourceSpec("oecd", False, lambda: collect_sdmx_org("OECD")),
        SourceSpec("bis", False, lambda: collect_sdmx_org("BIS")),
        SourceSpec("boj", False, lambda: collect_boj()),
    ]


def run_pipeline(
    db_path: Path,
    sources: Iterable[SourceSpec],
    *,
    today: date | None = None,
    secrets: Iterable[str] = (),
) -> RunSummary:
    as_of = today or today_kst()
    started = now_utc()
    run_id = started.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:12]

    init_db(db_path)
    source_list = list(sources)
    outcomes: list[CollectorOutcome] = []
    total_inserted = 0
    total_revised = 0
    seen_series: set[str] = set()

    with closing(connect(db_path)) as conn:
        with conn:
            record_run_start(conn, run_id, as_of.isoformat(), started.isoformat())

        for spec in source_list:
            outcome = run_isolated(spec.name, spec.is_core, spec.fn, secrets=secrets)
            outcomes.append(outcome)
            inserted = 0
            revised = 0
            series_count = 0
            obs_count = 0

            if outcome.status == "ok" and outcome.batch is not None:
                stamp = now_utc_iso()
                with conn:
                    series_count = upsert_series(conn, outcome.batch.series, stamp=stamp)
                    inserted, revised = save_observations(conn, outcome.batch.observations, stamp=stamp)
                    obs_count = len(outcome.batch.observations)
                    for meta in outcome.batch.series:
                        seen_series.add(meta.series_id)
                    record_source_status(
                        conn,
                        run_id=run_id,
                        source_name=spec.name,
                        is_core=spec.is_core,
                        status="ok",
                        series_count=series_count,
                        obs_count=obs_count,
                        inserted_rows=inserted,
                        revised_rows=revised,
                        duration_ms=outcome.duration_ms,
                    )
                total_inserted += inserted
                total_revised += revised
                print(
                    f"[OK] {spec.name} ({'core' if spec.is_core else 'aux'}): "
                    f"series={series_count}, obs={obs_count}, +{inserted}/rev={revised}, {outcome.duration_ms}ms",
                    flush=True,
                )
            else:
                with conn:
                    record_source_status(
                        conn,
                        run_id=run_id,
                        source_name=spec.name,
                        is_core=spec.is_core,
                        status=outcome.status,
                        duration_ms=outcome.duration_ms,
                        error_message=outcome.error_message,
                    )
                print(
                    f"[FAIL] {spec.name} ({'core' if spec.is_core else 'aux'}): {outcome.error_message}",
                    flush=True,
                )

        core_outcomes = [o for o in outcomes if o.is_core]
        core_ok = all(o.status == "ok" for o in core_outcomes)
        any_failed = any(o.status != "ok" for o in outcomes)
        overall_status = "failed" if not core_ok else ("partial" if any_failed else "ok")

        with conn:
            check_integrity(conn)
            record_run_finish(
                conn,
                run_id=run_id,
                finished_at=now_utc_iso(),
                status=overall_status,
                core_ok=core_ok,
                total_series=len(seen_series),
                inserted_rows=total_inserted,
                revised_rows=total_revised,
            )

    return RunSummary(
        run_id=run_id,
        as_of_kst=as_of.isoformat(),
        status=overall_status,
        core_ok=core_ok,
        inserted_rows=total_inserted,
        revised_rows=total_revised,
        outcomes=outcomes,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Economy Hub Tier-1 collection pipeline")
    parser.add_argument("--db", type=Path, default=Path("data/economy.sqlite3"))
    parser.add_argument("--sample", action="store_true", help="Use ECOS public sample key for smoke test")
    parser.add_argument("--sources", type=str, help="Comma-separated subset of source names")
    args = parser.parse_args(argv)

    ecos_key = "sample" if args.sample else os.getenv("ECOS_API_KEY", "")
    as_of = today_kst()
    sources = default_sources(ecos_key=ecos_key, today=as_of, sample=args.sample)
    if args.sources:
        wanted = {s.strip() for s in args.sources.split(",") if s.strip()}
        sources = [s for s in sources if s.name in wanted]
        if not sources:
            parser.error("No matching source names")

    summary = run_pipeline(args.db, sources, today=as_of, secrets=(ecos_key,) if not args.sample else ())
    print(
        f"Run {summary.run_id} finished: status={summary.status}, core_ok={summary.core_ok}, "
        f"inserted={summary.inserted_rows}, revised={summary.revised_rows}",
        flush=True,
    )
    return 0 if summary.core_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
