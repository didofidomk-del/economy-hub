"""Build and search Tier-2 lightweight metadata catalog (SQLite + FTS5)."""
from __future__ import annotations

import argparse
from contextlib import closing
import csv
import io
from pathlib import Path
import sqlite3
from typing import Any
import zipfile

from economy_hub.registry import load_ecos_catalog

CATALOG_SCHEMA = """
DROP TABLE IF EXISTS catalog_fts;
DROP TABLE IF EXISTS catalog_items;

CREATE TABLE catalog_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    portal      TEXT NOT NULL,
    provider    TEXT NOT NULL,
    code        TEXT NOT NULL,
    version     TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL,
    unit        TEXT NOT NULL DEFAULT '',
    freq        TEXT NOT NULL DEFAULT '',
    first_date  TEXT NOT NULL DEFAULT '',
    last_date   TEXT NOT NULL DEFAULT '',
    updated     TEXT NOT NULL DEFAULT '',
    source_url  TEXT NOT NULL DEFAULT ''
);

CREATE INDEX idx_catalog_portal ON catalog_items(portal);
CREATE INDEX idx_catalog_code ON catalog_items(code);

CREATE VIRTUAL TABLE catalog_fts USING fts5(
    portal, provider, code, name, unit,
    content='catalog_items',
    content_rowid='id',
    tokenize='unicode61'
);
"""


def build_catalog_db(
    catalog_zip: Path | None,
    out_db: Path,
) -> dict[str, int]:
    """Convert legacy Catalog ZIP + verified ECOS catalog into a searchable SQLite FTS5 DB."""
    out_db.parent.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    rows: list[tuple[str, str, str, str, str, str, str, str, str, str, str]] = []

    # 1. Verified ECOS 101-series catalog
    ecos_spec = load_ecos_catalog()
    ecos_count = 0
    for label, (path, cycle, unit, _divisor) in ecos_spec.items():
        rows.append(
            (
                "ECOS",
                "BOK",
                path,
                "",
                label,
                unit or "",
                cycle or "",
                "",
                "",
                "",
                "https://ecos.bok.or.kr/api/StatisticSearch",
            )
        )
        ecos_count += 1
    counts["ECOS"] = ecos_count

    # 2. IMF / OECD / BIS dataflows + BOJ series from Catalog ZIP
    if catalog_zip and catalog_zip.is_file():
        with zipfile.ZipFile(catalog_zip) as zf:
            if "dataflows.csv" in zf.namelist():
                with io.TextIOWrapper(zf.open("dataflows.csv"), encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    for r in reader:
                        portal = (r.get("포털") or "").strip()
                        provider = (r.get("제공자") or "").strip()
                        code = (r.get("통계표 코드") or "").strip()
                        version = (r.get("버전") or "").strip()
                        name = (r.get("통계표명") or "").strip()
                        src = (r.get("출처") or "").strip()
                        if not portal or not code:
                            continue
                        rows.append((portal, provider, code, version, name, "", "", "", "", "", src))
                        counts[portal] = counts.get(portal, 0) + 1

            if "BOJ-series.csv" in zf.namelist():
                with io.TextIOWrapper(zf.open("BOJ-series.csv"), encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    for r in reader:
                        db_name = (r.get("DB") or "").strip()
                        s_code = (r.get("계열 코드") or "").strip()
                        if not db_name or not s_code:
                            continue
                        rows.append(
                            (
                                "BOJ",
                                db_name,
                                f"{db_name}:{s_code}",
                                "",
                                (r.get("계열명") or "").strip(),
                                (r.get("단위") or "").strip(),
                                (r.get("주기") or "").strip(),
                                (r.get("시작") or "").strip(),
                                (r.get("끝") or "").strip(),
                                (r.get("갱신일") or "").strip(),
                                (r.get("출처") or "").strip(),
                            )
                        )
                        counts["BOJ"] = counts.get("BOJ", 0) + 1

    tmp_db = out_db.with_suffix(".tmp")
    if tmp_db.exists():
        tmp_db.unlink()
    with closing(sqlite3.connect(tmp_db)) as conn:
        with conn:
            conn.executescript(CATALOG_SCHEMA)
            conn.executemany(
                """
                INSERT INTO catalog_items (
                    portal, provider, code, version, name, unit, freq,
                    first_date, last_date, updated, source_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.execute("INSERT INTO catalog_fts(catalog_fts) VALUES('rebuild')")
    tmp_db.replace(out_db)
    return counts


def search_catalog(
    db_path: Path,
    query: str,
    *,
    portal: str | None = None,
    freq: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    limit = max(1, min(int(limit), 100))
    terms = [t.strip() for t in query.strip().split() if t.strip()]
    if not terms:
        return []

    uri = db_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        # Try FTS5 prefix search first; fall back to substring LIKE for Korean/punctuation queries.
        safe_fts = " AND ".join('"' + t.replace('"', '""') + '"*' for t in terms)
        where = ["catalog_fts MATCH ?"]
        params: list[Any] = [safe_fts]
        if portal:
            where.append("c.portal = ?")
            params.append(portal.upper())
        if freq:
            where.append("UPPER(c.freq) LIKE ?")
            params.append(freq.upper() + "%")
        params.append(limit)
        try:
            rows = conn.execute(
                f"""
                SELECT c.portal, c.provider, c.code, c.version, c.name, c.unit, c.freq,
                       c.first_date, c.last_date, c.updated, c.source_url
                FROM catalog_fts f
                JOIN catalog_items c ON c.id = f.rowid
                WHERE {' AND '.join(where)}
                ORDER BY bm25(catalog_fts)
                LIMIT ?
                """,
                params,
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []

        if rows:
            return [dict(r) for r in rows]

        # Substring fallback (helpful for Korean partial phrases or special codes)
        like_clauses: list[str] = []
        like_params: list[Any] = []
        for t in terms:
            pat = f"%{t}%"
            like_clauses.append("(code LIKE ? OR name LIKE ? OR provider LIKE ?)")
            like_params.extend([pat, pat, pat])
        if portal:
            like_clauses.append("portal = ?")
            like_params.append(portal.upper())
        if freq:
            like_clauses.append("UPPER(freq) LIKE ?")
            like_params.append(freq.upper() + "%")
        like_params.append(limit)
        fallback = conn.execute(
            f"""
            SELECT portal, provider, code, version, name, unit, freq,
                   first_date, last_date, updated, source_url
            FROM catalog_items
            WHERE {' AND '.join(like_clauses)}
            LIMIT ?
            """,
            like_params,
        ).fetchall()
        return [dict(r) for r in fallback]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Tier-2 catalog.sqlite3 from Catalog ZIP + ECOS catalog")
    parser.add_argument("--zip", dest="catalog_zip", type=Path, default=Path("backup/legacy/Catalog-20261214.zip"))
    parser.add_argument("--out", type=Path, default=Path("data/catalog.sqlite3"))
    args = parser.parse_args(argv)
    counts = build_catalog_db(args.catalog_zip if args.catalog_zip.is_file() else None, args.out)
    print(f"Built {args.out}: {counts} (total={sum(counts.values())})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
