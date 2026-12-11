"""Device log → ``syslog.txt``, filtered to the app (CLAUDE.md section 3: "Filter to the app").

Source: the os_trace relay (structured entries, all processes). Kept: entries from the app's
process (its current PID, or its executable name) and entries from other processes that mention
its bundle ID (launch, RunningBoard state, jetsam / memory kills, crashes). Debug-level entries are
dropped, the app's too: Chrome logged 58k Debug lines in 72 s (11 MB), which would make a 13-minute
session's log >100 MB with nothing the diagnostics use. Lines are written in the classic syslog
format that `analysis.diagnostics` parses::

    Dec 11 15:32:07 <device> proc(subsystem)[pid] <Level>: message

Continuation lines of a multi-line message follow it unchanged.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

from ios_perf.device.types import LogLine

log = logging.getLogger(__name__)

SYSLOG_FILE = "syslog.txt"
FLUSH_EVERY_LINES = 200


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
