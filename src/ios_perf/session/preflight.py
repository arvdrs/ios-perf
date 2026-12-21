"""Checks before anything is recorded: a test only records when every capture it asks for works.

Decided 2026-12-17: a run that would silently lose its video or its API calls is not started.
`ios-perf run` (and so the UI) runs these checks once the developer services are open, before
launch timing and recording, and stops with the fix when one fails:

* iPhone and app: trusted, Developer Mode on, developer services open, app installed (reaching
  this point proves it; failures before it already stop the run with their own message);
* screen capture (video on): ffmpeg found and the iPhone returns one screenshot within 10 s
  (its screenshot service can hang until the phone is restarted, see docs/device_notes.md);
* API calls (HAR on): mitmdump found, a proxy started on the same address and port as the run's,
  the app opened (restarted once if it makes no call in 10 s), and at least one HTTPS request
  from the iPhone answered through the proxy within 30 s, which proves the Wi-Fi proxy is set
  and the proxy's CA is trusted. This proxy writes no HAR and is stopped before the run's own
  proxy starts.
* power: a note only. USB always charges the iPhone, so battery drain is reported as not
  measured; the other metrics are not affected. It never blocks.

Results go to the log and, with ``--events``, as ``check`` events for the UI's checklist.
Device calls stay behind `PreflightOps` (implemented over `device/` in `session.capture`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ios_perf import events
from ios_perf.analysis.network import is_apple_host
from ios_perf.capture.har_proxy import HarProxy, PortInUse, ProxyLog, local_name
from ios_perf.device.types import BatteryState, DeviceError

log = logging.getLogger(__name__)

PENDING, RUNNING, PASS, FAIL, NOTE = "pending", "running", "pass", "fail", "note"
SCREENSHOT_TIMEOUT_S = 10.0
PROXY_WAIT_S = 30.0
PROXY_POLL_S = 0.5
APP_LAUNCH_TIMEOUT_S = 30.0
#: Without an HTTPS call this long after opening the app, start it afresh once.
RELAUNCH_AFTER_S = 10.0


@dataclass
class CheckResult:
    key: str
    label: str
    status: str = PENDING
    detail: str = ""
    #: What the tester should do when the check failed (or a note needs an explanation).
    fix: str | None = None

    def emit(self) -> None:
        events.emit(
            "check",
            key=self.key,
            label=self.label,
            status=self.status,
            detail=self.detail,
            fix=self.fix,
        )


class PreflightFailed(RuntimeError):
    def __init__(self, results: list[CheckResult]) -> None:
        self.results = results
        failed = [r for r in results if r.status == FAIL]
        super().__init__(
            "checks before recording failed: "
            + "; ".join(f"{r.label}: {r.detail}" + (f" ({r.fix})" if r.fix else "") for r in failed)
        )


class Proxy(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def live(self) -> ProxyLog: ...
    @property
    def address(self) -> str | None: ...


class PreflightOps(Protocol):
    """Device and tool access the checks need (faked in unit tests)."""

    async def screenshot(self) -> bytes: ...
    async def launch_app(self, fresh: bool = False) -> int: ...
    async def battery(self) -> BatteryState: ...
    def ffmpeg(self) -> str | None: ...
    def mitmdump(self) -> str | None: ...
    def proxy(self, folder: Path, mitmdump: str, port: int) -> Proxy: ...
    async def profiles(self) -> dict[str, str]: ...
    def ca_fingerprint(self) -> str | None: ...


class CheckProxy:
    """`HarProxy` without a HAR, as a `Proxy`."""

    def __init__(self, folder: Path, mitmdump: str, port: int) -> None:
        self._proxy = HarProxy(folder, mitmdump, port, har=False)

    async def start(self) -> None:
        await self._proxy.start()

    async def stop(self) -> None:
        await self._proxy.stop()

    def live(self) -> ProxyLog:
        return self._proxy.live()

    @property
    def address(self) -> str | None:
        return self._proxy.stats.address


def proxy_server(address: str | None, port: int) -> str:
    name = local_name()
    where = f"{name} (or {address})" if name and address else address or "this computer's address"
    return f"server {where}, port {port}"


@dataclass
class Plan:
    app_name: str
    video: bool
    har: bool
    har_port: int


async def run_checks(
    ops: PreflightOps,
    plan: Plan,
    *,
    clock: Callable[[], float] = time.monotonic,
    proxy_wait_s: float = PROXY_WAIT_S,
    poll_s: float = PROXY_POLL_S,
) -> list[CheckResult]:
    """Run every check; raise `PreflightFailed` when one fails. Returns the results."""
    ready = CheckResult("ready", "iPhone and app")
    video = CheckResult("video", "Screen capture") if plan.video else None
    har = CheckResult("har", "API calls (proxy)") if plan.har else None
    power = CheckResult("power", "Power")
    results = [r for r in (ready, video, har, power) if r is not None]
    events.emit("phase", phase="checking")
    for r in results:
        r.emit()

    _done(
        ready,
        PASS,
        f"trusted, Developer Mode on, developer services open, {plan.app_name} installed",
    )
    if video is not None:
        await _check_video(ops, video, clock)
    if har is not None:
        await _check_har(ops, har, plan, clock, proxy_wait_s, poll_s)
    await _check_power(ops, power)

    if any(r.status == FAIL for r in results):
        raise PreflightFailed(results)
    return results


def _done(r: CheckResult, status: str, detail: str, fix: str | None = None) -> None:
    r.status, r.detail, r.fix = status, detail, fix
    r.emit()
    line = f"check {r.label}: {status.upper()}: {detail}" + (f" ({fix})" if fix else "")
    if status == FAIL:
        log.error("%s", line)
    elif status == NOTE:
        log.warning("%s", line)
    else:
        log.info("%s", line)


def _running(r: CheckResult, detail: str) -> None:
    r.status, r.detail = RUNNING, detail
    r.emit()
    log.info("check %s: %s", r.label, detail)


async def _check_video(ops: PreflightOps, r: CheckResult, clock: Callable[[], float]) -> None:
    if ops.ffmpeg() is None:
        _done(
            r,
            FAIL,
            "ffmpeg is not installed",
            "install it (apt install ffmpeg / brew install ffmpeg), or turn the video off",
        )
        return
    _running(r, "asking the iPhone for one screenshot…")
    t0 = clock()
    try:
        png = await asyncio.wait_for(ops.screenshot(), SCREENSHOT_TIMEOUT_S)
    except TimeoutError:
        _done(
            r,
            FAIL,
            f"the iPhone returned no screenshot in {SCREENSHOT_TIMEOUT_S:.0f} s "
            "(its screen capture is stuck)",
            "restart the iPhone (power off and on), then try again; or turn the video off",
        )
        return
    except DeviceError as exc:
        _done(r, FAIL, f"screenshot failed: {exc}", "restart the iPhone, then try again")
        return
    if not png:
        _done(
            r, FAIL, "the iPhone returned an empty screenshot", "restart the iPhone, then try again"
        )
        return
    _done(r, PASS, f"a screenshot in {clock() - t0:.1f} s")


async def _check_har(
    ops: PreflightOps,
    r: CheckResult,
    plan: Plan,
    clock: Callable[[], float],
    wait_s: float,
    poll_s: float,
) -> None:
    mitmdump = ops.mitmdump()
    if mitmdump is None:
        _done(
            r,
            FAIL,
            "mitmdump is not installed",
            "install mitmproxy (pipx install mitmproxy / brew install mitmproxy), or turn API "
            "call capture off",
        )
        return
    _running(r, "starting the proxy…")
    with tempfile.TemporaryDirectory(prefix="ios-perf-check-") as tmp:
        proxy = ops.proxy(Path(tmp), mitmdump, plan.har_port)
        try:
            await proxy.start()
        except PortInUse as exc:
            _done(
                r,
                FAIL,
                f"the proxy did not start: {exc}",
                f"choose another proxy port (the UI's Proxy port field, or --har-port) and "
                f"enter it on the iPhone too; or close the program using port {plan.har_port}",
            )
            return
        except OSError as exc:
            _done(
                r,
                FAIL,
                f"the proxy did not start: {exc}",
                f"close the program using port {plan.har_port}, or check this computer's "
                "network connection",
            )
            return
        try:
            await _wait_for_https(ops, r, plan, proxy, clock, wait_s, poll_s)
        finally:
            with contextlib.suppress(Exception):
                await proxy.stop()


async def _wait_for_https(
    ops: PreflightOps,
    r: CheckResult,
    plan: Plan,
    proxy: Proxy,
    clock: Callable[[], float],
    wait_s: float,
    poll_s: float,
) -> None:
    server = proxy_server(proxy.address, plan.har_port)
    _running(
        r, f"opening {plan.app_name} and waiting for its API calls through the proxy ({server})…"
    )
    try:
        await asyncio.wait_for(ops.launch_app(), APP_LAUNCH_TIMEOUT_S)
    except (DeviceError, TimeoutError) as exc:
        _done(
            r,
            FAIL,
            f"could not open {plan.app_name}: {exc or 'no answer'}",
            "unlock the iPhone and leave it on the home screen, then try again",
        )
        return
    deadline = clock() + wait_s
    relaunch_at = clock() + min(RELAUNCH_AFTER_S, wait_s / 2)
    relaunched = False
    seen = proxy.live()
    while clock() < deadline:
        seen = proxy.live()
        if seen.https_answered > 0:
            clients = ", ".join(seen.clients) or "the iPhone"
            _done(r, PASS, f"HTTPS calls decrypted ({seen.requests} in the check, from {clients})")
            return
        if not relaunched and clock() >= relaunch_at:
            # An app already open may be idle: start it afresh so it calls its servers.
            relaunched = True
            _running(r, f"no HTTPS call yet: restarting {plan.app_name} so it calls its servers…")
            with contextlib.suppress(DeviceError, TimeoutError):
                await asyncio.wait_for(ops.launch_app(fresh=True), APP_LAUNCH_TIMEOUT_S)
        await asyncio.sleep(poll_s)
    app_hosts = [h for h in seen.untrusted_hosts if not is_apple_host(h)]
    if seen.connections == 0:
        _done(
            r,
            FAIL,
            f"no traffic from the iPhone reached the proxy in {wait_s:.0f} s",
            f"on the iPhone: Settings > Wi-Fi > (i) > Configure Proxy > Manual, {server}, "
            "with the phone on the same Wi-Fi as this computer",
        )
    elif app_hosts:
        state, fix = await _certificate_advice(ops)
        _done(
            r,
            FAIL,
            "the iPhone reaches the proxy but refuses its certificate for "
            + ", ".join(app_hosts[:4])
            + (f" ({state})" if state else ""),
            fix,
        )
    else:
        _done(
            r,
            FAIL,
            f"the iPhone reaches the proxy ({seen.connections} connections) but no HTTPS call "
            f"was answered in {wait_s:.0f} s (Apple's own services always refuse a proxy)",
            "check that the mitmproxy certificate is trusted on the iPhone (http://mitm.it, "
            "then Settings > General > About > Certificate Trust Settings), use the app during "
            "the check, then try again",
        )


_INSTALL = (
    "open http://mitm.it in Safari on the iPhone (Wi-Fi proxy still set), install the profile "
    "in Settings > General > VPN & Device Management, then turn it on in Settings > General > "
    "About > Certificate Trust Settings"
)
_TRUST = "Settings > General > About > Certificate Trust Settings"


async def _certificate_advice(ops: PreflightOps) -> tuple[str | None, str]:
    """Why the iPhone refuses the proxy, from its profile list: (state, fix).

    Found 2026-12-21: an iPhone set up with another computer kept that computer's mitmproxy
    certificate, and the general advice took three rounds to get past.
    """
    general = (
        f"first time on this computer: {_INSTALL}. If it is already on, the app pins its "
        "certificates: use a build without pinning, or turn API call capture off"
    )
    fingerprint = ops.ca_fingerprint()
    if fingerprint is None:
        return None, general
    try:
        installed = await asyncio.wait_for(ops.profiles(), 10)
    except (DeviceError, TimeoutError):
        return None, general
    if any(ident.startswith(fingerprint) for ident in installed):
        return (
            "this computer's certificate is installed but not trusted",
            f"turn on mitmproxy in {_TRUST} (a new install starts with it off). If it is on, "
            "the app pins its certificates: use a build without pinning, or turn API call "
            "capture off",
        )
    others = [name for name in installed.values() if "mitm" in name.lower()]
    if others:
        return (
            "the iPhone has a mitmproxy certificate from another computer",
            "remove it in Settings > General > VPN & Device Management, then " + _INSTALL,
        )
    return "this computer's certificate is not installed on the iPhone", _INSTALL


async def _check_power(ops: PreflightOps, r: CheckResult) -> None:
    try:
        b = await asyncio.wait_for(ops.battery(), 10)
    except (DeviceError, TimeoutError) as exc:
        _done(r, NOTE, f"battery state unknown ({exc or 'no answer'})")
        return
    if b.charging or b.external_power:
        _done(
            r,
            NOTE,
            "on USB power: battery drain will show as not measured",
            "USB always powers the iPhone; every other metric is unaffected",
        )
    else:
        _done(r, PASS, "on battery")
