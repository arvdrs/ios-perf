"""Frame analysis: active vs idle seconds.

An *active* second is one in which the screen rendered at least one frame per second
(fps >= 1). A sample with fps < 1 is *idle*: a frame counter can be above zero while the rate
rounds to 0 because the sample covered several seconds with a single stray frame. Idle seconds are
excluded from the headline FPS (BrowserStack includes them, which deflates its average).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ios_perf.analysis.aggregate import clean, summarize
from ios_perf.model import Stats

ACTIVE_MIN_FPS = 1.0


@dataclass(frozen=True)
class FpsSplit:
    active: Stats
    all: Stats
    active_seconds: int
    idle_seconds: int


def split_active(fps: Sequence[float | int | None]) -> FpsSplit:
    values = clean(fps)
    active = [v for v in values if v >= ACTIVE_MIN_FPS]
    return FpsSplit(
        active=summarize(active),
        all=summarize(values),
        active_seconds=len(active),
        idle_seconds=len(values) - len(active),
    )
