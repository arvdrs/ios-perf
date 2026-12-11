"""Step marks, journeys, the local control channel and the run session (no device)."""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from helpers import capture as make_capture
from ios_perf.analysis.binning import Record
from ios_perf.session import control
from ios_perf.session.controller import RunOptions, RunSession
from ios_perf.session.package import build_result, capture_summary
from ios_perf.session.steps import (
    Journey,
    JourneyCursor,
    StepError,
    StepTimeline,
    load_journey,
    validate_step_name,
)

# --------------------------------------------------------------------------- names / timeline


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("login", "login"),
        ("  fund   details ", "fund details"),
        ("step 2: pay/confirm", "step 2: pay/confirm"),
    ],
)
def test_valid_step_names(raw: str, clean: str) -> None:
    assert validate_step_name(raw) == clean


@pytest.mark.parametrize("raw", ["", "   ", "x" * 65, "<script>", "-dash-first", 'quote"'])
def test_invalid_step_names(raw: str) -> None:
    with pytest.raises(StepError):
        validate_step_name(raw)


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_timeline_column_and_steps() -> None:
    clock = Clock()
    tl = StepTimeline(clock)
    assert tl.current is None
    clock.t = 2.4
    tl.mark("login")
    clock.t = 5.0
    tl.mark("dashboard")
    assert tl.current == "dashboard"
    # second i belongs to the last step started at or before i
    assert tl.column(7) == [None, None, None, "login", "login", "dashboard", "dashboard"]
    steps = tl.to_steps(run_end_s=9.0)
    assert [(s.name, s.startS, s.endS, s.durationMs) for s in steps] == [
        ("login", 2.4, 5.0, 2600),
        ("dashboard", 5.0, 9.0, 4000),
    ]
    assert tl.to_steps(None)[-1].endS is None


def test_timeline_clamps_negative_time() -> None:
    clock = Clock()
    clock.t = -1.0
    assert StepTimeline(clock).mark("a").t == 0.0


# --------------------------------------------------------------------------- journeys


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "j.yaml"
    p.write_text(text)
    return p


def test_load_journey(tmp_path: Path) -> None:
    j = load_journey(write(tmp_path, "app: com.example.app\nsteps: [login, ' dashboard ']\n"))
    assert j == Journey(steps=["login", "dashboard"], app="com.example.app")
    example = Path(__file__).parents[2] / "journeys" / "example_chrome.yaml"
    assert load_journey(example).app == "com.google.chrome.ios"


@pytest.mark.parametrize(
    "text",
    [
        "steps: []\n",
        "- a\n- b\n",
        "steps: [a, a]\n",
        "steps: [a]\nextra: 1\n",
        "steps: ['<x>']\n",
        ":\n  -",
    ],
)
def test_bad_journeys(tmp_path: Path, text: str) -> None:
    with pytest.raises(StepError):
        load_journey(write(tmp_path, text))


def test_missing_journey_file(tmp_path: Path) -> None:
    with pytest.raises(StepError):
        load_journey(tmp_path / "nope.yaml")


def test_journey_cursor() -> None:
    cur = JourneyCursor(Journey(steps=["a", "b", "c"]))
    assert cur.next_step == "a" and "1/3" in cur.prompt()
    assert cur.advance("b")  # marking ahead skips past it
    assert cur.next_step == "c"
    assert not cur.advance("zzz")
    assert cur.advance("a")  # going back does not rewind
    assert cur.next_step == "c"
    cur.advance("c")
    assert cur.done and "stop" in cur.prompt()


# --------------------------------------------------------------------------- control channel


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "runs"
    monkeypatch.setenv(control.STATE_DIR_ENV, str(folder))
    return folder


def run_state(port: int = 1, pid: int | None = None, udid: str = "UDID-1") -> control.RunState:
    return control.RunState(
        pid=os.getpid() if pid is None else pid,
        port=port,
        token="secret-token",
        udid=udid,
        bundle_id="com.example.app",
        name="run",
        results_dir="results/x",
        started="2026-12-11T09:00:00+00:00",
    )


def test_state_file_is_private_and_selectable(state_dir: Path) -> None:
    state = run_state()
    path = control.write_state(state)
    assert path.stat().st_mode & 0o777 == 0o600
    assert control.select_run() == state
    assert control.select_run("udid1") == state  # dashes and case ignored
    with pytest.raises(control.ControlError):
        control.select_run("other")
    control.remove_state(state)
    with pytest.raises(control.ControlError, match="no ios-perf run"):
        control.select_run()


def test_stale_and_multiple_runs(state_dir: Path) -> None:
    dead = run_state(pid=2**22 + 12345)  # no such process
    control.write_state(dead)
    (state_dir / "junk.json").write_text("{not json")
    assert control.active_runs() == []
    assert not dead.path().exists()  # stale file cleaned up
    control.write_state(run_state(udid="A"))
    other = replace(run_state(udid="B"), pid=os.getppid())
    control.write_state(other)
    with pytest.raises(control.ControlError, match="several runs"):
        control.select_run()
    assert control.select_run("B").udid == "B"


async def serve_and_call(
    calls: list[tuple[str, str, dict[str, object] | None, str]],
) -> list[object]:
    """Start a server, then make blocking client calls in a thread."""
    seen: list[tuple[str, dict[str, object]]] = []

    async def handler(route: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
        seen.append((route, body))
        if route == "POST /step":
            return 200, {"step": body.get("name"), "clock": "0:01"}
        return 200, {"ok": True}

    server = control.ControlServer("secret-token", handler)
    port = await server.start()
    results: list[object] = []
    for method, path, body, token in calls:
        state = replace(run_state(port=port), token=token)
        try:
            results.append(await asyncio.to_thread(control.request, state, method, path, body))
        except control.ControlError as exc:
            results.append(exc)
    await server.close()
    results.append(seen)
    return results


def test_control_server_round_trip() -> None:
    results = asyncio.run(
        serve_and_call(
            [
                ("POST", "/step", {"name": "login"}, "secret-token"),
                ("GET", "/status", None, "secret-token"),
                ("POST", "/stop", None, "wrong-token"),
            ]
        )
    )
    assert results[0] == {"step": "login", "clock": "0:01"}
    assert results[1] == {"ok": True}
    assert isinstance(results[2], control.ControlError)
    assert "token" in str(results[2])
    assert results[3] == [("POST /step", {"name": "login"}), ("GET /status", {})]


def test_control_server_rejects_bad_requests() -> None:
    async def main() -> list[bytes]:
        async def handler(route: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
            return 200, {}

        server = control.ControlServer("t", handler)
        port = await server.start()
        out = []
        for raw in (
            b"POST /step HTTP/1.1\r\nX-Ios-Perf-Token: t\r\nContent-Length: 5\r\n\r\n[1,2]",
            b"POST /step HTTP/1.1\r\nX-Ios-Perf-Token: t\r\nContent-Length: 99999\r\n\r\n",
            b"GET /status HTTP/1.1\r\n\r\n",
        ):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(raw)
            await writer.drain()
            out.append(await reader.read())
            writer.close()
        await server.close()
        return out

    replies = asyncio.run(main())
    assert replies[0].startswith(b"HTTP/1.1 400")
    assert replies[1].startswith(b"HTTP/1.1 400")
    assert replies[2].startswith(b"HTTP/1.1 401")


def test_unreachable_run() -> None:
    with pytest.raises(control.ControlError, match="cannot reach"):
        control.request(run_state(port=1), "GET", "/status")


# --------------------------------------------------------------------------- run session


def session_with_capture(journey: Journey | None = None) -> tuple[RunSession, Clock]:
    clock = Clock()
    session = RunSession(RunOptions(bundle_id="com.example.app", name="t", journey=journey))
    cap = make_capture()
    cap.steps = StepTimeline(clock)
    session.capture = cap
    session.out_dir = Path("results/x")
    return session, clock


def test_session_handles_control_requests() -> None:
    session, clock = session_with_capture()
    clock.t = 3.2
    status, reply = asyncio.run(session.handle("POST /step", {"name": "login"}))
    assert status == 200 and reply["step"] == "login" and reply["clock"] == "0:03"
    status, reply = asyncio.run(session.handle("POST /step", {"name": "<bad>"}))
    assert status == 400
    status, reply = asyncio.run(session.handle("POST /step", {}))
    assert status == 400
    status, reply = asyncio.run(session.handle("GET /status", {}))
    assert reply["step"] == "login" and reply["steps"] == 1
    status, reply = asyncio.run(session.handle("POST /stop", {}))
    assert status == 200 and session.stop.is_set() and session.stopping
    status, reply = asyncio.run(session.handle("POST /step", {"name": "late"}))
    assert status == 409
    assert asyncio.run(session.handle("DELETE /x", {}))[0] == 404


def test_terminal_lines_follow_the_journey() -> None:
    session, clock = session_with_capture(Journey(steps=["login", "pay"]))
    session.terminal = True
    session.on_line("\n")
    clock.t = 4.0
    session.on_line("custom step\n")
    clock.t = 6.0
    session.on_line("\n")  # a custom step does not move the cursor: Enter starts "pay"
    assert [m.name for m in session.capture.steps.marks] == ["login", "custom step", "pay"]  # type: ignore[union-attr]
    assert not session.stopping
    session.on_line("\n")  # journey done: Enter stops
    assert session.stopping and session.stop.is_set()


def test_terminal_without_journey_needs_a_name() -> None:
    session, _ = session_with_capture()
    session.on_line("\n")
    assert session.capture is not None and session.capture.steps.marks == []
    session.on_line("<bad>\n")  # logged, not raised
    assert session.capture.steps.marks == []


# --------------------------------------------------------------------------- package


def test_steps_in_timeseries_and_result() -> None:
    cap = make_capture()
    clock = Clock()
    cap.steps = StepTimeline(clock)
    cap.journey_steps = ["login", "dashboard", "logout"]
    clock.t = 0.0
    cap.steps.mark("login")
    clock.t = 10.0
    cap.steps.mark("dashboard")
    cap.records.append(Record(19.5, {"cpu_pct": 50.0}))
    df = cap.timeseries()
    assert df["step"].tolist() == ["login"] * 10 + ["dashboard"] * 10
    result = build_result(cap, df, "x")
    assert [s.name for s in result.steps] == ["login", "dashboard"]
    login, dash = result.steps
    assert login.endS == 10.0 and login.durationMs == 10000
    assert dash.endS == 20.0 and dash.durationMs == 10000
    assert login.cpuP90 == 10.0 and dash.cpuP90 is not None and dash.cpuP90 > 10.0
    assert login.memPeakMb == 209.0
    assert login.netRxKb == 50.0
    summary = capture_summary(cap, df)
    assert summary["journeyMissing"] == ["logout"]
    assert summary["steps"] == [
        {"name": "login", "startS": 0.0},
        {"name": "dashboard", "startS": 10.0},
    ]
    json.dumps(summary, default=str)


def test_prompt_without_terminal(caplog: pytest.LogCaptureFixture) -> None:
    session, _ = session_with_capture(Journey(steps=["login", "pay"]))
    with caplog.at_level("INFO"):
        session.mark("login")
    assert "next journey step: 'pay'" in caplog.text
    assert "Press Enter" not in caplog.text


def test_terminal_reader_marks_steps_from_a_stream() -> None:
    session, _ = session_with_capture(Journey(steps=["login", "pay"]))
    read_fd, write_fd = os.pipe()

    async def main() -> None:
        with os.fdopen(read_fd, "r") as stream:
            session.options.stdin = stream
            assert session._attach_stdin(asyncio.get_running_loop())
            os.write(write_fd, b"\nsearch\n")
            os.close(write_fd)  # EOF: the reader detaches, the run keeps going
            for _ in range(50):
                await asyncio.sleep(0.01)
            asyncio.get_running_loop().remove_reader(stream.fileno())

    asyncio.run(main())
    assert session.capture is not None
    assert [m.name for m in session.capture.steps.marks] == ["login", "search"]
    assert not session.stopping
