"""Request-level network analysis (HAR / BrowserStack net logs)."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ios_perf.analysis.aggregate import percentile

# Apple's own services pin their certificates, so iOS's calls to them through the proxy always
# fail. They are the system's traffic, not the app's.
APPLE_DOMAINS = (
    "apple.com", "icloud.com", "apple-cloudkit.com", "mzstatic.com", "cdn-apple.com",
    "itunes.com", "icloud-content.com", "aaplimg.com", "apple-dns.net",
)  # fmt: skip


def is_apple_host(host: str) -> bool:
    h = host.lower().rstrip(".")
    return any(h == d or h.endswith("." + d) for d in APPLE_DOMAINS)


@dataclass(frozen=True)
class RequestRecord:
    url: str
    method: str
    status: int | None
    time_ms: float | None
    started: str | None = None
    mime_type: str | None = None
    response_bytes: int | None = None

    @property
    def failed(self) -> bool:
        """No response, or an HTTP error status (>= 400)."""
        return self.status is None or self.status == 0 or self.status >= 400

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""

    @property
    def refused_apple_call(self) -> bool:
        """An iOS call to Apple's own (pinned) services that the proxy could not open."""
        return (self.status is None or self.status == 0) and is_apple_host(self.host)

    @property
    def path(self) -> str:
        """URL path without the query string (queries can carry tokens; never shown)."""
        return urlsplit(self.url).path or "/"


@dataclass(frozen=True)
class RequestSummary:
    requests: int
    failed: int
    avg_ms: float | None
    p95_ms: float | None


@dataclass(frozen=True)
class HostSummary:
    host: str
    requests: int
    failed: int
    response_kb: float
    avg_ms: float | None


@dataclass(frozen=True)
class NetworkDetail:
    summary: RequestSummary
    ok_2xx: int
    redirects_3xx: int
    slow_count: int
    slow_threshold_ms: float
    slowest: list[RequestRecord]
    largest: list[RequestRecord]
    failures: list[RequestRecord]
    hosts: list[HostSummary]


def network_detail(
    records: Iterable[RequestRecord], top: int = 10, slow_ms: float = 3000
) -> NetworkDetail:
    """Everything the report's network section shows."""
    recs = list(records)
    by_host: dict[str, list[RequestRecord]] = defaultdict(list)
    for r in recs:
        by_host[r.host].append(r)
    hosts = []
    for host, items in by_host.items():
        times = [r.time_ms for r in items if r.time_ms is not None]
        hosts.append(
            HostSummary(
                host=host,
                requests=len(items),
                failed=sum(1 for r in items if r.failed),
                response_kb=round(sum(r.response_bytes or 0 for r in items) / 1000, 1),
                avg_ms=round(sum(times) / len(times), 1) if times else None,
            )
        )
    hosts.sort(key=lambda h: (-h.requests, h.host))
    timed = [r for r in recs if r.time_ms is not None]
    sized = [r for r in recs if r.response_bytes]
    return NetworkDetail(
        summary=summarize_requests(recs),
        ok_2xx=sum(1 for r in recs if r.status is not None and 200 <= r.status < 300),
        redirects_3xx=sum(1 for r in recs if r.status is not None and 300 <= r.status < 400),
        slow_count=sum(1 for r in timed if (r.time_ms or 0) > slow_ms),
        slow_threshold_ms=slow_ms,
        slowest=sorted(timed, key=lambda r: -(r.time_ms or 0))[:top],
        largest=sorted(sized, key=lambda r: -(r.response_bytes or 0))[:top],
        failures=[r for r in recs if r.failed],
        hosts=hosts[:top],
    )


def summarize_requests(records: Iterable[RequestRecord]) -> RequestSummary:
    recs = list(records)
    times = [r.time_ms for r in recs if r.time_ms is not None]
    avg = round(sum(times) / len(times), 2) if times else None
    return RequestSummary(
        requests=len(recs),
        failed=sum(1 for r in recs if r.failed),
        avg_ms=avg,
        p95_ms=percentile(times, 95),
    )


def _int_or_none(v: Any) -> int | None:
    try:
        return None if v is None or v == "" else int(v)
    except (TypeError, ValueError):
        return None


def _float_or_none(v: Any) -> float | None:
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


def records_from_rows(rows: Iterable[Mapping[str, Any]]) -> list[RequestRecord]:
    """BrowserStack ``__netlogs.rows`` -> records."""
    return [
        RequestRecord(
            url=str(row.get("url", "")),
            method=str(row.get("method", "")),
            status=_int_or_none(row.get("status")),
            time_ms=_float_or_none(row.get("time")),
            started=row.get("started"),
            mime_type=row.get("mimeType"),
            response_bytes=_int_or_none(row.get("size")),
        )
        for row in rows
    ]


def records_from_har(path: Path) -> list[RequestRecord]:
    """HAR 1.2 file -> records, without iOS's refused calls to Apple's own services.

    Our proxy sees the whole iPhone: Apple's pinned services (software update, iCloud) always
    refuse it, and counting them made a run look like the app had failed requests (seen
    2026-12-21: 4 of 5 "failed" requests were `gdmf-ados.apple.com`). They stay in network.har.
    """
    har = json.loads(path.read_text(encoding="utf-8"))
    out: list[RequestRecord] = []
    for e in har.get("log", {}).get("entries", []):
        req = e.get("request", {})
        resp = e.get("response", {})
        record = RequestRecord(
            url=str(req.get("url", "")),
            method=str(req.get("method", "")),
            status=_int_or_none(resp.get("status")),
            time_ms=_float_or_none(e.get("time")),
            started=e.get("startedDateTime"),
            mime_type=resp.get("content", {}).get("mimeType"),
            response_bytes=_int_or_none(resp.get("content", {}).get("size")),
        )
        if not record.refused_apple_call:
            out.append(record)
    return out
