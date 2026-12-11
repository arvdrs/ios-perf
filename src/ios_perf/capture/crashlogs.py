"""Crash reports written during the run → ``crashlogs/``.

The device's crash folder is listed when recording starts and again at the end (after asking the
crash mover to flush pending reports). New files named after the app's process
(``<Executable>-<date>.ips``, also ``.crash`` / ``.synced`` variants) are copied; nothing on the
phone is erased.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath

CRASHLOGS_DIR = "crashlogs"


def new_app_reports(before: Iterable[str], after: Iterable[str], executable: str) -> list[str]:
    """Reports present now but not at the start whose file name belongs to `executable`."""
    seen = set(before)
    prefix = f"{executable}-".lower()
    out = []
    for name in after:
        if name in seen:
            continue
        base = PurePosixPath(name).name.lower()
        if base.startswith(prefix) and base.endswith((".ips", ".crash", ".synced")):
            out.append(name)
    return sorted(out)
