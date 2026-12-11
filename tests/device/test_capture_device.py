"""A short real capture. Run with `pytest -m device` (skipped in CI).

Uses the Settings app (always installed; launched if not running). Needs a trusted iPhone with
Developer Mode on, or IOS_PERF_UDID when several are connected. Not run in parallel with another
capture: one tunnel per process, and the phone serves one Instruments client at a time.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from ios_perf.analysis.binning import coverage
from ios_perf.reports.timeseries import read_timeseries
from ios_perf.session.capture import CaptureOptions, record
from ios_perf.session.package import MAX_GAP_S, write_package

pytestmark = pytest.mark.device

APP = "com.apple.Preferences"
CORE_COLUMNS = ["mem_footprint_mb", "dev_mem_used_mb", "fps", "battery_pct", "temp_c"]


def test_short_capture(tmp_path: Path) -> None:
    options = CaptureOptions(bundle_id=APP, udid=os.environ.get("IOS_PERF_UDID"), duration_s=12)

    async def main() -> tuple[object, Path]:
        return await record(options, asyncio.Event(), lambda *_: tmp_path)

    capture, folder = asyncio.run(main())
    result = write_package(capture, folder, "device-test", reports=False)  # type: ignore[arg-type]
    df = read_timeseries(folder)
    assert 11 <= len(df) <= 14
    for cov in coverage(df, CORE_COLUMNS):
        assert cov.seconds >= len(df) - 3, cov
        assert cov.max_gap_s <= MAX_GAP_S, cov
    assert result.package.bundleId == APP
    assert result.device.ramMb and result.device.ramMb > 1000
    assert result.report.memory.footprintMb.avg is not None
    assert (folder / "capture.json").is_file()
