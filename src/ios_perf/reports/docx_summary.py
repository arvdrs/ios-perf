"""Write ``summary.docx``: the narrative summary, laid out like BrowserStack's summary.docx.

Sections: title and run line, Conclusion, Test results (per metric), Analysis (limits, how the
test behaved, diagnostics), Steps, Test conditions and definitions, and the baseline comparison
when there is one. All wording comes from :mod:`ios_perf.reports.narrative` via the context.
"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.document import Document as DocumentType
from docx.shared import Pt

from ios_perf.reports.context import ReportContext, fmt_clock, fmt_num
from ios_perf.reports.narrative import energy_lines

_STATUS_WORD = {
    "pass": "Pass",
    "warn": "Warning",
    "fail": "Fail",
    "not_measured": "Not measured",
}


def _bullets(doc: DocumentType, lines: list[str]) -> None:
    for line in lines:
        doc.add_paragraph(line, style="List Bullet")


def _table(doc: DocumentType, header: list[str], rows: list[list[str]]) -> None:
    table = doc.add_table(rows=1, cols=len(header))
    table.style = "Light Grid Accent 1"
    for cell, text in zip(table.rows[0].cells, header, strict=True):
        cell.text = text
    for row in rows:
        cells = table.add_row().cells
        for cell, text in zip(cells, row, strict=True):
            cell.text = text


def _limit_line(name: str, value: str, status: str, warn: str) -> str:
    if status == "not_measured":
        return f"{name}: not measured."
    if status == "pass":
        return f"{name}: {value}, within the warning level ({warn})."
    level = "error" if status == "fail" else "warning"
    return f"{name}: {value}, above the {level} level."


def build_docx(ctx: ReportContext) -> DocumentType:
    r = ctx.result
    rep = r.report
    h = ctx.header
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)

    doc.add_heading("Performance Summary", level=0)
    title = h.app + (f" v{h.version}" if h.version else "") + (f" • {h.device}" if h.device else "")
    doc.add_paragraph(title)
    run_line = [f"iOS {h.os_version}" if h.os_version else None, h.date, f"duration {h.duration}"]
    doc.add_paragraph(" • ".join(x for x in run_line if x))
    if h.source:
        doc.add_paragraph(h.source)

    # Conclusion
    doc.add_heading("Conclusion", level=1)
    c = ctx.counts
    doc.add_paragraph(
        f"Passed {c['pass']}, warnings {c['warn']}, failed {c['fail']}, "
        f"not measured {c['not_measured']}."
    )
    _bullets(doc, ctx.conclusion)
    if ctx.top_issues:
        doc.add_heading("Top issues", level=2)
        _bullets(doc, ctx.top_issues[:8])

    # Test results
    doc.add_heading("Test results", level=1)
    sections: list[tuple[str, list[str]]] = [
        ("App Size", [f"Installed app size: {fmt_num(rep.app_size.installedMb, 2, 'MB')}"]),
        (
            "App Launch Time",
            [
                f"Cold start p50: {fmt_num(rep.app_startup_time.cold.p50, 0, 'ms')}, "
                f"p90: {fmt_num(rep.app_startup_time.cold.p90, 0, 'ms')} "
                f"({len(rep.app_startup_time.cold.samplesMs)} launches)",
                f"Warm start p50: {fmt_num(rep.app_startup_time.warm.p50, 0, 'ms')}, "
                f"p90: {fmt_num(rep.app_startup_time.warm.p90, 0, 'ms')} "
                f"({len(rep.app_startup_time.warm.samplesMs)} launches)",
            ],
        ),
        (
            "UI Rendering",
            [
                f"FPS while active: {fmt_num(rep.frames.fpsActive.avg, 1)} average "
                f"(p10 {fmt_num(rep.frames.fpsActive.p10, 0)})",
                f"FPS including idle seconds: {fmt_num(rep.frames.fpsAll.avg, 1)}",
                f"Active / idle seconds: {fmt_num(rep.frames.activeSeconds, 0)} / "
                f"{fmt_num(rep.frames.idleSeconds, 0)}",
                f"Slow frames: {fmt_num(rep.frames.slowFramePct, 2, '%')}",
                f"Frozen frames: {fmt_num(rep.frames.frozenFrames, 0)} "
                f"({fmt_num(rep.frames.frozenFramePct, 3, '%')}); hangs: "
                f"{fmt_num(rep.frames.hangs, 0)}; while dragging for "
                f"{fmt_num(rep.frames.dragSeconds, 1, 's')}",
            ],
        ),
        (
            "Memory Usage (physFootprint)",
            [
                f"Average: {fmt_num(rep.memory.footprintMb.avg, 2, 'MB')}",
                f"Peak: {fmt_num(rep.memory.footprintMb.max, 2, 'MB')}",
                f"Growth: {fmt_num(rep.memory.growth.pct, 0, '%')}",
            ]
            + (
                [
                    f"BrowserStack “Memory Used” (anonymous): average "
                    f"{fmt_num(rep.memory.memoryUsageMb.avg, 2, 'MB')}, "
                    f"peak {fmt_num(rep.memory.memoryUsageMb.max, 2, 'MB')}"
                ]
                if rep.memory.memoryUsageMb.avg is not None
                else []
            ),
        ),
        (
            "CPU Usage",
            [
                f"Average: {fmt_num(rep.cpu.avg, 2, '%')}, p90: {fmt_num(rep.cpu.p90, 2, '%')}, "
                f"max: {fmt_num(rep.cpu.max, 2, '%')}",
                f"Normalization: {rep.cpu.normalization}",
            ],
        ),
        (
            "Device Memory",
            [
                f"Average in use: {fmt_num(rep.device_memory.usedMb.avg, 0, 'MB')}",
                f"Total: {fmt_num(rep.device_memory.totalMb, 0, 'MB')}",
            ],
        ),
        ("Temperature", [f"Maximum: {fmt_num(rep.thermal.maxC, 1, '°C')}"]),
        (
            "Battery",
            [
                f"Consumed: {fmt_num(rep.battery.consumedMah, 2, 'mAh')} "
                f"({fmt_num(rep.battery.consumedPct, 2, '%')})"
                + (" — estimated app share" if rep.battery.appShareEstimated else ""),
                *energy_lines(rep.energy),
            ],
        ),
        (
            "Disk Usage",
            [
                f"Read: {fmt_num(rep.disk_io.readMbTotal, 2, 'MB')}",
                f"Written: {fmt_num(rep.disk_io.writeMbTotal, 2, 'MB')}",
            ],
        ),
        (
            "Network",
            [
                f"Downloaded: {fmt_num(rep.network.rxKbTotal, 2, 'KB')}, "
                f"uploaded: {fmt_num(rep.network.txKbTotal, 2, 'KB')}",
                f"Requests: {fmt_num(rep.network.requests, 0)}, "
                f"failed: {fmt_num(rep.network.failed, 0)}",
                f"Response time: average {fmt_num(rep.network.avgResponseMs, 0, 'ms')}, "
                f"p95 {fmt_num(rep.network.p95ResponseMs, 0, 'ms')}",
            ],
        ),
    ]
    for heading, lines in sections:
        doc.add_heading(heading, level=2)
        for line in lines:
            doc.add_paragraph(line)

    # Analysis
    doc.add_heading("Analysis", level=1)
    doc.add_heading("Results against the limits", level=2)
    _table(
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
    )
    _bullets(
        doc,
        [
            _limit_line(a.name, fmt_num(a.value, 2, a.unit), a.status, fmt_num(a.warn, 2, a.unit))
            for a in ctx.audits
        ],
    )
    doc.add_heading("How the test behaved", level=2)
    _bullets(doc, ctx.behaviour)
    doc.add_heading("Network findings", level=2)
    _bullets(doc, ctx.network_text)
    doc.add_heading("Diagnostics findings", level=2)
    _bullets(doc, ctx.diagnostics_text)
    for e in ctx.diagnostics.app_errors[:5]:
        doc.add_paragraph(
            f"Error from {ctx.header.app}: “{e.message[:100]}” appears {e.count} time(s)"
            f" (first at {fmt_clock(e.first_s)}).",
            style="List Bullet",
        )

    # Steps
    doc.add_heading("Steps", level=1)
    if ctx.steps:
        _table(
            doc,
            ["Step", "Start", "Duration", "CPU p90", "Mem peak", "FPS active", "Requests"],
            [
                [
                    s.name,
                    fmt_clock(s.startS),
                    fmt_clock(s.durationMs / 1000) if s.durationMs is not None else "Not measured",
                    fmt_num(s.cpuP90, 2, "%"),
                    fmt_num(s.memPeakMb, 1, "MB"),
                    fmt_num(s.fpsActiveAvg, 1),
                    fmt_num(s.requests, 0),
                ]
                for s in ctx.steps
            ],
        )
    else:
        doc.add_paragraph("No steps were marked in this run.")

    # Comparison
    if ctx.comparison:
        doc.add_heading("Comparison with baseline", level=1)
        doc.add_paragraph(f"Baseline: {ctx.baseline_name}")
        _table(
            doc,
            ["Metric", "Baseline", "This run", "Change %", "Verdict"],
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
        )

    # Conditions and definitions
    doc.add_heading("Test conditions and definitions", level=1)
    cond = r.conditions
    _bullets(
        doc,
        [
            f"Device: {r.device.name or 'Unknown'}, iOS {r.device.osVersion or 'unknown'}, "
            f"{r.device.cpu or 'unknown chip'}",
            "Charging: "
            + ("unknown" if cond.charging is None else "yes" if cond.charging else "no"),
            f"Run name: {r.name}; tool: {h.tool}",
        ],
    )
    for term, text in ctx.definitions:
        p = doc.add_paragraph()
        p.add_run(f"{term}: ").bold = True
        p.add_run(text)
    return doc


def write_docx(ctx: ReportContext, path: Path) -> Path:
    build_docx(ctx).save(str(path))
    return path
