"""Summary statistics over a series. Missing values (None / NaN) are dropped, never zero-filled."""

from __future__ import annotations

import math
from collections.abc import Iterable

import numpy as np

from ios_perf.model import Stats


def clean(values: Iterable[float | int | None]) -> list[float]:
    """Drop None and NaN, convert to float."""
    out: list[float] = []
    for v in values:
        if v is None:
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
