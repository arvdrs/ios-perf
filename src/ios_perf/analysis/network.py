"""Request-level network analysis (HAR / BrowserStack net logs)."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ios_perf.analysis.aggregate import percentile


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


@dataclass(frozen=True)
class RequestSummary:
    requests: int
    failed: int
    avg_ms: float | None
    p95_ms: float | None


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
    """HAR 1.2 file -> records."""
    har = json.loads(path.read_text(encoding="utf-8"))
    out: list[RequestRecord] = []
    for e in har.get("log", {}).get("entries", []):
        req = e.get("request", {})
        resp = e.get("response", {})
        out.append(
            RequestRecord(
                url=str(req.get("url", "")),
                method=str(req.get("method", "")),
                status=_int_or_none(resp.get("status")),
                time_ms=_float_or_none(e.get("time")),
                started=e.get("startedDateTime"),
                mime_type=resp.get("content", {}).get("mimeType"),
                response_bytes=_int_or_none(resp.get("content", {}).get("size")),
            )
        )
    return out
