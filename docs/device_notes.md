# Device notes

Findings from real devices, kept so later milestones don't rediscover them. Newest first.
Never record UDIDs, serial numbers or other identifiers here.

## 2026-12-11 · M4 collectors (same phone, iOS 27.2.1)

All four collectors share one tunnel and one Instruments (DTX) connection without trouble.

* **Sysmontap rows are deltas.** Only the first two rows list every process (~745); after that a
  row lists only processes whose values changed (~60–90). An idle or suspended app therefore
  disappears from rows. "Absent" means "unchanged", so the parser keeps the app's last values, and
  a separate watcher re-reads the app's PID every 3 s (`ProcessControl`) to catch exits and
  relaunches. Without this, a backgrounded app looked like it had quit after 2 s.
* Sysmontap returns values in the order the attributes were requested (process and system). The
  `SystemAttributes` / `ProcessesAttributes` name lists only arrive in the first row; don't rely on them.
* Rows also include non-dict payloads (a bare string `'k'`): skip them.
* Process and system rows arrive every ~1.0 s with `interval_ms=1000`; the first process row has
  `cpuUsage = None`.
* System memory is in 16 KiB pages: active + inactive + wire + compressor + free + speculative =
  `physMemSize` exactly (363,711 pages = 5,683 MiB on this 6 GB phone).
* `cpuUsage` is per-core percent (SpringBoard ~1.3 while idle; system total ~30–40 on 6 cores).
* Per-app network: Xcode's network gauge (`NetworkStatistics`) gives cumulative per-PID
  `net.rx.bytes` / `net.tx.bytes` once a second; it is bound to a PID, so it is reopened on relaunch.
  Sysmontap's own per-process attributes have no network counters.
* Per-app **energy** is available too (Xcode's energy gauge, `EnergyMonitor`: `energy.cost`,
  `energy.cpu.cost`, …, per PID). Not collected yet; a candidate for the app's battery share.
* Graphics FPS arrives every ~1.015 s; the value is device-wide.
* Battery registry read takes ~30 ms over the tunnel; polled at 1 Hz.
* App info (installation proxy, 0.07 s): name, version, build, executable; disk usage is only
  reported for user apps (system apps give none → app size "Not measured").
* `ProcessControl.launch(bundle, kill_existing=False)` opens an app that isn't running.

Trial runs: Settings in the background 30 s and Calculator launched by the tool 18 s (stopped with
Ctrl+C) gave every collector data in all but the first 1–2 seconds, with no gaps.

5-minute soak (Calculator, launched by the tool, nobody using it): graphics and battery covered
296/300 s with no gaps; the tunnel and DTX connection stayed up the whole time. Calculator quit
about 19 s in (and Settings was gone from the process list afterwards too), so app CPU/memory/
network stopped there. That is correct behaviour, not a collection gap: the run now logs a warning
when the app quits or comes back, `capture.json` lists `appNotRunning` intervals, and app-column
coverage is judged only over seconds the app was running. Lesson for testers: keep the app in the
foreground and the phone unlocked during a run.

**M4 acceptance (5-minute manual session, Chrome, phone on USB):** 300/300 s with the app running;
max gap 1 s in every column (sysmon 285/300 s, graphics 296, network 295, battery 300). The
single empty seconds come from sysmontap's ~1.03 s period (two samples sometimes land in one
second), the same pattern as BrowserStack's ~1.1 s sampling. Figures were plausible: CPU 10.8 %
avg per-core (max 100), footprint 187 MiB avg / 233 max (+50 %), 17.3 MB down, 101.6 MB disk read
/ 75.6 MB written, FPS 36.2 active vs 23.8 with idle (195 active / 101 idle s), 28.6 → 30.3 °C.
Battery consumption: not measured (charging over USB).

## 2026-12-11 · M3 preparation (macOS host)

**Setup:** iPhone 14 Plus (iPhone14,8), iOS 27.2.1 (24B156), USB, macOS host with Xcode installed,
Python 3.12, pymobiledevice3 **11.75.0** (now pinned). All checks below were read-only: nothing was
installed, mounted or changed on the phone.

### What works

| Check | Result | API used (pymobiledevice3 11.75.0) |
|---|---|---|
| Discovery over usbmux | 1 device, USB | `usbmux` / `pymobiledevice3 usbmux list` |
| Pairing / trust | `TrustedHostAttached = True`, activated | lockdown `get_value()` |
| Developer Mode | on | `services.amfi` (`amfi developer-mode-status`) |
| iOS 17+ tunnel | **no root needed**, up in ~0.2 s | `remote.userspace_tunnel.UserspaceRsdTunnel(serial=udid)` |
| DVT (Instruments) | works **without a mounted DDI** | `services.dvt.instruments.dvt_provider.DvtProvider(rsd)` |
| Process list | 740 processes | `DeviceInfo(dvt).proclist()` |
| Hardware info | 6 CPUs | `DeviceInfo(dvt).hardware_information()` → `numberOfCpus` |
| Sysmontap | 1 Hz samples, ~735 processes each | `Sysmontap.create(dvt, interval=1000)` → `iter_processes()` |
| Graphics (FPS) | 1 Hz samples | `Graphics(dvt)` → `CoreAnimationFramesPerSecond` |
| Screenshot | 8.7 MB PNG in 0.9 s | `Screenshot(dvt).get_screenshot()` |
| Battery registry | full registry (47 keys) | `diagnostics battery single` |

Sysmontap per-process fields include everything the timeseries needs: `physFootprint`, `memAnon`,
`memCompressed`, `memPurgeable`, `memResidentSize`, `cpuUsage`, `threadCount`, `ctxSwitch`,
`diskBytesRead`, `diskBytesWritten`, plus `avgPowerScore` (possibly useful for the app's share of
battery use).

Battery registry: `BatteryData.AppleRawCurrentCapacity` / `AppleRawMaxCapacity` (mAh), `Voltage` (mV),
`InstantAmperage` (mA, positive while charging), `Temperature` (hundredths of °C: 2939 = 29.39 °C),
`IsCharging`, `ExternalConnected`, `CycleCount`, and `PowerTelemetryData` (accumulated system load).

### What changes the plan

1. **No `sudo tunneld` is needed.** `UserspaceRsdTunnel` runs a pure-Python TCP/IP stack in our own
   process, on macOS and Linux alike. Constraint: **one tunnel per process** (PyTCP is a process-wide
   singleton). So `ios-perf run` must own the single tunnel and share one RSD / one `DvtProvider`
   across all collectors; `ios-perf step` talks to the run process over local HTTP, never to the phone.
   The systemd `tunneld.service` in M8 becomes optional (only to share a tunnel with other tools).
2. **iOS 27 needed no DDI for DVT on this phone.** `mounter list` was empty, yet every DVT channel
   worked. `doctor` should test that developer services *answer*, and only then report the DDI
   (mounting is the fix when they don't). iOS 27 uses a new **cryptex** DDI type; mounting any iOS 17+
   DDI needs Apple's signing server (Internet) and, on Linux, a download (`mounter auto-mount`).
3. **USB always charges the phone.** `IsCharging = True` with the cable in, so a mAh delta during a
   USB run measures charging, not consumption. Options to decide in M4:
   * Run over **Wi-Fi** (pymobiledevice3 supports RemotePairing over Wi-Fi without root) with the
     cable out — the only way to get a true unplugged battery delta.
   * Keep USB and report battery as **estimated** from power telemetry (`PowerTelemetryData`,
     per-process `avgPowerScore`) instead of the mAh delta.
   `doctor` reports charging as a **warning**, not a failure, and says battery figures will be
   marked estimated / not valid.
4. **Screenshot video tops out near 1 fps** (full-resolution PNG, ~0.9 s each). The M7 target of
   "a few to ~10 fps" needs another route: downscaled screenshots, or the CoreDevice display stream
   that pymobiledevice3 11.x exposes (`display serve-web`). To evaluate in M7.
5. **FPS only, no per-frame timing.** The graphics instrument gives frames per second, not frame
   durations, so slow / frozen frames need another source (to research in M4; until then they are
   "Not measured", never 0).

### M3: `ios-perf doctor` (built 2026-12-11)

Implemented as planned below, with these changes: the iOS version check is its own row; the DDI row
is always shown (PASS "not needed" when developer services answer); `--pair` was added because
doctor never triggers the Trust dialog on its own. First real run on this phone: 9 PASS, 3 WARN
(charging over USB; ffmpeg and mitmproxy not installed), 0 FAIL. `pytest -m device` passes,
including a second tunnel in the same process (close, then reopen works).

Original plan:

All device access goes through `src/ios_perf/device/` (the only package that imports
pymobiledevice3). Each check returns PASS / WARN / FAIL / SKIP with one plain-language line and,
when not PASS, the fix. Every call has a timeout. Exit code 0 when nothing FAILs.

| # | Check | FAIL / WARN when | Fix shown |
|---|---|---|---|
| 1 | Host: usbmux daemon reachable | can't list devices | Linux: `sudo systemctl start usbmuxd`; macOS: reconnect cable |
| 2 | Device found | 0 devices; or several and no `--udid` / `IOS_PERF_UDID` | connect / pick one |
| 3 | Paired and trusted | no pair record / not trusted | unlock the phone, tap **Trust** |
| 4 | iOS version | < 17 → WARN (legacy lockdown path, untested) | — |
| 5 | Developer Mode | off | Settings → Privacy & Security → Developer Mode |
| 6 | Tunnel (iOS 17+) | userspace tunnel fails | reconnect; retry; details with `--verbose` |
| 7 | Developer services (DVT) | proclist fails | mount the DDI (check 8) |
| 8 | DDI | only checked when 7 fails: not mounted → FAIL | `ios-perf doctor --mount-ddi` (Internet; Apple signing) |
| 9 | Charging | charging / external power → WARN | battery results will be estimated |
| 10 | Battery level / temperature | < 20 % or > 40 °C → WARN | charge / let it cool |
| 11 | Optional host tools | ffmpeg / mitmproxy missing → WARN (needed in M7) | install command |

Output: a table on the terminal, plus `--json` for scripts. A device test
(`@pytest.mark.device`) runs `doctor` against the real phone; unit tests run the checks against a
fake adapter so CI needs no device.

Open questions for M3/M4:
* Wi-Fi vs USB for runs (battery validity, point 3).
* Whether `doctor --mount-ddi` should exist at all if iOS 27 never needs it (keep it for iOS 17–26).

## M6: launch timing (2026-12-11, iOS 27.2.1)

* **Source: iOS's own launch signposts.** SpringBoard and the app emit signposts in subsystem
  `com.apple.app_launch_measurement`, category `ApplicationLaunch` (the data behind Xcode's launch
  metrics). The DVT activity-trace tap (`ActivityTraceTap`) streams them. Its config takes an
  os_log predicate that the device applies: with
  `subsystem == "com.apple.app_launch_measurement" AND category == "ApplicationLaunch"` a launch
  sends ~100 rows instead of the ~3000 log rows per second of the unfiltered stream.
* Cold launch (app killed): SpringBoard (pid 37) sends `Begin` for `ApplicationFirstFramePresentation`,
  `…Responsive`, `ApplicationLaunchExtendedResponsive` and the `ApplicationActivation…` pair, all with
  one identifier; the app's process sends the `End`s, the activation one with `ActivationFlag=2`.
  Begin rows can arrive twice, and stray Begins with other identifiers never end: match by
  identifier + the app's PID.
* Warm launch (app in the background, brought back): only `ApplicationActivationFirstFramePresentation`
  ends, with `ActivationFlag=0`; the `ApplicationFirstFramePresentation` Begin never ends.
* Both ends are on the device clock (`device_time`), so the value does not depend on the
  host ↔ device clock offset (35–76 ms here). The ~20 ms from our launch command to SpringBoard's
  Begin is not part of the value.
* `dyld_metrics` (spawn → main timing) needs a debuggable (development-signed) app: not usable
  for client builds.
* Sending an app to the background without WDA: open another app (`ProcessControl.launch`).
  Switching took 50–90 ms per call; one launch of Settings once took ~29 s to return
  (SpringBoard "will wait 10.00s for app availability"), so every launch call has a timeout.
* Results (5 + 5, `ios-perf run --launches 5`): Calculator cold 252–262 ms, warm 104–114 ms;
  Chrome cold 136–229 ms (first launch slowest), warm 58–75 ms. The first, unfiltered probe saw
  Calculator cold at 320–391 ms (first launch after a long idle period).

## M7: artifacts (2026-12-11, iOS 27.2.1)

* **Device log.** The syslog relay (`com.apple.syslog_relay`) streamed ~120 lines/s at first, then
  sent **nothing** (0 lines over USB lockdown and over the tunnel, several sessions, no leftover
  processes) while the **os_trace relay** kept streaming ~1300–2100 entries/s (most of them
  Debug). We use os_trace: entries carry pid, process path, level and subsystem/category, so the
  app filter is exact. Filtering by `pid=` on the device returned nothing for Calculator, so we
  stream all processes and filter on the host. A Calculator launch: 12 entries from its own PID,
  90 entries of other processes naming its bundle ID.
* **Crash reports.** `CrashReportsManager.ls("/")` lists `/<Process>-<date>.ips` plus folders
  (`Retired`, `DiagnosticLogs`, …); `flush()` before listing moves pending reports in.
* **Screenshots.** DVT `Screenshot` returns a full-resolution PNG (~8.7 MB) in 0.74–0.86 s. Requests
  on one channel serialize; two channels staggered by 0.4 s gave 2.7–6 captured fps
  (6 fps on a mostly static Chrome screen, smaller PNGs). ~22 MB/s over the tunnel did not cause
  gaps in sysmon/graphics/network/battery (60 s run: max gap 1 s, first values within 2 s).
  **2026-12-16: the screenshot service can get stuck.** After about an hour of runs (launch timing,
  a cancelled run), every `get_screenshot()` hung with no error: the channel opened at once, no PNG
  came back, on new connections and for every app, while sysmon, graphics, energy and the frame
  trace on the same DVT connection kept working. A run then had 0 frames and ffmpeg failed with
  "Output file does not contain any stream". Cause unknown.
  **2026-12-17: seen again, and a restart fixed it.** Every run worked from 12:04 to 17:31 on 12-16.
  The next morning the first run (10:54, 20 launches) and the next (10:57, 2 launches) got 0 frames,
  so launch timing is not the trigger; it got stuck between runs, likely while the phone sat
  overnight. After an iPhone restart (power off and on), `doctor` took a screenshot in 0.9 s.
  When the UI warns "No screen images", restart the iPhone and check with `doctor` before the next run.
  Since then each screenshot has a 15 s limit (`video.SHOT_TIMEOUT_S`), a stuck channel stops and
  is reported in words, `doctor` takes one screenshot ("Screen capture (video)", WARN when none
  comes in 10 s) and `run --events` reports frames live so the UI warns while recording.
* **Proxy log is not live (2026-12-17).** mitmdump's stdout to a file is block-buffered (8–14 KB
  chunks; the Homebrew `mitmdump` is a frozen binary that ignores `PYTHONUNBUFFERED`), so a
  pre-recording check that read it saw 0 connections while the iPhone made 46 in 20 s, and the
  UI's live "no traffic" warning could fire falsely. Our addon `mitm_flows.py` writes its own
  event file, flushed per line; hooks `client_connected`, `tls_established_client`,
  `tls_failed_client`, `response`, `error` work on mitmproxy 12.3.1. With the proxy set, the
  idle iPhone still connects every second or so, nearly all to `gateway.icloud.com` (pinned,
  refused); an HTTPS call that decrypts (e.g. `clients3.google.com` 204) usually comes within
  seconds, and opening the app adds its own.
* **HAR.** `enable_http_archive_logging` does not give a HAR without an Apple-private entitlement
  (apps log `Entitled for HAR logging … = 0`). CFNetwork's "Summary" log lines
  (`Task <uuid> summary for task success {transaction_duration_ms=…, response_status=…}`) give
  per-request timing and status **without a proxy and without URLs**: a possible fallback for
  pinned apps. We use mitmproxy (`mitmdump --set hardump=…`, written on SIGINT).
* **HAR live run** (Chrome, phone proxy → Mac:8080, mitmproxy CA trusted): 352 requests
  (275 × 200, 5 failed), avg 0.30 s, p95 0.82 s. Requests before the CA was trusted failed TLS
  (`client does not trust the proxy's certificate for <host>`); mitmdump logs this with
  `flow_detail=0` (hosts only, no URLs), which the tool now parses to explain an empty HAR.
  The traffic is device-wide (Apple location / Spotlight services, Safari on mitm.it).
  The first name-based redaction missed `accessKey`, `sigh`, `af_sig` (a JWT): names now match
  broadly and token-like values (≥ 20 chars of letters+digits, or `eyJ…`) are redacted whatever
  the name.
* **Log volume.** Chrome logged 58k Debug lines in 72 s (11 MB); Debug is now dropped. While
  browsing, Chrome still logs ~70 Notice/Info lines/s (com.apple.network, WebKit, UIKit).
* Starting mitmdump and listing crash reports took ~10 s; that now happens before the run clock
  starts, so the timeseries and video start together (video offset 0.09 s).

## Frame-timing spike (2026-12-15, iPhone 14 Plus, iOS 27.2.1, macOS host)

Question: can slow frames, frozen frames, hangs and screen load time come from a source the Linux
tool can use? Probes in a scratch folder (not committed); findings:

* **Per-frame timing: yes, from kdebug.** `CoreProfileSessionTap` with the filter
  `(0x31 << 24) | (0x80 << 16)` (class 0x31 DBG_IMG, subclass 0x80, display pipeline), no callstacks,
  delivers ~500 events/s (vs 300k/s unfiltered). Event **`0x318001d4`** (start/end pair) comes in a
  burst of exactly 21 per frame drawn; grouping bursts (gap > 4 ms) gives one timestamp per frame.
  Checked against the graphics instrument while the tool switched apps every 3 s: 509 frames vs 494
  in the FPS counter over 22 s; frame gaps 457 × 16.7 ms, 20 × 33 ms, 9 × 50 ms, 13 × 67 ms (slow),
  7 × ≥ 200 ms (idle between switches). Device-wide, like FPS. Event names are not in the device's
  trace-code table (3330 codes, kernel only), so the meaning is inferred from behaviour.
* **Not frames:** `0x31800174`/`0x31800178`/`0x31800140..48` fire ~121/s even with FPS 0 (display
  refresh), `0x318001c4` ~62/s always.
* **Signposts: no.** `com.apple.coreanimation` / `IOMFBServer` / `FrameUpdate` fires only with
  brightness updates (~1/s), not per frame; UIKit logged nothing frame-related.
* **Hangs: not tested.** No hang happened; iOS Hang Detection (Settings › Developer) was not enabled.
  `tailspind` takes ktrace in the background (`ktrace: changing state ... owned by tailspind`), and our
  session took it over without errors.
* **Still open for frozen frames / hangs:** frame gaps alone cannot tell a frozen app from an idle
  screen (both give no frames). Needs a "screen should be changing" signal, e.g. touch events.
* **Screen load time:** unchanged: the manual step marker is not the tap time. Approximation from the
  video (first change after the marker → 1 s stable) remains possible.
* **Built 2026-12-15** as `collectors/frames.py` (`frametrace` collector, on by default). Replaying the
  22 s app-switch recording: 509 frames, 36 slow by the rule in CLAUDE.md section 8. A 110 s Myntra run
  on a still screen: trace covered all 110 s (83k events, 16 frames, 0 slow), no gaps or errors in the
  other collectors, video 5.0 fps. Device times map to host time by the smallest (arrival - event)
  offset seen; records go in 0.25 s slots.
* **Live Myntra run, 2026-12-15** (100 s, `results/myntra_frames2_2026-12-15`): trace 3615 frames vs
  graphics 3522 (2.6 %), 659 slow → slow frames 18.5 % (passes the 25 % limit). Myntra's home screen
  never idles (auto-rotating banner, animated search hint, scrolling bank ticker: ~30 fps, active
  99/99 s), so the "still" step had 23 % slow; the tester's scroll (in the last step) ran at 45 fps
  with 12 % slow. No gaps or errors in the other collectors.

## Touch-signal spike (2026-12-15, iOS 27.2.1)

Goal: a "screen should be changing" signal for frozen frames and hangs. Frame gaps alone are not
enough: on the 22 s app-switch recording (nothing froze) a 1355 ms gap between two animations had
full-rate frames on both sides, so "gap ≥ 700 ms between smooth frames" would report a false freeze.

* **Touches are visible in kdebug.** Event **`0x05238080`** (class 0x05 IOKit, subclass 0x23 HID)
  with **arg1 = 11 (`kIOHIDEventTypeDigitizer`)** is logged in each process that receives the touch:
  backboardd, SpringBoard and the foreground app (here Preferences), ~120–150 events/s while a finger
  moves. Seven flicks on a still Settings list each gave a 0.07–0.14 s burst, at the start of a
  scroll; frames continued alone during momentum scrolling. Other HID events (sensors) run at
  ~4–10/s with other arg1 values.
* Not yet known: whether a finger held still keeps sending events (no long burst was recorded).
* Limitation for frozen frames: touch shows when the finger is moving, not when the screen should
  respond to a tap or flick after the finger is lifted.
* **A finger at rest:** after touch-down, ~1 digitizer event per 0.8 s (hold test, 6 s); moving
  ~130/s. So "moving" = touches < 50 ms apart.
* **Built 2026-12-15** in `collectors/frames.py` (same `frametrace` collector; kdebug filters now
  display + HID; touches de-duplicated by arg0). Replays: the app-switch recording now gives 0 frozen
  frames (no touch); the flick and hold recordings 0.66 s / 1.2 s of drag, 0 frozen. Live checks:
  a 75 s Myntra run where nobody scrolled → 0 touches, frozen frames/hangs "Not measured"; a 15 s
  drag through the tool's own reader → 1607 touches, 14.0 s drag, 774 frames, 0 frozen, 0 hangs.
  Event volume while dragging: ~8.9k/s display + ~2.8k/s HID (vs ~500/s on a still screen).
  A real freeze has not been observed yet.

## Energy gauge (2026-12-15, iOS 27.2.1)

* BrowserStack's "Application Battery" (fixture): cumulative `batterymAh` every ~2.2 s, 5.65 mAh over
  13 min (≈ 26 mA average, far below a lit iPhone's draw), steps of 0–0.018 mAh that follow app
  activity. So it is a per-app **estimate**, not the battery gauge; their formula is not published.
* `com.apple.xcode.debug-gauge-data-providers.Energy` (pymobiledevice3 `EnergyMonitor`) answers
  `sampleAttributes:forPIDs:` over USB **while charging**: per PID `energy.cost` (total) and
  `energy.{cpu,gpu,display,networking,location}.cost`, `energy.overhead`, `energy.appstate.cost` (8,
  constant in front), `energy.inducedthermalstate.cost` (-1 = n/a), `kIDEGaugeSecondsSinceInitialQueryKey`.
  The PID key comes back as int (JSON shows it as a string).
* Values are a level, not a running total. The first sample (age 0) has display 0: dropped.
  Total ≈ sum of the source costs; `energy.overhead` (500 during a radio wake-up) is inside
  `networking.cost`. Display is a flat 452 while the app is in front.
* Myntra, 45 s, untouched: avg 587, p90 855, max 1062; display 76 %, CPU 12 %, network 9 %, GPU 3 %;
  a network burst (~+500) every ~8 s. 45/45 s coverage alongside sysmon, graphics, network,
  battery and the frame trace; no errors.
* Xcode's Low / High / Very High bands for this score are not published, so the report shows the
  number only.
