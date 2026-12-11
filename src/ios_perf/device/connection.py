"""Device discovery, lockdown sessions and the iOS 17+ tunnel (over pymobiledevice3 11.75.0).

Only `ios_perf.device` (plus `app/` and `collectors/`) may import pymobiledevice3. Every call here
translates library exceptions into `DeviceError` so callers never see pymobiledevice3 types.

Tunnel: iOS 17+ developer services go through pymobiledevice3's in-process, no-root
`UserspaceRsdTunnel` (decision 2026-12-11, see docs/device_notes.md). It allows one tunnel per
process, so callers open it once and share the provider it yields.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from pymobiledevice3 import usbmux
from pymobiledevice3.exceptions import (
    ConnectionFailedError,
    ConnectionFailedToUsbmuxdError,
    DeviceNotFoundError,
    MuxException,
    NoDeviceConnectedError,
    NotPairedError,
    NotTrustedError,
    PairingError,
    UserspaceTunnelUnavailableError,
)
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.lockdown_service_provider import LockdownServiceProvider
from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel

from ios_perf.device.types import TUNNEL_MIN_IOS, DeviceError, DeviceRef, ErrorKind

log = logging.getLogger(__name__)

#: Label pymobiledevice3 sends to lockdownd; shows up in the device's logs.
LOCKDOWN_LABEL = "ios-perf"


def translate(exc: BaseException, default: ErrorKind = ErrorKind.OTHER) -> DeviceError:
    """Map a pymobiledevice3 (or OS) exception to a `DeviceError` with a plain message."""
    if isinstance(exc, DeviceError):
        return exc
    text = str(exc) or type(exc).__name__
    # Order matters: ConnectionFailedToUsbmuxdError < ConnectionFailedError < MuxException.
    if isinstance(exc, ConnectionFailedToUsbmuxdError):
        return DeviceError(ErrorKind.USBMUX, f"usbmux daemon unreachable ({text})")
    if isinstance(exc, DeviceNotFoundError | NoDeviceConnectedError | ConnectionFailedError):
        return DeviceError(ErrorKind.NOT_FOUND, f"device not reachable ({text})")
    if isinstance(exc, MuxException):
        return DeviceError(ErrorKind.USBMUX, f"usbmux error ({text})")
    if isinstance(exc, NotPairedError | NotTrustedError | PairingError):
        return DeviceError(ErrorKind.PAIRING, f"{type(exc).__name__}: {text}")
    if isinstance(exc, UserspaceTunnelUnavailableError):
        return DeviceError(ErrorKind.TUNNEL, text)
    if default is ErrorKind.USBMUX and isinstance(exc, FileNotFoundError | ConnectionRefusedError):
        return DeviceError(ErrorKind.USBMUX, f"usbmux daemon unreachable ({text})")
    return DeviceError(default, f"{type(exc).__name__}: {text}")


async def list_devices() -> list[DeviceRef]:
    """Devices usbmuxd knows about, one entry per UDID (USB preferred over Network)."""
    try:
        found = await usbmux.list_devices()
    except Exception as exc:
        raise translate(exc, ErrorKind.USBMUX) from exc
    by_udid: dict[str, DeviceRef] = {}
    for dev in found:
        ref = DeviceRef(udid=dev.serial, connection=dev.connection_type)
        if dev.serial not in by_udid or ref.connection == "USB":
            by_udid[dev.serial] = ref
    return list(by_udid.values())


@asynccontextmanager
async def open_lockdown(
    udid: str, autopair: bool = False, pair_timeout: float | None = None
) -> AsyncIterator[Any]:
    """A lockdown client for `udid`. `autopair=False` never shows the Trust dialog by itself."""
    try:
        client = await create_using_usbmux(
            serial=udid, autopair=autopair, pair_timeout=pair_timeout, label=LOCKDOWN_LABEL
        )
    except Exception as exc:
        raise translate(exc, ErrorKind.NOT_FOUND) from exc
    try:
        yield client
    finally:
        try:
            await client.close()
        except Exception:  # closing a dead connection must not hide the real error
            log.debug("lockdown close failed", exc_info=True)


def needs_tunnel(ios_version: str | None) -> bool:
    try:
        return ios_version is not None and int(ios_version.split(".")[0]) >= TUNNEL_MIN_IOS
    except ValueError:
        return False


@asynccontextmanager
async def developer_provider(
    udid: str, ios_version: str | None
) -> AsyncIterator[LockdownServiceProvider]:
    """The service provider for developer (DVT) services.

    iOS 17+: an RSD over the in-process no-root tunnel. Older iOS: plain lockdown.
    Tunnel failures raise `DeviceError(TUNNEL)`.
    """
    if not needs_tunnel(ios_version):
        async with open_lockdown(udid) as lockdown:
            yield lockdown
        return
    tunnel = UserspaceRsdTunnel(serial=udid, autopair=False)
    try:
        rsd = await tunnel.aopen()
    except Exception as exc:
        raise translate(exc, ErrorKind.TUNNEL) from exc
    try:
        yield rsd
    finally:
        try:
            await tunnel.aclose()
        except Exception:
            log.debug("tunnel close failed", exc_info=True)
