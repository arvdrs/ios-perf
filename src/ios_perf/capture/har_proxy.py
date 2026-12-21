"""API calls → ``network.har`` through mitmproxy on the host (CLAUDE.md section 3).

The tool runs ``mitmdump`` (free, installed separately: ``brew install mitmproxy`` /
``pipx install mitmproxy``) with its built-in HAR export. The tester points the iPhone's Wi-Fi
proxy at this machine and trusts the mitmproxy CA once (http://mitm.it from the phone). Apps that
pin certificates will fail their requests through the proxy: use a build without pinning.

What reaches ``network.har`` is sanitized (CLAUDE.md section 2: never store credentials):
authentication headers, cookies and secret-looking query/header values are replaced with
``[redacted]``, and request and response bodies are removed (sizes and MIME types are kept).
The proxy sees all of the phone's traffic over Wi-Fi, not only the app's.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import json
import logging
import os
import re
import signal
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ios_perf.analysis.network import is_apple_host
from ios_perf.tools import find_mitmdump

log = logging.getLogger(__name__)

HAR_FILE = "network.har"
RAW_HAR_FILE = ".network.raw.har"  # mitmproxy's own output; deleted after sanitizing
PROXY_LOG_FILE = ".proxy.log"  # connection events only (flow_detail=0: no URLs); parsed, deleted
#: Our mitmproxy addon: connections, TLS results and requests (host + status, no URLs), written
#: live to PROXY_EVENTS_FILE (mitmdump's own log is block-buffered, so it cannot be followed).
FLOW_ADDON = Path(__file__).with_name("mitm_flows.py")
PROXY_EVENTS_FILE = ".proxy-events.txt"  # parsed, deleted
EVENTS_ENV = "IOS_PERF_PROXY_EVENTS"  # same name as mitm_flows.ENV
#: Apple's own services refuse any proxy certificate (pinned); they say nothing about the app.
DEFAULT_PORT = 8080
START_TIMEOUT_S = 15
STOP_TIMEOUT_S = 60
REDACTED = "[redacted]"

#: Header / parameter names whose values are always redacted.
_SECRET_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "otp",
        "pin",
        "code",
        "sid",
    }
)
#: Name parts that mark a value as secret (substring match, case-insensitive).
_SECRET_PARTS = (
    "token",
    "secret",
    "passw",
    "pwd",
    "apikey",
    "api_key",
    "api-key",
    "auth",
    "session",
    "signature",
    "credential",
    "cookie",
    "private",
    # Live Chrome traffic (2026-12-11) carried accessKey=…, sigh=…, af_sig=<JWT>: match broadly,
    # over-redacting a harmless value is fine.
    "key",
    "sig",
    "hash",
    "nonce",
    "jwt",
)
#: Headers whose values are never credentials (kept even when they look random, e.g. ETags).
_PLAIN_HEADERS = frozenset(
    {
        "accept",
        "accept-encoding",
        "accept-language",
        "age",
        "cache-control",
        "connection",
        "content-encoding",
        "content-length",
        "content-type",
        "date",
        "etag",
        "expires",
        "host",
        "if-none-match",
        "last-modified",
        "server",
        "user-agent",
        "vary",
    }
)
#: Headers that hold a URL whose query can carry secrets.
_URL_HEADERS = frozenset({"location", "referer", "content-location"})
_TOKEN_LIKE = re.compile(r"[A-Za-z0-9_\-.~+/=%:]{20,}")


def is_secret_name(name: str) -> bool:
    n = name.strip().lower()
    return n in _SECRET_NAMES or any(part in n for part in _SECRET_PARTS)


def looks_like_credential(value: str) -> bool:
    """A JWT, or a long unbroken run of letters and digits (API keys, signed hashes, tokens)."""
    v = value.strip()
    if v.startswith("eyJ") and len(v) > 20:
        return True
    return bool(
        _TOKEN_LIKE.fullmatch(v) and any(c.isalpha() for c in v) and any(c.isdigit() for c in v)
    )


def _secret(name: str, value: str) -> bool:
    return is_secret_name(name) or looks_like_credential(value)


def redact_url(url: str) -> str:
    """Redact secret query values, and path segments that are JWTs."""
    parts = urlsplit(url)
    segments = parts.path.split("/")
    if any(looks_like_credential(s) and s.startswith("eyJ") for s in segments):
        path = "/".join(REDACTED if s.startswith("eyJ") and len(s) > 20 else s for s in segments)
        parts = parts._replace(path=path)
    if not parts.query:
        return urlunsplit(parts)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    query = urlencode([(k, REDACTED if _secret(k, v) else v) for k, v in pairs], safe="[]")
    return urlunsplit(parts._replace(query=query))


def _redact_pairs(items: Any, everything: bool = False, headers: bool = False) -> None:
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name, value = str(item.get("name", "")), str(item.get("value", ""))
        if headers and name.lower() in _PLAIN_HEADERS:
            continue
        if everything or _secret(name, value):
            item["value"] = REDACTED
        elif headers and name.lower() in _URL_HEADERS:
            item["value"] = redact_url(value)  # e.g. an OAuth redirect: Location: …?code=…


def _strip_body(container: Any, key: str) -> None:
    body = container.get(key) if isinstance(container, dict) else None
    if isinstance(body, dict):
        removed = False
        for field in ("text", "params", "encoding"):
            if field in body:
                body.pop(field)
                removed = True
        if removed:
            body["comment"] = "body removed by ios-perf"


def sanitize_har(har: dict[str, Any]) -> dict[str, Any]:
    """Redact credentials and drop bodies in place; returns `har`."""
    for entry in har.get("log", {}).get("entries", []):
        req = entry.get("request", {})
        resp = entry.get("response", {})
        if "url" in req:
            req["url"] = redact_url(str(req["url"]))
        _redact_pairs(req.get("headers"), headers=True)
        _redact_pairs(resp.get("headers"), headers=True)
        _redact_pairs(req.get("queryString"))
        _redact_pairs(req.get("cookies"), everything=True)
        _redact_pairs(resp.get("cookies"), everything=True)
        if isinstance(resp, dict) and "redirectURL" in resp:
            resp["redirectURL"] = redact_url(str(resp["redirectURL"]))
        _strip_body(req, "postData")
        _strip_body(resp, "content")
    har.setdefault("log", {})[
        "comment"
    ] = "Sanitized by ios-perf: credentials redacted, request/response bodies removed."
    return har


def mitmdump_path() -> str | None:
    return find_mitmdump()


MITMPROXY_CA = Path.home() / ".mitmproxy" / "mitmproxy-ca-cert.pem"


def ca_fingerprint(path: Path = MITMPROXY_CA) -> str | None:
    """SHA-256 of this computer's mitmproxy certificate file, the one http://mitm.it serves.

    The iPhone names a certificate profile after the same hash (`device.info.profiles`).
    None before mitmproxy has run once (it makes the certificate on first start).
    """
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


class PortInUse(OSError):
    """Another program already listens on the proxy's port."""


def port_in_use(host: str, port: int) -> bool:
    """True when `host:port` cannot be bound because another program listens there.

    Needed because the start check only connects to the port: another listener (seen
    2026-12-21: a Docker container publishing 8080 on all addresses) answers that connection
    while our mitmdump has already exited with "address already in use".
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as mitmdump binds
        try:
            sock.bind((host, port))
        except OSError as exc:
            return exc.errno == errno.EADDRINUSE
    return False


def lan_address() -> str | None:
    """This machine's address on the network the default route uses (nothing is sent)."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))  # UDP connect only picks a route; no packet goes out
        addr = str(s.getsockname()[0])
        if not addr.startswith("127."):
            return addr
    return None


def local_name() -> str | None:
    """This Mac's Bonjour name (``<name>.local``), which survives DHCP address changes.

    Only offered on macOS, where Bonjour is always on; on Linux it needs avahi, so the address
    is safer there.
    """
    if sys.platform != "darwin":
        return None
    host = socket.gethostname().split(".")[0]
    return f"{host}.local" if host and host != "localhost" else None


def mitmdump_command(mitmdump: str, host: str, port: int, raw_har: Path | None) -> list[str]:
    """mitmdump on `host:port`; `raw_har` None: no HAR (the pre-recording proxy check)."""
    cmd = [mitmdump, "--listen-host", host, "--listen-port", str(port)]
    if raw_har is not None:
        cmd += ["--set", f"hardump={raw_har}"]
    return [
        *cmd,
        # Connection events (client IP, server host, TLS failures) but no request lines: URLs
        # can carry tokens and must not end up in a log. Our addon adds host + status per request.
        "--set",
        "flow_detail=0",
        "--set",
        "termlog_verbosity=info",
        "-s",
        str(FLOW_ADDON),
    ]


_CLIENT_CONNECT = re.compile(r"\]\[([^\]]+):\d+\] client connect$")
_UNTRUSTED = re.compile(r"client does not trust the proxy's certificate for (\S+)")


@dataclass
class ProxyLog:
    """What the proxy saw, from our addon's events (or mitmdump's log); never URLs."""

    connections: int = 0
    clients: tuple[str, ...] = ()
    untrusted_hosts: tuple[str, ...] = ()  # TLS refused: CA not trusted, or pinning
    #: Requests that finished (with a response or an error).
    requests: int = 0
    #: HTTPS requests that got a response: proof that the phone trusts the proxy's CA.
    https_answered: int = 0


def parse_proxy_log(text: str, own_address: str | None = None) -> ProxyLog:
    """mitmdump's own log: connections, client IPs, refused hosts (no request counts).

    `own_address` (our start-up check) is skipped.
    """
    clients: dict[str, None] = {}
    untrusted: dict[str, None] = {}
    connections = 0
    for line in text.splitlines():
        if own_address and f"][{own_address}:" in line:
            continue
        if m := _CLIENT_CONNECT.search(line):
            connections += 1
            clients[m.group(1)] = None
        elif m := _UNTRUSTED.search(line):
            untrusted[m.group(1)] = None
    return ProxyLog(connections, tuple(clients), tuple(untrusted))


def parse_proxy_events(text: str, own_address: str | None = None) -> ProxyLog:
    """Our addon's event lines (see `mitm_flows`). Refused hosts: never accepted, app's first."""
    clients: dict[str, None] = {}
    refused: dict[str, None] = {}
    accepted: set[str] = set()
    connections = requests = https_answered = 0
    for line in text.splitlines():
        f = line.split()
        if len(f) < 2 or (own_address and f[1] == own_address):
            continue
        if f[0] == "connect":
            connections += 1
            clients[f[1]] = None
        elif f[0] == "tls-fail" and len(f) == 3 and f[2] != "?":
            refused[f[2]] = None
        elif f[0] == "tls-ok" and len(f) == 3:
            accepted.add(f[2])
        elif f[0] == "flow" and len(f) == 5:
            requests += 1
            if f[2] == "https" and f[4].isdigit() and int(f[4]) > 0:
                https_answered += 1
    hosts = sorted((h for h in refused if h not in accepted), key=is_apple_host)
    return ProxyLog(connections, tuple(clients), tuple(hosts), requests, https_answered)


def no_requests_hint(log: ProxyLog, address: str | None, port: int) -> str:
    """Why the proxy recorded no requests, in words a tester can act on."""
    if log.connections == 0:
        return (
            f"the proxy saw no connections: was the iPhone's Wi-Fi proxy set to {address}:{port}, "
            "with the phone on the same network as this machine?"
        )
    app_hosts = [h for h in log.untrusted_hosts if not is_apple_host(h)]
    if app_hosts:
        hosts = ", ".join(app_hosts[:5])
        return (
            f"the phone reached the proxy ({log.connections} connections) but refused its "
            f"certificate for {hosts}: install and trust the mitmproxy CA (http://mitm.it, then "
            "Settings > General > About > Certificate Trust Settings), or the app pins "
            "certificates"
        )
    return (
        f"the phone reached the proxy ({log.connections} connections) but no request completed: "
        "did the app call its servers during the recording? (Apple's own services always refuse "
        "a proxy and are not counted)"
    )


@dataclass
class HarStats:
    address: str | None = None
    port: int = DEFAULT_PORT
    entries: int = 0
    error: str | None = None
    log: ProxyLog | None = None


class HarProxy:
    """Runs mitmdump for the length of the recording; `stop()` writes the sanitized HAR.

    `har=False` runs the proxy without writing a HAR (the pre-recording check).
    """

    def __init__(
        self, out_dir: Path, mitmdump: str, port: int = DEFAULT_PORT, har: bool = True
    ) -> None:
        self.out_dir = out_dir
        self.mitmdump = mitmdump
        self.har = har
        self.raw = out_dir / RAW_HAR_FILE
        self.path = out_dir / HAR_FILE
        self.log_path = out_dir / PROXY_LOG_FILE
        self.events_path = out_dir / PROXY_EVENTS_FILE
        self.stats = HarStats(port=port)
        self._proc: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        host = lan_address()
        if host is None:
            raise OSError("no network address found for the proxy (is Wi-Fi/Ethernet up?)")
        self.stats.address = host
        if port_in_use(host, self.stats.port):
            raise PortInUse(
                f"port {self.stats.port} is already in use by another program on this computer"
            )
        with self.log_path.open("wb") as log_fh:  # the child keeps its own copy of the handle
            self._proc = await asyncio.create_subprocess_exec(
                *mitmdump_command(
                    self.mitmdump, host, self.stats.port, self.raw if self.har else None
                ),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=log_fh,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, EVENTS_ENV: str(self.events_path)},
                start_new_session=True,  # Ctrl+C in the terminal goes to us, not to mitmdump
            )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + START_TIMEOUT_S
        while loop.time() < deadline:
            if self._proc.returncode is not None:
                err = await self._stderr()
                raise OSError(f"mitmdump exited ({self._proc.returncode}): {err}")
            with contextlib.suppress(OSError):
                _, writer = await asyncio.open_connection(host, self.stats.port)
                writer.close()
                await asyncio.sleep(0.25)
                if self._proc.returncode is None:  # the answer came from our mitmdump
                    return
                continue  # it exited: the next turn of the loop reports why
            await asyncio.sleep(0.25)
        raise OSError(f"mitmdump did not start listening on {host}:{self.stats.port}")

    async def _stderr(self) -> str:
        if self._proc is None or self._proc.stderr is None:
            return ""
        with contextlib.suppress(Exception):
            data = await asyncio.wait_for(self._proc.stderr.read(), 2)
            return data.decode(errors="replace").strip()[-400:]
        return ""

    async def stop(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.send_signal(signal.SIGINT)  # mitmdump writes the HAR on a clean shutdown
            try:
                await asyncio.wait_for(proc.wait(), STOP_TIMEOUT_S)
            except TimeoutError:
                proc.kill()
                self.stats.error = "mitmdump did not stop in time; the HAR may be missing"
        self._read_log()
        if self.har:
            self._write_sanitized()

    def live(self) -> ProxyLog:
        """What the proxy saw so far, from the addon's event file (written line by line)."""
        return self._seen()

    def _seen(self) -> ProxyLog:
        addr = self.stats.address
        try:
            events_text = self.events_path.read_text(errors="replace")
        except OSError:
            events_text = None
        try:
            log_text = self.log_path.read_text(errors="replace")
        except OSError:
            log_text = ""
        logged = parse_proxy_log(log_text, addr)
        if events_text is None:  # addon not loaded (older mitmproxy?): mitmdump's own log
            return logged
        seen = parse_proxy_events(events_text, addr)
        # mitmdump's log names the hosts that explicitly distrust the CA: list those first.
        hosts = dict.fromkeys(logged.untrusted_hosts + seen.untrusted_hosts)
        return ProxyLog(
            seen.connections, seen.clients, tuple(hosts), seen.requests, seen.https_answered
        )

    def _read_log(self) -> None:
        self.stats.log = self._seen()
        for path in (self.log_path, self.events_path):
            with contextlib.suppress(OSError):
                path.unlink()

    def _write_sanitized(self) -> None:
        if not self.raw.exists():
            self.stats.error = self.stats.error or "mitmdump wrote no HAR"
            return
        try:
            har = json.loads(self.raw.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.stats.error = f"unreadable HAR from mitmdump: {exc}"
            return
        finally:
            with contextlib.suppress(OSError):
                self.raw.unlink()  # never leave the unsanitized copy behind
        har = sanitize_har(har)
        self.stats.entries = len(har.get("log", {}).get("entries", []))
        self.path.write_text(json.dumps(har, indent=1), encoding="utf-8")

    def summary(self) -> dict[str, Any]:
        s = self.stats
        out: dict[str, Any] = {"proxy": f"{s.address}:{s.port}", "entries": s.entries}
        if s.log is not None:
            out["connections"] = s.log.connections
            out["clients"] = list(s.log.clients)
            out["untrustedHosts"] = list(s.log.untrusted_hosts)
            out["requestsSeen"] = s.log.requests
        out["error"] = s.error
        return out
