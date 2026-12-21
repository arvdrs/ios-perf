# CLAUDE.md — iOS Client-Side Performance Testing Tool

This file gives Claude Code (and any engineer) the full context for this project.
Read it before making changes. Keep it updated when decisions change.

---

## 1. What we are building

A **free, self-hosted iOS client-side performance testing tool** that replaces
BrowserStack App Performance for our team.

A tester connects a **real iPhone** by USB to a **Linux machine**, runs a business
scenario on any iOS app installed on the phone, and the tool captures the same
client-side metrics BrowserStack reports (CPU, memory, FPS / slow frames, disk,
network, API calls, battery, temperature, app size, launch time, video, device logs,
crash logs). At the end it produces a result package whose main deliverable is a
self-contained **`report.html`**, in the same spirit and layout as the BrowserStack
report the team uses today, plus per-step results BrowserStack does not provide.

### Scope

| Phase | Scope | Status |
|---|---|---|
| **Phase 1 (now)** | **Manual mode**: tester uses the app on the iPhone by hand and marks steps; tool measures everything and builds the report package | Building |
| Phase 2 (later) | Automation: record a scenario once, replay it on new builds | On hold until the WDA / Apple developer account decision |

Do **not** build Phase 2 features unless explicitly asked.

---

## 2. Hard constraints (do not violate)

1. **Zero cost.** Only free / open-source software. No paid services, no paid SDKs.
2. **Real device only.** No iOS Simulator, no emulators. Simulator numbers reflect Mac hardware and are invalid for performance.
3. **Linux is the runtime.** Testers run the tool on Linux (Ubuntu 22.04 / 24.04). Development happens on macOS, but the **core package must not depend on any macOS-only tool** (no `xcrun`, `xctrace`, `instruments`, `devicectl`, `simctl`, AppKit, etc.).
4. **No WDA and no Apple Developer account in Phase 1.** Nothing is installed or signed on the iPhone. Everything uses iOS built-in developer services over USB.
5. **No code from the client's app is needed.** The tool works with any installed app, identified by bundle ID.
6. **Mac-only features are optional plugins.** Example: an `instruments_validation` module that runs `xctrace` for accuracy cross-checks. It must live outside the core package and never be imported by it.
7. **Never store credentials** (test accounts, tokens) in code, scripts or results. Use environment variables.
8. **Client data stays local.** No uploads of IPAs, HARs, videos or results to third-party services.

---

## 3. How the tool gets its data

The iPhone exposes built-in diagnostic services (the same ones Xcode Instruments uses)
once **Developer Mode** is on and the **Developer Disk Image (DDI)** is mounted. We talk
to them with **pymobiledevice3** (open source, works on macOS, Linux and Windows).

| Metric | Source | Notes |
|---|---|---|
| CPU %, threads, context switches | DVT `sysmontap` (system monitor), per process | Filter by the app's PID |
| App memory: footprint, anonymous, compressed, purgeable, resident | DVT `sysmontap`, per process | Use **physFootprint** as the headline memory metric |
| Device memory occupied / available | DVT `sysmontap`, system attributes | |
| Disk read / write | DVT `sysmontap`, per process byte counters | Store deltas per sample |
| FPS, frames | DVT graphics instrument (Core Animation FPS) | Device-wide: app must be foreground |
| Slow frames | DVT kdebug trace (`CoreProfileSessionTap`) of the display pipeline (class 0x31, subclass 0x80): event `0x318001d4` bursts once per frame drawn | Device-wide; ~500 events/s. Event identified on iOS 27.2.1, not named by Apple: an empty `slow_frames` on another iOS means it changed. Only one kdebug session per device (not with Instruments open) |
| Frozen frames, hangs | Same kdebug session, plus HID input (class 0x05, subclass 0x23): event `0x05238080` with arg1 = 11 (digitizer) is a touch, ~130/s while a finger moves, ~1 per 0.8 s while it rests | Only seen **while a finger drags** (decided 2026-12-15): a frame gap alone cannot tell a freeze from an idle screen |
| Network up/down per app | DVT network monitor, per process | |
| API calls, response times, HAR | **mitmproxy** (`mitmdump --set hardump`) on the host's LAN address, port 8080 by default (`--har-port`; the UI's Proxy port field, kept by the browser); iPhone Wi-Fi proxy + trusted CA | Needs a build without certificate pinning. Device-wide: includes iOS and other apps' traffic. `network.har` is sanitized before it is kept: credential headers, cookies, secret-named or token-like query values (also in Location/Referer) redacted, bodies removed. No requests → `har` not measured, with the reason from the proxy's connection log. Our addon `capture/mitm_flows.py` (`-s`) writes connections, TLS accept/refuse and requests (client, scheme, host, status; never URLs) to a live event file (`IOS_PERF_PROXY_EVENTS`): mitmdump's own log is block-buffered in a file (the Homebrew binary ignores `PYTHONUNBUFFERED`), so it cannot be followed live (found 2026-12-17). Apple's own hosts always refuse the proxy (pinned) and are left out of problem messages. The port is checked free before mitmdump starts: another listener (seen 2026-12-21: a Docker container publishing 8080 on all addresses) answers the start check while mitmdump has exited, which looked like "no traffic from the iPhone". iOS's calls to Apple's own hosts that got no answer are left out of the request analysis (`analysis/network.records_from_har`; they stay in `network.har`). When the iPhone refuses the certificate, the check reads the iPhone's profile list (MCInstall, read only): a profile identifier starts with the SHA-256 of the certificate file mitm.it served, so it says whether this computer's certificate is missing, from another computer, or installed but not trusted |
| Battery mAh, capacity, current, voltage, temperature | Diagnostics service, battery registry | Phone must **not** be charging during a run |
| Energy impact per app (CPU, GPU, display, network, location, overhead) | DVT Energy gauge (`com.apple.xcode.debug-gauge-data-providers.Energy`, Xcode's Energy Impact), per PID, polled 1/s | **Decided 2026-12-15** as the per-app power measure (BrowserStack's "Application Battery" mAh is an undisclosed estimate). A unitless score, **not mAh**; valid while charging. First sample of a gauge (age 0) is a warm-up and dropped |
| App size | Installation proxy (static + dynamic disk usage) | **Decided 2026-12-17:** the size limit checks the app alone (static: `App size.appMb`); its saved data and caches (dynamic, `dataMb`) are shown beside it, as they grow with use. `installedMb` stays the total (BrowserStack's figure, used for imported runs) |
| Launch / kill app, cold / warm launch time | DVT process control + iOS's own launch signposts (`com.apple.app_launch_measurement`, via the DVT activity-trace tap, filtered on the device) | Repeat 3 to 5 times (default 5) |
| Video | DVT screenshot (full PNG, ~0.8 s each) on 2 staggered channels → ffmpeg (libx264, 960 px high, 5 fps constant timeline) | ≈ 2.7–6 captured fps; each frame is held until the next, so video time = run time from `videoOffsetS`; actual fps in `capture.json`. The iPhone's screenshot service can hang (seen 2026-12-16; restart the phone): 15 s limit per shot, `doctor` checks one, the UI warns live |
| Device logs | **os_trace relay** (structured; the plain syslog relay went silent on iOS 27.2.1) | Kept: non-Debug lines from the app's PID/executable or naming its bundle ID; written in syslog text format. **Decided 2026-12-21:** read in a child process over plain lockdown (`capture/syslog_worker.py`): at 5–6k entries/s the stream took a whole core and starved the collectors when it ran in the run process (see `docs/linux_notes.md`) |
| Crash reports | Crash report copy service | List before, flush + list after, pull new `<Executable>-*.ips` into `crashlogs/` |
| Device info | Lockdown | Model, iOS version, chip, RAM, resolution, UDID |

**iOS 17+:** developer services need the RemoteXPC tunnel. **Decided 2026-12-11:** use
pymobiledevice3's in-process, **no-root** `UserspaceRsdTunnel` on macOS and Linux — no `sudo tunneld`.
It allows **one tunnel per process**, so `ios-perf run` owns the tunnel and shares one RSD /
`DvtProvider` across all collectors; `ios-perf step` reaches the run process over local HTTP
(127.0.0.1, random port, token from the run's 0600 state file in `~/.ios-perf/runs/`;
`IOS_PERF_STATE_DIR` overrides the folder).
pymobiledevice3 is pinned at **11.75.0**. Device findings (iOS 27: DVT works without a mounted DDI;
USB always charges the phone; FPS without per-frame timing; M7 artifact findings) are in
`docs/device_notes.md` — read it before device work.

**Important:** pymobiledevice3 module paths and APIs change between major versions.
**Pin the version** in `pyproject.toml` and **verify imports against the installed
version** (read the installed source) instead of relying on memory or old examples.
Wrap every pymobiledevice3 call behind our own `device/` adapter layer so version
changes are contained in one place.

---

## 4. Tech stack

| Layer | Choice |
|---|---|
| Language | Python 3.11+ |
| Packaging | `pyproject.toml`, installable with `pipx` |
| Device access | pymobiledevice3 (pinned) |
| Network capture | mitmproxy (run as a subprocess / addon that writes HAR) |
| Video | ffmpeg (subprocess; from PATH, `IOS_PERF_FFMPEG`, or the `imageio-ffmpeg` pip package) |
| Data | pandas, numpy |
| CLI | Typer |
| Report | Jinja2 template → single self-contained `report.html` with Chart.js inlined (no CDN at view time) |
| Word summary | python-docx |
| Tests | pytest; device tests marked `@pytest.mark.device` |
| Lint / format | ruff, black; type hints everywhere; mypy on `analysis/` and `reports/` |
| CI | GitLab CI on Linux runners: lint + unit tests (no device) |

---

## 5. Repository layout

```
ios-perf-tool/
├── CLAUDE.md
├── README.md
├── pyproject.toml
├── src/ios_perf/
│   ├── cli.py                 # Typer app: doctor, run, step, stop, report, compare, ui
│   ├── events.py              # `run --events`: progress as JSON lines on stdout (for the UI)
│   ├── doctor.py              # doctor check engine over a DeviceProbe (no pymobiledevice3 import)
│   ├── config.py              # thresholds, sample rates, paths (YAML + env overrides)
│   ├── tools.py               # finds ffmpeg / mitmdump: env var, PATH, pip packages (no root)
│   ├── device/                # adapter over pymobiledevice3 (ONLY place that imports it)
│   │   ├── types.py           # plain types + DeviceProbe protocol (no pymobiledevice3 import)
│   │   ├── connection.py      # discover, lockdown, no-root tunnel, exception translation
│   │   ├── setup.py           # DVT round trip, DDI list/mount, LiveProbe (used by doctor)
│   │   ├── info.py            # device identity, battery state
│   │   ├── instruments.py     # Instruments channels, app lookup/launch, app info + size, screenshots
│   │   └── logs.py            # os_trace log stream, crash report list/pull
│   ├── app/
│   │   └── launch.py          # cold & warm launch timing from launch signposts (device calls behind LaunchOps)
│   ├── collectors/            # asyncio tasks on one shared tunnel; pure parser + async loop each
│   │   ├── base.py
│   │   ├── sysmon.py          # cpu, threads, ctx switches, memory, disk, device memory
│   │   ├── graphics.py        # fps, frames
│   │   ├── frames.py          # slow_frames from per-frame times in the display kdebug trace
│   │   ├── network.py         # per-process bytes
│   │   ├── energy.py          # per-app Energy Impact score and its breakdown
│   │   └── battery.py         # mAh, capacity, current, voltage, temperature
│   ├── capture/
│   │   ├── har_proxy.py       # mitmproxy control → network.har
│   │   ├── mitm_flows.py      # mitmproxy addon (-s): live event file, never imported by ios-perf
│   │   ├── video.py           # screenshots → video.mp4
│   │   ├── syslog.py          # app log filter → syslog.txt; SyslogProcess runs it in a child
│   │   ├── syslog_worker.py   # the child: own lockdown connection, os_trace stream → syslog.txt
│   │   └── crashlogs.py       # select the app's new crash reports
│   ├── session/
│   │   ├── capture.py         # M4: tunnel + collectors + app watcher → records, 15 s CSV flush
│   │   ├── artifacts.py       # M7: starts/stops syslog, video, crash logs, HAR proxy; keeps errors
│   │   ├── preflight.py       # checks before recording: screen capture, proxy + CA; fail = no run
│   │   ├── package.py         # M4: records → timeseries.csv, result.json, capture.json, reports
│   │   ├── controller.py      # run lifecycle: record → steps (terminal + control server) → stop → package
│   │   ├── control.py         # local control: 127.0.0.1 HTTP + token, state file ~/.ios-perf/runs/<pid>.json
│   │   └── steps.py           # step timeline (run seconds), name rules, journey YAML + cursor
│   ├── analysis/
│   │   ├── binning.py         # 1 s binning rules (shared by importer and collectors), coverage
│   │   ├── aggregate.py       # avg, p50, p90, p95, max, totals; overall + per step
│   │   ├── frames.py          # slow / frozen frames, idle vs active seconds
│   │   ├── memory.py          # growth detection
│   │   ├── network.py         # HAR analysis: failures, slowest, busiest hosts, p95
│   │   ├── thresholds.py      # audits pass/fail/not-measured
│   │   └── compare.py         # run vs baseline
│   ├── reports/
│   │   ├── result_json.py     # build result.json (schema in section 7)
│   │   ├── timeseries.py      # timeseries.csv
│   │   ├── html.py            # report.html
│   │   ├── headlines.py       # each section's headline numbers, shared by report.html and summary.docx
│   │   ├── docx_summary.py    # summary.docx
│   │   └── templates/report.html.j2
│   ├── importers/
│   │   └── browserstack.py    # parse a BrowserStack report package into our result model
│   └── ui/                    # `ios-perf ui`: local web page (stdlib HTTP server, no framework)
│       ├── server.py          # 127.0.0.1 server, token link → cookie, JSON API, result files
│       ├── runner.py          # one `ios-perf run --events` child at a time; its events → state
│       ├── devices.py         # device list + installed apps (lockdown only, no tunnel), doctor child
│       ├── icons.py           # app icons from SpringBoard (lockdown), cached in ~/.ios-perf/icons/
│       ├── runs.py            # result packages list, compare (reports.build with a baseline)
│       ├── models.py          # iPhone marketing names
│       └── static/            # index.html, app.js, app.css, logo.svg (no CDN, system fonts)
├── plugins/
│   └── instruments_validation/   # macOS-only, optional, never imported by src/
├── tests/
│   ├── fixtures/browserstack_sample/   # the real BrowserStack package (see section 9)
│   ├── unit/
│   └── device/                             # needs a real iPhone; skipped in CI
└── install/
    └── install_linux.sh       # M8: no-sudo install (uv + pip `tools` extra); checks usbmuxd
```
(No `tunneld.service`: the iOS 17+ tunnel runs in-process without root, see section 3.)

Rule: **only `src/ios_perf/device/` and `src/ios_perf/app/` and `collectors/` import pymobiledevice3**, always through `device/` helpers where possible.

---

## 6. CLI (Phase 1)

```bash
ios-perf doctor                                   # device found? paired? dev mode? DDI? tunnel? battery not charging?
ios-perf run --app <bundle_id> --name "<run name>" [--launches 5] [--background-app <id>] [--journey journeys/x.yaml] [--no-har]
ios-perf step <step_name>                          # mark the start of a step (works from another terminal)
ios-perf stop                                      # end run, pull logs/crashes, build result package
ios-perf report <results_dir>                      # rebuild report from saved data
ios-perf compare <run_a_dir> <run_b_dir>           # build-to-build comparison
ios-perf import-browserstack <zip_or_dir>          # convert a BrowserStack package to our format
ios-perf ui [--port 8765] [--no-browser]           # the same, from a local web page (below)
```

**Decided 2026-12-16: `ios-perf ui`**, a local web page for testers who should not need the
commands. Layout follows a device-cloud "live" flow (device rail → app grid → start panel → session
workspace with a phone frame, a tool rail and a step panel → result card), with our own branding,
system fonts and no third-party names or assets. Rules:
- The UI process **never opens a tunnel** (one per process): each test is a child
  `ios-perf run --events` (progress as JSON lines on stdout, log on stderr); doctor is a child
  `ios-perf doctor --json`. The UI itself only uses lockdown (device list, installed apps).
- Steps go through the run's control server; **stop = SIGINT** to the child (same as Ctrl+C), so a
  stop always writes the package. A second SIGINT before recording cancels.
- The phone frame shows the video capture's newest PNG (`GET /frame` on the control server):
  no extra device load, a view only (remote control needs WDA, Phase 2).
- Security: listens on 127.0.0.1 only; Host header checked; access by a token link
  (`~/.ios-perf/ui_token`, 0600; next to `IOS_PERF_STATE_DIR` when set) that sets an HttpOnly,
  SameSite=Strict cookie; POSTs must be JSON; result files served only from inside `results/`.
- App icons come from the iPhone's SpringBoard service (lockdown, no tunnel), one background job per
  phone when its app list loads, kept as `icons/<bundle id>.png` next to the runs state folder
  (refreshed after 7 days), so the Runs page shows them when the phone is unplugged. No icon → the
  app's letter tile.
- Visual rules (2026-12-16; the tool-wide design language is in section 10): text sizes
  11/12/13/14/16/20/22 px only; spacing on a 4 px grid; the session screen is dark throughout (the side panel re-colours the shared components through CSS
  variables); IDs (bundle ID, result folder) go in tooltips, not on cards and rows.
- Compare = `reports.build.build_reports(run, baseline)`: it rewrites the newer run's `report.html`
  with the comparison section.
- **Decided 2026-12-17: no recording unless every requested capture works.** `ios-perf run` (CLI and
  UI) runs `session/preflight.py` once the developer services are open, before launch timing:
  iPhone and app ready; screen capture (one screenshot within 10 s, when video is on); API calls
  (a check-only proxy on the run's port, the app opened and restarted once if idle 10 s, at least
  one HTTPS request from the iPhone answered within 30 s, when HAR is on). A failed check exits
  with the fix (exit 1, no results folder); the UI shows the checklist live (`check` events, phase
  `checking`) and a "Not ready to record" card with a Try again button. USB power is a note, never
  a blocker (USB always charges the phone). There is no flag to skip the checks: turn the capture
  off instead (`--no-video`, `--no-har`).
- While recording, `run --events` sends `capture` events every 3 s (video frames, time since the
  last frame, proxy connections and requests from the iPhone; no URLs). The session screen warns when the
  iPhone sends no screen images or no traffic reaches the proxy, while the tester can still act;
  the result card lists each requested artifact that is missing, with the reason from
  `capture.json`. The proxy address is shown before the test starts (`<name>.local` on macOS).

An optional `--journey` YAML lists expected step names so the tester gets prompts and names stay
consistent across runs:

```yaml
app: com.example.clientapp
steps: [login, dashboard_load, portfolio_view, fund_details, transactions_scroll, logout]
```

Run lifecycle:
1. Health check (fail fast with a clear message), then the checks before recording (above): a
   failed check stops the run before anything is recorded.
2. Launch timing: N cold launches, then N warm launches (tool kills/launches the app itself;
   `--launches 0` skips it). **Decided 2026-12-11:** this runs *before* the collectors start, so the
   timeseries, memory growth and steps cover only the scenario, not the tool's own launches.
3. Start syslog, video, HAR proxy, collectors.
4. Leave the app open → tester performs the scenario, marking steps.
5. `stop` → stop everything, pull crash reports, compute analysis, write the result package.

Results folder: `results/<app>_<name>_<YYYY-MM-DD_HHMM>/`

---

## 7. Data model

### 7.1 Sample (one row per second in `timeseries.csv`)

```
ts_ms, elapsed_s, step,
cpu_pct, threads, ctx_switches,
mem_footprint_mb, mem_anon_mb, mem_compressed_mb, mem_purgeable_mb, mem_resident_mb,
dev_mem_used_mb, dev_mem_free_mb,
disk_read_kb, disk_write_kb,
fps, frames, slow_frames, frozen_frames, hangs, drag_s,
net_rx_kb, net_tx_kb,
energy, energy_cpu, energy_gpu, energy_display, energy_net, energy_location, energy_overhead,
battery_mah, battery_pct, current_ma, voltage_mv, temp_c
```
Missing values are empty, never 0 (0 means measured zero).

- `slow_frames`: frames slower than 16.67 ms in that second (needed for per-step slow-frame %).
- `step` (our runs): the step that started at or before that second (a step lasts until the next
  one starts; empty before the first). `steps[].startS` / `endS` are run seconds with ms precision,
  so a step's window covers seconds `startS <= s < endS`. Step names: letters, digits, spaces and
  `_ - . : / ( ) +`, ≤ 64 chars. `steps[].requests` stays empty until HAR capture (M7).
- `battery_mah`: cumulative mAh consumed since the run started (BrowserStack's series is the same).
  Device-wide; negative while charging. A run that saw charging stores the series but reports
  battery consumption as not measured. **Decided 2026-12-17:** a report without a battery
  measurement (every USB run) leaves battery out entirely: no battery figure, mAh chart, mAh column,
  "Data captured" row or definition; the section is "Power Usage" with Energy impact only
  (`ReportContext.battery_measured`). Imported BrowserStack runs keep their battery figures.
- `ctx_switches`: cumulative counter (last value in the second).
- `cpu_pct` (our runs): sysmontap `cpuUsage`, **per-core** (100 = one core busy); `result.json`
  says `"normalization": "per-core"` and `device.cpu` gives the core count. Confirm vs BrowserStack in M9.
- Memory columns are **MiB** (1024² bytes), as Xcode/Instruments show "MB". `dev_mem_used_mb` =
  active + wired + compressor pages, `dev_mem_free_mb` = physical − used (16 KiB pages).
- `fps` / `frames` are device-wide (Core Animation). `slow_frames` (our runs, decided 2026-12-15) comes
  from the frame trace, per frame, filled (0 or more) for every second the trace ran; the slow-frame %
  divides it by the graphics `frames` of active seconds (the two counts agree within ~3 %).
- `frozen_frames` / `hangs` (our runs): counted in the second where the stall began; `drag_s`: seconds
  a finger was moving on the screen. All three are filled (0 or more) while the frame trace runs.
  With no drag time, frozen frames and hangs are **not measured** (`Frames.dragSeconds` says why).
  Frozen frame % = frozen frames / all graphics `frames`.
- `energy*` (our runs): Xcode's Energy Impact score for the app, a level per second (averaged when
  binned, never summed). `energy` is the total; `energy_overhead` (radio wake-ups) is part of
  `energy_net`. Unitless, not mAh.
- Disk and network units are decimal: 1 KB = 1000 bytes, 1 MB = 1000 KB (BrowserStack's convention,
  so the copied thresholds keep their meaning).
- Binning to 1 s: counters (disk, network, frames, slow_frames, frozen_frames, hangs, drag_s) are summed, levels averaged. A source
  sampling slightly slower than 1 Hz (BrowserStack: ~1.1 s) leaves some seconds empty; that is
  expected and stays empty in the CSV and the statistics, never interpolated. **Decided
  2026-12-17:** the report's charts draw the line straight across a short gap (neighbours ≤ 3 s
  apart, 5 s for temperature/battery), as BrowserStack's charts join samples taken 0.7–2 s apart;
  the tooltip says "no sample" there. Chart.js 4.6's numeric `spanGaps` still splits at null
  points, so `report.html.j2` bridges them itself (`points()`).

### 7.2 `result.json`

The model lives in `src/ios_perf/model.py` (pydantic v2). Additions to the sketch below, decided in M1:
`Memory.memoryUsageMb` (BrowserStack's memory headline, see section 9), `Frames.fpsAll` (FPS with idle
seconds, for comparison with BrowserStack), `Frames.frozenFramePct`, `Network` p95/failed,
`Battery.fullChargeCapacityMah` / `designCapacityMah`, `Thermal.p90C`, `Memory.growth.windowS`,
`threshold` keyed by our metric keys (`config.default_thresholds()`), extra `availability` flags
(`syslog`, `crashlogs`, `pageLoad`), and `source` (provenance of imported runs; `null` for our own runs).
`tool.backend` is `"browserstack-import"` for imported runs.
M2 additions: `audits.warned` (above the warning level, below the error level; `failed` = above the
error level; every threshold is in exactly one of passed / warned / failed / notMeasured) and
`artifacts.videoOffsetS` (run second at which the video starts, for chart ↔ video sync; 0 by default).
2026-12-15 additions: `Frames.dragSeconds`, `steps[].hangs`, `report.Energy` (`impact` stats + average
`breakdown` per source), `steps[].energyAvg`, `availability.energy`.

Keep **BrowserStack-compatible top-level keys** so old BrowserStack reports and our runs can be
compared with the same code (`importers/browserstack.py` maps their JSON into this shape).

```json
{
  "schemaVersion": "1.0",
  "tool": {"name": "ios-perf", "version": "0.1.0", "backend": "linux"},
  "name": "Sample app build 190000",
  "mode": "manual",
  "startTime": "...", "endTime": "...", "durationS": 0,
  "device": {"name": "", "model": "", "osVersion": "", "cpu": "", "ramMb": 0, "resolution": "", "udid": ""},
  "package": {"bundleId": "", "name": "", "version": "", "build": ""},
  "conditions": {"charging": false, "tempStartC": 0, "tempEndC": 0, "network": "", "proxy": true},
  "report": {
    "App size": {"installedMb": 0},
    "App Startup Time": {"cold": {"samplesMs": [], "p50": 0, "p90": 0}, "warm": {"samplesMs": [], "p50": 0, "p90": 0}},
    "CPU": {"avg": 0, "p90": 0, "max": 0, "normalization": "per-core|all-cores", "threads": {}, "contextSwitches": {}},
    "Memory": {"footprintMb": {"avg": 0, "p90": 0, "max": 0}, "breakdown": {}, "growth": {"startMb": 0, "endMb": 0, "pct": 0}},
    "Device Memory": {"usedMb": {}, "freeMb": {}, "totalMb": 0},
    "Disk IO": {"readMbTotal": 0, "writeMbTotal": 0},
    "Frames": {"fpsActive": {"avg": 0, "p10": 0, "p90": 0, "max": 0}, "activeSeconds": 0, "idleSeconds": 0,
               "slowFramePct": 0, "frozenFrames": 0, "hangs": 0},
    "Network": {"rxKbTotal": 0, "txKbTotal": 0, "requests": 0, "failed": 0, "avgResponseMs": 0, "p95ResponseMs": 0},
    "Battery": {"consumedMah": 0, "consumedPct": 0, "appShareEstimated": true},
    "Thermal": {"avgC": 0, "maxC": 0}
  },
  "steps": [
    {"name": "login", "startS": 0, "endS": 0, "durationMs": 0,
     "cpuP90": 0, "memPeakMb": 0, "fpsActiveAvg": 0, "slowFramePct": 0, "frozenFrames": 0,
     "netRxKb": 0, "netTxKb": 0, "requests": 0, "loadTimeMs": 0}
  ],
  "threshold": {},
  "audits": {"passed": [], "failed": [], "notMeasured": []},
  "availability": {"startup": true, "frames": true, "network": true, "har": true, "battery": "estimated", "video": true},
  "artifacts": {"timeseries": "timeseries.csv", "har": "network.har", "video": "video.mp4",
                "syslog": "syslog.txt", "crashlogs": "crashlogs/", "html": "report.html", "docx": "summary.docx"}
}
```

---

## 8. Metric definitions (single source of truth — show them in the report)

| Metric | Definition |
|---|---|
| Cold start | App fully terminated (killed by the tool) → launch → first frame the app presents. Measured by iOS's own `ApplicationFirstFramePresentation` signpost (Begin when SpringBoard handles the launch request, End in the app at its first frame), on the device's clock. p50/p90 over N runs. Apple calls this a "warm launch"; Apple's "cold" is the first launch after a reboot, which the tool does not do. |
| Warm start | App in background (the tool opens `--background-app`, Settings by default) → brought to foreground → first frame: `ApplicationActivationFirstFramePresentation` with `ActivationFlag=0` (Apple: "resume"). A launch where iOS had ended the app in the background is not counted. |
| CPU % | App process CPU from sysmontap. **Label normalization explicitly** (per-core can exceed 100 %; all-cores divides by core count). BrowserStack appears to use all-cores; confirm during validation. |
| Memory | physFootprint (MB). Also report breakdown. |
| Active second | A second in which the screen rendered at least 1 frame per second (fps ≥ 1), or a screenshot diff. A sample with fps < 1 but a stray frame (counter covering several seconds) is idle. |
| Idle second | No screen change. Excluded from FPS averages (BrowserStack includes them, which deflates its average). |
| Slow frame % | Share of active-second frames rendered slower than 16.67 ms (BrowserStack definition). Our runs: a frame is slow when it came > 20 ms after the previous one while the screen was animating (gap < 700 ms and a neighbouring gap ≤ 20 ms), so the first frame after a pause and isolated updates (cursor blink) are not counted; a steady < 50 fps animation counts only at its edges. Constants in `collectors/frames.py`. |
| Frozen frame | No new frame for ≥ 700 ms while the screen should be changing. Our runs: while a finger keeps moving on the screen (touches < 50 ms apart, no break > 100 ms). Freezes after a tap or flick (finger lifted) are not seen. Frozen frame % = frozen / all frames. |
| Hang | UI frozen ≥ 2 s. Our runs: no new frame for ≥ 2 s while a finger moves (also a frozen frame). |
| Memory growth | Mean footprint over the last 60 s vs the first 60 s of the scenario (exclude launch timing phase); window shrinks to a quarter of the series for short runs. |
| Battery consumed | Δ mAh between start and end with phone unplugged; % of full capacity. App share is an estimate. |
| Energy impact | Xcode's per-app Energy Impact gauge: iOS's estimate of the energy the app costs each second, split into CPU, GPU, display, network (radio wake-ups = overhead) and location. Unitless score, not mAh (Apple publishes no conversion); valid while charging. Compare between runs of the same app on the same phone. No threshold. |
| Screen load time | From step marker to the screen becoming stable (no visual change for 1 s), minus the stability window. |

If data for a metric is not available, put it in `audits.notMeasured` and show **"Not measured"**
in the report. **Never show 0 or a pass for missing data** (BrowserStack does this for launch time).

### Default thresholds (copied from the BrowserStack report; configurable)

| Metric | Warn | Error |
|---|---|---|
| App launch time | > 3000 ms | > 4500 ms |
| Installed app size | > 100 MB | > 150 MB |
| Slow frames | > 25 % | > 37.5 % |
| Frozen frames | > 0.1 % | > 0.15 % |
| Avg CPU | > 20 % | > 30 % |
| Avg memory | > 250 MB | > 375 MB |
| Total disk reads | > 100 MB | > 150 MB |
| Total disk writes | > 20 MB | > 30 MB |
| Total network downloads | > 20000 KB | > 30000 KB |
| Page / screen load time | > 2000 ms | > 3000 ms |

---

## 9. Test fixture: real BrowserStack report

`tests/fixtures/browserstack_sample/` contains the BrowserStack package for
a client app (build 190000), iPhone 15 Pro Max, iOS 17.3.1, 18 Nov 2026, ~13 min manual session:

- `report.html` — all data is embedded as JSON in `window.__EMBED__={...};window.__VIDEO__=...`
  Extract with a regex on `window.__EMBED__=(\{.*?\});window.__VIDEO__`.
  Key sections: `report` (time series + metadata per metric), `aggregated`, `threshold`,
  `device`, `package`, `audits`, `__netlogs` (279 rows).
- `summary.docx` — narrative summary; use it as the layout reference for our `summary.docx`.
- `network_logs.har`, `har_contents.csv` — 279 requests.
- `video.mp4` — 5 fps.
- `diagnostic_logs.zip` — `syslog.txt` (~14k lines), empty `crashlog.zip`.

Known facts in this fixture (use as test assertions for the importer/analysis):
- App size 219.43 MB; CPU avg 0.73 / p90 2.28 / max 7.63
- Memory: BrowserStack's headline "Memory Used" avg 184.44 / max 286.46 MB is its `memoryMB`, which
  equals the **anonymous** breakdown, *not* physFootprint. physFootprint is avg 173.71 / max 281.97 MB.
  The importer keeps both (`memoryUsageMb` and `footprintMb`); our headline and the Avg memory
  threshold use footprint.
- FPS avg 23.74 including idle; 263 of 703 frame samples are 0 fps; active-only avg ≈ 37.9
- Slow frames 3.22 % (= jankyFrames / frames); disk read 12.69 MB / write 13.34 MB; 279 API requests,
  avg 2340.73 ms; 15 requests returned HTTP 500
- App startup NOT captured (loadTime 0, type NA) → our importer must mark it "not measured"
- Memory grew ~85 MB → ~252 MB (+196 %) on BrowserStack's headline (anonymous); on physFootprint it is
  84.8 → 235.0 MB (+177 %), which is what our result reports
- Not provided by BrowserStack iOS: frozen frames, hangs, page/screen load → "not measured"

**The fixture files are gitignored** (only its README is committed): `network_logs.har` and the copy
inside `diagnostic_logs.zip` contain live Authorization headers, API keys, cookies and a password.
Copy the package in locally to run the fixture tests; they skip when it is absent. To share it via git,
first strip credentials from both HAR copies.

Client data: this fixture is internal. Do not publish it if the repo is ever open-sourced; keep it
out of public mirrors (or replace with a synthetic fixture).

---

## 10. Report requirements (`report.html`)

Single self-contained file (inline CSS/JS/data). **Decided 2026-12-15:** the video is stored inside
`report.html` (base64, played from a local blob URL) when it is ≤ 25 MB (`html.EMBED_VIDEO_MAX_BYTES`),
because a sibling `video.mp4` does not load when the report is opened on its own (an e-mailed copy, an
app's preview pane). Bigger videos stay a sibling file; the report then offers a file picker /
drag-and-drop if the file is missing.
Chart.js **4.6.3** is vendored at `src/ios_perf/reports/vendor/` (MIT, npm integrity hash in its
README) and inlined; never load it from a CDN. `report.html` and `summary.docx` both render from
`reports/context.py` + `reports/narrative.py` + `reports/headlines.py` (every section's headline
numbers), so their numbers and wording agree. **Decided 2026-12-15:** `summary.docx` follows the
report's sections in the same order (metric sections under "Test Results"; Test Conditions as its
last section), without the charts and video; its request and error tables keep the top 10 (failed requests: 20).
URLs are shown without query strings (they can carry tokens). Memory growth ≥ 50 % is listed as a
top issue (`narrative.MEMORY_GROWTH_ISSUE_PCT`).
Layout (decided 2026-12-15): follows the BrowserStack report the team uses: a top bar, the run's
video in a sticky left column, a player bar (play, scrubber with step ticks) along the bottom that
moves a cursor across every chart; clicking a chart, a step start, a request or an error time seeks
there. Without a playable video the player drives a timer. Our own branding only (no BrowserStack name or assets).
**Decided 2026-12-16: one design language for the UI, `report.html` and `summary.docx`**, so a report
can go to a client or stakeholder as is: minimal and light, one teal accent (`#0d9488`, darker
`#0f766e` for text), slate greys (`#0f172a` text, `#475569` secondary, `#94a3b8` faint, `#e2e8f0`
lines, `#f4f6fa` page), system fonts (Calibri in Word), text sizes 11/12/13/14/16/20/22 px (28 px for
the report title only), spacing on a 4 px grid, hairline borders instead of shadows and grids, and
colour only where a value has a status (green `#15803d` / amber `#b45309` / red `#b91c1c` text on a
tint; grey for not measured), shown as a soft pill or a dot, never an arrow. The report opens with a
cover: app and version, a verdict (Needs attention / Review the warnings / All measured checks
passed) with the failed / warning / passed / not measured counts, and the test facts. Charts: the
teal-led series palette, a soft area under single-series lines, monotone smoothing (never past the
measured values), dashed step lines whose labels are skipped where they would overlap.
Logo (placeholder until a final icon, 2026-12-16): a white gauge on a dark slate (`#0f172a`)
rounded square, `ui/static/logo.svg`, inlined in the report's top bar and tab icon; never a third-party mark.
Sections, in order (ids in brackets). **Decided 2026-12-17:** the measurements come first, with the
issues and audits right after the launch figures, then the summary (observations only), limits and
steps, then the diagnostic logs; test conditions and definitions are a window.
1. Header [header]: the cover: app, version, bundle ID, verdict and audit counts, device, iOS, date, duration, test name, mode
2. App size and App launch [launch]: headline numbers, cold/warm samples, p50/p90; the app size
   card shows the app / data-and-caches split as a bar and three rows
3. Issues and audits [issues]: Issues Detected (top issues in plain language), Passed Audits, Not Measured
4. Metric sections [charts], each with headline numbers (coloured by threshold status, ⓘ = definition)
   and its chart with step markers: UI rendering (FPS + slow frames/s), memory, CPU, device memory,
   temperature, power (energy impact; battery mAh only when measured), disk, network data
5. Network logs [network]: totals, a bulleted summary (status split and timings, slowest requests,
   busiest hosts), searchable / sortable / paged request list (errors only, type filter, raw HAR
   download), busiest hosts table
6. Summary [conclusion]: Observations (the narrative lines), with "How the test behaved" folded under it
7. Results against limits [limits] (threshold table with status colours)
8. Per-step table [steps]: duration, CPU p90, memory peak, FPS (active), slow frames, frozen/hangs, network, energy, requests, load time
9. (When a baseline is given) comparison table with deltas [comparison]
10. App errors [app-errors]: the app's error lines from the device log, deduplicated, with seek times
11. Diagnostic logs [diagnostics]: log summary, most repeated errors (all processes), crash reports,
   log downloads
- Test conditions and metric definitions [conditions]: not a section but a window (`<dialog>`) opened
  by the "Test conditions" button in the top bar (or a `#conditions` link); printed as the last page.

Must open offline in any browser. Must render the BrowserStack fixture via the importer
(this is the first acceptance test of the report).

---

## 11. Development workflow

- Develop on macOS. **Never add macOS-only calls to `src/`.**
- Unit tests run without a device and use fixtures. Device tests: `pytest -m device`.
- GitLab CI (Linux runner): ruff, black --check, mypy (analysis/reports), pytest (unit only).
- **Weekly Linux check** on a physical Linux machine with the iPhone connected: `ios-perf doctor`
  and one full manual run. Record issues in `docs/linux_notes.md`.
- Small commits, one milestone task each, pushed straight to `main` (decided 2026-12-16: one
  developer, no review, no CI on GitHub; no branches or PRs). Update this file when a decision changes.
- Log with `logging` (no prints); a `--verbose` flag raises the level.
- Any long-running capture must stop cleanly on Ctrl+C and still write partial results.

---

## 12. Milestones (Phase 1)

| # | Milestone | Needs iPhone | Acceptance |
|---|---|---|---|
| M1 | Repo scaffold, pyproject, CI, result model, BrowserStack importer | No | Importer parses the fixture; asserts in section 9 pass — **done 2026-12-10** |
| M2 | Analysis engine + `report.html` + `summary.docx` | No | Report renders from the imported fixture; launch shows "Not measured"; FPS shows active vs idle — **done 2026-12-10** |
| M3 | `doctor`: device discovery, pairing, developer mode, DDI, tunnel, charging check | Yes | Clear pass/fail per check on macOS and Linux — **macOS done 2026-12-11** (iPhone 14 Plus, iOS 27.2.1); **Linux done 2026-12-12** (Ubuntu 26.04.1, Python 3.14: 11 PASS, 1 WARN charging; phone already trusted via usbmuxd's pair record) |
| M4 | Collectors: sysmon, graphics, network, battery → `timeseries.csv` | Yes | 1 Hz samples for a 5-minute manual session, no gaps > 2 s — **done 2026-12-11 on macOS** (5-min Chrome session, max gap 1 s); **Linux 2026-12-12:** 202 s Chrome run, no gap > 2 s, but network 159/202 s and battery 177/202 s (vs ~300/300 on macOS; suspected event-loop load from a 7.6k/s log stream, see `docs/linux_notes.md`); Longer Linux session **counted 2026-12-21** (decided by the user): a 211 s Chrome run from the UI (stopped early with Stop, short of 5 min) with every capture on, no gap > 1 s, coverage 90–100 %. **2026-12-21:** 249 s run with the new frame trace and energy collectors: no gap > 2 s, but network 202/249 s; the run process sat at ≥ 95 % of one core for 111 s, and coverage drops while it is pinned. **A/B confirmed the cause:** with `--no-syslog` network 94 %, battery 100 %, never ≥ 95 % CPU, video 7.1 fps (vs 4.2); the device log stream starves the event loop. **Fixed 2026-12-21:** the log runs in a child process; same scenario with the log on: network 93 %, battery 100 %, never ≥ 95 % CPU (details in `docs/linux_notes.md`) |
| M5 | Session flow: run / step / stop; per-step tagging | Yes | Steps appear in result.json and report — **done 2026-12-11 on macOS** (live Settings run, steps marked from another process); **Linux 2026-12-12:** 4 steps marked from separate processes, all in result.json and report |
| M6 | Launch timing (cold/warm) | Yes | 5 cold + 5 warm values, p50/p90 — **done 2026-12-11 on macOS** (Calculator and Chrome, 10/10 launches each); **Linux 2026-12-12:** Chrome 10/10, cold p50 135 ms, warm p50 56 ms |
| M7 | HAR proxy, video, syslog, crash logs | Yes | All artifacts present and linked in report — **done 2026-12-11 on macOS** (Chrome via the iPhone's Wi-Fi proxy: 352 requests in the HAR and report); **Linux 2026-12-12:** syslog, video (4.7 fps), crashlogs present and linked; HAR not yet tried on Linux (`--no-har`); **HAR on Linux done 2026-12-21** (Myntra from the UI, proxy on port 8888: 199 requests, credentials redacted, all artifacts in the report) |
| M8 | Linux install script + full Linux run | Yes | Fresh Ubuntu machine → `install_linux.sh` → full run works. **Decided 2026-12-12:** testers may have **no sudo**, so the install is user-level: `uv` + `pip install -e ".[tools]"` (ffmpeg via `imageio-ffmpeg`, mitmproxy via pip; `tools.py` finds both). **usbmuxd** is the only system package (preinstalled on Ubuntu desktop; an admin installs it once otherwise). No systemd tunnel unit. Test machine: Ubuntu 26.04.1, x86_64, Python 3.14.4, usbmuxd running, no sudo. All deps are prebuilt wheels on 3.12–3.14; unit tests pass on 3.14; on ≥ 3.13 pymobiledevice3 uses Python's own TLS-PSK instead of `sslpsk-pmd3`, **which works with the iPhone** (OpenSSL 3.5.5; no 3.12 fallback needed). **Done 2026-12-12** on that machine: `install_linux.sh` (checks usbmuxd, installs uv, venv, `tools` extra, `~/.local/bin/ios-perf` link, doctor; re-run safe, also tested on a fresh clone), `pytest -m device` 4/4, full Chrome run with launches, steps and artifacts. **Done 2026-12-21 with HAR:** the coverage drop under M4 is fixed, HAR works on Linux (M7), the checks before recording and the UI pass on Linux (validation plan steps 1b and 3, Runs page and Compare included). Details in `docs/linux_notes.md` |
| M9 | Validation: parallel run vs BrowserStack (+ optional Instruments plugin on Mac) | Yes | Comparison doc; targets: CPU/mem/FPS ±5 %, launch ±100 ms vs Instruments |

---

## 13. Things to avoid

- Simulators, emulators, jailbreaks, third-party signing services.
- Any paid dependency or cloud upload.
- Importing pymobiledevice3 outside the adapter modules.
- Reporting 0 or "pass" for metrics that were not captured.
- Hard-coded device UDIDs, bundle IDs, paths or credentials.
- Long blocking calls without timeouts on device services.
- Assuming pymobiledevice3 API names from memory — check the installed version.

## 14. Glossary

- **DVT** — developer services channel on the iPhone used by Instruments (sysmontap, graphics, process control, network).
- **DDI** — Developer Disk Image; mounted to unlock developer services.
- **RSD / tunneld** — iOS 17+ remote service discovery over a tunnel; needed for DVT on new iOS.
- **physFootprint** — the memory figure iOS uses to decide when to terminate an app.
- **HAR** — HTTP Archive; JSON log of all requests.
- **WDA** — WebDriverAgent; automation helper app. **Not used in Phase 1.**
