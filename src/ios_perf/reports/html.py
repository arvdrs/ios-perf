"""Render ``report.html``: one self-contained file (CSS, JS, data and Chart.js inline).

Only the video is referenced as a sibling file. Nothing is loaded from the network.
"""

from __future__ import annotations

import base64
import math
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import pandas as pd
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import Markup, escape

from ios_perf.analysis.compare import SAME_WITHIN_PCT
from ios_perf.reports.context import NOT_MEASURED, ReportContext, fmt_bytes, fmt_clock, fmt_num
from ios_perf.reports.headlines import TITLES, availability_rows, build_headlines

FILENAME = "report.html"
#: Videos up to this size are stored inside report.html (base64), so the report plays its video
#: wherever it is opened. Bigger ones stay a sibling file, to keep the report light.
EMBED_VIDEO_MAX_BYTES = 25 * 1024 * 1024
_PKG = files("ios_perf.reports")

#: Charts, by id; each sits in its metric's section. ``series[].key`` refers to ReportContext.chart.
CHART_SPECS: tuple[dict[str, Any], ...] = (
    {"id": "fps", "unit": "fps", "sub": "Frames per second (idle seconds show as 0)",
     "series": [{"key": "fps", "label": "Frames per second", "var": "--series-1"},
                {"key": "slowFrames", "label": "Slow frames / second", "var": "--series-2"}]},
    {"id": "memory", "unit": "MB", "sub": "MB (physFootprint)",
     "series": [{"key": "memory", "label": "Memory", "var": "--series-1"}]},
    {"id": "cpu", "unit": "%",
     "series": [{"key": "cpu", "label": "CPU", "var": "--series-3"}]},
    {"id": "devmem", "unit": "MB", "sub": "MB",
     "series": [{"key": "devMem", "label": "Occupied memory", "var": "--series-2"}]},
    {"id": "temp", "unit": "°C", "sub": "°C (battery sensor)",
     "series": [{"key": "temp", "label": "Battery", "var": "--series-5"}]},
    {"id": "battery", "unit": "mAh", "sub": "mAh consumed since the run started",
     "series": [{"key": "battery", "label": "Battery usage", "var": "--series-3"}]},
    {"id": "energy", "unit": "", "sub": "Energy-impact score per second (not mAh)",
     "series": [{"key": "energy", "label": "Total", "var": "--series-1"},
                {"key": "energyDisplay", "label": "Display", "var": "--series-4"},
                {"key": "energyCpu", "label": "CPU", "var": "--series-2"},
                {"key": "energyNet", "label": "Network", "var": "--series-3"}]},
    {"id": "disk", "unit": "KB", "sub": "KB per second",
     "series": [{"key": "diskRead", "label": "Disk read", "var": "--series-3"},
                {"key": "diskWrite", "label": "Disk write", "var": "--series-5"}]},
    {"id": "network", "unit": "KB", "sub": "KB per second",
     "series": [{"key": "netTx", "label": "Data upload", "var": "--series-3"},
                {"key": "netRx", "label": "Data download", "var": "--series-5"}]},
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
        empty = NOT_MEASURED
        if spec["id"] == "cpu":
            sub = f"% of CPU ({ctx.result.report.cpu.normalization})"
        if spec["id"] == "battery" and ctx.result.conditions.charging:
            # On USB the gauge shows the charger and the whole phone, not the app: its line would
            # contradict the "not measured" beside it. The series stays in timeseries.csv.
            available = False
            empty = "Not measured: the phone was on USB power. See Energy impact below."
        cards.append(
            {
                **spec,
                "sub": sub,
                "empty": empty,
                "available": available,
                "legend": spec["series"],
                # Bridge short sampling gaps; slow sensors (battery, temperature) sample ~2 s.
                "spanGaps": 5 if spec["id"] in ("temp", "battery") else 3,
            }
        )
    return cards


def _mime_type(mime: str | None) -> str:
    """ "application/json; charset=utf-8" -> "json" (BrowserStack's request-type labels)."""
    if not mime:
        return ""
    sub = mime.split(";")[0].strip().lower().split("/")[-1]
    return sub[2:] if sub.startswith("x-") else sub


def _request_name(url: str) -> str:
    """Last path segment, or the host for "/". Never the query string (it can carry tokens)."""
    parts = urlsplit(url)
    segment = parts.path.rstrip("/").rsplit("/", 1)[-1]
    return unquote(segment) or parts.hostname or url.split("?")[0]


def _request_rows(ctx: ReportContext, start: datetime | None) -> list[dict[str, Any]]:
    """Requests for the network log table (compact keys; URLs without query strings)."""
    rows = []
    for q in ctx.requests:
        at = None
        if q.started and start is not None:
            try:
                t = datetime.fromisoformat(q.started.replace("Z", "+00:00"))
                if t.tzinfo is None and start.tzinfo is not None:
                    t = t.replace(tzinfo=start.tzinfo)
                at = round((t - start).total_seconds(), 2)
            except ValueError:
                at = None
        rows.append(
            {
                "n": _request_name(q.url),
                "p": q.path,
                "m": q.method,
                "h": q.host,
                "sec": q.url.lower().startswith("https:") or q.method == "CONNECT",
                "s": q.status,
                "t": _mime_type(q.mime_type),
                "b": q.response_bytes,
                "d": None if q.time_ms is None else round(q.time_ms, 1),
                "at": at,
                "f": q.failed,
            }
        )
    return rows


def _data_table(df: pd.DataFrame, bucket_s: int = 10, charging: bool = False) -> dict[str, Any]:
    if charging and "battery_mah" in df.columns:
        df = df.drop(columns="battery_mah")  # not valid on USB power: shown as "–"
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


def _embedded_video(ctx: ReportContext) -> tuple[str, str]:
    """(base64, MIME type) of the run's video when it is small enough to embed, else ("", "")."""
    name = ctx.result.artifacts.video
    if not (ctx.result.availability.video and name):
        return "", ""
    path = ctx.results_dir / name
    try:
        if not path.is_file() or path.stat().st_size > EMBED_VIDEO_MAX_BYTES:
            return "", ""
        data = path.read_bytes()
    except OSError:
        return "", ""
    kind = {".webm": "video/webm", ".mov": "video/quicktime"}.get(path.suffix.lower(), "video/mp4")
    return base64.b64encode(data).decode("ascii"), kind


def render_html(ctx: ReportContext, embed_video: bool = True) -> str:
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
    requests = _request_rows(ctx, start)
    t = ctx.chart.get("t") or []
    payload = {
        "chart": ctx.chart,
        "charts": [
            {k: c[k] for k in ("id", "unit", "series", "available", "spanGaps")} for c in cards
        ],
        "steps": [{"name": s.name, "startS": s.startS} for s in ctx.steps],
        "videoOffsetS": ctx.result.artifacts.videoOffsetS,
        "durationS": max([*t[-1:], ctx.result.durationS or 0]),
        "requests": requests,
        "slowMs": ctx.network.slow_threshold_ms if ctx.network else None,
    }
    types = sorted({str(q["t"]) for q in requests if q["t"]})
    video_b64, video_type = _embedded_video(ctx) if embed_video else ("", "")
    return template.render(
        ctx=ctx,
        charts={c["id"]: c for c in cards},
        audit={a.key: a for a in ctx.audits},
        defs=dict(ctx.definitions),
        request_types=types,
        video_b64=video_b64,
        video_type=video_type,
        heads=build_headlines(ctx),
        titles=TITLES,
        table=_data_table(ctx.timeseries, charging=bool(ctx.result.conditions.charging)),
        availability=availability_rows(ctx),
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
