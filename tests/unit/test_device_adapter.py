"""Pure parts of the device adapter: no device needed."""

from __future__ import annotations

import pytest
from pymobiledevice3.exceptions import (
    ConnectionFailedError,
    ConnectionFailedToUsbmuxdError,
    MuxException,
    NotPairedError,
    UserspaceTunnelUnavailableError,
)

from ios_perf.device.connection import needs_tunnel, translate
from ios_perf.device.info import battery_from_registry
from ios_perf.device.types import ErrorKind, LockdownState

# Shape of the IOPMPowerSource entry from an iPhone 14 Plus on iOS 27.2.1 (values trimmed).
REGISTRY = {
    "CurrentCapacity": 96,
    "IsCharging": True,
    "ExternalConnected": True,
    "FullyCharged": False,
    "Temperature": 2939,
    "Voltage": 4466,
    "InstantAmperage": 898,
    "CycleCount": 190,
    "BatteryData": {
        "AppleRawCurrentCapacity": 4053,
        "AppleRawMaxCapacity": 4240,
        "DesignCapacity": 4325,
        "FullChargeCapacity": 4211,
    },
}


def test_battery_from_registry() -> None:
    b = battery_from_registry(REGISTRY)
    assert b.level_pct == 96
    assert b.charging is True and b.external_power is True
    assert b.temp_c == 29.39
    assert b.voltage_mv == 4466 and b.current_ma == 898
    assert b.remaining_mah == 4053
    assert b.full_charge_mah == 4211
    assert b.design_mah == 4325
    assert b.cycle_count == 190


def test_battery_missing_fields_stay_none() -> None:
    b = battery_from_registry({"CurrentCapacity": 50})
    assert b.level_pct == 50
    assert b.temp_c is None and b.charging is None and b.remaining_mah is None


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (ConnectionFailedToUsbmuxdError(), ErrorKind.USBMUX),
        (MuxException("bad"), ErrorKind.USBMUX),
        (ConnectionFailedError(), ErrorKind.NOT_FOUND),
        (NotPairedError(), ErrorKind.PAIRING),
        (UserspaceTunnelUnavailableError("x"), ErrorKind.TUNNEL),
        (RuntimeError("boom"), ErrorKind.SERVICE),
    ],
)
def test_translate(exc: Exception, kind: ErrorKind) -> None:
    assert translate(exc, ErrorKind.SERVICE).kind is kind


def test_missing_usbmux_socket_is_usbmux_error() -> None:
    assert translate(FileNotFoundError(2, "no socket"), ErrorKind.USBMUX).kind is ErrorKind.USBMUX


@pytest.mark.parametrize(
    ("version", "expected"),
    [("27.2.1", True), ("17.0", True), ("16.7.2", False), (None, False), ("junk", False)],
)
def test_needs_tunnel(version: str | None, expected: bool) -> None:
    assert needs_tunnel(version) is expected
    state = LockdownState("u", None, None, version, None, True, True, True)
    assert state.needs_tunnel is expected
