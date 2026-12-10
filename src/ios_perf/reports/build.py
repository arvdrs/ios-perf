"""Build the report files of a result package from its saved data."""

from __future__ import annotations

import logging
from pathlib import Path

from ios_perf.model import Threshold
from ios_perf.reports.context import ReportContext, build_context
from ios_perf.reports.html import FILENAME as HTML_FILE
from ios_perf.reports.html import write_html
from ios_perf.reports.result_json import write_result

log = logging.getLogger(__name__)

DOCX_FILE = "summary.docx"


def build_reports(
    results_dir: Path,
    baseline_dir: Path | None = None,
    docx: bool = True,
    thresholds: dict[str, Threshold] | None = None,
) -> ReportContext:
    """Re-run the analysis on a result package and write report.html (+ summary.docx).

    result.json is rewritten too, so its audits and step metrics match the reports.
    ``thresholds`` (e.g. from a config file) replace the ones stored in result.json.
    """
    ctx = build_context(results_dir, baseline_dir, thresholds)
    ctx.result.artifacts.html = HTML_FILE
    write_html(ctx, results_dir)
    if docx:
        from ios_perf.reports.docx_summary import write_docx

        write_docx(ctx, results_dir / DOCX_FILE)
        ctx.result.artifacts.docx = DOCX_FILE
    write_result(ctx.result, results_dir)
    log.info("report written to %s", results_dir / HTML_FILE)
    return ctx
