"""`doctor` against a real iPhone. Run with `pytest -m device` (skipped in CI).

Read-only: never pairs or mounts. Needs one trusted iPhone with Developer Mode on, or
IOS_PERF_UDID set when several are connected.
"""

from __future__ import annotations

import asyncio
import os

import pytest

from ios_perf.device.setup import LiveProbe
from ios_perf.doctor import DoctorOptions, Status, run_doctor

pytestmark = pytest.mark.device


def test_doctor_on_real_device() -> None:
    options = DoctorOptions(udid=os.environ.get("IOS_PERF_UDID"))
    report = asyncio.run(run_doctor(LiveProbe(), options))
    by_key = {c.key: c for c in report.checks}
    failed = [f"{c.key}: {c.detail}" for c in report.checks if c.status is Status.FAIL]
    assert report.ok, failed
    for key in ("usbmux", "device", "pairing", "developer_services"):
        assert by_key[key].status is Status.PASS, by_key[key]
    assert report.device is not None and report.device.paired
    assert report.developer is not None and report.developer.processes > 0
    assert report.battery is not None and report.battery.level_pct is not None
    # One tunnel per process: a second round trip in the same process must work too.
    again = asyncio.run(run_doctor(LiveProbe(), options))
    assert again.ok
