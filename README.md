# ios-perf

Free, self-hosted iOS client-side performance testing on a real iPhone over USB, with Linux as
the runtime. Replaces BrowserStack App Performance for manual scenarios. See `CLAUDE.md` for the
full design, constraints and milestones.

## Status

M1–M2 done: result model, BrowserStack importer, analysis engine, `report.html`, `summary.docx`.
M3 `doctor` and M4 collectors (`ios-perf run`) work on macOS against a real iPhone (iOS 27);
a 5-minute manual session passed (max gap 1 s); the Linux check is pending. M5 steps
(`ios-perf step` / `ios-perf stop`, journeys) and M6 launch timing work; HAR, video and logs (M7)
are next.

## Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/black --check . && .venv/bin/mypy && .venv/bin/pytest
.venv/bin/pytest -m device        # needs a trusted iPhone with Developer Mode on
```

## Check the iPhone

```bash
ios-perf doctor                  # read-only; exit code 1 if anything FAILs
ios-perf doctor --json           # for scripts
ios-perf doctor --udid <UDID>    # when several devices are connected (or set IOS_PERF_UDID)
ios-perf doctor --pair           # pair if needed: tap Trust on the iPhone
ios-perf doctor --mount-ddi      # mount the Developer Disk Image if services need it (Internet)
```

No root and no `tunneld` are needed: iOS 17+ developer services use an in-process tunnel.

## Record a session

```bash
ios-perf run --app com.example.app --name "build 345"          # use the app, Ctrl+C to stop
ios-perf run --app com.example.app --name smoke --duration 300  # stop after 5 minutes
```

The app is launched if it is not running (`--no-launch` to require it open). Results go to
`results/<app>_<name>_<YYYY-MM-DD_HHMM>/`: `timeseries.csv` (1 row per second, flushed every
15 s), `result.json`, `capture.json` (what each collector captured, gaps, errors), `report.html`
and `summary.docx`. HAR, video and logs come in M7.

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
