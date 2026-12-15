"""Per-app energy from Xcode's Energy Impact gauge (``debug-gauge-data-providers.Energy``).

iOS estimates the energy each source costs the app: CPU, GPU, display, networking (radio wake-ups
show as a large "overhead" burst) and location. The values are Xcode's unitless energy-impact
score, a level per moment rather than a running total, and not mAh: Apple publishes no
conversion. They come from iOS's own model, so they are valid while the phone charges, unlike
battery mAh.

The gauge is bound to a PID, so it is reopened when the app is relaunched.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any

from ios_perf.collectors.base import AppProcess, Collector, Emit, Values
from ios_perf.device import instruments

log = logging.getLogger(__name__)

INTERVAL_S = 1.0
#: How often to look for the app while it is not running.
WAIT_S = 1.0

#: timeseries column -> gauge attribute.
SOURCES: dict[str, str] = {
    "energy": "energy.cost",
    "energy_cpu": "energy.cpu.cost",
    "energy_gpu": "energy.gpu.cost",
    "energy_display": "energy.display.cost",
    "energy_net": "energy.networking.cost",
    "energy_location": "energy.location.cost",
    "energy_overhead": "energy.overhead",
}
COLUMNS = tuple(SOURCES)
#: Seconds since the gauge started, per sample. Its first sample (0) is a warm-up: the display
#: cost is still 0 there.
_AGE = "kIDEGaugeSecondsSinceInitialQueryKey"


def _number(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return round(v, 2) if v >= 0 else None  # -1 means "not available"


class EnergyParser:
    def feed(self, pid: int, sample: Mapping[Any, Any]) -> Values | None:
        record = sample.get(pid, sample.get(str(pid)))
        if not isinstance(record, Mapping):
            return None
        if record.get(_AGE) == 0:
            return None
        values = {col: _number(record.get(key)) for col, key in SOURCES.items()}
        return values if values["energy"] is not None else None


class EnergyCollector(Collector):
    name = "energy"
    columns = COLUMNS

    def __init__(self, dvt_conn: Any, app: AppProcess) -> None:
        self.dvt = dvt_conn
        self.app = app
        self.parser = EnergyParser()

    async def run(self, emit: Emit) -> None:
        while True:
            pid = self.app.pid
            if pid is None:
                await asyncio.sleep(WAIT_S)
                continue
            log.debug("energy gauge on pid %s", pid)
            async with instruments.energy_gauge(self.dvt, pid) as samples:
                next_at = time.monotonic()
                async for sample in samples:
                    if self.app.pid != pid:
                        break  # relaunched: reopen on the new PID
                    values = self.parser.feed(pid, sample)
                    if values:
                        emit(values)
                    next_at += INTERVAL_S
                    await asyncio.sleep(max(0.0, next_at - time.monotonic()))
