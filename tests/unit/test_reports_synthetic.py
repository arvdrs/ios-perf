"""Reports and analysis on small synthetic packages (no client data)."""

from __future__ import annotations

import json
from datetime import UTC
from pathlib import Path

import pandas as pd

from ios_perf.analysis.aggregate import report_from_timeseries
from ios_perf.analysis.compare import compare
from ios_perf.analysis.diagnostics import analyze, normalize_message
from ios_perf.analysis.network import RequestRecord, network_detail
from ios_perf.analysis.thresholds import audit_rows, evaluate
from ios_perf.config import default_thresholds
from ios_perf.model import Artifacts, Availability, Result, Step
from ios_perf.reports.build import build_reports
from ios_perf.reports.result_json import write_result
from ios_perf.reports.timeseries import write_timeseries


def _timeseries(n: int = 40, drag: bool = False) -> pd.DataFrame:
    rows = []
    for i in range(n):
        active = 10 <= i < 30
        rows.append(
            {
                "ts_ms": 1_700_000_000_000 + i * 1000,
                "elapsed_s": i,
                "cpu_pct": 10.0 + i,
                "mem_footprint_mb": 100.0 + i,
                "fps": 60.0 if active else 0.0,
                "frames": 60 if active else 0,
                "slow_frames": 6 if active else 0,
                "net_rx_kb": 10.0,
                "net_tx_kb": 1.0,
                "disk_read_kb": 100.0,
                "disk_write_kb": 50.0,
                "temp_c": 30.0,
                "battery_mah": i * 0.1,
            }
        )
        if drag:  # dragging from 10 s to 20 s; one freeze at 12 s that was also a hang
            rows[-1].update(
                drag_s=0.8 if 10 <= i < 20 else 0.0,
                frozen_frames=1 if i == 12 else 0,
                hangs=1 if i == 12 else 0,
            )
    return pd.DataFrame(rows)


def _package(root: Path, steps: list[Step] | None = None, drag: bool = False) -> Path:
    root.mkdir(parents=True)
    df = _timeseries(drag=drag)
    result = Result(name="synthetic run", startTime="2023-11-14T22:13:20+00:00", durationS=40)
    result.report = report_from_timeseries(df)
    result.report.app_size.installedMb = 50
    result.threshold = default_thresholds()
    result.steps = steps or []
    result.availability = Availability(frames=True, network=True, har=True)
    result.artifacts = Artifacts(har="network.har")
    har = {
        "log": {
            "entries": [
                {
                    "startedDateTime": f"2023-11-14T22:13:{25 + i:02d}+00:00",
                    "time": 100 * (i + 1),
                    "request": {"method": "GET", "url": f"https://api.example.com/v1/x?token={i}"},
                    "response": {"status": 500 if i == 0 else 200, "content": {"size": 1000}},
                }
                for i in range(5)
            ]
        }
    }
    (root / "network.har").write_text(json.dumps(har))
    write_timeseries(df, root)
    write_result(result, root)
    return root


def test_report_from_timeseries() -> None:
    rep = report_from_timeseries(_timeseries())
    assert rep.frames.activeSeconds == 20 and rep.frames.idleSeconds == 20
    assert rep.frames.fpsActive.avg == 60 and rep.frames.fpsAll.avg == 30
    assert rep.frames.slowFramePct == 10
    assert rep.disk_io.readMbTotal == 4.0  # 40 x 100 KB, decimal units
    assert rep.network.rxKbTotal == 400
    assert rep.battery.consumedMah == 3.9
    assert rep.memory.growth.pct is not None and rep.memory.growth.pct > 0
    assert rep.frames.frozenFrames is None  # never invented


def test_threshold_statuses() -> None:
    r = Result(name="x", threshold=default_thresholds())
    r.report.cpu.avg = 25  # warn 20, error 30
    r.report.app_size.installedMb = 200  # error 150
    r.report.disk_io.readMbTotal = 1
    audits = evaluate(r)
    assert "Avg CPU" in audits.warned
    assert "Installed app size" in audits.failed
    assert "Total disk reads" in audits.passed
    assert "App launch time" in audits.notMeasured
    total = len(audits.passed + audits.warned + audits.failed + audits.notMeasured)
    assert total == len(r.threshold)
    row = next(a for a in audit_rows(r) if a.key == "cpuAvgPct")
    assert row.pct_of_limit == 125


def test_steps_and_report(tmp_path: Path) -> None:
    pkg = _package(tmp_path / "run", [Step(name="login", startS=5), Step(name="browse", startS=20)])
    ctx = build_reports(pkg)
    login, browse = ctx.result.steps
    assert (login.endS, login.durationMs) == (20, 15000)
    assert browse.endS == 40
    assert login.requests == 5 and browse.requests == 0
    assert login.fpsActiveAvg == 60
    assert login.memPeakMb == 119
    html = (pkg / "report.html").read_text()
    assert ">login<" in html and ">browse<" in html
    assert "token=" not in html
    assert (pkg / "summary.docx").is_file()


def test_minimal_package_renders(tmp_path: Path) -> None:
    pkg = tmp_path / "bare"
    pkg.mkdir()
    write_result(Result(name="bare", threshold=default_thresholds()), pkg)
    ctx = build_reports(pkg)
    assert ctx.counts["not_measured"] == 10
    html = (pkg / "report.html").read_text()
    assert "Video not captured" in html
    assert "No device log was captured." in html
    assert "Not measured" in html


def test_theme_toggle(tmp_path: Path) -> None:
    pkg = tmp_path / "bare"
    pkg.mkdir()
    write_result(Result(name="bare", threshold=default_thresholds()), pkg)
    build_reports(pkg)
    html = (pkg / "report.html").read_text()
    assert 'id="theme-toggle"' in html
    # dark colours for an explicit pick and for a dark system without a light pick
    assert ':root[data-theme="dark"]' in html
    assert "prefers-color-scheme" not in html  # light unless the viewer picks dark
    assert "ios-perf-theme" in html
    assert "{{" not in html and "{%" not in html


def test_network_detail() -> None:
    recs = [
        RequestRecord("https://a.com/x?secret=1", "GET", 200, 4000, response_bytes=5000),
        RequestRecord("https://a.com/y", "POST", 302, 100, response_bytes=10),
        RequestRecord("https://b.com/z", "GET", None, None),
    ]
    d = network_detail(recs)
    assert (d.ok_2xx, d.redirects_3xx, len(d.failures), d.slow_count) == (1, 1, 1, 1)
    assert d.hosts[0].host == "a.com" and d.hosts[0].requests == 2
    assert d.slowest[0].path == "/x"


def test_compare_verdicts() -> None:
    base = Result(name="base")
    run = Result(name="run")
    base.report.cpu.avg, run.report.cpu.avg = 10, 20
    base.report.frames.fpsActive.avg, run.report.frames.fpsActive.avg = 50, 58
    base.report.memory.footprintMb.avg, run.report.memory.footprintMb.avg = 100, 102
    rows = {r.name: r for r in compare(run, base)}
    assert rows["Avg CPU"].verdict == "worse" and rows["Avg CPU"].delta_pct == 100
    assert rows["FPS (active)"].verdict == "better"
    assert rows["Avg memory (footprint)"].verdict == "same"
    assert rows["Cold start p50"].verdict == "not_comparable"


SYSLOG = """\
Jan  5 10:00:01 iPhone runningboardd(RunningBoard)[32] <Notice>: assertion for [app<com.example.app(ABC)>:777]
Jan  5 10:00:02 iPhone MyApp(CFNetwork)[777] <Error>: request 0x1234 failed after 12 ms
Jan  5 10:00:03 iPhone MyApp[777] <Error>: request 0xbeef failed after 99 ms
  continuation of the previous message
Jan  5 10:00:04 iPhone MyApp[777] <Notice>: hello
Jan  5 10:00:05 iPhone SpringBoard[33] <Error>: lost com.example.app
Jan  5 10:00:06 iPhone SpringBoard[33] <Fault>: other thing
"""


def test_diagnostics(tmp_path: Path) -> None:
    log = tmp_path / "syslog.txt"
    log.write_text(SYSLOG)
    crashes = tmp_path / "crashlogs"
    crashes.mkdir()
    (crashes / "MyApp-2024.ips").write_text("x" * 10)
    from datetime import datetime

    start = datetime(2024, 1, 5, 9, 0, 0, tzinfo=UTC)  # device clock is UTC+1
    d = analyze(log, crashes, bundle_id="com.example.app", run_start=start)
    assert d.entries == 6
    assert d.app_process == "MyApp"
    assert (d.app_lines, d.app_error_lines) == (3, 2)
    assert d.app_errors[0].count == 2  # numbers / hex normalised away
    assert d.app_errors[0].first_s == 2.0  # time-zone hour removed
    assert d.system_errors_about_app == 1
    assert d.errors_by_process[0] == ("MyApp", 2)
    assert [c.name for c in d.crash_reports] == ["MyApp-2024.ips"]
    assert normalize_message("x 0xff 12") == "x <hex> <n>"


def test_frozen_frames_and_hangs_in_report(tmp_path: Path) -> None:
    steps = [Step(name="scroll", startS=10), Step(name="read", startS=20)]
    pkg = _package(tmp_path / "run", steps, drag=True)
    ctx = build_reports(pkg)
    fr = ctx.result.report.frames
    assert (fr.frozenFrames, fr.hangs, fr.dragSeconds) == (1, 1, 8.0)
    assert fr.frozenFramePct == round(1 / 1200 * 100, 3)
    scroll, read = ctx.result.steps
    assert (scroll.frozenFrames, scroll.hangs) == (1, 1)
    assert (read.frozenFrames, read.hangs) == (None, None)  # nobody dragged in it
    assert any("hung 1 time" in issue for issue in ctx.top_issues)
    html = (pkg / "report.html").read_text()
    assert "Frozen / hangs" in html and ">1 / 1<" in html
    assert "Frozen frames" in [a.name for a in ctx.audits if a.status == "pass"]  # 0.083 % < 0.1


def test_frozen_frames_not_measured_without_dragging(tmp_path: Path) -> None:
    ctx = build_reports(_package(tmp_path / "run"))
    fr = ctx.result.report.frames
    assert (fr.frozenFrames, fr.frozenFramePct, fr.hangs) == (None, None, None)
    assert "Frozen frames" in [a.name for a in ctx.audits if a.status == "not_measured"]


def test_request_names_and_types() -> None:
    from ios_perf.reports.html import _mime_type, _request_name

    assert _request_name("https://api.example.com/v1/items/42?token=abc") == "42"
    assert _request_name("https://api.example.com/?session=x") == "api.example.com"
    assert _request_name("https://cdn.example.com/a/file%20name.js") == "file name.js"
    assert _mime_type("application/json; charset=utf-8") == "json"
    assert _mime_type("application/x-javascript") == "javascript"
    assert _mime_type("image/svg+xml") == "svg+xml"
    assert _mime_type(None) == ""


def test_browserstack_style_layout(tmp_path: Path) -> None:
    pkg = _package(tmp_path / "run", [Step(name="login", startS=5)])
    build_reports(pkg)
    html = (pkg / "report.html").read_text()
    for marker in ('id="net-rows"', 'id="scrub"', 'id="play"', "Video not captured",
                   "Issues Detected", "Passed Audits", "UI Rendering Performance",
                   "Battery &amp; Power Usage", "Network Logs", "Diagnostic Logs"):  # fmt: skip
        assert marker in html, marker
    data = json.loads(html.split('id="report-data">', 1)[1].split("</script>", 1)[0])
    assert len(data["requests"]) == 5
    assert {r["n"] for r in data["requests"]} == {"x"}
    assert all("?" not in r["p"] for r in data["requests"])
    assert [r["f"] for r in data["requests"]].count(True) == 1  # the HTTP 500
    assert data["durationS"] == 40


def test_small_video_is_embedded(tmp_path: Path) -> None:
    from ios_perf.reports import html as html_mod

    pkg = _package(tmp_path / "run", [])
    result = json.loads((pkg / "result.json").read_text())
    result["availability"]["video"] = True
    result["artifacts"]["video"] = "video.mp4"
    (pkg / "result.json").write_text(json.dumps(result))
    (pkg / "video.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42fake-video-bytes")
    build_reports(pkg)
    page = (pkg / "report.html").read_text()
    assert 'id="video-data" data-type="video/mp4"' in page
    assert "AAAAGGZ0eXBtcDQy" in page  # the bytes, base64
    assert ' src="video.mp4"' not in page  # no sibling file needed

    # Too big to embed: the report points at the sibling file instead.
    old = html_mod.EMBED_VIDEO_MAX_BYTES
    html_mod.EMBED_VIDEO_MAX_BYTES = 4
    try:
        build_reports(pkg)
    finally:
        html_mod.EMBED_VIDEO_MAX_BYTES = old
    page = (pkg / "report.html").read_text()
    assert 'id="video-data"' not in page
    assert ' src="video.mp4"' in page


def test_summary_docx_follows_the_report(tmp_path: Path) -> None:
    import docx

    pkg = _package(tmp_path / "run", [Step(name="login", startS=5)])
    build_reports(pkg)
    d = docx.Document(str(pkg / "summary.docx"))
    headings = [p.text for p in d.paragraphs if p.style.name == "Heading 1"]
    assert headings[:7] == [
        "App Size and Launch",
        "Issues and Audits",
        "Test Results",
        "Network Logs",
        "Summary",
        "Results Against Limits",
        "Steps",
    ]
    steps = next(t for t in d.tables if t.rows[0].cells[0].text == "Step")
    assert steps.rows[1].cells[0].text == "login"
    assert len(steps.columns) == 12
    limits = next(t for t in d.tables if t.rows[0].cells[0].text == "Metric")
    status = {row.cells[0].text: row.cells[4].paragraphs[0].runs[-1] for row in limits.rows[1:]}
    assert status["App launch time"].text == "Not measured"
    assert status["App launch time"].font.color.rgb is not None
    cells = "".join(c.text for t in d.tables for row in t.rows for c in row.cells)
    assert "token=" not in cells


def test_app_size_limit_checks_the_app_without_its_data() -> None:
    r = Result(name="x", threshold=default_thresholds())
    r.report.app_size.installedMb = 301.79  # BrowserStack-style total
    r.report.app_size.appMb = 123.35  # warn 100, error 150
    r.report.app_size.dataMb = 178.44
    assert "Installed app size" in evaluate(r).warned
    r.report.app_size.appMb = None  # imported or older runs: the total, as before
    assert "Installed app size" in evaluate(r).failed


def test_usb_run_shows_no_battery_figures(tmp_path: Path) -> None:
    import docx

    pkg = _package(tmp_path / "usb")
    result = json.loads((pkg / "result.json").read_text())
    result["report"]["App size"].update(appMb=40.0, dataMb=10.0)
    (pkg / "result.json").write_text(json.dumps(result))
    build_reports(pkg)
    html = (pkg / "report.html").read_text()
    # The report shows the split as a bar and three rows (summary.docx keeps the sentence).
    assert 'class="size-split"' in html and "App, checked against the limits" in html
    assert "<dd>10 MB</dd>" in html and "<dd>50 MB</dd>" in html
    assert "Plus 10 MB of data and caches" not in html
    # Measured (unplugged, or an imported BrowserStack run): battery figure, chart and column.
    assert '<canvas id="chart-battery"' in html and "Total battery consumed" in html
    assert ">Battery mAh</th>" in html and "Battery &amp; Power Usage" in html

    # A USB run: battery drain not measured, so it is left out; Energy impact stays.
    result["conditions"]["charging"] = True
    result["report"]["Battery"].update(consumedMah=None, consumedPct=None)
    (pkg / "result.json").write_text(json.dumps(result))
    build_reports(pkg)
    html = (pkg / "report.html").read_text()
    assert '<canvas id="chart-battery"' not in html
    assert "Total battery consumed" not in html and "Battery mAh" not in html
    assert "Battery consumed" not in html  # nor its definition
    assert "Power Usage" in html and "Battery &amp; Power Usage" not in html
    assert "Energy impact (avg)" in html
    text = "\n".join(p.text for p in docx.Document(str(pkg / "summary.docx")).paragraphs)
    assert "Power Usage" in text and "battery consumed" not in text.lower()


def test_count_agrees_with_the_number() -> None:
    from ios_perf.reports.context import count

    assert count(1, "request") == "1 request"
    assert count(0, "request") == "0 requests"
    assert count(1200, "entry", "entries") == "1,200 entries"
    assert count(1, "was a redirect", "were redirects") == "1 was a redirect"
