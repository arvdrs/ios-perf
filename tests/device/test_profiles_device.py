"""Installed profiles read from a real iPhone over the developer connection. `pytest -m device`.

Read-only. Needs one trusted iPhone, or IOS_PERF_UDID set when several are connected.
"""

from __future__ import annotations

import asyncio
import os

import pytest

from ios_perf.device import connection, info

pytestmark = pytest.mark.device


def test_profile_list_over_the_developer_connection() -> None:
    async def main() -> dict[str, str]:
        udid = os.environ.get("IOS_PERF_UDID") or (await connection.list_devices())[0].udid
        async with connection.open_lockdown(udid) as lockdown:
            state = await info.lockdown_state(lockdown)
        async with connection.developer_provider(udid, state.ios_version) as provider:
            return await info.profiles(provider)

    profiles = asyncio.run(main())
    assert isinstance(profiles, dict)
    for ident, name in profiles.items():
        assert ident == ident.lower() and isinstance(name, str)
