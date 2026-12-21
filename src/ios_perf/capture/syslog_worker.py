"""The device log capture as a child process: ``python -m ios_perf.capture.syslog_worker``.

Why a separate process (found on Linux, 2026-12-21, see `docs/linux_notes.md`): the os_trace relay
sends every process's log, 4,000–5,000 entries/s while a tester uses the phone, and each entry
costs ~115 µs of pure-Python parsing. In the run process that work, plus carrying the bytes
through the userspace tunnel, pinned the single event loop at 100 % of a core: the polled
collectors slipped (network sampled 81 % of the seconds, battery 89 %) and the video dropped to
4 fps. With the log off, the same scenario kept every collector at 94–100 % and video at 7 fps.

Here the log is read over plain lockdown (usbmuxd, no tunnel; the run process keeps the one
tunnel), filtered and written to ``syslog.txt`` on its own core.

Protocol with `capture.syslog.SyslogProcess`, one text line each:

* parent → child on stdin: ``pid <n>`` / ``pid -`` (the app's current PID), ``start`` (entries
  before it are dropped: the child connects early, before the run clock starts); end of input
  means stop.
* child → parent on stdout, once, when it ends: ``{"linesSeen", "linesKept", "error"}``.

The UDID comes in the environment (`UDID_ENV`), never on the command line (`ps` shows that).
The child ignores SIGINT and runs in its own session: the run process decides when it stops.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path

from ios_perf.capture.syslog import UDID_ENV, AppLogFilter, SyslogCapture, SyslogStats
from ios_perf.device.types import LogLine

log = logging.getLogger(__name__)

#: Opens the device log stream: an async context manager yielding the entries.
OpenLines = Callable[[], AbstractAsyncContextManager[AsyncIterator[LogLine]]]


def device_lines(udid: str) -> OpenLines:
    """The os_trace stream of `udid` over plain lockdown (no tunnel)."""
    from ios_perf.device import connection, logs

    @contextlib.asynccontextmanager
    async def open_lines() -> AsyncIterator[AsyncIterator[LogLine]]:
        async with connection.open_lockdown(udid) as lockdown, logs.log_lines(lockdown) as lines:
            yield lines

    return open_lines


async def serve(
    capture: SyslogCapture, commands: asyncio.StreamReader, open_lines: OpenLines
) -> None:
    """Stream into `capture` until `commands` ends (stop) or the stream ends (error in stats)."""
    pid: list[int | None] = [None]
    started = asyncio.Event()
    capture.filter.app_pid = lambda: pid[0]

    async def after_start(lines: AsyncIterator[LogLine]) -> AsyncIterator[LogLine]:
        async for entry in lines:
            if started.is_set():
                yield entry

    async def stream() -> None:
        try:
            async with open_lines() as lines:
                await capture.run(after_start(lines))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            capture.stats.error = f"syslog stopped: {exc}"
            log.warning("%s", capture.stats.error)

    task = asyncio.create_task(stream(), name="syslog-stream")
    try:
        while not task.done():
            read = asyncio.ensure_future(commands.readline())
            await asyncio.wait({task, read}, return_when=asyncio.FIRST_COMPLETED)
            if not read.done():
                read.cancel()
                break
            line = read.result().decode("utf-8", "replace").strip()
            if not line:
                break  # end of input: the run is stopping
            if line == "start":
                started.set()
            elif line.startswith("pid "):
                value = line[4:].strip()
                pid[0] = int(value) if value.isdigit() else None
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _stdin_reader() -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    return reader


async def _main(args: argparse.Namespace, udid: str) -> SyslogStats:
    capture = SyslogCapture(
        Path(args.out), AppLogFilter(args.executable, args.bundle_id, lambda: None), args.host
    )
    await serve(capture, await _stdin_reader(), device_lines(udid))
    return capture.stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ios_perf.capture.syslog_worker")
    parser.add_argument("--out", required=True)
    parser.add_argument("--executable", required=True)
    parser.add_argument("--bundle-id", required=True)
    parser.add_argument("--host", required=True)
    args = parser.parse_args(argv)
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the run process stops us (end of stdin)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    udid = os.environ.get(UDID_ENV)
    if not udid:
        stats = SyslogStats(error=f"syslog worker started without {UDID_ENV}")
    else:
        stats = asyncio.run(_main(args, udid))
    out = {"linesSeen": stats.lines_seen, "linesKept": stats.lines_kept, "error": stats.error}
    print(json.dumps(out), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
