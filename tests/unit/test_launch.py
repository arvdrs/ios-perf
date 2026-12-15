"""Launch timing from iOS launch signposts (no device: a fake phone emits the signposts)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest

from helpers import capture as make_capture
from ios_perf.app.launch import (
    ACTIVATION,
    FIRST_FRAME,
    LaunchKind,
    LaunchPlan,
    LaunchResults,
    LaunchSample,
    activation_flag,
    launch_ms,
    time_launches,
)
from ios_perf.device import instruments
from ios_perf.device.types import DeviceError, ErrorKind, LaunchSignpost
from ios_perf.session.package import build_result, capture_summary

APP = "com.example.app"
OTHER = "com.apple.Preferences"
SPRINGBOARD = 37


def sp(name: str, event: str, ident: str, process: int, t: float, text: str = "") -> LaunchSignpost:
    return LaunchSignpost(name, event, ident, process, t, text)


# --------------------------------------------------------------------------- matching


def test_cold_launch_from_probe_pattern() -> None:
    """The pattern recorded on iOS 27.2.1 (Calculator, cold): Begins twice, End from the app."""
    rows = [
        sp(ACTIVATION, "Begin", "410e7500", SPRINGBOARD, 2.0472, "AppVersion=225(12.0)"),
        sp(FIRST_FRAME, "Begin", "410e7500", SPRINGBOARD, 2.0472, "IsForeground=1"),
        sp(FIRST_FRAME, "Begin", "450e7500", SPRINGBOARD, 2.1776),  # never ends
        sp(FIRST_FRAME, "Begin", "410e7500", SPRINGBOARD, 2.1500),  # duplicate row, later stamp
        sp(FIRST_FRAME, "End", "410e7500", 3155, 2.3674, "LaunchInfo=481"),
        sp(ACTIVATION, "End", "410e7500", 3155, 2.3675, "ActivationFlag=2 LaunchInfo=481"),
    ]
    assert launch_ms(rows, LaunchKind.COLD, 3155) == 320.2
    assert launch_ms(rows, LaunchKind.COLD, 999) is None  # End from another process
    assert launch_ms(rows, LaunchKind.WARM, 3155) is None  # ActivationFlag=2: a process launch


def test_warm_launch_uses_activation_with_flag_zero() -> None:
    rows = [
        sp(ACTIVATION, "Begin", "39217500", SPRINGBOARD, 37.2110),
        sp(FIRST_FRAME, "Begin", "39217500", SPRINGBOARD, 37.2110),  # never ends on a resume
        sp(ACTIVATION, "End", "39217500", 3155, 37.4006, "ActivationFlag=0 enableTelemetry=YES"),
    ]
    assert launch_ms(rows, LaunchKind.WARM, 3155) == 189.6
    assert launch_ms(rows, LaunchKind.COLD, 3155) is None


def test_end_without_begin_is_ignored() -> None:
    assert launch_ms([sp(FIRST_FRAME, "End", "x", 1, 1.0)], LaunchKind.COLD, 1) is None


@pytest.mark.parametrize(
    ("text", "flag"),
    [
        ("ActivationFlag=0 enableTelemetry=YES", 0),
        ("x ActivationFlag=2", 2),
        ("LaunchInfo=1", None),
    ],
)
def test_activation_flag(text: str, flag: int | None) -> None:
    assert activation_flag(text) == flag


def test_adapter_converts_signpost_rows() -> None:
    row = SimpleNamespace(
        event_type="End",
        device_time=datetime(2026, 12, 11, 15, 18, 49, 924499),
        name=FIRST_FRAME,
        subsystem=instruments.LAUNCH_SUBSYSTEM,
        identifier=b"\x17\xf5t\x00",
        process=3149,
        message=None,
        format_string=" enableTelemetry=YES ",
    )
    got = instruments._signpost(row)
    assert got is not None
    assert (got.name, got.event, got.identifier, got.process) == (
        FIRST_FRAME,
        "End",
        "17f57400",
        3149,
    )
    assert instruments._signpost(SimpleNamespace(message_type="Default")) is None  # a log line
    other = SimpleNamespace(**{**vars(row), "subsystem": "com.apple.FrontBoard"})
    assert instruments._signpost(other) is None


# --------------------------------------------------------------------------- fake phone


class FakePhone:
    """Launch/kill/background like iOS, emitting the signposts iOS emits."""

    def __init__(
        self,
        cold_ms: list[float],
        warm_ms: list[float],
        *,
        evict_in_background: bool = False,
        silent: bool = False,
        fail_launch_on: int | None = None,
        hang_launch_on: tuple[int, ...] = (),
    ) -> None:
        self.cold_ms = list(cold_ms)
        self.warm_ms = list(warm_ms)
        self.evict = evict_in_background
        self.silent = silent
        self.fail_launch_on = fail_launch_on
        self.hang_launch_on = hang_launch_on
        self.pid: int | None = 500  # app already running in the foreground
        self.foreground = True
        self.next_pid = 1000
        self.clock = 100.0
        self.seq = 0
        self.launch_calls = 0
        self.queue: asyncio.Queue[LaunchSignpost] = asyncio.Queue()
        self.log: list[str] = []

    def _emit(self, rows: list[LaunchSignpost]) -> None:
        if not self.silent:
            for r in rows:
                self.queue.put_nowait(r)

    async def pid_for(self, bundle_id: str) -> int | None:
        return self.pid if bundle_id == APP else 77

    async def kill(self, pid: int) -> None:
        self.log.append(f"kill {pid}")
        self.pid = None

    async def launch(self, bundle_id: str) -> int:
        self.launch_calls += 1
        if self.fail_launch_on == self.launch_calls:
            raise DeviceError(ErrorKind.SERVICE, "launch refused")
        if self.launch_calls in self.hang_launch_on:
            self.log.append("no answer")
            await asyncio.sleep(3600)  # never answers; the timer's timeout ends the call
        self.clock += 10
        self.seq += 1
        ident = f"id{self.seq}"
        if bundle_id != APP:
            self.log.append("background")
            self.foreground = False
            if self.evict:
                self.pid = None
            return 77
        begin = [
            sp(ACTIVATION, "Begin", ident, SPRINGBOARD, self.clock),
            sp(FIRST_FRAME, "Begin", ident, SPRINGBOARD, self.clock),
        ]
        if self.pid is None:
            self.pid = self.next_pid
            self.next_pid += 1
            ms = self.cold_ms.pop(0)
            end = [
                sp(FIRST_FRAME, "End", ident, self.pid, self.clock + ms / 1000),
                sp(ACTIVATION, "End", ident, self.pid, self.clock + ms / 1000, "ActivationFlag=2"),
            ]
            self.log.append(f"cold {self.pid}")
        else:
            ms = self.warm_ms.pop(0) if not self.foreground else 5.0
            end = [
                sp(ACTIVATION, "End", ident, self.pid, self.clock + ms / 1000, "ActivationFlag=0")
            ]
            self.log.append(f"warm {self.pid}")
        self.foreground = True
        self._emit(begin + end)
        return self.pid

    @asynccontextmanager
    async def signposts(self) -> AsyncIterator[AsyncIterator[LaunchSignpost]]:
        async def rows() -> AsyncIterator[LaunchSignpost]:
            while True:
                yield await self.queue.get()

        yield rows()


async def no_sleep(_s: float) -> None:
    await asyncio.sleep(0)


def run(phone: FakePhone, plan: LaunchPlan, stop: asyncio.Event | None = None) -> LaunchResults:
    return asyncio.run(time_launches(phone, APP, plan, stop, sleep=no_sleep))


# --------------------------------------------------------------------------- timing loop


def test_five_cold_and_five_warm() -> None:
    phone = FakePhone([400, 420, 380, 410, 900], [150, 160, 170, 155, 165])
    res = run(phone, LaunchPlan(cold=5, warm=5))
    assert res.values(LaunchKind.COLD) == [400, 420, 380, 410, 900]
    assert res.values(LaunchKind.WARM) == [150, 160, 170, 155, 165]
    cold = res.series(LaunchKind.COLD)
    assert cold.p50 == 410 and cold.p90 is not None and 420 < cold.p90 <= 900
    # each cold launch follows a kill; each warm launch follows a trip to the background app
    assert phone.log[:3] == ["kill 500", "cold 1000", "kill 1000"]
    assert phone.log[-2:] == ["background", "warm 1004"]
    assert phone.pid == 1004 and phone.foreground  # left in the foreground
    assert all(s.error is None for s in res.samples)


def test_app_evicted_in_background_is_not_a_warm_launch() -> None:
    phone = FakePhone([400, 500], [], evict_in_background=True)
    res = run(phone, LaunchPlan(cold=1, warm=1))
    warm = [s for s in res.samples if s.kind == LaunchKind.WARM]
    assert warm[0].ms is None and "not running in the background" in (warm[0].error or "")
    assert res.series(LaunchKind.WARM).p50 is None


def test_missing_signpost_times_out() -> None:
    phone = FakePhone([400], [], silent=True)
    res = run(phone, LaunchPlan(cold=1, warm=0, timeout_s=0.05))
    assert res.samples == [LaunchSample(LaunchKind.COLD, 1, None, 1000, res.samples[0].error)]
    assert "timed out" in (res.samples[0].error or "")


def test_a_failed_launch_does_not_stop_the_rest() -> None:
    phone = FakePhone([400, 410], [], fail_launch_on=1)
    res = run(phone, LaunchPlan(cold=2, warm=0))
    assert res.samples[0].error == "launch refused" and res.samples[0].ms is None
    assert res.values(LaunchKind.COLD) == [400]


def test_unanswered_launch_is_tried_again() -> None:
    phone = FakePhone([400, 410], [], hang_launch_on=(1,))
    res = run(phone, LaunchPlan(cold=2, warm=0, timeout_s=0.05))
    assert res.values(LaunchKind.COLD) == [400, 410]  # both values despite the hang
    first, second = res.samples
    assert first.retried and first.error is None and first.index == 1
    assert not second.retried
    assert phone.log[:3] == ["kill 500", "no answer", "cold 1000"]
    assert res.summary()["samples"][0]["retried"] is True


def test_launch_unanswered_twice_is_an_error() -> None:
    phone = FakePhone([400], [], hang_launch_on=(1, 2))
    res = run(phone, LaunchPlan(cold=2, warm=0, timeout_s=0.05))
    first, second = res.samples
    assert first.ms is None and first.retried
    assert "did not answer" in (first.error or "")
    assert second.ms == 400 and not second.retried


def test_refused_launch_is_not_retried() -> None:
    phone = FakePhone([400, 410], [], fail_launch_on=1)
    res = run(phone, LaunchPlan(cold=1, warm=0))
    assert res.samples[0].error == "launch refused" and not res.samples[0].retried
    assert phone.launch_calls == 1


def test_stop_ends_launch_timing_early() -> None:
    async def main() -> LaunchResults:
        stop = asyncio.Event()
        stop.set()
        return await time_launches(FakePhone([400], [150]), APP, LaunchPlan(), stop, no_sleep)

    res = asyncio.run(main())
    assert res.samples == []


# --------------------------------------------------------------------------- package


def test_result_has_launch_times_and_audit() -> None:
    cap = make_capture()
    cap.launches = LaunchResults(
        samples=[
            LaunchSample(LaunchKind.COLD, 1, 3600.0, 1),
            LaunchSample(LaunchKind.COLD, 2, 3700.0, 2),
            LaunchSample(LaunchKind.COLD, 3, None, None, "no first-frame signpost"),
            LaunchSample(LaunchKind.WARM, 1, 200.0, 2),
        ],
        planned_cold=3,
        planned_warm=1,
    )
    result = build_result(cap, cap.timeseries(), "x")
    st = result.report.app_startup_time
    assert st.cold.samplesMs == [3600.0, 3700.0] and st.cold.p50 == 3650.0
    assert st.warm.samplesMs == [200.0]
    assert result.availability.startup is True
    assert "App launch time" in result.audits.warned  # 3650 ms: above 3000, below 4500
    summary = capture_summary(cap, cap.timeseries())
    assert summary["launches"]["samples"][2]["error"] == "no first-frame signpost"


def test_no_launch_timing_stays_not_measured() -> None:
    cap = make_capture()
    result = build_result(cap, cap.timeseries(), "x")
    assert result.availability.startup is False
    assert result.report.app_startup_time.cold.p50 is None
    assert "App launch time" in result.audits.notMeasured
    assert capture_summary(cap, cap.timeseries())["launches"] is None


def test_app_that_does_not_quit_is_an_error() -> None:
    phone = FakePhone([400], [])

    async def ignore_kill(pid: int) -> None:
        phone.log.append(f"ignored kill {pid}")

    phone.kill = ignore_kill  # type: ignore[method-assign]
    res = run(phone, LaunchPlan(cold=1, warm=0, timeout_s=0.05))
    assert res.samples[0].ms is None
    assert "did not quit" in (res.samples[0].error or "")
