"""mitmproxy addon that ios-perf loads into mitmdump (``-s``); never imported by ios-perf itself.

It writes what ios-perf needs to follow the proxy live to the file named by
``IOS_PERF_PROXY_EVENTS``, one line per event, flushed at once. mitmdump's own log cannot be
followed live: it is block-buffered when written to a file (the Homebrew build is a frozen
binary that ignores PYTHONUNBUFFERED), so a check or a live count would see nothing for minutes.

No path, query or header is ever written, because URLs and headers can carry tokens (CLAUDE.md
section 2). Lines:

* ``connect <client ip>``: the iPhone opened a connection to the proxy;
* ``tls-ok <client ip> <host>`` / ``tls-fail <client ip> <host>``: the client accepted / refused
  the proxy's certificate (refused: CA not trusted, or the app pins certificates);
* ``flow <client ip> <scheme> <host> <status>``: a request finished (status 0: no response).
"""

from __future__ import annotations

import os
from typing import IO, Any

ENV = "IOS_PERF_PROXY_EVENTS"
_out: IO[str] | None = None


def _write(*fields: object) -> None:
    global _out
    if _out is None:
        path = os.environ.get(ENV)
        if not path:
            return
        _out = open(path, "a", encoding="utf-8")  # noqa: SIM115 - kept open for the proxy's life
    _out.write(" ".join(str(f) for f in fields) + "\n")
    _out.flush()


def _ip(conn: Any) -> str:
    peer = getattr(conn, "peername", None)
    host = str(peer[0]) if peer else "?"
    return host.removeprefix("::ffff:")


def _sni(data: Any) -> str:
    sni = getattr(data.conn, "sni", None) or getattr(data.context.client, "sni", None)
    return str(sni) if sni else "?"


def client_connected(client: Any) -> None:
    _write("connect", _ip(client))


def tls_established_client(data: Any) -> None:
    _write("tls-ok", _ip(data.context.client), _sni(data))


def tls_failed_client(data: Any) -> None:
    _write("tls-fail", _ip(data.context.client), _sni(data))


def response(flow: Any) -> None:
    status = int(flow.response.status_code) if flow.response else 0
    _write("flow", _ip(flow.client_conn), flow.request.scheme, flow.request.pretty_host, status)


def error(flow: Any) -> None:
    if flow.request is not None and flow.response is None:
        _write("flow", _ip(flow.client_conn), flow.request.scheme, flow.request.pretty_host, 0)


def done() -> None:
    if _out is not None:
        _out.close()
