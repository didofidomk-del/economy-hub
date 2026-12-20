"""Generate deterministic daily economic briefings (JSON summary, Markdown, optional PDF)."""
from __future__ import annotations

from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from statistics import median
from typing import Any

from economy_hub.db import connect
from economy_hub.utils import shift_months, today_kst

MARKET_SNAPSHOT_IDS = [
    ("ECOS:731Y001/0000001", "원·달러 (한은 매매기준율)", "원", "pct"),
    ("FRED:DEXKOUS", "원·달러 (FRED 뉴욕 정오)", "원", "pct"),
    ("ECOS:731Y001/0000002", "원·엔 (100엔, 매매기준율)", "원", "pct"),
    ("ECOS:731Y001/0000003", "원·유로 (매매기준율)", "원", "pct"),
    ("BOJ:FM08:FXERD04", "엔·달러 (도쿄 17시)", "엔", "pct"),
    ("FRED:DTWEXBGS", "미국 광의 달러지수", "pt", "pct"),
    ("ECOS:722Y001/0101000", "한국은행 기준금리", "%", "bp"),
    ("ECOS:817Y002/010200000", "한국 국고채 3년", "%", "bp"),
    ("FRED:DGS2", "미국 국채 2년 (FRED)", "%", "bp"),
    ("FRED:DGS10", "미국 국채 10년 (FRED)", "%", "bp"),
    ("UST:2YEAR", "미국 국채 2년 (재무부)", "%", "bp"),
    ("UST:10YEAR", "미국 국채 10년 (재무부)", "%", "bp"),
    ("UST:30YEAR", "미국 국채 30년 (재무부)", "%", "bp"),
    ("ECOS:802Y001/0001000", "코스피 (KOSPI)", "pt", "pct"),
    ("TWSE:TAIEX", "대만 가권지수 (TAIEX)", "pt", "pct"),
]

MACRO_SNAPSHOT_IDS = [
    ("ECOS:901Y009/0", "한국 CPI 지수", "yoy_pct"),
    ("FRED:CPIAUCNS", "미국 CPI 지수", "yoy_pct"),
    ("NBS:CN_CPI", "중국 CPI (전년동월비)", "level_pp"),
    ("NBS:CN_PPI", "중국 PPI (전년동월비)", "level_pp"),
    ("DGBAS:TW_CPI", "대만 CPI (전년동월비)", "level_pp"),
    ("DGBAS:TW_PPI", "대만 PPI (전년동월비)", "level_pp"),
    ("ECOS:901Y027/I61BC/I28B", "한국 실업률 (SA)", "level_pp"),
    ("FRED:UNRATE", "미국 실업률 (SA)", "level_pp"),
    ("ECOS:200Y104/1400", "한국 실질 GDP (SA)", "qoq_pct"),
    ("FRED:GDPC1", "미국 실질 GDP (SAAR)", "qoq_pct"),
    ("FRED:PAYEMS", "미국 비농업 고용 (SA)", "mom_diff"),
    ("ECOS:301Y013/000000", "한국 경상수지", "level_diff"),
    ("ECOS:403Y001/*AA", "한국 수출금액지수", "yoy_pct"),
    ("ECOS:403Y003/*AA", "한국 수입금액지수", "yoy_pct"),
]


def _load_observed_points(conn: sqlite3.Connection, series_id: str) -> dict[str, float]:
    rows = conn.execute(
        """
        SELECT period, value
        FROM latest_observations
        WHERE series_id = ? AND status = 'observed' AND value IS NOT NULL
        ORDER BY period
        """,
        (series_id,),
    ).fetchall()
    return {r["period"]: float(r["value"]) for r in rows}


def compute_long_term_stats(points: dict[str, float], latest_period: str, years: int) -> dict[str, Any] | None:
    """Compute min/median/max over the prior N years excluding the latest observation."""
    if len(latest_period) != 10:
        return None
    day = date.fromisoformat(latest_period)
    start_month = shift_months(day.replace(day=1), -12 * years)
    last_dom = (shift_months(start_month, 1) - timedelta(days=1)).day
    start_day = start_month.replace(day=min(day.day, last_dom))
    lo = start_day.isoformat()
    sample = [(p, v) for p, v in sorted(points.items()) if lo <= p < latest_period]
    if len(sample) < 180 * years:
        return None
    vals = [v for _, v in sample]
    return {
        "first": sample[0][0],
        "last": sample[-1][0],
        "count": len(vals),
        "min": round(min(vals), 4),
        "median": round(median(vals), 4),
        "max": round(max(vals), 4),
    }


def _compute_spread_points(conn: sqlite3.Connection) -> dict[str, float]:
    candidates: list[tuple[str, dict[str, float]]] = []
    for s10, s2 in (("FRED:DGS10", "FRED:DGS2"), ("UST:10YEAR", "UST:2YEAR")):
        d10 = _load_observed_points(conn, s10)
        d2 = _load_observed_points(conn, s2)
        common = sorted(d10.keys() & d2.keys())
        if common:
            pts = {p: round((d10[p] - d2[p]) * 100.0, 2) for p in common}
            candidates.append((common[-1], pts))
    if not candidates:
        return {}
    # Pick whichever official source has the freshest observation date.
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _series_meta_map(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    return {
        r["series_id"]: dict(r)
        for r in conn.execute("SELECT * FROM series").fetchall()
    }


def _latest_source_statuses(conn: sqlite3.Connection) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    run = conn.execute(
        "SELECT * FROM collection_runs ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    if run is None:
        return None, []
    statuses = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM source_status WHERE run_id = ? ORDER BY is_core DESC, source_name",
            (run["run_id"],),
        ).fetchall()
    ]
    return dict(run), statuses


def _prior_period_key(period: str, mode: str) -> str | None:
    if mode == "yoy_pct" and len(period) == 7:
        return f"{int(period[:4]) - 1}{period[4:]}"
    if mode in ("level_pp", "mom_diff", "level_diff") and len(period) == 7:
        prev = shift_months(date.fromisoformat(period + "-01"), -1)
        return prev.strftime("%Y-%m")
    if mode == "qoq_pct" and len(period) == 6 and period[4] == "Q":
        y, q = int(period[:4]), int(period[5])
        return f"{y - 1}Q4" if q == 1 else f"{y}Q{q - 1}"
    return None


def build_summary(db_path: Path, *, as_of: date | None = None) -> dict[str, Any]:
    as_of_date = as_of or today_kst()
    with closing(connect(db_path, readonly=True)) as conn:
        metas = _series_meta_map(conn)
        latest_run, statuses = _latest_source_statuses(conn)

        markets: list[dict[str, Any]] = []
        for sid, label, unit, delta_kind in MARKET_SNAPSHOT_IDS:
            pts = _load_observed_points(conn, sid)
            if not pts:
                continue
            periods = sorted(pts)
            last_p = periods[-1]
            last_v = pts[last_p]
            prev_p = periods[-2] if len(periods) >= 2 else None
            prev_v = pts[prev_p] if prev_p else None
            change = None
            change_unit = "bp" if delta_kind == "bp" else "%"
            if prev_v is not None:
                if delta_kind == "bp":
                    change = round((last_v - prev_v) * 100.0, 2)
                elif prev_v != 0:
                    change = round((last_v / prev_v - 1.0) * 100.0, 3)
            stale = (as_of_date - date.fromisoformat(last_p)).days > 7 if len(last_p) == 10 else False
            markets.append(
                {
                    "series_id": sid,
                    "label": label,
                    "period": last_p,
                    "value": round(last_v, 4),
                    "unit": unit,
                    "previous_period": prev_p,
                    "previous_value": round(prev_v, 4) if prev_v is not None else None,
                    "change": change,
                    "change_unit": change_unit,
                    "stale": stale,
                    "source_url": metas.get(sid, {}).get("source_url", ""),
                }
            )

        # US 10Y-2Y Treasury spread
        spread_pts = _compute_spread_points(conn)
        spread_info: dict[str, Any] | None = None
        if spread_pts:
            sp_periods = sorted(spread_pts)
            last_sp = sp_periods[-1]
            prev_sp = sp_periods[-2] if len(sp_periods) >= 2 else None
            spread_info = {
                "label": "미국 국채 10년-2년 금리차",
                "period": last_sp,
                "value_bp": spread_pts[last_sp],
                "change_bp": round(spread_pts[last_sp] - spread_pts[prev_sp], 2) if prev_sp else None,
                "recent": [(p, spread_pts[p]) for p in sp_periods[-10:]],
            }

        # Long-term benchmarks (5Y / 10Y) for KRW/USD and US 10Y-2Y spread
        long_term: dict[str, Any] = {}
        krw_pts = _load_observed_points(conn, "ECOS:731Y001/0000001")
        if krw_pts:
            last_krw = max(krw_pts)
            long_term["krw_usd"] = {
                "label": "원·달러 매매기준율",
                "period": last_krw,
                "value": krw_pts[last_krw],
                "unit": "원",
                "recent": [(p, krw_pts[p]) for p in sorted(krw_pts)[-10:]],
                "prior_5y": compute_long_term_stats(krw_pts, last_krw, 5),
                "prior_10y": compute_long_term_stats(krw_pts, last_krw, 10),
            }
        if spread_pts:
            last_sp = max(spread_pts)
            long_term["us_10y_2y_spread"] = {
                "label": "미국 국채 10Y-2Y 금리차",
                "period": last_sp,
                "value": spread_pts[last_sp],
                "unit": "bp",
                "recent": [(p, spread_pts[p]) for p in sorted(spread_pts)[-10:]],
                "prior_5y": compute_long_term_stats(spread_pts, last_sp, 5),
                "prior_10y": compute_long_term_stats(spread_pts, last_sp, 10),
            }

        # Macro snapshot
        macro_items: list[dict[str, Any]] = []
        for sid, label, mode in MACRO_SNAPSHOT_IDS:
            pts = _load_observed_points(conn, sid)
            if not pts:
                continue
            last_p = max(pts)
            last_v = pts[last_p]
            base_p = _prior_period_key(last_p, mode)
            base_v = pts.get(base_p) if base_p else None
            change = None
            change_label = ""
            if base_v is not None:
                if mode in ("yoy_pct", "qoq_pct") and base_v != 0:
                    change = round((last_v / base_v - 1.0) * 100.0, 2)
                    change_label = "전년동월비 %" if mode == "yoy_pct" else "전기비 %"
                elif mode == "level_pp":
                    change = round(last_v - base_v, 2)
                    change_label = "전월비 %p"
                else:
                    change = round(last_v - base_v, 2)
                    change_label = "전월비"
            macro_items.append(
                {
                    "series_id": sid,
                    "label": label,
                    "period": last_p,
                    "value": round(last_v, 4),
                    "unit": metas.get(sid, {}).get("unit", ""),
                    "base_period": base_p,
                    "change": change,
                    "change_label": change_label,
                    "source_url": metas.get(sid, {}).get("source_url", ""),
                }
            )

        failed_sources = [
            {"source": s["source_name"], "is_core": bool(s["is_core"]), "error": s["error_message"]}
            for s in statuses
            if s["status"] != "ok"
        ]

    return {
        "as_of_kst": as_of_date.isoformat(),
        "run": latest_run,
        "markets": markets,
        "spread": spread_info,
        "long_term": long_term,
        "macro": macro_items,
        "failed_sources": failed_sources,
        "source_count": len(statuses),
    }


def _fmt_num(val: float | None, digits: int = 2) -> str:
    if val is None:
        return "—"
    return f"{val:,.{digits}f}"


def render_markdown(summary: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# 데일리 경제 브리핑 ({summary['as_of_kst']})",
        "",
    ]
    run = summary.get("run")
    if run:
        lines.append(
            f"> 수집 실행 `{run['run_id']}` · 상태: **{run['status']}** · "
            f"신규 {run['inserted_rows']:,}건 / 수정 {run['revised_rows']:,}건"
        )
    if summary["failed_sources"]:
        failed_names = ", ".join(f"`{f['source']}`" for f in summary["failed_sources"])
        lines.append(f"> **미갱신 보조 소스 (직전 검증값 유지)**: {failed_names}")
    lines.append("")

    # 1. Markets
    lines.extend(
        [
            "## 1. 주요 금융·시장 지표",
            "",
            "| 지표 | 기준일 | 최근값 | 직전 대비 | 단위 | 비고 |",
            "|---|---|---:|---:|---|---|",
        ]
    )
    for m in summary["markets"]:
        delta = "—" if m["change"] is None else f"{m['change']:+.2f} {m['change_unit']}"
        note = "지연(>7일)" if m["stale"] else ""
        lines.append(
            f"| {m['label']} | {m['period']} | {_fmt_num(m['value'])} | {delta} | {m['unit']} | {note} |"
        )
    sp = summary.get("spread")
    if sp:
        delta = "—" if sp["change_bp"] is None else f"{sp['change_bp']:+.2f} bp"
        lines.append(
            f"| **{sp['label']}** | {sp['period']} | **{_fmt_num(sp['value_bp'])}** | {delta} | bp | 10년 - 2년 |"
        )
    lines.append("")

    # 2. Long-term benchmarks
    lt = summary.get("long_term") or {}
    if lt:
        lines.extend(["## 2. 장기 위치 비교 (직전 5년·10년)", ""])
        for item in lt.values():
            lines.append(f"- **{item['label']}** ({item['period']}): **{_fmt_num(item['value'])} {item['unit']}**")
            for label_y, key in (("직전 5년", "prior_5y"), ("직전 10년", "prior_10y")):
                st = item.get(key)
                if st:
                    lines.append(
                        f"  - {label_y} ({st['first']}~{st['last']}, {st['count']:,}일): "
                        f"중앙값 {_fmt_num(st['median'])}, 범위 {_fmt_num(st['min'])} ~ {_fmt_num(st['max'])} {item['unit']}"
                    )
                else:
                    lines.append(f"  - {label_y}: 장기 이력 축적 중")
        lines.append("")

    # 3. Macro
    if summary["macro"]:
        lines.extend(
            [
                "## 3. 주요국 거시 지표 (최신 공표)",
                "",
                "| 지표 | 기준기간 | 값 | 단위 | 변동 |",
                "|---|---|---:|---|---:|",
            ]
        )
        for m in summary["macro"]:
            delta = "—" if m["change"] is None else f"{m['change']:+.2f} ({m['change_label']})"
            lines.append(
                f"| {m['label']} | {m['period']} | {_fmt_num(m['value'])} | {m['unit']} | {delta} |"
            )
        lines.append("")

    # 4. Failed source details
    if summary["failed_sources"]:
        lines.extend(["## 4. 미갱신 소스 상세", ""])
        for f in summary["failed_sources"]:
            lines.append(f"- `{f['source']}`: {f['error']}")
        lines.append("")

    lines.append("---")
    lines.append("*본 리포트는 공식 기관 원천 수치(ECOS·FRED·ECB·UST·TWSE·WDI·NBS·DGBAS·IMF·OECD·BIS·BOJ)로 자동 생성되었습니다.*")
    return "\n".join(lines) + "\n"


def render_pdf(summary: dict[str, Any], dest: Path) -> bool:
    """Render a clean Korean briefing PDF using ReportLab if installed. Returns True if written."""
    try:
        from reportlab.lib.colors import HexColor
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen.canvas import Canvas
    except ImportError:
        return False

    font_candidates = [
        ("/usr/share/fonts/truetype/nanum/NanumGothic.ttf", "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf"),
        ("C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/malgunbd.ttf"),
    ]
    body_font = "Helvetica"
    bold_font = "Helvetica-Bold"
    for regular_path, bold_path in font_candidates:
        if Path(regular_path).is_file() and Path(bold_path).is_file():
            pdfmetrics.registerFont(TTFont("EcoBody", regular_path))
            pdfmetrics.registerFont(TTFont("EcoBold", bold_path))
            body_font, bold_font = "EcoBody", "EcoBold"
            break

    dest.parent.mkdir(parents=True, exist_ok=True)
    pdf = Canvas(str(dest), pagesize=(595, 842), invariant=True)
    pdf.setTitle(f"Economy Hub Daily Briefing {summary['as_of_kst']}")
    ink = HexColor("#142f43")
    accent = HexColor("#006c67")
    muted = HexColor("#5b6b7c")
    rule = HexColor("#d9e2ec")

    y = 800
    pdf.setFillColor(accent)
    pdf.setFont(bold_font, 10)
    pdf.drawString(40, y, f"ECONOMY HUB  /  DAILY BRIEFING    {summary['as_of_kst']}")
    y -= 28
    pdf.setFillColor(ink)
    pdf.setFont(bold_font, 18)
    pdf.drawString(40, y, f"데일리 경제 브리핑 ({summary['as_of_kst']})")
    y -= 18

    if summary["failed_sources"]:
        pdf.setFillColor(HexColor("#9b2c2c"))
        pdf.setFont(body_font, 9)
        failed = ", ".join(f["source"] for f in summary["failed_sources"])
        pdf.drawString(40, y, f"미갱신 보조 소스(직전 값 유지): {failed}"[:95])
        y -= 16

    pdf.setStrokeColor(rule)
    pdf.line(40, y, 555, y)
    y -= 22

    # Section 1: Markets table
    pdf.setFillColor(accent)
    pdf.setFont(bold_font, 12)
    pdf.drawString(40, y, "1. 주요 금융·시장 지표")
    y -= 18
    pdf.setFillColor(muted)
    pdf.setFont(bold_font, 9)
    pdf.drawString(40, y, "지표")
    pdf.drawString(245, y, "기준일")
    pdf.drawRightString(410, y, "최근값")
    pdf.drawRightString(550, y, "직전 대비")
    y -= 6
    pdf.line(40, y, 555, y)
    y -= 14

    pdf.setFont(body_font, 9.5)
    for m in summary["markets"][:12]:
        pdf.setFillColor(ink)
        pdf.drawString(40, y, m["label"][:32])
        pdf.drawString(245, y, m["period"])
        pdf.drawRightString(410, y, f"{_fmt_num(m['value'])} {m['unit']}")
        delta = "—" if m["change"] is None else f"{m['change']:+.2f} {m['change_unit']}"
        pdf.drawRightString(550, y, delta)
        y -= 16

    sp = summary.get("spread")
    if sp:
        pdf.setFont(bold_font, 9.5)
        pdf.setFillColor(accent)
        pdf.drawString(40, y, sp["label"])
        pdf.drawString(245, y, sp["period"])
        pdf.drawRightString(410, y, f"{_fmt_num(sp['value_bp'])} bp")
        delta = "—" if sp["change_bp"] is None else f"{sp['change_bp']:+.2f} bp"
        pdf.drawRightString(550, y, delta)
        y -= 22

    # Mini sparkbar for recent KRW/USD if available
    krw = (summary.get("long_term") or {}).get("krw_usd")
    if krw and len(krw.get("recent") or []) >= 2 and y > 260:
        recent = krw["recent"][-8:]
        vals = [v for _, v in recent]
        lo, hi = min(vals), max(vals)
        span = (hi - lo) or 1.0
        pdf.setFillColor(accent)
        pdf.setFont(bold_font, 11)
        pdf.drawString(40, y, "최근 원·달러 매매기준율 추이")
        y -= 16
        for day_s, val in recent:
            pdf.setFillColor(ink)
            pdf.setFont(body_font, 8.5)
            pdf.drawString(40, y, day_s)
            bar_w = 40 + 260 * ((val - lo) / span)
            pdf.setFillColor(accent)
            pdf.rect(120, y - 1, bar_w, 7, fill=1, stroke=0)
            pdf.setFillColor(ink)
            pdf.drawRightString(550, y, f"{val:,.2f} 원")
            y -= 13
        y -= 10

    # Section 2: Macro
    if summary["macro"] and y > 120:
        pdf.setFillColor(accent)
        pdf.setFont(bold_font, 12)
        pdf.drawString(40, y, "2. 주요국 거시 지표 (최신 공표)")
        y -= 16
        pdf.setFont(body_font, 9)
        for m in summary["macro"]:
            if y < 60:
                break
            pdf.setFillColor(ink)
            pdf.drawString(40, y, m["label"][:32])
            pdf.drawString(245, y, m["period"])
            pdf.drawRightString(410, y, f"{_fmt_num(m['value'])} {m['unit']}"[:22])
            delta = "—" if m["change"] is None else f"{m['change']:+.2f} ({m['change_label']})"
            pdf.drawRightString(550, y, delta[:24])
            y -= 15

    pdf.setFillColor(muted)
    pdf.setFont(body_font, 8)
    pdf.drawString(40, 32, "Source: ECOS, FRED, ECB, US Treasury, TWSE, World Bank, NBS, DGBAS, IMF, OECD, BIS, BOJ")
    pdf.save()
    return True


def generate_briefing_files(
    db_path: Path,
    out_dir: Path,
    *,
    as_of: date | None = None,
    with_pdf: bool = True,
) -> dict[str, Path]:
    summary = build_summary(db_path, as_of=as_of)
    day_str = summary["as_of_kst"]
    out_dir.mkdir(parents=True, exist_ok=True)

    summary_path = out_dir / "summary.json"
    md_path = out_dir / f"briefing-{day_str}.md"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(summary), encoding="utf-8")

    outputs = {"summary": summary_path, "markdown": md_path}
    if with_pdf:
        pdf_path = out_dir / f"briefing-{day_str}.pdf"
        if render_pdf(summary, pdf_path):
            outputs["pdf"] = pdf_path
    return outputs
