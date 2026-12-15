"""Collector contract.

A collector reads one data source for the whole run and calls ``emit(values)`` whenever it has a
sample; the session stamps the time (or uses ``at``, a time.monotonic() value, for a source with
its own timestamps) and bins everything to 1 s rows. Each collector splits into a
pure parser (unit-tested with recorded payloads) and a small async loop that owns the channel.

All collectors of a run share one tunnel and one Instruments connection (one tunnel per process).
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Protocol

Values = dict[str, float | None]


class Emit(Protocol):
    def __call__(self, values: Values, at: float | None = None) -> None: ...


#: Memory columns are MiB (1024² bytes), the unit Xcode and Instruments show as "MB".
MIB = 1024 * 1024
#: Disk and network columns are decimal KB (1000 bytes), BrowserStack's convention.
KB = 1000

log = logging.getLogger(__name__)


@dataclass
class AppProcess:
    """The app under test, shared by collectors. The PID changes when the app is relaunched."""

    bundle_id: str
    executable: str | None
    pid: int | None = None
    pid_changes: list[tuple[int | None, int | None]] = field(default_factory=list)
    #: (time.monotonic(), new pid) for every change, to know when the app was running.
    pid_times: list[tuple[float, int | None]] = field(default_factory=list)

    def set_pid(self, pid: int | None, now: float | None = None) -> None:
        if pid == self.pid:
            return
        if pid is None:
            log.warning("the app quit: app metrics stop until it is opened again")
        elif self.pid is None:
            log.warning("the app is running again (pid %s)", pid)
        else:
            log.info("the app was relaunched (pid %s -> %s)", self.pid, pid)
        self.pid_changes.append((self.pid, pid))
        self.pid_times.append((time.monotonic() if now is None else now, pid))
        self.pid = pid


class Collector(ABC):
    #: Short name used in logs and coverage output.
    name: str
    #: timeseries.csv columns this collector fills.
    columns: tuple[str, ...]

    @abstractmethod
    async def run(self, emit: Emit) -> None:
        """Collect until cancelled. Must leave its channel cleanly on cancellation."""


def delta(current: float | None, previous: float | None, scale: float = 1.0) -> float | None:
    """Increase of a cumulative counter, scaled; None when unknown or when the counter reset."""
    if current is None or previous is None or current < previous:
        return None
    return round((current - previous) / scale, 3)
