"""Energy Impact gauge: parser, aggregation and report."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from ios_perf.analysis.aggregate import energy, report_from_timeseries, step_metrics
from ios_perf.analysis.compare import compare
from ios_perf.collectors.energy import EnergyParser
from ios_perf.config import default_thresholds
from ios_perf.model import Result, Step
from ios_perf.reports.build import build_reports
from ios_perf.reports.narrative import energy_lines
from ios_perf.reports.result_json import write_result
from ios_perf.reports.timeseries import write_timeseries

# A real sample from an iPhone 14 Plus (iOS 27.2.1), Myntra in front, during a network burst.
SAMPLE = {
    "energy.overhead": 500.0,
    "kIDEGaugeSecondsSinceInitialQueryKey": 7,
    "energy.version": 1,
    "energy.gpu.cost": 1.268,
    "energy.cpu.cost": 66.405,
    "energy.networkning.overhead": 500.0,
    "energy.appstate.cost": 8.0,
    "energy.location.overhead": 0,
    "energy.thermalstate.cost": 0,
    "energy.networking.cost": 500.326,
    "energy.cost": 1019.365,
    "energy.display.cost": 452.0,
    "energy.location.cost": 0.0,
    "energy.inducedthermalstate.cost": -1,
}


def test_parser_reads_sample() -> None:
    v = EnergyParser().feed(5813, {5813: SAMPLE})
    assert v == {
        "energy": 1019.37,
        "energy_cpu": 66.41,
        "energy_gpu": 1.27,
        "energy_display": 452.0,
        "energy_net": 500.33,
        "energy_location": 0.0,
        "energy_overhead": 500.0,
    }


def test_parser_pid_key_as_string_and_other_pids() -> None:
    p = EnergyParser()
    assert p.feed(5813, {"5813": SAMPLE}) is not None
    assert p.feed(5813, {"42": SAMPLE}) is None
    assert p.feed(5813, {}) is None


def test_parser_skips_warm_up_and_bad_values() -> None:
    p = EnergyParser()
    assert p.feed(1, {1: {**SAMPLE, "kIDEGaugeSecondsSinceInitialQueryKey": 0}}) is None
    assert p.feed(1, {1: {**SAMPLE, "energy.cost": None}}) is None
    v = p.feed(1, {1: {**SAMPLE, "energy.location.cost": -1}})
    assert v is not None and v["energy_location"] is None  # -1 = not available, not 0


def _df() -> pd.DataFrame:
    rows = []
    for i in range(20):
        burst = i == 15
        rows.append(
            {
                "elapsed_s": i,
                "energy": 460.0 + (500 if burst else 0),
                "energy_cpu": 8.0,
                "energy_gpu": 0.0,
                "energy_display": 452.0,
                "energy_net": 500.0 if burst else 0.0,
                "energy_location": 0.0,
                "energy_overhead": 500.0 if burst else 0.0,
            }
        )
    return pd.DataFrame(rows)


def test_energy_aggregate_and_steps() -> None:
    e = energy(_df())
    assert e.impact.avg == 485 and e.impact.max == 960
    assert e.breakdown == {
        "cpu": 8,
        "gpu": 0,
        "display": 452,
        "network": 25,
        "location": 0,
        "overhead": 25,
    }
    a, b = step_metrics(_df(), [Step(name="a", startS=0), Step(name="b", startS=10)], (), 20)
    assert a.energyAvg == 460 and b.energyAvg == 510


def test_energy_not_measured() -> None:
    e = energy(pd.DataFrame({"elapsed_s": [0, 1], "energy": [None, None]}))
    assert e.impact.avg is None and e.breakdown == {}
    assert energy_lines(e) == []


def test_energy_sentence() -> None:
    (line,) = energy_lines(energy(_df()))
    assert "averaged 485" in line and "not mAh" in line
    assert "display 93 %" in line and "network 5 %" in line and "cpu 2 %" in line
    assert "overhead" not in line  # part of network's cost, not a separate source


def test_energy_in_comparison() -> None:
    base, run = Result(name="a"), Result(name="b")
    base.report.energy = energy(_df())
    run.report.energy = energy(_df().assign(energy=lambda d: d["energy"] * 2))
    row = next(r for r in compare(run, base) if r.name == "Energy impact (avg)")
    assert (row.baseline, row.run) == (485, 970)


def test_energy_in_report(tmp_path: Path) -> None:
    df = _df().assign(ts_ms=lambda d: 1_700_000_000_000 + d["elapsed_s"] * 1000)
    result = Result(name="energy run", durationS=20, threshold=default_thresholds())
    result.report = report_from_timeseries(df)
    result.availability.energy = True
    result.steps = step_metrics(df, [Step(name="scroll", startS=0)], (), 20)
    write_timeseries(df, tmp_path)
    write_result(result, tmp_path)
    build_reports(tmp_path)
    html = (tmp_path / "report.html").read_text()
    assert 'id="chart-energy"' in html and "Energy avg" in html and ">485<" in html
    assert "Energy impact (Xcode" in html
