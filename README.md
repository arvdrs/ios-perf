# ios-perf

Free, self-hosted iOS client-side performance testing on a real iPhone over USB, with Linux as
the runtime. Replaces BrowserStack App Performance for manual scenarios. See `CLAUDE.md` for the
full design, constraints and milestones.

## Status

M1–M2 done: result model, BrowserStack importer, analysis engine, `report.html`, `summary.docx`.
M3 `doctor` and M4 collectors (`ios-perf run`) work on macOS against a real iPhone (iOS 27);
a 5-minute manual session passed (max gap 1 s). M5 steps
(`ios-perf step` / `ios-perf stop`, journeys), M6 launch timing and M7 artifacts (device log,
video, crash reports, HAR) work. M8: doctor, device tests and a full run work on Ubuntu without
sudo (`install/install_linux.sh`; see `docs/linux_notes.md`); HAR on Linux is not yet tried. Next Linux checks: `docs/linux_validation_plan.md`.

## Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/black --check . && .venv/bin/mypy && .venv/bin/pytest
.venv/bin/pytest -m device        # needs a trusted iPhone with Developer Mode on
```

## Linux setup (no sudo)

The only system piece is **usbmuxd** (the USB service for iPhones). Ubuntu desktop ships it;
check with `ls -l /var/run/usbmuxd` (a socket, `srw-rw-rw-`). If it is missing, an admin runs
`apt install usbmuxd` once. Everything else installs into your home folder:

```bash
install/install_linux.sh          # checks usbmuxd, installs uv + venv + tools, runs doctor
install/install_linux.sh --pair   # same, and shows Trust on the iPhone if it is not paired yet
```

Safe to run again. By hand, the same steps are:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh        # uv, into ~/.local/bin
git clone ios-perf.bundle ios-perf && cd ios-perf      # or clone from your git server
uv venv                                                 # uses the system Python if >= 3.11
uv pip install -e ".[tools]"                            # + ffmpeg and mitmproxy as pip packages
.venv/bin/ios-perf doctor --pair                        # tap Trust on the iPhone the first time
```

The `tools` extra puts ffmpeg (from `imageio-ffmpeg`) and `mitmdump` inside the tool's own
environment, so no `apt` is needed; the tool finds them even when the environment is not
activated. No root tunnel service is needed either (the iOS 17+ tunnel runs in-process).
All dependencies install as prebuilt wheels on Python 3.12–3.14 (x86_64), so no compiler is needed.

## Check the iPhone

```bash
ios-perf doctor                  # read-only; exit code 1 if anything FAILs
ios-perf doctor --json           # for scripts
ios-perf doctor --udid <UDID>    # when several devices are connected (or set IOS_PERF_UDID)
ios-perf doctor --pair           # pair if needed: tap Trust on the iPhone
ios-perf doctor --mount-ddi      # mount the Developer Disk Image if services need it (Internet)
```

No root and no `tunneld` are needed: iOS 17+ developer services use an in-process tunnel.

## Use it from the browser (`ios-perf ui`)

```bash
ios-perf ui                    # opens http://127.0.0.1:8765/?token=… in the default browser
ios-perf ui --no-browser       # print the link only (e.g. a Linux box without a desktop session)
ios-perf ui --port 0           # any free port, if 8765 is taken
```

A local web page that does what the commands below do, with buttons:

1. **Live test**: pick the iPhone on the left, then the app. A panel asks for the test name
   (usually the build), steps (mark as you go, a journey file from `journeys/`, or type them),
   launch timing and what to capture, and runs the `doctor` checks. **Start test**.
2. The session screen says what to do: *Hands off the phone* while launches are timed, then
   *Recording: use the app now*. The phone's screen shows in the middle (about one picture a
   second, from the video capture; it is a view, not remote control). Mark steps in the right
   panel; **Stop & build report** ends the test.
3. When the report is built: open it, or **Compare with previous run** (the last run of the same
   app). **Runs** lists every result package; **Compare** puts any two side by side and adds the
   comparison to the newer run's `report.html`.

The page is served only on 127.0.0.1. It opens with the link printed at start (a random token,
kept in `~/.ios-perf/ui_token`, 0600), which sets a cookie; nothing is loaded from the internet.
Each test runs as its own `ios-perf run` process, so Ctrl+C in the terminal, the page's Stop and
a closed browser tab all still leave a complete result package. Closing `ios-perf ui` stops a
running test the same way.

## Record a session

```bash
ios-perf run --app com.example.app --name "build 345"          # use the app, Ctrl+C to stop
ios-perf run --app com.example.app --name smoke --duration 300  # stop after 5 minutes
```

The app is launched if it is not running (`--no-launch` to require it open). Results go to
`results/<app>_<name>_<YYYY-MM-DD_HHMM>/`: `timeseries.csv` (1 row per second, flushed every
15 s), `result.json`, `capture.json` (what each collector captured, gaps, errors), `report.html`
and `summary.docx`, plus the artifacts below.

| Artifact | Flag | Notes |
|---|---|---|
| `syslog.txt` | `--no-syslog` | Device log lines from the app, and about it from system processes |
| `video.mp4` | `--no-video` | Screenshots, ~3–6 captured fps, 5 fps file; needs `ffmpeg` |
| `crashlogs/` | `--no-crashlogs` | The app's crash reports created during the run |
| `network.har` | `--no-har`, `--har-port` | Needs `mitmdump` (mitmproxy) and the phone set up as below |

### HAR (API calls)

The run starts mitmproxy on this machine's LAN address (port 8080) and prints it. On the iPhone,
on the same Wi-Fi: Settings › Wi-Fi › (i) › Configure Proxy › Manual, server = that address,
port 8080. Once per phone: open `http://mitm.it` in Safari, install the profile, then enable it
in Settings › General › About › Certificate Trust Settings. Turn the proxy off after testing.
Apps that pin certificates fail through the proxy; use a build without pinning.
`network.har` keeps URLs, timings, status codes and sizes; credential headers, cookies, secret
or token-like query values (and the same inside `Location` / `Referer`) are replaced by
`[redacted]`, and bodies are removed. The proxy listens on the LAN only while a run is active.
It records **all** of the phone's traffic, not only the app's (iOS and other apps too), so close
other apps before a run. If no request arrives, `capture.json` and the run's output say why: no
connection from the phone, or the phone refused the proxy's certificate (CA not trusted, or the
app pins certificates).

Before recording, the tool times **5 cold and 5 warm launches** (`--launches N`, `0` to skip):
it closes the app and reopens it (cold), then sends it to the background by opening Settings
(`--background-app`) and brings it back (warm). Leave the phone alone until "recording" shows.
The times come from iOS's own launch measurement (first frame presented), not from screenshots.

### Steps

Mark where each part of the scenario starts; the report then has a row per step.

```bash
ios-perf step login            # from another terminal: "login" starts now
ios-perf step "fund details"
ios-perf stop                  # end the run (or Ctrl+C in the run's terminal)
```

In the run's own terminal you can also type a step name and press Enter. With a journey file
(`--journey journeys/x.yaml`, see `journeys/example_chrome.yaml`) the run prompts for the next
expected step: press Enter to start it, and Enter after the last one stops the run. A step lasts
until the next one starts; seconds before the first step have no step. Several phones at once:
pass `--udid` (or `IOS_PERF_UDID`) to `step` and `stop`.
A phone on USB is always charging, so `doctor` warns that battery results will be estimated.

## Import a BrowserStack package

```bash
ios-perf import-browserstack "path/to/browserstack results"      # folder or .zip
ios-perf import-browserstack report.zip --out results/my_import
```

Writes a result package (`result.json`, `timeseries.csv`, `network.har`, `video.mp4`,
`syslog.txt`, `crashlogs/`, `report.html`, `summary.docx`) under `results/`.

## Reports

```bash
ios-perf report results/<run>                         # rebuild report.html + summary.docx
ios-perf report results/<run> --config thresholds.yaml
ios-perf compare results/<baseline> results/<run>     # adds a comparison section to <run>'s report
```

Open `report.html` straight from disk; it needs no network. Keep `video.mp4` next to it.
