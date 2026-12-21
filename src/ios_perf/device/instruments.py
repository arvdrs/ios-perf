"""Instruments channels and app lookup used during a run (adapter over pymobiledevice3 11.75.0).

Collectors open their data channels through these helpers so pymobiledevice3 names stay in the
`device` package. Facts verified on iOS 27.2.1 (2026-12-11):

* Sysmontap returns process and system values in the order the attributes were requested; system
  memory counts are 16 KiB pages that add up to ``physMemSize``.
* Graphics yields one sample per ~1.015 s (first one skipped: it does not cover a full second).
* NetworkStatistics (Xcode's network gauge) gives cumulative per-PID rx/tx bytes.
* DiagnosticsService answers a battery read in ~30 ms over the tunnel.
* ActivityTraceTap accepts an os_log predicate in its config, applied on the device: filtered to
  the app-launch subsystem it sends ~100 rows per launch instead of ~3000 log rows per second.
* CoreProfileSessionTap (kdebug) filtered to the display pipeline sends ~500 events/s; one of them
  marks every frame drawn (2026-12-15, see docs/device_notes.md "Frame-timing spike"). The HID
  subclass adds touch events (digitizer, ~130/s per receiving process while a finger moves).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import queue as queue_mod
import struct
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

from pykdebugparser.kd_buf_parser import (
    RAW_VERSION2_BYTES,
    RAW_VERSION_SIZE,
    V2_EVENTS_ALIGNMENT,
    KdHeaderV2,
    KdThreadmap,
)
from pymobiledevice3.services.diagnostics import DiagnosticsService
from pymobiledevice3.services.dvt.instruments.activity_trace_tap import (
    ActivityTraceTap,
    decode_message_format,
)
from pymobiledevice3.services.dvt.instruments.core_profile_session_tap import (
    STACKSHOT_HEADER,
    CoreProfileSessionTap,
)
from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.energy_monitor import EnergyMonitor
from pymobiledevice3.services.dvt.instruments.graphics import Graphics
from pymobiledevice3.services.dvt.instruments.network_statistics import NetworkStatistics
from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl
from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot
from pymobiledevice3.services.dvt.instruments.sysmontap import Sysmontap
from pymobiledevice3.services.installation_proxy import InstallationProxyService
from pymobiledevice3.services.springboard import SpringBoardServicesService

from ios_perf.device.connection import translate
from ios_perf.device.types import ErrorKind, LaunchSignpost

log = logging.getLogger(__name__)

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
async def energy_gauge(dvt_conn: Any, pid: int) -> AsyncIterator[AsyncIterator[dict[Any, Any]]]:
    """Xcode's Energy Impact gauge for one PID.

    Each item is a fresh sample, taken when it is asked for: ``{pid: {"energy.cost": ..., ...}}``
    (the PID key may come back as a string). The caller paces the iteration.
    """
    async with EnergyMonitor(dvt_conn, [pid]) as em:
        yield em.__aiter__()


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


async def launch_app(dvt_conn: Any, bundle_id: str, fresh: bool = False) -> int:
    """Launch (or bring to front) an installed app; `fresh` ends a running copy first."""
    try:
        async with ProcessControl(dvt_conn) as pc:
            return int(await pc.launch(bundle_id, kill_existing=fresh))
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
    app_mb: float | None = None  # static: the app bundle as installed (what the size limit checks)
    data_mb: float | None = None  # dynamic: the app's documents, caches and other saved data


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
    app_mb = None if static is None else round(int(static) / 1e6, 2)
    data_mb = None if dynamic is None else round(int(dynamic) / 1e6, 2)
    return AppInfo(
        bundle_id=bundle_id,
        name=app.get("CFBundleDisplayName") or app.get("CFBundleName"),
        version=app.get("CFBundleShortVersionString"),
        build=app.get("CFBundleVersion"),
        executable=app.get("CFBundleExecutable"),
        installed_mb=size,
        app_mb=app_mb,
        data_mb=data_mb,
    )


@dataclass(frozen=True)
class InstalledApp:
    bundle_id: str
    name: str | None
    version: str | None
    build: str | None


async def installed_apps(lockdown: Any) -> list[InstalledApp]:
    """User-installed apps (App Store, TestFlight, enterprise and development builds), by name."""
    try:
        async with InstallationProxyService(lockdown=lockdown) as proxy:
            apps = await proxy.get_apps(application_type="User")
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    out = [
        InstalledApp(
            bundle_id=bundle_id,
            name=app.get("CFBundleDisplayName") or app.get("CFBundleName"),
            version=app.get("CFBundleShortVersionString"),
            build=app.get("CFBundleVersion"),
        )
        for bundle_id, app in apps.items()
    ]
    return sorted(out, key=lambda a: ((a.name or a.bundle_id).lower(), a.bundle_id))


async def app_icons(lockdown: Any, bundle_ids: list[str]) -> dict[str, bytes]:
    """Home-screen icons (PNG) of installed apps, over one SpringBoard session.

    Apps without an icon (or that fail) are left out; one bad app does not stop the rest.
    """
    out: dict[str, bytes] = {}
    try:
        async with SpringBoardServicesService(lockdown=lockdown) as springboard:
            for bundle_id in bundle_ids:
                try:
                    png = await springboard.get_icon_pngdata(bundle_id)
                except Exception:
                    log.debug("no icon for %s", bundle_id, exc_info=True)
                    continue
                if png:
                    out[bundle_id] = bytes(png)
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    return out


#: iOS's own launch measurement signposts (what Xcode's launch metrics are built on).
LAUNCH_SUBSYSTEM = "com.apple.app_launch_measurement"
LAUNCH_CATEGORY = "ApplicationLaunch"
_LAUNCH_PREDICATE = f'subsystem == "{LAUNCH_SUBSYSTEM}" AND category == "{LAUNCH_CATEGORY}"'


def _signpost(row: Any) -> LaunchSignpost | None:
    event = getattr(row, "event_type", None)
    when = getattr(row, "device_time", None)
    name = getattr(row, "name", None)
    if not event or when is None or not isinstance(name, str):
        return None
    if getattr(row, "subsystem", None) != LAUNCH_SUBSYSTEM:
        return None
    ident = getattr(row, "identifier", b"")
    try:
        text = decode_message_format(
            getattr(row, "message", None), getattr(row, "format_string", None)
        )
    except Exception:  # an undecodable message must not lose the timing
        text = ""
    return LaunchSignpost(
        name=name,
        event=str(event),
        identifier=ident.hex() if isinstance(ident, bytes) else str(ident),
        process=int(getattr(row, "process", 0) or 0),
        t=when.timestamp(),
        text=str(text),
    )


@asynccontextmanager
async def launch_signposts(dvt_conn: Any) -> AsyncIterator[AsyncIterator[LaunchSignpost]]:
    """Stream iOS's app-launch signposts (filtered on the device)."""
    try:
        tap = ActivityTraceTap(dvt_conn)
        tap._config["predicate"] = _LAUNCH_PREDICATE  # verified with 11.75.0: config sent as-is
        await tap.__aenter__()  # type: ignore[no-untyped-call]
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc

    async def rows() -> AsyncIterator[LaunchSignpost]:
        async for row in tap:
            sp = _signpost(row)
            if sp is not None:
                yield sp

    try:
        yield rows()
    finally:
        try:
            await tap.__aexit__(None, None, None)
        except Exception:
            log.debug("closing the launch signpost tap failed", exc_info=True)


async def kill_pid(dvt_conn: Any, pid: int) -> None:
    try:
        async with ProcessControl(dvt_conn) as pc:
            await pc.kill(pid)
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc


@asynccontextmanager
async def screenshotter(dvt_conn: Any) -> AsyncIterator[Callable[[], Awaitable[bytes]]]:
    """A function returning one full-resolution PNG screenshot (~0.8 s, ~8.7 MB on iPhone 14 Plus).

    Each `screenshotter` is its own Instruments channel; two channels in parallel roughly double
    the frame rate (one channel serves one request at a time).
    """
    try:
        shot = Screenshot(dvt_conn)
        await shot.__aenter__()
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc

    async def take() -> bytes:
        try:
            return bytes(await shot.get_screenshot())
        except Exception as exc:
            raise translate(exc, ErrorKind.SERVICE) from exc

    try:
        yield take
    finally:
        try:
            await shot.__aexit__(None, None, None)
        except Exception:
            log.debug("closing a screenshot channel failed", exc_info=True)


#: kdebug filters: the display pipeline (class 0x31 DBG_IMG, subclass 0x80) and HID input
#: (class 0x05 DBG_IOKIT, subclass 0x23 DBG_IOHID).
DISPLAY_TRACE_FILTERS = frozenset({(0x31 << 24) | (0x80 << 16), (0x05 << 24) | (0x23 << 16)})
#: kd_buf record: timestamp (mach ticks), arg0, arg1, arg2 + arg3 + thread id (skipped), debugid,
#: cpu and unused (skipped).
_KD_BUF = struct.Struct("<QQQ24xI12x")

#: A kdebug event: (timestamp, debugid, arg0, arg1). Timestamps are mach ticks from
#: `kd_buf_events` and device seconds in a `TraceChunk`.
KdEvent = tuple[int, int, int, int]


def kd_buf_events(data: bytes) -> list[KdEvent]:
    """(timestamp in mach ticks, debugid, arg0, arg1) of every kd_buf record in one kdebug chunk.

    The first chunk starts with a header and thread map, padded to 4 KiB, before its records.
    """
    start = 0
    if data.startswith(RAW_VERSION2_BYTES):
        header = KdHeaderV2.parse(data[RAW_VERSION_SIZE : RAW_VERSION_SIZE + KdHeaderV2.SIZE])
        start = RAW_VERSION_SIZE + KdHeaderV2.SIZE + header.number_of_threads * KdThreadmap.SIZE
        start += -start % V2_EVENTS_ALIGNMENT
    end = start + (len(data) - start) // _KD_BUF.size * _KD_BUF.size
    return [
        (ts, debugid, a0, a1)
        for ts, a0, a1, debugid in _KD_BUF.iter_unpack(memoryview(data)[start:end])
    ]


@dataclass(frozen=True)
class TraceChunk:
    """kdebug events as received: ``received`` is time.monotonic() on arrival, ``events`` are
    (device seconds, debugid, arg0, arg1) in device order."""

    received: float
    events: list[tuple[float, int, int, int]]


class _QueuePut:
    """The `put` that `CoreProfileSessionTap.pump_kdbuf_chunks` calls, into an asyncio queue."""

    def __init__(self, q: asyncio.Queue[Any]) -> None:
        self.q = q

    def put(self, item: Any) -> None:
        self.q.put_nowait(item)


@asynccontextmanager
async def display_trace(dvt_conn: Any) -> AsyncIterator[AsyncIterator[TraceChunk]]:
    """kdebug events of the display pipeline and HID input (device-wide), one `TraceChunk` per
    message.

    Only one kdebug session can run on the device; another owner (Instruments, tailspind) makes
    this fail or stay silent.
    """
    try:
        time_config = await CoreProfileSessionTap.get_time_config(dvt_conn)
        tap = CoreProfileSessionTap(
            dvt_conn, time_config, filters=set(DISPLAY_TRACE_FILTERS), sample_callstacks=False
        )
        await tap.__aenter__()  # type: ignore[no-untyped-call]  # untyped in pymobiledevice3
    except Exception as exc:
        raise translate(exc, ErrorKind.SERVICE) from exc
    seconds_per_tick = int(time_config["numer"]) / int(time_config["denom"]) / 1e9
    queue: asyncio.Queue[Any] = asyncio.Queue()
    # The pump only calls `put`, so the adapter stands in for the queue.Queue it is typed for.
    sink = cast("queue_mod.Queue[Any]", _QueuePut(queue))
    pump = asyncio.create_task(tap.pump_kdbuf_chunks(sink), name="kdebug-pump")

    async def chunks() -> AsyncIterator[TraceChunk]:
        while True:
            data = await queue.get()
            if data is None:
                return
            if isinstance(data, BaseException):
                raise translate(data, ErrorKind.SERVICE) from data
            if data.startswith(b"bplist") or data.startswith(STACKSHOT_HEADER):
                continue
            received = time.monotonic()
            events = [(ts * seconds_per_tick, d, a0, a1) for ts, d, a0, a1 in kd_buf_events(data)]
            if events:
                yield TraceChunk(received, events)

    try:
        yield chunks()
    finally:
        pump.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await pump
        with contextlib.suppress(Exception):
            await tap.__aexit__(None, None, None)
