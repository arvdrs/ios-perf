"""Local control channel so `ios-perf step` / `ios-perf stop` work from another terminal.

The run process serves a tiny HTTP/1.1 API on 127.0.0.1 (random port) and writes a state file
(``~/.ios-perf/runs/<pid>.json``, mode 0600) with the port and a random token. Clients read the
state file and send the token in ``X-Ios-Perf-Token``; requests without it are refused, so other
local users cannot mark steps or stop a run. The state file is removed when the result package is
written, which is how `ios-perf stop` knows the run has finished.

Endpoints: ``GET /status``, ``POST /step`` (``{"name": ...}``), ``POST /stop``, and
``GET /frame`` (the newest screenshot as PNG, for the UI's live view; 204 when there is none).
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import secrets
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

STATE_DIR_ENV = "IOS_PERF_STATE_DIR"
TOKEN_HEADER = "X-Ios-Perf-Token"
MAX_HEADER_BYTES = 8192
MAX_BODY_BYTES = 4096
CLIENT_TIMEOUT_S = 5.0
READ_TIMEOUT_S = 5.0

#: A handler answers JSON (a dict) or a PNG image (bytes).
Reply = dict[str, Any] | bytes
Handler = Callable[[str, dict[str, Any]], Awaitable[tuple[int, Reply]]]


class ControlError(RuntimeError):
    pass


def state_dir() -> Path:
    env = os.environ.get(STATE_DIR_ENV)
    return Path(env) if env else Path.home() / ".ios-perf" / "runs"


@dataclass(frozen=True)
class RunState:
    pid: int
    port: int
    token: str
    udid: str
    bundle_id: str
    name: str
    results_dir: str
    started: str

    def path(self) -> Path:
        return state_dir() / f"{self.pid}.json"


def write_state(state: RunState) -> Path:
    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        folder.chmod(0o700)
    path = state.path()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(asdict(state), fh)
    return path


def remove_state(state: RunState) -> None:
    with contextlib.suppress(FileNotFoundError):
        state.path().unlink()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def active_runs() -> list[RunState]:
    """Runs whose process is still alive; stale state files are removed."""
    out: list[RunState] = []
    folder = state_dir()
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.json")):
        try:
            state = RunState(**json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            log.debug("ignoring unreadable run state %s", path)
            continue
        if _alive(state.pid):
            out.append(state)
        else:
            with contextlib.suppress(OSError):
                path.unlink()
    return out


def select_run(udid: str | None = None) -> RunState:
    runs = active_runs()
    if udid:
        wanted = udid.replace("-", "").lower()
        runs = [r for r in runs if r.udid.replace("-", "").lower() == wanted]
    if not runs:
        raise ControlError("no ios-perf run is recording (start one with `ios-perf run`)")
    if len(runs) > 1:
        listed = ", ".join(f"{r.udid} ({r.bundle_id})" for r in runs)
        raise ControlError(f"several runs are recording: {listed}; choose one with --udid")
    return runs[0]


# --------------------------------------------------------------------------- server


def _response(status: int, body: Reply) -> bytes:
    reason = {
        200: "OK",
        204: "No Content",
        400: "Bad Request",
        401: "Unauthorized",
        404: "Not Found",
    }.get(status, "Conflict" if status == 409 else "Error")
    if isinstance(body, bytes):
        payload, kind = body, "image/png"
    else:
        payload, kind = json.dumps(body).encode(), "application/json"
    if status == 204:
        payload = b""
    head = (
        f"HTTP/1.1 {status} {reason}\r\nContent-Type: {kind}\r\n"
        f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n"
    )
    return head.encode() + payload


async def _read_request(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, str], bytes]:
    head = await reader.readuntil(b"\r\n\r\n")
    if len(head) > MAX_HEADER_BYTES:
        raise ValueError("headers too large")
    lines = head.decode("latin-1").split("\r\n")
    method, path, _ = lines[0].split(" ", 2)
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    length = int(headers.get("content-length", "0") or 0)
    if length < 0 or length > MAX_BODY_BYTES:
        raise ValueError("body too large")
    body = await reader.readexactly(length) if length else b""
    return method.upper(), path, headers, body


class ControlServer:
    """Serves the control API until `close()`. `handler(route, body)` returns (status, json)."""

    def __init__(self, token: str, handler: Handler) -> None:
        self.token = token
        self.handler = handler
        self._server: asyncio.base_events.Server | None = None
        self.port = 0

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        self._server = await asyncio.start_server(self._serve, host, port, limit=MAX_HEADER_BYTES)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self.port

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 2)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                method, path, headers, raw = await asyncio.wait_for(
                    _read_request(reader), READ_TIMEOUT_S
                )
            except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                writer.write(_response(400, {"error": "bad request"}))
                return
            if not hmac.compare_digest(headers.get(TOKEN_HEADER.lower(), ""), self.token):
                writer.write(_response(401, {"error": "missing or wrong token"}))
                return
            route = f"{method} {path.split('?', 1)[0]}"
            try:
                body = json.loads(raw) if raw else {}
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                writer.write(_response(400, {"error": "body must be a JSON object"}))
                return
            status, reply = await self.handler(route, body)
            writer.write(_response(status, reply))
        except TimeoutError:
            writer.write(_response(400, {"error": "request timed out"}))
        finally:
            with contextlib.suppress(Exception):
                await writer.drain()
                writer.close()


def new_token() -> str:
    return secrets.token_urlsafe(24)


# --------------------------------------------------------------------------- client


def request(
    state: RunState, method: str, path: str, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}{path}",
        data=data,
        method=method,
        headers={TOKEN_HEADER: state.token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=CLIENT_TIMEOUT_S) as resp:
            reply = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            reply = json.loads(exc.read() or b"{}")
        except ValueError:
            reply = {}
        raise ControlError(reply.get("error") or f"run answered HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise ControlError(f"cannot reach the run (pid {state.pid}): {exc}") from exc
    return reply if isinstance(reply, dict) else {}


def request_frame(state: RunState) -> bytes | None:
    """The run's newest screenshot (PNG), or None when it has none (yet)."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}/frame", method="GET", headers={TOKEN_HEADER: state.token}
    )
    try:
        with urllib.request.urlopen(req, timeout=CLIENT_TIMEOUT_S) as resp:
            if resp.status == 204:
                return None
            data: bytes = resp.read()
            return data or None
    except urllib.error.HTTPError as exc:
        raise ControlError(f"run answered HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise ControlError(f"cannot reach the run (pid {state.pid}): {exc}") from exc


def wait_finished(state: RunState, timeout_s: float = 300.0, poll_s: float = 0.5) -> bool:
    """Wait until the run removed its state file (result package written)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not state.path().exists() or not _alive(state.pid):
            return True
        time.sleep(poll_s)
    return False
