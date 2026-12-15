"""Bin samples to one row per second (CLAUDE.md section 7.1).

Shared by the BrowserStack importer and our own collectors so both follow the same rules:
counters are summed, cumulative values keep the last value, levels are averaged. A second in
which a column got no sample stays empty (never 0, never interpolated).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

#: Counters: per-second amounts that add up.
SUM_COLUMNS = frozenset(
    {
        "disk_read_kb",
        "disk_write_kb",
        "frames",
        "slow_frames",
        "frozen_frames",
        "hangs",
        "drag_s",
        "net_rx_kb",
        "net_tx_kb",
    }
)
#: Cumulative counters: the last value of the second.
LAST_COLUMNS = frozenset({"ctx_switches", "battery_mah"})


def sum_keep_missing(s: pd.Series) -> float:
    """Sum of a bin; an all-missing bin stays missing instead of summing to 0."""
    return float(s.sum(min_count=1))


def rule(column: str) -> Any:
    if column in SUM_COLUMNS:
        return sum_keep_missing
    return "last" if column in LAST_COLUMNS else "mean"


@dataclass(frozen=True)
class Record:
    """Values from one collector at one moment. ``t`` is seconds since the run started."""

    t: float
    values: dict[str, float | None]


def bin_records(records: Iterable[Record], start_ms: int | None = None) -> pd.DataFrame:
    """One row per second from 0 to the last second with data, with ``elapsed_s`` and ``ts_ms``.

    Negative times (before the run started) are dropped. ``None`` values count as missing.
    """
    rows: list[dict[str, float | None]] = []
    for r in records:
        if r.t < 0:
            continue
        row: dict[str, float | None] = {"elapsed_s": float(int(r.t))}
        row.update(r.values)
        rows.append(row)
    if not rows:
        return pd.DataFrame({"elapsed_s": pd.Series(dtype="Int64")})
    df = pd.DataFrame(rows)
    value_cols = [c for c in df.columns if c != "elapsed_s"]
    df[value_cols] = df[value_cols].apply(pd.to_numeric, errors="coerce")
    grouped = df.groupby("elapsed_s").agg({c: rule(c) for c in value_cols})
    seconds = range(0, int(grouped.index.max()) + 1)
    grouped = grouped.reindex(seconds)
    grouped.index.name = "elapsed_s"
    out = grouped.reset_index()
    if start_ms is not None:
        out["ts_ms"] = start_ms + out["elapsed_s"] * 1000
    return out


@dataclass(frozen=True)
class Coverage:
    column: str
    seconds: int  # seconds with a value
    total: int  # seconds in the run
    max_gap_s: int  # longest run of consecutive empty seconds


def coverage(df: pd.DataFrame, columns: Sequence[str]) -> list[Coverage]:
    """How completely each column was sampled (acceptance M4: no gaps > 2 s)."""
    out = []
    total = len(df)
    for col in columns:
        present = df[col].notna().tolist() if col in df.columns else [False] * total
        longest = current = 0
        seen = False
        for ok in present:
            if ok:
                seen = True
                current = 0
            elif seen:
                current += 1
                longest = max(longest, current)
        # Leading empties (the source had not started yet) are not gaps; trailing ones are.
        out.append(Coverage(col, int(sum(present)), total, longest if seen else total))
    return out
