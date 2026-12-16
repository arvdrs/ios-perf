"""App icons read from a real iPhone (SpringBoard, lockdown only). Run with `pytest -m device`.

Read-only. Needs one trusted iPhone, or IOS_PERF_UDID set when several are connected.
"""

from __future__ import annotations

import asyncio
import os
import struct

import pytest

from ios_perf.device import connection
from ios_perf.ui.devices import AppCache, fetch_icons

pytestmark = pytest.mark.device


def test_icons_of_installed_apps() -> None:
    udid = os.environ.get("IOS_PERF_UDID") or asyncio.run(connection.list_devices())[0].udid
    apps = AppCache().apps(udid)
    assert apps, "no user apps on the iPhone"
    bundle_ids = [a["bundleId"] for a in apps[:5]]
    icons = fetch_icons(udid, bundle_ids)
    assert icons, "the iPhone returned no icons"
    for png in icons.values():
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = struct.unpack(">II", png[16:24])
        assert width >= 40 and width == height
