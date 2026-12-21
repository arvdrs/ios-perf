"""The device log's child process: its stdin protocol and the parent side (`SyslogProcess`)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path

import pytest

from ios_perf.capture import syslog
from ios_perf.capture.syslog import AppLogFilter, SyslogCapture, SyslogProcess
from ios_perf.capture.syslog_worker import serve
from ios_perf.device.types import LogLine

T = datetime(2026, 12, 21, 11, 54, 0)


def entry(pid: int, process: str, message: str) -> LogLine:
    return LogLine(T, pid, process, "Notice", message, None)


def test_serve_writes_after_start_and_follows_pid(tmp_path: Path) -> None:
    async def scenario() -> SyslogCapture:
        feed: asyncio.Queue[LogLine | None] = asyncio.Queue()

        @contextlib.asynccontextmanager
        async def open_lines() -> AsyncIterator[AsyncIterator[LogLine]]:
            async def lines() -> AsyncIterator[LogLine]:
                while (item := await feed.get()) is not None:
                    yield item

            yield lines()

        commands = asyncio.StreamReader()
        cap = SyslogCapture(tmp_path, AppLogFilter("Example", "com.x.app", lambda: None), "iPhone")
        served = asyncio.create_task(serve(cap, commands, open_lines))

        async def settle() -> None:
            for _ in range(5):
                await asyncio.sleep(0)

        await feed.put(entry(10, "Example", "before start: dropped"))
        await settle()
        commands.feed_data(b"pid 10\nstart\n")
        await settle()
        await feed.put(entry(10, "Example", "kept"))
        await feed.put(entry(10, "Helper", "kept by PID"))
        await feed.put(entry(20, "Helper", "other process"))
        await settle()
        commands.feed_data(b"pid 20\n")  # relaunched under another PID
        await settle()
        await feed.put(entry(20, "Helper", "kept by the new PID"))
        await settle()
        commands.feed_eof()  # stop
        await asyncio.wait_for(served, 5)
        return cap

    cap = asyncio.run(scenario())
    text = cap.path.read_text()
    assert "dropped" not in text and "other process" not in text
    assert text.count("kept") == 3
    assert (cap.stats.lines_seen, cap.stats.lines_kept, cap.stats.error) == (4, 3, None)


def test_serve_reports_a_stream_error(tmp_path: Path) -> None:
    @contextlib.asynccontextmanager
    async def open_lines() -> AsyncIterator[AsyncIterator[LogLine]]:
        raise OSError("device gone")
        yield  # pragma: no cover

    async def scenario() -> SyslogCapture:
        cap = SyslogCapture(tmp_path, AppLogFilter("Example", "com.x.app", lambda: None), "iPhone")
        await asyncio.wait_for(serve(cap, asyncio.StreamReader(), open_lines), 5)
        return cap

    cap = asyncio.run(scenario())
    assert cap.stats.error == "syslog stopped: device gone"


FAKE_WORKER = """
import json, sys
seen = [line.strip() for line in sys.stdin]
open(sys.argv[sys.argv.index("--out") + 1] + "/commands.txt", "w").write("\\n".join(seen))
print("some warning on stdout")
print(json.dumps({"linesSeen": 12, "linesKept": 3, "error": None}))
"""


def test_syslog_process_protocol(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "fake_syslog_worker.py").write_text(FAKE_WORKER)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setattr(syslog, "WORKER_MODULE", "fake_syslog_worker")
    monkeypatch.setattr(syslog, "PID_POLL_S", 0.01)
    pid: list[int | None] = [1381]

    async def scenario() -> SyslogProcess:
        proc = SyslogProcess(
            tmp_path, "Example", "com.x.app", "iPhone", "device-id", lambda: pid[0]
        )
        await proc.spawn()
        await proc.begin()
        follow = asyncio.create_task(proc.follow_pid())
        pid[0] = None
        await asyncio.sleep(0.1)
        pid[0] = 2000
        await asyncio.sleep(0.1)
        follow.cancel()
        await proc.stop(10)
        return proc

    proc = asyncio.run(scenario())
    assert (tmp_path / "commands.txt").read_text().splitlines() == [
        "pid 1381",
        "start",
        "pid -",
        "pid 2000",
    ]
    assert (proc.stats.lines_seen, proc.stats.lines_kept, proc.stats.error) == (12, 3, None)


def test_syslog_process_without_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "crashing_worker.py").write_text("import sys\nsys.exit(3)\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setattr(syslog, "WORKER_MODULE", "crashing_worker")

    async def scenario() -> SyslogProcess:
        proc = SyslogProcess(tmp_path, "Example", "com.x.app", "iPhone", "device-id", lambda: 1)
        await proc.spawn()
        await asyncio.sleep(0.2)
        await proc.begin()  # the child is gone: no error here, stop() reports it
        await proc.stop(10)
        return proc

    proc = asyncio.run(scenario())
    assert proc.stats.error == "the device log capture ended without a report (exit 3)"


def test_worker_module_runs_without_a_device(tmp_path: Path) -> None:
    """`python -m ios_perf.capture.syslog_worker` without its UDID reports instead of crashing."""
    out = subprocess.run(
        [
            sys.executable,
            "-m",
            syslog.WORKER_MODULE,
            "--out",
            str(tmp_path),
            "--executable",
            "Example",
            "--bundle-id",
            "com.x.app",
            "--host",
            "iPhone",
        ],
        input="",
        capture_output=True,
        text=True,
        timeout=60,
        env={k: v for k, v in os.environ.items() if k != syslog.UDID_ENV},
    )
    assert out.returncode == 0
    assert '"error": "syslog worker started without IOS_PERF_SYSLOG_UDID"' in out.stdout
