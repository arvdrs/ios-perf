"""Aggregation: summary statistics, the overall report from a timeseries, and per-step results.

Missing values (None / NaN) are dropped, never zero-filled.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from ios_perf.model import (
    Battery,
    Cpu,
    DeviceMemory,
    DiskIO,
    Energy,
    Frames,
    Memory,
    Network,
    Report,
    Stats,
    Step,
    Thermal,
)


def clean(values: Iterable[float | int | None]) -> list[float]:
    """Drop None and NaN (including pandas NA), convert to float."""
    out: list[float] = []
    for v in values:
        if v is None or pd.isna(v):
            continue
        f = float(v)
        if not math.isnan(f):
            out.append(f)
    return out


def percentile(values: Iterable[float | int | None], q: float) -> float | None:
    data = clean(values)
    if not data:
        return None
    return round(float(np.percentile(data, q)), 2)


def summarize(values: Iterable[float | int | None]) -> Stats:
    """min / avg / p10 / p50 / p90 / p95 / max, rounded to 2 decimals; empty input -> all None."""
    data = clean(values)
    if not data:
        return Stats()
    arr = np.asarray(data, dtype=float)
    p10, p50, p90, p95 = (float(x) for x in np.percentile(arr, [10, 50, 90, 95]))
    return Stats(
        min=round(float(arr.min()), 2),
        avg=round(float(arr.mean()), 2),
        p10=round(p10, 2),
        p50=round(p50, 2),
        p90=round(p90, 2),
        p95=round(p95, 2),
        max=round(float(arr.max()), 2),
    )


def total(values: Iterable[float | int | None], divisor: float = 1.0) -> float | None:
    data = clean(values)
    return round(sum(data) / divisor, 2) if data else None


def _col(df: pd.DataFrame, name: str) -> list[float]:
    return clean(df[name]) if name in df.columns else []


def _last(df: pd.DataFrame, name: str) -> float | None:
    data = _col(df, name)
    return round(data[-1], 2) if data else None


def slow_frame_pct(df: pd.DataFrame) -> float | None:
    """Slow frames / frames over active seconds (fps >= 1), in percent."""
    from ios_perf.analysis.frames import ACTIVE_MIN_FPS

    if not {"fps", "frames", "slow_frames"} <= set(df.columns):
        return None
    active = df[pd.to_numeric(df["fps"]) >= ACTIVE_MIN_FPS]
    frames = total(active["frames"])
    slow = total(active["slow_frames"])
    if not frames or slow is None:
        return None
    return round(slow / frames * 100, 2)


#: breakdown name -> timeseries column of the energy gauge.
ENERGY_SOURCES: tuple[tuple[str, str], ...] = (
    ("cpu", "energy_cpu"),
    ("gpu", "energy_gpu"),
    ("display", "energy_display"),
    ("network", "energy_net"),
    ("location", "energy_location"),
    ("overhead", "energy_overhead"),
)


def energy(df: pd.DataFrame) -> Energy:
    """Xcode energy-impact score: stats of the total, average per source."""
    breakdown = {}
    for name, col in ENERGY_SOURCES:
        avg = summarize(_col(df, col)).avg
        if avg is not None:
            breakdown[name] = avg
    return Energy(impact=summarize(_col(df, "energy")), breakdown=breakdown)


@dataclass(frozen=True)
class Freezes:
    """Frozen frames and hangs seen while a finger moved; all None when no drag was recorded."""

    frozen: int | None
    frozen_pct: float | None
    hangs: int | None
    drag_s: float | None


def freezes(df: pd.DataFrame) -> Freezes:
    """Frozen frames (count, % of all frames) and hangs over the rows of `df`.

    They can only be seen while a finger moves on the screen, so with no drag time (or no frame
    trace) they are not measured. ``drag_s`` is 0 when the trace ran but nobody dragged.
    """
    drag = total(_col(df, "drag_s"))
    if not drag:
        return Freezes(None, None, None, drag)
    frozen = int(total(_col(df, "frozen_frames")) or 0)
    hangs = int(total(_col(df, "hangs")) or 0)
    frames = total(_col(df, "frames"))
    pct = round(frozen / frames * 100, 3) if frames else None
    return Freezes(frozen, pct, hangs, round(drag, 1))


def report_from_timeseries(df: pd.DataFrame, memory_window_s: int = 60) -> Report:
    """Every report section that a timeseries alone can give.

    App size, launch times and request-level network figures come from other sources and are
    left empty here.
    """
    from ios_perf.analysis.frames import split_active
    from ios_perf.analysis.memory import growth

    cpu = summarize(_col(df, "cpu_pct"))
    footprint = _col(df, "mem_footprint_mb")
    breakdown = {
        name: summarize(_col(df, col))
        for name, col in (
            ("anonymous", "mem_anon_mb"),
            ("compressed", "mem_compressed_mb"),
            ("purgeable", "mem_purgeable_mb"),
            ("resident", "mem_resident_mb"),
        )
        if _col(df, col)
    }
    fps = _col(df, "fps")
    split = split_active(fps)
    fz = freezes(df)
    pct = _col(df, "battery_pct")
    temps = summarize(_col(df, "temp_c"))
    used, free = summarize(_col(df, "dev_mem_used_mb")), summarize(_col(df, "dev_mem_free_mb"))
    return Report(
        cpu=Cpu(
            avg=cpu.avg,
            p90=cpu.p90,
            max=cpu.max,
            threads=summarize(_col(df, "threads")),
            contextSwitches=summarize(_col(df, "ctx_switches")),
        ),
        memory=Memory(
            footprintMb=summarize(footprint),
            breakdown=breakdown,
            growth=growth(footprint, memory_window_s),
        ),
        device_memory=DeviceMemory(
            usedMb=used,
            freeMb=free,
            totalMb=(
                round(used.avg + free.avg, 2)
                if used.avg is not None and free.avg is not None
                else None
            ),
        ),
        disk_io=DiskIO(
            readMbTotal=total(_col(df, "disk_read_kb"), 1000),
            writeMbTotal=total(_col(df, "disk_write_kb"), 1000),
        ),
        frames=(
            Frames(
                fpsActive=split.active,
                fpsAll=split.all,
                activeSeconds=split.active_seconds,
                idleSeconds=split.idle_seconds,
                slowFramePct=slow_frame_pct(df),
                frozenFrames=fz.frozen,
                frozenFramePct=fz.frozen_pct,
                hangs=fz.hangs,
                dragSeconds=fz.drag_s,
            )
            if fps
            else Frames()
        ),
        network=Network(
            rxKbTotal=total(_col(df, "net_rx_kb")),
            txKbTotal=total(_col(df, "net_tx_kb")),
        ),
        battery=Battery(
            consumedMah=_last(df, "battery_mah"),
            consumedPct=round(pct[0] - pct[-1], 2) if len(pct) >= 2 else None,
        ),
        energy=energy(df),
        thermal=Thermal(avgC=temps.avg, p90C=temps.p90, maxC=temps.max),
    )


def step_metrics(
    df: pd.DataFrame,
    steps: Sequence[Step],
    request_offsets_s: Sequence[float] = (),
    run_end_s: float | None = None,
) -> list[Step]:
    """Fill each step's metrics from the timeseries rows inside its window.

    A step runs from its ``startS`` to its ``endS``, or else to the next step's start, or else to
    the end of the run. ``request_offsets_s`` are request start times in run seconds.
    ``loadTimeMs`` is kept as given (it needs screen stability detection, not the timeseries).
    """
    from ios_perf.analysis.frames import split_active

    ordered = sorted(steps, key=lambda s: s.startS)
    if run_end_s is None and "elapsed_s" in df.columns and len(df):
        run_end_s = float(pd.to_numeric(df["elapsed_s"]).max()) + 1
    out = []
    for i, step in enumerate(ordered):
        end = step.endS
        if end is None:
            end = ordered[i + 1].startS if i + 1 < len(ordered) else run_end_s
        if "elapsed_s" in df.columns:
            secs = pd.to_numeric(df["elapsed_s"])
            mask = secs >= step.startS
            if end is not None:
                mask &= secs < end
            win = df[mask]
        else:
            win = df.iloc[0:0]
        split = split_active(_col(win, "fps"))
        fz = freezes(win)
        footprint = _col(win, "mem_footprint_mb")
        reqs = (
            sum(1 for t in request_offsets_s if t >= step.startS and (end is None or t < end))
            if request_offsets_s
            else None
        )
        out.append(
            step.model_copy(
                update={
                    "endS": end,
                    "durationMs": None if end is None else round((end - step.startS) * 1000),
                    "cpuP90": percentile(_col(win, "cpu_pct"), 90),
                    "memPeakMb": max(footprint) if footprint else None,
                    "fpsActiveAvg": split.active.avg,
                    "slowFramePct": slow_frame_pct(win),
                    "frozenFrames": fz.frozen,
                    "hangs": fz.hangs,
                    "netRxKb": total(_col(win, "net_rx_kb")),
                    "netTxKb": total(_col(win, "net_tx_kb")),
                    "energyAvg": summarize(_col(win, "energy")).avg,
                    "requests": reqs,
                }
            )
        )
    return out


def request_offsets(started: Iterable[str | None], run_start: datetime | None) -> list[float]:
    """ISO request start times -> seconds since the run started (unparseable ones skipped)."""
    if run_start is None:
        return []
    out = []
    for s in started:
        if not s:
            continue
        try:
            t = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            continue
        if t.tzinfo is None and run_start.tzinfo is not None:
            t = t.replace(tzinfo=run_start.tzinfo)
        out.append((t - run_start).total_seconds())
    return out
