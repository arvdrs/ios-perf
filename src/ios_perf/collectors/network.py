"""Per-app network bytes from Xcode's network gauge (NetworkStatistics), per PID.

The gauge is bound to a PID, so the channel is reopened when the app is relaunched.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from ios_perf.collectors.base import KB, AppProcess, Collector, Emit, Values, delta
from ios_perf.device import instruments

log = logging.getLogger(__name__)

INTERVAL_MS = 1000
#: How often to look for the app while it is not running.
WAIT_S = 1.0


class NetworkParser:
    """Cumulative per-PID byte counters → per-sample KB deltas."""

    def __init__(self) -> None:
        self._prev: tuple[int, float | None, float | None] | None = None

    def reset(self) -> None:
        self._prev = None

    def feed(self, pid: int, sample: Mapping[Any, Any]) -> Values | None:
        record = sample.get(pid)
        if not isinstance(record, Mapping):
            return None
        rx, tx = record.get("net.rx.bytes"), record.get("net.tx.bytes")
        rx_f = None if rx is None else float(rx)
        tx_f = None if tx is None else float(tx)
        prev = self._prev if self._prev and self._prev[0] == pid else None
        self._prev = (pid, rx_f, tx_f)
        if prev is None:
            return None  # first sample of this PID only sets the baseline
        return {
            "net_rx_kb": delta(rx_f, prev[1], KB),
            "net_tx_kb": delta(tx_f, prev[2], KB),
        }


class NetworkCollector(Collector):
    name = "network"
    columns = ("net_rx_kb", "net_tx_kb")

    def __init__(self, dvt_conn: Any, app: AppProcess) -> None:
        self.dvt = dvt_conn
        self.app = app
        self.parser = NetworkParser()

    async def run(self, emit: Emit) -> None:
        while True:
            pid = self.app.pid
            if pid is None:
                await asyncio.sleep(WAIT_S)
                continue
            self.parser.reset()
            log.debug("network gauge on pid %s", pid)
            async with instruments.network_statistics(self.dvt, pid, INTERVAL_MS) as samples:
                async for sample in samples:
                    if self.app.pid != pid:
                        break  # relaunched: reopen on the new PID
                    values = self.parser.feed(pid, sample)
                    if values:
                        emit(values)
