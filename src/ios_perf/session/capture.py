"""One recording: open the tunnel once, run every collector on it, bin to 1 s rows.

Lifecycle (M4): resolve device and app → open tunnel + Instruments connection → find or launch
the app → checks before recording (`session.preflight`; a failed check stops here) → run
collectors until the duration ends or `stop` is set (Ctrl+C) → stop collectors →
return the records. ``timeseries.csv`` is flushed every few seconds so a crash still leaves
partial results. Steps (M5) and launch timing (M6) build on this.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from ios_perf import events
from ios_perf.analysis.binning import Record, bin_records
from ios_perf.app.launch import (
    DEFAULT_BACKGROUND_APP,
    DeviceLaunchOps,
    LaunchPlan,
    LaunchResults,
    time_launches,
)
from ios_perf.capture.har_proxy import ca_fingerprint, mitmdump_path
from ios_perf.capture.video import ffmpeg_path
from ios_perf.collectors.base import AppProcess, Collector, Emit, Values
from ios_perf.collectors.battery import BatteryCollector
from ios_perf.collectors.energy import EnergyCollector
from ios_perf.collectors.frames import FrameTimingCollector
from ios_perf.collectors.graphics import GraphicsCollector
from ios_perf.collectors.network import NetworkCollector
from ios_perf.collectors.sysmon import APP_COLUMNS, SysmonCollector
from ios_perf.device import connection, info, instruments
from ios_perf.device.instruments import AppInfo
from ios_perf.device.types import BatteryState, DeviceError, DeviceRef, ErrorKind, LockdownState
from ios_perf.reports.timeseries import write_timeseries
from ios_perf.session import preflight
from ios_perf.session.artifacts import ArtifactCapture, ArtifactOptions
from ios_perf.session.steps import StepTimeline

log = logging.getLogger(__name__)

#: Seconds between partial timeseries.csv writes.
FLUSH_EVERY_S = 15.0
#: Restarts allowed per collector after an error (with a short pause) before giving up.
MAX_RESTARTS = 5
RESTART_PAUSE_S = 2.0
#: Seconds to wait for collectors to leave their channels when stopping.
STOP_TIMEOUT_S = 10.0
#: Seconds between checks of the app's PID (exit / relaunch).
APP_WATCH_S = 3.0
#: Seconds allowed for each setup call (device, app lookup, tunnel, pid).
SETUP_TIMEOUT_S = 45.0


def app_gone_since(confirmed: float, last_fresh: float | None) -> float:
    """Earliest moment the app may have ended, once its PID is found gone.

    `confirmed`: when the watcher last saw the PID alive (or it started). `last_fresh`: when
    sysmontap last listed the PID itself. After the later of the two nothing shows it was alive.
    """
    return confirmed if last_fresh is None else max(confirmed, last_fresh)


class CaptureError(RuntimeError):
    """Setup failed with a message the tester can act on."""


class DevicePreflightOps:
    """`preflight.PreflightOps` over the run's open developer connection."""

    def __init__(self, provider: Any, dvt_conn: Any, bundle_id: str) -> None:
        self.provider = provider
        self.dvt = dvt_conn
        self.bundle_id = bundle_id

    async def screenshot(self) -> bytes:
        async with instruments.screenshotter(self.dvt) as take:
            return await take()

    async def launch_app(self, fresh: bool = False) -> int:
        return await instruments.launch_app(self.dvt, self.bundle_id, fresh=fresh)

    async def battery(self) -> BatteryState:
        async with instruments.diagnostics(self.provider) as svc:
            raw = await svc.get_battery()
        if not raw:
            raise DeviceError(ErrorKind.SERVICE, "the iPhone reported no battery information")
        return info.battery_from_registry(raw)

    def ffmpeg(self) -> str | None:
        return ffmpeg_path()

    def mitmdump(self) -> str | None:
        return mitmdump_path()

    def proxy(self, folder: Path, mitmdump: str, port: int) -> preflight.Proxy:
        return preflight.CheckProxy(folder, mitmdump, port)

    async def profiles(self) -> dict[str, str]:
        return await info.profiles(self.provider)

    def ca_fingerprint(self) -> str | None:
        return ca_fingerprint()


@dataclass
class CaptureOptions:
    bundle_id: str
    udid: str | None = None
    duration_s: float | None = None
    launch: bool = True
    #: Cold and warm launches to time before recording (M6); 0 skips launch timing.
    launches: int = 0
    background_app: str = DEFAULT_BACKGROUND_APP
    #: Syslog, video, crash reports, HAR proxy (M7); all off unless asked for.
    artifacts: ArtifactOptions = field(default_factory=ArtifactOptions)
    #: Per-frame timing from the display kdebug trace (slow frames).
    frame_trace: bool = True
    #: Checks before recording (`session.preflight`); a failed check stops the run.
    checks: bool = True


@dataclass
class Capture:
    """Everything a recording produced; `session.package` turns it into a result package."""

    device: LockdownState
    app: AppInfo
    process: AppProcess
    cpu_count: int | None
    start: datetime
    end: datetime | None = None
    records: list[Record] = field(default_factory=list)
    battery_first: BatteryState | None = None
    battery_last: BatteryState | None = None
    charging_seen: bool = False
    device_memory_total_mb: float | None = None
    errors: dict[str, str] = field(default_factory=dict)
    launched_app: bool = False
    #: time.monotonic() at `start`, to place app PID changes on the run's timeline.
    start_mono: float = 0.0
    #: Whether the app had a PID when recording started.
    app_running_at_start: bool = True
    #: Step marks (M5). Its clock is set when recording starts.
    steps: StepTimeline = field(default_factory=lambda: StepTimeline(lambda: 0.0))
    #: Expected step names from a journey file, if one was given.
    journey_steps: list[str] = field(default_factory=list)
    #: Launch timing done before recording, if any.
    launches: LaunchResults | None = None
    #: Syslog / video / crash reports / HAR recorded with this capture (M7).
    artifacts: ArtifactCapture | None = None
    #: Frame trace totals (frames, slow, touches, drag seconds, frozen, hangs); None if not run.
    frame_trace: dict[str, float] | None = None

    @property
    def start_ms(self) -> int:
        return int(self.start.timestamp() * 1000)

    def timeseries(self) -> pd.DataFrame:
        """1 s rows with the ``step`` column filled from the step marks."""
        df = bin_records(list(self.records), self.start_ms)
        df["step"] = pd.Series(self.steps.column(len(df)), index=df.index, dtype="object")
        return df

    def clear_app_values(self, after_t: float, until_t: float) -> int:
        """Empty the app's sysmon values recorded in (after_t, until_t] (run seconds).

        Used when the app turns out to have ended: sysmon repeats an app's last values while rows
        leave it out, so values after its last real reading are not measurements. Device-wide
        values are kept. Returns the number of records changed.
        """
        changed = 0
        for r in self.records:
            if after_t < r.t <= until_t and any(r.values.get(c) is not None for c in APP_COLUMNS):
                for c in APP_COLUMNS:
                    if c in r.values:
                        r.values[c] = None
                changed += 1
        return changed

    def app_running(self, seconds: int) -> list[bool]:
        """Per run second: was the app running (it had a PID) during that second?"""
        mask = [self.app_running_at_start] * seconds
        for t, pid in self.process.pid_times:
            first = max(0, int(t - self.start_mono))
            for i in range(first, seconds):
                mask[i] = pid is not None
        return mask


async def _with_timeout(awaitable: Any, what: str) -> Any:
    try:
        return await asyncio.wait_for(awaitable, SETUP_TIMEOUT_S)
    except TimeoutError as exc:
        raise CaptureError(f"{what}: no answer within {SETUP_TIMEOUT_S:.0f} s") from exc


async def select_device(udid: str | None) -> str:
    devices: list[DeviceRef] = await _with_timeout(connection.list_devices(), "usbmuxd")
    if udid:
        wanted = udid.replace("-", "").lower()
        for d in devices:
            if d.udid.replace("-", "").lower() == wanted:
                return d.udid
        raise CaptureError(f"no connected device has UDID {udid} (run `ios-perf doctor`)")
    if not devices:
        raise CaptureError("no iPhone connected (run `ios-perf doctor`)")
    if len(devices) > 1:
        raise CaptureError("several devices connected: choose one with --udid or IOS_PERF_UDID")
    return devices[0].udid


async def _prepare(udid: str, bundle_id: str) -> tuple[LockdownState, AppInfo]:
    async with connection.open_lockdown(udid) as lockdown:
        state = await info.lockdown_state(lockdown)
        if not state.paired:
            raise CaptureError("the iPhone does not trust this computer (run `ios-perf doctor`)")
        if state.developer_mode is False:
            raise CaptureError("Developer Mode is off (run `ios-perf doctor`)")
        app = await instruments.app_info(lockdown, bundle_id)
    if app is None:
        raise CaptureError(f"{bundle_id} is not installed on {state.name}")
    return state, app


async def _guard(collector: Collector, emit: Emit, errors: dict[str, str]) -> None:
    """Run a collector; restart it after an error so one hiccup does not end its series."""
    restarts = 0
    while True:
        try:
            await collector.run(emit)
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            message = (
                exc.message if isinstance(exc, DeviceError) else f"{type(exc).__name__}: {exc}"
            )
            errors[collector.name] = message
            if restarts >= MAX_RESTARTS:
                log.error(
                    "%s collector stopped after %d restarts: %s", collector.name, restarts, message
                )
                return
            restarts += 1
            log.warning("%s collector error (%s); restarting", collector.name, message)
            await asyncio.sleep(RESTART_PAUSE_S)


async def _stop_tasks(tasks: list[asyncio.Task[Any]]) -> None:
    for task in tasks:
        task.cancel()
    _, pending = await asyncio.wait(tasks, timeout=STOP_TIMEOUT_S)
    if pending:
        log.warning("%d collector(s) did not stop within %.0f s", len(pending), STOP_TIMEOUT_S)


async def record(
    options: CaptureOptions,
    stop: asyncio.Event,
    out_dir_for: Callable[[LockdownState, AppInfo, datetime], Path],
    on_ready: Callable[[Capture, Path], Awaitable[None]] | None = None,
) -> tuple[Capture, Path]:
    """Record until `options.duration_s` passes or `stop` is set; return the capture and folder."""
    udid = await select_device(options.udid)
    state, app = await _with_timeout(_prepare(udid, options.bundle_id), "device setup")
    ios = state.ios_version
    events.emit(
        "device",
        udid=state.udid,
        name=state.name,
        model=state.product_type,
        iosVersion=ios,
        bundleId=app.bundle_id,
        app=app.name,
        version=app.version,
        build=app.build,
    )

    async with (
        connection.developer_provider(udid, ios) as provider,
        instruments.dvt(provider) as dvt_conn,
    ):
        if options.checks:
            plan = preflight.Plan(
                app_name=app.name or app.bundle_id,
                video=options.artifacts.video,
                har=options.artifacts.har,
                har_port=options.artifacts.har_port,
            )
            checks = asyncio.create_task(
                preflight.run_checks(DevicePreflightOps(provider, dvt_conn, app.bundle_id), plan)
            )
            stopped = asyncio.create_task(stop.wait())
            await asyncio.wait({checks, stopped}, return_when=asyncio.FIRST_COMPLETED)
            stopped.cancel()
            if not checks.done():
                checks.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await checks
                raise CaptureError("stopped during the checks; nothing was recorded")
            try:
                checks.result()
            except preflight.PreflightFailed as exc:
                raise CaptureError(str(exc)) from exc
        launch_results: LaunchResults | None = None
        if options.launches > 0:
            events.emit("phase", phase="launch_timing", count=options.launches)
            log.info(
                "timing %d cold + %d warm launches of %s (the tool closes and reopens it; "
                "leave the phone alone until recording starts)",
                options.launches,
                options.launches,
                app.name or app.bundle_id,
            )
            launch_plan = LaunchPlan(
                cold=options.launches,
                warm=options.launches,
                background_app=options.background_app,
            )
            try:
                launch_results = await time_launches(
                    DeviceLaunchOps(dvt_conn), app.bundle_id, launch_plan, stop
                )
            except DeviceError as exc:
                log.error("launch timing failed: %s (recording continues without it)", exc)
        events.emit("phase", phase="starting")
        pid = await _with_timeout(instruments.pid_for_bundle(dvt_conn, app.bundle_id), "app lookup")
        launched = options.launches > 0
        if pid is None:
            if not options.launch:
                raise CaptureError(
                    f"{app.name or app.bundle_id} is not running (open it, or drop --no-launch)"
                )
            log.info("launching %s", app.name or app.bundle_id)
            pid = await _with_timeout(instruments.launch_app(dvt_conn, app.bundle_id), "app launch")
            launched = True
        executable = await _with_timeout(instruments.process_name(dvt_conn, pid), "process name")
        hardware_cpus = await _with_timeout(instruments.cpu_count(dvt_conn), "hardware info")
        process = AppProcess(app.bundle_id, executable or app.executable, pid)

        out_dir = out_dir_for(state, app, datetime.now(UTC))
        out_dir.mkdir(parents=True, exist_ok=True)
        artifacts = ArtifactCapture(
            options.artifacts,
            out_dir,
            process.executable or app.executable or app.bundle_id,
            app.bundle_id,
            app_pid=lambda: process.pid,
            device_name=state.name,
            udid=udid,
        )
        await artifacts.prepare(provider)

        start_mono = time.monotonic()
        capture = Capture(
            device=state,
            app=app,
            process=process,
            cpu_count=hardware_cpus,
            start=datetime.now(UTC),
            launched_app=launched,
            start_mono=start_mono,
            app_running_at_start=pid is not None,
            steps=StepTimeline(lambda: time.monotonic() - start_mono),
            launches=launch_results,
            artifacts=artifacts,
        )

        def emit(values: Values, at: float | None = None) -> None:
            t = time.monotonic() if at is None else at
            capture.records.append(Record(t - start_mono, values))

        await artifacts.start(provider, dvt_conn, start_mono)

        sysmon = SysmonCollector(dvt_conn, process)
        battery = BatteryCollector(provider)
        frame_trace = FrameTimingCollector(dvt_conn)
        collectors: list[Collector] = [
            sysmon,
            GraphicsCollector(dvt_conn),
            NetworkCollector(dvt_conn, process),
            EnergyCollector(dvt_conn, process),
            battery,
        ]
        if options.frame_trace:
            collectors.append(frame_trace)
        tasks = [
            asyncio.create_task(_guard(c, emit, capture.errors), name=c.name) for c in collectors
        ]

        async def flush() -> None:
            while True:
                await asyncio.sleep(FLUSH_EVERY_S)
                write_timeseries(capture.timeseries(), out_dir)

        async def watch_app() -> None:
            """Follow the app's PID: exits and relaunches change it.

            When the PID is gone, the app ended at some point since it was last seen alive: its
            values repeated after that are cleared, and it counts as not running from then on.
            """
            confirmed = start_mono  # last moment the current PID was known to be alive
            while True:
                await asyncio.sleep(APP_WATCH_S)
                asked = time.monotonic()
                try:
                    pid = await instruments.pid_for_bundle(dvt_conn, app.bundle_id)
                except DeviceError as exc:
                    log.debug("app watch failed: %s", exc.message)
                    continue
                now = time.monotonic()
                old = process.pid
                if old is not None and pid != old:
                    gone = app_gone_since(confirmed, sysmon.parser.last_fresh(old))
                    cleared = capture.clear_app_values(gone - start_mono, now - start_mono)
                    log.debug(
                        "app pid %s ended after %.1f s: %d stale samples cleared",
                        old,
                        gone - start_mono,
                        cleared,
                    )
                    process.set_pid(None, now=gone)
                process.set_pid(pid, now=now)
                confirmed = asked

        flusher = asyncio.create_task(flush(), name="flush")
        watcher = asyncio.create_task(watch_app(), name="app-watch")
        try:
            if on_ready:
                await on_ready(capture, out_dir)
            if options.duration_s is not None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), options.duration_s)
            else:
                await stop.wait()
        finally:
            capture.end = datetime.now(UTC)
            await _stop_tasks([*tasks, flusher, watcher])
            capture.battery_first = battery.parser.first
            capture.battery_last = battery.parser.last
            capture.charging_seen = battery.parser.charging_seen
            capture.device_memory_total_mb = sysmon.parser.total_mb
            if options.frame_trace:
                capture.frame_trace = frame_trace.summary()
            write_timeseries(capture.timeseries(), out_dir)
            try:
                await artifacts.stop(provider)
            except Exception:  # a broken artifact must not lose the recording
                log.exception("stopping syslog/video/crash/HAR capture failed")
    return capture, out_dir


def collector_columns() -> dict[str, tuple[str, ...]]:
    return {
        c.name: c.columns
        for c in (
            SysmonCollector,
            GraphicsCollector,
            NetworkCollector,
            EnergyCollector,
            BatteryCollector,
            FrameTimingCollector,
        )
    }
