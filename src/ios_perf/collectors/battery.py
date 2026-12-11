"""Battery level, current, voltage, temperature and mAh consumed, polled once a second.

``battery_mah`` is cumulative mAh consumed since the run started (start remaining - current
remaining). It is device-wide and only meaningful unplugged: while the phone charges it goes
negative, and the result marks battery consumption as not measured.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ios_perf.collectors.base import Collector, Emit, Values
from ios_perf.device import instruments
from ios_perf.device.info import battery_from_registry
from ios_perf.device.types import BatteryState

log = logging.getLogger(__name__)

INTERVAL_S = 1.0


class BatteryParser:
    def __init__(self) -> None:
        self.start_mah: int | None = None
        self.first: BatteryState | None = None
        self.last: BatteryState | None = None
        self.charging_seen = False

    def feed(self, raw: dict[str, Any] | None) -> Values | None:
        if not raw:
            return None
        b = battery_from_registry(raw)
        if self.first is None:
            self.first = b
        self.last = b
        if b.charging or b.external_power:
            self.charging_seen = True
        if self.start_mah is None and b.remaining_mah is not None:
            self.start_mah = b.remaining_mah
        consumed = (
            None
            if self.start_mah is None or b.remaining_mah is None
            else float(self.start_mah - b.remaining_mah)
        )
        return {
            "battery_mah": consumed,
            "battery_pct": None if b.level_pct is None else float(b.level_pct),
            "current_ma": None if b.current_ma is None else float(b.current_ma),
            "voltage_mv": None if b.voltage_mv is None else float(b.voltage_mv),
            "temp_c": b.temp_c,
        }


class BatteryCollector(Collector):
    name = "battery"
    columns = ("battery_mah", "battery_pct", "current_ma", "voltage_mv", "temp_c")

    def __init__(self, provider: Any) -> None:
        self.provider = provider
        self.parser = BatteryParser()

    async def run(self, emit: Emit) -> None:
        async with instruments.diagnostics(self.provider) as svc:
            next_t = time.monotonic()
            while True:
                values = self.parser.feed(await svc.get_battery())
                if values:
                    emit(values)
                next_t += INTERVAL_S
                await asyncio.sleep(max(0.0, next_t - time.monotonic()))
