"""Write ``summary.docx``: the report's content as a Word document, in the report's order.

Sections follow ``report.html``: title and run line, App Size and Launch, Issues and Audits (Issues
Detected, Passed Audits, Not Measured), Test Results (every metric section with the report's
headline numbers), Network Logs, Summary (Observations, How the test behaved), Results Against
Limits, Steps, the baseline comparison when there is one, App Errors, Diagnostic Logs, and last
Test Conditions and definitions (a window in the report, an appendix here).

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
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.table import Table
from docx.text.paragraph import Paragraph

from ios_perf.analysis.network import RequestRecord
from ios_perf.analysis.thresholds import AuditRow
from ios_perf.reports.context import (
    NOT_MEASURED,
    ReportContext,
    count,
    fmt_bytes,
    fmt_clock,
    fmt_num,
)
from ios_perf.reports.headlines import TITLES, Headline, availability_rows, build_headlines

_STATUS_WORD = {
    "pass": "Pass",
    "warn": "Warning",
    "fail": "Fail",
    "not_measured": "Not measured",
}
# The design language of report.html and the UI: slate text, one teal accent, status colours only
# where a value has a status, hairline rules instead of grids.
_INK = RGBColor(0x0F, 0x17, 0x2A)
_INK_2 = RGBColor(0x47, 0x55, 0x69)
_TEAL = RGBColor(0x0F, 0x76, 0x6E)
_RED = RGBColor(0xB9, 0x1C, 0x1C)
_AMBER = RGBColor(0xB4, 0x53, 0x09)
_GREEN = RGBColor(0x15, 0x80, 0x3D)
_GREY = RGBColor(0x64, 0x74, 0x8B)
_RULE = "E2E8F0"  # row rules
_RULE_HEAD = "CBD5E1"  # under the header row
_FONT = "Calibri"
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
    run.font.color.rgb = _GREY
    return p


def _style(doc: DocumentType) -> None:
    """Calibri in slate, quiet headings (no Word blue), comfortable spacing."""
    normal = doc.styles["Normal"]
    normal.font.name = _FONT
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = _INK
    normal.paragraph_format.space_after = Pt(4)
    normal.paragraph_format.line_spacing = 1.15
    for name, size, colour, before, after in (
        ("Title", 24, _TEAL, 0, 2),
        ("Heading 1", 15, _INK, 20, 6),
        ("Heading 2", 11.5, _INK_2, 12, 4),
    ):
        st = doc.styles[name]
        st.font.name = _FONT
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.italic = False
        st.font.color.rgb = colour
        st.paragraph_format.space_before = Pt(before)
        st.paragraph_format.space_after = Pt(after)
        # Word's own heading fonts and the title's bottom rule are replaced by ours.
        rpr = st.element.get_or_add_rPr()
        fonts = rpr.find(qn("w:rFonts"))
        if fonts is not None:
            for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
                fonts.attrib.pop(qn(attr), None)
        ppr = st.element.get_or_add_pPr()
        border = ppr.find(qn("w:pBdr"))
        if border is not None:
            ppr.remove(border)
    doc.styles["Heading 1"].paragraph_format.keep_with_next = True


def _border(cell: object, edge: str, colour: str, size: int = 4) -> None:
    """A single line on one edge of a table cell (size in eighths of a point)."""
    tc_pr = cell._tc.get_or_add_tcPr()  # type: ignore[attr-defined]
    borders = tc_pr.find(qn("w:tcBorders"))
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    line = OxmlElement(f"w:{edge}")
    line.set(qn("w:val"), "single")
    line.set(qn("w:sz"), str(size))
    line.set(qn("w:color"), colour)
    borders.append(line)


def _no_table_borders(table: Table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        line = OxmlElement(f"w:{edge}")
        line.set(qn("w:val"), "nil")
        borders.append(line)
    tbl_pr.append(borders)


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
    _no_table_borders(table)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    if widths:
        table.autofit = False
        for column, w in zip(table.columns, widths, strict=True):
            column.width = Cm(w)
    for row_no, (row, texts) in enumerate(zip(table.rows, [header, *rows], strict=True)):
        row_cells = row.cells
        if widths:
            for cell, w in zip(row_cells, widths, strict=True):
                cell.width = Cm(w)
        is_head = row_no == 0
        for i, (cell, text) in enumerate(zip(row_cells, texts, strict=True)):
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(3)
            p.paragraph_format.space_after = Pt(3)
            run = p.add_run(text)
            run.font.size = Pt(size - 1.5 if is_head else size)
            if is_head:
                run.bold = True
                run.font.all_caps = True  # shown in capitals; the text itself stays as written
                run.font.color.rgb = _GREY
                _border(cell, "bottom", _RULE_HEAD, 6)
            else:
                _border(cell, "bottom", _RULE)
            if text == NOT_MEASURED:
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
    """One headline: "Label: value", coloured with a status dot above a limit, as in the report."""
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(2)
    p.add_run(f"{h.label}: ")
    a = audit.get(h.key) if h.key else None
    if h.value:
        value = p.add_run(h.value)
        value.bold = True
        if not h.measured:
            value.bold = False
            value.font.color.rgb = _GREY
        elif a is not None and a.status in ("fail", "warn"):
            value.text = f"● {h.value}"
            value.font.color.rgb = _STATUS_COLOUR[a.status]
            level = "error" if a.status == "fail" else "warning"
            limit = a.error if a.status == "fail" else a.warn
            p.add_run(f" (above the {level} level, {fmt_num(limit, 2, a.unit)})")
    if h.note:
        note = p.add_run(f" · {h.note}" if h.value else h.note)
        note.font.color.rgb = _GREY


def _section(
    doc: DocumentType,
    key: str,
    heads: dict[str, list[Headline]],
    audit: dict[str, AuditRow],
) -> None:
    doc.add_heading(TITLES[key], level=2)
    for h in heads.get(key, []):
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
    _style(doc)
    for section in doc.sections:
        section.left_margin = section.right_margin = Cm(2)
        section.top_margin = section.bottom_margin = Cm(1.8)

    # 1. Header
    doc.add_heading("Performance Summary", level=0)
    version = (f" {h.version}" + (f" ({h.build})" if h.build else "")) if h.version else ""
    title = doc.add_paragraph().add_run(f"{h.app}{version}")
    title.bold = True
    title.font.size = Pt(16)
    if h.bundle_id:
        _muted(doc, h.bundle_id)
    if h.source:
        _muted(doc, h.source)
    # The verdict and the audit counts, as on the report's cover.
    if counts["fail"]:
        verdict, colour = "Needs attention", _RED
    elif counts["warn"]:
        verdict, colour = "Review the warnings", _AMBER
    elif counts["pass"]:
        verdict, colour = "All measured checks passed", _GREEN
    else:
        verdict, colour = "Nothing could be judged", _AMBER
    verdict_p = doc.add_paragraph()
    verdict_p.paragraph_format.space_before = Pt(6)
    v = verdict_p.add_run(f"● {verdict}")
    v.bold = True
    v.font.color.rgb = colour
    tally = (
        f"{counts['fail']} failed · {counts['warn']} "
        f"{'warning' if counts['warn'] == 1 else 'warnings'} · {counts['pass']} passed · "
        f"{counts['not_measured']} not measured"
    )
    verdict_p.add_run(f"     {tally}").font.color.rgb = _INK_2
    facts = [
        ("Device", h.device or "Unknown device"),
        ("iOS", h.os_version or "Unknown"),
        ("Tested", h.date or "Unknown date"),
        ("Duration", h.duration),
        ("Test name", r.name),
        ("Mode", h.mode.capitalize()),
    ]
    grid = doc.add_table(rows=2, cols=len(facts))
    _no_table_borders(grid)
    for i, (label, value) in enumerate(facts):
        top, bottom = grid.rows[0].cells[i], grid.rows[1].cells[i]
        _border(top, "top", _RULE)
        lab = top.paragraphs[0].add_run(label)
        lab.font.size = Pt(8.5)
        lab.font.color.rgb = _GREY
        top.paragraphs[0].paragraph_format.space_before = Pt(6)
        top.paragraphs[0].paragraph_format.space_after = Pt(0)
        val = bottom.paragraphs[0].add_run(value)
        val.font.size = Pt(9.5)
        val.bold = True
    _muted(doc, h.tool).paragraph_format.space_before = Pt(6)

    # 2. App size and launch
    doc.add_heading("App Size and Launch", level=1)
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
            + (" (The imported report shows 0 / “<1 s” for it.)" if r.source else ""),
        )
    # 3. Issues and audits, right after the launch figures
    doc.add_heading("Issues and Audits", level=1)
    doc.add_heading(f"Issues Detected ({len(ctx.top_issues)})", level=2)
    if ctx.top_issues:
        for line in ctx.top_issues:
            doc.add_paragraph(line, style="List Number")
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

    # 4. The metric sections
    doc.add_heading("Test Results", level=1)
    _muted(doc, "Charts over time, synced to the run's video, are in report.html.")
    for key in ("frames", "memory", "cpu", "devmem", "temp"):
        _section(doc, key, heads, audit)
    # Battery drain only when measured (never on USB); Energy impact always.
    _section(doc, "battery" if ctx.battery_measured else "power", heads, audit)
    for hl in heads["energy"]:
        _stat(doc, hl, audit)
    for key in ("disk", "net_data"):
        _section(doc, key, heads, audit)

    # 5. Network logs
    doc.add_heading("Network Logs", level=1)
    for hl in heads["network"]:
        _stat(doc, hl, audit)
    _bullets(doc, ctx.network_text)
    n = ctx.network
    if n is not None and n.summary.requests:
        if n.slowest:
            doc.add_heading(f"Slowest {count(min(_TOP, len(n.slowest)), 'request')}", level=2)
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

    # 6. Summary: the observations
    doc.add_heading("Summary", level=1)
    doc.add_heading("Observations", level=2)
    _bullets(doc, ctx.conclusion)
    doc.add_heading("How the test behaved", level=2)
    _bullets(doc, ctx.behaviour)

    # 7. Results against limits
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

    # 8. Steps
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
            + (" (the imported report has no steps)" if r.source else "")
            + ". Mark steps with “ios-perf step <name>” to get per-step results."
        )

    # 9. Comparison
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
    # 10. App errors, a section of their own
    d = ctx.diagnostics
    doc.add_heading("App Errors", level=1)
    if d.app_errors:
        _muted(doc, "Error lines the app wrote to the device log, each message counted once.")
        _table(
            doc,
            ["Message", "Count", "First at"],
            [[e.message[:200], str(e.count), fmt_clock(e.first_s)] for e in d.app_errors[:_TOP]],
            numeric={1, 2},
            size=8,
            widths=[12.5, 2, 2.5],
        )
    elif r.availability.syslog:
        doc.add_paragraph("The app wrote no error lines to the device log.")
    else:
        _muted(doc, "Not collected: the device log was off for this run.")

    # 11. Diagnostic logs
    doc.add_heading("Diagnostic Logs", level=1)
    _bullets(doc, ctx.diagnostics_text)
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

    # 12. Test conditions and definitions: a window in the report, an appendix here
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
    for term, text in ctx.metric_definitions:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(3)
        p.add_run(f"{term}: ").bold = True
        p.add_run(text)

    return doc


def write_docx(ctx: ReportContext, path: Path) -> Path:
    build_docx(ctx).save(str(path))
    return path
