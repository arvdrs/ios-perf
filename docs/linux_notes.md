# Linux notes

Results of the Linux checks (CLAUDE.md section 11). Newest first.
Never record UDIDs, serial numbers or other identifiers here.

## 2026-12-12 · M8 first Linux run

**Host:** Ubuntu 26.04.1 LTS, x86_64, 8 cores, system Python 3.14.4 (OpenSSL 3.5.5), **no sudo**.
usbmuxd already running (`/var/run/usbmuxd`, `srw-rw-rw-`). uv 0.13.15 installed into
`~/.local/bin` by its own installer. **Phone:** the same iPhone 14 Plus, iOS 27.2.1, over USB.
pymobiledevice3 11.75.0.

### Install (no root)

* `uv venv` picked the system Python 3.14.4; `uv pip install -e ".[tools,dev]"` installed every
  dependency from prebuilt wheels (no compiler, no apt). ffmpeg came from `imageio-ffmpeg`
  (`ffmpeg-linux-x86_64-v9.0.2` inside the venv), `mitmdump` from the mitmproxy wheel; `doctor`
  found both without activating the venv.
* `install/install_linux.sh` tested three ways: twice on the working checkout (reuses the venv and
  the `~/.local/bin/ios-perf` link, exit 0 both times) and once on a fresh clone with uv hidden from
  PATH and a separate bin folder (downloads uv, creates the venv, installs 128 packages, warns that
  the bin folder is not on PATH).
* ruff, black, mypy clean; unit tests 169 passed, 26 skipped (BrowserStack fixture absent here).

### Pairing

* The phone **already trusted this host** on first contact: on Linux, usbmuxd keeps its own pair
  record (system-wide), and the desktop shows the Trust prompt itself when a phone is plugged in.
  `doctor` passed without `--pair`. A machine where nobody tapped Trust at plug-in still needs
  `ios-perf doctor --pair` (or `install_linux.sh --pair`).
* No `~/.pymobiledevice3` folder was needed for the tunnel.

### TLS-PSK on Python ≥ 3.13 (works)

pymobiledevice3 11.75.0 (`remote/tunnel_service.py`, `start_tcp_tunnel`) uses the stdlib
`ssl.SSLContext.set_psk_client_callback` on Python ≥ 3.13 and `sslpsk-pmd3` only below. iOS 27
accepts only the TCP tunnel (QUIC was removed in iOS 18.2). With Ubuntu's OpenSSL 3.5.5,
`set_ciphers("PSK")` selects 63 suites, and the userspace tunnel opened at once in `doctor`, the
device tests and the full run. **No Python 3.12 fallback is needed.** (LibreSSL builds, e.g.
macOS Command Line Tools Python, lack PSK suites; pymobiledevice3 raises
`PskCipherNotSupportedError` there. Not an issue on Ubuntu.)

### doctor and device tests

* `ios-perf doctor`: 11 PASS, 1 WARN (charging over USB, expected), 0 FAIL. Developer services
  answered in 1.0–1.2 s; no DDI mounted or needed (same as macOS).
* `pytest -m device`: 4 passed in 77 s (doctor, short capture, one cold + one warm launch,
  syslog/video/crash capture).

### Full run (Chrome, `--launches 5 --no-har`)

`ios-perf run --app com.google.chrome.ios --name linux-m8 --launches 5 --no-har`, four steps marked
from separate processes with `ios-perf step` (home, search, scroll_article, new_tab), then
`ios-perf stop`. 202 s recorded, app running all 202 s, exit 0.

* **Launch timing:** cold 131–139 ms (p50 135.2, p90 138.1), warm 53–66 ms (p50 56.0, p90 63.8),
  10/10 launches. Same range as on macOS (Chrome cold 136–229, warm 58–75 ms).
* **Steps:** all four in `result.json` and the report with CPU p90, memory peak and FPS per step.
* **Gaps:** no gap > 2 s in any column (at most one empty second in a row). Coverage:
  sysmon 191–192/202 s, graphics 195, battery 177, **network 159**.
* **Artifacts:** `syslog.txt` (47,900 of 1,546,187 entries kept, 10.5 MB), `video.mp4` (951 frames,
  4.73 captured fps, 0 dropped, offset 0.13 s), `crashlogs/` (empty: no crash), `report.html` and
  `summary.docx`. The report links `video.mp4` (player), `syslog.txt` and `timeseries.csv`; crash
  reports are linked one by one when present, otherwise it says "None found".

### Open: lower network / battery coverage than on macOS

On the Mac, the 5-minute Chrome session had network 295/300 and battery 300/300 s. Here the empty
seconds cluster in the 50–110 s window (searching and scrolling) as an alternating
full/empty pattern, which means those two polled collectors slipped to roughly every 2 s.
Suspected cause (**not yet confirmed**): the run process's one asyncio loop was saturated. It carries
the pure-Python userspace tunnel, four collectors, ~9 MB screenshot PNGs, and the os_trace log
stream, which ran at **7,654 entries/s** here against 1,300–2,100/s in the Mac M7 test. Totals are
unaffected (counters are summed per second); only time resolution drops.
**A/B run (same day):** two 120 s Chrome runs back to back, `--launches 0 --no-har`, video on,
the tester scrolling a Wikipedia article steadily in both; only `--no-syslog` differs. Host CPU of
the run process sampled once a second from `/proc` (100 = one core):

| | device log | log entries/s | run-process CPU while recording | sysmon | graphics | network | battery |
|---|---|---|---|---|---|---|---|
| A | on | 3,016 | ~70 % (55–93) | 112/120 | 119/120 | 114/120 | 120/120 |
| B | off (`--no-syslog`) | — | ~34 % (19–80) | 112/120 | 118/120 | 116/120 | 120/120 |

Both captured video at ~10 fps with no frames dropped.

* The log stream costs about **35 % of one core per ~3,000 entries/s** (≈ 12 % per 1,000/s).
* At 3,000/s the loop kept up and coverage was the same with and without the log. **The A/B did not
  reproduce the drop.** Scrolling logs far less than the first run's searching and typing
  (keyboard and table-view warnings, 400+ repeats each), which ran at 7,654/s.
* Extrapolating (estimate, not measured): 34 % base + 7.65 × 12 % ≈ 125 % of one core, which is more
  than the single-threaded loop can give. This is consistent with polled collectors slipping to ~2 s
  in the first run, but it is not proof.
* To confirm: repeat the A/B with the first run's scenario (typing into the address bar, search
  results) and look for CPU pinned at ~100 % in the run with the log on. Fix options if confirmed:
  a device-side os_trace filter (by pid returned nothing on iOS 27; by level or process still to
  try), or parsing the log stream in a separate thread/process so it cannot delay the collectors.

## 2026-12-21 · Linux validation plan, steps 1 and 2

Same machine and iPhone (iOS 27.2.1). The checkout had been deleted; re-cloned at `dd0f366` and
reinstalled with `install/install_linux.sh --dev` (re-run safe, no changes needed).

### Step 1: reinstall and checks

* ruff, black, unit tests (277 passed, 28 skipped) pass. mypy had 4 errors in code added since M8
  (`device/instruments.py`, `session/capture.py`); fixed by typing only (pykdebugparser override,
  `Emit` in `_guard`, a cast for the kdebug pump's queue). No behaviour change.
* `ios-perf doctor`: 12 PASS, 1 WARN (charging over USB). The phone was still trusted (no Trust tap).
* `pytest -m device`: 5/5.

### Step 2: CLI run with the new collectors (`--no-har`)

Checks before recording passed (screen capture in 0.2–1.1 s, USB power noted). Launch timing on two
runs: 10/10 each, cold p50 134–137 ms, warm p50 59–66 ms (same range as M8).

Main run: `ios-perf run --app com.google.chrome.ios --name linux_new_collectors --no-har
--launches 0`, stopped with `ios-perf stop` after 249 s. Steps `scroll`, `search`, `slow_drag`,
`new_tab` marked from another terminal; all four in `result.json` and the report.

* **Frame trace works on Linux:** `slow_frames`, `frozen_frames`, `hangs`, `drag_s` filled for
  249/249 s; 1.66 M kdebug events (~6,650/s while in use, ~900/s on an idle screen; far more than
  the ~500/s seen on macOS), 7,969 frames, 7,478 touches, 63.9 s of drag. Slow frames 3.75 %,
  0 frozen frames, 0 hangs.
* **Energy works on Linux:** 242/249 s, `availability.energy` true, average impact 761
  (display 344, CPU 284, GPU 116, network 74).
* **Video:** 1,036 frames, 4.19 captured fps on two channels, 0 dropped, not stalled; stored
  inside `report.html` (7.3 MB). `summary.docx` written. Device log: 1.30 M entries (5,245/s),
  58,020 kept.
* **Gaps:** no gap > 2 s in any collector (`maxGapS` ≤ 2; battery 2).
* **Coverage is lower than on macOS, again:** sysmon 238/249, graphics 227, battery 222,
  **network 202 (81 %)**, energy 242, frame trace 249.

### Coverage drop: the run process saturates one core

Run-process CPU sampled from `/proc` once a second (100 = one core), per step of the main run:

| Window | Phone | network | battery | graphics | run-process CPU (mean / p90) | s ≥ 95 % |
|---|---|---|---|---|---|---|
| 0–45 s, before steps | light use | 42/45 | 44/45 | 43/45 | 44 % / 60 % | 1/45 |
| scroll | scrolling | 28/34 | 30/34 | 31/34 | 82 % / 101 % | 13/34 |
| search | typing | 36/47 | 37/47 | 39/47 | 89 % / 101 % | 19/47 |
| slow_drag | finger dragging | 50/61 | 58/61 | 59/61 | 96 % / 101 % | 50/61 |
| new_tab | browsing | 46/62 | 53/62 | 55/62 | 91 % / 101 % | 28/62 |

Over the whole recording the process was at ≥ 95 % of one core for 111 of 249 s. Coverage drops
exactly when the loop is pinned, which supports the M8 suspicion (one asyncio loop carries the
userspace tunnel, all collectors, screenshots, the log stream and now the frame trace).

An earlier 180 s run on the same day with the phone left on Chrome's start page (no touches,
37 frames) still logged 4,181 entries/s, used 80 % of a core on average and had network 150/180.
With M8's A/B figure (~12 % of a core per 1,000 log entries/s) the device log is the likely main
cost, ahead of the frame trace.

### A/B: device log on vs off (confirmed: the device log causes the drop)

Run B right after the main run (A): same scenario and steps, `--no-har --launches 0 --no-syslog`,
185 s, stopped with `ios-perf stop`. Run-process CPU from `/proc` as above.

| | A: log on (249 s) | B: log off (185 s) |
|---|---|---|
| Device log entries/s | 5,245 | — |
| Frame trace events/s | 6,665 | 7,886 |
| Touches / drag | 7,478 / 63.9 s | 7,024 / 57.5 s |
| Run-process CPU mean / p90 | 82 % / 101 % | 58 % / 72 % |
| Seconds at ≥ 95 % of a core | 111 of 249 | **0** of 185 |
| sysmon | 96 % | 97 % |
| graphics | 91 % | 98 % |
| **network** | **81 %** | **94 %** |
| battery | 89 % | 100 % |
| energy | 97 % | 100 % |
| Video captured fps | 4.19 | **7.08** |

Per step, B's network coverage was 92–98 % (A: 74–82 %) and battery 100 % (A: 79–95 %), with
run-process CPU at 52–66 % (A: 82–96 %). The frame trace carried as much or more load in B, so it is
not the cause: the **device log stream** saturates the run process's single event loop, and the
polled collectors and the screenshot channels are delayed while it does. Video fps is also starved
by it (4.2 → 7.1 fps). The M8 open item ("coverage drop") is confirmed.

Run B alone still had a few empty seconds (network 174/185, sysmon 179/185), the 1 Hz polling
jitter also seen on macOS.

### Fix: the device log in a child process (2026-12-21)

Measured first: over plain lockdown (no tunnel) the os_trace stream costs ~115 µs of CPU per entry
(parsing in pymobiledevice3 and `_log_line`), so ~60 % of a core at 5,000 entries/s. A thread
would still share the run process's core (GIL), so the log now runs in a **child process**
(`capture/syslog_worker.py`, started by `capture.syslog.SyslogProcess`): it opens its own lockdown
connection (usbmuxd, no tunnel), filters and writes `syslog.txt`; the run process only sends it the
app's PID, `start`, and end of input to stop. It ignores SIGINT and has its own session, so Ctrl+C
(and the UI's SIGINT stop) reach the run, which then stops it cleanly. UDID via environment only.

Run C, same scenario, log on, 153 s, all four steps:

| | A: log in run process | B: log off | C: log in child |
|---|---|---|---|
| Device log entries/s | 5,245 | — | 6,632 |
| Run-process CPU mean / p90 | 82 % / 101 % | 58 % / 72 % | 57 % / 70 % |
| Seconds at ≥ 95 % of a core | 111 of 249 | 0 of 185 | 0 of 152 |
| sysmon / graphics | 96 % / 91 % | 97 % / 98 % | 97 % / 96 % |
| network / battery / energy | 81 % / 89 % / 97 % | 94 % / 100 % / 100 % | 93 % / 100 % / 99 % |
| Video captured fps | 4.19 | 7.08 | 5.85 |
| Child CPU | — | — | mean 45 %, p90 64 %, max 80 % |

Per step, C's network was 88–100 % and battery 100 %. `syslog.txt`: 59,712 lines, no error. The
child kept up at the highest log rate seen so far. Video stays a little below B (5.9 vs 7.1 fps),
probably the log's USB traffic beside the screenshots; not investigated.

### Slow start: no bytecode caches

Each `ios-perf` command took ~6.5 s to import when Python was not allowed to write `.pyc` files
(`PYTHONDONTWRITEBYTECODE=1`, set in the Claude Code session's environment, not in the user's shell).
`install_linux.sh` now installs with `uv pip install --compile-bytecode`: imports 6.4 s → 1.9 s,
`ios-perf --help` 0.9 s.

### HAR check failed: port 8080 taken by a Docker container (2026-12-21)

The first UI test with API calls on (Myntra) stopped at the checks before recording: "no traffic
from the iPhone reached the proxy in 30 s". The iPhone was fine (iPhone and app, screen capture:
pass), and it is on the same Wi-Fi as this machine (same /24, answers ping). The cause: a Docker
container that is not ours (its own mitmdump) publishes host port **8080** on all addresses. Our
mitmdump, bound to the LAN address, exited at once with "address already in use", but the start
check only connected to the port, the container answered, and the check then waited 30 s for
traffic that could never reach us.

Fixed:
- `HarProxy.start` checks the port can be bound before it starts mitmdump (`port_in_use`), and
  after the port answers it confirms our mitmdump is still running. The check now fails in about
  a second: "port 8080 is already in use by another program on this computer", with the fix
  "choose another proxy port … and enter it on the iPhone too".
- The UI's start panel has a **Proxy port** field under API calls (remembered by the browser,
  passed as `--har-port`); the proxy instructions show that port.

On this machine use a free port (8888, 8090 and 18080 were free) and set the same port in the
iPhone's Wi-Fi proxy. Anything the iPhone sent through 8080 before went to that container.

### HAR on Linux works (2026-12-21)

After the port change (8888), two more things stood between the iPhone and a working capture:

1. **The certificate was the Mac's.** The iPhone had one "mitmproxy" profile, installed from the
   Mac in M7. This machine makes its own certificate (`~/.mitmproxy`, 12 Dec 2026), so the iPhone
   refused every host. The iPhone's profile list (MCInstall, read only, also works over the
   tunnel) shows it: a certificate installed from mitm.it gets an identifier that starts with the
   SHA-256 of the `.pem` file, then one more letter (`…a`). The old profile's did not match this
   machine's certificate; after a remove + reinstall from mitm.it it did.
2. **Full trust was off.** A new install starts with Certificate Trust Settings off; Safari's
   "This Connection Is Not Private" on https://www.apple.com through the proxy showed it.

Then: Chrome check passed (18 HTTPS calls decrypted), and a Myntra test from the UI (5 cold +
5 warm launches, 5 steps, 73 s) produced a full package: 199 requests in `network.har` (202
cookies, 31 set-cookies, 1 authorization header redacted, no bodies), video 7.5 fps inside
`report.html`, device log 348k entries read / 11,610 kept, every collector 93–100 % of seconds,
no gap over 1 s.

Fixed from that report:
- 4 of its 5 "failed" requests were iOS's own calls to `gdmf-ados.apple.com` (pinned, so no
  answer through the proxy). Unanswered calls to Apple's hosts are now left out of the request
  analysis (they stay in `network.har`): 195 requests, 1 failed (a 429 from the app's Sentry).
- Wording: "1 request took longer than 3 s: …" lists only requests over the limit; counts agree
  with their noun everywhere in the report and summary.
- The UI no longer logs a traceback when the browser drops a request (page reload).
- The check before recording now says which certificate problem it is (not installed / from
  another computer / installed but not trusted) from the iPhone's profile list.

### Steps 1b and 3: checks before recording, and the UI (2026-12-21)

**1b, checks before recording** (pip's `mitmdump`, iOS 27.2.1):
- Screen capture: PASS in every run (one screenshot in 0.3–1.1 s).
- API calls: PASS once the proxy, port and certificate were right (Chrome: 18 HTTPS calls
  decrypted in the check; Myntra from the UI). The live event file grows while mitmdump runs:
  the check counted the iPhone's calls within its 30 s window.
- Each failure stopped the run with exit 1 and no results folder, and named its fix: proxy port
  in use by another program; no traffic reached the proxy; the iPhone refuses the certificate
  (now: not installed / from another computer / not trusted).

**3, the UI:**
- Device list and app grid with real icons (28 cached in `~/.ios-perf/icons/`).
- A Myntra test from the UI with every capture on (5 cold + 5 warm launches, 5 steps, HAR on
  port 8888): checks live, phone frame, steps, Stop wrote the package, result card, report and
  summary open (the tester confirmed; package checked: see "HAR on Linux works").
- The proxy address is the IP only on Linux (`local_name()` returns None off macOS).
- Runs page and Compare (2026-12-21, through the UI's own API calls): all 9 packages listed
  newest first, app icons served from the cache; comparing the no-log Chrome run (12:01) with
  the child-log run (12:17) gave 21 rows (5 better, 5 worse, 4 same; launch not comparable as
  both skipped launch timing) and wrote the comparison section into the 12:17 report.

**M4 longer session: counted (decided 2026-12-21).** The attempt at 15:05 recorded only 16 s: the
stop was sent as soon as the tester said "done", without checking the elapsed time. A second
attempt from the UI (time limit 5.5 min, every capture on, HAR on port 8888) was stopped with the
UI's Stop after **211 s**, so it is short of 5 minutes; it is counted as the Linux session:

| Measure | Result |
|---|---|
| Gaps | none over 1 s in any column |
| Coverage | CPU / memory 97 %, FPS 96 %, network 90 %, energy 99 %, battery and frame trace 100 % |
| App | running all 211 s, one PID |
| Video | 771 frames, 3.7 captured fps, none dropped, no stall |
| Device log | 1.13 M entries read (~5.3k/s), 32,751 kept, no error |
| HAR | 409 requests, 4 failed; only Apple's own hosts refused the certificate |
| Frames | 38 fps active, 2.9 % slow, no frozen frames or hangs |

Network coverage (90 %) is a little below the 93 % of run C; worth watching on a longer run.
