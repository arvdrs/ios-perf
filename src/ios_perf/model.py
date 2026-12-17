"""Result model: the shape of ``result.json`` and ``timeseries.csv`` (CLAUDE.md section 7).

Rules that apply everywhere:

* A value that was not measured is ``None`` (``null`` in JSON, an empty cell in CSV), never 0.
  0 means "measured zero".
* Top-level keys of ``report`` keep BrowserStack's names so imported BrowserStack runs and our own
  runs can be analysed with the same code.
* Disk and network sizes use decimal units: 1 KB = 1000 bytes, 1 MB = 1000 KB (BrowserStack's
  convention, so the copied thresholds keep their meaning).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ios_perf import __version__

SCHEMA_VERSION = "1.0"

#: Columns of ``timeseries.csv``, one row per second, in this order (CLAUDE.md section 7.1).
SAMPLE_COLUMNS: tuple[str, ...] = (
    "ts_ms",
    "elapsed_s",
    "step",
    "cpu_pct",
    "threads",
    "ctx_switches",
    "mem_footprint_mb",
    "mem_anon_mb",
    "mem_compressed_mb",
    "mem_purgeable_mb",
    "mem_resident_mb",
    "dev_mem_used_mb",
    "dev_mem_free_mb",
    "disk_read_kb",
    "disk_write_kb",
    "fps",
    "frames",
    "slow_frames",
    "frozen_frames",
    "hangs",
    "drag_s",
    "net_rx_kb",
    "net_tx_kb",
    "energy",
    "energy_cpu",
    "energy_gpu",
    "energy_display",
    "energy_net",
    "energy_location",
    "energy_overhead",
    "battery_mah",
    "battery_pct",
    "current_ma",
    "voltage_mv",
    "temp_c",
)

#: Timeseries columns that hold whole numbers (written without a decimal point).
INTEGER_COLUMNS: frozenset[str] = frozenset(
    {
        "ts_ms",
        "elapsed_s",
        "threads",
        "ctx_switches",
        "frames",
        "slow_frames",
        "frozen_frames",
        "hangs",
    }
)


class _Model(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class Stats(_Model):
    """Summary statistics of one series. Fields that were not computed stay ``None``."""

    min: float | None = None
    avg: float | None = None
    p10: float | None = None
    p50: float | None = None
    p90: float | None = None
    p95: float | None = None
    max: float | None = None


class Tool(_Model):
    name: str = "ios-perf"
    version: str = __version__
    backend: str = "linux"


class Device(_Model):
    name: str | None = None
    model: str | None = None
    osVersion: str | None = None
    cpu: str | None = None
    ramMb: float | None = None
    resolution: str | None = None
    udid: str | None = None


class Package(_Model):
    bundleId: str | None = None
    name: str | None = None
    version: str | None = None
    build: str | None = None


class Conditions(_Model):
    charging: bool | None = None
    tempStartC: float | None = None
    tempEndC: float | None = None
    network: str | None = None
    proxy: bool | None = None


class AppSize(_Model):
    #: Everything the app takes on the phone: the app plus its data (BrowserStack's figure).
    installedMb: float | None = None
    #: The app as installed (bundle, frameworks, resources), without the data it saved.
    appMb: float | None = None
    #: The app's documents, caches and other saved data; grows with use.
    dataMb: float | None = None

    def checked_mb(self) -> float | None:
        """The size the limit checks: the app alone when known (decided 2026-12-17), else the
        whole installed size (imported BrowserStack runs, older runs)."""
        return self.appMb if self.appMb is not None else self.installedMb


class LaunchSeries(_Model):
    samplesMs: list[float] = Field(default_factory=list)
    p50: float | None = None
    p90: float | None = None


class AppStartupTime(_Model):
    cold: LaunchSeries = Field(default_factory=LaunchSeries)
    warm: LaunchSeries = Field(default_factory=LaunchSeries)


class Cpu(_Model):
    avg: float | None = None
    p90: float | None = None
    max: float | None = None
    #: "per-core" (can exceed 100 %), "all-cores" (divided by core count) or "unknown".
    normalization: str = "unknown"
    threads: Stats = Field(default_factory=Stats)
    contextSwitches: Stats = Field(default_factory=Stats)


class Growth(_Model):
    startMb: float | None = None
    endMb: float | None = None
    pct: float | None = None
    #: Length of the averaging window at each end of the scenario, in samples (~seconds).
    windowS: int | None = None


class Memory(_Model):
    #: physFootprint: the headline memory metric.
    footprintMb: Stats = Field(default_factory=Stats)
    #: BrowserStack's "Memory Used" headline, which is the anonymous-memory figure, not
    #: physFootprint. Kept so BrowserStack numbers can be compared like for like.
    memoryUsageMb: Stats = Field(default_factory=Stats)
    breakdown: dict[str, Stats] = Field(default_factory=dict)
    growth: Growth = Field(default_factory=Growth)


class DeviceMemory(_Model):
    usedMb: Stats = Field(default_factory=Stats)
    freeMb: Stats = Field(default_factory=Stats)
    totalMb: float | None = None


class DiskIO(_Model):
    readMbTotal: float | None = None
    writeMbTotal: float | None = None


class Frames(_Model):
    #: FPS over active seconds only (the headline FPS).
    fpsActive: Stats = Field(default_factory=Stats)
    #: FPS over all seconds, idle included (BrowserStack's definition; kept for comparison).
    fpsAll: Stats = Field(default_factory=Stats)
    activeSeconds: int | None = None
    idleSeconds: int | None = None
    slowFramePct: float | None = None
    frozenFrames: int | None = None
    frozenFramePct: float | None = None
    hangs: int | None = None
    #: Seconds a finger was moving on the screen: the time frozen frames and hangs could be seen.
    dragSeconds: float | None = None


class Network(_Model):
    rxKbTotal: float | None = None
    txKbTotal: float | None = None
    requests: int | None = None
    failed: int | None = None
    avgResponseMs: float | None = None
    p95ResponseMs: float | None = None


class Battery(_Model):
    consumedMah: float | None = None
    consumedPct: float | None = None
    appShareEstimated: bool = True
    fullChargeCapacityMah: float | None = None
    designCapacityMah: float | None = None


class Energy(_Model):
    """Xcode's Energy Impact gauge for the app: a unitless score per moment, not mAh."""

    impact: Stats = Field(default_factory=Stats)
    #: Average score per source: cpu, gpu, display, network, location, overhead.
    breakdown: dict[str, float] = Field(default_factory=dict)


class Thermal(_Model):
    avgC: float | None = None
    p90C: float | None = None
    maxC: float | None = None


class Report(_Model):
    app_size: AppSize = Field(default_factory=AppSize, alias="App size")
    app_startup_time: AppStartupTime = Field(
        default_factory=AppStartupTime, alias="App Startup Time"
    )
    cpu: Cpu = Field(default_factory=Cpu, alias="CPU")
    memory: Memory = Field(default_factory=Memory, alias="Memory")
    device_memory: DeviceMemory = Field(default_factory=DeviceMemory, alias="Device Memory")
    disk_io: DiskIO = Field(default_factory=DiskIO, alias="Disk IO")
    frames: Frames = Field(default_factory=Frames, alias="Frames")
    network: Network = Field(default_factory=Network, alias="Network")
    battery: Battery = Field(default_factory=Battery, alias="Battery")
    energy: Energy = Field(default_factory=Energy, alias="Energy")
    thermal: Thermal = Field(default_factory=Thermal, alias="Thermal")


class Step(_Model):
    name: str
    startS: float
    endS: float | None = None
    durationMs: float | None = None
    cpuP90: float | None = None
    memPeakMb: float | None = None
    fpsActiveAvg: float | None = None
    slowFramePct: float | None = None
    frozenFrames: int | None = None
    hangs: int | None = None
    netRxKb: float | None = None
    netTxKb: float | None = None
    energyAvg: float | None = None
    requests: int | None = None
    loadTimeMs: float | None = None


class Threshold(_Model):
    """A limit with a warning and an error level. ``operator`` is how the value is compared."""

    name: str
    unit: str
    warn: float
    error: float
    operator: Literal["greaterThan", "lessThan"] = "greaterThan"


class Audits(_Model):
    """Threshold verdicts, by display name. Every threshold is in exactly one list."""

    passed: list[str] = Field(default_factory=list)
    #: Above the warning level but not the error level.
    warned: list[str] = Field(default_factory=list)
    #: Above the error level.
    failed: list[str] = Field(default_factory=list)
    notMeasured: list[str] = Field(default_factory=list)


class Availability(_Model):
    startup: bool = False
    frames: bool = False
    network: bool = False
    har: bool = False
    #: True, False or "estimated".
    battery: bool | Literal["estimated"] = False
    energy: bool = False
    video: bool = False
    syslog: bool = False
    crashlogs: bool = False
    pageLoad: bool = False


class Artifacts(_Model):
    timeseries: str | None = "timeseries.csv"
    har: str | None = None
    video: str | None = None
    syslog: str | None = None
    crashlogs: str | None = None
    html: str | None = None
    docx: str | None = None
    #: Run time (elapsed_s) at which the video starts, for chart <-> video sync.
    videoOffsetS: float = 0.0


class Source(_Model):
    """Where an imported result came from. ``None`` for runs captured by this tool."""

    type: Literal["browserstack"]
    sessionId: str | None = None
    originalName: str | None = None
    #: The source's own audit verdicts, kept verbatim for reference.
    audits: dict[str, Any] = Field(default_factory=dict)


class Result(_Model):
    schemaVersion: str = SCHEMA_VERSION
    tool: Tool = Field(default_factory=Tool)
    name: str
    mode: Literal["manual", "automated"] = "manual"
    startTime: str | None = None
    endTime: str | None = None
    durationS: float | None = None
    device: Device = Field(default_factory=Device)
    package: Package = Field(default_factory=Package)
    conditions: Conditions = Field(default_factory=Conditions)
    report: Report = Field(default_factory=Report)
    steps: list[Step] = Field(default_factory=list)
    threshold: dict[str, Threshold] = Field(default_factory=dict)
    audits: Audits = Field(default_factory=Audits)
    availability: Availability = Field(default_factory=Availability)
    artifacts: Artifacts = Field(default_factory=Artifacts)
    source: Source | None = None

    def to_json(self) -> str:
        return self.model_dump_json(by_alias=True, indent=2)

    @classmethod
    def from_json(cls, text: str) -> Result:
        return cls.model_validate_json(text)

    @classmethod
    def load(cls, path: Path) -> Result:
        return cls.from_json(path.read_text(encoding="utf-8"))
