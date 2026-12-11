"""Device syslog and crash reports (adapter over pymobiledevice3 11.75.0).

Verified on iOS 27.2.1 (2026-12-11): the os_trace relay streams ~1300–2100 entries/s (all
levels, structured: pid, process path, level, subsystem); the crash report copy service lists
``/<Process>-<date>.ips`` files plus folders (``Retired``, ``DiagnosticLogs`` …).
Both work through the RSD shims on the tunnel and through plain lockdown.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any

from pymobiledevice3.services.crash_reports import CrashReportsManager
from pymobiledevice3.services.os_trace import OsTraceService

from ios_perf.device.connection import translate
from ios_perf.device.types import ErrorKind, LogLine

log = logging.getLogger(__name__)


_LEVELS = {
    0x00: "Notice",
    0x01: "Info",
    0x02: "Debug",
    0x03: "Notice",
    0x10: "Error",
    0x11: "Fault",
}


def _log_line(entry: Any) -> LogLine:
    label = getattr(entry, "label", None)
    level = _LEVELS.get(int(getattr(entry, "level", 0)), "Notice")
    return LogLine(
        time=entry.timestamp,
        pid=int(entry.pid),
        process=PurePosixPath(str(entry.filename or "")).name or "?",
        level=level,
        message=str(entry.message or ""),
        subsystem=getattr(label, "subsystem", None) or None,
        category=getattr(label, "category", None) or None,
    )


@asynccontextmanager
async def log_lines(provider: Any) -> AsyncIterator[AsyncIterator[LogLine]]:
    """Stream the device log (all processes, all levels) from the os_trace relay.

    The older syslog relay (``com.apple.syslog_relay``) went silent on iOS 27.2.1 after a few
    sessions (0 lines over USB and the tunnel while os_trace kept streaming), so it is not used.
    """
    try:
        service = OsTraceService(provider)
        await service.__aenter__()
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc

    async def lines() -> AsyncIterator[LogLine]:
        try:
            async for entry in service.syslog(pid=-1):
                yield _log_line(entry)
        except Exception as exc:
            raise translate(exc, ErrorKind.SERVICE) from exc

    try:
        yield lines()
    finally:
        try:
            await service.__aexit__(None, None, None)
        except Exception:
            log.debug("closing the os_trace relay failed", exc_info=True)


async def crash_report_names(provider: Any) -> list[str]:
    """Files directly in the device's crash report folder (``/Name-date.ips``), after a flush."""
    try:
        async with CrashReportsManager(provider) as manager:
            try:
                await manager.flush()
            except Exception:  # an older device without the mover still lists its reports
                log.debug("crash report flush failed", exc_info=True)
            return [n for n in await manager.ls("/", depth=1) if n.count("/") == 1]
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc


async def pull_crash_reports(provider: Any, names: list[str], out_dir: Path) -> list[Path]:
    """Copy the named reports (from `crash_report_names`) into `out_dir`; nothing is erased."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pulled = []
    try:
        async with CrashReportsManager(provider) as manager:
            for name in names:
                await manager.pull(str(out_dir), entry=name, erase=False, progress_bar=False)
                path = out_dir / Path(name).name
                if path.exists():
                    pulled.append(path)
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    return pulled
