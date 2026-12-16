"""Local web UI (`ios-perf ui`), served on 127.0.0.1 only.

Each test runs as its own `ios-perf run --events` process (it owns the iOS 17+ tunnel); the UI
follows its JSON events and talks to its control server for steps, stop and the live screen.
The UI process itself uses only lockdown calls (device and app lists) through `ios_perf.device`.
"""
