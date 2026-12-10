# ios-perf

Free, self-hosted iOS client-side performance testing on a real iPhone over USB, with Linux as
the runtime. Replaces BrowserStack App Performance for manual scenarios. See `CLAUDE.md` for the
full design, constraints and milestones.

## Status

M1: scaffold, result model, BrowserStack importer.

## Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/black --check . && .venv/bin/mypy && .venv/bin/pytest
```

## Import a BrowserStack package

```bash
ios-perf import-browserstack "path/to/browserstack results"      # folder or .zip
ios-perf import-browserstack report.zip --out results/my_import
```

Writes a result package (`result.json`, `timeseries.csv`, `network.har`, `video.mp4`,
`syslog.txt`, `crashlogs/`) under `results/`.
