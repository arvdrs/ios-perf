"""`ios-perf ui`: a small HTTP server on 127.0.0.1 for the browser UI.

Access: the start-up link carries a random token (``/?token=…``); opening it sets an HttpOnly,
SameSite=Strict cookie, and every other request needs that cookie. Requests with a ``Host`` other
than this server's (DNS rebinding) are refused, and API writes must be JSON. So other users of a
shared Linux machine, and web pages in the same browser, cannot drive a test or read results.

API (JSON): ``GET /api/state``, ``GET /api/devices``, ``GET /api/apps?udid=``,
``POST /api/doctor``, ``GET /api/journeys``, ``POST /api/session/start``,
``POST /api/session/step``, ``POST /api/session/stop``, ``GET /api/session/frame`` (PNG),
``GET /api/runs``, ``POST /api/compare``. Result files are served under ``/results/<run>/``.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import logging
import mimetypes
import os
import secrets
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ios_perf import __version__
from ios_perf.capture.har_proxy import DEFAULT_PORT
from ios_perf.session.control import state_dir
from ios_perf.ui.icons import IconStore, valid_bundle_id
from ios_perf.ui.runner import Runner, RunnerError, StartRequest
from ios_perf.ui.runs import compare_runs, list_runs

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
COOKIE = "ios_perf_ui"
MAX_BODY = 64 * 1024
CHUNK = 256 * 1024


@dataclass
class UiOptions:
    port: int = 8765
    open_browser: bool = True
    results_dir: Path = Path("results")
    journeys_dir: Path = Path("journeys")
    config: Path | None = None
    host: str = "127.0.0.1"


def load_token(path: Path | None = None) -> str:
    """The UI's access token, kept in ``~/.ios-perf/ui_token`` (0600) so its link stays the same.

    ``IOS_PERF_STATE_DIR``'s parent is used when that variable is set (tests).
    """
    if path is None:
        path = state_dir().parent / "ui_token"
    with contextlib.suppress(OSError, UnicodeDecodeError):
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 24:
            return token
    token = secrets.token_urlsafe(24)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token)
    except OSError:
        log.debug("cannot save the UI token to %s", path)
    return token


class UiApp:
    """State shared by all request threads."""

    def __init__(self, options: UiOptions, token: str | None = None) -> None:
        self.options = options
        self.token = token or load_token()
        self.cwd = Path.cwd()
        self.results_dir = options.results_dir.resolve()
        self.journeys_dir = options.journeys_dir.resolve()
        self.runner = Runner(self.cwd)
        self._apps: Any = None
        self._doctor_lock = threading.Lock()
        self._proxy_hint: tuple[float, dict[str, Any]] | None = None
        self.icons = IconStore()

    # -- device calls (lazy: importing the device adapter loads pymobiledevice3) ---------------

    def proxy_hint(self) -> dict[str, Any]:
        """Where the iPhone's Wi-Fi proxy should point, known before a test starts."""
        now = time.monotonic()
        if self._proxy_hint is None or now - self._proxy_hint[0] > 30:
            from ios_perf.capture.har_proxy import DEFAULT_PORT, lan_address, local_name

            hint = {"address": lan_address(), "name": local_name(), "port": DEFAULT_PORT}
            self._proxy_hint = (now, hint)
        return self._proxy_hint[1]

    def devices(self) -> dict[str, Any]:
        from ios_perf.ui.devices import list_devices

        return list_devices()

    def apps(self, udid: str, refresh: bool) -> list[dict[str, Any]]:
        from ios_perf.ui.devices import AppCache

        if self._apps is None:
            self._apps = AppCache()
        apps: list[dict[str, Any]] = self._apps.apps(udid, refresh)
        self.icons.prefetch(udid, [a["bundleId"] for a in apps])
        return apps

    def doctor(self, udid: str | None) -> dict[str, Any]:
        from ios_perf.ui.devices import run_doctor

        if self.runner.session is not None and self.runner.session.active:
            raise RunnerError("checks cannot run while a test is recording")
        if not self._doctor_lock.acquire(blocking=False):
            raise RunnerError("the checks are already running")
        try:
            return run_doctor(udid, self.cwd)
        finally:
            self._doctor_lock.release()

    def journeys(self) -> list[dict[str, Any]]:
        from ios_perf.session.steps import StepError, load_journey

        out: list[dict[str, Any]] = []
        folder = self.journeys_dir
        if not folder.is_dir():
            return out
        for path in sorted([*folder.glob("*.yaml"), *folder.glob("*.yml")]):
            try:
                j = load_journey(path)
            except (StepError, OSError):
                continue
            out.append({"file": path.name, "app": j.app, "steps": list(j.steps)})
        return out

    def start(self, body: dict[str, Any]) -> dict[str, Any]:
        journey_file = None
        if body.get("journeyFile"):
            name = str(body["journeyFile"])
            if "/" in name or "\\" in name:
                raise RunnerError("unknown journey file")
            journey_file = self.journeys_dir / name
            if not journey_file.is_file():
                raise RunnerError(f"journey {name} not found")
        steps = body.get("journeySteps")
        if steps is not None and not (
            isinstance(steps, list) and all(isinstance(s, str) for s in steps)
        ):
            raise RunnerError("journeySteps must be a list of names")
        duration = body.get("durationS")
        req = StartRequest(
            udid=str(body.get("udid") or ""),
            bundle_id=str(body.get("bundleId") or ""),
            name=str(body.get("name") or ""),
            launches=int(body.get("launches", 5)),
            journey_file=journey_file,
            journey_steps=[s.strip() for s in steps if s.strip()] if steps else None,
            duration_s=float(duration) if duration else None,
            video=bool(body.get("video", True)),
            har=bool(body.get("har", False)),
            har_port=int(body.get("harPort") or DEFAULT_PORT),
            syslog=bool(body.get("syslog", True)),
            crashlogs=bool(body.get("crashlogs", True)),
            config=self.options.config,
        )
        self.runner.start(req)
        return self.runner.snapshot() or {}


class Handler(BaseHTTPRequestHandler):
    server_version = f"ios-perf-ui/{__version__}"
    protocol_version = "HTTP/1.1"
    app: UiApp  # set on the subclass made by make_server

    # -- plumbing -----------------------------------------------------------------------------

    def log_message(self, format: str, *args: Any) -> None:
        log.debug("%s %s", self.address_string(), format % args)

    def _send(
        self,
        status: int,
        body: bytes,
        kind: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        headers = dict(headers or {})
        self.send_header("Cache-Control", headers.pop("Cache-Control", "no-store"))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: Any) -> None:
        self._send(status, json.dumps(data, default=str).encode(), "application/json")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        port = getattr(self.server, "server_port", 0)
        return host in {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}

    def _authorized(self) -> bool:
        raw = self.headers.get("Cookie")
        if not raw:
            return False
        cookie: SimpleCookie = SimpleCookie()
        with contextlib.suppress(Exception):
            cookie.load(raw)
        morsel = cookie.get(COOKIE)
        return morsel is not None and hmac.compare_digest(morsel.value, self.app.token)

    def _body(self) -> dict[str, Any]:
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise ValueError("send JSON (Content-Type: application/json)")
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_BODY:
            raise ValueError("request too large")
        data = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("send a JSON object")
        return data

    def _gate(self, path: str, query: dict[str, list[str]]) -> bool:
        """True when the request may go on; otherwise the answer has been sent."""
        if not self._host_ok():
            self._error(HTTPStatus.FORBIDDEN, "unexpected Host header")
            return False
        if path == "/" and "token" in query:
            if hmac.compare_digest(query["token"][0], self.app.token):
                self._send(
                    HTTPStatus.SEE_OTHER,
                    b"",
                    "text/plain",
                    {
                        "Location": "/",
                        "Set-Cookie": f"{COOKIE}={self.app.token}; HttpOnly; SameSite=Strict; "
                        "Path=/",
                    },
                )
            else:
                self._send(HTTPStatus.UNAUTHORIZED, _LOCKED_PAGE, "text/html; charset=utf-8")
            return False
        if not self._authorized():
            if path.startswith("/api/"):
                self._error(HTTPStatus.UNAUTHORIZED, "open the link printed by `ios-perf ui`")
            else:
                self._send(HTTPStatus.UNAUTHORIZED, _LOCKED_PAGE, "text/html; charset=utf-8")
            return False
        return True

    # -- verbs --------------------------------------------------------------------------------

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        path, query = unquote(url.path), parse_qs(url.query)
        if not self._gate(path, query):
            return
        try:
            if path in ("/", "/index.html"):
                self._static("index.html")
            elif path.startswith("/static/"):
                self._static(path.removeprefix("/static/"))
            elif path.startswith("/results/"):
                self._result_file(path.removeprefix("/results/"))
            elif path.startswith("/api/"):
                self._get_api(path, query)
            else:
                self._error(HTTPStatus.NOT_FOUND, "not found")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:
        url = urlsplit(self.path)
        path = unquote(url.path)
        if not self._gate(path, {}):
            return
        try:
            body = self._body()
        except ValueError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        app = self.app
        try:
            if path == "/api/session/start":
                self._json(HTTPStatus.OK, app.start(body))
            elif path == "/api/session/step":
                self._json(HTTPStatus.OK, app.runner.mark_step(str(body.get("name") or "")))
            elif path == "/api/session/stop":
                app.runner.stop()
                self._json(HTTPStatus.OK, app.runner.snapshot() or {})
            elif path == "/api/doctor":
                self._json(HTTPStatus.OK, app.doctor(body.get("udid") or None))
            elif path == "/api/compare":
                result = compare_runs(
                    app.results_dir, str(body.get("baseline") or ""), str(body.get("run") or "")
                )
                self._json(HTTPStatus.OK, result)
            else:
                self._error(HTTPStatus.NOT_FOUND, "not found")
        except (BrokenPipeError, ConnectionResetError):
            return  # the browser went away (page reloaded or closed): nothing to answer
        except RunnerError as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
        except ValueError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:  # keep the UI alive and say what broke
            log.exception("UI request %s failed", path)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"{type(exc).__name__}: {exc}")

    def _get_api(self, path: str, query: dict[str, list[str]]) -> None:
        app = self.app
        try:
            if path == "/api/state":
                after = int((query.get("logAfter") or ["0"])[0] or 0)
                self._json(
                    HTTPStatus.OK,
                    {
                        "version": __version__,
                        "platform": sys.platform,
                        "resultsDir": str(app.results_dir),
                        "proxyHint": app.proxy_hint(),
                        "session": app.runner.snapshot(after),
                    },
                )
            elif path == "/api/devices":
                self._json(HTTPStatus.OK, app.devices())
            elif path == "/api/apps":
                udid = (query.get("udid") or [""])[0]
                if not udid:
                    raise ValueError("give ?udid=")
                refresh = (query.get("refresh") or ["0"])[0] == "1"
                self._json(HTTPStatus.OK, {"apps": app.apps(udid, refresh)})
            elif path == "/api/journeys":
                self._json(HTTPStatus.OK, {"journeys": app.journeys()})
            elif path == "/api/runs":
                self._json(HTTPStatus.OK, {"runs": list_runs(app.results_dir)})
            elif path == "/api/icon":
                bundle = (query.get("bundle") or [""])[0]
                phone = (query.get("udid") or [""])[0] or None
                if not valid_bundle_id(bundle):
                    raise ValueError("give ?bundle=<bundle id>")
                png = app.icons.get(bundle, phone)
                if png is None:
                    self._send(HTTPStatus.NOT_FOUND, b"", "image/png")
                else:
                    # an hour in this browser; the file on disk is the real cache
                    cache = {"Cache-Control": "private, max-age=3600"}
                    self._send(HTTPStatus.OK, png, "image/png", cache)
            elif path == "/api/session/frame":
                png = app.runner.frame()
                if png is None:
                    self._send(HTTPStatus.NO_CONTENT, b"", "image/png")
                else:
                    self._send(HTTPStatus.OK, png, "image/png")
            else:
                self._error(HTTPStatus.NOT_FOUND, "not found")
        except (BrokenPipeError, ConnectionResetError):
            return  # the browser went away (page reloaded or closed): nothing to answer
        except ValueError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            from ios_perf.device.types import DeviceError

            if isinstance(exc, DeviceError):
                self._error(HTTPStatus.BAD_GATEWAY, exc.message)
                return
            log.exception("UI request %s failed", path)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"{type(exc).__name__}: {exc}")

    # -- files --------------------------------------------------------------------------------

    def _static(self, name: str) -> None:
        path = _inside(STATIC_DIR, name)
        if path is None or not path.is_file():
            self._error(HTTPStatus.NOT_FOUND, "not found")
            return
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind in ("application/javascript", "image/svg+xml"):
            kind += "; charset=utf-8"
        self._send(HTTPStatus.OK, path.read_bytes(), kind)

    def _result_file(self, rel: str) -> None:
        path = _inside(self.app.results_dir, rel)
        if path is not None and path.is_dir():
            path = path / "report.html"
        if path is None or not path.is_file():
            self._error(HTTPStatus.NOT_FOUND, "not found")
            return
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if kind.startswith("text/"):
            kind += "; charset=utf-8"
        size = path.stat().st_size
        start, end = 0, size - 1
        status = HTTPStatus.OK
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes=") and size:
            first, _, last = rng.removeprefix("bytes=").split(",")[0].partition("-")
            try:
                if first:
                    start = int(first)
                    end = min(int(last), size - 1) if last else size - 1
                else:
                    start = max(0, size - int(last))
                if start > end or start >= size:
                    raise ValueError
                status = HTTPStatus.PARTIAL_CONTENT
            except ValueError:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with path.open("rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = fh.read(min(CHUNK, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


def _inside(root: Path, rel: str) -> Path | None:
    """`root/rel` if it stays inside `root` (no ``..`` or absolute paths), else None."""
    if not rel or rel.startswith(("/", "\\")) or "\x00" in rel:
        return None
    root = root.resolve()
    try:
        path = (root / rel).resolve()
        path.relative_to(root)
    except (ValueError, OSError):
        return None
    return path


_LOCKED_PAGE = b"""<!doctype html><meta charset="utf-8"><title>ios-perf</title>
<body style="font-family:system-ui,sans-serif;max-width:36rem;margin:15vh auto;color:#1e293b">
<h1 style="font-size:1.4rem">This page needs its start-up link</h1>
<p>Open the link that <code>ios-perf ui</code> printed in its terminal
(it ends with <code>?token=&hellip;</code>). The link keeps other users of this computer
out of your test session.</p></body>"""


def make_server(app: UiApp) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    server = ThreadingHTTPServer((app.options.host, app.options.port), handler)
    server.daemon_threads = True
    return server


def serve(options: UiOptions) -> None:
    app = UiApp(options)
    server = make_server(app)
    port = server.server_port
    url = f"http://127.0.0.1:{port}/?token={app.token}"
    log.info("ios-perf UI: %s", url)
    log.info("results folder: %s   (Ctrl+C here closes the UI)", app.results_dir)
    if options.open_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        log.info("closing the UI…")
    finally:
        session = app.runner.session
        if session is not None and session.active:
            log.info("stopping the running test and writing its results…")
            app.runner.shutdown()
        server.server_close()
