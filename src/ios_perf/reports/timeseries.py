"""Write / read ``timeseries.csv``: one row per second, missing values as empty cells."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from ios_perf.model import INTEGER_COLUMNS, SAMPLE_COLUMNS

FILENAME = "timeseries.csv"


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    """Return a frame with exactly SAMPLE_COLUMNS, in order, with nullable integer columns."""
    unknown = set(df.columns) - set(SAMPLE_COLUMNS)
    if unknown:
        raise ValueError(f"unknown timeseries columns: {sorted(unknown)}")
    out = df.reindex(columns=list(SAMPLE_COLUMNS))
    for col in SAMPLE_COLUMNS:
        if col == "step":
            out[col] = out[col].astype("string")
        elif col in INTEGER_COLUMNS:
            out[col] = pd.to_numeric(out[col]).round().astype("Int64")
        else:
            out[col] = pd.to_numeric(out[col]).astype("Float64")
    return out


def write_timeseries(df: pd.DataFrame, out_dir: Path) -> Path:
    path = out_dir / FILENAME
    normalize(df).to_csv(path, index=False, na_rep="")
    return path


def read_timeseries(results_dir: Path) -> pd.DataFrame:
    df = pd.read_csv(results_dir / FILENAME, keep_default_na=False, na_values=[""])
    return normalize(df)
