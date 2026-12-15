"""Frame trace: chunk parsing, slow frames, frozen frames and hangs while dragging, clock mapping."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pandas as pd
import pytest

from ios_perf.analysis.aggregate import freezes, slow_frame_pct, step_metrics
from ios_perf.analysis.binning import Record, bin_records
from ios_perf.collectors import frames as frames_mod
from ios_perf.collectors.frames import (
    FRAME_DEBUGID,
    HID_DIGITIZER,
    HID_EVENT_DEBUGID,
    ClockMap,
    FrameTimingCollector,
    FrameTimingParser,
)
from ios_perf.device.instruments import TraceChunk, kd_buf_events
from ios_perf.model import Step

REFRESH = 0x31800174  # display refresh tick, ~120/s whatever is on screen
HZ60 = 1 / 60


Event = tuple[float, int, int, int]


def kd_buf(ts: int, debugid: int, a0: int = 1, a1: int = 2) -> bytes:
    return struct.pack("<QQQQQQIIQ", ts, a0, a1, 3, 4, 99, debugid, 0, 0)


def ev(t: float, debugid: int) -> Event:
    return (t, debugid, 0, 0)


def frame_events(times: list[float], per_frame: int = 21) -> list[Event]:
    """Each frame as a burst of `per_frame` start events 0.1 ms apart."""
    events: list[Event] = []
    for t in times:
        events += [ev(t + i * 0.0001, FRAME_DEBUGID) for i in range(per_frame)]
    return sorted(events)


_touch_ids = iter(range(1_000_000))


def touch_events(times: list[float], receivers: int = 3) -> list[Event]:
    """Digitizer touches, each logged by `receivers` processes with the same arg0."""
    events: list[Event] = []
    for t in times:
        tid = next(_touch_ids)
        events += [
            (t + i * 0.00001, HID_EVENT_DEBUGID, tid, HID_DIGITIZER) for i in range(receivers)
        ]
    return events


def drag(start: float, seconds: float, rate: float = 125.0) -> list[float]:
    return [start + i / rate for i in range(int(seconds * rate) + 1)]


def run(*parts: list[Event]) -> FrameTimingParser:
    p = FrameTimingParser()
    p.feed(sorted(e for part in parts for e in part))
    return p


def slow_count(times: list[float]) -> int:
    p = FrameTimingParser()
    p.feed(frame_events(times))
    return p.slow


def steady(start: float, n: int, step: float = HZ60) -> list[float]:
    return [start + i * step for i in range(n)]


def test_kd_buf_events_skips_header_and_threadmap() -> None:
    header = b"\x00\x02\xaa\x55" + struct.pack("<I", 2) + bytes(284 - 4)
    threadmap = bytes(32 * 2)
    head = header + threadmap
    head += bytes(-len(head) % 0x1000)
    first = head + kd_buf(1000, FRAME_DEBUGID) + kd_buf(2000, HID_EVENT_DEBUGID, 77, 11)
    assert kd_buf_events(first) == [(1000, FRAME_DEBUGID, 1, 2), (2000, HID_EVENT_DEBUGID, 77, 11)]
    later = kd_buf(3000, REFRESH) + kd_buf(4000, FRAME_DEBUGID) + b"\x01\x02"  # short tail dropped
    assert kd_buf_events(later) == [(3000, REFRESH, 1, 2), (4000, FRAME_DEBUGID, 1, 2)]


def test_burst_is_one_frame() -> None:
    p = FrameTimingParser()
    p.feed(frame_events(steady(10.0, 60)))
    assert p.frames == 60
    assert p.slow == 0


def test_hitch_in_steady_animation_is_slow() -> None:
    times = steady(10.0, 30) + steady(10.0 + 29 * HZ60 + 0.050, 30)  # one 50 ms gap
    assert slow_count(times) == 1
    long_stall = steady(10.0, 30) + steady(10.0 + 29 * HZ60 + 0.400, 30)  # 400 ms stall
    assert slow_count(long_stall) == 1


def test_pause_and_isolated_updates_are_not_slow() -> None:
    # Idle screen, then an animation: the first frame after a pause is not a dropped frame.
    assert slow_count(steady(10.0, 20) + steady(12.0, 20)) == 0
    # A blinking cursor: one frame every 500 ms.
    assert slow_count(steady(10.0, 10, 0.5)) == 0
    # A clock ticking each second.
    assert slow_count(steady(10.0, 10, 1.0)) == 0


def test_refresh_jitter_is_not_slow() -> None:
    times = [10.0 + i * HZ60 + (0.002 if i % 2 else 0) for i in range(60)]
    assert slow_count(times) == 0


def test_hitch_at_the_start_of_an_animation_counts_once_smooth_frames_follow() -> None:
    # pause → frame → 40 ms → smooth frames: the 40 ms frame is followed by a full-rate gap.
    times = [10.0, 11.0, 11.04, *steady(11.04 + HZ60, 10)]
    assert slow_count(times) == 1


def test_slots_cover_every_quarter_second_with_events() -> None:
    p = FrameTimingParser()
    ticks = [ev(10.0 + i / 120, REFRESH) for i in range(120)]  # 1 s of refresh, no frames
    slots = p.feed(ticks)
    assert [t for t, _ in slots] == [10.125, 10.375, 10.625, 10.875]
    assert all(v == dict.fromkeys(v, 0.0) for _, v in slots)
    assert set(slots[0][1]) == {"slow_frames", "frozen_frames", "hangs", "drag_s"}
    hitch = steady(20.0, 10) + steady(20.0 + 9 * HZ60 + 0.050, 10)
    slots = p.feed(frame_events(hitch))
    assert sum(v["slow_frames"] for _, v in slots) == 1


def test_slow_frame_classified_after_chunk_boundary() -> None:
    p = FrameTimingParser()
    times = [*steady(10.0, 10), 10.0 + 9 * HZ60 + 0.05]
    out1 = p.feed(frame_events(times))
    assert sum(v["slow_frames"] for _, v in out1) == 0  # the late frame needs its next gap
    out2 = p.feed(frame_events([times[-1] + HZ60]))
    assert [(t, v["slow_frames"]) for t, v in out2] == [(10.125, 1)]  # in the slow frame's slot
    assert p.slow == 1


def test_clock_map_keeps_the_smallest_delay() -> None:
    c = ClockMap()
    assert c.update(received=105.0, newest_event_s=1.0) == 104.0
    assert c.update(received=105.6, newest_event_s=2.0) == 103.6
    assert c.update(received=107.0, newest_event_s=2.5) == 103.6


def test_collector_emits_device_times(monkeypatch: pytest.MonkeyPatch) -> None:
    hitch = steady(50.0, 20) + steady(50.0 + 19 * HZ60 + 0.050, 20)
    events = frame_events(hitch) + [ev(50.0 + i / 120, REFRESH) for i in range(80)]
    events.sort()
    half = len(events) // 2
    chunks = [
        TraceChunk(received=1000.5, events=events[:half]),
        TraceChunk(received=1001.2, events=events[half:]),
    ]

    @asynccontextmanager
    async def fake_trace(dvt: Any) -> AsyncIterator[AsyncIterator[TraceChunk]]:
        async def gen() -> AsyncIterator[TraceChunk]:
            for c in chunks:
                yield c

        yield gen()

    monkeypatch.setattr(frames_mod.instruments, "display_trace", fake_trace)
    collector = FrameTimingCollector(object())
    out: list[tuple[dict[str, float | None], float | None]] = []
    asyncio.run(collector.run(lambda values, at=None: out.append((values, at))))
    assert collector.summary() == {
        "events": len(events),
        "frames": 40,
        "slowFrames": 1,
        "touches": 0,
        "dragS": 0.0,
        "frozenFrames": 0,
        "hangs": 0,
    }
    assert sum(v["slow_frames"] or 0 for v, _ in out) == 1
    assert all(at is not None and 999.5 < at < 1001.5 for _, at in out)


def test_slow_frame_pct_from_trace_and_graphics_counts() -> None:
    records = [Record(float(s) + 0.5, {"fps": 60.0, "frames": 60.0}) for s in range(4)]
    records += [Record(float(s) + 0.2, {"slow_frames": 0.0}) for s in range(4)]
    records += [Record(1.7, {"slow_frames": 3.0}), Record(2.7, {"slow_frames": 3.0})]
    records.append(Record(4.5, {"fps": 0.0, "frames": 0.0}))  # idle second, not counted
    records.append(Record(4.6, {"slow_frames": 0.0}))
    df = bin_records(records)
    assert list(df["slow_frames"]) == [0, 3, 3, 0, 0]
    assert slow_frame_pct(df) == 2.5  # 6 of 240 frames in active seconds


def test_slow_frames_empty_when_trace_missing() -> None:
    df = bin_records([Record(float(s), {"fps": 60.0, "frames": 60.0}) for s in range(3)])
    df["slow_frames"] = pd.Series([None] * 3, dtype="float64")
    assert slow_frame_pct(df) is None


# -- frozen frames and hangs: only while a finger moves --------------------------------------


def test_touches_logged_by_several_processes_count_once() -> None:
    p = run(touch_events(drag(10.0, 1.0)))
    assert p.touches == 126
    assert round(p.drag_s, 2) == 0.99  # movement starts at the second touch


def test_resting_finger_is_not_a_drag() -> None:
    rest = [10.0, 10.8, 11.6, 12.4, 13.2]  # touch down, then ~1 event per 0.8 s
    p = run(touch_events(rest))
    assert p.drag_s == 0
    assert p.frozen == 0


def test_drag_with_frames_is_not_frozen() -> None:
    p = run(touch_events(drag(10.0, 3.0)), frame_events(steady(10.0, 180)))
    assert (p.frozen, p.hangs) == (0, 0)
    assert round(p.drag_s, 1) == 3.0


def test_drag_without_frames_for_700_ms_is_frozen() -> None:
    frames = steady(10.0, 30) + steady(10.0 + 29 * HZ60 + 0.9, 30)  # 0.9 s without a frame
    p = run(touch_events(drag(10.0, 2.0)), frame_events(frames))
    assert (p.frozen, p.hangs) == (1, 0)


def test_drag_without_frames_for_2_s_is_a_hang_and_a_frozen_frame() -> None:
    frames = steady(10.0, 30) + steady(10.0 + 29 * HZ60 + 2.5, 30)
    p = run(touch_events(drag(10.0, 4.0)), frame_events(frames))
    assert (p.frozen, p.hangs) == (1, 1)


def test_short_stall_while_dragging_is_not_frozen() -> None:
    frames = steady(10.0, 30) + steady(10.0 + 29 * HZ60 + 0.5, 30)
    p = run(touch_events(drag(10.0, 2.0)), frame_events(frames))
    assert p.frozen == 0


def test_idle_gap_between_animations_without_touch_is_not_frozen() -> None:
    # The false alarm a frame-gap-only rule gives: animation, 1.4 s idle, animation.
    p = run(frame_events(steady(10.0, 30) + steady(10.0 + 29 * HZ60 + 1.4, 30)))
    assert (p.frozen, p.hangs) == (0, 0)


def test_stall_spanning_a_drag_break_is_not_frozen() -> None:
    # Two flicks 0.5 s apart (finger lifted between them) with no frames: not a continuous drag.
    p = run(touch_events(drag(10.0, 0.4) + drag(10.9, 0.4)), frame_events([9.9]))
    assert p.frozen == 0


def test_frozen_frame_reported_in_the_slot_where_the_stall_began() -> None:
    frames = steady(10.0, 30) + steady(10.0 + 29 * HZ60 + 0.9, 30)
    p = FrameTimingParser()
    slots = p.feed(sorted(touch_events(drag(10.0, 2.0)) + frame_events(frames)))
    frozen = [(t, v["frozen_frames"]) for t, v in slots if v["frozen_frames"]]
    assert frozen == [(10.375, 1.0)]  # last frame before the stall at 10.48 s
    assert round(sum(v["drag_s"] for _, v in slots), 1) == 2.0


def test_freezes_not_measured_without_drag_time() -> None:
    df = bin_records(
        [Record(float(s), {"frames": 60.0, "drag_s": 0.0, "frozen_frames": 0.0}) for s in range(3)]
    )
    f = freezes(df)
    assert (f.frozen, f.frozen_pct, f.hangs, f.drag_s) == (None, None, None, 0.0)
    df = bin_records([Record(float(s), {"frames": 60.0}) for s in range(3)])  # no frame trace
    assert freezes(df).frozen is None


def test_freezes_overall_and_per_step() -> None:
    records = [Record(float(s), {"fps": 60.0, "frames": 60.0}) for s in range(10)]
    records += [
        Record(
            float(s) + 0.1, {"drag_s": 0.5 if s < 5 else 0.0, "frozen_frames": 0.0, "hangs": 0.0}
        )
        for s in range(10)
    ]
    records.append(Record(2.3, {"frozen_frames": 1.0, "hangs": 1.0}))
    df = bin_records(records)
    f = freezes(df)
    assert (f.frozen, f.hangs, f.drag_s) == (1, 1, 2.5)
    assert f.frozen_pct == round(1 / 600 * 100, 3)
    steps = step_metrics(df, [Step(name="scroll", startS=0), Step(name="read", startS=5)])
    assert [(s.frozenFrames, s.hangs) for s in steps] == [(1, 1), (None, None)]
