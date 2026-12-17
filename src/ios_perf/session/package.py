"""Turn a `Capture` into a result package: timeseries.csv, result.json, capture.json, reports."""

from __future__ import annotations

import json
import logging
import re
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import pandas as pd

from ios_perf.analysis.aggregate import report_from_timeseries, request_offsets, step_metrics
from ios_perf.analysis.binning import coverage
from ios_perf.analysis.network import RequestRecord, records_from_har, summarize_requests
from ios_perf.analysis.thresholds import evaluate
from ios_perf.app.launch import LaunchKind
from ios_perf.capture.crashlogs import CRASHLOGS_DIR
from ios_perf.capture.har_proxy import HAR_FILE
from ios_perf.capture.syslog import SYSLOG_FILE
from ios_perf.capture.video import VIDEO_FILE
from ios_perf.collectors.energy import COLUMNS as COLUMNS_ENERGY
from ios_perf.config import default_thresholds
from ios_perf.model import (
    Artifacts,
    Availability,
    Conditions,
    Device,
    Package,
    Result,
    Threshold,
    Tool,
)
from ios_perf.reports.result_json import write_result
from ios_perf.reports.timeseries import normalize, write_timeseries
from ios_perf.session.capture import Capture, collector_columns

log = logging.getLogger(__name__)

CAPTURE_FILE = "capture.json"
#: Coverage target from milestone M4: no gap longer than this in any collected column.
MAX_GAP_S = 2


def output_name(bundle_id: str, name: str, start: datetime) -> str:
    """``<app>_<name>_<YYYY-MM-DD_HHMM>`` (CLAUDE.md section 6), safe as a folder name."""
    raw = f"{bundle_id}_{name}_{start.astimezone().strftime('%Y-%m-%d_%H%M')}"
    return re.sub(r"[^A-Za-z0-9._-]+", "_", raw)


def _backend() -> str:
    return (
        "linux"
        if sys.platform.startswith("linux")
        else "macos" if sys.platform == "darwin" else sys.platform
    )


def _apply_artifacts(capture: Capture, result: Result) -> list[RequestRecord]:
    """Link the M7 artifacts that were captured; returns the HAR's request records."""
    art = capture.artifacts
    if art is None:
        return []
    a, avail = result.artifacts, result.availability
    if art.syslog_ok:
        a.syslog, avail.syslog = SYSLOG_FILE, True
    if art.crashlogs_ok:
        a.crashlogs, avail.crashlogs = f"{CRASHLOGS_DIR}/", True
    if art.video_ok:
        a.video, avail.video = VIDEO_FILE, True
        a.videoOffsetS = art.video_offset_s
    if art.har is not None:
        result.conditions.proxy = True
    if not art.har_ok or art.har is None:
        return []
    a.har, avail.har = HAR_FILE, True
    records = records_from_har(art.har.path)
    summary = summarize_requests(records)
    net = result.report.network
    net.requests, net.failed = summary.requests, summary.failed
    net.avgResponseMs, net.p95ResponseMs = summary.avg_ms, summary.p95_ms
    return records


def build_result(
    capture: Capture,
    df: pd.DataFrame,
    name: str,
    memory_window_s: int = 60,
    thresholds: dict[str, Threshold] | None = None,
) -> Result:
    report = report_from_timeseries(df, memory_window_s)
    report.app_size.installedMb = capture.app.installed_mb
    report.app_size.appMb = capture.app.app_mb
    report.app_size.dataMb = capture.app.data_mb
    if capture.launches is not None:
        report.app_startup_time.cold = capture.launches.series(LaunchKind.COLD)
        report.app_startup_time.warm = capture.launches.series(LaunchKind.WARM)
    report.cpu.normalization = "per-core"  # sysmontap cpuUsage: 100 = one core fully busy
    first, last = capture.battery_first, capture.battery_last
    if first is not None:
        report.battery.fullChargeCapacityMah = first.full_charge_mah
        report.battery.designCapacityMah = first.design_mah
    if capture.charging_seen:
        # Δ mAh while plugged in measures charging, not consumption.
        report.battery.consumedMah = None
        report.battery.consumedPct = None
    end = capture.end or capture.start
    d = capture.device
    has = {col: bool(df[col].notna().any()) if col in df.columns else False for col in df.columns}
    battery_ok = has.get("battery_mah", False) and not capture.charging_seen
    result = Result(
        tool=Tool(backend=_backend()),
        name=name,
        mode="manual",
        startTime=capture.start.isoformat(),
        endTime=end.isoformat(),
        durationS=round((end - capture.start).total_seconds(), 1),
        device=Device(
            name=d.name,
            model=d.product_type,
            osVersion=d.ios_version,
            cpu=f"{capture.cpu_count} cores" if capture.cpu_count else None,
            ramMb=capture.device_memory_total_mb,
            udid=d.udid,
        ),
        package=Package(
            bundleId=capture.app.bundle_id,
            name=capture.app.name,
            version=capture.app.version,
            build=capture.app.build,
        ),
        conditions=Conditions(
            charging=capture.charging_seen if first is not None else None,
            tempStartC=first.temp_c if first else None,
            tempEndC=last.temp_c if last else None,
            proxy=False,
        ),
        report=report,
        availability=Availability(
            startup=bool(report.app_startup_time.cold.samplesMs),
            frames=has.get("fps", False),
            network=has.get("net_rx_kb", False),
            har=False,
            battery="estimated" if battery_ok else False,
            energy=has.get("energy", False),
        ),
        artifacts=Artifacts(timeseries="timeseries.csv"),
    )
    records = _apply_artifacts(capture, result)
    result.threshold = dict(thresholds) if thresholds is not None else default_thresholds()
    if capture.steps.marks:
        offsets = request_offsets([r.started for r in records], capture.start)
        result.steps = step_metrics(
            df, capture.steps.to_steps(result.durationS), offsets, result.durationS
        )
    result.audits = evaluate(result)
    return result


#: Columns that describe the app process: they can only be filled while the app is running.
APP_COLUMNS = frozenset(
    {
        "cpu_pct",
        "threads",
        "ctx_switches",
        "mem_footprint_mb",
        "mem_anon_mb",
        "mem_compressed_mb",
        "mem_purgeable_mb",
        "mem_resident_mb",
        "disk_read_kb",
        "disk_write_kb",
        "net_rx_kb",
        "net_tx_kb",
        *COLUMNS_ENERGY,
    }
)


def _intervals(mask: list[bool], value: bool) -> list[list[int]]:
    """[from_s, to_s) runs of seconds where mask == value."""
    out: list[list[int]] = []
    for i, m in enumerate(mask):
        if m == value:
            if out and out[-1][1] == i:
                out[-1][1] = i + 1
            else:
                out.append([i, i + 1])
    return out


def capture_summary(capture: Capture, df: pd.DataFrame) -> dict[str, object]:
    """What was collected and how completely: written to capture.json and logged.

    App columns are judged only over the seconds the app was running: a quit app is not a gap.
    """
    running = capture.app_running(len(df))
    app_df = df[pd.Series(running, index=df.index, dtype=bool)] if len(df) else df
    per_collector = {}
    for collector, columns in collector_columns().items():
        cov = [
            *coverage(app_df, [c for c in columns if c in APP_COLUMNS]),
            *coverage(df, [c for c in columns if c not in APP_COLUMNS]),
        ]
        per_collector[collector] = {
            "error": capture.errors.get(collector),
            "columns": {
                c.column: {"seconds": c.seconds, "of": c.total, "maxGapS": c.max_gap_s} for c in cov
            },
        }
    return {
        "seconds": len(df),
        "appRunningS": int(sum(running)),
        "appNotRunning": _intervals(running, False),
        "app": asdict(capture.app),
        "pid": capture.process.pid,
        "pidChanges": capture.process.pid_changes,
        "launchedApp": capture.launched_app,
        "chargingSeen": capture.charging_seen,
        "steps": [{"name": m.name, "startS": m.t} for m in capture.steps.marks],
        "launches": capture.launches.summary() if capture.launches is not None else None,
        "artifacts": capture.artifacts.summary() if capture.artifacts is not None else None,
        "frameTrace": capture.frame_trace,
        "journeyMissing": [
            n for n in capture.journey_steps if n not in {m.name for m in capture.steps.marks}
        ],
        "collectors": per_collector,
    }


def write_package(
    capture: Capture,
    out_dir: Path,
    name: str,
    memory_window_s: int = 60,
    thresholds: dict[str, Threshold] | None = None,
    reports: bool = True,
) -> Result:
    df = normalize(capture.timeseries())
    write_timeseries(df, out_dir)
    result = build_result(capture, df, name, memory_window_s, thresholds)
    write_result(result, out_dir)
    summary = capture_summary(capture, df)
    (out_dir / CAPTURE_FILE).write_text(json.dumps(summary, indent=2, default=str) + "\n")
    log_coverage(summary)
    missing = summary["journeyMissing"]
    if isinstance(missing, list) and missing:
        log.warning("journey steps never marked: %s", ", ".join(missing))
    if reports:
        from ios_perf.reports.build import build_reports

        build_reports(out_dir, thresholds=thresholds)
    return result


def log_coverage(summary: dict[str, object]) -> None:
    collectors = summary["collectors"]
    assert isinstance(collectors, dict)
    log.info("captured %s s (app running %s s)", summary["seconds"], summary["appRunningS"])
    not_running = summary["appNotRunning"]
    if isinstance(not_running, list) and not_running:
        spans = ", ".join(f"{a // 60}:{a % 60:02d}–{b // 60}:{b % 60:02d}" for a, b in not_running)
        log.warning("  the app was not running during %s: no app metrics there", spans)
    for name, data in collectors.items():
        cols = data["columns"]
        worst = max((v["maxGapS"] for v in cols.values()), default=0)
        filled = min((v["seconds"] for v in cols.values()), default=0)
        status = "ok" if worst <= MAX_GAP_S else f"gap {worst} s"
        extra = f"; last error: {data['error']}" if data["error"] else ""
        log.info("  %-8s %s s with data, %s%s", name, filled, status, extra)
