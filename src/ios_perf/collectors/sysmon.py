"""CPU, threads, context switches, app memory, disk I/O and device memory from sysmontap."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ios_perf.collectors.base import KB, MIB, AppProcess, Collector, Emit, Values, delta
from ios_perf.device import instruments

log = logging.getLogger(__name__)

#: Requested in this order; sysmontap answers each process as a list in the same order.
PROCESS_ATTRS = [
    "pid",
    "name",
    "cpuUsage",
    "threadCount",
    "ctxSwitch",
    "physFootprint",
    "memAnon",
    "memCompressed",
    "memPurgeable",
    "memResidentSize",
    "diskBytesRead",
    "diskBytesWritten",
]
#: System memory counters, in pages. active + inactive + wire + compressor + free + speculative
#: = physMemSize (checked on iOS 27).
SYSTEM_ATTRS = [
    "physMemSize",
    "vmFreeCount",
    "vmActiveCount",
    "vmInactiveCount",
    "vmWireCount",
    "vmCompressorPageCount",
    "vmSpeculativeCount",
]
INTERVAL_MS = 1000
#: Columns filled from the app's own process entry (the rest of the collector's are device-wide).
APP_COLUMNS = (
    "cpu_pct",
    "threads",
    "ctx_switches",
    "mem_footprint_mb",
    "mem_anon_mb",
    "mem_compressed_mb",
    "mem_purgeable_mb",
    "mem_resident_mb",
    "disk_read_kb",
    "disk_write_kb",
)


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _mib(v: Any) -> float | None:
    return None if v is None else round(float(v) / MIB, 2)


class SysmonParser:
    """Turns raw sysmontap rows into timeseries values for the app and the device."""

    def __init__(
        self,
        app: AppProcess,
        page_size: int = instruments.PAGE_SIZE_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.page_size = page_size
        self.clock = clock
        self.total_mb: float | None = None
        self._disk: tuple[int, float | None, float | None] | None = None  # pid, read, write
        self._last: tuple[int, dict[str, Any]] | None = None
        self._fresh: tuple[int, float] | None = None  # pid, clock() of its last listed entry

    def last_fresh(self, pid: int) -> float | None:
        """When a row last listed `pid` itself (``clock()``); later values for it were repeated."""
        return self._fresh[1] if self._fresh is not None and self._fresh[0] == pid else None

    def feed(self, row: Any) -> list[Values]:
        if not isinstance(row, Mapping):
            return []
        out: list[Values] = []
        system = row.get("System")
        if isinstance(system, Sequence) and not isinstance(system, str):
            values = self.system(system)
            if values:
                out.append(values)
        processes = row.get("Processes")
        if isinstance(processes, Mapping):
            values = self.process(processes)
            if values:
                out.append(values)
        return out

    def system(self, raw: Sequence[Any]) -> Values:
        s = dict(zip(SYSTEM_ATTRS, raw, strict=False))
        try:
            phys = float(s["physMemSize"])
            used = float(s["vmActiveCount"]) + float(s["vmWireCount"])
            used += float(s["vmCompressorPageCount"])
        except (KeyError, TypeError, ValueError):
            return {}
        page_mib = self.page_size / MIB
        self.total_mb = round(phys * page_mib, 2)
        return {
            "dev_mem_used_mb": round(used * page_mib, 2),
            "dev_mem_free_mb": round((phys - used) * page_mib, 2),
        }

    def _find(self, processes: Mapping[Any, Any]) -> dict[str, Any] | None:
        """The app's entry in this row, or its last entry when the row omits it.

        After its first two rows sysmontap lists only processes whose values changed (verified on
        iOS 27), so an app missing from a row is unchanged, not gone. Exits and relaunches are
        tracked by the session's app watcher, which updates ``app.pid`` and clears values repeated
        after the app had ended (`last_fresh`).
        """
        pid = self.app.pid
        if pid is None:
            self._last = None
            return None
        raw = processes.get(pid)
        if isinstance(raw, Sequence) and not isinstance(raw, str):
            entry = dict(zip(PROCESS_ATTRS, raw, strict=False))
            self._last = (pid, entry)
            self._fresh = (pid, self.clock())
            return entry
        if self._last is not None and self._last[0] == pid:
            return self._last[1]
        return None

    def process(self, processes: Mapping[Any, Any]) -> Values:
        entry = self._find(processes)
        if entry is None:
            self._disk = None
            return {}
        pid = int(entry["pid"])
        read, write = _num(entry.get("diskBytesRead")), _num(entry.get("diskBytesWritten"))
        prev = self._disk if self._disk and self._disk[0] == pid else None
        self._disk = (pid, read, write)
        threads = entry.get("threadCount")
        return {
            "cpu_pct": (
                None if entry.get("cpuUsage") is None else round(float(entry["cpuUsage"]), 3)
            ),
            "threads": None if threads is None else float(threads),
            "ctx_switches": _num(entry.get("ctxSwitch")),
            "mem_footprint_mb": _mib(entry.get("physFootprint")),
            "mem_anon_mb": _mib(entry.get("memAnon")),
            "mem_compressed_mb": _mib(entry.get("memCompressed")),
            "mem_purgeable_mb": _mib(entry.get("memPurgeable")),
            "mem_resident_mb": _mib(entry.get("memResidentSize")),
            "disk_read_kb": delta(read, prev[1] if prev else None, KB),
            "disk_write_kb": delta(write, prev[2] if prev else None, KB),
        }


class SysmonCollector(Collector):
    name = "sysmon"
    columns = (
        "cpu_pct",
        "threads",
        "ctx_switches",
        "mem_footprint_mb",
        "mem_anon_mb",
        "mem_compressed_mb",
        "mem_purgeable_mb",
        "mem_resident_mb",
        "dev_mem_used_mb",
        "dev_mem_free_mb",
        "disk_read_kb",
        "disk_write_kb",
    )

    def __init__(self, dvt_conn: Any, app: AppProcess) -> None:
        self.dvt = dvt_conn
        self.parser = SysmonParser(app)

    async def run(self, emit: Emit) -> None:
        async with instruments.sysmontap(
            self.dvt, PROCESS_ATTRS, SYSTEM_ATTRS, INTERVAL_MS
        ) as rows:
            async for row in rows:
                for values in self.parser.feed(row):
                    emit(values)
