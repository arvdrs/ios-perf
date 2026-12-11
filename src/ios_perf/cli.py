"""Command-line interface (Typer). Device commands run, step and stop arrive in M4-M5."""

from __future__ import annotations

import logging
from datetime import datetime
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


@app.command("doctor")
def doctor_cmd(
    udid: Annotated[
        str | None,
        typer.Option("--udid", envvar="IOS_PERF_UDID", help="Device to check (when several)."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
    pair: Annotated[
        bool, typer.Option("--pair", help="Pair if needed (shows Trust on the iPhone).")
    ] = False,
    mount_ddi: Annotated[
        bool,
        typer.Option(
            "--mount-ddi",
            help="Mount the Developer Disk Image if developer services need it (needs Internet).",
        ),
    ] = False,
) -> None:
    """Check that this computer and the iPhone are ready for a run (exit 1 if anything FAILs)."""
    import asyncio
    import json

    from ios_perf.device.setup import LiveProbe
    from ios_perf.doctor import DoctorOptions, render_text, run_doctor

    if not log.isEnabledFor(logging.DEBUG):
        logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)
    options = DoctorOptions(udid=udid, pair=pair, mount_ddi=mount_ddi)
    try:
        report = asyncio.run(run_doctor(LiveProbe(), options))
    except KeyboardInterrupt:
        log.error("interrupted")
        raise typer.Exit(code=130) from None
    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2))
    else:
        typer.echo(render_text(report, style=typer.style))
    if not report.ok:
        raise typer.Exit(code=1)


@app.command("run")
def run_cmd(
    app_id: Annotated[str, typer.Option("--app", "-a", help="Bundle ID of the app under test.")],
    name: Annotated[str, typer.Option("--name", "-n", help="Run name, e.g. the build.")],
    duration: Annotated[
        float | None,
        typer.Option("--duration", "-d", min=1, help="Stop after this many seconds."),
    ] = None,
    udid: Annotated[
        str | None,
        typer.Option("--udid", envvar="IOS_PERF_UDID", help="Device to use (when several)."),
    ] = None,
    out: Annotated[
        Path | None, typer.Option("--out", "-o", help="Output folder (default: under results/).")
    ] = None,
    config: Annotated[
        Path | None, typer.Option("--config", "-c", exists=True, help="YAML config file.")
    ] = None,
    launch: Annotated[
        bool, typer.Option("--launch/--no-launch", help="Launch the app if it is not running.")
    ] = True,
    report: Annotated[
        bool, typer.Option("--report/--no-report", help="Build report.html and summary.docx.")
    ] = True,
) -> None:
    """Record a manual session: use the app on the iPhone, press Ctrl+C to stop."""
    import asyncio
    import signal

    from ios_perf.device.types import DeviceError
    from ios_perf.session.capture import CaptureError, CaptureOptions, record
    from ios_perf.session.package import output_name, write_package

    if not log.isEnabledFor(logging.DEBUG):
        logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)
    try:
        cfg = load_config(config)
    except ConfigError as exc:
        log.error("%s", exc)
        raise typer.Exit(code=1) from exc

    def out_dir_for(_state: object, _app: object, start: datetime) -> Path:
        return out or cfg.results_dir / output_name(app_id, name, start)

    def ready(_capture: object, folder: Path) -> None:
        until = f"for {duration:.0f} s" if duration else "until you press Ctrl+C"
        log.info("recording to %s %s", folder, until)

    async def main() -> tuple[object, Path]:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        def first_signal() -> None:
            log.info("stopping…  (Ctrl+C again to force)")
            stop.set()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.remove_signal_handler(sig)

        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, first_signal)
        options = CaptureOptions(bundle_id=app_id, udid=udid, duration_s=duration, launch=launch)
        return await record(options, stop, out_dir_for, ready)

    try:
        capture, folder = asyncio.run(main())
    except (CaptureError, DeviceError) as exc:
        log.error("run failed: %s", exc)
        raise typer.Exit(code=1) from exc
    except KeyboardInterrupt:
        log.error("forced stop: partial timeseries.csv may be in the results folder")
        raise typer.Exit(code=130) from None
    write_package(
        capture,  # type: ignore[arg-type]
        folder,
        name,
        cfg.memory_growth_window_s,
        cfg.thresholds,
        reports=report,
    )
    log.info("result package written to %s", folder)
