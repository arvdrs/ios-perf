"""Run lifecycle: launch timing → record → mark steps → stop → write the result package.

Launch timing (N cold + N warm launches, `app.launch`) runs before recording starts, so the
scenario's timeseries, memory growth and steps do not include the tool's own launches.

Steps can be marked three ways while recording:

* in the run's own terminal: type a step name and press Enter, or with a journey just press Enter
  to start the next expected step (Enter after the last one stops the run);
* from another terminal: ``ios-perf step <name>`` (via the local control server);
* ``ios-perf stop`` or Ctrl+C ends the run.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from ios_perf import events
from ios_perf.app.launch import DEFAULT_BACKGROUND_APP
from ios_perf.model import Threshold
from ios_perf.session import control
from ios_perf.session.artifacts import ArtifactOptions
from ios_perf.session.capture import Capture, CaptureOptions, record
from ios_perf.session.package import output_name, write_package
from ios_perf.session.steps import Journey, JourneyCursor, StepError

log = logging.getLogger(__name__)


@dataclass
class RunOptions:
    bundle_id: str
    name: str
    udid: str | None = None
    duration_s: float | None = None
    launch: bool = True
    #: Cold and warm launches to time before recording; 0 skips launch timing.
    launches: int = 0
    background_app: str = DEFAULT_BACKGROUND_APP
    #: Syslog, video, crash reports and HAR proxy (M7).
    artifacts: ArtifactOptions = field(default_factory=ArtifactOptions)
    journey: Journey | None = None
    out: Path | None = None
    results_dir: Path = Path("results")
    memory_window_s: int = 60
    thresholds: dict[str, Threshold] | None = None
    reports: bool = True
    #: Read step names from this stream (the run's terminal). None: no prompts.
    stdin: TextIO | None = None


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"


@dataclass
class RunSession:
    """State shared by the control server, the terminal reader and the recorder."""

    options: RunOptions
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    capture: Capture | None = None
    out_dir: Path | None = None
    cursor: JourneyCursor | None = None
    state: control.RunState | None = None
    server: control.ControlServer | None = None
    stopping: bool = False
    #: Whether step names are read from the run's terminal.
    terminal: bool = False

    def __post_init__(self) -> None:
        if self.options.journey is not None:
            self.cursor = JourneyCursor(self.options.journey)

    # -- actions shared by every input -----------------------------------------------------------

    def mark(self, name: str) -> dict[str, Any]:
        if self.capture is None:
            raise StepError("recording has not started yet")
        if self.stopping:
            raise StepError("the run is stopping")
        mark = self.capture.steps.mark(name)
        events.emit("step", name=mark.name, t=mark.t)
        log.info("▶ step %r at %s", mark.name, _clock(mark.t))
        if self.cursor is not None:
            if not self.cursor.advance(mark.name):
                log.warning("  %r is not in the journey %s", mark.name, self.cursor.journey.steps)
            if self.terminal:
                log.info("  %s", self.cursor.prompt())
            elif self.cursor.next_step is not None:
                log.info("  next journey step: %r", self.cursor.next_step)
        return {"step": mark.name, "t": mark.t, "clock": _clock(mark.t)}

    def request_stop(self, why: str) -> None:
        if not self.stopping:
            self.stopping = True
            events.emit("phase", phase="stopping", why=why)
            log.info("stopping (%s)…", why)
            self.stop.set()

    def status(self) -> dict[str, Any]:
        cap = self.capture
        elapsed = cap.steps.clock() if cap else 0.0
        return {
            "name": self.options.name,
            "bundleId": self.options.bundle_id,
            "resultsDir": str(self.out_dir) if self.out_dir else None,
            "elapsedS": round(elapsed, 1),
            "step": cap.steps.current if cap else None,
            "steps": len(cap.steps.marks) if cap else 0,
            "nextJourneyStep": self.cursor.next_step if self.cursor else None,
            "stopping": self.stopping,
        }

    # -- control server --------------------------------------------------------------------------

    def frame(self) -> bytes | None:
        cap = self.capture
        video = cap.artifacts.video if cap is not None and cap.artifacts is not None else None
        return video.latest if video is not None else None

    async def handle(self, route: str, body: dict[str, Any]) -> tuple[int, control.Reply]:
        if route == "GET /status":
            return 200, self.status()
        if route == "GET /frame":
            png = self.frame()
            return (200, png) if png else (204, {})
        if route == "POST /step":
            name = body.get("name")
            if not isinstance(name, str):
                return 400, {"error": 'send {"name": "<step>"}'}
            try:
                return 200, self.mark(name)
            except StepError as exc:
                return (409 if self.stopping else 400), {"error": str(exc)}
        if route == "POST /stop":
            self.request_stop("ios-perf stop")
            return 200, {"resultsDir": str(self.out_dir) if self.out_dir else None}
        return 404, {"error": f"unknown request {route}"}

    # -- terminal --------------------------------------------------------------------------------

    def on_line(self, line: str) -> None:
        text = line.strip()
        try:
            if text:
                self.mark(text)
            elif self.cursor is not None:
                if self.cursor.done:
                    self.request_stop("journey finished")
                else:
                    self.mark(str(self.cursor.next_step))
            else:
                log.info("type a step name and press Enter (Ctrl+C or `ios-perf stop` to stop)")
        except StepError as exc:
            log.error("%s", exc)

    def _attach_stdin(self, loop: asyncio.AbstractEventLoop) -> bool:
        stream = self.options.stdin
        if stream is None:
            return False

        fd = stream.fileno()
        pending = bytearray()

        def readable() -> None:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                chunk = b""
            if not chunk:  # EOF: stop listening, keep recording
                loop.remove_reader(fd)
                return
            pending.extend(chunk)
            while b"\n" in pending:
                line, _, rest = bytes(pending).partition(b"\n")
                pending[:] = rest
                self.on_line(line.decode("utf-8", errors="replace"))

        try:
            loop.add_reader(fd, readable)
        except (NotImplementedError, ValueError, OSError):
            return False
        return True

    # -- lifecycle -------------------------------------------------------------------------------

    def _out_dir_for(self, _state: object, _app: object, start: datetime) -> Path:
        o = self.options
        return o.out or o.results_dir / output_name(o.bundle_id, o.name, start)

    async def _on_ready(self, capture: Capture, out_dir: Path) -> None:
        self.capture = capture
        self.out_dir = out_dir
        if self.options.journey is not None:
            capture.journey_steps = list(self.options.journey.steps)
        token = control.new_token()
        self.server = control.ControlServer(token, self.handle)
        port = await self.server.start()
        self.state = control.RunState(
            pid=os.getpid(),
            port=port,
            token=token,
            udid=capture.device.udid,
            bundle_id=capture.app.bundle_id,
            name=self.options.name,
            results_dir=str(out_dir),
            started=capture.start.isoformat(),
        )
        control.write_state(self.state)
        events.emit(
            "recording",
            resultsDir=str(out_dir),
            video=capture.artifacts is not None and capture.artifacts.video is not None,
            durationS=self.options.duration_s,
            pid=os.getpid(),
        )
        events.emit("phase", phase="recording")
        until = f"for {self.options.duration_s:.0f} s" if self.options.duration_s else ""
        log.info("recording %s to %s %s", capture.app.name or capture.app.bundle_id, out_dir, until)
        log.info("mark steps from another terminal: ios-perf step <name>;  stop: ios-perf stop")
        self.terminal = self._attach_stdin(asyncio.get_running_loop())
        if self.terminal:
            if self.cursor is not None:
                log.info("%s", self.cursor.prompt())
            else:
                log.info("or type a step name here and press Enter. Ctrl+C stops the run.")
        else:
            log.info("Ctrl+C stops the run.")

    async def record(self) -> tuple[Capture, Path]:
        loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()

        def first_signal() -> None:
            self.request_stop("Ctrl+C; press again to force")
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.remove_signal_handler(sig)

        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, first_signal)
        o = self.options
        capture_options = CaptureOptions(
            bundle_id=o.bundle_id,
            udid=o.udid,
            duration_s=o.duration_s,
            launch=o.launch,
            launches=o.launches,
            background_app=o.background_app,
            artifacts=o.artifacts,
        )
        try:
            return await record(capture_options, self.stop, self._out_dir_for, self._on_ready)
        finally:
            self.stopping = True
            if o.stdin is not None:
                with contextlib.suppress(Exception):
                    loop.remove_reader(o.stdin.fileno())
            if self.server is not None:
                await self.server.close()


def run(options: RunOptions) -> Path:
    """Record a session and write its result package. Returns the results folder."""
    session = RunSession(options)
    events.emit("phase", phase="preparing")
    try:
        capture, out_dir = asyncio.run(session.record())
        events.emit("phase", phase="packaging", resultsDir=str(out_dir))
        write_package(
            capture,
            out_dir,
            options.name,
            options.memory_window_s,
            options.thresholds,
            reports=options.reports,
        )
    finally:
        if session.state is not None:
            control.remove_state(session.state)
    events.emit("done", resultsDir=str(out_dir))
    events.emit("phase", phase="done")
    return out_dir


def interactive_stdin() -> TextIO | None:
    return sys.stdin if sys.stdin is not None and sys.stdin.isatty() else None
