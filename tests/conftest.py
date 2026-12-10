from __future__ import annotations

from pathlib import Path

import pytest

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "browserstack_sample"


@pytest.fixture(scope="session")
def browserstack_dir() -> Path:
    """The real BrowserStack package (internal client data); skip when it is not present."""
    if not (FIXTURE_DIR / "report.html").is_file():
        pytest.skip("BrowserStack fixture not present (internal data, not in public mirrors)")
    return FIXTURE_DIR
