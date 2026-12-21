"""Local web UI: run events, the child-process runner, run listing and the HTTP server's gate."""

from __future__ import annotations

import io
import json
import sys
import textwrap
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import pytest

from ios_perf import events
from ios_perf.session import control
from ios_perf.ui import runner as runner_mod
from ios_perf.ui.icons import IconStore, valid_bundle_id
from ios_perf.ui.models import model_name
from ios_perf.ui.runner import Runner, RunnerError, Session, StartRequest, apply_event, run_command
from ios_perf.ui.runs import list_runs, resolve_run, run_summary
from ios_perf.ui.server import COOKIE, UiApp, UiOptions, _inside, load_token, make_server

TOKEN = "t" * 32


# --------------------------------------------------------------------------- events


def test_events_are_json_lines_only_when_enabled() -> None:
    buf = io.StringIO()
    events.emit("phase", phase="x")  # disabled: nothing, no error
    events.enable(buf)
    try:
        events.emit("phase", phase="recording")
        events.emit("launch", kind="cold", index=1, count=5, ms=412.3, error=None)
    finally:
        events.disable()
    lines = [json.loads(x) for x in buf.getvalue().splitlines()]
    assert lines == [
        {"event": "phase", "phase": "recording"},
        {"event": "launch", "kind": "cold", "index": 1, "count": 5, "ms": 412.3, "error": None},
    ]


# --------------------------------------------------------------------------- runner


def _req(**kw: Any) -> StartRequest:
    base: dict[str, Any] = {"udid": "U1", "bundle_id": "com.example.app", "name": "build 7"}
    base.update(kw)
    return StartRequest(**base)


def test_run_command_maps_options() -> None:
    cmd = run_command(_req(launches=0, har=True, video=False, duration_s=90), Path("j.yaml"))
    assert cmd[:5] == [sys.executable, "-m", "ios_perf", "run", "--events"]
    joined = " ".join(cmd)
    for part in (
        "--udid U1",
        "--app com.example.app",
        "--name build 7",
        "--launches 0",
        "--journey j.yaml",
        "--duration 90",
        "--har",
        "--no-video",
        "--syslog",
        "--crashlogs",
        "--har-port 8080",
    ):
        assert part in joined
    assert "--har-port 8888" in " ".join(run_command(_req(har=True, har_port=8888), None))
    assert "--har-port" not in run_command(_req(har=False, har_port=8888), None)


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"udid": ""}, "iPhone"),
        ({"bundle_id": ""}, "app"),
        ({"name": "  "}, "name"),
        ({"launches": 21}, "launches"),
        ({"duration_s": 0.5}, "second"),
        ({"har_port": 80}, "proxy port"),
        ({"journey_steps": ["ok", "bad|name"]}, "invalid step name"),
    ],
)
def test_start_request_validation(kw: dict[str, Any], message: str) -> None:
    with pytest.raises(RunnerError, match=message):
        _req(**kw).validate()


def test_apply_event_follows_a_run() -> None:
    s = Session(request=_req(), journey=["login", "home"])
    apply_event(s, {"event": "phase", "phase": "preparing"})
    apply_event(
        s,
        {"event": "device", "model": "iPhone14,8", "app": "Example", "iosVersion": "27.2.1"},
    )
    assert s.device["modelName"] == "iPhone 14 Plus"
    apply_event(s, {"event": "phase", "phase": "launch_timing", "count": 2})
    apply_event(s, {"event": "launch", "kind": "cold", "index": 1, "count": 2, "ms": 300.0})
    assert s.launch_count == 2 and len(s.launches) == 1 and s.active
    apply_event(s, {"event": "recording", "resultsDir": "/r/run_1", "video": True})
    apply_event(s, {"event": "phase", "phase": "recording"})
    apply_event(s, {"event": "proxy", "address": "10.0.0.2", "port": 8080, "name": "mac.local"})
    apply_event(
        s,
        {"event": "capture", "t": 6.0, "video": {"frames": 0, "stalled": True}, "proxy": {}},
    )
    assert s.snapshot()["capture"]["video"]["stalled"] is True
    assert s.snapshot()["proxy"]["name"] == "mac.local"
    apply_event(s, {"event": "step", "name": "login", "t": 3.2})
    assert s.next_step() == "home"
    assert s.snapshot()["resultsFolder"] == "run_1" and s.video
    apply_event(s, {"event": "phase", "phase": "packaging", "resultsDir": "/r/run_1"})
    apply_event(s, {"event": "done", "resultsDir": "/r/run_1"})
    apply_event(s, {"event": "phase", "phase": "done"})
    assert s.phase == "done" and not s.active and s.ended_mono is not None


def test_check_events_update_one_row_each_and_flag_a_failure() -> None:
    s = Session(request=_req())
    apply_event(s, {"event": "phase", "phase": "checking"})
    assert s.active
    for status in ("pending", "running", "fail"):
        apply_event(
            s,
            {"event": "check", "key": "har", "label": "API calls (proxy)", "status": status,
             "detail": "no traffic", "fix": "set the proxy"},
        )  # fmt: skip
    apply_event(s, {"event": "check", "key": "power", "label": "Power", "status": "note"})
    snap = s.snapshot()
    assert [c["key"] for c in snap["checks"]] == ["har", "power"]
    assert snap["checks"][0]["status"] == "fail" and snap["checksFailed"] is True


def test_stop_from_ui_is_not_undone_by_a_late_phase_event() -> None:
    s = Session(request=_req(), phase="stopping")
    apply_event(s, {"event": "phase", "phase": "recording"})
    assert s.phase == "stopping"
    apply_event(s, {"event": "phase", "phase": "packaging"})
    assert s.phase == "packaging"


def test_snapshot_log_resumes_and_restarts() -> None:
    s = Session(request=_req())
    for i in range(5):
        s.log.append(f"line {i}")
        s.log_seq += 1
    assert s.snapshot(0)["log"] == [f"line {i}" for i in range(5)]
    assert s.snapshot(3)["log"] == ["line 3", "line 4"]
    assert s.snapshot(5)["log"] == []
    assert s.snapshot(99)["log"] == [f"line {i}" for i in range(5)]  # an earlier test's position


FAKE_RUN = textwrap.dedent("""
    import json, signal, sys, time
    def ev(**kw):
        print(json.dumps(kw), flush=True)
    stop = []
    signal.signal(signal.SIGINT, lambda *a: stop.append(1))
    ev(event="phase", phase="preparing")
    ev(event="device", model="iPhone15,4", app="Fake", iosVersion="27.0")
    print("a log line", file=sys.stderr, flush=True)
    ev(event="recording", resultsDir="/tmp/fake_run", video=False)
    ev(event="phase", phase="recording")
    while not stop:
        time.sleep(0.02)
    ev(event="phase", phase="packaging", resultsDir="/tmp/fake_run")
    ev(event="done", resultsDir="/tmp/fake_run")
    ev(event="phase", phase="done")
    """)


def _wait_for(pred: Any, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


def test_runner_follows_a_child_and_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "fake_run.py"
    script.write_text(FAKE_RUN)
    monkeypatch.setattr(runner_mod, "run_command", lambda req, j: [sys.executable, str(script)])
    r = Runner(tmp_path)
    r.start(_req(launches=0, video=False))
    with pytest.raises(RunnerError, match="already running"):
        r.start(_req())
    _wait_for(lambda: r.session is not None and r.session.phase == "recording")
    _wait_for(lambda: r.session is not None and "a log line" in r.session.log)
    r.stop()
    _wait_for(lambda: r.session is not None and r.session.exit_code is not None)
    snap = r.snapshot()
    assert snap is not None
    assert snap["phase"] == "done" and snap["resultsFolder"] == "fake_run"
    assert snap["device"]["modelName"] == "iPhone 15" and snap["error"] is None


def test_runner_reports_a_failed_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "fail.py"
    script.write_text(
        'import json; print(json.dumps({"event": "error", "message": "no iPhone connected"}))\n'
        "raise SystemExit(1)\n"
    )
    monkeypatch.setattr(runner_mod, "run_command", lambda req, j: [sys.executable, str(script)])
    r = Runner(tmp_path)
    r.start(_req())
    _wait_for(lambda: r.session is not None and r.session.exit_code is not None)
    assert r.session is not None
    assert r.session.phase == "failed" and r.session.error == "no iPhone connected"
    with pytest.raises(RunnerError, match="no test is running"):
        r.stop()


def test_cancel_before_recording_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "slow_start.py"
    script.write_text(
        "import json, signal, sys, time\n"
        'print(json.dumps({"event": "phase", "phase": "launch_timing"}), flush=True)\n'
        "hits = []\n"
        "def on_int(*a):\n"
        "    hits.append(1)\n"
        "    if len(hits) == 2:\n"
        '        print(json.dumps({"event": "error", "message": "forced stop"}), flush=True)\n'
        "        sys.exit(130)\n"
        "signal.signal(signal.SIGINT, on_int)\n"
        "while True:\n"
        "    time.sleep(0.02)\n"
    )
    monkeypatch.setattr(runner_mod, "run_command", lambda req, j: [sys.executable, str(script)])
    r = Runner(tmp_path)
    r.start(_req())
    _wait_for(lambda: r.session is not None and r.session.phase == "launch_timing")
    r.stop()
    _wait_for(lambda: r.session is not None and r.session.exit_code is not None)
    assert r.session is not None and r.session.phase == "failed"
    assert r.session.error is not None and r.session.error.startswith("cancelled before recording")


def test_model_names() -> None:
    assert model_name("iPhone14,8") == "iPhone 14 Plus"
    assert model_name("iPhone99,1") == "iPhone99,1"
    assert model_name(None) is None


# --------------------------------------------------------------------------- runs


def _package(root: Path, folder: str, start: str, bundle: str = "com.example.app") -> Path:
    d = root / folder
    d.mkdir(parents=True)
    result = {
        "name": folder,
        "startTime": start,
        "durationS": 61.5,
        "tool": {"backend": "macos"},
        "device": {"name": "iPhone", "model": "iPhone14,8", "osVersion": "27.2.1"},
        "package": {"bundleId": bundle, "name": "Example", "version": "1.0", "build": "7"},
        "audits": {"passed": ["a", "b"], "warned": [], "failed": ["Avg CPU"], "notMeasured": ["x"]},
        "report": {"CPU": {"avg": 12.5}, "Memory": {"footprintMb": {"avg": 140.0}}},
        "artifacts": {"html": "report.html"},
    }
    (d / "result.json").write_text(json.dumps(result))
    (d / "report.html").write_text("<html>ok</html>")
    return d


def test_run_summary_explains_missing_artifacts(tmp_path: Path) -> None:
    d = _package(tmp_path, "run", "2026-12-16T11:49:00+00:00")
    assert run_summary(d)["problems"] == []  # type: ignore[index]
    capture = {
        "artifacts": {
            "video": {"frames": 0, "error": "the iPhone stopped returning screenshots"},
            "har": {"entries": 0, "error": "the proxy saw no connections"},
            "syslog": {"linesKept": 10, "error": None},
        }
    }
    (d / "capture.json").write_text(json.dumps(capture))
    problems = run_summary(d)["problems"]  # type: ignore[index]
    assert [(p["artifact"], p["name"]) for p in problems] == [
        ("video", "Screen video"),
        ("har", "API calls (HAR)"),
    ]
    assert problems[1]["reason"] == "the proxy saw no connections"


def test_list_runs_newest_first_and_summary(tmp_path: Path) -> None:
    _package(tmp_path, "old", "2026-12-14T10:00:00+00:00")
    _package(tmp_path, "new", "2026-12-15T10:00:00+00:00")
    (tmp_path / "not_a_run").mkdir()
    runs = list_runs(tmp_path)
    assert [r["folder"] for r in runs] == ["new", "old"]
    s = runs[0]
    assert s["audits"] == {"passed": 2, "warned": 0, "failed": 1, "notMeasured": 1}
    assert s["headline"]["cpuAvg"] == 12.5 and s["headline"]["fpsActive"] is None
    assert s["report"] == "report.html"
    assert run_summary(tmp_path / "not_a_run") is None
    assert list_runs(tmp_path / "missing") == []


@pytest.mark.parametrize("bad", ["", ".", "..", "../x", "a/b", "nope"])
def test_resolve_run_refuses_paths(tmp_path: Path, bad: str) -> None:
    _package(tmp_path, "ok", "2026-12-15T10:00:00+00:00")
    assert resolve_run(tmp_path, "ok") == tmp_path / "ok"
    with pytest.raises(ValueError):
        resolve_run(tmp_path, bad)


def test_inside_keeps_paths_in_their_folder(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    assert _inside(tmp_path, "a/report.html") == (tmp_path / "a" / "report.html").resolve()
    for bad in ("../etc/passwd", "/etc/passwd", "a/../../x", ""):
        assert _inside(tmp_path, bad) is None


def test_token_is_kept_between_starts(tmp_path: Path) -> None:
    path = tmp_path / "ui_token"
    first = load_token(path)
    assert len(first) >= 24 and load_token(path) == first
    assert oct(path.stat().st_mode & 0o777) == "0o600"


# --------------------------------------------------------------------------- HTTP server


@pytest.fixture
def server(tmp_path: Path) -> Any:
    results = tmp_path / "results"
    _package(results, "run_a", "2026-12-14T10:00:00+00:00")
    _package(results, "run_b", "2026-12-15T10:00:00+00:00")
    app = UiApp(
        UiOptions(port=0, open_browser=False, results_dir=results, journeys_dir=tmp_path),
        token=TOKEN,
    )
    app.icons = IconStore(tmp_path / "icons")
    (tmp_path / "icons").mkdir()
    (tmp_path / "icons" / "com.example.app.png").write_bytes(PNG)
    srv = make_server(app)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join()


def _http(
    srv: Any,
    method: str,
    path: str,
    *,
    cookie: bool = True,
    host: str | None = None,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    port = srv.server_port
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = {"Host": host or f"127.0.0.1:{port}"}
    if cookie:
        hdrs["Cookie"] = f"{COOKIE}={TOKEN}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    conn.request(method, path, body=data, headers=hdrs)
    resp = conn.getresponse()
    out = resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    conn.close()
    return out


def test_server_requires_the_startup_link(server: Any) -> None:
    status, _, body = _http(server, "GET", "/", cookie=False)
    assert status == 401 and b"start-up link" in body
    status, _, _ = _http(server, "GET", "/api/state", cookie=False)
    assert status == 401
    status, _, _ = _http(server, "GET", "/?token=wrong", cookie=False)
    assert status == 401
    status, headers, _ = _http(server, "GET", f"/?token={TOKEN}", cookie=False)
    assert status == 303 and headers["location"] == "/"
    assert f"{COOKIE}={TOKEN}" in headers["set-cookie"]
    assert "HttpOnly" in headers["set-cookie"] and "SameSite=Strict" in headers["set-cookie"]


def test_server_refuses_other_hosts_and_form_posts(server: Any) -> None:
    status, _, _ = _http(server, "GET", "/api/state", host="evil.example:80")
    assert status == 403
    status, _, body = _http(
        server,
        "POST",
        "/api/session/stop",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert status == 400 and b"JSON" in body


def test_server_pages_and_api(server: Any) -> None:
    status, headers, body = _http(server, "GET", "/")
    assert status == 200 and b"ios-perf" in body and headers["cache-control"] == "no-store"
    status, headers, _ = _http(server, "GET", "/static/app.js")
    assert status == 200 and headers["content-type"].startswith("text/javascript")
    status, _, body = _http(server, "GET", "/api/state")
    state = json.loads(body)
    assert status == 200 and state["session"] is None and state["version"]
    assert state["proxyHint"]["port"] == 8080 and "address" in state["proxyHint"]
    status, _, body = _http(server, "GET", "/api/runs")
    assert [r["folder"] for r in json.loads(body)["runs"]] == ["run_b", "run_a"]
    status, _, body = _http(server, "POST", "/api/session/stop", body={})
    assert status == 409 and b"no test is running" in body
    status, _, body = _http(server, "POST", "/api/session/start", body={"udid": "U"})
    assert status == 409 and b"choose an app" in body
    status, _, body = _http(server, "GET", "/api/session/frame")
    assert status == 204
    status, _, _ = _http(server, "GET", "/api/journeys")
    assert status == 200


def test_server_serves_result_files_with_ranges(server: Any) -> None:
    status, _, body = _http(server, "GET", "/results/run_a/report.html")
    assert status == 200 and body == b"<html>ok</html>"
    status, _, body = _http(server, "GET", "/results/run_a/")
    assert status == 200 and body == b"<html>ok</html>"
    status, headers, body = _http(
        server, "GET", "/results/run_a/report.html", headers={"Range": "bytes=1-4"}
    )
    assert status == 206 and body == b"html" and headers["content-range"] == "bytes 1-4/15"
    for bad in ("/results/../result.json", "/results/%2e%2e/x", "/results/run_a/../../etc"):
        status, _, _ = _http(server, "GET", bad)
        assert status == 404


def test_server_compare_rejects_bad_names(server: Any) -> None:
    status, _, body = _http(server, "POST", "/api/compare", body={"baseline": "..", "run": "run_a"})
    assert status == 400
    status, _, body = _http(
        server, "POST", "/api/compare", body={"baseline": "run_a", "run": "run_a"}
    )
    assert status == 400 and b"different" in body


# --------------------------------------------------------------------------- control: frames


def test_control_server_serves_png_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.setenv(control.STATE_DIR_ENV, str(tmp_path))
    frame: list[bytes | None] = [None]

    async def handler(route: str, body: dict[str, Any]) -> tuple[int, control.Reply]:
        if route == "GET /frame":
            return (200, frame[0]) if frame[0] else (204, {})
        return 404, {"error": "x"}

    async def scenario() -> tuple[bytes | None, bytes | None]:
        srv = control.ControlServer("tok", handler)
        port = await srv.start()
        state = control.RunState(1, port, "tok", "U", "b", "n", "/r", "s")
        first = await asyncio.to_thread(control.request_frame, state)
        frame[0] = b"\x89PNG fake"
        second = await asyncio.to_thread(control.request_frame, state)
        await srv.close()
        return first, second

    first, second = asyncio.run(scenario())
    assert first is None and second == b"\x89PNG fake"


def test_control_frame_needs_the_token(tmp_path: Path) -> None:
    import asyncio

    async def handler(route: str, body: dict[str, Any]) -> tuple[int, control.Reply]:
        return 200, b"png"

    async def scenario() -> int:
        srv = control.ControlServer("right", handler)
        port = await srv.start()
        state = control.RunState(1, port, "wrong", "U", "b", "n", "/r", "s")
        try:
            await asyncio.to_thread(control.request_frame, state)
        except control.ControlError as exc:
            await srv.close()
            return 401 if "401" in str(exc) else 0
        await srv.close()
        return 200

    assert asyncio.run(scenario()) == 401


# --------------------------------------------------------------------------- app icons

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


def test_icon_store_fetches_once_per_phone_and_remembers_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_fetch(udid: str, bundle_ids: list[str]) -> dict[str, bytes]:
        calls.append(list(bundle_ids))
        return {b: PNG for b in bundle_ids if b != "com.example.noicon"}

    monkeypatch.setattr("ios_perf.ui.devices.fetch_icons", fake_fetch)
    store = IconStore(tmp_path / "icons")
    store.prefetch("U", ["com.example.a", "com.example.noicon", "../evil"])
    assert store.get("com.example.a", "U") == PNG
    assert calls == [["com.example.a", "com.example.noicon"]]  # the bad ID never reached the phone
    assert store.get("com.example.noicon", "U") is None
    store.prefetch("U", ["com.example.a", "com.example.noicon"])  # cached / known missing
    assert len(calls) == 1
    assert store.get("com.example.b", "U") == PNG  # not prefetched: fetched on request
    assert calls[-1] == ["com.example.b"]


def test_icon_store_survives_a_failing_phone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(udid: str, bundle_ids: list[str]) -> dict[str, bytes]:
        raise RuntimeError("unplugged")

    monkeypatch.setattr("ios_perf.ui.devices.fetch_icons", broken)
    store = IconStore(tmp_path / "icons")
    assert store.get("com.example.a", "U") is None
    assert store.get("com.example.a") is None  # no phone: the disk cache only


@pytest.mark.parametrize("bad", ["../x", "a/b", "", ".hidden", "a..b", "x" * 300])
def test_icon_store_refuses_bad_bundle_ids(bad: str) -> None:
    assert not valid_bundle_id(bad)
    with pytest.raises(ValueError):
        IconStore(Path("/nonexistent")).path(bad)


def test_server_serves_cached_icons(server: Any) -> None:
    status, headers, body = _http(server, "GET", "/api/icon?bundle=com.example.app")
    assert status == 200 and body == PNG and headers["content-type"] == "image/png"
    assert headers["cache-control"] == "private, max-age=3600"
    status, headers, _ = _http(server, "GET", "/api/icon?bundle=com.example.other")
    assert status == 404 and headers["cache-control"] == "no-store"
    status, _, _ = _http(server, "GET", "/api/icon?bundle=../../etc/passwd")
    assert status == 400
    status, _, _ = _http(server, "GET", "/api/icon?bundle=com.example.app", cookie=False)
    assert status == 401
