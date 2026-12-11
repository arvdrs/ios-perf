"""Launch timing on a real iPhone. Run with `pytest -m device` (skipped in CI).

Times 1 cold + 1 warm launch of Calculator (always installed; the tool closes and reopens it, and
opens Settings to send it to the background). Needs a trusted iPhone with Developer Mode on.
"""

from __future__ import annotations

import asyncio
import os

import pytest

from ios_perf.app.launch import (
    DeviceLaunchOps,
    LaunchKind,
    LaunchPlan,
    LaunchResults,
    time_launches,
)
from ios_perf.device import connection, instruments
from ios_perf.session.capture import select_device

pytestmark = pytest.mark.device

APP = "com.apple.calculator"


def test_one_cold_and_one_warm_launch() -> None:
    async def main() -> LaunchResults:
        udid = await select_device(os.environ.get("IOS_PERF_UDID"))
        async with connection.open_lockdown(udid) as lockdown:
            ios = lockdown.product_version
        async with (
            connection.developer_provider(udid, ios) as provider,
            instruments.dvt(provider) as dvt_conn,
        ):
            return await time_launches(DeviceLaunchOps(dvt_conn), APP, LaunchPlan(cold=1, warm=1))

    res = asyncio.run(main())
    assert [s.error for s in res.samples] == [None, None]
    cold, warm = res.values(LaunchKind.COLD), res.values(LaunchKind.WARM)
    assert len(cold) == 1 and 20 < cold[0] < 10_000
    assert len(warm) == 1 and 5 < warm[0] < cold[0] + 1000
