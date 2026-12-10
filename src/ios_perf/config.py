"""Configuration: thresholds, sample rates and paths.

Defaults come from CLAUDE.md section 8 (copied from the BrowserStack report). A YAML file can
override them; its path comes from ``--config`` or the ``IOS_PERF_CONFIG`` environment variable.
``IOS_PERF_RESULTS_DIR`` overrides the results folder.

YAML shape::

    results_dir: results
    sample_rate_hz: 1
    memory_growth_window_s: 60
    thresholds:
      cpuAvgPct: {warn: 25, error: 35}
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ios_perf.model import Threshold

ENV_CONFIG = "IOS_PERF_CONFIG"
ENV_RESULTS_DIR = "IOS_PERF_RESULTS_DIR"

# Display names double as the entries of audits.passed / failed / notMeasured.
APP_LAUNCH = "App launch time"
APP_SIZE = "Installed app size"
SLOW_FRAMES = "Slow frames"
FROZEN_FRAMES = "Frozen frames"
AVG_CPU = "Avg CPU"
AVG_MEMORY = "Avg memory"
DISK_READS = "Total disk reads"
DISK_WRITES = "Total disk writes"
NET_DOWNLOADS = "Total network downloads"
SCREEN_LOAD = "Page / screen load time"


def default_thresholds() -> dict[str, Threshold]:
    """Fresh copy of the default thresholds, keyed by our canonical metric key."""
    return {
        "appLaunchTimeMs": Threshold(name=APP_LAUNCH, unit="ms", warn=3000, error=4500),
        "appSizeMb": Threshold(name=APP_SIZE, unit="MB", warn=100, error=150),
        "slowFramePct": Threshold(name=SLOW_FRAMES, unit="%", warn=25, error=37.5),
        "frozenFramePct": Threshold(name=FROZEN_FRAMES, unit="%", warn=0.1, error=0.15),
        "cpuAvgPct": Threshold(name=AVG_CPU, unit="%", warn=20, error=30),
        "memoryAvgMb": Threshold(name=AVG_MEMORY, unit="MB", warn=250, error=375),
        "diskReadMbTotal": Threshold(name=DISK_READS, unit="MB", warn=100, error=150),
        "diskWriteMbTotal": Threshold(name=DISK_WRITES, unit="MB", warn=20, error=30),
        "networkRxKbTotal": Threshold(name=NET_DOWNLOADS, unit="KB", warn=20000, error=30000),
        "screenLoadTimeMs": Threshold(name=SCREEN_LOAD, unit="ms", warn=2000, error=3000),
    }


@dataclass
class Config:
    thresholds: dict[str, Threshold] = field(default_factory=default_thresholds)
    results_dir: Path = Path("results")
    sample_rate_hz: float = 1.0
    memory_growth_window_s: int = 60


class ConfigError(ValueError):
    pass


def load_config(path: Path | None = None, env: Mapping[str, str] | None = None) -> Config:
    """Build the config from defaults, an optional YAML file, then environment overrides."""
    env = os.environ if env is None else env
    cfg = Config()
    if path is None and env.get(ENV_CONFIG):
        path = Path(env[ENV_CONFIG])
    if path is not None:
        _apply_yaml(cfg, path)
    if env.get(ENV_RESULTS_DIR):
        cfg.results_dir = Path(env[ENV_RESULTS_DIR])
    return cfg


def _apply_yaml(cfg: Config, path: Path) -> None:
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"config {path} must be a mapping")
    known = {"results_dir", "sample_rate_hz", "memory_growth_window_s", "thresholds"}
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f"unknown config keys in {path}: {sorted(unknown)}")
    if "results_dir" in data:
        cfg.results_dir = Path(data["results_dir"])
    if "sample_rate_hz" in data:
        cfg.sample_rate_hz = float(data["sample_rate_hz"])
    if "memory_growth_window_s" in data:
        cfg.memory_growth_window_s = int(data["memory_growth_window_s"])
    for key, override in (data.get("thresholds") or {}).items():
        if key not in cfg.thresholds:
            raise ConfigError(f"unknown threshold {key!r}; known: {sorted(cfg.thresholds)}")
        if not isinstance(override, dict) or not set(override) <= {"warn", "error"}:
            raise ConfigError(f"threshold {key!r} override must have only 'warn' and/or 'error'")
        cfg.thresholds[key] = cfg.thresholds[key].model_copy(update=override)
