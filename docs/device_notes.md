# Device notes

Findings from real devices, kept so later milestones don't rediscover them. Newest first.
Never record UDIDs, serial numbers or other identifiers here.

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
