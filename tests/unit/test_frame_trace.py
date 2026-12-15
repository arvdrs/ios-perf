"""Slow frames from the display kdebug trace: chunk parsing, the slow-frame rule, clock mapping."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pandas as pd
import pytest

from ios_perf.analysis.aggregate import slow_frame_pct
from ios_perf.analysis.binning import Record, bin_records
from ios_perf.collectors import frames as frames_mod
from ios_perf.collectors.frames import (
    FRAME_DEBUGID,
    ClockMap,
    FrameTimingCollector,
    FrameTimingParser,
)
from ios_perf.device.instruments import TraceChunk, kd_buf_events

REFRESH = 0x31800174  # display refresh tick, ~120/s whatever is on screen
HZ60 = 1 / 60


def kd_buf(ts: int, debugid: int) -> bytes:
    return struct.pack("<QQQQQQIIQ", ts, 1, 2, 3, 4, 99, debugid, 0, 0)


def frame_events(times: list[float], per_frame: int = 21) -> list[tuple[float, int]]:
    """Each frame as a burst of `per_frame` start events 0.1 ms apart, plus refresh ticks."""
    events: list[tuple[float, int]] = []
    for t in times:
        events += [(t + i * 0.0001, FRAME_DEBUGID) for i in range(per_frame)]
    return sorted(events)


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
    first = head + kd_buf(1000, FRAME_DEBUGID) + kd_buf(2000, REFRESH)
    assert kd_buf_events(first) == [(1000, FRAME_DEBUGID), (2000, REFRESH)]
    later = kd_buf(3000, REFRESH) + kd_buf(4000, FRAME_DEBUGID) + b"\x01\x02"  # short tail dropped
    assert kd_buf_events(later) == [(3000, REFRESH), (4000, FRAME_DEBUGID)]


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
    ticks = [(10.0 + i / 120, REFRESH) for i in range(120)]  # 1 s of refresh, no frames
    slots = p.feed(ticks)
    assert [t for t, _ in slots] == [10.125, 10.375, 10.625, 10.875]
    assert all(n == 0 for _, n in slots)
    hitch = steady(20.0, 10) + steady(20.0 + 9 * HZ60 + 0.050, 10)
    slots = p.feed(frame_events(hitch))
    assert sum(n for _, n in slots) == 1


def test_slow_frame_classified_after_chunk_boundary() -> None:
    p = FrameTimingParser()
    times = [*steady(10.0, 10), 10.0 + 9 * HZ60 + 0.05]
    out1 = p.feed(frame_events(times))
    assert sum(n for _, n in out1) == 0  # the late frame needs its next gap to be judged
    out2 = p.feed(frame_events([times[-1] + HZ60]))
    assert out2 == [(10.125, 1)]  # counted in the slot of the slow frame itself
    assert p.slow == 1


def test_clock_map_keeps_the_smallest_delay() -> None:
    c = ClockMap()
    assert c.update(received=105.0, newest_event_s=1.0) == 104.0
    assert c.update(received=105.6, newest_event_s=2.0) == 103.6
    assert c.update(received=107.0, newest_event_s=2.5) == 103.6


def test_collector_emits_device_times(monkeypatch: pytest.MonkeyPatch) -> None:
    hitch = steady(50.0, 20) + steady(50.0 + 19 * HZ60 + 0.050, 20)
    events = frame_events(hitch) + [(50.0 + i / 120, REFRESH) for i in range(80)]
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
    assert collector.summary() == {"events": len(events), "frames": 40, "slowFrames": 1}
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
