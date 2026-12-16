"""Screenshots → ``video.mp4`` (ffmpeg), on a fixed timeline that matches the charts.

The device returns full-resolution PNGs (~0.8 s each over USB on an iPhone 14 Plus); two channels
in parallel give ~2–3 frames per second. Frames are placed on a constant ``OUTPUT_FPS`` timeline by
their capture time: each output slot shows the newest frame captured at or before it, so the
video's clock is the run's clock (``artifacts.videoOffsetS`` = run second of the first frame).

PNGs are piped straight into ffmpeg (keeping them would take gigabytes) and encoded to a fragmented
MP4, so a run that is killed still leaves a playable video up to the last fragment.
"""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import logging
import math
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ios_perf.tools import find_ffmpeg

log = logging.getLogger(__name__)

VIDEO_FILE = "video.mp4"
OUTPUT_FPS = 5
VIDEO_HEIGHT = 960
#: A frame is captured shortly after the request is sent; the rest of the ~0.8 s is transfer.
CAPTURE_LATENCY_S = 0.05
#: Frames from parallel channels can finish out of order; hold them this long to sort them.
REORDER_HOLD_S = 1.5
FFMPEG_STOP_TIMEOUT_S = 30
#: A screenshot takes ~0.8 s; no answer for this long means the iPhone's screenshot service is
#: stuck (seen on iOS 27.2.1, 2026-12-16: every request hung until the phone was restarted).
SHOT_TIMEOUT_S = 15.0
STALLED_MESSAGE = (
    "the iPhone stopped returning screenshots (no answer in {s:.0f} s), so there is no video; "
    "restart the iPhone (power off and on) to fix it"
)

Shot = Callable[[], Awaitable[bytes]]


def ffmpeg_path() -> str | None:
    return find_ffmpeg()


def ffmpeg_command(
    ffmpeg: str, out: Path, fps: int = OUTPUT_FPS, height: int = VIDEO_HEIGHT
) -> list[str]:
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "image2pipe",
        "-framerate",
        str(fps),
        "-c:v",
        "png",
        "-i",
        "-",
        "-vf",
        f"scale=-2:{height}:flags=bilinear,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "30",
        "-g",
        str(fps * 2),
        "-movflags",
        "+frag_keyframe+empty_moov+default_base_moof",
        "-y",
        str(out),
    ]


def slots_before(start: float, t: float, fps: float) -> int:
    """Number of output slots (at start, start+1/fps, …) strictly before time `t`."""
    return max(0, math.ceil((t - start) * fps - 1e-9))


@dataclass
class VideoStats:
    frames: int = 0  # screenshots used
    dropped: int = 0  # arrived too late (older than a frame already written)
    slots: int = 0  # output frames written
    first_t: float | None = None  # monotonic capture time of the first frame
    last_t: float | None = None
    error: str | None = None
    stalled: bool = False  # a screenshot request got no answer in SHOT_TIMEOUT_S

    @property
    def capture_fps(self) -> float | None:
        if self.first_t is None or self.last_t is None or self.last_t <= self.first_t:
            return None
        return round((self.frames - 1) / (self.last_t - self.first_t), 2)


class FrameTimeline:
    """Decides how many output slots each frame fills. Feed frames in capture-time order."""

    def __init__(self, fps: float = OUTPUT_FPS) -> None:
        self.fps = fps
        self.start: float | None = None
        self.written = 0
        self.pending: tuple[float, bytes] | None = None

    def add(self, t: float, frame: bytes) -> list[tuple[bytes, int]]:
        """Returns (frame, repeat) writes that became final now that a frame at `t` exists."""
        if self.start is None:
            self.start = t
            self.pending = (t, frame)
            return []
        assert self.pending is not None
        upto = slots_before(self.start, t, self.fps)
        out = []
        if upto > self.written:
            out.append((self.pending[1], upto - self.written))
            self.written = upto
        self.pending = (t, frame)
        return out

    def finish(self, end: float) -> list[tuple[bytes, int]]:
        """Show the last frame until `end` (at least one slot)."""
        if self.start is None or self.pending is None:
            return []
        upto = max(slots_before(self.start, end, self.fps), self.written + 1)
        out = [(self.pending[1], upto - self.written)]
        self.written = upto
        self.pending = None
        return out


class VideoCapture:
    """Takes screenshots on the given channels and encodes them to `out_dir/video.mp4`.

    `run(shots)` runs until cancelled; then `finish(end)` writes the rest and closes ffmpeg.
    """

    def __init__(
        self,
        out_dir: Path,
        ffmpeg: str,
        clock: Callable[[], float] = time.monotonic,
        shot_timeout_s: float = SHOT_TIMEOUT_S,
    ) -> None:
        self.shot_timeout_s = shot_timeout_s
        self.path = out_dir / VIDEO_FILE
        self.channels = 0
        self.ffmpeg = ffmpeg
        self.clock = clock
        self.timeline = FrameTimeline()
        self.stats = VideoStats()
        self._proc: asyncio.subprocess.Process | None = None
        self._heap: list[tuple[float, int, bytes]] = []
        self._seq = 0
        self._last_written_t = -math.inf
        self._lock = asyncio.Lock()
        #: Newest screenshot (PNG) and its capture time, for the UI's live view.
        self.latest: bytes | None = None
        self.latest_t: float | None = None

    async def run(self, shots: Sequence[Shot]) -> None:
        self.channels = len(shots)
        self._proc = await asyncio.create_subprocess_exec(
            *ffmpeg_command(self.ffmpeg, self.path),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        workers = [asyncio.create_task(self._shoot(shot, i)) for i, shot in enumerate(shots)]
        try:
            await asyncio.gather(*workers)
        finally:
            for w in workers:
                w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    async def _shoot(self, shot: Shot, index: int) -> None:
        # stagger the channels so their frames interleave evenly
        await asyncio.sleep(0.4 * index)
        while True:
            t = self.clock() + CAPTURE_LATENCY_S
            try:
                frame = await asyncio.wait_for(shot(), self.shot_timeout_s)
            except TimeoutError:
                # A stuck channel never answers again; stop asking on it (other channels go on).
                self.stats.stalled = True
                log.warning(STALLED_MESSAGE.format(s=self.shot_timeout_s))
                return
            if self.latest_t is None or t > self.latest_t:
                self.latest, self.latest_t = frame, t
            await self._arrived(t, frame)

    async def _arrived(self, t: float, frame: bytes) -> None:
        async with self._lock:
            heapq.heappush(self._heap, (t, self._seq, frame))
            self._seq += 1
            newest = max(item[0] for item in self._heap)
            while self._heap and self._heap[0][0] <= newest - REORDER_HOLD_S:
                ft, _, f = heapq.heappop(self._heap)
                await self._place(ft, f)

    async def _place(self, t: float, frame: bytes) -> None:
        if t <= self._last_written_t:
            self.stats.dropped += 1
            return
        self._last_written_t = t
        self.stats.frames += 1
        if self.stats.first_t is None:
            self.stats.first_t = t
        self.stats.last_t = t
        await self._write(self.timeline.add(t, frame))

    async def _write(self, writes: list[tuple[bytes, int]]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        for frame, repeat in writes:
            for _ in range(repeat):
                proc.stdin.write(frame)
                await proc.stdin.drain()
                self.stats.slots += 1

    async def finish(self, end: float) -> None:
        """Write what is left, close ffmpeg and wait for the MP4. Safe to call once after `run`."""
        proc = self._proc
        if proc is None:
            return
        try:
            async with self._lock:
                while self._heap:
                    ft, _, f = heapq.heappop(self._heap)
                    await self._place(ft, f)
                await self._write(self.timeline.finish(end))
        except (BrokenPipeError, ConnectionResetError) as exc:
            self.stats.error = f"ffmpeg stopped early: {exc}"
        if proc.stdin is not None:
            with contextlib.suppress(Exception):
                proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), FFMPEG_STOP_TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            self.stats.error = "ffmpeg did not finish in time"
        if self.stats.frames == 0:
            # ffmpeg can only complain that the video is empty; say why it is.
            with contextlib.suppress(OSError):
                self.path.unlink()
            self.stats.error = (
                STALLED_MESSAGE.format(s=self.shot_timeout_s)
                if self.stats.stalled
                else "the iPhone returned no screenshots, so there is no video"
            )
            return
        if proc.returncode not in (0, None) and self.stats.error is None:
            err = b""
            if proc.stderr is not None:
                with contextlib.suppress(Exception):
                    err = await proc.stderr.read()
            self.stats.error = (
                f"ffmpeg exited {proc.returncode}: {err.decode(errors='replace')[:300]}"
            )

    def summary(self, run_start: float) -> dict[str, Any]:
        s = self.stats
        return {
            "frames": s.frames,
            "dropped": s.dropped,
            "outputFps": OUTPUT_FPS,
            "captureFps": s.capture_fps,
            "offsetS": None if s.first_t is None else round(s.first_t - run_start, 3),
            "channels": self.channels,
            "stalled": s.stalled,
            "error": s.error,
        }

    def live(self) -> dict[str, Any]:
        """Progress while recording (for `run --events`)."""
        since = None if self.latest_t is None else round(max(0.0, self.clock() - self.latest_t), 1)
        return {
            "frames": self.stats.frames + len(self._heap),
            "lastFrameAgoS": since,
            "stalled": self.stats.stalled,
        }
