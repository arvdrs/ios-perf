"""Metric definitions shown in the report (single source: CLAUDE.md section 8)."""

from __future__ import annotations

METRIC_DEFINITIONS: tuple[tuple[str, str], ...] = (
    (
        "Cold start",
        "App fully terminated (closed by the tool) → launched → first frame the app presents, as "
        "measured by iOS itself (app-launch signposts, on the device's clock). p50 / p90 over N "
        "launches. Apple calls this a warm launch; its cold launch is the first after a reboot.",
    ),
    (
        "Warm start",
        "App in the background (the tool opens another app) → brought back to the foreground → "
        "first frame, measured by iOS's activation signpost. Apple calls this a resume.",
    ),
    (
        "CPU %",
        "App process CPU from sysmontap. The normalization is stated with the value: per-core "
        "(our runs: 100 % = one core fully busy, so it can exceed 100 %); all-cores divides by "
        "the number of cores.",
    ),
    (
        "Memory",
        "physFootprint in MB: the figure iOS uses to decide when to terminate an app. "
        "BrowserStack's “Memory Used” is the anonymous-memory figure and is shown separately.",
    ),
    (
        "Active second",
        "A second in which the screen rendered at least one frame per second (fps ≥ 1).",
    ),
    (
        "Idle second",
        "A second with no screen change. Excluded from the headline FPS (BrowserStack includes "
        "idle seconds, which lowers its average).",
    ),
    (
        "Slow frame %",
        "Share of frames in active seconds rendered slower than 16.67 ms. Our runs time every "
        "frame from the display trace: a frame is slow when it came more than 20 ms after the "
        "previous one while the screen was animating (gap under 700 ms, next to a full-rate "
        "frame); the first frame after a pause is not counted. Device-wide, like FPS.",
    ),
    (
        "Frozen frame",
        "No new frame for ≥ 700 ms while a finger was moving on the screen (dragging or "
        "scrolling), when the screen should be changing. Freezes after a tap or a flick, once the "
        "finger is lifted, cannot be told apart from an idle screen and are not counted. "
        "Frozen frame % = frozen frames / all frames. Not measured when nobody dragged.",
    ),
    (
        "Hang",
        "No new frame for ≥ 2 s while a finger was moving on the screen (each hang is also a "
        "frozen frame). Same limits as frozen frames.",
    ),
    (
        "Memory growth",
        "Mean footprint over the last 60 s vs the first 60 s of the scenario (launch timing "
        "excluded). The window shrinks to a quarter of the run for short runs.",
    ),
    (
        "Battery consumed",
        "Δ mAh between start and end with the phone unplugged, and % of full-charge capacity. "
        "The app's share is an estimate.",
    ),
    (
        "Energy impact",
        "Xcode's Energy Impact gauge for the app (the same per-app gauge Xcode shows): iOS's own "
        "estimate of the energy the app costs each moment, split into CPU, GPU, display, "
        "network (radio wake-ups count as overhead) and location. A unitless score, not mAh; "
        "Apple publishes no conversion. It is an estimate per app, so it is valid while the phone "
        "charges. Compare it between runs of the same app on the same phone.",
    ),
    (
        "Device memory",
        "Used = active + wired + compressed pages; free = the rest of physical memory (free, "
        "inactive and speculative pages, which iOS can reclaim).",
    ),
    (
        "Screen load time",
        "From the step marker to the screen becoming stable (no visual change for 1 s), minus "
        "the stability window.",
    ),
    (
        "Units",
        "Disk and network: 1 KB = 1000 bytes, 1 MB = 1000 KB. Memory: 1 MB = 1024 × 1024 "
        "bytes, as Xcode shows it. Times on charts are run time (minutes:seconds since the run "
        "started).",
    ),
    (
        "Not measured",
        "The tool did not capture this metric. It is never shown as 0 and never counts as a pass.",
    ),
)
