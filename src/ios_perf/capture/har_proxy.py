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
import json
import logging
import re
import signal
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ios_perf.tools import find_mitmdump

log = logging.getLogger(__name__)

HAR_FILE = "network.har"
RAW_HAR_FILE = ".network.raw.har"  # mitmproxy's own output; deleted after sanitizing
PROXY_LOG_FILE = ".proxy.log"  # connection events only (flow_detail=0: no URLs); parsed, deleted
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


def mitmdump_command(mitmdump: str, host: str, port: int, raw_har: Path) -> list[str]:
    return [
        mitmdump,
        "--listen-host",
        host,
        "--listen-port",
        str(port),
        "--set",
        f"hardump={raw_har}",
        # Connection events (client IP, server host, TLS failures) but no request lines: URLs
        # can carry tokens and must not end up in a log.
        "--set",
        "flow_detail=0",
        "--set",
        "termlog_verbosity=info",
    ]


_CLIENT_CONNECT = re.compile(r"\]\[([^\]]+):\d+\] client connect$")
_UNTRUSTED = re.compile(r"client does not trust the proxy's certificate for (\S+)")


@dataclass
class ProxyLog:
    """What the proxy saw, from its connection log (no URLs)."""

    connections: int = 0
    clients: tuple[str, ...] = ()
    untrusted_hosts: tuple[str, ...] = ()  # TLS refused: CA not trusted, or pinning


def parse_proxy_log(text: str, own_address: str | None = None) -> ProxyLog:
    """Connections, client IPs and refused hosts; `own_address` (our start-up check) is skipped."""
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


def no_requests_hint(log: ProxyLog, address: str | None, port: int) -> str:
    """Why the proxy recorded no requests, in words a tester can act on."""
    if log.connections == 0:
        return (
            f"the proxy saw no connections: was the iPhone's Wi-Fi proxy set to {address}:{port}, "
            "with the phone on the same network as this machine?"
        )
    if log.untrusted_hosts:
        hosts = ", ".join(log.untrusted_hosts[:5])
        return (
            f"the phone reached the proxy ({log.connections} connections) but refused its "
            f"certificate for {hosts}: install and trust the mitmproxy CA (http://mitm.it, then "
            "Settings > General > About > Certificate Trust Settings), or the app pins "
            "certificates"
        )
    return f"the phone reached the proxy ({log.connections} connections) but no request completed"


@dataclass
class HarStats:
    address: str | None = None
    port: int = DEFAULT_PORT
    entries: int = 0
    error: str | None = None
    log: ProxyLog | None = None


class HarProxy:
    """Runs mitmdump for the length of the recording; `stop()` writes the sanitized HAR."""

    def __init__(self, out_dir: Path, mitmdump: str, port: int = DEFAULT_PORT) -> None:
        self.out_dir = out_dir
        self.mitmdump = mitmdump
        self.raw = out_dir / RAW_HAR_FILE
        self.path = out_dir / HAR_FILE
        self.log_path = out_dir / PROXY_LOG_FILE
        self.stats = HarStats(port=port)
        self._proc: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        host = lan_address()
        if host is None:
            raise OSError("no network address found for the proxy (is Wi-Fi/Ethernet up?)")
        self.stats.address = host
        with self.log_path.open("wb") as log_fh:  # the child keeps its own copy of the handle
            self._proc = await asyncio.create_subprocess_exec(
                *mitmdump_command(self.mitmdump, host, self.stats.port, self.raw),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=log_fh,
                stderr=asyncio.subprocess.PIPE,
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
                return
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
        self._write_sanitized()

    def live(self) -> ProxyLog:
        """Connections so far (the log is written as they happen)."""
        try:
            text = self.log_path.read_text(errors="replace")
        except OSError:
            return ProxyLog()
        return parse_proxy_log(text, self.stats.address)

    def _read_log(self) -> None:
        try:
            text = self.log_path.read_text(errors="replace")
            self.stats.log = parse_proxy_log(text, self.stats.address)
        except OSError:
            return
        finally:
            with contextlib.suppress(OSError):
                self.log_path.unlink()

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
        out["error"] = s.error
        return out
