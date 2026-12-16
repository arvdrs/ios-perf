"""Developer services, Developer Disk Image and the live device probe used by `doctor`.

Adapter over pymobiledevice3 11.75.0. On iOS 27 the Instruments (DVT) service answered with no DDI
mounted (docs/device_notes.md), so readiness is proven by a real DVT round trip; the DDI is only
the fix when that fails.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.mobile_image_mounter import MobileImageMounterService, auto_mount

from ios_perf.device import connection, info, instruments
from ios_perf.device.types import (
    BatteryState,
    DeveloperServices,
    DeviceError,
    DeviceRef,
    ErrorKind,
    LockdownState,
    MountedImages,
)

#: Seconds the device waits for the tester to tap Trust (doctor's own timeout is a bit longer).
PAIR_WAIT_S = 80.0
#: A screenshot takes ~0.8 s; none in this time means the iPhone's screenshot service is stuck.
SCREENSHOT_WAIT_S = 10.0


async def dvt_round_trip(provider: Any) -> tuple[int, int | None]:
    """Open the DVT channel and list processes. Returns (process count, CPU count)."""
    try:
        async with DvtProvider(provider) as dvt, DeviceInfo(dvt) as device_info:
            processes = await device_info.proclist()
            hardware = await device_info.hardware_information()  # type: ignore[no-untyped-call]
    except DeviceError:
        raise
    except Exception as exc:
        raise connection.translate(exc, ErrorKind.SERVICE) from exc
    cpus = hardware.get("numberOfCpus") if isinstance(hardware, dict) else None
    return len(processes), None if cpus is None else int(cpus)


async def screenshot_probe(
    provider: Any, timeout_s: float = SCREENSHOT_WAIT_S
) -> tuple[float | None, str | None]:
    """Take one screenshot: (seconds, None) or (None, why not)."""
    start = time.monotonic()
    try:
        async with instruments.dvt(provider) as conn, instruments.screenshotter(conn) as take:
            png = await asyncio.wait_for(take(), timeout_s)
    except TimeoutError:
        return None, f"no screenshot from the iPhone in {timeout_s:.0f} s"
    except DeviceError as exc:
        return None, exc.message
    if not png:
        return None, "the iPhone returned an empty screenshot"
    return round(time.monotonic() - start, 2), None


async def mounted_images(lockdown: Any) -> MountedImages:
    try:
        async with MobileImageMounterService(lockdown=lockdown) as mounter:
            images = await mounter.list_images()
    except Exception as exc:
        raise connection.translate(exc, ErrorKind.SERVICE) from exc
    return MountedImages(types=[str(i.get("DiskImageType", "unknown")) for i in images])


class LiveProbe:
    """`DeviceProbe` backed by a real device over usbmux (and the no-root tunnel on iOS 17+).

    Each method opens and closes its own connection, so a failure in one check cannot leave
    another check with a half-open session. Only one tunnel is ever open at a time.
    """

    async def list_devices(self) -> list[DeviceRef]:
        return await connection.list_devices()

    async def pair(self, udid: str) -> None:
        """Pair if needed: the iPhone shows the Trust dialog and asks for its passcode."""
        async with connection.open_lockdown(udid, autopair=True, pair_timeout=PAIR_WAIT_S):
            pass

    async def lockdown_state(self, udid: str) -> LockdownState:
        async with connection.open_lockdown(udid) as lockdown:
            return await info.lockdown_state(lockdown)

    async def developer_services(self, udid: str, ios_version: str | None) -> DeveloperServices:
        start = time.monotonic()
        async with connection.developer_provider(udid, ios_version) as provider:
            processes, cpus = await dvt_round_trip(provider)
            connect_s = round(time.monotonic() - start, 2)
            shot_s, shot_error = await screenshot_probe(provider)
        return DeveloperServices(
            processes=processes,
            cpu_count=cpus,
            tunnel=connection.needs_tunnel(ios_version),
            connect_s=connect_s,
            screenshot_s=shot_s,
            screenshot_error=shot_error,
        )

    async def mounted_images(self, udid: str) -> MountedImages:
        async with connection.open_lockdown(udid) as lockdown:
            return await mounted_images(lockdown)

    async def mount_ddi(self, udid: str, ios_version: str | None) -> None:
        """Download if needed and mount the right DDI. iOS 17+ needs Internet (Apple signing)."""
        async with connection.developer_provider(udid, ios_version) as provider:
            try:
                await auto_mount(provider)
            except Exception as exc:
                raise connection.translate(exc, ErrorKind.SERVICE) from exc

    async def battery(self, udid: str) -> BatteryState:
        async with connection.open_lockdown(udid) as lockdown:
            return await info.battery_state(lockdown)
