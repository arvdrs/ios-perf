"""Everything a report needs, gathered once from a result package.

``report.html`` and ``summary.docx`` both render from :class:`ReportContext`, so their numbers
and wording always agree.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from ios_perf.analysis.aggregate import request_offsets, step_metrics
from ios_perf.analysis.compare import ComparisonRow, compare
from ios_perf.analysis.diagnostics import Diagnostics, analyze
from ios_perf.analysis.network import NetworkDetail, RequestRecord, network_detail, records_from_har
from ios_perf.analysis.thresholds import AuditRow, audit_rows, evaluate
from ios_perf.model import Result, Step, Threshold
from ios_perf.reports.definitions import METRIC_DEFINITIONS
from ios_perf.reports.result_json import read_result
from ios_perf.reports.timeseries import FILENAME as TIMESERIES_FILE
from ios_perf.reports.timeseries import read_timeseries

NOT_MEASURED = "Not measured"

#: timeseries column -> chart key. One measure per chart (never two y-scales).
CHART_COLUMNS: dict[str, str] = {
    "cpu_pct": "cpu",
    "mem_footprint_mb": "memory",
    "fps": "fps",
    "slow_frames": "slowFrames",
    "dev_mem_used_mb": "devMem",
    "disk_read_kb": "diskRead",
    "disk_write_kb": "diskWrite",
    "net_rx_kb": "netRx",
    "net_tx_kb": "netTx",
    "temp_c": "temp",
    "battery_mah": "battery",
    "energy": "energy",
    "energy_cpu": "energyCpu",
    "energy_net": "energyNet",
    "energy_display": "energyDisplay",
}


# --------------------------------------------------------------------------- formatting


def count(n: int, word: str, words: str | None = None) -> str:
    """ "1 request", "2 requests", "1,200 requests": the noun agrees with the number."""
    return f"{n:,} {word if n == 1 else (words or word + 's')}"


def fmt_num(value: float | int | None, digits: int = 2, unit: str = "") -> str:
    """Number with thousands separators; ``None`` -> "Not measured"."""
    if value is None or math.isnan(float(value)):
        return NOT_MEASURED
    v = float(value)
    text = f"{int(v):,}" if v.is_integer() else f"{v:,.{digits}f}"
    if not unit:
        return text
    return f"{text}{unit}" if unit == "%" else f"{text} {unit}"


def fmt_clock(seconds: float | None) -> str:
    """Run time as m:ss (or h:mm:ss)."""
    if seconds is None:
        return NOT_MEASURED
    s = round(seconds)
    sign = "-" if s < 0 else ""
    s = abs(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{sign}{h}:{m:02d}:{sec:02d}" if h else f"{sign}{m}:{sec:02d}"


def fmt_bytes(n: int | None) -> str:
    if n is None:
        return NOT_MEASURED
    if n >= 1_000_000:
        return f"{n / 1_000_000:,.2f} MB"
    if n >= 1000:
        return f"{n / 1000:,.1f} KB"
    return f"{n} B"


# --------------------------------------------------------------------------- context


@dataclass
class Header:
    app: str
    bundle_id: str | None
    version: str | None
    build: str | None
    device: str | None
    os_version: str | None
    date: str | None
    duration: str
    mode: str
    tool: str
    source: str | None


@dataclass
class ReportContext:
    result: Result
    header: Header
    audits: list[AuditRow]
    steps: list[Step]
    timeseries: pd.DataFrame
    chart: dict[str, Any]
    requests: list[RequestRecord]
    network: NetworkDetail | None
    diagnostics: Diagnostics
    results_dir: Path
    definitions: tuple[tuple[str, str], ...] = METRIC_DEFINITIONS
    comparison: list[ComparisonRow] = field(default_factory=list)
    baseline_name: str | None = None
    #: Plain-language findings, most important first (filled by narrative.build).
    top_issues: list[str] = field(default_factory=list)
    conclusion: list[str] = field(default_factory=list)
    behaviour: list[str] = field(default_factory=list)
    diagnostics_text: list[str] = field(default_factory=list)
    network_text: list[str] = field(default_factory=list)

    @property
    def battery_measured(self) -> bool:
        """Battery drain was measured (phone unplugged, or an imported BrowserStack run).

        Our runs are on USB, which always charges the iPhone, so the battery figure, its chart,
        its table column and its definition are left out of the report then (decided
        2026-12-17); Energy impact is the per-app power measure."""
        return self.result.report.battery.consumedMah is not None

    @property
    def metric_definitions(self) -> tuple[tuple[str, str], ...]:
        """The definitions shown in the report: only those of what it shows."""
        if self.battery_measured:
            return self.definitions
        return tuple(d for d in self.definitions if d[0] != "Battery consumed")

    @property
    def counts(self) -> dict[str, int]:
        c = {"pass": 0, "warn": 0, "fail": 0, "not_measured": 0}
        for row in self.audits:
            c[row.status] += 1
        return c


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _chart_data(df: pd.DataFrame) -> dict[str, Any]:
    def series(col: str) -> list[float | None]:
        if col not in df.columns:
            return []
        values = pd.to_numeric(df[col]).astype("float64")
        return [None if math.isnan(v) else round(float(v), 3) for v in values]

    data: dict[str, Any] = {"t": series("elapsed_s")}
    for col, key in CHART_COLUMNS.items():
        values = series(col)
        data[key] = values if any(v is not None for v in values) else []
    return data


def _header(r: Result) -> Header:
    start = _parse_time(r.startTime)
    return Header(
        app=r.package.name or r.package.bundleId or "Unknown app",
        bundle_id=r.package.bundleId,
        version=r.package.version,
        build=r.package.build,
        device=r.device.name or r.device.model,
        os_version=r.device.osVersion,
        date=start.strftime("%d %b %Y, %H:%M UTC") if start else None,
        duration=fmt_clock(r.durationS),
        mode=r.mode,
        tool=f"{r.tool.name} {r.tool.version} ({r.tool.backend})",
        source=(
            f"Imported from {r.source.type}"
            + (f" (session {r.source.sessionId})" if r.source.sessionId else "")
            if r.source
            else None
        ),
    )


def load_requests(results_dir: Path, result: Result) -> list[RequestRecord]:
    if result.artifacts.har and (results_dir / result.artifacts.har).is_file():
        return records_from_har(results_dir / result.artifacts.har)
    return []


def build_context(
    results_dir: Path,
    baseline_dir: Path | None = None,
    thresholds: dict[str, Threshold] | None = None,
) -> ReportContext:
    """Load a result package and compute everything the reports show.

    Re-evaluates audits and per-step metrics so a rebuilt report reflects the current
    thresholds and analysis code.
    """
    from ios_perf.reports import narrative

    result = read_result(results_dir)
    if thresholds is not None:
        result.threshold = dict(thresholds)
    df = (
        read_timeseries(results_dir)
        if (results_dir / TIMESERIES_FILE).is_file()
        else pd.DataFrame(columns=["elapsed_s"])
    )
    requests = load_requests(results_dir, result)
    start = _parse_time(result.startTime)
    if result.steps:
        offsets = request_offsets((r.started for r in requests), start)
        result.steps = step_metrics(df, result.steps, offsets, result.durationS)
    result.audits = evaluate(result)

    crash_dir = results_dir / result.artifacts.crashlogs if result.artifacts.crashlogs else None
    syslog = results_dir / result.artifacts.syslog if result.artifacts.syslog else None
    diagnostics = analyze(syslog, crash_dir, bundle_id=result.package.bundleId, run_start=start)

    ctx = ReportContext(
        result=result,
        header=_header(result),
        audits=audit_rows(result),
        steps=result.steps,
        timeseries=df,
        chart=_chart_data(df),
        requests=requests,
        network=network_detail(requests) if requests else None,
        diagnostics=diagnostics,
        results_dir=results_dir,
    )
    if baseline_dir is not None:
        baseline = read_result(baseline_dir)
        ctx.comparison = compare(result, baseline)
        ctx.baseline_name = baseline.name
    narrative.build(ctx)
    return ctx
