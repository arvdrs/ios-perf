"""Finding the external programs the tool runs: ffmpeg (video) and mitmdump (HAR).

Both can be installed without root, which matters on locked-down Linux machines:

* ffmpeg: ``IOS_PERF_FFMPEG``, then ``ffmpeg`` on PATH, then the binary shipped in the
  ``imageio-ffmpeg`` wheel (a GPL build with libx264; ``pip install imageio-ffmpeg``).
* mitmdump: ``IOS_PERF_MITMDUMP``, then ``mitmdump`` on PATH, then next to this Python
  (``pip install mitmproxy`` into the tool's own environment, which need not be activated).

The ``tools`` extra installs both: ``pip install 'ios-perf[tools]'``.
"""

from __future__ import annotations

import importlib
import os
import shutil
import sys
from pathlib import Path

FFMPEG_ENV = "IOS_PERF_FFMPEG"
MITMDUMP_ENV = "IOS_PERF_MITMDUMP"


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def _beside_python(exe: str) -> str | None:
    """`exe` in the bin folder of the running interpreter (a venv that is not activated)."""
    for folder in {Path(sys.executable).parent, Path(sys.prefix) / "bin"}:
        candidate = folder / exe
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _imageio_ffmpeg() -> str | None:
    try:
        module = importlib.import_module("imageio_ffmpeg")
        path = str(module.get_ffmpeg_exe())
    except Exception:  # not installed, or no binary for this platform
        return None
    return path if Path(path).is_file() else None


def find_ffmpeg() -> str | None:
    return _env(FFMPEG_ENV) or shutil.which("ffmpeg") or _imageio_ffmpeg()


def find_mitmdump() -> str | None:
    return _env(MITMDUMP_ENV) or shutil.which("mitmdump") or _beside_python("mitmdump")


def find_tool(name: str) -> str | None:
    """Lookup used by `doctor` (same order as the capture code)."""
    if name == "ffmpeg":
        return find_ffmpeg()
    if name == "mitmdump":
        return find_mitmdump()
    return shutil.which(name)
