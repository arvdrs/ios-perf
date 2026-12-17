# Linux validation plan (from 2026-12-17)

The Linux machine last ran the tool for M8 (2026-12-12, synced back as `8b4ae98`). Everything below
was built and checked on macOS since then and has **never run on Linux**:

| Commit | What | Linux risk |
|---|---|---|
| `37af9a9` | Slow frames from the display kdebug trace (`CoreProfileSessionTap`) | New DVT service; ~500 events/s on the shared event loop |
| `8880135` | Frozen frames and hangs from HID touch events in the same trace | Same trace session |
| `fb18aac` | Per-app Energy gauge, polled 1/s | New DVT channel |
| `187ea09`, `9ce5169`, `9b84a91` | New `report.html` / `summary.docx` design, video stored inside the report | Fonts: the report and Word file use system fonts (Calibri falls back on Linux) |
| `f4277d1` | `ios-perf ui`, video on two screenshot channels, capture warnings | Browser opening, app icons (SpringBoard), `run --events` child, SIGINT stop |

Machine: Ubuntu 26.04.1, x86_64, Python 3.14.4, **no sudo**, usbmuxd running (see `linux_notes.md`).

## 1. Get the code and reinstall

```bash
git pull                      # or, without GitHub access: git pull <path>/ios-perf.bundle main
install/install_linux.sh      # re-run safe; no dependency changes since M8
.venv/bin/ruff check src tests && .venv/bin/pytest -q -m "not device"
ios-perf doctor               # expect all PASS, charging WARN over USB
pytest -m device              # 5 tests now (app icons added)
```

## 1b. Checks before recording (added 2026-12-17)

Every run now checks its captures before recording (`session/preflight.py`). On Linux confirm:
a run with video passes "Screen capture"; a run with HAR passes "API calls (proxy)" once the
iPhone's proxy points at this machine and trusts its CA, and fails with the fix otherwise
(e.g. `--har-port 8099` while the phone points at 8080: exit 1, no results folder). If pip's
`mitmdump` (not the Homebrew binary) is used, check that `.proxy-events.txt` grows live.

## 2. CLI run with the new collectors (`--no-har`)

`ios-perf run --app com.google.chrome.ios --name linux_new_collectors --no-har`, ~3 minutes:
scroll, type, drag a finger slowly for a while (frozen frames are only measured while a finger
drags), mark 3–4 steps from a second terminal with `ios-perf step`, then Ctrl+C.

Check in `timeseries.csv` / `result.json`:
- `slow_frames`, `frozen_frames`, `hangs`, `drag_s` filled for every second the trace ran
  (empty everywhere = the kdebug event changed or the session failed: read the log).
- `energy*` columns filled; `availability.energy` true.
- No gap > 2 s in sysmon / graphics / network / battery; compare coverage with the M8 numbers in
  `linux_notes.md` (the new trace adds load to the same event loop).
- `capture.json`: video fps (≈ 2.7–6 expected), no screenshot errors.
- Run-process CPU from `/proc` once a second, as in the M8 A/B, to see what the trace costs.

## 3. The UI on Linux

`ios-perf ui` (or `--no-browser` and open the printed link):
- Device list and app grid with real icons (`~/.ios-perf/icons/`).
- Start a test from the UI, watch the phone frame update, mark steps, stop.
  Stop must write the package (SIGINT to the child).
- Result card, Runs page, Compare two runs, open the report and `summary.docx`.
- Proxy address shown before the start is the IP only on Linux (no `.local` without avahi).

## 4. HAR on Linux (never tried)

- The Linux machine has **its own mitmproxy CA** (`~/.mitmproxy/`), different from the Mac's.
  On the iPhone: set Wi-Fi proxy to the Linux machine's IP, port 8080; open `mitm.it` in Safari,
  install the profile, then Settings › General › About › Certificate Trust Settings › enable it.
  Remove the Mac's mitmproxy profile afterwards to avoid confusion.
- iPhone and Linux machine on the same Wi-Fi (office/guest Wi-Fi can block device-to-device).
- A run without `--no-har`: requests in `network.har` and the report; 0 requests = check the reason
  in `capture.json` and that the proxy points at this machine.

## 5. Coverage drop (open from M8)

One 5-minute session with searching and typing (the case that logged 7,654 entries/s), all
artifacts on. Record per-collector coverage and run-process CPU in `linux_notes.md`. This also
closes the open M4 item (a 5-minute Linux session).

## 6. M9 validation (after 1–5 pass)

Same app build and the same scenario, recorded with ios-perf on Linux and with BrowserStack
(their device). Import the BrowserStack package with `ios-perf import-browserstack` and compare
with `ios-perf compare`. Targets: CPU / memory / FPS within ±5 %; launch within ±100 ms of
Instruments (Mac plugin, still to build). Write the results to a comparison doc.

Record every finding in `docs/linux_notes.md`, and update the milestones table in `CLAUDE.md`.
