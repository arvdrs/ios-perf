"""Collector parsers, 1 s binning and result building, with payloads shaped like iOS 27's."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from ios_perf.analysis.binning import Record, bin_records, coverage
from ios_perf.collectors.base import MIB, AppProcess, delta
from ios_perf.collectors.battery import BatteryParser
from ios_perf.collectors.graphics import GraphicsParser
from ios_perf.collectors.network import NetworkParser
from ios_perf.collectors.sysmon import PROCESS_ATTRS, SYSTEM_ATTRS, SysmonParser
from ios_perf.device.instruments import AppInfo
from ios_perf.device.types import BatteryState, LockdownState
from ios_perf.session.capture import Capture
from ios_perf.session.package import build_result, capture_summary, output_name

PID = 2329


def proc(
    pid: int = PID,
    cpu: float | None = 1.5,
    footprint: int = 100 * MIB,
    read: int = 1_000_000,
    write: int = 500_000,
) -> list[object]:
    values = {
        "pid": pid,
        "name": "Preferences",
        "cpuUsage": cpu,
        "threadCount": 8,
        "ctxSwitch": 54621,
        "physFootprint": footprint,
        "memAnon": 80 * MIB,
        "memCompressed": 10 * MIB,
        "memPurgeable": 0,
        "memResidentSize": 20 * MIB,
        "diskBytesRead": read,
        "diskBytesWritten": write,
    }
    return [values[a] for a in PROCESS_ATTRS]


# Page counts from a real iPhone 14 Plus row; they add up to physMemSize.
SYSTEM_ROW = dict(
    zip(
        SYSTEM_ATTRS,
        [363711, 2227, 113268, 111013, 65394, 70195, 1614],
        strict=True,
    )
)


def system_row() -> list[int]:
    return [SYSTEM_ROW[a] for a in SYSTEM_ATTRS]


# --------------------------------------------------------------------------- binning


def test_bin_rules_and_missing_values() -> None:
    records = [
        Record(0.1, {"cpu_pct": 2.0, "disk_read_kb": 1.0, "ctx_switches": 10.0}),
        Record(0.9, {"cpu_pct": 4.0, "disk_read_kb": 2.0, "ctx_switches": 12.0}),
        Record(1.5, {"cpu_pct": None, "fps": 30.0}),
        Record(3.2, {"cpu_pct": 1.0, "disk_read_kb": None}),
        Record(-0.5, {"cpu_pct": 99.0}),  # before the start: dropped
    ]
    df = bin_records(records, start_ms=1_000_000)
    assert df["elapsed_s"].tolist() == [0, 1, 2, 3]
    assert df["ts_ms"].tolist() == [1_000_000, 1_001_000, 1_002_000, 1_003_000]
    assert df.loc[0, "cpu_pct"] == 3.0  # level: mean
    assert df.loc[0, "disk_read_kb"] == 3.0  # counter: sum
    assert df.loc[0, "ctx_switches"] == 12.0  # cumulative: last
    assert math.isnan(df.loc[1, "cpu_pct"])  # None stays missing
    assert math.isnan(df.loc[1, "disk_read_kb"])  # empty counter bin is missing, not 0
    assert df.loc[2].drop(["elapsed_s", "ts_ms"]).isna().all()  # a second with no samples
    assert math.isnan(df.loc[3, "disk_read_kb"])


def test_bin_records_empty() -> None:
    assert bin_records([]).empty


def test_coverage_gaps() -> None:
    df = pd.DataFrame({"a": [None, 1, 1, None, None, None, 1], "b": [1, 1, 1, 1, 1, None, None]})
    cov = {c.column: c for c in coverage(df, ["a", "b", "missing"])}
    assert cov["a"].seconds == 3 and cov["a"].max_gap_s == 3  # leading empty is not a gap
    assert cov["b"].max_gap_s == 2  # trailing empties are
    assert cov["missing"].seconds == 0 and cov["missing"].max_gap_s == 7


def test_delta() -> None:
    assert delta(3000, 1000, 1000) == 2.0
    assert delta(1000, 3000) is None  # counter reset
    assert delta(None, 1) is None and delta(1, None) is None


# --------------------------------------------------------------------------- sysmon


def test_sysmon_system_memory() -> None:
    p = SysmonParser(AppProcess("com.apple.Preferences", "Preferences", PID))
    values = p.feed({"System": system_row(), "Type": 43})
    page_mib = 16384 / MIB
    used = (113268 + 65394 + 70195) * page_mib
    assert values == [
        {
            "dev_mem_used_mb": round(used, 2),
            "dev_mem_free_mb": round(363711 * page_mib - used, 2),
        }
    ]
    assert p.total_mb == round(363711 * page_mib, 2)  # 5682.98 MiB on a 6 GB phone


def test_sysmon_app_process_and_deltas() -> None:
    app = AppProcess("com.apple.Preferences", "Preferences", PID)
    p = SysmonParser(app)
    first = p.feed({"Processes": {PID: proc(cpu=None)}, "Type": 5})[0]
    assert first["cpu_pct"] is None  # sysmontap's first sample has no CPU yet
    assert first["mem_footprint_mb"] == 100.0
    assert first["disk_read_kb"] is None  # no baseline yet
    second = p.feed({"Processes": {PID: proc(read=1_250_000, write=500_000)}})[0]
    assert second["cpu_pct"] == 1.5
    assert second["disk_read_kb"] == 250.0
    assert second["disk_write_kb"] == 0.0
    assert second["threads"] == 8.0 and second["ctx_switches"] == 54621.0


def test_sysmon_keeps_last_values_when_row_omits_unchanged_app() -> None:
    app = AppProcess("com.apple.Preferences", "Preferences", PID)
    p = SysmonParser(app)
    p.feed({"Processes": {PID: proc(cpu=0.0)}})
    later = p.feed({"Processes": {37: proc(pid=37)}})  # app unchanged: not listed
    assert later[0]["mem_footprint_mb"] == 100.0
    assert later[0]["cpu_pct"] == 0.0
    assert later[0]["disk_read_kb"] == 0.0  # counter unchanged
    assert app.pid == PID


def test_sysmon_pid_change_resets_baseline() -> None:
    app = AppProcess("com.apple.Preferences", "Preferences", PID)
    p = SysmonParser(app)
    p.feed({"Processes": {PID: proc()}})
    app.set_pid(4000)
    assert p.feed({"Processes": {PID: proc()}}) == []  # old PID ignored, new one not seen yet
    values = p.feed({"Processes": {4000: proc(pid=4000, read=5_000_000)}})[0]
    assert values["disk_read_kb"] is None
    assert app.pid_changes == [(PID, 4000)]


def test_sysmon_app_not_running_and_junk_rows() -> None:
    p = SysmonParser(AppProcess("x", "X", None))
    assert p.feed({"Processes": {PID: proc()}}) == []
    assert p.feed("k") == []
    assert p.feed({"System": "bad"}) == []


# --------------------------------------------------------------------------- graphics / network


def test_graphics_skips_first_sample() -> None:
    p = GraphicsParser()
    assert p.feed({"CoreAnimationFramesPerSecond": 0}) is None
    assert p.feed({"CoreAnimationFramesPerSecond": 52}) == {"fps": 52.0, "frames": 52.0}
    assert p.feed({"other": 1}) is None
    assert p.feed("junk") is None


def test_network_deltas() -> None:
    p = NetworkParser()
    assert p.feed(PID, {PID: {"net.rx.bytes": 10_000, "net.tx.bytes": 2_000}}) is None
    assert p.feed(PID, {PID: {"net.rx.bytes": 35_000, "net.tx.bytes": 2_500}}) == {
        "net_rx_kb": 25.0,
        "net_tx_kb": 0.5,
    }
    assert p.feed(PID, {999: {}}) is None
    p.reset()
    assert p.feed(PID, {PID: {"net.rx.bytes": 40_000, "net.tx.bytes": 3_000}}) is None


# --------------------------------------------------------------------------- battery


def registry(remaining: int, charging: bool = False, level: int = 90) -> dict[str, object]:
    return {
        "CurrentCapacity": level,
        "IsCharging": charging,
        "ExternalConnected": charging,
        "Temperature": 3050,
        "Voltage": 4100,
        "InstantAmperage": -350,
        "BatteryData": {"AppleRawCurrentCapacity": remaining, "DesignCapacity": 4325},
    }


def test_battery_consumed_and_charging() -> None:
    p = BatteryParser()
    assert p.feed(None) is None
    assert p.feed(registry(4000))["battery_mah"] == 0.0  # type: ignore[index]
    values = p.feed(registry(3990))
    assert values == {
        "battery_mah": 10.0,
        "battery_pct": 90.0,
        "current_ma": -350.0,
        "voltage_mv": 4100.0,
        "temp_c": 30.5,
    }
    assert not p.charging_seen
    p.feed(registry(3995, charging=True))
    assert p.charging_seen
    assert p.first is not None and p.last is not None


# --------------------------------------------------------------------------- result package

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


def test_build_result_unplugged() -> None:
    cap = capture()
    df = cap.timeseries()
    r = build_result(cap, df, "build 345")
    assert r.tool.backend in ("linux", "macos", "win32")
    assert r.device.model == "iPhone14,8" and r.device.cpu == "6 cores"
    assert r.device.ramMb == 5682.98
    assert r.package.name == "Example" and r.package.build == "345"
    assert r.durationS == 20.0
    assert r.report.app_size.installedMb == 120.5
    assert r.report.cpu.normalization == "per-core"
    assert r.report.cpu.avg == 10.0
    assert r.report.frames.fpsActive.avg == 50.0  # idle seconds excluded
    assert r.report.network.rxKbTotal == 100.0
    assert r.report.battery.consumedMah == 19.0
    assert r.report.battery.designCapacityMah == 4325
    assert r.availability.battery == "estimated"
    assert r.availability.frames and r.availability.network
    assert not r.availability.startup and not r.availability.har
    assert r.conditions.charging is False and r.conditions.tempStartC == 30.0
    assert "cpuAvgPct" in r.threshold
    assert "App launch time" in r.audits.notMeasured
    assert "Slow frames" in r.audits.notMeasured  # no per-frame timing
    assert "Installed app size" in r.audits.warned  # 120.5 MB > 100 MB


def test_build_result_charging_hides_battery_consumption() -> None:
    cap = capture(charging=True)
    r = build_result(cap, cap.timeseries(), "x")
    assert r.report.battery.consumedMah is None and r.report.battery.consumedPct is None
    assert r.availability.battery is False
    assert r.conditions.charging is True


def test_capture_summary_and_output_name() -> None:
    cap = capture()
    summary = capture_summary(cap, cap.timeseries())
    assert summary["seconds"] == 20
    collectors = summary["collectors"]
    assert isinstance(collectors, dict)
    assert collectors["graphics"]["columns"]["fps"]["maxGapS"] == 0
    assert collectors["sysmon"]["columns"]["threads"]["seconds"] == 0
    name = output_name("com.example.app", "build 345/rc", START)
    assert name.startswith("com.example.app_build_345_rc_2026-12-1")


@pytest.mark.parametrize("module", ["ios_perf.collectors.sysmon", "ios_perf.session.capture"])
def test_collectors_reach_device_only_through_adapter(module: str) -> None:
    import importlib
    import inspect

    source = inspect.getsource(importlib.import_module(module))
    assert "pymobiledevice3" not in source


def test_app_quit_is_not_a_collection_gap() -> None:
    cap = capture()
    cap.start_mono = 100.0
    # App columns stop when the app quits at 8 s; it is back at 15 s.
    cap.records = [
        r
        for r in cap.records
        if r.t < 8 or r.t >= 15 or not {"cpu_pct", "mem_footprint_mb"} & set(r.values)
    ] + [Record(float(t), {"fps": 30.0, "battery_pct": 90.0}) for t in range(8, 15)]
    cap.process.set_pid(None, now=108.2)
    cap.process.set_pid(5678, now=115.0)
    df = cap.timeseries()
    assert cap.app_running(len(df))[7:16] == [True] + [False] * 7 + [True]
    summary = capture_summary(cap, df)
    assert summary["appRunningS"] == 13
    assert summary["appNotRunning"] == [[8, 15]]
    sysmon = summary["collectors"]["sysmon"]["columns"]  # type: ignore[index]
    assert sysmon["mem_footprint_mb"]["maxGapS"] == 0
    assert sysmon["mem_footprint_mb"]["of"] == 13
    assert cap.process.pid_changes == [(1234, None), (None, 5678)]


def test_app_not_running_at_start() -> None:
    cap = capture()
    cap.app_running_at_start = False
    cap.start_mono = 0.0
    cap.process.set_pid(42, now=5.5)
    assert cap.app_running(8) == [False] * 5 + [True] * 3
