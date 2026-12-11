# ios-perf

Free, self-hosted iOS client-side performance testing on a real iPhone over USB, with Linux as
the runtime. Replaces BrowserStack App Performance for manual scenarios. See `CLAUDE.md` for the
full design, constraints and milestones.

## Status

M1–M2 done: result model, BrowserStack importer, analysis engine, `report.html`, `summary.docx`.
M3 `doctor` and M4 collectors (`ios-perf run`) work on macOS against a real iPhone (iOS 27);
a 5-minute manual session passed (max gap 1 s); the Linux check is pending. Steps (M5) are next.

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
and `summary.docx`. Steps, launch timing, HAR, video and logs come in M5–M7.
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
