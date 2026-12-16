"""Command-line interface (Typer). Device commands run, step and stop arrive in M4-M5."""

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
    name: Annotated[str, typer.Option("--name", "-n", help="Run name, e.g. the build.")],
    app_id: Annotated[
        str | None,
        typer.Option("--app", "-a", help="Bundle ID of the app (or `app:` in the journey)."),
    ] = None,
    journey: Annotated[
        Path | None,
        typer.Option("--journey", "-j", exists=True, help="YAML with the expected steps."),
    ] = None,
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
    launches: Annotated[
        int,
        typer.Option(
            "--launches",
            "-l",
            min=0,
            max=20,
            help="Cold and warm launches to time before recording (0 skips launch timing).",
        ),
    ] = 5,
    background_app: Annotated[
        str,
        typer.Option(
            "--background-app", help="App opened to send the app to the background (warm launch)."
        ),
    ] = "com.apple.Preferences",
    syslog: Annotated[
        bool, typer.Option("--syslog/--no-syslog", help="Save the app's device log lines.")
    ] = True,
    video: Annotated[
        bool, typer.Option("--video/--no-video", help="Record the screen to video.mp4 (ffmpeg).")
    ] = True,
    crashlogs: Annotated[
        bool, typer.Option("--crashlogs/--no-crashlogs", help="Pull the app's new crash reports.")
    ] = True,
    har: Annotated[
        bool,
        typer.Option("--har/--no-har", help="Run the mitmproxy HAR proxy (phone proxy needed)."),
    ] = True,
    har_port: Annotated[
        int, typer.Option("--har-port", min=1, max=65535, help="Port of the HAR proxy.")
    ] = 8080,
    report: Annotated[
        bool, typer.Option("--report/--no-report", help="Build report.html and summary.docx.")
    ] = True,
    emit_events: Annotated[
        bool,
        typer.Option("--events", hidden=True, help="JSON progress lines on stdout (for the UI)."),
    ] = False,
) -> None:
    """Record a manual session. Mark steps here or with `ios-perf step`; stop with Ctrl+C."""
    from ios_perf import events
    from ios_perf.device.types import DeviceError
    from ios_perf.session.artifacts import ArtifactOptions
    from ios_perf.session.capture import CaptureError
    from ios_perf.session.controller import RunOptions, interactive_stdin, run
    from ios_perf.session.steps import StepError, load_journey

    if not log.isEnabledFor(logging.DEBUG):
        logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)
    if emit_events:
        events.enable()

    def fail(message: str) -> None:
        log.error("%s", message)
        events.emit("error", message=message)

    try:
        cfg = load_config(config)
        plan = load_journey(journey) if journey else None
    except (ConfigError, StepError) as exc:
        fail(str(exc))
        raise typer.Exit(code=1) from exc
    bundle = app_id or (plan.app if plan else None)
    if not bundle:
        fail("give the app with --app or `app:` in the journey file")
        raise typer.Exit(code=1)
    if plan and plan.app and app_id and plan.app != app_id:
        fail(f"--app {app_id} does not match the journey's app {plan.app}")
        raise typer.Exit(code=1)
    options = RunOptions(
        bundle_id=bundle,
        name=name,
        udid=udid,
        duration_s=duration,
        launch=launch,
        launches=launches,
        background_app=background_app,
        artifacts=ArtifactOptions(
            syslog=syslog, crashlogs=crashlogs, video=video, har=har, har_port=har_port
        ),
        journey=plan,
        out=out,
        results_dir=cfg.results_dir,
        memory_window_s=cfg.memory_growth_window_s,
        thresholds=cfg.thresholds,
        reports=report,
        stdin=None if emit_events else interactive_stdin(),
    )
    try:
        folder = run(options)
    except (CaptureError, DeviceError) as exc:
        fail(f"run failed: {exc}")
        raise typer.Exit(code=1) from exc
    except KeyboardInterrupt:
        fail("forced stop: partial timeseries.csv may be in the results folder")
        raise typer.Exit(code=130) from None
    except Exception as exc:
        fail(f"run failed: {type(exc).__name__}: {exc}")
        raise
    log.info("result package written to %s", folder)


@app.command("ui")
def ui_cmd(
    port: Annotated[
        int, typer.Option("--port", "-p", min=0, max=65535, help="Port on 127.0.0.1 (0: any).")
    ] = 8765,
    browser: Annotated[
        bool, typer.Option("--browser/--no-browser", help="Open the UI in the web browser.")
    ] = True,
    config: Annotated[
        Path | None, typer.Option("--config", "-c", exists=True, help="YAML config file.")
    ] = None,
    journeys: Annotated[
        Path, typer.Option("--journeys", help="Folder with journey YAML files.")
    ] = Path("journeys"),
) -> None:
    """Open the local web UI: pick the iPhone and app, record, mark steps, stop, compare runs."""
    from ios_perf.ui.server import UiOptions, serve

    if not log.isEnabledFor(logging.DEBUG):
        logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)
    try:
        cfg = load_config(config)
    except ConfigError as exc:
        log.error("%s", exc)
        raise typer.Exit(code=1) from exc
    options = UiOptions(
        port=port,
        open_browser=browser,
        results_dir=cfg.results_dir,
        journeys_dir=journeys,
        config=config,
    )
    try:
        serve(options)
    except OSError as exc:
        log.error("cannot start the UI on 127.0.0.1:%d: %s (try --port 0)", port, exc)
        raise typer.Exit(code=1) from exc


@app.command("step")
def step_cmd(
    step_name: Annotated[str, typer.Argument(help="Name of the step that starts now.")],
    udid: Annotated[
        str | None,
        typer.Option("--udid", envvar="IOS_PERF_UDID", help="Run to mark (when several)."),
    ] = None,
) -> None:
    """Mark the start of a step in the run that is recording (works from another terminal)."""
    from ios_perf.session.control import ControlError, request, select_run

    try:
        state = select_run(udid)
        reply = request(state, "POST", "/step", {"name": step_name})
    except ControlError as exc:
        log.error("%s", exc)
        raise typer.Exit(code=1) from exc
    log.info("step %r started at %s (%s)", reply.get("step"), reply.get("clock"), state.name)


@app.command("stop")
def stop_cmd(
    udid: Annotated[
        str | None,
        typer.Option("--udid", envvar="IOS_PERF_UDID", help="Run to stop (when several)."),
    ] = None,
    wait: Annotated[
        bool, typer.Option("--wait/--no-wait", help="Wait until the result package is written.")
    ] = True,
) -> None:
    """Stop the run that is recording; it then writes its result package."""
    from ios_perf.session.control import ControlError, request, select_run, wait_finished

    try:
        state = select_run(udid)
        request(state, "POST", "/stop")
    except ControlError as exc:
        log.error("%s", exc)
        raise typer.Exit(code=1) from exc
    log.info("stopping %s…", state.name)
    if wait:
        if not wait_finished(state):
            log.error("the run did not finish within 5 minutes; see its terminal")
            raise typer.Exit(code=1)
        log.info("result package written to %s", state.results_dir)
