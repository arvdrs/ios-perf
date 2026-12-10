"""Thresholds: where each limited metric lives in the result, and which were not measured.

Pass / fail evaluation is added in M2; this module already decides ``notMeasured`` so a missing
metric can never be shown as 0 or as a pass.
"""

from __future__ import annotations

from collections.abc import Callable

from ios_perf.model import Result

ValueGetter = Callable[[Result], float | None]


def _screen_load(r: Result) -> float | None:
    loads = [s.loadTimeMs for s in r.steps if s.loadTimeMs is not None]
    return max(loads) if loads else None


#: Threshold key -> function returning the measured value (None when not measured).
METRIC_VALUES: dict[str, ValueGetter] = {
    "appLaunchTimeMs": lambda r: r.report.app_startup_time.cold.p50,
    "appSizeMb": lambda r: r.report.app_size.installedMb,
    "slowFramePct": lambda r: r.report.frames.slowFramePct,
    "frozenFramePct": lambda r: r.report.frames.frozenFramePct,
    "cpuAvgPct": lambda r: r.report.cpu.avg,
    "memoryAvgMb": lambda r: r.report.memory.footprintMb.avg,
    "diskReadMbTotal": lambda r: r.report.disk_io.readMbTotal,
    "diskWriteMbTotal": lambda r: r.report.disk_io.writeMbTotal,
    "networkRxKbTotal": lambda r: r.report.network.rxKbTotal,
    "screenLoadTimeMs": _screen_load,
}


def not_measured(result: Result) -> list[str]:
    """Display names of thresholded metrics that have no value in ``result``."""
    names = []
    for key, threshold in result.threshold.items():
        getter = METRIC_VALUES.get(key)
        if getter is None or getter(result) is None:
            names.append(threshold.name)
    return names
