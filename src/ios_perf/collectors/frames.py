"""Slow frames, frozen frames and hangs from the display pipeline's kdebug trace.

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

**Frozen frames and hangs** need to know that the screen should be changing; a gap in frames is
otherwise just an idle screen. The signal is a finger moving on the screen: HID event
``0x05238080`` with arg1 = 11 (digitizer) arrives ~130 times a second while a finger moves and
about once every 0.8 s while it rests (arg0 identifies the event; each receiving process logs it).
While a finger keeps moving (touches less than ``MOVE_GAP_S`` apart, no break over
``DRAG_BREAK_S``), no new frame for ``FROZEN_S`` is one frozen frame, and for ``HANG_S`` also a
hang. A freeze after a tap or a flick (finger already lifted) is not seen; ``drag_s`` records how
many seconds were covered.

Per ``SLOT_S`` slot the parser gives ``slow_frames``, ``frozen_frames``, ``hangs`` and ``drag_s``
(seconds of finger movement), filled (0 or more) for every slot the trace covered. The slow-frame
% divides by the graphics instrument's ``frames`` over active seconds, the frozen-frame % by all
its frames.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Iterable
from typing import Any

from ios_perf.collectors.base import Collector, Emit
from ios_perf.device import instruments

log = logging.getLogger(__name__)

#: debugid of the first-in-burst event (0x318001d4, DBG_FUNC_START) of each frame drawn.
FRAME_DEBUGID = 0x318001D5
#: HID event delivered to a process; arg1 is the IOHID event type.
HID_EVENT_DEBUGID = 0x05238080
#: kIOHIDEventTypeDigitizer: touches.
HID_DIGITIZER = 11
#: Events of one frame's burst are closer than this.
BURST_GAP_S = 0.004
#: Frame gap above which a frame is slow (16.67 ms plus timing jitter; below the next refresh).
SLOW_GAP_S = 0.020
#: A gap this long is a pause (idle screen, or a frozen one: frame gaps alone cannot tell).
PAUSE_S = 0.700
#: Touches closer than this mean the finger is moving (a resting finger: ~1 per 0.8 s).
MOVE_GAP_S = 0.050
#: A longer break between moving touches ends the drag.
DRAG_BREAK_S = 0.100
#: No new frame for this long while a finger moves: a frozen frame.
FROZEN_S = 0.700
#: No new frame for this long while a finger moves: a hang (also counted as a frozen frame).
HANG_S = 2.0
#: Results are reported in slots of this length (device time), to keep the records few.
SLOT_S = 0.25

COLUMNS = ("slow_frames", "frozen_frames", "hangs", "drag_s")
Slot = dict[str, float]


class FrameTimingParser:
    """Device-time kdebug events → per ``SLOT_S`` slot: (device seconds, column values)."""

    def __init__(self) -> None:
        self.frames = 0
        self.slow = 0
        self.frozen = 0
        self.hangs = 0
        self.touches = 0
        self.drag_s = 0.0
        self.events = 0
        self._last_event: float | None = None
        #: Times of the last three frames, oldest first.
        self._times: list[float] = []
        self._seen_touch_ids: deque[int] = deque(maxlen=64)
        self._last_touch: float | None = None
        self._last_move: float | None = None
        self._drag_start: float | None = None
        self._frozen_for: float | None = None  # stall start already counted as frozen
        self._hang_for: float | None = None  # stall start already counted as a hang

    def feed(self, events: Iterable[tuple[float, int, int, int]]) -> list[tuple[float, Slot]]:
        slots: dict[int, Slot] = {}

        def slot(t: float) -> Slot:
            return slots.setdefault(int(t // SLOT_S), dict.fromkeys(COLUMNS, 0.0))

        for t, debugid, arg0, arg1 in events:
            self.events += 1
            slot(t)
            if debugid == FRAME_DEBUGID:
                last, self._last_event = self._last_event, t
                if last is not None and t - last <= BURST_GAP_S:
                    continue  # same frame
                slow_at = self._frame(t)
                if slow_at is not None:
                    slot(slow_at)["slow_frames"] += 1
            elif debugid == HID_EVENT_DEBUGID and arg1 == HID_DIGITIZER:
                if arg0 in self._seen_touch_ids:
                    continue  # the same touch, logged by another receiving process
                self._seen_touch_ids.append(arg0)
                self._touch(t, slot)
        return [((k + 0.5) * SLOT_S, v) for k, v in sorted(slots.items())]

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

    def _touch(self, t: float, slot: Any) -> None:
        self.touches += 1
        last, self._last_touch = self._last_touch, t
        if last is None or t - last > MOVE_GAP_S:
            return  # touch down, or a resting finger
        if self._last_move is not None and t - self._last_move <= DRAG_BREAK_S:
            moved = t - self._last_move
            self.drag_s += moved
            slot(t)["drag_s"] += moved
        else:
            self._drag_start = last
        self._last_move = t
        assert self._drag_start is not None
        last_frame = self._times[-1] if self._times else None
        stall_start = self._drag_start if last_frame is None else max(self._drag_start, last_frame)
        stalled = t - stall_start
        if stalled >= FROZEN_S and self._frozen_for != stall_start:
            self._frozen_for = stall_start
            self.frozen += 1
            slot(stall_start)["frozen_frames"] += 1
        if stalled >= HANG_S and self._hang_for != stall_start:
            self._hang_for = stall_start
            self.hangs += 1
            slot(stall_start)["hangs"] += 1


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
    columns = COLUMNS

    def __init__(self, dvt_conn: Any) -> None:
        self.dvt = dvt_conn
        self.parser = FrameTimingParser()
        self.clock = ClockMap()

    def summary(self) -> dict[str, float]:
        p = self.parser
        return {
            "events": p.events,
            "frames": p.frames,
            "slowFrames": p.slow,
            "touches": p.touches,
            "dragS": round(p.drag_s, 2),
            "frozenFrames": p.frozen,
            "hangs": p.hangs,
        }

    async def run(self, emit: Emit) -> None:
        async with instruments.display_trace(self.dvt) as chunks:
            async for chunk in chunks:
                offset = self.clock.update(chunk.received, chunk.events[-1][0])
                for t, values in self.parser.feed(chunk.events):
                    emit(dict(values), at=t + offset)
