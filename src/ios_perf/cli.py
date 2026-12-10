"""Command-line interface (Typer). Device commands (doctor, run, step, stop) arrive in M3-M5."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated

import typer

from ios_perf import __version__
from ios_perf.config import ConfigError, load_config

app = typer.Typer(
    name="ios-perf",
    help="iOS client-side performance testing on a real iPhone.",
    no_args_is_help=True,
    add_completion=False,
)
log = logging.getLogger("ios_perf")


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging.")] = False,
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show version.")
    ] = False,
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s" if verbose else "%(message)s",
    )


@app.command("import-browserstack")
def import_browserstack_cmd(
    source: Annotated[
        Path, typer.Argument(exists=True, help="BrowserStack package folder or .zip.")
    ],
    out: Annotated[
        Path | None, typer.Option("--out", "-o", help="Output folder (default: under results/).")
    ] = None,
    config: Annotated[
        Path | None, typer.Option("--config", "-c", exists=True, help="YAML config file.")
    ] = None,
    report: Annotated[
        bool, typer.Option("--report/--no-report", help="Build report.html and summary.docx.")
    ] = True,
) -> None:
    """Convert a BrowserStack App Performance package into an ios-perf result package."""
    from ios_perf.importers.browserstack import BrowserStackImportError, import_browserstack
    from ios_perf.reports.build import build_reports

    try:
        cfg = load_config(config)
        target = import_browserstack(source, out_dir=out, results_dir=cfg.results_dir)
        if report:
            build_reports(target, thresholds=cfg.thresholds if config else None)
    except (BrowserStackImportError, ConfigError) as exc:
        log.error("import failed: %s", exc)
        raise typer.Exit(code=1) from exc
    log.info("result package written to %s", target)


def _check_package(path: Path) -> None:
    if not (path / "result.json").is_file():
        log.error("%s is not a result package (no result.json)", path)
        raise typer.Exit(code=1)


@app.command("report")
def report_cmd(
    results_dir: Annotated[
        Path, typer.Argument(exists=True, file_okay=False, help="Result package folder.")
    ],
    baseline: Annotated[
        Path | None,
        typer.Option("--baseline", "-b", exists=True, file_okay=False, help="Baseline package."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", exists=True, help="YAML config (re-applies thresholds)."),
    ] = None,
    docx: Annotated[bool, typer.Option("--docx/--no-docx", help="Also write summary.docx.")] = True,
) -> None:
    """Rebuild report.html (and summary.docx) from a result package's saved data."""
    from ios_perf.reports.build import build_reports

    _check_package(results_dir)
    if baseline is not None:
        _check_package(baseline)
    try:
        cfg = load_config(config) if config else None
    except ConfigError as exc:
        log.error("%s", exc)
        raise typer.Exit(code=1) from exc
    build_reports(results_dir, baseline, docx=docx, thresholds=cfg.thresholds if cfg else None)


@app.command("compare")
def compare_cmd(
    baseline_dir: Annotated[
        Path, typer.Argument(exists=True, file_okay=False, help="Baseline (older build) package.")
    ],
    run_dir: Annotated[
        Path, typer.Argument(exists=True, file_okay=False, help="Run (newer build) package.")
    ],
    docx: Annotated[bool, typer.Option("--docx/--no-docx", help="Also write summary.docx.")] = True,
) -> None:
    """Compare two runs: rebuilds the second run's report with a comparison section."""
    from ios_perf.reports.build import build_reports
    from ios_perf.reports.context import fmt_num

    _check_package(baseline_dir)
    _check_package(run_dir)
    ctx = build_reports(run_dir, baseline_dir, docx=docx)
    for row in ctx.comparison:
        if row.verdict in ("better", "worse"):
            log.info(
                "%-26s %s -> %s  (%s)",
                row.name,
                fmt_num(row.baseline, 2, row.unit),
                fmt_num(row.run, 2, row.unit),
                row.verdict,
            )
