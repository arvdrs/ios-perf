"""Render ``report.html``: one self-contained file (CSS, JS, data and Chart.js inline).

Only the video is referenced as a sibling file. Nothing is loaded from the network.
"""

from __future__ import annotations

import math
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

import pandas as pd
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import Markup, escape

from ios_perf.analysis.compare import SAME_WITHIN_PCT
from ios_perf.reports.context import NOT_MEASURED, ReportContext, fmt_bytes, fmt_clock, fmt_num

FILENAME = "report.html"
_PKG = files("ios_perf.reports")

#: Chart cards in display order. ``series[].key`` refers to ReportContext.chart.
CHART_SPECS: tuple[dict[str, Any], ...] = (
    {"id": "cpu", "title": "App CPU", "unit": "%",
     "series": [{"key": "cpu", "label": "CPU", "var": "--series-1"}]},
    {"id": "memory", "title": "Memory (physFootprint)", "unit": "MB", "sub": "MB",
     "series": [{"key": "memory", "label": "Footprint", "var": "--series-1"}]},
    {"id": "fps", "title": "Frames per second", "unit": "fps",
     "sub": "Idle seconds show as 0; the headline FPS leaves them out",
     "series": [{"key": "fps", "label": "FPS", "var": "--series-1"}]},
    {"id": "network", "title": "Network", "unit": "KB", "sub": "KB per second",
     "series": [{"key": "netRx", "label": "Download", "var": "--series-1"},
                {"key": "netTx", "label": "Upload", "var": "--series-2"}]},
    {"id": "temp", "title": "Temperature", "unit": "°C", "sub": "°C (battery sensor)",
     "series": [{"key": "temp", "label": "Temperature", "var": "--series-1"}]},
    {"id": "energy", "title": "Energy impact (app)", "unit": "",
     "sub": "Xcode's energy-impact score per second, not mAh",
     "series": [{"key": "energy", "label": "Total", "var": "--series-1"},
                {"key": "energyDisplay", "label": "Display", "var": "--series-4"},
                {"key": "energyCpu", "label": "CPU", "var": "--series-2"},
                {"key": "energyNet", "label": "Network", "var": "--series-3"}]},
    {"id": "battery", "title": "Battery consumed", "unit": "mAh",
     "sub": "mAh since the run started",
     "series": [{"key": "battery", "label": "Consumed", "var": "--series-1"}]},
)  # fmt: skip

#: (label, timeseries column, aggregation) for the 10-second data table.
TABLE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("CPU %", "cpu_pct", "mean"),
    ("Memory MB", "mem_footprint_mb", "mean"),
    ("FPS", "fps", "mean"),
    ("Down KB", "net_rx_kb", "sum"),
    ("Up KB", "net_tx_kb", "sum"),
    ("Temp °C", "temp_c", "mean"),
    ("Energy", "energy", "mean"),
    ("Battery mAh", "battery_mah", "max"),
)


def _num(value: Any, digits: int = 2, unit: str = "") -> str:
    return fmt_num(value, digits, unit)


def _nm(text: str) -> Markup:
    """Render "Not measured" visibly as missing data."""
    if text == NOT_MEASURED:
        return Markup('<span class="nm">Not measured</span>')
    return Markup(escape(text))


def _dash(text: str) -> str:
    return "–" if text == NOT_MEASURED else text


def _unknown(text: str) -> str:
    return "Unknown" if text == NOT_MEASURED else text


def _runclock(started: str | None, start: datetime | None) -> str:
    if not started or start is None:
        return "–"
    try:
        t = datetime.fromisoformat(started.replace("Z", "+00:00"))
    except ValueError:
        return "–"
    if t.tzinfo is None and start.tzinfo is not None:
        t = t.replace(tzinfo=start.tzinfo)
    return fmt_clock((t - start).total_seconds())


def _environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(_PKG / "templates")),
        autoescape=select_autoescape(["html", "j2"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(
        num=_num,
        nm=_nm,
        dash=_dash,
        unknown=_unknown,
        clock=fmt_clock,
        bytes=fmt_bytes,
        runclock=_runclock,
    )
    return env


def _chart_cards(ctx: ReportContext) -> list[dict[str, Any]]:
    cards = []
    for spec in CHART_SPECS:
        available = any(ctx.chart.get(s["key"]) for s in spec["series"])
        sub = spec.get("sub", spec["unit"])
        if spec["id"] == "cpu":
            sub = f"% of CPU, normalization: {ctx.result.report.cpu.normalization}"
        cards.append(
            {
                **spec,
                "sub": sub,
                "available": available,
                "legend": spec["series"] if len(spec["series"]) > 1 else [],
                # Bridge short sampling gaps; slow sensors (battery, temperature) sample ~2 s.
                "spanGaps": 5 if spec["id"] in ("temp", "battery") else 3,
            }
        )
    return cards


def _data_table(df: pd.DataFrame, bucket_s: int = 10) -> dict[str, Any]:
    if "elapsed_s" not in df.columns or df.empty:
        return {"columns": [c[0] for c in TABLE_COLUMNS], "rows": []}
    secs = pd.to_numeric(df["elapsed_s"])
    groups = df.groupby((secs // bucket_s) * bucket_s)
    rows = []
    for start, g in groups:
        row: list[float | None] = [float(start)]
        for _label, col, how in TABLE_COLUMNS:
            if col not in g.columns:
                row.append(None)
                continue
            values = pd.to_numeric(g[col]).astype("float64").dropna()
            if values.empty:
                row.append(None)
            else:
                v = float(getattr(values, how)())
                row.append(None if math.isnan(v) else v)
        rows.append(row)
    return {"columns": [c[0] for c in TABLE_COLUMNS], "rows": rows}


def _availability(ctx: ReportContext) -> list[tuple[str, bool | str]]:
    a = ctx.result.availability
    return [
        ("App launch timing", a.startup),
        ("Frames / FPS", a.frames),
        ("Network totals", a.network),
        ("HAR (requests)", a.har),
        ("Battery", a.battery),
        ("Energy impact", a.energy),
        ("Video", a.video),
        ("Device log", a.syslog),
        ("Crash reports", a.crashlogs),
        ("Screen load time", a.pageLoad),
    ]


def render_html(ctx: ReportContext) -> str:
    env = _environment()
    template = env.get_template("report.html.j2")
    chartjs = (_PKG / "vendor" / "chart.umd.min.js").read_text(encoding="utf-8")
    cards = _chart_cards(ctx)
    launch_row = next((a for a in ctx.audits if a.key == "appLaunchTimeMs"), None)
    start = None
    if ctx.result.startTime:
        try:
            start = datetime.fromisoformat(ctx.result.startTime.replace("Z", "+00:00"))
        except ValueError:
            start = None
    payload = {
        "chart": ctx.chart,
        "charts": [
            {k: c[k] for k in ("id", "unit", "series", "available", "spanGaps")} for c in cards
        ],
        "steps": [{"name": s.name, "startS": s.startS} for s in ctx.steps],
        "videoOffsetS": ctx.result.artifacts.videoOffsetS,
    }
    return template.render(
        ctx=ctx,
        charts=cards,
        table=_data_table(ctx.timeseries),
        availability=_availability(ctx),
        launch_status=launch_row.status if launch_row else "not_measured",
        start=start,
        same_within=SAME_WITHIN_PCT,
        payload=payload,
        chartjs=Markup(chartjs),
    )


def write_html(ctx: ReportContext, out_dir: Path) -> Path:
    path = out_dir / FILENAME
    path.write_text(render_html(ctx), encoding="utf-8")
    return path
