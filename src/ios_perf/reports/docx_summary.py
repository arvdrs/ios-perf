"""Write ``summary.docx``: the report's content as a Word document, in the report's order.

Sections follow ``report.html``: title and run line, Conclusion (Issues Detected, Passed Audits,
Not Measured, Summary, How the test behaved), Results Against Limits, Steps, Test Results (app size,
launch, and every metric section with the report's headline numbers), Network Logs, Diagnostic
Logs, Test Conditions and definitions, and the baseline comparison when there is one.

Headline numbers come from :mod:`ios_perf.reports.headlines` and wording from
:mod:`ios_perf.reports.narrative`, the same as the HTML, so the two files agree. Charts and the
video are only in ``report.html``.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from docx import Document
from docx.document import Document as DocumentType
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt, RGBColor
from docx.table import Table
from docx.text.paragraph import Paragraph

from ios_perf.analysis.network import RequestRecord
from ios_perf.analysis.thresholds import AuditRow
from ios_perf.reports.context import NOT_MEASURED, ReportContext, fmt_bytes, fmt_clock, fmt_num
from ios_perf.reports.headlines import TITLES, Headline, availability_rows, build_headlines

_STATUS_WORD = {
    "pass": "Pass",
    "warn": "Warning",
    "fail": "Fail",
    "not_measured": "Not measured",
}
_RED = RGBColor(0xC6, 0x28, 0x28)
_AMBER = RGBColor(0xA8, 0x60, 0x00)
_GREEN = RGBColor(0x2E, 0x7D, 0x32)
_GREY = RGBColor(0x75, 0x75, 0x75)
_STATUS_COLOUR = {"fail": _RED, "warn": _AMBER, "pass": _GREEN, "not_measured": _GREY}

#: Rows kept in the request and error tables (the full lists are in report.html).
_TOP = 10


# --------------------------------------------------------------------------- building blocks


def _bullets(doc: DocumentType, lines: list[str]) -> None:
    for line in lines:
        doc.add_paragraph(line, style="List Bullet")


def _muted(doc: DocumentType, text: str) -> Paragraph:
    p = doc.add_paragraph()
    run = p.add_run(text)
    run.italic = True
    run.font.color.rgb = _GREY
    return p


def _table(
    doc: DocumentType,
    header: list[str],
    rows: list[list[str]],
    numeric: set[int] | None = None,
    size: float = 9,
    widths: list[float] | None = None,
) -> Table:
    """A grid table; ``numeric`` columns are right-aligned; "Not measured" cells are grey.

    ``widths`` are column widths in cm (the page has 17 cm between the margins).
    """
    numeric = numeric or set()
    table: Table = doc.add_table(rows=len(rows) + 1, cols=len(header))
    table.style = "Light Grid Accent 1"
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    if widths:
        table.autofit = False
        for column, w in zip(table.columns, widths, strict=True):
            column.width = Cm(w)
    for row, texts in zip(table.rows, [header, *rows], strict=True):
        row_cells = row.cells
        if widths:
            for cell, w in zip(row_cells, widths, strict=True):
                cell.width = Cm(w)
        for i, (cell, text) in enumerate(zip(row_cells, texts, strict=True)):
            p = cell.paragraphs[0]
            run = p.add_run(text)
            run.font.size = Pt(size)
            if text == NOT_MEASURED:
                run.italic = True
                run.font.color.rgb = _GREY
            if i in numeric:
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    # Keep a short table on one page (its rows stay with the next one).
    if len(rows) <= 15:
        for row in table.rows[:-1]:
            for cell in row.cells:
                for p in cell.paragraphs:
                    p.paragraph_format.keep_with_next = True
    doc.add_paragraph()
    return table


def _colour_status(table: Table, col: int, statuses: list[str]) -> None:
    for row, status in zip(table.rows[1:], statuses, strict=True):
        run = row.cells[col].paragraphs[0].runs[-1]
        run.bold = True
        run.font.color.rgb = _STATUS_COLOUR[status]


def _stat(doc: DocumentType, h: Headline, audit: dict[str, AuditRow]) -> None:
    """One headline: "Label: value", coloured with ▲ above a limit, as in the report."""
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(2)
    p.add_run(f"{h.label}: ")
    a = audit.get(h.key) if h.key else None
    if h.value:
        value = p.add_run(h.value)
        value.bold = True
        if not h.measured:
            value.bold = False
            value.italic = True
            value.font.color.rgb = _GREY
        elif a is not None and a.status in ("fail", "warn"):
            value.text = f"▲ {h.value}"
            value.font.color.rgb = _STATUS_COLOUR[a.status]
            level = "error" if a.status == "fail" else "warning"
            limit = a.error if a.status == "fail" else a.warn
            p.add_run(f" (above the {level} level, {fmt_num(limit, 2, a.unit)})")
    if h.note:
        note = p.add_run(f" — {h.note}" if h.value else h.note)
        note.font.color.rgb = _GREY


def _section(
    doc: DocumentType,
    key: str,
    heads: dict[str, list[Headline]],
    audit: dict[str, AuditRow],
) -> None:
    doc.add_heading(TITLES[key], level=2)
    for h in heads[key]:
        _stat(doc, h, audit)


def _short_url(url: str) -> str:
    """Host and path, never the query string (it can carry tokens)."""
    parts = urlsplit(url)
    return f"{parts.hostname}{parts.path or '/'}" if parts.hostname else url.split("?")[0]


def _request_table(doc: DocumentType, records: list[RequestRecord]) -> None:
    _table(
        doc,
        ["Method", "Request", "Status", "Duration", "Size"],
        [
            [
                q.method,
                _short_url(q.url),
                "No response" if not q.status else str(q.status),
                fmt_num(q.time_ms, 0, "ms"),
                fmt_bytes(q.response_bytes),
            ]
            for q in records
        ],
        numeric={2, 3, 4},
        size=8,
        widths=[1.5, 9.6, 1.8, 2.1, 2.0],
    )


def _limit_line(a: AuditRow) -> str:
    value = fmt_num(a.value, 2, a.unit)
    if a.status == "not_measured":
        return f"{a.name}: not measured."
    if a.status == "pass":
        used = "" if a.pct_of_limit is None else f"; uses {a.pct_of_limit:.0f} % of it"
        return f"{a.name}: {value}, within the warning level ({fmt_num(a.warn, 2, a.unit)}){used}."
    level, limit = ("error", a.error) if a.status == "fail" else ("warning", a.warn)
    return f"{a.name}: {value}, above the {level} level ({fmt_num(limit, 2, a.unit)})."


def _yes_no(v: bool | None, yes: str = "Yes") -> str:
    return "Unknown" if v is None else yes if v else "No"


def _or_unknown(text: str) -> str:
    return text.replace(NOT_MEASURED, "Unknown")


# --------------------------------------------------------------------------- document


def build_docx(ctx: ReportContext) -> DocumentType:
    r = ctx.result
    rep = r.report
    h = ctx.header
    heads = build_headlines(ctx)
    audit = {a.key: a for a in ctx.audits}
    counts = ctx.counts

    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)
    for section in doc.sections:
        section.left_margin = section.right_margin = Cm(2)
        section.top_margin = section.bottom_margin = Cm(1.8)

    # 1. Header
    doc.add_heading("Performance Summary", level=0)
    version = (f" v{h.version}" + (f" ({h.build})" if h.build else "")) if h.version else ""
    title = doc.add_paragraph().add_run(f"{h.app}{version} • {h.device or 'Unknown device'}")
    title.bold = True
    title.font.size = Pt(14)
    meta = [
        h.bundle_id or "Unknown app",
        f"iOS {h.os_version or 'unknown'}",
        h.date or "Unknown date",
        f"Duration {h.duration}",
        h.mode.capitalize(),
        h.tool,
    ]
    _muted(doc, " • ".join(meta))
    if h.source:
        _muted(doc, h.source)

    # 2. Conclusion
    doc.add_heading("Conclusion", level=1)
    doc.add_heading(f"Issues Detected ({len(ctx.top_issues)})", level=2)
    if ctx.top_issues:
        for line in ctx.top_issues:
            p = doc.add_paragraph(style="List Bullet")
            p.add_run("▲ ").font.color.rgb = _RED
            p.add_run(line)
    else:
        doc.add_paragraph("No issues detected.")
    doc.add_heading(f"Passed Audits ({counts['pass']})", level=2)
    doc.add_paragraph("These measurements are within the recommended iOS limits.")
    passed = [a.name for a in ctx.audits if a.status == "pass"]
    doc.add_paragraph("Passed: " + (", ".join(passed) if passed else "none") + ".")
    if counts["not_measured"]:
        doc.add_heading(f"Not Measured ({counts['not_measured']})", level=2)
        doc.add_paragraph(
            "No data for these in this run, so they are neither passed nor failed: "
            + ", ".join(a.name for a in ctx.audits if a.status == "not_measured")
            + "."
        )
    doc.add_heading("Summary", level=2)
    _bullets(doc, ctx.conclusion)
    doc.add_heading("How the test behaved", level=2)
    _bullets(doc, ctx.behaviour)

    # 3. Results against limits
    doc.add_heading("Results Against Limits", level=1)
    table = _table(
        doc,
        ["Metric", "Value", "Warning", "Error", "Status"],
        [
            [
                a.name,
                fmt_num(a.value, 2, a.unit),
                f"> {fmt_num(a.warn, 2, a.unit)}",
                f"> {fmt_num(a.error, 2, a.unit)}",
                _STATUS_WORD[a.status],
            ]
            for a in ctx.audits
        ],
        numeric={1, 2, 3},
        widths=[4.6, 3.1, 3.1, 3.1, 3.1],
    )
    _colour_status(table, 4, [a.status for a in ctx.audits])
    _bullets(doc, [_limit_line(a) for a in ctx.audits])

    # 4. Steps
    doc.add_heading("Steps", level=1)
    if ctx.steps:

        def cell(text: str) -> str:  # the steps table is narrow: "–" stands for not measured
            return "–" if NOT_MEASURED in text else text

        _table(
            doc,
            [
                "Step",
                "Start",
                "Duration",
                "CPU p90",
                "Mem peak",
                "FPS (active)",
                "Slow frames",
                "Frozen / hangs",
                "Down / up KB",
                "Energy avg",
                "Requests",
                "Load time",
            ],
            [
                [
                    s.name,
                    fmt_clock(s.startS),
                    cell(fmt_clock(None if s.durationMs is None else s.durationMs / 1000)),
                    cell(fmt_num(s.cpuP90, 1, "%")),
                    cell(fmt_num(s.memPeakMb, 1, "MB")),
                    cell(fmt_num(s.fpsActiveAvg, 1)),
                    cell(fmt_num(s.slowFramePct, 2, "%")),
                    "–" if s.frozenFrames is None else f"{s.frozenFrames} / {s.hangs or 0}",
                    f"{cell(fmt_num(s.netRxKb, 1))} / {cell(fmt_num(s.netTxKb, 1))}",
                    cell(fmt_num(s.energyAvg, 0)),
                    cell(fmt_num(s.requests, 0)),
                    cell(fmt_num(s.loadTimeMs, 0, "ms")),
                ]
                for s in ctx.steps
            ],
            numeric=set(range(1, 12)),
            size=7.5,
            widths=[1.8, 1.1, 1.4, 1.5, 1.5, 1.3, 1.3, 1.4, 1.9, 1.3, 1.5, 1.2],
        )
        _muted(doc, "– = not measured.")
    else:
        doc.add_paragraph(
            "No steps were marked in this run"
            + (" (BrowserStack does not record steps)" if r.source else "")
            + ". Mark steps with “ios-perf step <name>” to get per-step results."
        )

    # 5-6. App size, launch and the metric sections
    doc.add_heading("Test Results", level=1)
    _muted(doc, "Charts over time, synced to the run's video, are in report.html.")
    _section(doc, "app_size", heads, audit)
    _section(doc, "launch", heads, audit)
    st = rep.app_startup_time
    launches = [("Cold", i, v) for i, v in enumerate(st.cold.samplesMs, 1)] + [
        ("Warm", i, v) for i, v in enumerate(st.warm.samplesMs, 1)
    ]
    if launches:
        _table(
            doc,
            ["Launch", "Start type", "Load time"],
            [[f"#{i}", f"{kind} start", fmt_num(v, 0, "ms")] for kind, i, v in launches],
            numeric={2},
            widths=[3, 5, 3],
        )
        _muted(
            doc,
            f"Cold p90 {fmt_num(st.cold.p90, 0, 'ms')} over {len(st.cold.samplesMs)} launches · "
            f"warm p90 {fmt_num(st.warm.p90, 0, 'ms')} over {len(st.warm.samplesMs)}.",
        )
    else:
        _muted(
            doc,
            "Launch time was not captured in this run, so it is reported as not measured, "
            "not as 0 or a pass."
            + (" (BrowserStack's report shows 0 / “<1 s” for it.)" if r.source else ""),
        )
    for key in ("frames", "memory", "cpu", "devmem", "temp", "battery"):
        _section(doc, key, heads, audit)
    for hl in heads["energy"]:
        _stat(doc, hl, audit)
    for key in ("disk", "net_data"):
        _section(doc, key, heads, audit)

    # 7. Network logs
    doc.add_heading("Network Logs", level=1)
    for hl in heads["network"]:
        _stat(doc, hl, audit)
    _bullets(doc, ctx.network_text)
    n = ctx.network
    if n is not None and n.summary.requests:
        if n.slowest:
            doc.add_heading(f"Slowest {min(_TOP, len(n.slowest))} requests", level=2)
            _request_table(doc, n.slowest[:_TOP])
        if n.failures:
            doc.add_heading(f"Failed requests ({len(n.failures)})", level=2)
            _request_table(doc, n.failures[: _TOP * 2])
            if len(n.failures) > _TOP * 2:
                _muted(doc, f"First {_TOP * 2} shown; the full list is in report.html.")
        if n.hosts:
            doc.add_heading("Busiest hosts", level=2)
            _table(
                doc,
                ["Host", "Requests", "Failed", "Data", "Avg response"],
                [
                    [
                        hs.host,
                        fmt_num(hs.requests, 0),
                        fmt_num(hs.failed, 0),
                        fmt_num(hs.response_kb, 1, "KB"),
                        fmt_num(hs.avg_ms, 0, "ms"),
                    ]
                    for hs in n.hosts[:_TOP]
                ],
                numeric={1, 2, 3, 4},
                size=8.5,
                widths=[7, 2.2, 2, 3, 2.8],
            )
        _muted(doc, "URLs are shown without query strings, which can carry tokens.")

    # 8. Diagnostic logs
    doc.add_heading("Diagnostic Logs", level=1)
    _bullets(doc, ctx.diagnostics_text)
    d = ctx.diagnostics
    if d.app_errors:
        doc.add_heading("App errors (deduplicated)", level=2)
        _table(
            doc,
            ["Message", "Count", "First at"],
            [[e.message[:200], str(e.count), fmt_clock(e.first_s)] for e in d.app_errors[:_TOP]],
            numeric={1, 2},
            size=8,
            widths=[12.5, 2, 2.5],
        )
    if d.top_errors:
        doc.add_heading("Most repeated errors, all processes", level=2)
        _table(
            doc,
            ["Process", "Message", "Count", "First at"],
            [
                [e.process, e.message[:160], str(e.count), fmt_clock(e.first_s)]
                for e in d.top_errors[:_TOP]
            ],
            numeric={2, 3},
            size=8,
            widths=[3.2, 9.5, 2, 2.3],
        )
    doc.add_heading("Crash reports", level=2)
    if d.crash_reports:
        _table(
            doc,
            ["File", "Size"],
            [[c.name, fmt_bytes(c.size_bytes)] for c in d.crash_reports],
            numeric={1},
            widths=[13, 4],
        )
    elif r.availability.crashlogs:
        doc.add_paragraph("None found.")
    else:
        _muted(doc, "Not collected.")

    # 9. Test conditions and definitions
    doc.add_heading("Test Conditions", level=1)
    cond = r.conditions
    dev = r.device
    temps = f"{fmt_num(cond.tempStartC, 1, '°C')} → {fmt_num(cond.tempEndC, 1, '°C')}"
    _table(
        doc,
        ["Condition", "Value"],
        [
            ["Device", (dev.name or "Unknown") + (f" ({dev.model})" if dev.model else "")],
            ["iOS", dev.osVersion or "Unknown"],
            ["Chip", dev.cpu or "Unknown"],
            ["RAM", _or_unknown(fmt_num(dev.ramMb, 0, "MB"))],
            ["Resolution", dev.resolution or "Unknown"],
            ["Charging", _yes_no(cond.charging, "Yes: battery figures are not valid")],
            ["Temperature", _or_unknown(temps)],
            ["Network", cond.network or "Unknown"],
            ["HTTP proxy", _yes_no(cond.proxy, "Yes (HAR captured)")],
            ["CPU normalization", rep.cpu.normalization or "Unknown"],
            ["Run name", r.name],
        ],
        widths=[4.5, 12.5],
    )
    doc.add_heading("Data captured", level=2)
    _table(
        doc,
        ["Data", "Available"],
        [
            [label, "Estimated" if v == "estimated" else "Yes" if v else "No"]
            for label, v in availability_rows(ctx)
        ],
        widths=[6, 4],
    )
    doc.add_heading("Metric definitions", level=2)
    for term, text in ctx.definitions:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(3)
        p.add_run(f"{term}: ").bold = True
        p.add_run(text)

    # 10. Comparison
    if ctx.comparison:
        doc.add_heading("Comparison with Baseline", level=1)
        doc.add_paragraph(f"Baseline: {ctx.baseline_name}")
        _table(
            doc,
            ["Metric", "Baseline", "This run", "Change", "Verdict"],
            [
                [
                    row.name,
                    fmt_num(row.baseline, 2, row.unit),
                    fmt_num(row.run, 2, row.unit),
                    "–" if row.delta_pct is None else f"{row.delta_pct:+.1f} %",
                    row.verdict.replace("_", " ").capitalize(),
                ]
                for row in ctx.comparison
            ],
            numeric={1, 2, 3},
            widths=[5.5, 3, 3, 2.5, 3],
        )
    return doc


def write_docx(ctx: ReportContext, path: Path) -> Path:
    build_docx(ctx).save(str(path))
    return path
