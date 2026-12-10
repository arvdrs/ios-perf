"""Diagnostics: errors from the device syslog (deduplicated) and crash reports.

Syslog lines look like::

    Nov 18 12:18:57 iPhone AfInvest.MobileApp(CFNetwork)[1381] <Error>: message

Lines without a timestamp continue the previous entry. The app's process is found from its
executable name when known, or else from the PID that system daemons attach to the bundle ID
(``app<com.example.app(UUID)>:1381``).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

LINE_RE = re.compile(
    r"^(?P<ts>[A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2}:\d{2}) (?P<host>\S+) "
    r"(?P<proc>[^\s\[(]+)(?:\((?P<sub>[^)]*)\))?\[(?P<pid>\d+)\] <(?P<level>\w+)>: ?(?P<msg>.*)$"
)
ERROR_LEVELS = frozenset({"Error", "Fault"})
WARNING_LEVELS = frozenset({"Warning"})
CRASH_SUFFIXES = (".ips", ".crash", ".synced", ".txt")

_UUID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
_NORMALIZERS = [
    (re.compile(_UUID), "<uuid>"),
    (re.compile(r"0x[0-9A-Fa-f]+"), "<hex>"),
    (re.compile(r"\d+"), "<n>"),
]


@dataclass
class LogEntry:
    time: datetime | None
    process: str
    subsystem: str | None
    pid: int
    level: str
    message: str


@dataclass(frozen=True)
class RepeatedError:
    process: str
    message: str
    count: int
    first_s: float | None


@dataclass(frozen=True)
class CrashReport:
    name: str
    size_bytes: int


@dataclass
class Diagnostics:
    entries: int = 0
    span_s: float | None = None
    error_lines: int = 0
    warning_lines: int = 0
    errors_by_process: list[tuple[str, int]] = field(default_factory=list)
    top_errors: list[RepeatedError] = field(default_factory=list)
    app_process: str | None = None
    app_lines: int = 0
    app_error_lines: int = 0
    app_errors: list[RepeatedError] = field(default_factory=list)
    #: Error lines from other processes that mention the app (bundle ID or process name).
    system_errors_about_app: int = 0
    crash_reports: list[CrashReport] = field(default_factory=list)
    syslog_available: bool = False


def parse_syslog(lines: Iterable[str], year: int) -> list[LogEntry]:
    entries: list[LogEntry] = []
    for raw in lines:
        line = raw.rstrip("\n")
        m = LINE_RE.match(line)
        if not m:
            if entries and line.strip():
                entries[-1].message += "\n" + line
            continue
        try:
            t: datetime | None = datetime.strptime(f"{year} {m['ts']}", "%Y %b %d %H:%M:%S")
        except ValueError:
            t = None
        entries.append(
            LogEntry(
                time=t,
                process=m["proc"],
                subsystem=m["sub"],
                pid=int(m["pid"]),
                level=m["level"],
                message=m["msg"],
            )
        )
    return entries


def normalize_message(msg: str, limit: int = 160) -> str:
    first = msg.split("\n", 1)[0].strip()
    for rx, repl in _NORMALIZERS:
        first = rx.sub(repl, first)
    return first[:limit]


def find_app_process(
    entries: list[LogEntry], bundle_id: str | None, executable: str | None = None
) -> str | None:
    if executable and any(e.process == executable for e in entries):
        return executable
    if not bundle_id:
        return None
    pid_re = re.compile(r"app<" + re.escape(bundle_id) + r"\([^)]*\)>:(\d+)")
    pids: Counter[int] = Counter()
    for e in entries:
        for pid in pid_re.findall(e.message):
            pids[int(pid)] += 1
    for pid, _ in pids.most_common():
        names = Counter(e.process for e in entries if e.pid == pid)
        if names:
            return names.most_common(1)[0][0]
    return None


def _utc_naive(t: datetime) -> datetime:
    return (t - (t.utcoffset() or timedelta())).replace(tzinfo=None)


def _zone_offset(entries: list[LogEntry], start_utc: datetime) -> timedelta | None:
    """Time-zone offset of the device-local log clock relative to the run start (UTC).

    Syslog has no time zone. The first log line and the run start differ by a whole number of
    15-minute zones plus a few seconds of capture delay; rounding to 15 minutes isolates the zone.
    """
    first = next((e.time for e in entries if e.time), None)
    if first is None:
        return None
    return timedelta(seconds=round((first - start_utc).total_seconds() / 900) * 900)


def _dedupe(entries: Iterable[LogEntry], offset_of: dict[int, float | None]) -> list[RepeatedError]:
    groups: dict[tuple[str, str], list[LogEntry]] = defaultdict(list)
    for e in entries:
        groups[(e.process, normalize_message(e.message))].append(e)
    out = []
    for (proc, _key), items in groups.items():
        sample = items[0].message.split("\n", 1)[0].strip()[:200]
        out.append(
            RepeatedError(
                process=proc, message=sample, count=len(items), first_s=offset_of.get(id(items[0]))
            )
        )
    out.sort(key=lambda r: (-r.count, r.first_s if r.first_s is not None else 0.0))
    return out


def analyze(
    syslog_path: Path | None,
    crashlog_dir: Path | None,
    *,
    bundle_id: str | None,
    executable: str | None = None,
    run_start: datetime | None = None,
    top: int = 10,
) -> Diagnostics:
    diag = Diagnostics()
    if crashlog_dir is not None and crashlog_dir.is_dir():
        diag.crash_reports = [
            CrashReport(name=p.name, size_bytes=p.stat().st_size)
            for p in sorted(crashlog_dir.rglob("*"))
            if p.is_file() and p.suffix.lower() in CRASH_SUFFIXES
        ]
    if syslog_path is None or not syslog_path.is_file():
        return diag
    diag.syslog_available = True
    year = run_start.year if run_start else datetime.now().year
    with syslog_path.open(encoding="utf-8", errors="replace") as fh:
        entries = parse_syslog(fh, year)
    diag.entries = len(entries)
    times = [e.time for e in entries if e.time]
    if times:
        diag.span_s = (max(times) - min(times)).total_seconds()

    offsets: dict[int, float | None] = {}
    if run_start is not None:
        start_utc = _utc_naive(run_start)
        zone = _zone_offset(entries, start_utc)
        if zone is not None:
            for e in entries:
                if e.time is not None:
                    offsets[id(e)] = round((e.time - zone - start_utc).total_seconds(), 1)

    errors = [e for e in entries if e.level in ERROR_LEVELS]
    diag.error_lines = len(errors)
    diag.warning_lines = sum(1 for e in entries if e.level in WARNING_LEVELS)
    diag.errors_by_process = Counter(e.process for e in errors).most_common(top)
    diag.top_errors = _dedupe(errors, offsets)[:top]

    app = find_app_process(entries, bundle_id, executable)
    diag.app_process = app
    if app:
        app_entries = [e for e in entries if e.process == app]
        app_errors = [e for e in app_entries if e.level in ERROR_LEVELS]
        diag.app_lines = len(app_entries)
        diag.app_error_lines = len(app_errors)
        diag.app_errors = _dedupe(app_errors, offsets)[:top]
        needles = [n for n in (bundle_id, app) if n]
        diag.system_errors_about_app = sum(
            1 for e in errors if e.process != app and any(n in e.message for n in needles)
        )
    return diag
