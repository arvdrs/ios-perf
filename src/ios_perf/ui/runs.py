"""Past runs (result packages under the results folder) and build-to-build comparison."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def _get(d: Any, *keys: str) -> Any:
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


#: Artifacts a tester asked for, in the words the result card uses.
ARTIFACT_NAMES = {
    "video": "Screen video",
    "har": "API calls (HAR)",
    "syslog": "Device logs",
    "crashlogs": "Crash reports",
}


def capture_problems(folder: Path) -> list[dict[str, str]]:
    """Artifacts that were asked for but are missing or incomplete, with the reason."""
    try:
        capture = json.loads((folder / "capture.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    artifacts = capture.get("artifacts") if isinstance(capture, dict) else None
    if not isinstance(artifacts, dict):
        return []
    out = []
    for key, name in ARTIFACT_NAMES.items():
        info = artifacts.get(key)
        if isinstance(info, dict) and info.get("error"):
            out.append({"artifact": key, "name": name, "reason": str(info["error"])})
    return out


def run_summary(folder: Path) -> dict[str, Any] | None:
    """Headline facts of one result package, or None if it is not one."""
    path = folder / "result.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    audits = data.get("audits") or {}
    report = data.get("report") or {}
    artifacts = data.get("artifacts") or {}
    html = artifacts.get("html") or "report.html"
    return {
        "folder": folder.name,
        "name": data.get("name"),
        "startTime": data.get("startTime"),
        "durationS": data.get("durationS"),
        "backend": _get(data, "tool", "backend"),
        "imported": _get(data, "tool", "backend") == "browserstack-import",
        "device": {
            "name": _get(data, "device", "name"),
            "model": _get(data, "device", "model"),
            "osVersion": _get(data, "device", "osVersion"),
        },
        "app": {
            "bundleId": _get(data, "package", "bundleId"),
            "name": _get(data, "package", "name"),
            "version": _get(data, "package", "version"),
            "build": _get(data, "package", "build"),
        },
        "audits": {
            k: len(audits.get(k) or []) for k in ("passed", "warned", "failed", "notMeasured")
        },
        "failed": list(audits.get("failed") or []),
        "warned": list(audits.get("warned") or []),
        "headline": {
            "cpuAvg": _get(report, "CPU", "avg"),
            "memAvgMb": _get(report, "Memory", "footprintMb", "avg"),
            "memPeakMb": _get(report, "Memory", "footprintMb", "max"),
            "fpsActive": _get(report, "Frames", "fpsActive", "avg"),
            "slowFramePct": _get(report, "Frames", "slowFramePct"),
            "coldP50": _get(report, "App Startup Time", "cold", "p50"),
            "warmP50": _get(report, "App Startup Time", "warm", "p50"),
            "requests": _get(report, "Network", "requests"),
            "appSizeMb": _get(report, "App size", "appMb")
            or _get(report, "App size", "installedMb"),
        },
        "steps": len(data.get("steps") or []),
        "problems": capture_problems(folder),
        "report": html if (folder / html).is_file() else None,
    }


def list_runs(results_dir: Path) -> list[dict[str, Any]]:
    """Result packages directly under `results_dir`, newest first."""
    if not results_dir.is_dir():
        return []
    out = []
    for folder in results_dir.iterdir():
        if folder.is_dir() and (folder / "result.json").is_file():
            summary = run_summary(folder)
            if summary is not None:
                out.append(summary)
    out.sort(key=lambda r: r.get("startTime") or "", reverse=True)
    return out


def resolve_run(results_dir: Path, folder: str) -> Path:
    """The package folder named `folder` inside `results_dir` (no path tricks)."""
    if not folder or "/" in folder or "\\" in folder or folder in (".", ".."):
        raise ValueError(f"not a run folder: {folder!r}")
    path = results_dir / folder
    if not (path / "result.json").is_file():
        raise ValueError(f"no result package named {folder!r}")
    return path


def compare_runs(results_dir: Path, baseline: str, run: str) -> dict[str, Any]:
    """Compare `run` (newer) with `baseline` (older) and add the comparison to `run`'s report."""
    from ios_perf.reports.build import build_reports

    base_dir, run_dir = resolve_run(results_dir, baseline), resolve_run(results_dir, run)
    if base_dir == run_dir:
        raise ValueError("choose two different runs")
    ctx = build_reports(run_dir, base_dir)
    rows = [
        {
            "name": r.name,
            "unit": r.unit,
            "baseline": r.baseline,
            "run": r.run,
            "delta": r.delta,
            "deltaPct": r.delta_pct,
            "verdict": r.verdict,
        }
        for r in ctx.comparison
    ]
    counts = {v: sum(r["verdict"] == v for r in rows) for v in ("better", "worse", "same")}
    return {
        "baseline": run_summary(base_dir),
        "run": run_summary(run_dir),
        "rows": rows,
        "counts": counts,
        "report": f"{run_dir.name}/report.html",
    }
