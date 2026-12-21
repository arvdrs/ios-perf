"""M7 artifacts: syslog filter, crash report selection, video timeline, HAR sanitizing/proxy."""

from __future__ import annotations

import asyncio
import json
import shutil
import struct
import subprocess
import threading
import time
import urllib.request
import zlib
from collections.abc import AsyncIterator
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from helpers import capture as make_capture
from ios_perf.capture import har_proxy
from ios_perf.capture.crashlogs import new_app_reports
from ios_perf.capture.har_proxy import (
    REDACTED,
    HarProxy,
    PortInUse,
    is_secret_name,
    lan_address,
    mitmdump_path,
    no_requests_hint,
    parse_proxy_log,
    port_in_use,
    redact_url,
    sanitize_har,
)
from ios_perf.capture.syslog import AppLogFilter, SyslogCapture, format_line, host_name
from ios_perf.capture.video import FrameTimeline, VideoCapture, ffmpeg_path, slots_before
from ios_perf.device.types import LogLine
from ios_perf.session.package import build_result, capture_summary

# --------------------------------------------------------------------------- syslog

T = datetime(2026, 12, 11, 15, 32, 7)


def entry(
    pid: int, process: str, message: str, level: str = "Notice", sub: str | None = None
) -> LogLine:
    return LogLine(T, pid, process, level, message, sub)


def test_log_filter_keeps_app_and_mentions() -> None:
    pid = [1381]
    f = AppLogFilter("Example", "com.example.app", lambda: pid[0])
    assert f.keep(entry(1381, "Example", "Task failed", "Error"))
    assert not f.keep(entry(1381, "Example", "debug detail", "Debug"))  # debug: dropped
    assert f.keep(entry(36, "runningboardd", "[app<com.example.app(UUID)>:1381] Process exited"))
    assert not f.keep(entry(36, "runningboardd", "com.example.app noise", "Debug"))
    assert not f.keep(entry(0, "kernel", "wlan0: something"))
    pid[0] = 2000  # relaunched: the new PID is followed, the name still matches the old one
    assert f.keep(entry(2000, "Example", "hello"))
    assert not f.keep(entry(99, "ExampleWidget", "other process"))


def test_format_line_matches_diagnostics_parser() -> None:
    from ios_perf.analysis.diagnostics import LINE_RE

    line = format_line(
        entry(1381, "Example", "Task <x> failed", "Error", "com.apple.CFNetwork"),
        host_name("iPhone 14 plus"),
    )
    assert (
        line
        == "Dec 11 15:32:07 iPhone-14-plus Example(com.apple.CFNetwork)[1381] <Error>: Task <x> failed"
    )
    m = LINE_RE.match(line)
    assert m and m["proc"] == "Example" and m["pid"] == "1381" and m["level"] == "Error"
    assert LINE_RE.match(format_line(entry(5, "kernel", "x"), "iPhone"))
    assert host_name(None) == "iPhone"


def test_syslog_capture_writes_file(tmp_path: Path) -> None:
    async def entries() -> AsyncIterator[LogLine]:
        for e in (
            entry(0, "kernel", "noise"),
            entry(1381, "Example", "first\nsecond line"),
            entry(36, "runningboardd", "com.example.app exited"),
        ):
            yield e

    cap = SyslogCapture(
        tmp_path, AppLogFilter("Example", "com.example.app", lambda: 1381), "iPhone"
    )
    asyncio.run(cap.run(entries()))
    lines = cap.path.read_text().splitlines()
    assert lines[0].endswith("Example[1381] <Notice>: first") and lines[1] == "second line"
    assert "runningboardd[36]" in lines[2]
    assert (cap.stats.lines_seen, cap.stats.lines_kept) == (3, 2)


# --------------------------------------------------------------------------- crash reports


def test_new_app_reports() -> None:
    before = ["/Example-2026-12-10-101010.ips", "/Retired"]
    after = [
        *before,
        "/Example-2026-12-11-151515.ips",
        "/example-2026-12-11-151516.ips",  # case of the process name may differ
        "/ExampleWidget-2026-12-11-151517.ips",  # another process
        "/JetsamEvent-2026-12-11-151518.ips",
        "/Example-notes.txt",
    ]
    assert new_app_reports(before, after, "Example") == [
        "/Example-2026-12-11-151515.ips",
        "/example-2026-12-11-151516.ips",
    ]


# --------------------------------------------------------------------------- video timeline


def test_slots_before() -> None:
    assert slots_before(10.0, 10.0, 5) == 0
    assert slots_before(10.0, 10.01, 5) == 1
    assert slots_before(10.0, 10.2, 5) == 1  # slot at 10.2 is not strictly before 10.2
    assert slots_before(10.0, 11.0, 5) == 5
    assert slots_before(10.0, 9.0, 5) == 0


def test_frame_timeline_follows_capture_times() -> None:
    tl = FrameTimeline(fps=5)
    assert tl.add(100.0, b"A") == []
    assert tl.add(100.45, b"B") == [(b"A", 3)]  # slots 0.0, 0.2, 0.4 show A
    assert tl.add(100.5, b"C") == []  # no slot between 0.45 and 0.5
    assert tl.add(101.0, b"D") == [(b"C", 2)]  # slots 0.6, 0.8 show C (B was superseded)
    assert tl.finish(101.3) == [(b"D", 2)]  # slots 1.0, 1.2
    assert tl.written == 7


def test_frame_timeline_finish_shows_last_frame_once() -> None:
    tl = FrameTimeline(fps=5)
    tl.add(5.0, b"A")
    assert tl.finish(5.0) == [(b"A", 1)]
    assert FrameTimeline().finish(1.0) == []


def png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    row = b"\x00" + bytes(rgb) * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


@pytest.mark.skipif(ffmpeg_path() is None, reason="ffmpeg not installed")
def test_video_capture_encodes_mp4(tmp_path: Path) -> None:
    frames = [png(64, 128, (i * 40 % 256, 0, 200)) for i in range(6)]

    async def main() -> VideoCapture:
        video = VideoCapture(tmp_path, str(ffmpeg_path()))
        counter = iter(range(10**6))

        async def shot() -> bytes:
            await asyncio.sleep(0.15)
            return frames[next(counter) % len(frames)]

        task = asyncio.create_task(video.run([shot, shot]))
        await asyncio.sleep(2.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await video.finish(time.monotonic())
        return video

    video = asyncio.run(main())
    assert video.stats.error is None
    assert video.stats.frames >= 5 and video.stats.slots >= 5
    assert video.path.stat().st_size > 0
    probe = shutil.which("ffprobe")
    if probe:
        out = subprocess.run(
            [
                probe,
                "-v",
                "error",
                "-show_entries",
                "stream=width,height",
                "-of",
                "json",
                str(video.path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        stream = json.loads(out.stdout)["streams"][0]
        assert stream["height"] == 960 and stream["width"] % 2 == 0
    summary = video.summary(run_start=video.stats.first_t or 0.0)
    assert summary["offsetS"] == 0.0 and summary["channels"] == 2


@pytest.mark.skipif(ffmpeg_path() is None, reason="ffmpeg not installed")
def test_stuck_screenshots_give_a_clear_error(tmp_path: Path) -> None:
    """The iPhone's screenshot service can stop answering: no hang, no ffmpeg error, no file."""

    async def main() -> tuple[VideoCapture, dict[str, Any]]:
        video = VideoCapture(tmp_path, str(ffmpeg_path()), shot_timeout_s=0.3)

        async def stuck() -> bytes:
            await asyncio.sleep(3600)
            return b""

        await asyncio.wait_for(video.run([stuck, stuck]), 3)  # both channels give up
        live = video.live()
        await video.finish(time.monotonic())
        return video, live

    video, live = asyncio.run(main())
    assert live == {"frames": 0, "lastFrameAgoS": None, "stalled": True}
    assert video.stats.error is not None
    assert "stopped returning screenshots" in video.stats.error
    assert "ffmpeg" not in video.stats.error and not video.path.exists()
    assert video.summary(0.0)["stalled"] is True


@pytest.mark.skipif(ffmpeg_path() is None, reason="ffmpeg not installed")
def test_one_stuck_channel_keeps_the_other(tmp_path: Path) -> None:
    frame = png(64, 128, (10, 200, 10))

    async def main() -> VideoCapture:
        video = VideoCapture(tmp_path, str(ffmpeg_path()), shot_timeout_s=0.3)

        async def ok() -> bytes:
            await asyncio.sleep(0.1)
            return frame

        async def stuck() -> bytes:
            await asyncio.sleep(3600)
            return b""

        task = asyncio.create_task(video.run([ok, stuck]))
        await asyncio.sleep(2.5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await video.finish(time.monotonic())
        return video

    video = asyncio.run(main())
    assert video.stats.stalled and video.stats.error is None
    assert video.stats.frames > 5 and video.path.stat().st_size > 0


# --------------------------------------------------------------------------- HAR


@pytest.mark.parametrize(
    ("name", "secret"),
    [
        ("Authorization", True),
        ("Cookie", True),
        ("X-Api-Key", True),
        ("access_token", True),
        ("sessionId", True),
        ("password", True),
        ("key", True),
        ("accessKey", True),
        ("sigh", True),
        ("af_sig", True),
        ("Content-Type", False),
        ("Accept-Language", False),
        ("page", False),
        ("Connection", False),
    ],
)
def test_secret_names(name: str, secret: bool) -> None:
    assert is_secret_name(name) is secret


def test_redact_url() -> None:
    assert redact_url("https://api.example.com/v1/x") == "https://api.example.com/v1/x"
    got = redact_url("https://api.example.com/v1/x?page=2&access_token=abc&key=k1")
    assert got == f"https://api.example.com/v1/x?page=2&access_token={REDACTED}&key={REDACTED}"


def har_entry() -> dict[str, Any]:
    return {
        "startedDateTime": "2026-12-11T09:00:05.000Z",
        "time": 120.5,
        "request": {
            "method": "POST",
            "url": "https://api.example.com/login?token=abc&lang=en",
            "headers": [
                {"name": "Authorization", "value": "Bearer secret"},
                {"name": "Content-Type", "value": "application/json"},
            ],
            "queryString": [{"name": "token", "value": "abc"}, {"name": "lang", "value": "en"}],
            "cookies": [{"name": "sid", "value": "s1"}],
            "postData": {"mimeType": "application/json", "text": '{"password":"hunter2"}'},
        },
        "response": {
            "status": 200,
            "headers": [{"name": "Set-Cookie", "value": "sid=s2"}],
            "cookies": [{"name": "sid", "value": "s2"}],
            "content": {"size": 512, "mimeType": "application/json", "text": '{"jwt":"x"}'},
            "redirectURL": "",
        },
    }


def test_sanitize_har_removes_credentials_and_bodies() -> None:
    har = sanitize_har({"log": {"entries": [har_entry()]}})
    text = json.dumps(har)
    for secret in ("Bearer secret", "hunter2", "abc", "s1", "s2", '"jwt'):
        assert secret not in text
    e = har["log"]["entries"][0]
    assert e["request"]["headers"][1]["value"] == "application/json"
    assert e["request"]["queryString"][1] == {"name": "lang", "value": "en"}
    assert e["response"]["content"]["size"] == 512
    assert e["response"]["content"]["mimeType"] == "application/json"
    assert e["time"] == 120.5 and e["response"]["status"] == 200
    assert "Sanitized" in har["log"]["comment"]


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b'{"ok":true,"token":"server-secret"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", "sid=server-cookie")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.mark.skipif(
    mitmdump_path() is None or lan_address() is None, reason="mitmdump or a LAN address missing"
)
def test_har_proxy_records_and_sanitizes(tmp_path: Path) -> None:
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    async def main() -> HarProxy:
        proxy = HarProxy(tmp_path, str(mitmdump_path()), port=_free_port())
        await proxy.start()

        def fetch() -> None:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler(
                    {"http": f"http://{proxy.stats.address}:{proxy.stats.port}"}
                )
            )
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/items?access_token=abc123&page=1",
                headers={"Authorization": "Bearer top-secret"},
            )
            with opener.open(req, timeout=10) as resp:
                assert resp.status == 200

        await asyncio.to_thread(fetch)
        await proxy.stop()
        return proxy

    try:
        proxy = asyncio.run(main())
    finally:
        server.shutdown()
    assert proxy.stats.error is None and proxy.stats.entries == 1
    assert not proxy.raw.exists() and not proxy.log_path.exists()
    # this machine's own connections (the start-up check and the request here) are not counted
    assert proxy.stats.log is not None and proxy.stats.log.connections == 0
    text = proxy.path.read_text()
    for secret in ("top-secret", "abc123", "server-secret", "server-cookie"):
        assert secret not in text
    entry = json.loads(text)["log"]["entries"][0]
    assert entry["request"]["url"].endswith(f"access_token={REDACTED}&page=1")
    assert entry["response"]["status"] == 200


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("", 0))
        return int(s.getsockname()[1])


# --------------------------------------------------------------------------- package


def fake_artifacts(tmp_path: Path, har_entries: list[dict[str, Any]]) -> Any:
    har_path = tmp_path / "network.har"
    har_path.write_text(json.dumps({"log": {"entries": har_entries}}))
    har = SimpleNamespace(path=har_path, stats=SimpleNamespace(entries=len(har_entries)))
    return SimpleNamespace(
        syslog_ok=True,
        crashlogs_ok=True,
        video_ok=True,
        video_offset_s=1.25,
        har=har,
        har_ok=bool(har_entries),
        summary=lambda: {"video": {"frames": 10}},
    )


def test_result_links_artifacts_and_har_metrics(tmp_path: Path) -> None:
    cap = make_capture()
    failed = har_entry()
    failed["response"]["status"] = 500
    failed["time"] = 300.0
    failed["startedDateTime"] = "2026-12-11T09:00:12.000Z"
    cap.artifacts = fake_artifacts(tmp_path, [har_entry(), failed])
    from ios_perf.session.steps import StepTimeline

    clock = iter([0.0, 10.0])
    cap.steps = StepTimeline(lambda: next(clock))
    cap.steps.mark("login")
    cap.steps.mark("home")
    result = build_result(cap, cap.timeseries(), "x")
    a, av = result.artifacts, result.availability
    assert (a.syslog, a.crashlogs, a.video, a.har) == (
        "syslog.txt",
        "crashlogs/",
        "video.mp4",
        "network.har",
    )
    assert a.videoOffsetS == 1.25
    assert av.syslog and av.crashlogs and av.video and av.har
    assert result.conditions.proxy is True
    net = result.report.network
    assert (net.requests, net.failed, net.avgResponseMs) == (2, 1, 210.25)
    assert [s.requests for s in result.steps] == [1, 1]  # 09:00:05 in login, 09:00:12 in home
    assert capture_summary(cap, cap.timeseries())["artifacts"] == {"video": {"frames": 10}}


def test_proxy_without_requests_is_not_measured(tmp_path: Path) -> None:
    cap = make_capture()
    cap.artifacts = fake_artifacts(tmp_path, [])
    result = build_result(cap, cap.timeseries(), "x")
    assert result.availability.har is False and result.artifacts.har is None
    assert result.report.network.requests is None
    assert result.conditions.proxy is True


PROXY_LOG = """\
[16:10:20.618] HTTP(S) proxy listening at 192.168.1.5:8080.
[16:10:23.400][192.168.1.20:49834] client connect
[16:10:23.543][192.168.1.20:49834] server connect example.com:80 (104.20.23.154:80)
[16:10:24.158][192.168.1.20:49836] client connect
[16:10:24.375][192.168.1.20:49836] Client TLS handshake failed. The client does not trust the \
proxy's certificate for api.example.com (tlsv1 alert unknown ca)
[16:10:24.376][192.168.1.20:49836] client disconnect
"""


def test_proxy_log_explains_missing_requests() -> None:
    log = parse_proxy_log(PROXY_LOG)
    assert (log.connections, log.clients, log.untrusted_hosts) == (
        2,
        ("192.168.1.20",),
        ("api.example.com",),
    )
    assert "trust the mitmproxy CA" in no_requests_hint(log, "192.168.1.5", 8080)
    assert parse_proxy_log(PROXY_LOG, "192.168.1.20").connections == 0
    empty = parse_proxy_log("[16:10:20.618] HTTP(S) proxy listening at 192.168.1.5:8080.\n")
    assert "saw no connections" in no_requests_hint(empty, "192.168.1.5", 8080)


def test_values_that_look_like_credentials_are_redacted() -> None:
    url = (
        "https://x.example.com/a/eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc/b"
        "?page=2&q=red%20shoes&id=12345&v=Ab3dE6gH9jK2mN5pQ8sT1&lang=en"
    )
    got = redact_url(url)
    assert "eyJ" not in got and "Ab3dE6gH9jK2mN5pQ8sT1" not in got
    assert "page=2" in got and "q=red+shoes" in got and "id=12345" in got and "lang=en" in got
    har = sanitize_har(
        {
            "log": {
                "entries": [
                    {
                        "request": {
                            "url": "https://x.example.com/",
                            "headers": [
                                {"name": "X-Client-Data", "value": "CJa2yQEIo7bJAQipncoBCKmdygE="},
                                {"name": "ETag", "value": "W/abc123def456ghi789jkl0"},
                                {"name": "Accept", "value": "application/json"},
                                {"name": "Referer", "value": "https://a.example.com/?code=x1&p=1"},
                            ],
                        },
                        "response": {"headers": [], "content": {}},
                    }
                ]
            }
        }
    )
    headers = har["log"]["entries"][0]["request"]["headers"]
    assert [h["value"] for h in headers] == [
        REDACTED,
        "W/abc123def456ghi789jkl0",
        "application/json",
        f"https://a.example.com/?code={REDACTED}&p=1",
    ]


def test_live_proxy_count_and_artifact_progress(tmp_path: Path) -> None:
    from ios_perf.session.artifacts import ArtifactCapture, ArtifactOptions

    proxy = HarProxy(tmp_path, "mitmdump")
    proxy.stats.address = "10.0.0.2"
    assert proxy.live().connections == 0  # no log yet
    proxy.log_path.write_text(
        "[12:00:00.000][10.0.0.2:5000] client connect\n"  # our own start-up check: skipped
        "[12:00:01.000][10.0.0.9:6100] client connect\n"
        "[12:00:01.100][10.0.0.9:6101] client connect\n"
    )
    seen = proxy.live()
    assert seen.connections == 2 and seen.clients == ("10.0.0.9",)

    cap = ArtifactCapture(ArtifactOptions(har=True), tmp_path, "App", "com.example.app")
    cap.har = proxy
    cap.start_mono = time.monotonic()
    live = cap.live()
    assert live["proxy"] == {
        "connections": 2,
        "requests": 0,
        "clients": ["10.0.0.9"],
        "untrustedHosts": [],
    }
    # with the addon's event file: requests counted, Apple's pinned hosts left out of the warning
    proxy.events_path.write_text(
        "connect 10.0.0.9\ntls-fail 10.0.0.9 gateway.icloud.com\n"
        "tls-fail 10.0.0.9 api.example.com\nflow 10.0.0.9 https cdn.example.com 200\n"
    )
    assert cap.live()["proxy"] == {
        "connections": 1,
        "requests": 1,
        "clients": ["10.0.0.9"],
        "untrustedHosts": ["api.example.com"],
    }
    assert "video" not in live


def _listener(host: str) -> Any:
    import socket

    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, 0))
    sock.listen(4)
    return sock


def test_port_in_use_sees_a_listener_on_all_addresses() -> None:
    # The case seen on Linux: a Docker container publishing the port on 0.0.0.0.
    with _listener("0.0.0.0") as sock:
        port = sock.getsockname()[1]
        assert port_in_use("127.0.0.1", port)
    assert not port_in_use("127.0.0.1", _free_port())


def test_har_proxy_refuses_a_busy_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(har_proxy, "lan_address", lambda: "127.0.0.1")
    with _listener("0.0.0.0") as sock:
        # A missing mitmdump would fail differently: the port is checked before it is started.
        proxy = HarProxy(tmp_path, str(tmp_path / "no-mitmdump"), port=sock.getsockname()[1])
        with pytest.raises(PortInUse, match="already in use by another program"):
            asyncio.run(proxy.start())


def test_har_proxy_is_not_fooled_by_another_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another program answers on the port while our mitmdump has exited.
    monkeypatch.setattr(har_proxy, "lan_address", lambda: "127.0.0.1")
    monkeypatch.setattr(har_proxy, "port_in_use", lambda host, port: False)
    fake = tmp_path / "mitmdump"
    fake.write_text("#!/bin/sh\necho 'address already in use' >&2\nexit 1\n")
    fake.chmod(0o755)
    with _listener("127.0.0.1") as sock:
        proxy = HarProxy(tmp_path, str(fake), port=sock.getsockname()[1])
        with pytest.raises(OSError, match=r"mitmdump exited \(1\): address already in use"):
            asyncio.run(proxy.start())


def test_ca_fingerprint_is_the_certificate_files_sha256(tmp_path: Path) -> None:
    import hashlib

    pem = tmp_path / "mitmproxy-ca-cert.pem"
    pem.write_bytes(b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")
    assert har_proxy.ca_fingerprint(pem) == hashlib.sha256(pem.read_bytes()).hexdigest()
    assert har_proxy.ca_fingerprint(tmp_path / "missing.pem") is None
