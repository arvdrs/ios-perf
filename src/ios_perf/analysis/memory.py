"""Memory growth: mean of the last window vs mean of the first window of the scenario.

Averaging a window at each end keeps a single spike from deciding the verdict. The window shrinks
to a quarter of the series for short scenarios so the two ends never overlap.
"""

from __future__ import annotations

from collections.abc import Sequence

from ios_perf.analysis.aggregate import clean
from ios_perf.model import Growth

DEFAULT_WINDOW_S = 60


def growth(series_mb: Sequence[float | int | None], window: int = DEFAULT_WINDOW_S) -> Growth:
    values = clean(series_mb)
    if len(values) < 2:
        return Growth()
    w = max(1, min(window, len(values) // 4 or 1))
    start = sum(values[:w]) / w
    end = sum(values[-w:]) / w
    pct = None if start == 0 else round((end - start) / start * 100, 2)
    return Growth(startMb=round(start, 2), endMb=round(end, 2), pct=pct, windowS=w)
