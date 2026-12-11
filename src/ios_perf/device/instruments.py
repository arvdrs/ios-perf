"""Instruments channels and app lookup used during a run (adapter over pymobiledevice3 11.75.0).

Collectors open their data channels through these helpers so pymobiledevice3 names stay in the
`device` package. Facts verified on iOS 27.2.1 (2026-12-11):

* Sysmontap returns process and system values in the order the attributes were requested; system
  memory counts are 16 KiB pages that add up to ``physMemSize``.
* Graphics yields one sample per ~1.015 s (first one skipped: it does not cover a full second).
* NetworkStatistics (Xcode's network gauge) gives cumulative per-PID rx/tx bytes.
* DiagnosticsService answers a battery read in ~30 ms over the tunnel.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from pymobiledevice3.services.diagnostics import DiagnosticsService
from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.graphics import Graphics
from pymobiledevice3.services.dvt.instruments.network_statistics import NetworkStatistics
from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl
from pymobiledevice3.services.dvt.instruments.sysmontap import Sysmontap
from pymobiledevice3.services.installation_proxy import InstallationProxyService

from ios_perf.device.connection import translate
from ios_perf.device.types import ErrorKind

#: iOS on arm64 uses 16 KiB VM pages (sysmontap memory counts are in pages).
PAGE_SIZE_BYTES = 16384


@asynccontextmanager
async def dvt(provider: Any) -> AsyncIterator[Any]:
    """One Instruments (DTX) connection, shared by every channel of a run."""
    conn = DvtProvider(provider)
    try:
        await conn.__aenter__()
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    try:
        yield conn
    finally:
        await conn.__aexit__(None, None, None)


@asynccontextmanager
async def sysmontap(
    dvt_conn: Any, process_attrs: list[str], system_attrs: list[str], interval_ms: int
) -> AsyncIterator[AsyncIterator[Any]]:
    """Raw sysmontap rows (dicts; other payloads are passed through for the caller to skip)."""
    tap = Sysmontap(dvt_conn, process_attrs, system_attrs, interval_ms=interval_ms)
    async with tap:
        yield tap.__aiter__()


@asynccontextmanager
async def graphics(dvt_conn: Any) -> AsyncIterator[AsyncIterator[Any]]:
    async with Graphics(dvt_conn) as g:
        yield g.__aiter__()


@asynccontextmanager
async def network_statistics(
    dvt_conn: Any, pid: int, interval_ms: int
) -> AsyncIterator[AsyncIterator[dict[int, dict[str, Any]]]]:
    async with NetworkStatistics(dvt_conn, [pid], interval_ms=interval_ms) as ns:
        yield ns.__aiter__()


@asynccontextmanager
async def diagnostics(provider: Any) -> AsyncIterator[Any]:
    """Battery registry reads: ``await svc.get_battery()``."""
    async with DiagnosticsService(provider) as svc:
        yield svc


async def pid_for_bundle(dvt_conn: Any, bundle_id: str) -> int | None:
    """PID of the running app, or None when it is not running."""
    try:
        async with ProcessControl(dvt_conn) as pc:
            pid = await pc.process_identifier_for_bundle_identifier(bundle_id)
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    return int(pid) or None


async def launch_app(dvt_conn: Any, bundle_id: str) -> int:
    """Launch (or bring to front) an installed app. Returns its PID."""
    try:
        async with ProcessControl(dvt_conn) as pc:
            return int(await pc.launch(bundle_id, kill_existing=False))
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc


async def process_name(dvt_conn: Any, pid: int) -> str | None:
    """The process name sysmontap reports for `pid` (the app's executable)."""
    try:
        async with DeviceInfo(dvt_conn) as info:
            for proc in await info.proclist():
                if proc.get("pid") == pid:
                    name = proc.get("name")
                    return str(name) if name else None
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    return None


async def cpu_count(dvt_conn: Any) -> int | None:
    try:
        async with DeviceInfo(dvt_conn) as info:
            hardware = await info.hardware_information()  # type: ignore[no-untyped-call]
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    cpus = hardware.get("numberOfCpus") if isinstance(hardware, dict) else None
    return None if cpus is None else int(cpus)


@dataclass(frozen=True)
class AppInfo:
    bundle_id: str
    name: str | None
    version: str | None
    build: str | None
    executable: str | None
    installed_mb: float | None  # static + dynamic disk usage, decimal MB; None for system apps


async def app_info(lockdown: Any, bundle_id: str) -> AppInfo | None:
    """Installed app details, or None when the app is not installed."""
    try:
        async with InstallationProxyService(lockdown=lockdown) as proxy:
            apps = await proxy.get_apps(calculate_sizes=True, bundle_identifiers=[bundle_id])
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    app = apps.get(bundle_id)
    if not app:
        return None
    static, dynamic = app.get("StaticDiskUsage"), app.get("DynamicDiskUsage")
    size = None if static is None else round((int(static) + int(dynamic or 0)) / 1e6, 2)
    return AppInfo(
        bundle_id=bundle_id,
        name=app.get("CFBundleDisplayName") or app.get("CFBundleName"),
        version=app.get("CFBundleShortVersionString"),
        build=app.get("CFBundleVersion"),
        executable=app.get("CFBundleExecutable"),
        installed_mb=size,
    )
