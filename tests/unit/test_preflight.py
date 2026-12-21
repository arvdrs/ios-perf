"""Checks before recording (`session.preflight`), with fake device and proxy."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import pytest

from ios_perf import events
from ios_perf.capture.har_proxy import (
    HarProxy,
    PortInUse,
    ProxyLog,
    mitmdump_command,
    parse_proxy_events,
    parse_proxy_log,
)
from ios_perf.device.types import BatteryState, DeviceError, ErrorKind
from ios_perf.session import preflight
from ios_perf.session.preflight import FAIL, NOTE, PASS, Plan, PreflightFailed, run_checks


def battery(charging: bool) -> BatteryState:
    return BatteryState(
        level_pct=90,
        charging=charging,
        external_power=charging,
        temp_c=30.0,
        voltage_mv=4000,
        current_ma=None,
        remaining_mah=None,
        full_charge_mah=None,
        design_mah=None,
        cycle_count=None,
    )


class FakeProxy:
    def __init__(self, logs: list[ProxyLog], fail: bool = False, busy: bool = False) -> None:
        self.logs = logs
        self.fail = fail
        self.busy = busy
        self.started = self.stopped = False

    async def start(self) -> None:
        if self.busy:
            raise PortInUse("port 8080 is already in use by another program on this computer")
        if self.fail:
            raise OSError("address already in use")
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    def live(self) -> ProxyLog:
        return self.logs.pop(0) if len(self.logs) > 1 else self.logs[0]

    @property
    def address(self) -> str | None:
        return "192.168.1.5"


class FakeOps:
    def __init__(
        self,
        *,
        shot: bytes | None = b"png",
        shot_hangs: bool = False,
        proxy: FakeProxy | None = None,
        charging: bool = True,
        ffmpeg: str | None = "/usr/bin/ffmpeg",
        mitmdump: str | None = "/usr/bin/mitmdump",
        profiles: dict[str, str] | None = None,
        fingerprint: str | None = None,
    ) -> None:
        self.shot, self.shot_hangs = shot, shot_hangs
        self._profiles, self._fingerprint = profiles, fingerprint
        self.fake_proxy = proxy or FakeProxy([ProxyLog(3, ("192.168.1.20",), (), 2, 1)])
        self.charging = charging
        self._ffmpeg, self._mitmdump = ffmpeg, mitmdump
        self.launched = 0
        self.fresh = 0

    async def screenshot(self) -> bytes:
        if self.shot_hangs:
            await asyncio.sleep(3600)
        if self.shot is None:
            raise DeviceError(ErrorKind.SERVICE, "channel closed")
        return self.shot

    async def launch_app(self, fresh: bool = False) -> int:
        self.launched += 1
        self.fresh += fresh
        return 123

    async def battery(self) -> BatteryState:
        return battery(self.charging)

    async def profiles(self) -> dict[str, str]:
        if self._profiles is None:
            raise DeviceError(ErrorKind.SERVICE, "no profile service")
        return self._profiles

    def ca_fingerprint(self) -> str | None:
        return self._fingerprint

    def ffmpeg(self) -> str | None:
        return self._ffmpeg

    def mitmdump(self) -> str | None:
        return self._mitmdump

    def proxy(self, folder: Path, mitmdump: str, port: int) -> FakeProxy:
        return self.fake_proxy


PLAN = Plan(app_name="Myntra", video=True, har=True, har_port=8080)


def run(ops: FakeOps, plan: Plan = PLAN) -> list[preflight.CheckResult]:
    return asyncio.run(run_checks(ops, plan, proxy_wait_s=0.05, poll_s=0.01))


def failed(exc: pytest.ExceptionInfo[PreflightFailed]) -> dict[str, preflight.CheckResult]:
    return {r.key: r for r in exc.value.results if r.status == FAIL}


def test_all_checks_pass_and_usb_power_is_only_a_note() -> None:
    ops = FakeOps()
    results = {r.key: r for r in run(ops)}
    assert [results[k].status for k in ("ready", "video", "har")] == [PASS, PASS, PASS]
    assert results["power"].status == NOTE
    assert ops.launched == 1 and ops.fake_proxy.started and ops.fake_proxy.stopped
    assert "decrypted" in results["har"].detail


def test_only_requested_captures_are_checked() -> None:
    results = run(FakeOps(charging=False), Plan("Myntra", video=False, har=False, har_port=8080))
    assert [(r.key, r.status) for r in results] == [("ready", PASS), ("power", PASS)]


def test_stuck_screen_capture_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight, "SCREENSHOT_TIMEOUT_S", 0.05)
    with pytest.raises(PreflightFailed) as exc:
        run(FakeOps(shot_hangs=True))
    video = failed(exc)["video"]
    assert "no screenshot" in video.detail and "restart the iPhone" in (video.fix or "")
    assert "Screen capture" in str(exc.value)


def test_missing_tools_fail_their_checks() -> None:
    with pytest.raises(PreflightFailed) as exc:
        run(FakeOps(ffmpeg=None, mitmdump=None))
    assert set(failed(exc)) == {"video", "har"}


def test_no_proxy_traffic_says_how_to_set_the_proxy() -> None:
    ops = FakeOps(proxy=FakeProxy([ProxyLog()]))
    with pytest.raises(PreflightFailed) as exc:
        run(ops)
    har = failed(exc)["har"]
    assert "no traffic" in har.detail and "Configure Proxy" in (har.fix or "")
    assert "port 8080" in (har.fix or "") and ops.fake_proxy.stopped


def test_refused_certificate_says_to_trust_the_ca_or_drop_pinning() -> None:
    seen = ProxyLog(5, ("192.168.1.20",), ("api.example.com", "gateway.icloud.com"), 0, 0)
    with pytest.raises(PreflightFailed) as exc:
        run(FakeOps(proxy=FakeProxy([seen])))
    har = failed(exc)["har"]
    assert "api.example.com" in har.detail and "mitm.it" in (har.fix or "")
    assert "pins" in (har.fix or "") and "icloud" not in har.detail


@pytest.mark.parametrize(
    ("profiles", "state", "fix"),
    [
        ({"oursa": "mitmproxy"}, "installed but not trusted", "Certificate Trust Settings"),
        ({"other": "mitmproxy"}, "from another computer", "remove it"),
        ({"other": "Work VPN"}, "not installed on the iPhone", "mitm.it"),
        (None, None, "first time on this computer"),  # the profile list could not be read
    ],
)
def test_refused_certificate_names_the_iphones_certificate_state(
    profiles: dict[str, str] | None, state: str | None, fix: str
) -> None:
    seen = ProxyLog(5, ("192.168.1.20",), ("api.example.com",), 0, 0)
    ops = FakeOps(proxy=FakeProxy([seen]), profiles=profiles, fingerprint="ours")
    with pytest.raises(PreflightFailed) as exc:
        run(ops)
    har = failed(exc)["har"]
    if state:
        assert state in har.detail
    assert fix in (har.fix or "")


def test_only_apple_hosts_refusing_is_not_blamed_on_the_app() -> None:
    seen = ProxyLog(5, ("192.168.1.20",), ("gateway.icloud.com",), 0, 0)
    ops = FakeOps(proxy=FakeProxy([seen]))
    with pytest.raises(PreflightFailed) as exc:
        run(ops)
    har = failed(exc)["har"]
    assert "Apple's own services" in har.detail and "pins" not in (har.fix or "")
    assert ops.fresh == 1  # the idle app was started afresh once


def test_traffic_without_answered_https_asks_to_use_the_app() -> None:
    with pytest.raises(PreflightFailed) as exc:
        run(FakeOps(proxy=FakeProxy([ProxyLog(4, ("192.168.1.20",), (), 1, 0)])))
    assert "use the app" in (failed(exc)["har"].fix or "")


def test_https_arriving_later_passes() -> None:
    logs = [ProxyLog(), ProxyLog(1, ("192.168.1.20",), (), 0, 0), ProxyLog(2, ("x",), (), 1, 1)]
    ops = FakeOps(proxy=FakeProxy(logs))
    results = asyncio.run(run_checks(ops, PLAN, proxy_wait_s=5, poll_s=0.01))
    assert {r.key: r.status for r in results}["har"] == PASS


def test_proxy_that_cannot_start_fails() -> None:
    with pytest.raises(PreflightFailed) as exc:
        run(FakeOps(proxy=FakeProxy([ProxyLog()], fail=True)))
    assert "did not start" in failed(exc)["har"].detail


def test_busy_proxy_port_says_to_choose_another() -> None:
    with pytest.raises(PreflightFailed) as exc:
        run(FakeOps(proxy=FakeProxy([ProxyLog()], busy=True)))
    har = failed(exc)["har"]
    assert "already in use by another program" in har.detail
    assert har.fix is not None and "choose another proxy port" in har.fix


def test_checks_are_sent_as_events() -> None:
    out = io.StringIO()
    events.enable(out)
    try:
        run(FakeOps())
    finally:
        events.disable()
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert lines[0] == {"event": "phase", "phase": "checking"}
    final = {e["key"]: e["status"] for e in lines if e["event"] == "check"}
    assert final == {"ready": PASS, "video": PASS, "har": PASS, "power": NOTE}
    assert any(e.get("status") == "running" for e in lines)


def test_proxy_events_count_requests_and_list_refused_hosts_app_first() -> None:
    text = (
        "connect 192.168.1.20\n"
        "connect 192.168.1.20\n"
        "connect 192.168.1.5\n"  # our own start-up probe
        "tls-fail 192.168.1.20 gateway.icloud.com\n"
        "tls-fail 192.168.1.20 api.example.com\n"
        "tls-fail 192.168.1.20 cdn.example.com\n"
        "tls-ok 192.168.1.20 cdn.example.com\n"  # refused once, accepted later: not refused
        "flow 192.168.1.20 https cdn.example.com 200\n"
        "flow 192.168.1.20 https cdn.example.com 0\n"
        "flow 192.168.1.20 http example.com 200\n"
        "flow 192.168.1.5 https self.example.com 200\n"
    )
    log = parse_proxy_events(text, "192.168.1.5")
    assert (log.connections, log.clients, log.requests, log.https_answered) == (
        2,
        ("192.168.1.20",),
        3,
        1,
    )
    assert log.untrusted_hosts == ("api.example.com", "gateway.icloud.com")
    assert parse_proxy_log("[1][192.168.1.20:5] client connect\n").requests == 0


def test_proxy_follows_the_event_file_and_merges_the_logs_distrust_lines(tmp_path: Path) -> None:
    proxy = HarProxy(tmp_path, "mitmdump", har=False)
    proxy.stats.address = "192.168.1.5"
    assert proxy.live().connections == 0  # nothing written yet
    proxy.log_path.write_text(
        "[16:10:24.375][192.168.1.20:49836] Client TLS handshake failed. The client does not "
        "trust the proxy's certificate for api.example.com (tlsv1 alert unknown ca)\n"
    )
    proxy.events_path.write_text("connect 192.168.1.20\ntls-fail 192.168.1.20 x.icloud.com\n")
    live = proxy.live()
    assert live.connections == 1 and live.untrusted_hosts == ("api.example.com", "x.icloud.com")
    proxy._read_log()
    assert proxy.stats.log == live
    assert not proxy.log_path.exists() and not proxy.events_path.exists()


def test_mitmdump_runs_the_flow_addon_and_writes_a_har_only_when_asked() -> None:
    with_har = mitmdump_command("mitmdump", "10.0.0.2", 8080, Path("/tmp/x.har"))
    without = mitmdump_command("mitmdump", "10.0.0.2", 8080, None)
    assert "hardump=/tmp/x.har" in with_har and not any("hardump" in a for a in without)
    for cmd in (with_har, without):
        addon = Path(cmd[cmd.index("-s") + 1])
        assert addon.name == "mitm_flows.py" and addon.is_file()
        assert "flow_detail=0" in cmd
