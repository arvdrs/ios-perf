"""Device log → ``syslog.txt``, filtered to the app (CLAUDE.md section 3: "Filter to the app").

Source: the os_trace relay (structured entries, all processes). Kept: entries from the app's
process (its current PID, or its executable name) and entries from other processes that mention
its bundle ID (launch, RunningBoard state, jetsam / memory kills, crashes). Debug-level entries are
dropped, the app's too: Chrome logged 58k Debug lines in 72 s (11 MB), which would make a 13-minute
session's log >100 MB with nothing the diagnostics use. Lines are written in the classic syslog
format that `analysis.diagnostics` parses::

    Dec 11 15:32:07 <device> proc(subsystem)[pid] <Level>: message

Continuation lines of a multi-line message follow it unchanged.

During a run the capture works in a child process (`SyslogProcess` here, `syslog_worker` there),
so the log stream cannot delay the collectors on the run's event loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

from ios_perf.device.types import LogLine

log = logging.getLogger(__name__)

SYSLOG_FILE = "syslog.txt"
FLUSH_EVERY_LINES = 200
#: The child process's module and the environment variable that gives it the device.
WORKER_MODULE = "ios_perf.capture.syslog_worker"
UDID_ENV = "IOS_PERF_SYSLOG_UDID"
#: How often the app's PID is checked for a change (relaunch) and sent to the child.
PID_POLL_S = 0.5


@dataclass
class AppLogFilter:
    executable: str
    bundle_id: str
    app_pid: Callable[[], int | None]

    def keep(self, entry: LogLine) -> bool:
        if entry.level == "Debug":
            return False  # Chrome alone logs ~800 Debug lines/s; see the module docstring
        if entry.pid == self.app_pid() or entry.process == self.executable:
            return True
        return self.bundle_id in entry.message


def host_name(device_name: str | None) -> str:
    """The device name as one token (the syslog format has no spaces in the host field)."""
    name = re.sub(r"\s+", "-", (device_name or "").strip())
    return name or "iPhone"


def format_line(entry: LogLine, host: str) -> str:
    stamp = f"{entry.time:%b} {entry.time.day:2d} {entry.time:%H:%M:%S}"
    sub = f"({entry.subsystem})" if entry.subsystem else ""
    return f"{stamp} {host} {entry.process}{sub}[{entry.pid}] <{entry.level}>: {entry.message}"


@dataclass
class SyslogStats:
    lines_seen: int = 0
    lines_kept: int = 0
    error: str | None = None


class SyslogCapture:
    """Writes the app's log entries to `out_dir/syslog.txt` as they arrive."""

    def __init__(self, out_dir: Path, log_filter: AppLogFilter, host: str) -> None:
        self.path = out_dir / SYSLOG_FILE
        self.filter = log_filter
        self.host = host
        self.stats = SyslogStats()

    async def run(self, entries: AsyncIterator[LogLine]) -> None:
        unflushed = 0
        with self.path.open("w", encoding="utf-8") as fh:
            async for entry in entries:
                self.stats.lines_seen += 1
                if not self.filter.keep(entry):
                    continue
                fh.write(format_line(entry, self.host) + "\n")
                self.stats.lines_kept += 1
                unflushed += 1
                if unflushed >= FLUSH_EVERY_LINES:
                    fh.flush()  # keep the file useful if the run is killed
                    unflushed = 0


class SyslogProcess:
    """The app's device log written to `out_dir/syslog.txt` by a child process.

    `spawn()` early (it connects to the device), `begin()` when recording starts, `follow_pid()`
    as a task while recording, `stop()` at the end; `stats` is filled by then.
    """

    def __init__(
        self,
        out_dir: Path,
        executable: str,
        bundle_id: str,
        host: str,
        udid: str,
        app_pid: Callable[[], int | None],
    ) -> None:
        self.out_dir = out_dir
        self.path = out_dir / SYSLOG_FILE
        self.executable = executable
        self.bundle_id = bundle_id
        self.host = host
        self.udid = udid
        self.app_pid = app_pid
        self.stats = SyslogStats()
        self._proc: asyncio.subprocess.Process | None = None
        self._sent_pid: int | None = None

    async def spawn(self) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            WORKER_MODULE,
            "--out",
            str(self.out_dir),
            "--executable",
            self.executable,
            "--bundle-id",
            self.bundle_id,
            "--host",
            self.host,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            env={**os.environ, UDID_ENV: self.udid},
            start_new_session=True,  # Ctrl+C in the terminal goes to the run, not to the child
        )

    async def begin(self) -> None:
        await self._send_pid()
        await self._send("start")

    async def follow_pid(self) -> None:
        while True:
            await asyncio.sleep(PID_POLL_S)
            if self.app_pid() != self._sent_pid:
                await self._send_pid()

    async def _send_pid(self) -> None:
        pid = self.app_pid()
        self._sent_pid = pid
        await self._send(f"pid {pid if pid is not None else '-'}")

    async def _send(self, line: str) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            return
        try:
            proc.stdin.write(line.encode() + b"\n")
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):  # the child ended; stop() reports why
            pass

    async def stop(self, timeout: float) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()  # end of input: the child stops and reports
        try:
            out = await asyncio.wait_for(proc.stdout.read(), timeout) if proc.stdout else b""
            await asyncio.wait_for(proc.wait(), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            self.stats.error = "the device log capture did not stop in time"
            return
        lines = out.decode("utf-8", "replace").strip().splitlines()
        try:
            report = json.loads(lines[-1]) if lines else None
        except json.JSONDecodeError:
            report = None
        if not isinstance(report, dict):
            self.stats.error = (
                f"the device log capture ended without a report (exit {proc.returncode})"
            )
            return
        self.stats = SyslogStats(
            lines_seen=int(report.get("linesSeen") or 0),
            lines_kept=int(report.get("linesKept") or 0),
            error=report.get("error"),
        )
