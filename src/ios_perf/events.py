"""Machine-readable progress of a run, for the local UI (`ios-perf ui`).

`ios-perf run --events` turns this on: every event is one JSON object per line on stdout (logs stay
on stderr). Off by default, so `emit` costs nothing in a plain terminal run.

Events (``event`` key, then its fields):

* ``phase``: ``phase`` = preparing | launch_timing | starting | recording | stopping |
  packaging | done
* ``device``: ``name``, ``model``, ``iosVersion``, ``udid``, ``app``, ``bundleId``,
  ``version``, ``build``
* ``launch``: ``kind`` (cold / warm), ``index``, ``count``, ``ms`` (or null), ``error``
* ``recording``: ``resultsDir``, ``video``, ``durationS``
* ``proxy``: ``address``, ``port`` (the HAR proxy the iPhone's Wi-Fi proxy must point to)
* ``step``: ``name``, ``t`` (run seconds)
* ``done``: ``resultsDir``
* ``error``: ``message``
"""

from __future__ import annotations

import json
import sys
import threading
from typing import Any, TextIO

_lock = threading.Lock()
_stream: TextIO | None = None


def enable(stream: TextIO | None = None) -> None:
    """Write events to `stream` (stdout by default)."""
    global _stream
    _stream = stream if stream is not None else sys.stdout


def disable() -> None:
    global _stream
    _stream = None


def enabled() -> bool:
    return _stream is not None


def emit(event: str, **fields: Any) -> None:
    stream = _stream
    if stream is None:
        return
    line = json.dumps({"event": event, **fields}, default=str)
    with _lock:
        try:
            stream.write(line + "\n")
            stream.flush()
        except (OSError, ValueError):  # the UI went away: keep recording
            pass
