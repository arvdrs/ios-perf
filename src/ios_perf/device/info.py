"""Device identity and battery state (adapter over pymobiledevice3 11.75.0)."""

from __future__ import annotations

import logging
from typing import Any

from pymobiledevice3.services.diagnostics import BatteryInfo, DiagnosticsService
from pymobiledevice3.services.mobile_config import MobileConfigService

from ios_perf.device.connection import translate
from ios_perf.device.types import BatteryState, DeviceError, ErrorKind, LockdownState

log = logging.getLogger(__name__)


async def lockdown_state(lockdown: Any) -> LockdownState:
    """Identity, pairing and Developer Mode from a lockdown client opened with autopair off."""
    values: dict[str, Any] = dict(lockdown.all_values or {})
    paired = bool(getattr(lockdown, "paired", False))
    developer_mode: bool | None = None
    if paired:
        try:
            developer_mode = bool(await lockdown.get_developer_mode_status())
        except Exception:  # older iOS has no such key; report "unknown", never a guess
            log.debug("developer mode status unavailable", exc_info=True)
    trusted = values.get("TrustedHostAttached")
    return LockdownState(
        udid=str(values.get("UniqueDeviceID") or lockdown.udid or ""),
        name=values.get("DeviceName"),
        product_type=values.get("ProductType"),
        ios_version=values.get("ProductVersion"),
        build=values.get("BuildVersion"),
        paired=paired,
        trusted=None if trusted is None else bool(trusted),
        developer_mode=developer_mode,
    )


def _int(value: Any) -> int | None:
    return None if value is None else int(value)


def battery_from_registry(raw: dict[str, Any]) -> BatteryState:
    """Map the IOPMPowerSource registry entry to `BatteryState`.

    Capacities move between the entry and its ``BatteryData`` across iOS versions; pymobiledevice3's
    `BatteryInfo` resolves that. Remaining mAh is ``AppleRawCurrentCapacity`` (iOS 27, 2026-12-11).
    """
    info = BatteryInfo.from_ioregistry(raw)
    data: dict[str, Any] = raw.get("BatteryData") or {}
    remaining = raw.get("AppleRawCurrentCapacity", data.get("AppleRawCurrentCapacity"))
    full = info.full_charge_capacity
    if full is None:
        full = raw.get("AppleRawMaxCapacity", data.get("AppleRawMaxCapacity"))
    return BatteryState(
        level_pct=_int(info.level),
        charging=info.is_charging,
        external_power=info.external_connected,
        temp_c=None if info.temperature is None else round(float(info.temperature), 2),
        voltage_mv=_int(info.voltage),
        current_ma=_int(info.instant_amperage),
        remaining_mah=_int(remaining),
        full_charge_mah=_int(full),
        design_mah=_int(info.design_capacity),
        cycle_count=_int(info.cycle_count),
    )


async def battery_state(lockdown: Any) -> BatteryState:
    try:
        async with DiagnosticsService(lockdown) as diagnostics:
            raw = await diagnostics.get_battery()
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    if not raw:
        raise DeviceError(ErrorKind.SERVICE, "the device reported no battery information")
    return battery_from_registry(raw)


async def profiles(provider: Any) -> dict[str, str]:
    """Configuration profiles installed on the iPhone (read only): identifier -> display name.

    For a certificate installed from a file (mitmproxy's http://mitm.it) the identifier starts
    with the file's SHA-256 in hex (seen 2026-12-21, iOS 27.2.1: the hash then one more letter),
    which tells which computer's proxy certificate the iPhone has.
    """
    try:
        async with MobileConfigService(provider) as mc:
            listing = await mc.get_profile_list()
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    meta = listing.get("ProfileMetadata") or {}
    ids = listing.get("OrderedIdentifiers") or list(meta)
    return {str(i).lower(): str((meta.get(i) or {}).get("PayloadDisplayName") or "") for i in ids}
