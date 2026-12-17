"""M2 acceptance: the report renders from the imported BrowserStack fixture."""

from __future__ import annotations

import json
import re
from pathlib import Path

import docx
import pytest

from ios_perf.importers.browserstack import import_browserstack
from ios_perf.reports.build import build_reports
from ios_perf.reports.context import ReportContext


@pytest.fixture(scope="module")
def built(browserstack_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> ReportContext:
    out = import_browserstack(browserstack_dir, out_dir=tmp_path_factory.mktemp("rep") / "pkg")
    return build_reports(out)


@pytest.fixture(scope="module")
def html(built: ReportContext) -> str:
    return (_dir(built) / "report.html").read_text(encoding="utf-8")


def _dir(ctx: ReportContext) -> Path:
    return ctx.results_dir


def test_audits(built: ReportContext) -> None:
    a = built.result.audits
    assert a.failed == ["Installed app size"]
    assert a.warned == []
    assert len(a.passed) == 6
    assert set(a.notMeasured) == {"App launch time", "Frozen frames", "Page / screen load time"}


def test_report_is_self_contained(html: str) -> None:
    assert "Chart.js v4.6.3" in html
    assert not re.search(r"<script[^>]+src=", html)
    assert not re.search(r"<link[^>]+href=\"(?!data:)", html)  # only inline (data:) icons
    # Nothing is loaded from the network: no remote src/href on any element.
    assert not re.search(r"""(src|href)=["']https?://""", html)
    # The 7 MB video is stored inside the report, so it plays wherever the file is opened.
    assert 'id="video-data" data-type="video/mp4"' in html
    assert 'data-file="video.mp4"' in html


def test_sections_in_order(html: str) -> None:
    # Decided 2026-12-17: the measurements first (app size and launch, metric charts, network
    # log), then the summary, limits and steps, then the diagnostic logs. Test conditions and
    # definitions are a window opened from the top bar, after the page.
    ids = ["header", "launch", "issues", "charts", "network", "conclusion", "limits", "steps",
           "app-errors", "diagnostics", "conditions"]  # fmt: skip
    positions = [html.index(f'id="{i}"') for i in ids]
    assert positions == sorted(positions)
    assert 'id="comparison"' not in html
    nav = html[html.index('<nav aria-label="Sections">') : html.index("</nav>")]
    hrefs = re.findall(r'href="#([a-z-]+)"', nav)
    assert hrefs == ["launch", "issues", "charts", "network", "conclusion", "limits", "steps",
                     "app-errors", "diagnostics"]  # fmt: skip
    summary = html[html.index('id="conclusion"') : html.index('id="limits"')]
    assert "Observations" in summary and "Issues Detected" not in summary
    assert '<dialog id="conditions"' in html and 'id="conditions-open"' in html
    assert html.index('<dialog id="conditions"') > html.index("</main>")


def test_launch_not_measured(html: str) -> None:
    launch = html[html.index('id="launch"') : html.index('id="issues"')]
    assert "Not measured" in launch
    assert "0 ms" not in launch
    assert "Pass" not in launch


def test_fps_active_vs_idle(html: str, built: ReportContext) -> None:
    assert "37.9 FPS" in html
    assert "23.7 FPS" in html
    assert "active for 440 s and idle for 263 s" in html
    assert built.result.report.frames.fpsActive.avg == pytest.approx(37.93, abs=0.01)


def test_network_and_diagnostics(built: ReportContext, html: str) -> None:
    n = built.network
    assert n is not None
    assert (n.summary.requests, n.summary.failed, n.ok_2xx, n.redirects_3xx) == (279, 15, 254, 10)
    assert n.slow_count == 56
    d = built.diagnostics
    assert d.app_process  # found from the bundle ID's PID in system daemon lines
    assert (d.app_lines, d.app_error_lines) == (1225, 8)
    assert "No crash reports were found." in html
    # Query strings can carry tokens: never printed.
    assert "client_id=" not in html


def test_result_json_updated(built: ReportContext) -> None:
    r = built.result
    assert r.artifacts.html == "report.html"
    assert r.artifacts.docx == "summary.docx"


def test_summary_docx(built: ReportContext) -> None:
    d = docx.Document(str(_dir(built) / "summary.docx"))
    text = "\n".join(p.text for p in d.paragraphs)
    assert text.startswith("Performance Summary")
    # The report's sections, in the report's order.
    headings = [p.text for p in d.paragraphs if p.style.name == "Heading 1"]
    assert headings == ["App Size and Launch", "Issues and Audits", "Test Results", "Network Logs",
                        "Summary", "Results Against Limits", "Steps", "App Errors", "Diagnostic Logs",
                        "Test Conditions"]  # fmt: skip
    for sub in ("Issues Detected (5)", "Passed Audits (6)", "Not Measured (3)", "Observations",
                "How the test behaved", "UI Rendering Performance", "Battery & Power Usage",
                "Network Data Usage", "Slowest 10 requests", "Failed requests (15)",
                "Busiest hosts", "Crash reports", "Metric definitions"):  # fmt: skip
        assert sub in text, sub
    assert "Cold start p50: Not measured" in text
    assert "App launch time: not measured." in text
    assert "FPS (active seconds): 37.9" in text and "FPS (all seconds): 23.7" in text
    assert "Installed app size: ● 219.43 MB (above the error level, 150 MB)" in text
    assert "Avg occupied memory: 4.04 GB" in text
    cells = [c.text for t in d.tables for row in t.rows for c in row.cells]
    assert "?" not in "".join(c for c in cells if "/" in c)  # request URLs: no query strings
    assert "client_id=" not in text


def test_docx_and_html_share_headlines(built: ReportContext, html: str) -> None:
    from ios_perf.reports.headlines import build_headlines

    d = docx.Document(str(_dir(built) / "summary.docx"))
    text = "\n".join(p.text for p in d.paragraphs)
    for section in build_headlines(built).values():
        for h in section:
            if h.value:
                assert h.value in text, h.label
                assert h.value.replace("&", "&amp;") in html, h.label


def test_comparison_section(built: ReportContext, tmp_path: Path) -> None:
    import shutil

    other = tmp_path / "other"
    shutil.copytree(_dir(built), other)
    ctx = build_reports(other, _dir(built), docx=False)
    assert ctx.comparison
    assert all(r.verdict in ("same", "not_comparable") for r in ctx.comparison)
    assert 'id="comparison"' in (other / "report.html").read_text(encoding="utf-8")


def test_every_metric_section_has_its_chart(html: str) -> None:
    for chart in ("fps", "memory", "cpu", "devmem", "temp", "battery", "disk", "network"):
        assert f'id="chart-{chart}"' in html, chart
    assert "Not measured" in html[html.index("Energy impact (avg)") :][:2000]  # no gauge in BS
    data = json.loads(html.split('id="report-data">', 1)[1].split("</script>", 1)[0])
    assert len(data["requests"]) == 279
    assert sum(r["f"] for r in data["requests"]) == 15
