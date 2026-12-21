from __future__ import annotations

import json
import math
from pathlib import Path

from ios_perf.analysis.aggregate import summarize
from ios_perf.analysis.frames import split_active
from ios_perf.analysis.memory import growth
from ios_perf.analysis.network import RequestRecord, records_from_har, summarize_requests


def test_summarize_drops_missing_values() -> None:
    s = summarize([1, None, 3, math.nan])
    assert (s.min, s.avg, s.max) == (1, 2, 3)


def test_summarize_empty_is_none_not_zero() -> None:
    s = summarize([None, math.nan])
    assert s.avg is None and s.max is None


def test_split_active() -> None:
    split = split_active([0, 60, 30, 0, None])
    assert (split.active_seconds, split.idle_seconds) == (2, 2)
    assert split.active.avg == 45
    assert split.all.avg == 22.5


def test_growth_short_series_shrinks_window() -> None:
    g = growth([100, 100, 100, 100, 200, 200, 200, 200], window=60)
    assert g.windowS == 2
    assert (g.startMb, g.endMb, g.pct) == (100, 200, 100)


def test_growth_needs_two_values() -> None:
    assert growth([5]).pct is None


def test_request_failures() -> None:
    recs = [
        RequestRecord("u", "GET", 200, 100),
        RequestRecord("u", "GET", 500, 300),
        RequestRecord("u", "GET", None, None),
    ]
    s = summarize_requests(recs)
    assert (s.requests, s.failed, s.avg_ms) == (3, 2, 200)


def test_har_records_leave_out_refused_apple_calls(tmp_path: Path) -> None:
    def entry(url: str, status: int) -> dict[str, object]:
        return {"request": {"url": url, "method": "GET"}, "response": {"status": status}, "time": 5}

    har = tmp_path / "network.har"
    har.write_text(
        json.dumps(
            {
                "log": {
                    "entries": [
                        entry("https://gdmf-ados.apple.com/x", 0),  # iOS, pinned: left out
                        entry("https://www.apple.com/", 200),  # answered: kept
                        entry("https://api.example.com/a", 0),  # the app's own failure: kept
                        entry("https://api.example.com/b", 200),
                    ]
                }
            }
        )
    )
    recs = records_from_har(har)
    assert [r.url for r in recs] == [
        "https://www.apple.com/",
        "https://api.example.com/a",
        "https://api.example.com/b",
    ]
    assert summarize_requests(recs).failed == 1
