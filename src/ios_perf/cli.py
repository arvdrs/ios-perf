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
) -> None:
    """Convert a BrowserStack App Performance package into an ios-perf result package."""
    from ios_perf.importers.browserstack import BrowserStackImportError, import_browserstack

    try:
        cfg = load_config(config)
        target = import_browserstack(source, out_dir=out, results_dir=cfg.results_dir)
    except (BrowserStackImportError, ConfigError) as exc:
        log.error("import failed: %s", exc)
        raise typer.Exit(code=1) from exc
    log.info("result package written to %s", target)
