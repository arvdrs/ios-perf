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
