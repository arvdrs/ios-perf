"""Acceptance tests for M1: the importer against the real BrowserStack package (CLAUDE.md s9)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from ios_perf.analysis.memory import growth
from ios_perf.importers.browserstack import (
    ImportedRun,
    import_browserstack,
    load_browserstack,
    parse_embed,
)
from ios_perf.model import SAMPLE_COLUMNS, Result
from ios_perf.reports.timeseries import read_timeseries


@pytest.fixture(scope="module")
def run(browserstack_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> ImportedRun:
    return load_browserstack(browserstack_dir, tmp_path_factory.mktemp("bs"))


@pytest.fixture(scope="module")
def package(browserstack_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return import_browserstack(browserstack_dir, out_dir=tmp_path_factory.mktemp("pkg") / "out")


def test_header(run: ImportedRun) -> None:
    r = run.result
    assert r.device.name == "iPhone 15 Pro Max"
    assert r.device.osVersion == "17.3.1"
    assert r.package.version == "190000"
    assert r.package.bundleId  # present; not asserted by value (client identifier)
    assert r.durationS == 779  # ~13 min
    assert r.startTime is not None and r.startTime.startswith("2026-11-18")
    assert r.tool.backend == "browserstack-import"
    assert r.source is not None and r.source.type == "browserstack"


def test_app_size(run: ImportedRun) -> None:
    assert run.result.report.app_size.installedMb == 219.43


def test_cpu(run: ImportedRun) -> None:
    cpu = run.result.report.cpu
    assert (cpu.avg, cpu.p90, cpu.max) == (0.73, 2.28, 7.63)


def test_memory(run: ImportedRun) -> None:
    mem = run.result.report.memory
    # BrowserStack's "Memory Used" headline (anonymous memory).
    assert mem.memoryUsageMb.avg == 184.44
    assert mem.memoryUsageMb.max == 286.46
    # Our headline: physFootprint.
    assert mem.footprintMb.avg == 173.71
    assert mem.footprintMb.max == 281.97
    assert {"anonymous", "compressed", "purgeable", "sharedResident"} <= set(mem.breakdown)


def test_memory_growth(run: ImportedRun, browserstack_dir: Path) -> None:
    g = run.result.report.memory.growth
    assert g.windowS == 60
    assert g.startMb == pytest.approx(84.8, abs=0.5)
    assert g.endMb == pytest.approx(235.0, abs=0.5)
    assert g.pct == pytest.approx(177, abs=1)
    # The "~85 -> ~252 MB (+196 %)" fact is the same calculation on BrowserStack's headline.
    embed = parse_embed((browserstack_dir / "report.html").read_text(encoding="utf-8"))
    usage = [m["memoryMB"] for m in embed["report"]["Memory"]["metrics"]]
    g2 = growth(usage, 60)
    assert g2.startMb == pytest.approx(85, abs=1)
    assert g2.endMb == pytest.approx(252, abs=1)
    assert g2.pct == pytest.approx(196, abs=2)


def test_frames_active_vs_idle(run: ImportedRun) -> None:
    f = run.result.report.frames
    assert f.fpsAll.avg == 23.74  # BrowserStack's average, idle seconds included
    assert f.idleSeconds == 263
    assert f.activeSeconds == 703 - 263
    assert f.fpsActive.avg == pytest.approx(37.9, abs=0.05)
    assert f.slowFramePct == 3.22
    assert f.frozenFrames is None and f.hangs is None  # not provided by BrowserStack iOS


def test_disk(run: ImportedRun) -> None:
    d = run.result.report.disk_io
    assert (d.readMbTotal, d.writeMbTotal) == (12.69, 13.34)


def test_network(run: ImportedRun) -> None:
    n = run.result.report.network
    assert n.requests == 279
    assert len(run.requests) == 279
    assert n.avgResponseMs == 2340.73
    assert n.failed == sum(1 for r in run.requests if r.status is not None and r.status >= 400)
    assert n.failed > 0
    assert n.p95ResponseMs is not None and n.p95ResponseMs > n.avgResponseMs


def test_startup_not_measured(run: ImportedRun) -> None:
    r = run.result
    st = r.report.app_startup_time
    assert st.cold.samplesMs == [] and st.cold.p50 is None and st.cold.p90 is None
    assert st.warm.samplesMs == [] and st.warm.p50 is None
    assert r.availability.startup is False
    assert "App launch time" in r.audits.notMeasured
    # Never reported as a pass.
    assert "App launch time" not in r.audits.passed


def test_not_measured_list(run: ImportedRun) -> None:
    assert set(run.result.audits.notMeasured) == {
        "App launch time",
        "Frozen frames",
        "Page / screen load time",
    }


def test_thresholds_copied(run: ImportedRun) -> None:
    t = run.result.threshold
    assert (t["appLaunchTimeMs"].warn, t["appLaunchTimeMs"].error) == (3000, 4500)
    assert (t["frozenFramePct"].warn, t["frozenFramePct"].error) == (0.1, 0.15)
    assert (t["networkRxKbTotal"].warn, t["networkRxKbTotal"].error) == (20000, 30000)
    assert len(t) == 10


def test_battery_and_thermal(run: ImportedRun) -> None:
    rep = run.result.report
    assert rep.battery.consumedMah == 5.65
    assert rep.battery.appShareEstimated is True
    assert run.result.availability.battery == "estimated"
    assert rep.thermal.maxC == 30.89


def test_timeseries(run: ImportedRun) -> None:
    ts = run.timeseries
    assert len(ts) == 776  # seconds 0..775
    # 761 CPU samples ~1.1 s apart land in 692 distinct seconds; the rest stay empty (not 0).
    cpu = ts.dropna(subset=["cpu_pct"])
    assert len(cpu) == 692
    assert cpu["elapsed_s"].diff().max() <= 3
    # Seconds before the first CPU sample are missing, not zero.
    assert ts.loc[0, "cpu_pct"] != ts.loc[0, "cpu_pct"]  # NaN
    # Frame counts survive binning.
    assert ts["frames"].sum() == 18590


def test_package_files(package: Path) -> None:
    for name in ("result.json", "timeseries.csv", "network.har", "video.mp4", "syslog.txt"):
        assert (package / name).is_file(), name
    assert (package / "crashlogs").is_dir()
    result = Result.load(package / "result.json")
    assert result.artifacts.har == "network.har"
    assert result.artifacts.video == "video.mp4"
    raw = json.loads((package / "result.json").read_text())
    assert set(raw["report"]) >= {"App size", "App Startup Time", "CPU", "Memory", "Frames"}


def test_timeseries_csv_roundtrip(package: Path) -> None:
    lines = (package / "timeseries.csv").read_text().splitlines()
    assert lines[0].split(",") == list(SAMPLE_COLUMNS)
    first = lines[1].split(",")
    assert first[SAMPLE_COLUMNS.index("cpu_pct")] == ""  # empty, never 0
    df = read_timeseries(package)
    assert list(df.columns) == list(SAMPLE_COLUMNS)
    assert len(df) == 776


def test_zip_input(browserstack_dir: Path, tmp_path: Path) -> None:
    archive = shutil.make_archive(str(tmp_path / "bs"), "zip", root_dir=browserstack_dir)
    run = load_browserstack(Path(archive), tmp_path / "work")
    assert run.result.report.cpu.avg == 0.73
    assert {"har", "video", "syslog"} <= set(run.files)


def test_refuses_non_empty_output(browserstack_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("x")
    with pytest.raises(ValueError, match="not empty"):
        import_browserstack(browserstack_dir, out_dir=out)
