"""Thresholds: where each limited metric lives in the result, and the pass / warn / fail verdicts.

A metric without a value is "not measured": it is never shown as 0 or as a pass.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from ios_perf.model import Audits, Result, Threshold

ValueGetter = Callable[[Result], float | None]
Status = Literal["pass", "warn", "fail", "not_measured"]


def _screen_load(r: Result) -> float | None:
    loads = [s.loadTimeMs for s in r.steps if s.loadTimeMs is not None]
    return max(loads) if loads else None


#: Threshold key -> function returning the measured value (None when not measured).
METRIC_VALUES: dict[str, ValueGetter] = {
    "appLaunchTimeMs": lambda r: r.report.app_startup_time.cold.p50,
    "appSizeMb": lambda r: r.report.app_size.checked_mb(),
    "slowFramePct": lambda r: r.report.frames.slowFramePct,
    "frozenFramePct": lambda r: r.report.frames.frozenFramePct,
    "cpuAvgPct": lambda r: r.report.cpu.avg,
    "memoryAvgMb": lambda r: r.report.memory.footprintMb.avg,
    "diskReadMbTotal": lambda r: r.report.disk_io.readMbTotal,
    "diskWriteMbTotal": lambda r: r.report.disk_io.writeMbTotal,
    "networkRxKbTotal": lambda r: r.report.network.rxKbTotal,
    "screenLoadTimeMs": _screen_load,
}

#: What each threshold is measured on, shown next to the verdict.
METRIC_BASIS: dict[str, str] = {
    "appLaunchTimeMs": "cold start p50",
    "appSizeMb": "installed size",
    "slowFramePct": "share of frames slower than 16.67 ms",
    "frozenFramePct": "share of frozen frames",
    "cpuAvgPct": "average app CPU",
    "memoryAvgMb": "average physFootprint",
    "diskReadMbTotal": "total read",
    "diskWriteMbTotal": "total written",
    "networkRxKbTotal": "total downloaded",
    "screenLoadTimeMs": "slowest step load time",
}


@dataclass(frozen=True)
class AuditRow:
    key: str
    name: str
    unit: str
    basis: str
    value: float | None
    warn: float
    error: float
    status: Status
    #: Value as a percentage of the warning level (None when not measured).
    pct_of_limit: float | None


def _status(value: float | None, t: Threshold) -> Status:
    if value is None:
        return "not_measured"
    if t.operator == "greaterThan":
        if value > t.error:
            return "fail"
        return "warn" if value > t.warn else "pass"
    if value < t.error:
        return "fail"
    return "warn" if value < t.warn else "pass"


def audit_rows(result: Result) -> list[AuditRow]:
    rows = []
    for key, t in result.threshold.items():
        getter = METRIC_VALUES.get(key)
        value = getter(result) if getter else None
        pct = None if value is None or t.warn == 0 else round(value / t.warn * 100, 1)
        rows.append(
            AuditRow(
                key=key,
                name=t.name,
                unit=t.unit,
                basis=METRIC_BASIS.get(key, ""),
                value=value,
                warn=t.warn,
                error=t.error,
                status=_status(value, t),
                pct_of_limit=pct,
            )
        )
    return rows


def evaluate(result: Result) -> Audits:
    audits = Audits()
    target = {
        "pass": audits.passed,
        "warn": audits.warned,
        "fail": audits.failed,
        "not_measured": audits.notMeasured,
    }
    for row in audit_rows(result):
        target[row.status].append(row.name)
    return audits


def not_measured(result: Result) -> list[str]:
    """Display names of thresholded metrics that have no value in ``result``."""
    return evaluate(result).notMeasured
