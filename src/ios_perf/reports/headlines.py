"""Headline numbers of each report section, shared by ``report.html`` and ``summary.docx``.

Both renderers show these exact labels and formatted values, so the two files always agree.
Section keys follow the report's layout: ``app_size``, ``launch``, ``frames``, ``memory``,
``cpu``, ``devmem``, ``temp``, ``battery``, ``energy``, ``disk``, ``net_data``, ``network``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ios_perf.reports.context import NOT_MEASURED, fmt_num

if TYPE_CHECKING:
    from ios_perf.model import Energy
    from ios_perf.reports.context import ReportContext

#: Section key -> the heading both renderers use for it.
TITLES: dict[str, str] = {
    "app_size": "App Size",
    "launch": "App Launch Time",
    "frames": "UI Rendering Performance",
    "memory": "Memory Usage",
    "cpu": "CPU Usage",
    "devmem": "Device Memory",
    "temp": "Temperature",
    "battery": "Battery & Power Usage",
    "power": "Power Usage",  # the same section without a battery figure (USB runs)
    "energy": "Energy Impact",
    "disk": "Disk Usage",
    "net_data": "Network Data Usage",
    "network": "Network Logs",
}


@dataclass(frozen=True)
class Headline:
    label: str
    value: str  # formatted, or "Not measured"; "" for a label with only a note
    tip: str = ""  # definition, shown as ⓘ in the report
    key: str = ""  # threshold key, colours the value by its audit status
    note: str = ""  # small line under the value

    @property
    def measured(self) -> bool:
        return self.value != NOT_MEASURED


def _gb(mb: float | None) -> str:
    # Decimal GB, as BrowserStack shows device memory (8 GB phone = 8.00 GB).
    return fmt_num(None if mb is None else mb / 1000, 2, "GB")


def energy_split(energy: Energy) -> str:
    """Where the energy went, e.g. "Display 76 % · CPU 12 % · Network 9 %" ("" when unknown)."""
    parts = {
        k: energy.breakdown.get(k) or 0.0 for k in ("display", "cpu", "network", "gpu", "location")
    }
    whole = sum(parts.values())
    if whole <= 0:
        return ""
    names = {"cpu": "CPU", "gpu": "GPU"}
    return " · ".join(
        f"{names.get(k, k.capitalize())} {v / whole * 100:.0f} %"
        for k, v in parts.items()
        if v / whole >= 0.01
    )


def build_headlines(ctx: ReportContext) -> dict[str, list[Headline]]:
    rep = ctx.result.report
    d = dict(ctx.definitions)
    st = rep.app_startup_time
    fr = rep.frames
    dm = rep.device_memory
    bat = rep.battery
    en = rep.energy
    net = rep.network

    frozen_note = ""
    if fr.frozenFrames is not None:
        frozen_note = (
            f"{fr.frozenFrames} frozen, {fr.hangs or 0} hangs, "
            f"while dragging for {fmt_num(fr.dragSeconds, 1, 's')}"
        )
    size = rep.app_size
    size_note = ""
    if size.appMb is not None and size.dataMb is not None:
        size_note = (
            f"Plus {fmt_num(size.dataMb, 2, 'MB')} of data and caches "
            f"({fmt_num(size.installedMb, 2, 'MB')} on the phone in all)."
        )
    battery_note = ""
    if bat.consumedMah is not None:
        battery_note = fmt_num(bat.consumedMah, 2, "mAh")
    elif ctx.result.conditions.charging:
        battery_note = "The phone was charging (USB), so battery use cannot be measured."
    energy_note = ""
    if en.impact.avg is not None:
        energy_note = f"p90 {fmt_num(en.impact.p90, 0)} · peak {fmt_num(en.impact.max, 0)}"
    # From the HAR, as the report's network log (not the per-process byte counters).
    har = ctx.network.summary if ctx.network else None
    transferred = sum(q.response_bytes or 0 for q in ctx.requests) / 1000 if har else None

    return {
        "app_size": [
            Headline(
                "Installed app size",
                fmt_num(size.checked_mb(), 2, "MB"),
                (
                    "The app as installed (code, frameworks, resources), from the install service; "
                    "the data it saved on the phone is shown apart, as it grows with use."
                    if size.appMb is not None
                    else "App bundle plus its data on the phone, from the install service."
                ),
                "appSizeMb",
                size_note,
            )
        ],
        "launch": [
            Headline(
                "Cold start p50", fmt_num(st.cold.p50, 0, "ms"), d["Cold start"], "appLaunchTimeMs"
            ),
            Headline("Cold start p90", fmt_num(st.cold.p90, 0, "ms"), d["Cold start"]),
            Headline("Warm start p50", fmt_num(st.warm.p50, 0, "ms"), d["Warm start"]),
        ],
        "frames": [
            Headline(
                "Slow frames", fmt_num(fr.slowFramePct, 2, "%"), d["Slow frame %"], "slowFramePct"
            ),
            Headline("FPS (active seconds)", fmt_num(fr.fpsActive.avg, 1), d["Idle second"]),
            Headline(
                "FPS (all seconds)",
                fmt_num(fr.fpsAll.avg, 1),
                "Idle seconds counted as 0 FPS.",
            ),
            Headline(
                "Frozen frames",
                fmt_num(fr.frozenFramePct, 3, "%"),
                d["Frozen frame"],
                "frozenFramePct",
                frozen_note,
            ),
        ],
        "memory": [
            Headline(
                "Avg memory used",
                fmt_num(rep.memory.footprintMb.avg, 2, "MB"),
                d["Memory"],
                "memoryAvgMb",
            ),
            Headline("Max memory used", fmt_num(rep.memory.footprintMb.max, 2, "MB"), d["Memory"]),
            Headline("Growth", fmt_num(rep.memory.growth.pct, 0, "%"), d["Memory growth"]),
        ],
        "cpu": [
            Headline("Avg CPU used", fmt_num(rep.cpu.avg, 2, "%"), d["CPU %"], "cpuAvgPct"),
            Headline("Max CPU used", fmt_num(rep.cpu.max, 2, "%"), d["CPU %"]),
            Headline("Threads (avg)", fmt_num(rep.cpu.threads.avg, 0)),
        ],
        "devmem": [
            Headline("Avg occupied memory", _gb(dm.usedMb.avg), d["Device memory"]),
            Headline("Max occupied memory", _gb(dm.usedMb.max), d["Device memory"]),
            Headline("Total device memory", _gb(dm.totalMb)),
        ],
        "temp": [
            Headline("Max battery temperature", fmt_num(rep.thermal.maxC, 1, "°C")),
            Headline("Avg", fmt_num(rep.thermal.avgC, 1, "°C")),
        ],
        "battery": (
            [
                Headline(
                    "Total battery consumed",
                    fmt_num(bat.consumedPct, 2, "%"),
                    d["Battery consumed"],
                    note=battery_note,
                )
            ]
            if ctx.battery_measured
            else []
        ),
        "energy": [
            Headline(
                "Energy impact (avg)",
                fmt_num(en.impact.avg, 0),
                d["Energy impact"],
                note=energy_note,
            ),
        ]
        + ([Headline("Where it went", "", note=energy_split(en))] if energy_split(en) else []),
        "disk": [
            Headline(
                "Total disk read",
                fmt_num(rep.disk_io.readMbTotal, 2, "MB"),
                d["Units"],
                "diskReadMbTotal",
            ),
            Headline(
                "Total disk write",
                fmt_num(rep.disk_io.writeMbTotal, 2, "MB"),
                d["Units"],
                "diskWriteMbTotal",
            ),
        ],
        "net_data": [
            Headline("Total data uploaded", fmt_num(net.txKbTotal, 2, "KB"), d["Units"]),
            Headline(
                "Total data downloaded",
                fmt_num(net.rxKbTotal, 2, "KB"),
                d["Units"],
                "networkRxKbTotal",
            ),
        ],
        "network": [
            Headline("API requests", fmt_num(har.requests if har else None, 0)),
            Headline(
                "Failed",
                fmt_num(har.failed if har else None, 0),
                "No response, or HTTP status 400 or above.",
            ),
            Headline("Avg response time", fmt_num(har.avg_ms if har else None, 2, "ms")),
            Headline("p95 response time", fmt_num(har.p95_ms if har else None, 0, "ms")),
            Headline(
                "Total data transferred",
                fmt_num(transferred, 2, "KB"),
                "Sum of response body sizes in the HAR.",
            ),
        ],
    }


def availability_rows(ctx: ReportContext) -> list[tuple[str, bool | str]]:
    """What the run captured, for the "Data captured" table."""
    a = ctx.result.availability
    rows: list[tuple[str, bool | str]] = [
        ("App launch timing", a.startup),
        ("Frames / FPS", a.frames),
        ("Network totals", a.network),
        ("HAR (requests)", a.har),
        ("Energy impact", a.energy),
        ("Video", a.video),
        ("Device log", a.syslog),
        ("Crash reports", a.crashlogs),
        ("Screen load time", a.pageLoad),
    ]
    if ctx.battery_measured:
        rows.insert(4, ("Battery", a.battery))
    return rows
