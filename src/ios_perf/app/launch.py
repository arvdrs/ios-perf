"""Cold and warm launch timing from iOS's own launch signposts (M6).

iOS measures every app launch itself and emits signposts in subsystem
``com.apple.app_launch_measurement`` (the data behind Xcode's launch metrics):

* SpringBoard begins ``ApplicationFirstFramePresentation`` and
  ``ApplicationActivationFirstFramePresentation`` when it starts handling the launch request;
* the app ends them when its first frame is presented. A cold launch ends both (the activation
  with ``ActivationFlag=2``); bringing a running app back from the background ends only the
  activation one (``ActivationFlag=0``).

So cold start = ``ApplicationFirstFramePresentation`` Begin → End, warm start =
``ApplicationActivationFirstFramePresentation`` Begin → End with ``ActivationFlag=0``. Both ends
are on the device's clock, so host ↔ device clock offsets do not enter the value. The ~20 ms
between our launch command and SpringBoard's Begin (USB + DVT transport) is not included.

The tool kills the app for each cold launch; for a warm launch it opens another app (Settings by
default) to put the app in the background, then opens the app again.

A launch whose device call gets no answer in time is run once more from the start (kill or
background first): on a phone that sat idle, the first launch request has gone unanswered for
15 s while the next one worked. The sample records that it was retried.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Protocol

from ios_perf import events
from ios_perf.analysis.aggregate import percentile
from ios_perf.device import instruments
from ios_perf.device.types import DeviceError, ErrorKind, LaunchSignpost
from ios_perf.model import LaunchSeries

log = logging.getLogger(__name__)

FIRST_FRAME = "ApplicationFirstFramePresentation"
ACTIVATION = "ApplicationActivationFirstFramePresentation"
DEFAULT_BACKGROUND_APP = "com.apple.Preferences"
_FLAG_RE = re.compile(r"ActivationFlag=(\d+)")


class LaunchKind(StrEnum):
    COLD = "cold"
    WARM = "warm"


@dataclass(frozen=True)
class LaunchSample:
    kind: LaunchKind
    index: int  # 1-based within its kind
    ms: float | None
    pid: int | None = None
    error: str | None = None
    #: The first try's device call timed out; this is the second try.
    retried: bool = False


@dataclass
class LaunchResults:
    samples: list[LaunchSample] = field(default_factory=list)
    planned_cold: int = 0
    planned_warm: int = 0
    background_app: str = DEFAULT_BACKGROUND_APP

    def values(self, kind: LaunchKind) -> list[float]:
        return [s.ms for s in self.samples if s.kind == kind and s.ms is not None]

    def series(self, kind: LaunchKind) -> LaunchSeries:
        vals = self.values(kind)
        return LaunchSeries(samplesMs=vals, p50=percentile(vals, 50), p90=percentile(vals, 90))

    def summary(self) -> dict[str, Any]:
        return {
            "plannedCold": self.planned_cold,
            "plannedWarm": self.planned_warm,
            "backgroundApp": self.background_app,
            "source": "iOS app-launch signposts (com.apple.app_launch_measurement)",
            "samples": [
                {
                    "kind": str(s.kind),
                    "index": s.index,
                    "ms": s.ms,
                    "pid": s.pid,
                    "error": s.error,
                    "retried": s.retried,
                }
                for s in self.samples
            ],
        }


@dataclass(frozen=True)
class LaunchPlan:
    cold: int = 5
    warm: int = 5
    background_app: str = DEFAULT_BACKGROUND_APP
    #: Pause after the app is killed, and after each measured launch (lets it finish starting).
    settle_s: float = 2.0
    #: Longest wait for one launch's first frame, and for one device call.
    timeout_s: float = 15.0


def activation_flag(text: str) -> int | None:
    m = _FLAG_RE.search(text)
    return int(m.group(1)) if m else None


def launch_ms(signposts: Sequence[LaunchSignpost], kind: LaunchKind, pid: int) -> float | None:
    """Duration of the launch whose End signpost came from `pid`, or None if it has not ended."""
    name = FIRST_FRAME if kind == LaunchKind.COLD else ACTIVATION
    begins: dict[str, LaunchSignpost] = {}
    for sp in signposts:
        if sp.name != name:
            continue
        if sp.event == "Begin":
            begins.setdefault(sp.identifier, sp)  # rows can arrive twice; keep the first
        elif sp.event == "End" and sp.process == pid and sp.identifier in begins:
            if kind == LaunchKind.WARM and activation_flag(sp.text) not in (None, 0):
                continue  # the process was (re)created: that is a cold launch
            return round((sp.t - begins[sp.identifier].t) * 1000, 1)
    return None


class CallTimeout(DeviceError):
    """A device call made during launch timing got no answer within the plan's timeout."""


class LaunchOps(Protocol):
    """The device calls launch timing needs (a fake one in tests)."""

    async def pid_for(self, bundle_id: str) -> int | None: ...

    async def launch(self, bundle_id: str) -> int: ...

    async def kill(self, pid: int) -> None: ...

    def signposts(self) -> AbstractAsyncContextManager[AsyncIterator[LaunchSignpost]]: ...


@dataclass
class DeviceLaunchOps:
    dvt_conn: Any

    async def pid_for(self, bundle_id: str) -> int | None:
        return await instruments.pid_for_bundle(self.dvt_conn, bundle_id)

    async def launch(self, bundle_id: str) -> int:
        return await instruments.launch_app(self.dvt_conn, bundle_id)

    async def kill(self, pid: int) -> None:
        await instruments.kill_pid(self.dvt_conn, pid)

    def signposts(self) -> AbstractAsyncContextManager[AsyncIterator[LaunchSignpost]]:
        return instruments.launch_signposts(self.dvt_conn)


class _Timer:
    """Runs the launches while a background task collects signposts into `buffer`."""

    def __init__(
        self,
        ops: LaunchOps,
        bundle_id: str,
        plan: LaunchPlan,
        stop: asyncio.Event | None,
        sleep: Callable[[float], Any],
    ) -> None:
        self.ops = ops
        self.bundle_id = bundle_id
        self.plan = plan
        self.stop = stop
        self.sleep = sleep
        self.buffer: list[LaunchSignpost] = []
        self.arrived = asyncio.Event()

    async def pump(self, stream: AsyncIterator[LaunchSignpost]) -> None:
        async for sp in stream:
            self.buffer.append(sp)
            self.arrived.set()

    def stopped(self) -> bool:
        return self.stop is not None and self.stop.is_set()

    async def call(self, coro: Any, what: str) -> Any:
        try:
            return await asyncio.wait_for(coro, self.plan.timeout_s)
        except TimeoutError as exc:
            raise CallTimeout(
                ErrorKind.SERVICE, f"{what} did not answer within {self.plan.timeout_s:.0f} s"
            ) from exc

    async def wait_for_end(self, kind: LaunchKind, pid: int) -> float | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.plan.timeout_s
        while True:
            ms = launch_ms(self.buffer, kind, pid)
            if ms is not None:
                return ms
            left = deadline - loop.time()
            if left <= 0:
                return None
            self.arrived.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.arrived.wait(), left)

    async def wait_gone(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.plan.timeout_s
        while await self.call(self.ops.pid_for(self.bundle_id), "app lookup") is not None:
            if loop.time() >= deadline:
                raise DeviceError(ErrorKind.SERVICE, "the app did not quit after it was killed")
            await self.sleep(0.25)

    async def measure(self, kind: LaunchKind, index: int, expect_pid: int | None) -> LaunchSample:
        self.buffer.clear()
        pid = int(await self.call(self.ops.launch(self.bundle_id), "app launch"))
        if kind == LaunchKind.WARM and expect_pid is not None and pid != expect_pid:
            await self.sleep(self.plan.settle_s)
            return LaunchSample(
                kind, index, None, pid, "the app was not running in the background (iOS ended it)"
            )
        ms = await self.wait_for_end(kind, pid)
        await self.sleep(self.plan.settle_s)
        if ms is None:
            return LaunchSample(
                kind, index, None, pid, "no first-frame signpost from the app (timed out)"
            )
        return LaunchSample(kind, index, ms, pid)

    async def cold(self, index: int) -> LaunchSample:
        pid = await self.call(self.ops.pid_for(self.bundle_id), "app lookup")
        if pid is not None:
            await self.call(self.ops.kill(pid), "app kill")
            await self.wait_gone()
        await self.sleep(self.plan.settle_s)
        return await self.measure(LaunchKind.COLD, index, None)

    async def warm(self, index: int) -> LaunchSample:
        pid = await self.call(self.ops.pid_for(self.bundle_id), "app lookup")
        if pid is None:
            pid = int(await self.call(self.ops.launch(self.bundle_id), "app launch"))
            await self.sleep(self.plan.settle_s)
        await self.call(self.ops.launch(self.plan.background_app), "background app launch")
        await self.sleep(self.plan.settle_s)
        return await self.measure(LaunchKind.WARM, index, pid)


async def time_launches(
    ops: LaunchOps,
    bundle_id: str,
    plan: LaunchPlan,
    stop: asyncio.Event | None = None,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> LaunchResults:
    """`plan.cold` cold launches, then `plan.warm` warm ones. Leaves the app in the foreground.

    A failed launch is recorded with its error (and no value); the next one is still tried.
    Stops early when `stop` is set.
    """
    results = LaunchResults(
        planned_cold=plan.cold, planned_warm=plan.warm, background_app=plan.background_app
    )
    timer = _Timer(ops, bundle_id, plan, stop, sleep)
    async with ops.signposts() as stream:
        pump = asyncio.create_task(timer.pump(stream))
        try:
            for kind, count, run in (
                (LaunchKind.COLD, plan.cold, timer.cold),
                (LaunchKind.WARM, plan.warm, timer.warm),
            ):
                for i in range(1, count + 1):
                    if timer.stopped():
                        log.info("launch timing stopped early")
                        return results
                    if pump.done():
                        raise DeviceError(ErrorKind.SERVICE, "the launch signpost stream ended")
                    try:
                        sample = await run(i)
                    except CallTimeout as exc:
                        log.info("%s launch %d/%d: %s; trying it again", kind, i, count, exc)
                        try:
                            sample = replace(await run(i), retried=True)
                        except DeviceError as again:
                            sample = LaunchSample(kind, i, None, None, str(again), retried=True)
                    except DeviceError as exc:
                        sample = LaunchSample(kind, i, None, None, str(exc))
                    results.samples.append(sample)
                    events.emit(
                        "launch",
                        kind=str(kind),
                        index=i,
                        count=count,
                        ms=None if sample.ms is None else round(sample.ms, 1),
                        error=sample.error,
                    )
                    shown = f"{sample.ms:.0f} ms" if sample.ms is not None else sample.error
                    log.info("%s launch %d/%d: %s", kind, i, count, shown)
        finally:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await pump
    return results
