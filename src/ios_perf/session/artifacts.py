"""M7 artifacts recorded alongside the collectors: syslog, video, crash reports and the HAR proxy.

Each one is optional and independent: a failure is logged, kept in `capture.json`, and the run
goes on. `start()` runs when recording starts, `stop()` after the collectors have stopped (the
device connection is still open then, so crash reports can be pulled).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ios_perf import events
from ios_perf.analysis.network import is_apple_host
from ios_perf.capture.crashlogs import CRASHLOGS_DIR, new_app_reports
from ios_perf.capture.har_proxy import (
    DEFAULT_PORT,
    HarProxy,
    ProxyLog,
    local_name,
    mitmdump_path,
    no_requests_hint,
)
from ios_perf.capture.syslog import SyslogProcess, host_name
from ios_perf.capture.video import VideoCapture, ffmpeg_path
from ios_perf.device import instruments, logs
from ios_perf.device.types import DeviceError

log = logging.getLogger(__name__)

STOP_STEP_TIMEOUT_S = 60
#: How often `run --events` reports live capture progress (video frames, proxy connections).
LIVE_EVENT_S = 3.0


@dataclass(frozen=True)
class ArtifactOptions:
    syslog: bool = False
    crashlogs: bool = False
    video: bool = False
    video_channels: int = 2
    har: bool = False
    har_port: int = DEFAULT_PORT


@dataclass
class ArtifactCapture:
    options: ArtifactOptions
    out_dir: Path
    executable: str
    bundle_id: str
    #: Current PID of the app (follows relaunches) and the device name for log lines.
    app_pid: Callable[[], int | None] = lambda: None
    device_name: str | None = None
    #: The device, for the device log's child process (it opens its own lockdown connection).
    udid: str | None = None
    start_mono: float = 0.0
    syslog: SyslogProcess | None = None
    video: VideoCapture | None = None
    har: HarProxy | None = None
    crash_before: list[str] | None = None
    crash_files: list[str] | None = None
    errors: dict[str, str] = field(default_factory=dict)
    tasks: list[asyncio.Task[Any]] = field(default_factory=list)

    async def prepare(self, provider: Any) -> None:
        """Slow set-up done before the run clock starts: HAR proxy, crash report baseline, and the
        device log's child process (it connects now and writes from `start()` on)."""
        o = self.options
        if o.syslog:
            await self._spawn_syslog()
        if o.har:
            await self._start_har()
        if o.crashlogs:
            try:
                self.crash_before = await asyncio.wait_for(
                    logs.crash_report_names(provider), STOP_STEP_TIMEOUT_S
                )
            except (DeviceError, TimeoutError) as exc:
                self._fail("crashlogs", f"cannot list crash reports: {exc}")

    async def start(self, provider: Any, dvt_conn: Any, start_mono: float) -> None:
        """Start the streaming captures (syslog, video) together with the collectors."""
        o = self.options
        self.start_mono = start_mono
        if self.syslog is not None:
            await self.syslog.begin()
            self.tasks.append(asyncio.create_task(self.syslog.follow_pid(), name="syslog-pid"))
        if o.video:
            ffmpeg = ffmpeg_path()
            if ffmpeg is None:
                self._fail(
                    "video", "ffmpeg is not installed (apt install ffmpeg / brew install ffmpeg)"
                )
            else:
                self.video = VideoCapture(self.out_dir, ffmpeg)
                self.tasks.append(asyncio.create_task(self._run_video(dvt_conn), name="video"))
        if events.enabled() and (self.video is not None or self.har is not None):
            self.tasks.append(asyncio.create_task(self._report_live(), name="live"))

    def live(self) -> dict[str, Any]:
        """Capture progress so far: video frames, proxy connections (no URLs)."""
        out: dict[str, Any] = {"t": round(time.monotonic() - self.start_mono, 1)}
        if self.video is not None:
            out["video"] = self.video.live()
        if self.har is not None:
            seen = self.har.live()
            out["proxy"] = {
                "connections": seen.connections,
                "requests": seen.requests,
                "clients": list(seen.clients),
                # Apple's own services always refuse a proxy: only the others mean a problem.
                "untrustedHosts": [h for h in seen.untrusted_hosts if not is_apple_host(h)][:5],
            }
        return out

    async def _report_live(self) -> None:
        while True:
            await asyncio.sleep(LIVE_EVENT_S)
            try:
                events.emit("capture", **self.live())
            except Exception:  # progress reports must never end the recording
                log.debug("live capture report failed", exc_info=True)

    async def _start_har(self) -> None:
        mitmdump = mitmdump_path()
        if mitmdump is None:
            self._fail(
                "har", "mitmdump is not installed (pipx install mitmproxy / brew install mitmproxy)"
            )
            return
        proxy = HarProxy(self.out_dir, mitmdump, self.options.har_port)
        try:
            await proxy.start()
        except OSError as exc:
            self._fail("har", f"HAR proxy did not start: {exc}")
            return
        self.har = proxy
        addr, port = proxy.stats.address, proxy.stats.port
        events.emit("proxy", address=addr, port=port, name=local_name())
        name = local_name()
        log.info(
            "HAR proxy listening on %s:%d. On the iPhone: Settings > Wi-Fi > (i) > Configure Proxy "
            "> Manual, server %s, port %d; first time only, open http://mitm.it in Safari, install "
            "the profile and trust it (Settings > General > About > Certificate Trust Settings).",
            addr,
            port,
            f"{name} (or {addr})" if name else addr,
            port,
        )

    async def _spawn_syslog(self) -> None:
        if not self.udid:
            self._fail("syslog", "syslog: no device to read the log from")
            return
        proc = SyslogProcess(
            self.out_dir,
            self.executable,
            self.bundle_id,
            host_name(self.device_name),
            self.udid,
            self.app_pid,
        )
        try:
            await proc.spawn()
        except OSError as exc:
            self._fail("syslog", f"syslog did not start: {exc}")
            return
        self.syslog = proc

    async def _run_video(self, dvt_conn: Any) -> None:
        assert self.video is not None
        try:
            async with contextlib.AsyncExitStack() as stack:
                shots = [
                    await stack.enter_async_context(instruments.screenshotter(dvt_conn))
                    for _ in range(max(1, self.options.video_channels))
                ]
                await self.video.run(shots)
        except (DeviceError, OSError) as exc:
            self._fail("video", f"video stopped: {exc}")

    def _fail(self, what: str, message: str) -> None:
        self.errors[what] = message
        log.warning("%s", message)

    async def stop(self, provider: Any) -> None:
        end = time.monotonic()
        for task in self.tasks:
            task.cancel()
        if self.tasks:
            await asyncio.wait(self.tasks, timeout=STOP_STEP_TIMEOUT_S)
        if self.syslog is not None:
            await self.syslog.stop(STOP_STEP_TIMEOUT_S)
            if self.syslog.stats.error:
                self._fail("syslog", self.syslog.stats.error)
        if self.video is not None:
            try:
                await asyncio.wait_for(self.video.finish(end), STOP_STEP_TIMEOUT_S)
            except TimeoutError:
                self._fail("video", "finishing the video timed out")
            if self.video.stats.error:
                self._fail("video", self.video.stats.error)
        if self.crash_before is not None:
            await self._pull_crashes(provider)
        if self.har is not None:
            await self.har.stop()
            if self.har.stats.error:
                self._fail("har", self.har.stats.error)
            elif self.har.stats.entries == 0:
                s = self.har.stats
                self._fail("har", no_requests_hint(s.log or ProxyLog(), s.address, s.port))

    async def _pull_crashes(self, provider: Any) -> None:
        try:
            after = await asyncio.wait_for(logs.crash_report_names(provider), STOP_STEP_TIMEOUT_S)
            names = new_app_reports(self.crash_before or [], after, self.executable)
            folder = self.out_dir / CRASHLOGS_DIR
            folder.mkdir(exist_ok=True)
            pulled = await asyncio.wait_for(
                logs.pull_crash_reports(provider, names, folder), STOP_STEP_TIMEOUT_S
            )
            self.crash_files = [p.name for p in pulled]
            if pulled:
                log.warning(
                    "%d crash report(s) from the app: %s", len(pulled), ", ".join(self.crash_files)
                )
        except (DeviceError, TimeoutError) as exc:
            self._fail("crashlogs", f"cannot pull crash reports: {exc}")

    # -- results ---------------------------------------------------------------------------------

    @property
    def video_ok(self) -> bool:
        v = self.video
        return (
            v is not None and v.stats.frames > 0 and v.path.exists() and "video" not in self.errors
        )

    @property
    def video_offset_s(self) -> float:
        v = self.video
        if v is None or v.stats.first_t is None:
            return 0.0
        return round(v.stats.first_t - self.start_mono, 3)

    @property
    def syslog_ok(self) -> bool:
        return (
            self.syslog is not None
            and self.syslog.path.exists()
            and self.syslog.stats.lines_seen > 0
        )

    @property
    def crashlogs_ok(self) -> bool:
        return self.crash_files is not None

    @property
    def har_ok(self) -> bool:
        return self.har is not None and self.har.stats.entries > 0 and self.har.path.exists()

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.options.syslog:
            s = self.syslog.stats if self.syslog else None
            out["syslog"] = {
                "linesSeen": s.lines_seen if s else 0,
                "linesKept": s.lines_kept if s else 0,
                "error": self.errors.get("syslog"),
            }
        if self.options.video:
            out["video"] = (
                self.video.summary(self.start_mono)
                if self.video
                else {"error": self.errors.get("video")}
            )
            out["video"]["error"] = self.errors.get("video")
        if self.options.crashlogs:
            out["crashlogs"] = {"files": self.crash_files, "error": self.errors.get("crashlogs")}
        if self.options.har:
            out["har"] = (
                {**self.har.summary(), "error": self.errors.get("har")}
                if self.har
                else {"error": self.errors.get("har")}
            )
        return out
