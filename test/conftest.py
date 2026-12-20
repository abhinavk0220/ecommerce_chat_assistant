import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


@pytest.fixture(autouse=True)
def fresh_watchdog():
    """Attack tests create strikes; reset so one test's lockout cannot leak into the next."""
    import watchdog

    watchdog.reset()
    yield
    watchdog.reset()
