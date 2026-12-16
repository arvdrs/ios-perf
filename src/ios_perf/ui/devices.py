"""Connected iPhones and their apps for the UI (lockdown only: no tunnel, no Instruments).

Device access goes through the `ios_perf.device` adapter. Readiness checks that need the tunnel run
as `ios-perf doctor --json` in a child process, so the UI process never holds a tunnel.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ios_perf.device import connection, info, instruments
from ios_perf.device.types import DeviceError, ErrorKind
from ios_perf.ui.models import model_name

#: Seconds allowed for listing devices (with their lockdown details) and apps.
LIST_TIMEOUT_S = 20.0
DOCTOR_TIMEOUT_S = 120.0
APPS_CACHE_S = 60.0


def _run(coro: Any) -> Any:
    async def bounded() -> Any:
        return await asyncio.wait_for(coro, LIST_TIMEOUT_S)

    try:
        return asyncio.run(bounded())
    except TimeoutError as exc:
        raise DeviceError(ErrorKind.OTHER, "the iPhone did not answer in time") from exc


async def _device_details(udid: str, conn_type: str) -> dict[str, Any]:
    out: dict[str, Any] = {"udid": udid, "connection": conn_type}
    try:
        async with connection.open_lockdown(udid) as lockdown:
            state = await info.lockdown_state(lockdown)
            out.update(
                name=state.name,
                productType=state.product_type,
                model=model_name(state.product_type),
                iosVersion=state.ios_version,
                paired=state.paired,
                developerMode=state.developer_mode,
            )
            if state.paired:
                try:
                    battery = await info.battery_state(lockdown)
                    out.update(
                        batteryPct=battery.level_pct,
                        charging=battery.charging,
                        tempC=battery.temp_c,
                    )
                except DeviceError:
                    pass
    except DeviceError as exc:
        out.update(paired=False, error=exc.message)
    return out


async def _list_devices() -> list[dict[str, Any]]:
    refs = await connection.list_devices()
    return list(await asyncio.gather(*(_device_details(r.udid, r.connection) for r in refs)))


def list_devices() -> dict[str, Any]:
    """{"devices": [...]} or {"devices": [], "error": "..."} when usbmuxd cannot be reached."""
    try:
        return {"devices": _run(_list_devices())}
    except DeviceError as exc:
        return {"devices": [], "error": exc.message}


class AppCache:
    """Installed apps per device, kept for a minute (listing takes a second or two)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._apps: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def apps(self, udid: str, refresh: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            hit = self._apps.get(udid)
        if hit and not refresh and time.monotonic() - hit[0] < APPS_CACHE_S:
            return hit[1]

        async def load() -> list[dict[str, Any]]:
            async with connection.open_lockdown(udid) as lockdown:
                return [
                    {
                        "bundleId": a.bundle_id,
                        "name": a.name,
                        "version": a.version,
                        "build": a.build,
                    }
                    for a in await instruments.installed_apps(lockdown)
                ]

        apps: list[dict[str, Any]] = _run(load())
        with self._lock:
            self._apps[udid] = (time.monotonic(), apps)
        return apps


def fetch_icons(udid: str, bundle_ids: list[str]) -> dict[str, bytes]:
    """PNG icons of the given apps, read from the phone in one SpringBoard session."""

    async def load() -> dict[str, bytes]:
        async with connection.open_lockdown(udid) as lockdown:
            return await instruments.app_icons(lockdown, bundle_ids)

    icons: dict[str, bytes] = _run(load())
    return icons


def run_doctor(udid: str | None, cwd: Path) -> dict[str, Any]:
    """`ios-perf doctor --json` in a child process (it opens and closes its own tunnel)."""
    cmd = [sys.executable, "-m", "ios_perf", "doctor", "--json"]
    if udid:
        cmd += ["--udid", udid]
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=DOCTOR_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"the checks did not finish in {DOCTOR_TIMEOUT_S:.0f} s"}
    try:
        report: dict[str, Any] = json.loads(proc.stdout)
    except ValueError:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        return {"ok": False, "error": " ".join(tail) or f"doctor exited {proc.returncode}"}
    return report
