"""`ios-perf doctor`: is this host and iPhone ready for a run?

Pure engine over a `DeviceProbe` (no pymobiledevice3 import), so every check is unit-tested with a
fake probe. Each check gives PASS / WARN / FAIL / SKIP, one plain-language line and, when not PASS,
the fix. Every device call has a timeout. The run is ready when nothing FAILs.

Read-only by default. Two opt-in flags change device state: `pair` (shows the Trust dialog) and
`mount_ddi` (mounts the Developer Disk Image; needs Internet on iOS 17+).
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any, TypeVar

from ios_perf.device.types import (
    BatteryState,
    DeveloperServices,
    DeviceError,
    DeviceProbe,
    DeviceRef,
    ErrorKind,
    LockdownState,
    MountedImages,
)
from ios_perf.tools import find_tool

T = TypeVar("T")

#: Seconds allowed for one quick device call (listing, lockdown, battery, image list).
CALL_TIMEOUT_S = 20.0
#: Seconds allowed to open the tunnel and the Instruments channel.
DEVELOPER_TIMEOUT_S = 45.0
#: Seconds allowed for pairing (the tester must tap Trust and enter the passcode).
PAIR_TIMEOUT_S = 90.0
#: Seconds allowed to download (if needed) and mount the Developer Disk Image.
MOUNT_TIMEOUT_S = 600.0

LOW_BATTERY_PCT = 20
SCREENSHOT_TITLE = "Screen capture (video)"
HOT_BATTERY_C = 40.0
DEVELOPER_MODE_MIN_IOS = 16
UDID_ENV = "IOS_PERF_UDID"


class Status(StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"


@dataclass
class CheckResult:
    key: str
    title: str
    status: Status
    detail: str
    fix: str | None = None


@dataclass
class DoctorReport:
    checks: list[CheckResult] = field(default_factory=list)
    device: LockdownState | None = None
    developer: DeveloperServices | None = None
    battery: BatteryState | None = None

    @property
    def ok(self) -> bool:
        return not any(c.status is Status.FAIL for c in self.checks)

    def counts(self) -> dict[str, int]:
        return {s.value: sum(c.status is s for c in self.checks) for s in Status}

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "counts": self.counts(),
            "device": asdict(self.device) if self.device else None,
            "developer": asdict(self.developer) if self.developer else None,
            "battery": asdict(self.battery) if self.battery else None,
            "checks": [{**asdict(c), "status": c.status.value} for c in self.checks],
        }


@dataclass
class DoctorOptions:
    udid: str | None = None
    pair: bool = False
    mount_ddi: bool = False
    platform: str = sys.platform
    which: Callable[[str], str | None] = find_tool


async def _call(awaitable: Awaitable[T], timeout: float, what: str) -> T:
    try:
        return await asyncio.wait_for(awaitable, timeout)
    except TimeoutError as exc:
        raise DeviceError(ErrorKind.OTHER, f"{what}: no answer within {timeout:.0f} s") from exc


def _is_linux(platform: str) -> bool:
    return platform.startswith("linux")


def _usbmux_fix(platform: str) -> str:
    if _is_linux(platform):
        return (
            "Install and start usbmuxd: `sudo apt install usbmuxd && sudo systemctl start usbmuxd`."
        )
    return "usbmuxd is part of macOS: reconnect the cable; if it persists, restart the Mac."


class Doctor:
    def __init__(self, probe: DeviceProbe, options: DoctorOptions | None = None) -> None:
        self.probe = probe
        self.opt = options or DoctorOptions()
        self.report = DoctorReport()

    def _add(
        self, key: str, title: str, status: Status, detail: str, fix: str | None = None
    ) -> None:
        self.report.checks.append(CheckResult(key, title, status, detail, fix))

    def _skip_rest(self, keys: list[tuple[str, str]], reason: str) -> None:
        for key, title in keys:
            self._add(key, title, Status.SKIP, reason)

    async def run(self) -> DoctorReport:
        device_checks = [
            ("pairing", "Paired and trusted"),
            ("ios", "iOS version"),
            ("developer_mode", "Developer Mode"),
            ("tunnel", "Developer tunnel (iOS 17+)"),
            ("developer_services", "Developer services (Instruments)"),
            ("ddi", "Developer Disk Image"),
            ("screenshots", SCREENSHOT_TITLE),
            ("charging", "Not charging"),
            ("battery", "Battery level and temperature"),
        ]
        ref = await self._check_device()
        if ref is None:
            self._skip_rest(device_checks, "no device to check")
        else:
            await self._check_on_device(ref, device_checks)
        self._check_host_tools()
        return self.report

    # -- discovery -----------------------------------------------------------------------------

    async def _check_device(self) -> DeviceRef | None:
        title_mux, title_dev = "USB connection service (usbmuxd)", "iPhone found"
        try:
            devices = await _call(self.probe.list_devices(), CALL_TIMEOUT_S, "usbmuxd")
        except DeviceError as exc:
            self._add("usbmux", title_mux, Status.FAIL, exc.message, _usbmux_fix(self.opt.platform))
            self._add("device", title_dev, Status.SKIP, "usbmuxd is not reachable")
            return None
        self._add("usbmux", title_mux, Status.PASS, f"reachable, {len(devices)} device(s) listed")

        if self.opt.udid:
            wanted = self.opt.udid.replace("-", "").lower()
            match = [d for d in devices if d.udid.replace("-", "").lower() == wanted]
            if not match:
                self._add(
                    "device",
                    title_dev,
                    Status.FAIL,
                    f"no connected device has UDID {self.opt.udid}",
                    "Check the cable and the UDID (`--udid` / IOS_PERF_UDID).",
                )
                return None
            ref = match[0]
        elif not devices:
            self._add(
                "device",
                title_dev,
                Status.FAIL,
                "no iPhone connected",
                "Connect the iPhone with a USB data cable and unlock it.",
            )
            return None
        elif len(devices) > 1:
            listed = ", ".join(f"{d.udid} ({d.connection})" for d in devices)
            self._add(
                "device",
                title_dev,
                Status.FAIL,
                f"{len(devices)} devices connected: {listed}",
                f"Choose one with `--udid <UDID>` or the {UDID_ENV} environment variable.",
            )
            return None
        else:
            ref = devices[0]

        if ref.connection != "USB":
            self._add(
                "device",
                title_dev,
                Status.WARN,
                f"{ref.udid} is reachable over {ref.connection} only",
                "Connect it by USB: Wi-Fi runs are not supported yet.",
            )
        else:
            self._add("device", title_dev, Status.PASS, f"{ref.udid} over USB")
        return ref

    # -- device checks -------------------------------------------------------------------------

    async def _lockdown(self, udid: str) -> LockdownState:
        return await _call(self.probe.lockdown_state(udid), CALL_TIMEOUT_S, "lockdown")

    async def _check_on_device(self, ref: DeviceRef, checks: list[tuple[str, str]]) -> None:
        state = await self._check_pairing(ref, checks)
        if state is None:
            return
        self.report.device = state
        self._check_ios(state)
        if not self._check_developer_mode(state):
            self._skip_rest(checks[3:6], "Developer Mode is off")
        else:
            await self._check_developer_services(ref.udid, state)
        await self._check_battery(ref.udid)

    async def _check_pairing(
        self, ref: DeviceRef, checks: list[tuple[str, str]]
    ) -> LockdownState | None:
        title = "Paired and trusted"
        fix = (
            "Unlock the iPhone and run `ios-perf doctor --pair`, then tap Trust and enter the "
            "passcode on the iPhone."
        )
        try:
            if self.opt.pair:
                await _call(self.probe.pair(ref.udid), PAIR_TIMEOUT_S, "pairing")
            state = await self._lockdown(ref.udid)
        except DeviceError as exc:
            status_fix = fix if exc.kind is ErrorKind.PAIRING else "Reconnect the cable and retry."
            self._add("pairing", title, Status.FAIL, exc.message, status_fix)
            self._skip_rest(checks[1:], "cannot talk to the device")
            return None
        if not state.paired:
            self._add("pairing", title, Status.FAIL, "this computer is not paired with it", fix)
            self._skip_rest(checks[1:], "device not paired")
            return None
        name = state.name or "device"
        self._add("pairing", title, Status.PASS, f"{name} ({state.product_type}) trusts this host")
        return state

    def _check_ios(self, state: LockdownState) -> None:
        title = "iOS version"
        version = f"{state.ios_version} ({state.build})" if state.build else str(state.ios_version)
        major = state.ios_major
        if major is None:
            self._add("ios", title, Status.WARN, "iOS version could not be read")
        elif major < 17:
            self._add(
                "ios",
                title,
                Status.WARN,
                f"iOS {version}: older than 17, the tool is only tested on iOS 17+",
            )
        else:
            self._add("ios", title, Status.PASS, f"iOS {version}")

    def _check_developer_mode(self, state: LockdownState) -> bool:
        title = "Developer Mode"
        major = state.ios_major
        if major is not None and major < DEVELOPER_MODE_MIN_IOS:
            self._add("developer_mode", title, Status.SKIP, "not used before iOS 16")
            return True
        if state.developer_mode is None:
            self._add(
                "developer_mode",
                title,
                Status.WARN,
                "could not be read; the developer services check below is the real test",
            )
            return True
        if not state.developer_mode:
            self._add(
                "developer_mode",
                title,
                Status.FAIL,
                "off",
                "On the iPhone: Settings > Privacy & Security > Developer Mode > On, restart, "
                "then confirm the prompt after the restart.",
            )
            return False
        self._add("developer_mode", title, Status.PASS, "on")
        return True

    async def _developer_services(self, udid: str, state: LockdownState) -> DeveloperServices:
        return await _call(
            self.probe.developer_services(udid, state.ios_version),
            DEVELOPER_TIMEOUT_S,
            "developer services",
        )

    async def _check_developer_services(self, udid: str, state: LockdownState) -> None:
        tunnel_title, dvt_title = "Developer tunnel (iOS 17+)", "Developer services (Instruments)"
        services: DeveloperServices | None = None
        error: DeviceError | None = None
        try:
            services = await self._developer_services(udid, state)
        except DeviceError as exc:
            error = exc

        tunnel_failed = error is not None and error.kind is ErrorKind.TUNNEL
        if not state.needs_tunnel:
            self._add("tunnel", tunnel_title, Status.SKIP, "not needed before iOS 17")
        elif tunnel_failed:
            assert error is not None
            self._add(
                "tunnel",
                tunnel_title,
                Status.FAIL,
                error.message,
                "Unlock the iPhone, reconnect the cable and retry; add `--verbose` for details.",
            )
        else:
            self._add("tunnel", tunnel_title, Status.PASS, "open (in-process, no root needed)")

        if tunnel_failed:
            self._add("developer_services", dvt_title, Status.SKIP, "the tunnel did not open")
            self._add("ddi", "Developer Disk Image", Status.SKIP, "the tunnel did not open")
            self._add("screenshots", SCREENSHOT_TITLE, Status.SKIP, "the tunnel did not open")
            return

        images, images_error = await self._images(udid)
        if services is None and self.opt.mount_ddi and images is not None and not images.types:
            services, error, images, images_error = await self._mount_and_retry(udid, state)

        if services is not None:
            self.report.developer = services
            cores = f", {services.cpu_count} CPU cores" if services.cpu_count else ""
            self._add(
                "developer_services",
                dvt_title,
                Status.PASS,
                f"answered in {services.connect_s:.1f} s: {services.processes} processes{cores}",
            )
        else:
            assert error is not None
            self._add(
                "developer_services",
                dvt_title,
                Status.FAIL,
                error.message,
                "Mount the Developer Disk Image: `ios-perf doctor --mount-ddi` (needs Internet).",
            )
        self._report_images(images, images_error, services_ok=services is not None)
        self._check_screenshots(services)

    def _check_screenshots(self, services: DeveloperServices | None) -> None:
        if services is None:
            self._add(
                "screenshots", SCREENSHOT_TITLE, Status.SKIP, "developer services did not answer"
            )
        elif services.screenshot_s is not None:
            self._add(
                "screenshots",
                SCREENSHOT_TITLE,
                Status.PASS,
                f"a screenshot in {services.screenshot_s:.1f} s",
            )
        elif services.screenshot_error is not None:
            self._add(
                "screenshots",
                SCREENSHOT_TITLE,
                Status.WARN,
                f"{services.screenshot_error}: the video and the live screen would be empty",
                "Restart the iPhone (power off and on), unlock it, then check again.",
            )
        else:
            self._add("screenshots", SCREENSHOT_TITLE, Status.SKIP, "not checked")

    async def _images(self, udid: str) -> tuple[MountedImages | None, DeviceError | None]:
        try:
            return await _call(self.probe.mounted_images(udid), CALL_TIMEOUT_S, "image list"), None
        except DeviceError as exc:
            return None, exc

    async def _mount_and_retry(
        self, udid: str, state: LockdownState
    ) -> tuple[
        DeveloperServices | None, DeviceError | None, MountedImages | None, DeviceError | None
    ]:
        try:
            await _call(self.probe.mount_ddi(udid, state.ios_version), MOUNT_TIMEOUT_S, "DDI mount")
        except DeviceError as exc:
            images, images_error = await self._images(udid)
            return (
                None,
                DeviceError(exc.kind, f"DDI mount failed: {exc.message}"),
                images,
                images_error,
            )
        services: DeveloperServices | None = None
        error: DeviceError | None = None
        try:
            services = await self._developer_services(udid, state)
        except DeviceError as exc:
            error = exc
        images, images_error = await self._images(udid)
        return services, error, images, images_error

    def _report_images(
        self, images: MountedImages | None, error: DeviceError | None, services_ok: bool
    ) -> None:
        title = "Developer Disk Image"
        if images is None:
            status = Status.WARN if services_ok else Status.FAIL
            detail = f"could not list mounted images ({error.message if error else 'unknown'})"
            self._add("ddi", title, status, detail)
            return
        mounted = ", ".join(images.types)
        if services_ok:
            detail = f"mounted: {mounted}" if images.types else "not mounted; not needed here"
            self._add("ddi", title, Status.PASS, detail)
        elif images.types:
            self._add(
                "ddi",
                title,
                Status.FAIL,
                f"mounted ({mounted}) but developer services still fail",
                "Restart the iPhone, reconnect it and run doctor again.",
            )
        else:
            self._add(
                "ddi",
                title,
                Status.FAIL,
                "not mounted",
                "Run `ios-perf doctor --mount-ddi` (downloads the image if needed and asks "
                "Apple's signing server; needs Internet).",
            )

    async def _check_battery(self, udid: str) -> None:
        try:
            battery = await _call(self.probe.battery(udid), CALL_TIMEOUT_S, "battery")
        except DeviceError as exc:
            self._add("charging", "Not charging", Status.WARN, f"unknown ({exc.message})")
            self._add("battery", "Battery level and temperature", Status.WARN, "not readable")
            return
        self.report.battery = battery
        self._check_charging(battery)
        self._check_battery_level(battery)

    def _check_charging(self, b: BatteryState) -> None:
        title = "Not charging"
        if b.charging or b.external_power:
            what = "charging" if b.charging else "on external power"
            self._add(
                "charging",
                title,
                Status.WARN,
                f"the iPhone is {what}: a run's battery consumption will be marked estimated",
                "USB always powers the iPhone. Valid battery numbers need a run with the cable "
                "out (planned); all other metrics are unaffected.",
            )
        elif b.charging is None and b.external_power is None:
            self._add("charging", title, Status.WARN, "charging state not reported")
        else:
            self._add("charging", title, Status.PASS, "running on battery")

    def _check_battery_level(self, b: BatteryState) -> None:
        title = "Battery level and temperature"
        parts = []
        if b.level_pct is not None:
            parts.append(f"{b.level_pct} %")
        if b.temp_c is not None:
            parts.append(f"{b.temp_c:.1f} °C")
        if b.full_charge_mah and b.design_mah:
            health = round(100 * b.full_charge_mah / b.design_mah)
            parts.append(f"capacity {b.full_charge_mah}/{b.design_mah} mAh ({health} %)")
        if b.cycle_count is not None:
            parts.append(f"{b.cycle_count} cycles")
        detail = ", ".join(parts) or "not reported"
        problems = []
        if b.level_pct is not None and b.level_pct < LOW_BATTERY_PCT:
            problems.append("charge the iPhone above 20 % before a run")
        if b.temp_c is not None and b.temp_c > HOT_BATTERY_C:
            problems.append("let the iPhone cool down: above 40 °C iOS throttles the CPU")
        if b.level_pct is None and b.temp_c is None:
            self._add("battery", title, Status.WARN, detail)
        elif problems:
            self._add("battery", title, Status.WARN, detail, "; ".join(problems).capitalize() + ".")
        else:
            self._add("battery", title, Status.PASS, detail)

    # -- host ----------------------------------------------------------------------------------

    def _check_host_tools(self) -> None:
        linux = _is_linux(self.opt.platform)
        tools = [
            (
                "ffmpeg",
                "ffmpeg (video)",
                "needed to build video.mp4",
                (
                    "pip install imageio-ffmpeg (no sudo) or sudo apt install ffmpeg"
                    if linux
                    else "brew install ffmpeg"
                ),
            ),
            (
                "mitmdump",
                "mitmproxy (API calls)",
                "needed to capture API calls (network.har)",
                "pip install mitmproxy into the tool's environment (no sudo)",
            ),
        ]
        for exe, title, need, install in tools:
            path = self.opt.which(exe)
            key = f"tool_{exe}"
            if path:
                self._add(key, title, Status.PASS, path)
            else:
                self._add(key, title, Status.WARN, f"not installed; {need}", f"`{install}`")


async def run_doctor(probe: DeviceProbe, options: DoctorOptions | None = None) -> DoctorReport:
    return await Doctor(probe, options).run()


# -- rendering ---------------------------------------------------------------------------------

_COLOURS = {Status.PASS: "green", Status.WARN: "yellow", Status.FAIL: "red", Status.SKIP: "white"}


def render_text(report: DoctorReport, style: Callable[..., str] | None = None) -> str:
    """Plain-text table. `style` is `typer.style` (or None for no colour)."""

    def paint(text: str, status: Status) -> str:
        return style(text, fg=_COLOURS[status], bold=status is not Status.SKIP) if style else text

    lines = []
    d = report.device
    if d is not None:
        lines.append(f"ios-perf doctor · {d.name} ({d.product_type}) · iOS {d.ios_version}")
    else:
        lines.append("ios-perf doctor")
    lines.append("")
    width = max(len(c.title) for c in report.checks) if report.checks else 0
    for c in report.checks:
        lines.append(f"  {paint(f'{c.status.value:<4}', c.status)}  {c.title:<{width}}  {c.detail}")
        if c.fix and c.status is not Status.PASS:
            lines.append(f"  {'':4}  {'':<{width}}  → {c.fix}")
    n = report.counts()
    lines.append("")
    verdict = "Ready for a run." if report.ok else "Not ready: fix the FAIL items above."
    lines.append(
        f"{n['PASS']} passed, {n['WARN']} warnings, {n['FAIL']} failed, {n['SKIP']} skipped. "
        + verdict
    )
    return "\n".join(lines)
