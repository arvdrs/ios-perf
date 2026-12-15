"""Frames per second from the Instruments graphics channel (Core Animation, whole display).

The value is device-wide: it describes the app only while the app is in the foreground. The
channel gives no per-frame durations; ``slow_frames`` comes from the frame trace (`frames.py`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ios_perf.collectors.base import Collector, Emit, Values
from ios_perf.device import instruments

FPS_KEY = "CoreAnimationFramesPerSecond"


class GraphicsParser:
    def __init__(self) -> None:
        self._first = True

    def feed(self, sample: Any) -> Values | None:
        if not isinstance(sample, Mapping):
            return None
        if self._first:  # the first sample does not cover a full second
            self._first = False
            return None
        fps = sample.get(FPS_KEY)
        if fps is None:
            return None
        return {"fps": float(fps), "frames": float(fps)}


class GraphicsCollector(Collector):
    name = "graphics"
    columns = ("fps", "frames")

    def __init__(self, dvt_conn: Any) -> None:
        self.dvt = dvt_conn
        self.parser = GraphicsParser()

    async def run(self, emit: Emit) -> None:
        async with instruments.graphics(self.dvt) as samples:
            async for sample in samples:
                values = self.parser.feed(sample)
                if values:
                    emit(values)
