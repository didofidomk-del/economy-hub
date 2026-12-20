"""Lightweight local web dashboard server (stdlib only, 127.0.0.1 loopback)."""
from __future__ import annotations

import argparse
from contextlib import closing
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
from typing import Any
from urllib.parse import parse_qs, urlparse
import webbrowser

from economy_hub.briefing import compute_long_term_stats
from economy_hub.db import connect

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_HTML = Path(__file__).with_name("static") / "dashboard.html"


class DashboardData:
    def __init__(self, hub_root: Path) -> None:
        self.hub_root = hub_root.resolve()
        self.db_path = self.hub_root / "data" / "economy.sqlite3"
        self.cache_path = self.hub_root / "data" / "cache.sqlite3"
        self.reports_dir = self.hub_root / "reports"

    def _dbs(self) -> list[tuple[Path, str]]:
        return [
            (p, tier)
            for p, tier in ((self.db_path, "tier1"), (self.cache_path, "tier2"))
            if p.is_file()
        ]

    def list_indicators(self) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for db_path, tier in self._dbs():
            with closing(connect(db_path, readonly=True)) as conn:
                rows = conn.execute(
                    """
                    WITH obs AS (
                        SELECT series_id, period, value,
                               ROW_NUMBER() OVER (PARTITION BY series_id ORDER BY period DESC) AS rn_desc,
                               COUNT(*) OVER (PARTITION BY series_id) AS obs_count,
                               MIN(period) OVER (PARTITION BY series_id) AS first_period
                        FROM latest_observations
                        WHERE status = 'observed' AND value IS NOT NULL
                    )
                    SELECT s.series_id, s.org, s.code, s.country, s.category,
                           s.label_ko, s.label_en, s.freq, s.unit, s.seasonal_adj,
                           s.comparable_group, s.source_url, s.is_core,
                           o.first_period, o.period AS last_period, o.value AS last_value,
                           COALESCE(o.obs_count, 0) AS obs_count
                    FROM series s
                    LEFT JOIN obs o ON o.series_id = s.series_id AND o.rn_desc = 1
                    ORDER BY s.is_core DESC, s.org, s.series_id
                    """
                ).fetchall()
                for r in rows:
                    sid = r["series_id"]
                    if sid in seen:
                        continue
                    seen.add(sid)
                    d = dict(r)
                    d["tier"] = tier
                    items.append(d)

        latest_manifest = None
        manifest_path = self.hub_root / "data" / "latest.json"
        if manifest_path.is_file():
            try:
                latest_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                latest_manifest = None

        return {
            "count": len(items),
            "latest_manifest": latest_manifest,
            "indicators": items,
        }

    def list_groups(self) -> list[dict[str, Any]]:
        if not self.db_path.is_file():
            return []
        with closing(connect(self.db_path, readonly=True)) as conn:
            rows = conn.execute(
                """
                SELECT comparable_group,
                       COUNT(*) AS series_count,
                       GROUP_CONCAT(series_id, ',') AS series_ids,
                       GROUP_CONCAT(DISTINCT country) AS countries,
                       MIN(unit) AS unit,
                       MIN(freq) AS freq
                FROM series
                WHERE comparable_group IS NOT NULL AND comparable_group != ''
                GROUP BY comparable_group
                HAVING COUNT(*) >= 2
                ORDER BY series_count DESC, comparable_group
                """
            ).fetchall()
        return [
            {
                "group": r["comparable_group"],
                "series_count": r["series_count"],
                "series_ids": r["series_ids"].split(",") if r["series_ids"] else [],
                "countries": r["countries"],
                "unit": r["unit"],
                "freq": r["freq"],
            }
            for r in rows
        ]

    def get_multi_series(
        self,
        series_ids: list[str],
        *,
        start_period: str | None = None,
        end_period: str | None = None,
    ) -> dict[str, Any]:
        clean_ids = [s.strip() for s in series_ids if s.strip()][:8]
        if not clean_ids:
            return {"series": [], "periods": [], "rows": []}

        series_meta: list[dict[str, Any]] = []
        series_points: dict[str, dict[str, float]] = {}

        for sid in clean_ids:
            for db_path, tier in self._dbs():
                with closing(connect(db_path, readonly=True)) as conn:
                    meta = conn.execute("SELECT * FROM series WHERE series_id = ?", (sid,)).fetchone()
                    if meta is None:
                        continue
                    rows = conn.execute(
                        """
                        SELECT period, value, status
                        FROM latest_observations
                        WHERE series_id = ? AND value IS NOT NULL AND status IN ('observed', 'forecast')
                        ORDER BY period
                        """,
                        (sid,),
                    ).fetchall()
                    pts = {r["period"]: float(r["value"]) for r in rows}
                    m_dict = dict(meta)
                    m_dict["tier"] = tier
                    if pts and m_dict["freq"] == "D":
                        last_p = max(pts)
                        m_dict["prior_5y"] = compute_long_term_stats(pts, last_p, 5)
                        m_dict["prior_10y"] = compute_long_term_stats(pts, last_p, 10)
                    else:
                        m_dict["prior_5y"] = None
                        m_dict["prior_10y"] = None
                    filtered = {
                        p: v
                        for p, v in pts.items()
                        if (not start_period or p >= start_period) and (not end_period or p <= end_period)
                    }
                    series_meta.append(m_dict)
                    series_points[sid] = filtered
                    break

        all_periods = sorted({p for pts in series_points.values() for p in pts})
        table_rows = []
        for p in all_periods:
            row: dict[str, Any] = {"period": p}
            for s in series_meta:
                sid = s["series_id"]
                row[sid] = series_points[sid].get(p)
            table_rows.append(row)

        return {
            "series": series_meta,
            "periods": all_periods,
            "rows": table_rows,
        }

    def list_briefings(self) -> dict[str, Any]:
        if not self.reports_dir.is_dir():
            return {"files": [], "latest_name": None, "latest_markdown": None}
        mds = sorted(self.reports_dir.glob("briefing-*.md"), reverse=True)
        files = [p.name for p in mds[:30]]
        latest_name = files[0] if files else None
        latest_md = mds[0].read_text(encoding="utf-8") if mds else None
        return {"files": files, "latest_name": latest_name, "latest_markdown": latest_md}

    def read_briefing(self, filename: str) -> str:
        safe = Path(filename).name
        if not safe.startswith("briefing-") or not safe.endswith(".md"):
            raise ValueError("Invalid briefing filename")
        path = self.reports_dir / safe
        if not path.is_file():
            raise FileNotFoundError(safe)
        return path.read_text(encoding="utf-8")


class DashboardHandler(BaseHTTPRequestHandler):
    def __init__(self, *args: Any, data: DashboardData, **kwargs: Any) -> None:
        self.data = data
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        return  # Keep local server quiet

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, raw: bytes) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                self._send_html(STATIC_HTML.read_bytes())
            elif path == "/api/health":
                self._send_json({"ok": True, "root": str(self.data.hub_root)})
            elif path == "/api/indicators":
                self._send_json(self.data.list_indicators())
            elif path == "/api/groups":
                self._send_json({"groups": self.data.list_groups()})
            elif path == "/api/series":
                raw_ids = qs.get("ids", [""])[0]
                ids = [x for x in raw_ids.split(",") if x.strip()]
                start = qs.get("start", [None])[0]
                end = qs.get("end", [None])[0]
                self._send_json(self.data.get_multi_series(ids, start_period=start, end_period=end))
            elif path == "/api/briefings":
                name = qs.get("name", [None])[0]
                if name:
                    self._send_json({"name": name, "markdown": self.data.read_briefing(name)})
                else:
                    self._send_json(self.data.list_briefings())
            else:
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"error": f"{type(exc).__name__}: {exc}"}, status=HTTPStatus.BAD_REQUEST)


def create_server(hub_root: Path, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    data = DashboardData(hub_root)
    handler = partial(DashboardHandler, data=data)
    return ThreadingHTTPServer((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Economy Hub lightweight local web dashboard")
    parser.add_argument("--root", type=Path, default=Path(os.getenv("ECONOMY_HUB_ROOT", PROJECT_ROOT)))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", dest="open_browser", action="store_true", help="Open default browser")
    args = parser.parse_args(argv)

    server = create_server(args.root, args.host, args.port)
    url = f"http://{args.host}:{server.server_port}/"
    print(f"Economy Hub Dashboard running at {url} (Ctrl+C to stop)", flush=True)
    if args.open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
