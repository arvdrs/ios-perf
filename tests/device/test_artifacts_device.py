"""Syslog, video and crash report capture on a real iPhone. Run with `pytest -m device`.

Records 12 s of Settings with those artifacts on (the HAR proxy needs the phone's Wi-Fi proxy set,
so it is not part of this test). Needs ffmpeg for the video part.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from ios_perf.capture.video import ffmpeg_path
from ios_perf.session.artifacts import ArtifactOptions
from ios_perf.session.capture import Capture, CaptureOptions, record

pytestmark = pytest.mark.device


def test_syslog_video_and_crash_capture(tmp_path: Path) -> None:
    options = CaptureOptions(
        bundle_id="com.apple.Preferences",
        udid=os.environ.get("IOS_PERF_UDID"),
        duration_s=12,
        artifacts=ArtifactOptions(syslog=True, crashlogs=True, video=ffmpeg_path() is not None),
    )

    async def main() -> Capture:
        capture, _ = await record(options, asyncio.Event(), lambda *_: tmp_path)
        return capture

    art = asyncio.run(main()).artifacts
    assert art is not None and art.errors == {}
    assert art.syslog is not None and art.syslog.stats.lines_seen > 100
    assert art.crash_files is not None  # listed and compared (usually no new reports)
    if ffmpeg_path() is not None:
        assert art.video_ok and art.video is not None
        assert art.video.stats.frames >= 6 and 0 <= art.video_offset_s < 3
