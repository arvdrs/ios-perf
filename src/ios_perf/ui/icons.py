"""App icons for the UI, read from the iPhone (SpringBoard, lockdown only) and kept on disk.

Icons are stored as ``<state>/icons/<bundle id>.png`` (next to the runs folder, see
`session.control.state_dir`), so the Runs page shows them for apps whose phone is not connected.
A phone's missing icons are fetched together in one background job when its app list loads;
a request for an icon waits briefly for that job instead of opening its own connection.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path

from ios_perf.session.control import state_dir

log = logging.getLogger(__name__)

#: Bundle IDs are reverse-DNS names; anything else never reaches the file system.
BUNDLE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-_]{0,199}$")
#: Icons change rarely (an app update); refetch after this long when the phone is connected.
MAX_AGE_S = 7 * 24 * 3600
#: How long a request waits for the phone's icon job.
WAIT_S = 20.0


def icons_dir() -> Path:
    return state_dir().parent / "icons"


def valid_bundle_id(bundle_id: str) -> bool:
    return bool(BUNDLE_ID.match(bundle_id)) and ".." not in bundle_id


class IconStore:
    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or icons_dir()
        self._lock = threading.Lock()
        self._jobs: dict[str, threading.Event] = {}  # udid → done
        self._missing: set[str] = set()  # asked the phone, it had none

    def path(self, bundle_id: str) -> Path:
        if not valid_bundle_id(bundle_id):
            raise ValueError(f"not a bundle ID: {bundle_id!r}")
        return self.folder / f"{bundle_id}.png"

    def _fresh(self, bundle_id: str) -> bool:
        try:
            return time.time() - self.path(bundle_id).stat().st_mtime < MAX_AGE_S
        except OSError:
            return False

    def cached(self, bundle_id: str) -> bytes | None:
        try:
            return self.path(bundle_id).read_bytes()
        except OSError:
            return None

    def prefetch(self, udid: str, bundle_ids: list[str]) -> None:
        """Fetch the phone's missing or stale icons in the background (one job per phone)."""
        todo = [b for b in bundle_ids if valid_bundle_id(b) and not self._fresh(b)]
        with self._lock:
            todo = [b for b in todo if b not in self._missing]
            job = self._jobs.get(udid)
            if not todo or (job is not None and not job.is_set()):
                return
            done = threading.Event()
            self._jobs[udid] = done
        threading.Thread(target=self._fetch, args=(udid, todo, done), daemon=True).start()

    def _fetch(self, udid: str, bundle_ids: list[str], done: threading.Event) -> None:
        try:
            from ios_perf.ui.devices import fetch_icons  # device adapter: loaded on first use

            icons = fetch_icons(udid, bundle_ids)
            self.folder.mkdir(parents=True, exist_ok=True)
            for bundle_id, png in icons.items():
                tmp = self.path(bundle_id).with_suffix(".tmp")
                tmp.write_bytes(png)
                tmp.replace(self.path(bundle_id))
            with self._lock:
                self._missing.update(set(bundle_ids) - set(icons))
        except Exception:  # an icon is decoration: never let it break the page
            log.debug("fetching icons from %s failed", udid, exc_info=True)
        finally:
            done.set()

    def get(self, bundle_id: str, udid: str | None = None) -> bytes | None:
        """The icon, waiting for the phone's running job if needed; None when there is none."""
        if not self._fresh(bundle_id) and udid:
            with self._lock:
                job = self._jobs.get(udid)
                missing = bundle_id in self._missing
            if (job is None or job.is_set()) and not missing:
                self.prefetch(udid, [bundle_id])
                with self._lock:
                    job = self._jobs.get(udid)
            if job is not None:
                job.wait(WAIT_S)
        return self.cached(bundle_id)
