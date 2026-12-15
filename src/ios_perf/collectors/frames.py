"""Slow frames from per-frame timestamps in the display pipeline's kdebug trace.

The graphics instrument only counts frames per second. The kdebug trace of the display pipeline
(class 0x31, subclass 0x80) carries one burst of events per frame drawn: event ``0x318001d4``
(start/end pairs, 21 per frame on iOS 27.2.1). The first event of a burst is the frame's time.
Like FPS this is device-wide: it describes the app only while the app is in the foreground.
Apple does not name the event; it was identified on the device (docs/device_notes.md).

A frame is **slow** when it came more than ``SLOW_GAP_S`` after the previous frame (BrowserStack:
"rendered slower than 16.67 ms"; frames land on display refreshes, so at 60 Hz the next possible
time after 16.7 ms is 33.3 ms) while the screen was animating: the gap is shorter than
``PAUSE_S`` and a neighbouring gap (before or after) is a full-rate one (``<= SLOW_GAP_S``).
This keeps out the first frame after an idle screen and isolated updates (a blinking cursor, a
clock), which are not dropped frames. Limitation: content that animates steadily below 50 fps
(e.g. a 30 fps animation) only counts the frames at its edges.

``slow_frames`` per second is filled for every second the trace covered (0 when none was slow).
The slow-frame % divides by the graphics instrument's ``frames`` over active seconds.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from ios_perf.collectors.base import Collector, Emit
from ios_perf.device import instruments

log = logging.getLogger(__name__)

#: debugid of the first-in-burst event (0x318001d4, DBG_FUNC_START) of each frame drawn.
FRAME_DEBUGID = 0x318001D5
#: Events of one frame's burst are closer than this.
BURST_GAP_S = 0.004
#: Frame gap above which a frame is slow (16.67 ms plus timing jitter; below the next refresh).
SLOW_GAP_S = 0.020
#: A gap this long is a pause (idle screen, or a frozen one: the trace cannot tell them apart).
PAUSE_S = 0.700
#: Results are reported in slots of this length (device time), to keep the records few.
SLOT_S = 0.25


class FrameTimingParser:
    """Device-time kdebug events → (device seconds, slow frames) per ``SLOT_S`` slot."""

    def __init__(self) -> None:
        self.frames = 0
        self.slow = 0
        self.events = 0
        self._last_event: float | None = None
        #: Times of the last three frames, oldest first.
        self._times: list[float] = []

    def feed(self, events: Iterable[tuple[float, int]]) -> list[tuple[float, int]]:
        slots: dict[int, int] = {}
        for t, debugid in events:
            self.events += 1
            slots.setdefault(int(t // SLOT_S), 0)
            if debugid != FRAME_DEBUGID:
                continue
            last, self._last_event = self._last_event, t
            if last is not None and t - last <= BURST_GAP_S:
                continue  # same frame
            slow_at = self._frame(t)
            if slow_at is not None:
                k = int(slow_at // SLOT_S)
                slots[k] = slots.get(k, 0) + 1
        return [((k + 0.5) * SLOT_S, n) for k, n in sorted(slots.items())]

    def _frame(self, t: float) -> float | None:
        """Add a frame at `t`; returns the time of the previous frame if that one was slow."""
        self.frames += 1
        times = self._times
        slow_at = None
        if len(times) >= 2:
            before, frame = times[-2], times[-1]
            gap = frame - before
            gap_prev = before - times[-3] if len(times) >= 3 else None
            gap_next = t - frame
            smooth_neighbour = gap_next <= SLOW_GAP_S or (
                gap_prev is not None and gap_prev <= SLOW_GAP_S
            )
            if SLOW_GAP_S < gap < PAUSE_S and smooth_neighbour:
                self.slow += 1
                slow_at = frame
        times.append(t)
        del times[:-3]
        return slow_at


class ClockMap:
    """Device seconds → host time.monotonic(): the smallest (arrival - newest event) offset seen.

    The smallest offset is the one with the least delivery delay, so it converges on the real
    clock difference; early values may be late by one chunk's delay.
    """

    def __init__(self) -> None:
        self.offset: float | None = None

    def update(self, received: float, newest_event_s: float) -> float:
        offset = received - newest_event_s
        if self.offset is None or offset < self.offset:
            self.offset = offset
        return self.offset


class FrameTimingCollector(Collector):
    name = "frametrace"
    columns = ("slow_frames",)

    def __init__(self, dvt_conn: Any) -> None:
        self.dvt = dvt_conn
        self.parser = FrameTimingParser()
        self.clock = ClockMap()

    def summary(self) -> dict[str, int]:
        return {
            "events": self.parser.events,
            "frames": self.parser.frames,
            "slowFrames": self.parser.slow,
        }

    async def run(self, emit: Emit) -> None:
        async with instruments.display_trace(self.dvt) as chunks:
            async for chunk in chunks:
                offset = self.clock.update(chunk.received, chunk.events[-1][0])
                for t, slow in self.parser.feed(chunk.events):
                    emit({"slow_frames": float(slow)}, at=t + offset)
