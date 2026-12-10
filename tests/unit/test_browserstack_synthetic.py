"""Importer behaviour on small synthetic packages (no client data; always runs in CI)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from ios_perf.importers.browserstack import (
    BrowserStackImportError,
    load_browserstack,
    parse_embed,
)


def _write_package(root: Path, embed: dict[str, Any]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    html = (
        "<html><script>window.__EMBED__="
        + json.dumps(embed)
        + ';window.__VIDEO__="video.mp4";</script></html>'
    )
    (root / "report.html").write_text(html, encoding="utf-8")
    return root


def _base_embed(**report: Any) -> dict[str, Any]:
    return {
        "name": "synthetic",
        "startTime": "2026-01-01T10:00:00.000Z",
        "endTime": "2026-01-01T10:00:10.000Z",
        "device": {"name": "iPhone X", "osVersion": "17.0", "ram": "4 GB"},
        "package": {"bundleId": "com.example.app", "name": "Example", "version": "1"},
        "report": report,
        "aggregated": {},
        "threshold": {},
    }


def test_parse_embed_rejects_missing_block() -> None:
    with pytest.raises(BrowserStackImportError):
        parse_embed("<html>nothing here</html>")


def test_minimal_package_marks_everything_not_measured(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path / "pkg", _base_embed())
    run = load_browserstack(pkg, tmp_path / "work")
    r = run.result
    assert r.durationS == 10
    assert r.device.ramMb == 4096
    assert r.report.cpu.avg is None
    assert r.report.frames.fpsAll.avg is None
    assert r.availability.frames is False
    # Every threshold is not measured: nothing may show as a pass or as 0.
    assert len(r.audits.notMeasured) == len(r.threshold) == 10
    assert r.audits.passed == [] and r.audits.failed == []
    assert run.timeseries.empty


def test_startup_samples_are_imported(tmp_path: Path) -> None:
    embed = _base_embed(
        **{
            "App Startup Time": {
                "metrics": [
                    {"loadTime": 1200, "appStartType": "cold"},
                    {"loadTime": 1400, "appStartType": "cold"},
                    {"loadTime": 0, "appStartType": "NA"},
                    {"loadTime": 300, "appStartType": "warm"},
                ]
            }
        }
    )
    run = load_browserstack(_write_package(tmp_path / "pkg", embed), tmp_path / "w")
    st = run.result.report.app_startup_time
    assert st.cold.samplesMs == [1200, 1400]
    assert st.cold.p50 == 1300
    assert st.warm.samplesMs == [300]
    assert run.result.availability.startup is True
    assert "App launch time" not in run.result.audits.notMeasured


def test_frames_and_binning(tmp_path: Path) -> None:
    frames = [
        {"ts": 1000, "fps": 60, "frames": 60, "jankyFrames": 2},
        {"ts": 1500, "fps": 30, "frames": 15, "jankyFrames": 1},  # same second as above
        {"ts": 2000, "fps": 0, "frames": 0, "jankyFrames": 0},
        {"ts": 4000, "fps": 0, "frames": 1, "jankyFrames": 0},  # stray frame: idle
    ]
    embed = _base_embed(Frames={"metrics": frames, "metadata": {"slowFramePercent": 3.94}})
    run = load_browserstack(_write_package(tmp_path / "pkg", embed), tmp_path / "w")
    f = run.result.report.frames
    assert f.activeSeconds == 2 and f.idleSeconds == 2
    assert f.fpsActive.avg == 45
    assert f.fpsAll.avg == 22.5
    assert f.slowFramePct == 3.94
    ts = run.timeseries.set_index("elapsed_s")
    assert ts.loc[1, "frames"] == 75  # counters are summed within a second
    assert ts.loc[1, "fps"] == 45  # levels are averaged
    assert ts.loc[3, "frames"] != ts.loc[3, "frames"]  # gap second stays empty (NaN), not 0


def test_rejects_unsafe_zip(tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../evil.txt", "x")
    with pytest.raises(BrowserStackImportError, match="unsafe"):
        load_browserstack(bad, tmp_path / "w")


def test_rejects_non_package(tmp_path: Path) -> None:
    f = tmp_path / "x.txt"
    f.write_text("hi")
    with pytest.raises(BrowserStackImportError):
        load_browserstack(f, tmp_path / "w")
