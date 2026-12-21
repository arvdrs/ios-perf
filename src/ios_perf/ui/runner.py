"""One test at a time: start `ios-perf run --events` as a child process and follow it.

The child prints JSON events on stdout (`ios_perf.events`) and its log on stderr. Steps go to its
control server (`session.control`); stop is SIGINT, the same as Ctrl+C in a terminal, so the run
writes its result package as usual. The UI process itself never opens a device tunnel.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ios_perf.capture.har_proxy import DEFAULT_PORT
from ios_perf.session import control
from ios_perf.session.steps import StepError, validate_step_name
from ios_perf.ui.models import model_name

log = logging.getLogger(__name__)

LOG_LINES = 400
#: Phases in which the test is still going (a new one cannot start).
ACTIVE = ("starting_process", "preparing", "checking", "launch_timing", "starting", "recording",
          "stopping", "packaging")  # fmt: skip


class RunnerError(RuntimeError):
    pass


@dataclass
class StartRequest:
    udid: str
    bundle_id: str
    name: str
    launches: int = 5
    journey_file: Path | None = None
    journey_steps: list[str] | None = None
    duration_s: float | None = None
    video: bool = True
    har: bool = False
    har_port: int = DEFAULT_PORT
    syslog: bool = True
    crashlogs: bool = True
    config: Path | None = None
    results_dir: Path | None = None

    def validate(self) -> None:
        if not self.udid:
            raise RunnerError("choose an iPhone")
        if not self.bundle_id:
            raise RunnerError("choose an app")
        if not self.name.strip():
            raise RunnerError("give the test a name, e.g. the build number")
        if not 0 <= self.launches <= 20:
            raise RunnerError("launches must be between 0 and 20")
        if not 1024 <= self.har_port <= 65535:
            raise RunnerError("the proxy port must be between 1024 and 65535")
        if self.duration_s is not None and self.duration_s < 1:
            raise RunnerError("the time limit must be at least 1 second")
        for step in self.journey_steps or []:
            try:
                validate_step_name(step)
            except StepError as exc:
                raise RunnerError(str(exc)) from exc


def run_command(req: StartRequest, journey: Path | None) -> list[str]:
    cmd = [sys.executable, "-m", "ios_perf", "run", "--events"]
    cmd += ["--udid", req.udid, "--app", req.bundle_id, "--name", req.name.strip()]
    cmd += ["--launches", str(req.launches)]
    if journey is not None:
        cmd += ["--journey", str(journey)]
    if req.duration_s is not None:
        cmd += ["--duration", f"{req.duration_s:g}"]
    if req.config is not None:
        cmd += ["--config", str(req.config)]
    for flag, on in (
        ("video", req.video),
        ("har", req.har),
        ("syslog", req.syslog),
        ("crashlogs", req.crashlogs),
    ):
        cmd.append(f"--{flag}" if on else f"--no-{flag}")
    if req.har:
        cmd += ["--har-port", str(req.har_port)]
    return cmd


@dataclass
class Session:
    """What the UI shows about the current (or last) test."""

    request: StartRequest
    phase: str = "starting_process"
    started_at: float = field(default_factory=time.time)
    device: dict[str, Any] = field(default_factory=dict)
    launches: list[dict[str, Any]] = field(default_factory=list)
    launch_count: int = 0
    steps: list[dict[str, Any]] = field(default_factory=list)
    journey: list[str] = field(default_factory=list)
    results_dir: str | None = None
    recording_mono: float | None = None
    recording_at: float | None = None
    ended_mono: float | None = None
    video: bool = False
    proxy: dict[str, Any] | None = None
    #: Latest live capture progress: {"t", "video": {...}, "proxy": {...}}.
    capture: dict[str, Any] = field(default_factory=dict)
    #: Checks before recording, in order: {"key", "label", "status", "detail", "fix"}.
    checks: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    cancelled: bool = False  # stopped from the UI before recording began
    exit_code: int | None = None
    pid: int | None = None
    log: deque[str] = field(default_factory=lambda: deque(maxlen=LOG_LINES))
    log_seq: int = 0

    @property
    def active(self) -> bool:
        return self.phase in ACTIVE

    def elapsed_s(self) -> float:
        if self.recording_mono is None:
            return 0.0
        end = self.ended_mono if self.ended_mono is not None else time.monotonic()
        return max(0.0, end - self.recording_mono)

    def next_step(self) -> str | None:
        done = {s["name"] for s in self.steps}
        for name in self.journey:
            if name not in done:
                return name
        return None

    def snapshot(self, log_after: int = 0) -> dict[str, Any]:
        r = self.request
        lines = list(self.log)
        first_seq = self.log_seq - len(lines)
        if log_after > self.log_seq:  # the client followed an earlier test
            log_after = 0
        new = lines[max(0, log_after - first_seq) :] if log_after > first_seq else lines
        return {
            "phase": self.phase,
            "active": self.active,
            "name": r.name,
            "bundleId": r.bundle_id,
            "udid": r.udid,
            "options": {
                "launches": r.launches,
                "video": r.video,
                "har": r.har,
                "harPort": r.har_port,
                "syslog": r.syslog,
                "crashlogs": r.crashlogs,
                "durationS": r.duration_s,
            },
            "device": self.device,
            "launches": self.launches,
            "launchCount": self.launch_count,
            "steps": self.steps,
            "journey": self.journey,
            "nextStep": self.next_step(),
            "resultsDir": self.results_dir,
            "resultsFolder": Path(self.results_dir).name if self.results_dir else None,
            "elapsedS": round(self.elapsed_s(), 1),
            "recordingAt": self.recording_at,
            "startedAt": self.started_at,
            "video": self.video,
            "proxy": self.proxy,
            "capture": self.capture,
            "checks": self.checks,
            "checksFailed": any(c.get("status") == "fail" for c in self.checks),
            "error": self.error,
            "exitCode": self.exit_code,
            "cancelled": self.cancelled,
            "log": new,
            "logSeq": self.log_seq,
        }


class Runner:
    """Starts and follows one `ios-perf run` child process at a time."""

    def __init__(self, cwd: Path | None = None) -> None:
        self.cwd = cwd or Path.cwd()
        self.session: Session | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.RLock()
        self._journey_tmp: Path | None = None

    # -- start ---------------------------------------------------------------------------------

    def start(self, req: StartRequest) -> Session:
        req.validate()
        with self._lock:
            if self.session is not None and self.session.active:
                raise RunnerError("a test is already running; stop it first")
            journey = self._journey_file(req)
            session = Session(request=req)
            if req.journey_steps:
                session.journey = list(req.journey_steps)
            elif journey is not None:
                session.journey = _journey_steps(journey)
            cmd = run_command(req, journey)
            log.info("starting: %s", " ".join(cmd[1:]))
            env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=self.cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    start_new_session=True,  # Ctrl+C on the UI's terminal must not stop the test
                )
            except OSError as exc:
                raise RunnerError(f"cannot start ios-perf run: {exc}") from exc
            session.pid = proc.pid
            self._proc = proc
            self.session = session
        threading.Thread(target=self._read_events, args=(proc, session), daemon=True).start()
        threading.Thread(target=self._read_log, args=(proc, session), daemon=True).start()
        threading.Thread(target=self._wait, args=(proc, session), daemon=True).start()
        return session

    def _journey_file(self, req: StartRequest) -> Path | None:
        if req.journey_steps:
            fd, name = tempfile.mkstemp(prefix="ios-perf-journey-", suffix=".yaml")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                yaml.safe_dump({"app": req.bundle_id, "steps": req.journey_steps}, fh)
            self._journey_tmp = Path(name)
            return self._journey_tmp
        return req.journey_file

    # -- child process output --------------------------------------------------------------------

    def _read_events(self, proc: subprocess.Popen[str], session: Session) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                self._add_log(session, line)
                continue
            if isinstance(event, dict):
                with self._lock:
                    apply_event(session, event)

    def _read_log(self, proc: subprocess.Popen[str], session: Session) -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            self._add_log(session, line.rstrip("\n"))

    def _add_log(self, session: Session, line: str) -> None:
        with self._lock:
            session.log.append(line)
            session.log_seq += 1

    def _wait(self, proc: subprocess.Popen[str], session: Session) -> None:
        code = proc.wait()
        with self._lock:
            session.exit_code = code
            if session.ended_mono is None:
                session.ended_mono = time.monotonic()
            if session.phase != "done":
                session.phase = "failed"
                if session.cancelled:
                    session.error = "cancelled before recording started; nothing was recorded"
                elif not session.error:
                    session.error = (
                        "the test was cancelled"
                        if code in (130, -signal.SIGINT, -signal.SIGKILL)
                        else f"ios-perf run ended with exit code {code}; see the log"
                    )
            if self._journey_tmp is not None:
                with contextlib.suppress(OSError):
                    self._journey_tmp.unlink()
                self._journey_tmp = None

    # -- actions while running -----------------------------------------------------------------

    def _run_state(self) -> control.RunState:
        session = self.session
        if session is None or not session.active:
            raise RunnerError("no test is running")
        for state in control.active_runs():
            if state.pid == session.pid:
                return state
        raise RunnerError("recording has not started yet")

    def mark_step(self, name: str) -> dict[str, Any]:
        try:
            clean = validate_step_name(name)
        except StepError as exc:
            raise RunnerError(str(exc)) from exc
        with self._lock:
            state = self._run_state()
        try:
            return control.request(state, "POST", "/step", {"name": clean})
        except control.ControlError as exc:
            raise RunnerError(str(exc)) from exc

    def frame(self) -> bytes | None:
        with self._lock:
            session = self.session
            if session is None or session.phase not in ("recording", "stopping"):
                return None
            try:
                state = self._run_state()
            except RunnerError:
                return None
        try:
            return control.request_frame(state)
        except control.ControlError:
            return None

    def stop(self) -> None:
        """Stop recording and write the result package (like Ctrl+C)."""
        with self._lock:
            session, proc = self.session, self._proc
            if session is None or proc is None or not session.active:
                raise RunnerError("no test is running")
            if session.phase in ("stopping", "packaging"):
                return
            before_recording = session.phase != "recording"
            session.cancelled = before_recording
            session.phase = "stopping"
        _signal(proc, signal.SIGINT)
        if before_recording:
            # Nothing recorded yet: a second Ctrl+C ends the process instead of packaging.
            threading.Timer(0.5, _signal, args=(proc, signal.SIGINT)).start()

    def shutdown(self) -> None:
        """UI is closing: stop a running test cleanly, wait a little for its package."""
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        with contextlib.suppress(RunnerError):
            self.stop()
        try:
            proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()

    def snapshot(self, log_after: int = 0) -> dict[str, Any] | None:
        with self._lock:
            return None if self.session is None else self.session.snapshot(log_after)


def _signal(proc: subprocess.Popen[str], sig: int) -> None:
    if proc.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(sig)


def _journey_steps(path: Path) -> list[str]:
    from ios_perf.session.steps import load_journey

    try:
        return list(load_journey(path).steps)
    except StepError:
        return []


def apply_event(session: Session, event: dict[str, Any]) -> None:
    """Update the session from one event of `ios-perf run --events`."""
    kind = event.get("event")
    if kind == "phase":
        phase = str(event.get("phase"))
        # a stop asked from the UI shows "stopping" at once; keep it until packaging
        if not (session.phase == "stopping" and phase in ("recording", "starting")):
            session.phase = phase
        if phase == "launch_timing":
            session.launch_count = int(event.get("count") or 0)
        if phase in ("stopping", "packaging") and session.ended_mono is None:
            session.ended_mono = time.monotonic()
        if event.get("resultsDir"):
            session.results_dir = str(event["resultsDir"])
    elif kind == "device":
        session.device = {k: v for k, v in event.items() if k != "event"}
        session.device["modelName"] = model_name(session.device.get("model"))
    elif kind == "launch":
        session.launches.append({k: v for k, v in event.items() if k != "event"})
    elif kind == "recording":
        session.results_dir = str(event.get("resultsDir") or "") or None
        session.recording_mono = time.monotonic()
        session.recording_at = time.time()
        session.video = bool(event.get("video"))
    elif kind == "proxy":
        session.proxy = {
            "address": event.get("address"),
            "port": event.get("port"),
            "name": event.get("name"),
        }
    elif kind == "capture":
        session.capture = {k: v for k, v in event.items() if k != "event"}
    elif kind == "check":
        check = {k: event.get(k) for k in ("key", "label", "status", "detail", "fix")}
        for i, old in enumerate(session.checks):
            if old.get("key") == check["key"]:
                session.checks[i] = check
                break
        else:
            session.checks.append(check)
    elif kind == "step":
        session.steps.append({"name": event.get("name"), "t": event.get("t")})
    elif kind == "done":
        session.results_dir = str(event.get("resultsDir") or session.results_dir or "") or None
    elif kind == "error":
        session.error = str(event.get("message") or "the run failed")
