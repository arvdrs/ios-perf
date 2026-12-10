from __future__ import annotations

from pathlib import Path

import pytest

from ios_perf.config import ConfigError, load_config
from ios_perf.model import Result


def test_default_thresholds_match_claude_md() -> None:
    t = load_config(env={}).thresholds
    expected = {
        "appLaunchTimeMs": (3000, 4500),
        "appSizeMb": (100, 150),
        "slowFramePct": (25, 37.5),
        "frozenFramePct": (0.1, 0.15),
        "cpuAvgPct": (20, 30),
        "memoryAvgMb": (250, 375),
        "diskReadMbTotal": (100, 150),
        "diskWriteMbTotal": (20, 30),
        "networkRxKbTotal": (20000, 30000),
        "screenLoadTimeMs": (2000, 3000),
    }
    assert {k: (v.warn, v.error) for k, v in t.items()} == expected


def test_yaml_and_env_overrides(tmp_path: Path) -> None:
    cfg_file = tmp_path / "c.yaml"
    cfg_file.write_text("thresholds:\n  cpuAvgPct: {warn: 25}\nmemory_growth_window_s: 30\n")
    cfg = load_config(env={"IOS_PERF_CONFIG": str(cfg_file), "IOS_PERF_RESULTS_DIR": "/x"})
    assert cfg.thresholds["cpuAvgPct"].warn == 25
    assert cfg.thresholds["cpuAvgPct"].error == 30
    assert cfg.memory_growth_window_s == 30
    assert cfg.results_dir == Path("/x")


@pytest.mark.parametrize(
    "text",
    ["nope: 1\n", "thresholds:\n  madeUp: {warn: 1}\n", "thresholds:\n  cpuAvgPct: {x: 1}\n"],
)
def test_bad_config_rejected(tmp_path: Path, text: str) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(text)
    with pytest.raises(ConfigError):
        load_config(f, env={})


def test_result_json_roundtrip_keeps_aliases_and_nulls() -> None:
    r = Result(name="x")
    text = r.to_json()
    assert '"App Startup Time"' in text
    assert '"avg": null' in text  # missing stays null, never 0
    assert Result.from_json(text) == r
