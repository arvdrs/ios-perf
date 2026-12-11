"""Shared builders for unit tests (importable because pytest adds tests/ to sys.path)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ios_perf.analysis.binning import Record
from ios_perf.collectors.base import AppProcess
from ios_perf.device.instruments import AppInfo
from ios_perf.device.types import BatteryState, LockdownState
from ios_perf.session.capture import Capture

START = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
STATE = LockdownState("UDID-X", "Test iPhone", "iPhone14,8", "27.2.1", "24B156", True, True, True)
APP = AppInfo("com.example.app", "Example", "1.2", "345", "Example", 120.5)


def battery(charging: bool) -> BatteryState:
    return BatteryState(90, charging, charging, 30.0, 4100, -300, 3990, 4239, 4325, 190)


def capture(charging: bool = False) -> Capture:
    records = [
        Record(
            float(t),
            {
                "cpu_pct": 10.0,
                "mem_footprint_mb": 200.0 + t,
                "fps": 0.0 if t % 2 else 50.0,
                "frames": 0.0 if t % 2 else 50.0,
                "net_rx_kb": 5.0,
                "battery_mah": float(t),
                "battery_pct": 90.0,
                "temp_c": 30.0,
            },
        )
        for t in range(20)
    ]
    return Capture(
        device=STATE,
        app=APP,
        process=AppProcess(APP.bundle_id, "Example", 1234),
        cpu_count=6,
        start=START,
        end=START + timedelta(seconds=20),
        records=records,
        battery_first=battery(charging),
        battery_last=battery(charging),
        charging_seen=charging,
        device_memory_total_mb=5682.98,
    )
