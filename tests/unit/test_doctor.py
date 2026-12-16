"""`doctor` engine against a fake device probe (no iPhone, no pymobiledevice3 calls)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace

import pytest

from ios_perf import doctor
from ios_perf.device.types import (
    BatteryState,
    DeveloperServices,
    DeviceError,
    DeviceRef,
    ErrorKind,
    LockdownState,
    MountedImages,
)
from ios_perf.doctor import DoctorOptions, DoctorReport, Status, render_text, run_doctor

UDID = "00000000-0000000000000001"

STATE = LockdownState(
    udid=UDID,
    name="Test iPhone",
    product_type="iPhone14,8",
    ios_version="27.2.1",
    build="24B156",
    paired=True,
    trusted=True,
    developer_mode=True,
)
SERVICES = DeveloperServices(
    processes=740, cpu_count=6, tunnel=True, connect_s=1.1, screenshot_s=0.9
)
BATTERY = BatteryState(
    level_pct=80,
    charging=False,
    external_power=False,
    temp_c=29.4,
    voltage_mv=4100,
    current_ma=-300,
    remaining_mah=3400,
    full_charge_mah=4239,
    design_mah=4325,
    cycle_count=190,
)


@dataclass
class FakeProbe:
    devices: list[DeviceRef] | DeviceError = field(default_factory=lambda: [DeviceRef(UDID, "USB")])
    state: LockdownState | DeviceError = STATE
    services: DeveloperServices | DeviceError = SERVICES
    images: MountedImages | DeviceError = field(default_factory=MountedImages)
    battery_state: BatteryState | DeviceError = BATTERY
    mount_result: DeviceError | None = None
    services_after_mount: DeveloperServices | DeviceError | None = None
    calls: list[str] = field(default_factory=list)
    hang: str | None = None

    async def _answer(self, name: str, value: object) -> object:
        self.calls.append(name)
        if self.hang == name:
            await asyncio.sleep(10)
        if isinstance(value, DeviceError):
            raise value
        return value

    async def list_devices(self) -> list[DeviceRef]:
        return await self._answer("list_devices", self.devices)  # type: ignore[return-value]

    async def pair(self, udid: str) -> None:
        await self._answer("pair", None)

    async def lockdown_state(self, udid: str) -> LockdownState:
        return await self._answer("lockdown_state", self.state)  # type: ignore[return-value]

    async def developer_services(self, udid: str, ios_version: str | None) -> DeveloperServices:
        value = self.services
        if "mount_ddi" in self.calls and self.services_after_mount is not None:
            value = self.services_after_mount
        return await self._answer("developer_services", value)  # type: ignore[return-value]

    async def mounted_images(self, udid: str) -> MountedImages:
        value = self.images
        if "mount_ddi" in self.calls and self.mount_result is None:
            value = MountedImages(types=["Cryptex"])
        return await self._answer("mounted_images", value)  # type: ignore[return-value]

    async def mount_ddi(self, udid: str, ios_version: str | None) -> None:
        await self._answer("mount_ddi", self.mount_result)

    async def battery(self, udid: str) -> BatteryState:
        return await self._answer("battery", self.battery_state)  # type: ignore[return-value]


def all_tools(_: str) -> str | None:
    return "/usr/bin/tool"


def no_tools(_: str) -> str | None:
    return None


def run(probe: FakeProbe, **opts: object) -> DoctorReport:
    options = DoctorOptions(**{"which": all_tools, "platform": "linux", **opts})  # type: ignore[arg-type]
    return asyncio.run(run_doctor(probe, options))


def status(report: DoctorReport) -> dict[str, Status]:
    return {c.key: c.status for c in report.checks}


def check(report: DoctorReport, key: str) -> doctor.CheckResult:
    return next(c for c in report.checks if c.key == key)


ALL_KEYS = [
    "usbmux",
    "device",
    "pairing",
    "ios",
    "developer_mode",
    "tunnel",
    "developer_services",
    "ddi",
    "screenshots",
    "charging",
    "battery",
    "tool_ffmpeg",
    "tool_mitmdump",
]


def test_healthy_device_all_pass() -> None:
    report = run(FakeProbe())
    assert [c.key for c in report.checks] == ALL_KEYS
    assert set(status(report).values()) == {Status.PASS}
    assert report.ok
    assert report.device == STATE and report.developer == SERVICES and report.battery == BATTERY
    assert "not needed" in check(report, "ddi").detail


def test_every_check_appears_even_when_usbmux_is_down() -> None:
    probe = FakeProbe(devices=DeviceError(ErrorKind.USBMUX, "socket missing"))
    report = run(probe)
    assert [c.key for c in report.checks] == ALL_KEYS
    s = status(report)
    assert s["usbmux"] is Status.FAIL and s["device"] is Status.SKIP and s["pairing"] is Status.SKIP
    assert "systemctl start usbmuxd" in (check(report, "usbmux").fix or "")
    assert not report.ok
    assert probe.calls == ["list_devices"]


def test_usbmux_fix_on_macos() -> None:
    report = run(FakeProbe(devices=DeviceError(ErrorKind.USBMUX, "x")), platform="darwin")
    assert "macOS" in (check(report, "usbmux").fix or "")


def test_no_device() -> None:
    report = run(FakeProbe(devices=[]))
    assert status(report)["device"] is Status.FAIL
    assert "USB" in (check(report, "device").fix or "")
    assert not report.ok


def test_several_devices_need_udid() -> None:
    other = "00000000-0000000000000002"
    probe = FakeProbe(devices=[DeviceRef(UDID, "USB"), DeviceRef(other, "USB")])
    report = run(probe)
    assert status(report)["device"] is Status.FAIL
    assert "--udid" in (check(report, "device").fix or "")
    picked = run(FakeProbe(devices=probe.devices), udid=other.replace("-", "").lower())
    assert status(picked)["device"] is Status.PASS


def test_unknown_udid() -> None:
    report = run(FakeProbe(), udid="does-not-exist")
    assert status(report)["device"] is Status.FAIL


def test_wifi_only_device_warns() -> None:
    report = run(FakeProbe(devices=[DeviceRef(UDID, "Network")]))
    assert status(report)["device"] is Status.WARN
    assert report.ok


def test_not_paired_skips_device_checks() -> None:
    probe = FakeProbe(state=replace(STATE, paired=False, developer_mode=None))
    report = run(probe)
    s = status(report)
    assert s["pairing"] is Status.FAIL
    assert "--pair" in (check(report, "pairing").fix or "")
    assert all(s[k] is Status.SKIP for k in ALL_KEYS[3:10])
    assert "developer_services" not in probe.calls


def test_pairing_error_from_lockdown() -> None:
    report = run(FakeProbe(state=DeviceError(ErrorKind.PAIRING, "NotPairedError: ")))
    assert status(report)["pairing"] is Status.FAIL
    assert "--pair" in (check(report, "pairing").fix or "")


def test_pair_flag_pairs_first() -> None:
    probe = FakeProbe()
    run(probe, pair=True)
    assert probe.calls.index("pair") < probe.calls.index("lockdown_state")
    probe2 = FakeProbe()
    run(probe2)
    assert "pair" not in probe2.calls


def test_developer_mode_off() -> None:
    probe = FakeProbe(state=replace(STATE, developer_mode=False))
    report = run(probe)
    s = status(report)
    assert s["developer_mode"] is Status.FAIL
    assert s["tunnel"] is Status.SKIP and s["developer_services"] is Status.SKIP
    assert s["ddi"] is Status.SKIP
    assert s["charging"] is Status.PASS  # battery still checked
    assert "Developer Mode" in (check(report, "developer_mode").fix or "")


def test_developer_mode_unknown_warns_but_services_decide() -> None:
    report = run(FakeProbe(state=replace(STATE, developer_mode=None)))
    assert status(report)["developer_mode"] is Status.WARN
    assert status(report)["developer_services"] is Status.PASS


def test_old_ios_warns_and_skips_tunnel() -> None:
    state = replace(STATE, ios_version="15.7", developer_mode=None)
    report = run(FakeProbe(state=state, services=replace(SERVICES, tunnel=False)))
    s = status(report)
    assert s["ios"] is Status.WARN
    assert s["developer_mode"] is Status.SKIP
    assert s["tunnel"] is Status.SKIP
    assert s["developer_services"] is Status.PASS
    assert report.ok


def test_tunnel_failure() -> None:
    probe = FakeProbe(services=DeviceError(ErrorKind.TUNNEL, "no route"))
    report = run(probe)
    s = status(report)
    assert s["tunnel"] is Status.FAIL
    assert s["developer_services"] is Status.SKIP and s["ddi"] is Status.SKIP
    assert not report.ok


def test_services_fail_without_ddi_points_to_mount() -> None:
    probe = FakeProbe(services=DeviceError(ErrorKind.SERVICE, "InvalidServiceError: dvt"))
    report = run(probe)
    s = status(report)
    assert s["tunnel"] is Status.PASS
    assert s["developer_services"] is Status.FAIL and s["ddi"] is Status.FAIL
    assert "--mount-ddi" in (check(report, "ddi").fix or "")
    assert "mount_ddi" not in probe.calls  # read-only unless asked


def test_services_fail_with_ddi_mounted() -> None:
    probe = FakeProbe(
        services=DeviceError(ErrorKind.SERVICE, "x"), images=MountedImages(types=["Personalized"])
    )
    report = run(probe)
    assert status(report)["ddi"] is Status.FAIL
    assert "Restart" in (check(report, "ddi").fix or "")


def test_mount_ddi_then_services_answer() -> None:
    probe = FakeProbe(services=DeviceError(ErrorKind.SERVICE, "x"), services_after_mount=SERVICES)
    report = run(probe, mount_ddi=True)
    s = status(report)
    assert s["developer_services"] is Status.PASS and s["ddi"] is Status.PASS
    assert "Cryptex" in check(report, "ddi").detail
    assert report.ok


def test_mount_ddi_failure_is_reported() -> None:
    probe = FakeProbe(
        services=DeviceError(ErrorKind.SERVICE, "x"),
        mount_result=DeviceError(ErrorKind.SERVICE, "TSS unreachable"),
    )
    report = run(probe, mount_ddi=True)
    assert status(report)["developer_services"] is Status.FAIL
    assert "DDI mount failed: TSS unreachable" in check(report, "developer_services").detail


def test_mount_not_attempted_when_services_work() -> None:
    probe = FakeProbe()
    run(probe, mount_ddi=True)
    assert "mount_ddi" not in probe.calls


def test_image_list_failure_is_only_a_warning_when_services_work() -> None:
    report = run(FakeProbe(images=DeviceError(ErrorKind.SERVICE, "nope")))
    assert status(report)["ddi"] is Status.WARN
    assert report.ok


def test_stuck_screenshots_warn_with_restart_fix() -> None:
    stuck = DeveloperServices(
        processes=740,
        cpu_count=6,
        tunnel=True,
        connect_s=1.1,
        screenshot_error="no screenshot from the iPhone in 10 s",
    )
    report = run(FakeProbe(services=stuck))
    c = check(report, "screenshots")
    assert c.status is Status.WARN and "video" in c.detail
    assert c.fix is not None and "Restart the iPhone" in c.fix
    assert report.ok  # video is optional: a warning, not a failure


def test_screenshots_skipped_when_services_fail() -> None:
    report = run(FakeProbe(services=DeviceError(ErrorKind.TUNNEL, "no tunnel")))
    assert status(report)["screenshots"] is Status.SKIP


def test_charging_warns_not_fails() -> None:
    report = run(FakeProbe(battery_state=replace(BATTERY, charging=True, external_power=True)))
    assert status(report)["charging"] is Status.WARN
    assert "estimated" in check(report, "charging").detail
    assert report.ok


def test_external_power_without_charging_warns() -> None:
    report = run(FakeProbe(battery_state=replace(BATTERY, charging=False, external_power=True)))
    assert status(report)["charging"] is Status.WARN


@pytest.mark.parametrize(
    ("level", "temp", "expected"),
    [(80, 30.0, Status.PASS), (10, 30.0, Status.WARN), (80, 42.5, Status.WARN)],
)
def test_battery_level_and_temperature(level: int, temp: float, expected: Status) -> None:
    report = run(FakeProbe(battery_state=replace(BATTERY, level_pct=level, temp_c=temp)))
    assert status(report)["battery"] is expected


def test_battery_detail_shows_health() -> None:
    detail = check(run(FakeProbe()), "battery").detail
    assert "80 %" in detail and "29.4 °C" in detail and "(98 %)" in detail


def test_battery_unreadable_warns() -> None:
    report = run(FakeProbe(battery_state=DeviceError(ErrorKind.SERVICE, "gone")))
    s = status(report)
    assert s["charging"] is Status.WARN and s["battery"] is Status.WARN
    assert report.ok


def test_missing_host_tools_warn_with_install_command() -> None:
    report = run(FakeProbe(), which=no_tools)
    assert status(report)["tool_ffmpeg"] is Status.WARN
    assert "apt install ffmpeg" in (check(report, "tool_ffmpeg").fix or "")
    mac = run(FakeProbe(), which=no_tools, platform="darwin")
    assert "brew install ffmpeg" in (check(mac, "tool_ffmpeg").fix or "")
    assert report.ok


def test_hanging_call_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "CALL_TIMEOUT_S", 0.05)
    report = run(FakeProbe(hang="lockdown_state"))
    pairing = check(report, "pairing")
    assert pairing.status is Status.FAIL
    assert "no answer within" in pairing.detail


def test_render_text_and_json() -> None:
    report = run(FakeProbe(battery_state=replace(BATTERY, charging=True)), which=no_tools)
    text = render_text(report)
    assert text.splitlines()[0] == "ios-perf doctor · Test iPhone (iPhone14,8) · iOS 27.2.1"
    assert "WARN  Not charging" in text
    assert "→ `pip install imageio-ffmpeg (no sudo) or sudo apt install ffmpeg`" in text
    assert text.endswith("Ready for a run.")
    data = report.to_dict()
    assert data["ok"] is True
    assert data["counts"] == {"PASS": 10, "WARN": 3, "FAIL": 0, "SKIP": 0}
    assert data["checks"][0]["status"] == "PASS"
    failing = run(FakeProbe(devices=[]))
    assert render_text(failing).endswith("Not ready: fix the FAIL items above.")


def test_engine_does_not_import_the_device_library() -> None:
    import subprocess
    import sys

    code = "import sys, ios_perf.doctor; print('pymobiledevice3' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
