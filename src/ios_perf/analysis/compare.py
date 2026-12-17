"""Run vs baseline comparison (build-to-build)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from ios_perf.model import Result

Direction = Literal["lower", "higher"]
Verdict = Literal["better", "worse", "same", "not_comparable"]

#: Relative change below which two values count as the same (measurement noise).
SAME_WITHIN_PCT = 5.0


@dataclass(frozen=True)
class _Metric:
    name: str
    unit: str
    better: Direction
    get: Callable[[Result], float | None]


METRICS: tuple[_Metric, ...] = (
    _Metric("Cold start p50", "ms", "lower", lambda r: r.report.app_startup_time.cold.p50),
    _Metric("Warm start p50", "ms", "lower", lambda r: r.report.app_startup_time.warm.p50),
    _Metric("Installed app size", "MB", "lower", lambda r: r.report.app_size.checked_mb()),
    _Metric("Avg CPU", "%", "lower", lambda r: r.report.cpu.avg),
    _Metric("CPU p90", "%", "lower", lambda r: r.report.cpu.p90),
    _Metric("Avg memory (footprint)", "MB", "lower", lambda r: r.report.memory.footprintMb.avg),
    _Metric("Peak memory (footprint)", "MB", "lower", lambda r: r.report.memory.footprintMb.max),
    _Metric("Memory growth", "%", "lower", lambda r: r.report.memory.growth.pct),
    _Metric("FPS (active)", "fps", "higher", lambda r: r.report.frames.fpsActive.avg),
    _Metric("Slow frames", "%", "lower", lambda r: r.report.frames.slowFramePct),
    _Metric("Disk reads", "MB", "lower", lambda r: r.report.disk_io.readMbTotal),
    _Metric("Disk writes", "MB", "lower", lambda r: r.report.disk_io.writeMbTotal),
    _Metric("Network downloads", "KB", "lower", lambda r: r.report.network.rxKbTotal),
    _Metric("Network uploads", "KB", "lower", lambda r: r.report.network.txKbTotal),
    _Metric("API requests", "", "lower", lambda r: r.report.network.requests),
    _Metric("Failed requests", "", "lower", lambda r: r.report.network.failed),
    _Metric("Avg response time", "ms", "lower", lambda r: r.report.network.avgResponseMs),
    _Metric("p95 response time", "ms", "lower", lambda r: r.report.network.p95ResponseMs),
    _Metric("Battery consumed", "mAh", "lower", lambda r: r.report.battery.consumedMah),
    _Metric("Energy impact (avg)", "", "lower", lambda r: r.report.energy.impact.avg),
    _Metric("Max temperature", "°C", "lower", lambda r: r.report.thermal.maxC),
)


@dataclass(frozen=True)
class ComparisonRow:
    name: str
    unit: str
    baseline: float | None
    run: float | None
    delta: float | None
    delta_pct: float | None
    verdict: Verdict


def _verdict(base: float | None, run: float | None, better: Direction) -> Verdict:
    if base is None or run is None:
        return "not_comparable"
    if base == run:
        return "same"
    if base != 0 and abs(run - base) / abs(base) * 100 < SAME_WITHIN_PCT:
        return "same"
    improved = run < base if better == "lower" else run > base
    return "better" if improved else "worse"


def compare(run: Result, baseline: Result) -> list[ComparisonRow]:
    rows = []
    for m in METRICS:
        b, r = m.get(baseline), m.get(run)
        delta = None if b is None or r is None else round(r - b, 2)
        pct = None if delta is None or not b else round(delta / abs(b) * 100, 1)
        rows.append(ComparisonRow(m.name, m.unit, b, r, delta, pct, _verdict(b, r, m.better)))
    return rows
