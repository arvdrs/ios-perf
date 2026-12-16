"""Plain data types for the device layer.

This module must not import pymobiledevice3: the doctor engine and unit tests use these types with a
fake probe, so CI never needs a device or the device library's import side effects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

#: iOS major version from which developer services need the RemoteXPC (RSD) tunnel.
TUNNEL_MIN_IOS = 17


class ErrorKind(StrEnum):
    USBMUX = "usbmux"  # host daemon that talks to USB devices is unreachable
    NOT_FOUND = "not_found"  # the device is not (or no longer) connected
    PAIRING = "pairing"  # host not paired / not trusted / passcode needed
    TUNNEL = "tunnel"  # iOS 17+ tunnel could not be opened
    SERVICE = "service"  # a device service refused or failed
    OTHER = "other"


class DeviceError(Exception):
    """A device-layer failure, already translated from pymobiledevice3 exceptions."""

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class DeviceRef:
    udid: str
    connection: str  # "USB" or "Network"


@dataclass(frozen=True)
class LockdownState:
    udid: str
    name: str | None
    product_type: str | None
    ios_version: str | None
    build: str | None
    paired: bool
    trusted: bool | None
    developer_mode: bool | None  # None: could not be read (e.g. not paired)

    @property
    def ios_major(self) -> int | None:
        if not self.ios_version:
            return None
        try:
            return int(self.ios_version.split(".")[0])
        except ValueError:
            return None

    @property
    def needs_tunnel(self) -> bool:
        major = self.ios_major
        return major is not None and major >= TUNNEL_MIN_IOS


@dataclass(frozen=True)
class DeveloperServices:
    """Result of a real round trip to the Instruments (DVT) service."""

    processes: int
    cpu_count: int | None
    tunnel: bool  # an iOS 17+ tunnel was used
    connect_s: float  # time to open the tunnel (or lockdown) and the DVT channel
    #: One screenshot (the video's source): seconds it took, or why there was none.
    screenshot_s: float | None = None
    screenshot_error: str | None = None


@dataclass(frozen=True)
class BatteryState:
    level_pct: int | None
    charging: bool | None
    external_power: bool | None
    temp_c: float | None
    voltage_mv: int | None
    current_ma: int | None  # positive while charging
    remaining_mah: int | None
    full_charge_mah: int | None
    design_mah: int | None
    cycle_count: int | None


@dataclass(frozen=True)
class MountedImages:
    types: list[str] = field(default_factory=list)


class DeviceProbe(Protocol):
    """What `doctor` needs from a device. `device.setup.LiveProbe` is the real implementation."""

    async def list_devices(self) -> list[DeviceRef]: ...

    async def pair(self, udid: str) -> None: ...

    async def lockdown_state(self, udid: str) -> LockdownState: ...

    async def developer_services(self, udid: str, ios_version: str | None) -> DeveloperServices: ...

    async def mounted_images(self, udid: str) -> MountedImages: ...

    async def mount_ddi(self, udid: str, ios_version: str | None) -> None: ...

    async def battery(self, udid: str) -> BatteryState: ...


@dataclass(frozen=True)
class LaunchSignpost:
    """One row of iOS's own app-launch signposts (subsystem ``com.apple.app_launch_measurement``).

    `t` is the device's clock in seconds (only differences between signposts are meaningful);
    `identifier` pairs a Begin with its End; `process` is the PID that emitted the row (SpringBoard
    for Begin, the app for End); `text` is the decoded signpost message (e.g. ``ActivationFlag=0``).
    """

    name: str
    event: str  # "Begin", "End" or "Event"
    identifier: str
    process: int
    t: float
    text: str = ""


@dataclass(frozen=True)
class LogLine:
    """One device log entry (from the os_trace relay)."""

    time: datetime
    pid: int
    process: str  # executable name of the logging process
    level: str  # Notice, Info, Debug, Error, Fault
    message: str
    subsystem: str | None = None
    category: str | None = None
