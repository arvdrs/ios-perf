"""Import a BrowserStack App Performance package into our result model.

Input: the package folder or its ``.zip``. The data lives in ``report.html`` as
``window.__EMBED__={...};window.__VIDEO__=...``. Loose files next to it (``network_logs.har``,
``video.mp4``, ``diagnostic_logs.zip`` with ``syslog.txt`` and ``crashlog.zip``) become artifacts.

Where BrowserStack reports an aggregate itself we keep its value, so imported numbers match its
report exactly. Values BrowserStack does not provide (FPS over active seconds, memory growth,
p95 response time, failures) are computed from its time series. Anything it did not capture is
left ``None`` and listed in ``audits.notMeasured``, never reported as 0 or a pass.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from ios_perf.analysis.aggregate import clean, percentile, summarize
from ios_perf.analysis.frames import split_active
from ios_perf.analysis.memory import DEFAULT_WINDOW_S, growth
from ios_perf.analysis.network import (
    RequestRecord,
    records_from_har,
    records_from_rows,
    summarize_requests,
)
from ios_perf.analysis.thresholds import not_measured
from ios_perf.config import default_thresholds
from ios_perf.model import (
    AppSize,
    AppStartupTime,
    Artifacts,
    Audits,
    Availability,
    Battery,
    Conditions,
    Cpu,
    Device,
    DeviceMemory,
    DiskIO,
    Frames,
    LaunchSeries,
    Memory,
    Network,
    Package,
    Report,
    Result,
    Source,
    Stats,
    Thermal,
    Threshold,
    Tool,
)
from ios_perf.reports.result_json import write_result
from ios_perf.reports.timeseries import write_timeseries

log = logging.getLogger(__name__)

EMBED_RE = re.compile(r"window\.__EMBED__=(\{.*?\});window\.__VIDEO__", re.S)

#: BrowserStack threshold key -> our threshold key.
THRESHOLD_MAP: dict[str, str] = {
    "appStartTotalTime": "appLaunchTimeMs",
    "appStartupTime": "appLaunchTimeMs",
    "appSize": "appSizeMb",
    "slowFramePercent": "slowFramePct",
    "frozenFramePercent": "frozenFramePct",
    "cpuUsagePercentageAvg": "cpuAvgPct",
    "memoryUsageMbAvg": "memoryAvgMb",
    "diskReadMbTotal": "diskReadMbTotal",
    "diskWriteMbTotal": "diskWriteMbTotal",
    "networkReadKbTotal": "networkRxKbTotal",
    "pageLoadTime": "screenLoadTimeMs",
}

#: report section -> {our timeseries column: BrowserStack field or (field, subfield)}.
SERIES_MAP: dict[str, dict[str, str | tuple[str, str]]] = {
    "CPU": {
        "cpu_pct": "cpuUsagePercentage",
        "threads": "cpuThreads",
        "ctx_switches": "contextSwitches",
    },
    "Memory": {
        "mem_footprint_mb": "physFootprintMbIos",
        "mem_anon_mb": ("breakdownMbIos", "anonymous"),
        "mem_compressed_mb": ("breakdownMbIos", "compressed"),
        "mem_purgeable_mb": ("breakdownMbIos", "purgeable"),
        "mem_resident_mb": ("derivedMbIos", "totalRss"),
    },
    "Device Memory": {
        "dev_mem_used_mb": "occupiedMemoryMb",
        "dev_mem_free_mb": "availableMemoryMb",
    },
    "Disk IO": {"disk_read_kb": "diskReadKb", "disk_write_kb": "diskWriteKb"},
    "Frames": {"fps": "fps", "frames": "frames", "slow_frames": "jankyFrames"},
    "Network": {"net_rx_kb": "networkReadKb", "net_tx_kb": "networkWriteKb"},
    # BrowserStack reports cumulative mAh consumed by the app since the start of the session.
    "Application Battery": {"battery_mah": "batterymAh"},
    "Thermal": {"temp_c": "temperatureCelsius"},
}

#: Per-second binning: counters are summed, cumulative values keep the last, levels are averaged.
SUM_COLUMNS = frozenset(
    {"disk_read_kb", "disk_write_kb", "frames", "slow_frames", "net_rx_kb", "net_tx_kb"}
)
LAST_COLUMNS = frozenset({"ctx_switches", "battery_mah"})


class BrowserStackImportError(ValueError):
    pass


@dataclass
class ImportedRun:
    result: Result
    timeseries: pd.DataFrame
    requests: list[RequestRecord]
    #: Source files found in the package: har, video, syslog, crashlog_zip.
    files: dict[str, Path] = field(default_factory=dict)


# --------------------------------------------------------------------------- small helpers


def parse_embed(html: str) -> dict[str, Any]:
    m = EMBED_RE.search(html)
    if not m:
        raise BrowserStackImportError("report.html has no window.__EMBED__ data block")
    try:
        data: dict[str, Any] = json.loads(m.group(1))
    except json.JSONDecodeError as exc:
        raise BrowserStackImportError(f"window.__EMBED__ is not valid JSON: {exc}") from exc
    return data


def _num(v: Any) -> float | None:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _str(v: Any) -> str | None:
    return None if v is None or v == "" else str(v)


def _agg(embed: Mapping[str, Any], key: str) -> float | None:
    entry = embed.get("aggregated", {}).get(key)
    return _num(entry.get("value")) if isinstance(entry, Mapping) else None


def _section(embed: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    sec = embed.get("report", {}).get(name)
    return sec if isinstance(sec, Mapping) else {}


def _metrics(embed: Mapping[str, Any], name: str) -> list[Mapping[str, Any]]:
    ms = _section(embed, name).get("metrics")
    return [m for m in ms if isinstance(m, Mapping)] if isinstance(ms, list) else []


def _metadata(embed: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    md = _section(embed, name).get("metadata")
    return md if isinstance(md, Mapping) else {}


def _field(sample: Mapping[str, Any], spec: str | tuple[str, str]) -> float | None:
    if isinstance(spec, tuple):
        inner = sample.get(spec[0])
        return _num(inner.get(spec[1])) if isinstance(inner, Mapping) else None
    return _num(sample.get(spec))


def _agg_stats(embed: Mapping[str, Any], prefix: str) -> Stats:
    return Stats(
        avg=_agg(embed, f"{prefix}Avg"),
        p90=_agg(embed, f"{prefix}P90"),
        max=_agg(embed, f"{prefix}Max"),
    )


def _md_stats(md: Any) -> Stats:
    if not isinstance(md, Mapping):
        return Stats()
    return Stats(
        min=_num(md.get("min")),
        avg=_num(md.get("avg")),
        p90=_num(md.get("p90")),
        max=_num(md.get("max")),
    )


def _prefer(computed: Stats, reported: Stats) -> Stats:
    """Computed stats with BrowserStack's own values substituted wherever it reported one."""
    overrides = {k: v for k, v in reported.model_dump().items() if v is not None}
    return computed.model_copy(update=overrides)


def _parse_time(v: Any) -> datetime | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


def _app_size(embed: Mapping[str, Any]) -> float | None:
    size = _agg(embed, "appSize")
    return size if size is not None else _num(embed.get("report", {}).get("App size"))


def _ram_mb(embed: Mapping[str, Any]) -> float | None:
    total = _num(_metadata(embed, "Device Memory").get("deviceTotalMemoryMb"))
    if total is not None:
        return total
    m = re.match(r"\s*([\d.]+)\s*GB", str(embed.get("device", {}).get("ram") or ""), re.I)
    return float(m.group(1)) * 1024 if m else None


# --------------------------------------------------------------------------- report sections


def _startup(embed: Mapping[str, Any]) -> AppStartupTime:
    samples: dict[str, list[float]] = {"cold": [], "warm": []}
    for m in _metrics(embed, "App Startup Time"):
        kind = str(m.get("appStartType", "")).lower()
        load = _num(m.get("loadTime"))
        # BrowserStack writes loadTime 0 / type "NA" when it did not capture startup.
        if kind in samples and load is not None and load > 0:
            samples[kind].append(load)
    return AppStartupTime(
        **{
            kind: LaunchSeries(samplesMs=vals, p50=percentile(vals, 50), p90=percentile(vals, 90))
            for kind, vals in samples.items()
        }
    )


def _memory(embed: Mapping[str, Any], window: int) -> Memory:
    md = _metadata(embed, "Memory")
    breakdown: dict[str, Stats] = {}
    for group in ("breakdownMbIos", "derivedMbIos"):
        items = md.get(group)
        if isinstance(items, Mapping):
            for key, stats in items.items():
                if key != "footprint":  # same as the headline footprint
                    breakdown[key] = _md_stats(stats)
    footprint_series = [_num(m.get("physFootprintMbIos")) for m in _metrics(embed, "Memory")]
    footprint = _prefer(summarize(footprint_series), _agg_stats(embed, "physFootprintMbIos"))
    usage_series = [_num(m.get("memoryMB")) for m in _metrics(embed, "Memory")]
    usage = _prefer(summarize(usage_series), _agg_stats(embed, "memoryUsageMb"))
    return Memory(
        footprintMb=footprint,
        memoryUsageMb=usage,
        breakdown=breakdown,
        growth=growth(footprint_series, window),
    )


def _frames(embed: Mapping[str, Any]) -> Frames:
    fps = [_num(m.get("fps")) for m in _metrics(embed, "Frames")]
    if not clean(fps):
        return Frames()
    split = split_active(fps)
    slow = _agg(embed, "slowFramePercent")
    if slow is None:
        slow = _num(_metadata(embed, "Frames").get("slowFramePercent"))
    return Frames(
        fpsActive=split.active,
        fpsAll=_prefer(split.all, _agg_stats(embed, "fps")),
        activeSeconds=split.active_seconds,
        idleSeconds=split.idle_seconds,
        slowFramePct=None if slow is None else round(slow, 2),
        # BrowserStack iOS reports neither frozen frames nor hangs.
    )


def _network(embed: Mapping[str, Any], records: list[RequestRecord]) -> Network:
    summary = summarize_requests(records) if records else None
    reported_avg = _agg(embed, "averageResponseTime")
    reported_count = _agg(embed, "apiRequests")
    return Network(
        rxKbTotal=_agg(embed, "networkReadKbTotal"),
        txKbTotal=_agg(embed, "networkWriteKbTotal"),
        requests=(
            int(reported_count)
            if reported_count is not None
            else (summary.requests if summary else None)
        ),
        failed=summary.failed if summary else None,
        avgResponseMs=(
            round(reported_avg, 2)
            if reported_avg is not None
            else (summary.avg_ms if summary else None)
        ),
        p95ResponseMs=summary.p95_ms if summary else None,
    )


def _thresholds(embed: Mapping[str, Any]) -> dict[str, Threshold]:
    out = default_thresholds()
    for bs_key, t in (embed.get("threshold") or {}).items():
        key = THRESHOLD_MAP.get(bs_key)
        warn, error = _num(t.get("value")), _num(t.get("errorValue"))
        if key is None or warn is None or error is None:
            log.debug("ignoring BrowserStack threshold %s", bs_key)
            continue
        out[key] = out[key].model_copy(update={"warn": round(warn, 6), "error": round(error, 6)})
    return out


# --------------------------------------------------------------------------- timeseries


def _sum_keep_missing(s: pd.Series) -> float:
    """Sum of a bin; an all-missing bin stays missing instead of summing to 0."""
    return float(s.sum(min_count=1))


def build_timeseries(embed: Mapping[str, Any], start: datetime | None) -> pd.DataFrame:
    """Bin every BrowserStack series to 1 s rows (``ts`` is ms since session start)."""
    frames: list[pd.DataFrame] = []
    for section, columns in SERIES_MAP.items():
        rows = []
        for m in _metrics(embed, section):
            ts = _num(m.get("ts"))
            if ts is None or ts < 0:
                continue
            row: dict[str, float | None] = {"elapsed_s": float(int(ts // 1000))}
            row.update({col: _field(m, spec) for col, spec in columns.items()})
            rows.append(row)
        if not rows:
            continue
        df = pd.DataFrame(rows)
        rules: dict[str, Any] = {
            c: _sum_keep_missing if c in SUM_COLUMNS else "last" if c in LAST_COLUMNS else "mean"
            for c in columns
        }
        grouped = df.groupby("elapsed_s").agg(rules)
        frames.append(grouped)
    if not frames:
        return pd.DataFrame(columns=["elapsed_s"])
    merged = pd.concat(frames, axis=1)
    seconds = range(0, int(merged.index.max()) + 1)
    merged = merged.reindex(seconds)
    merged.index.name = "elapsed_s"
    merged = merged.reset_index()
    merged["threads"] = merged.get("threads", pd.Series(dtype=float)).round()
    if start is not None:
        start_ms = int(start.timestamp() * 1000)
        merged["ts_ms"] = start_ms + merged["elapsed_s"] * 1000
    return merged


# --------------------------------------------------------------------------- package files


def _safe_extract(zip_path: Path, dest: Path) -> None:
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            target = (dest / info.filename).resolve()
            if not target.is_relative_to(dest):
                raise BrowserStackImportError(f"unsafe path in {zip_path.name}: {info.filename}")
        zf.extractall(dest)


def _find_report(root: Path) -> Path:
    candidates = sorted(root.rglob("report.html"), key=lambda p: len(p.parts))
    if not candidates:
        raise BrowserStackImportError(f"no report.html found under {root}")
    return candidates[0]


def _collect_files(pkg_dir: Path, workdir: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    har = pkg_dir / "network_logs.har"
    video = pkg_dir / "video.mp4"
    if har.is_file():
        files["har"] = har
    if video.is_file():
        files["video"] = video
    diag_zip = pkg_dir / "diagnostic_logs.zip"
    diag_dir = pkg_dir
    if diag_zip.is_file():
        diag_dir = workdir / "diagnostic_logs"
        diag_dir.mkdir(parents=True, exist_ok=True)
        _safe_extract(diag_zip, diag_dir)
    for key, name in (
        ("syslog", "syslog.txt"),
        ("crashlog_zip", "crashlog.zip"),
        ("har", "network_logs.har"),
        ("video", "video.mp4"),
    ):
        if key not in files:
            found = sorted(diag_dir.rglob(name), key=lambda p: len(p.parts))
            if found:
                files[key] = found[0]
    return files


# --------------------------------------------------------------------------- entry points


def load_browserstack(
    src: Path, workdir: Path, memory_window_s: int = DEFAULT_WINDOW_S
) -> ImportedRun:
    """Parse a BrowserStack package (folder or zip). ``workdir`` holds anything extracted."""
    if src.is_file() and zipfile.is_zipfile(src):
        root = workdir / "package"
        root.mkdir(parents=True, exist_ok=True)
        _safe_extract(src, root)
    elif src.is_dir():
        root = src
    else:
        raise BrowserStackImportError(f"{src} is neither a folder nor a zip file")

    report_html = _find_report(root)
    embed = parse_embed(report_html.read_text(encoding="utf-8"))
    files = _collect_files(report_html.parent, workdir)

    netrows = (embed.get("__netlogs") or {}).get("rows") or []
    records = records_from_rows(netrows) if netrows else []
    if not records and "har" in files:
        records = records_from_har(files["har"])

    start, end = _parse_time(embed.get("startTime")), _parse_time(embed.get("endTime"))
    dev, pkg = embed.get("device") or {}, embed.get("package") or {}
    temps = [_num(m.get("temperatureCelsius")) for m in _metrics(embed, "Thermal")]
    temps_clean = clean(temps)
    startup = _startup(embed)
    frames = _frames(embed)
    page_load = _section(embed, "Page Load Time")
    battery_consumed = _agg(embed, "batterymAhConsumedByAppTotal")

    report = Report(
        app_size=AppSize(installedMb=_app_size(embed)),
        app_startup_time=startup,
        cpu=Cpu(
            avg=_agg(embed, "cpuUsagePercentageAvg"),
            p90=_agg(embed, "cpuUsagePercentageP90"),
            max=_agg(embed, "cpuUsagePercentageMax"),
            normalization="all-cores (BrowserStack, unconfirmed)",
            threads=_agg_stats(embed, "cpuActiveThread"),
            contextSwitches=_agg_stats(embed, "contextSwitches"),
        ),
        memory=_memory(embed, memory_window_s),
        device_memory=DeviceMemory(
            usedMb=_agg_stats(embed, "occupiedMemoryMb"),
            freeMb=_agg_stats(embed, "availableMemoryMb"),
            totalMb=_agg(embed, "deviceTotalMemoryMb"),
        ),
        disk_io=DiskIO(
            readMbTotal=_agg(embed, "diskReadMbTotal"),
            writeMbTotal=_agg(embed, "diskWriteMbTotal"),
        ),
        frames=frames,
        network=_network(embed, records),
        battery=Battery(
            consumedMah=battery_consumed,
            consumedPct=_agg(embed, "batterymAhConsumedByAppPercent"),
            appShareEstimated=True,
            fullChargeCapacityMah=_agg(embed, "applicationCurrentBatteryCapacitymAh"),
            designCapacityMah=_agg(embed, "applicationTotalBatteryCapacitymAh"),
        ),
        thermal=Thermal(
            avgC=_agg(embed, "temperatureCelsiusAvg"),
            p90C=_agg(embed, "temperatureCelsiusP90"),
            maxC=_agg(embed, "temperatureCelsiusMax"),
        ),
    )

    availability = Availability(
        startup=bool(startup.cold.samplesMs or startup.warm.samplesMs),
        frames=frames.fpsAll.avg is not None,
        network=report.network.rxKbTotal is not None,
        har="har" in files,
        battery="estimated" if battery_consumed is not None else False,
        video="video" in files,
        syslog="syslog" in files,
        crashlogs="crashlog_zip" in files,
        pageLoad=bool(page_load.get("isPageLoadDataAvailable")),
    )

    result = Result(
        tool=Tool(backend="browserstack-import"),
        name=str(embed.get("name") or "BrowserStack import"),
        mode="manual",
        startTime=start.isoformat() if start else _str(embed.get("startTime")),
        endTime=end.isoformat() if end else _str(embed.get("endTime")),
        durationS=(end - start).total_seconds() if start and end else None,
        device=Device(
            name=_str(dev.get("name")),
            model=None,  # BrowserStack gives no hardware identifier (e.g. iPhone16,2)
            osVersion=_str(dev.get("osVersion")),
            cpu=_str(dev.get("cpu")),
            ramMb=_ram_mb(embed),
            resolution=_str(dev.get("resolution")),
            udid=_str(dev.get("deviceId")),
        ),
        package=Package(
            bundleId=_str(pkg.get("bundleId")),
            name=_str(pkg.get("name")),
            version=_str(pkg.get("version")),
        ),
        conditions=Conditions(
            charging=None,
            tempStartC=temps_clean[0] if temps_clean else None,
            tempEndC=temps_clean[-1] if temps_clean else None,
            network=_str(embed.get("cellular")),
            proxy=True if "har" in files else None,
        ),
        report=report,
        threshold=_thresholds(embed),
        availability=availability,
        source=Source(
            type="browserstack",
            sessionId=_str(embed.get("uuid")),
            originalName=_str(embed.get("name")),
            audits=dict(embed.get("audits") or {}),
        ),
    )
    result.audits = Audits(notMeasured=not_measured(result))
    return ImportedRun(
        result=result,
        timeseries=build_timeseries(embed, start),
        requests=records,
        files=files,
    )


def default_output_name(result: Result) -> str:
    """``<app>_browserstack_<YYYY-MM-DD_HHMM>`` (CLAUDE.md section 6 naming)."""
    app = result.package.bundleId or result.package.name or "app"
    start = _parse_time(result.startTime) or datetime.now(UTC)
    raw = f"{app}_browserstack_{start.strftime('%Y-%m-%d_%H%M')}"
    return re.sub(r"[^A-Za-z0-9._-]+", "_", raw)


def write_package(run: ImportedRun, out_dir: Path) -> Path:
    """Write result.json, timeseries.csv and copy artifacts into ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts = Artifacts(timeseries="timeseries.csv")
    if "har" in run.files:
        shutil.copy2(run.files["har"], out_dir / "network.har")
        artifacts.har = "network.har"
    if "video" in run.files:
        shutil.copy2(run.files["video"], out_dir / "video.mp4")
        artifacts.video = "video.mp4"
    if "syslog" in run.files:
        shutil.copy2(run.files["syslog"], out_dir / "syslog.txt")
        artifacts.syslog = "syslog.txt"
    if "crashlog_zip" in run.files:
        crash_dir = out_dir / "crashlogs"
        crash_dir.mkdir(exist_ok=True)
        try:
            _safe_extract(run.files["crashlog_zip"], crash_dir)
        except zipfile.BadZipFile:
            # BrowserStack ships a 22-byte empty archive when there were no crashes.
            log.debug("crashlog.zip is empty or invalid; no crash reports")
        artifacts.crashlogs = "crashlogs/"
    run.result.artifacts = artifacts
    write_timeseries(run.timeseries, out_dir)
    write_result(run.result, out_dir)
    return out_dir


def import_browserstack(
    src: Path, out_dir: Path | None = None, results_dir: Path = Path("results")
) -> Path:
    """Convert a BrowserStack package to our result package. Returns the output folder."""
    with tempfile.TemporaryDirectory(prefix="ios-perf-bs-") as tmp:
        run = load_browserstack(src, Path(tmp))
        target = out_dir or results_dir / default_output_name(run.result)
        if target.exists() and any(target.iterdir()):
            raise BrowserStackImportError(f"output folder {target} already exists and is not empty")
        write_package(run, target)
    log.info(
        "imported %s: %d requests, %d timeseries rows",
        src.name,
        len(run.requests),
        len(run.timeseries),
    )
    return target
