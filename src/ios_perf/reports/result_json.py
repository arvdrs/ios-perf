"""Write / read ``result.json``."""

from __future__ import annotations

from pathlib import Path

from ios_perf.model import Result

FILENAME = "result.json"


def write_result(result: Result, out_dir: Path) -> Path:
    path = out_dir / FILENAME
    path.write_text(result.to_json() + "\n", encoding="utf-8")
    return path


def read_result(results_dir: Path) -> Result:
    return Result.load(results_dir / FILENAME)
