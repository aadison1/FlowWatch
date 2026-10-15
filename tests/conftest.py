import importlib
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
FIXTURES_DIR = Path(__file__).parent / "fixtures"

# Must be set BEFORE scripts/14_forecast_api.py is imported — it reads these
# env vars at module load time to decide where to load STAGES/BUNDLE/etc
# from. Pointing at the small synthetic fixtures (see
# tests/fixtures/generate_fixtures.py) instead of the real data/models
# symlinks means this suite never needs the external drive, the real
# ~170MB trained model, or network access to run.
os.environ.setdefault("FLOODWATCH_DATA_DIR", str(FIXTURES_DIR / "fixture_data"))
os.environ.setdefault("FLOODWATCH_MODELS_DIR", str(FIXTURES_DIR / "fixture_models"))
# The API caches /live and county forecasts for a minute or more; tests swap
# the USGS fetch between calls, so the suite runs uncached (one test turns it on).
os.environ.setdefault("FLOODWATCH_LIVE_CACHE_S", "0")
os.environ.setdefault("FLOODWATCH_COUNTY_CACHE_S", "0")

sys.path.insert(0, str(REPO_ROOT / "scripts"))


@pytest.fixture(scope="session")
def api_module():
    """The imported scripts/14_forecast_api.py module — a session fixture
    since importing it loads the (fixture) model/stages once, which is
    somewhat expensive and has no reason to repeat per-test."""
    return importlib.import_module("14_forecast_api")


@pytest.fixture(scope="session")
def client(api_module):
    """A TestClient used WITHOUT the `with` context-manager form —
    deliberately, so the app's lifespan handler never runs. That handler
    starts a daemon thread doing a real statewide USGS/IEM sweep every 15
    minutes; no test in this suite wants that running in the background."""
    from fastapi.testclient import TestClient
    return TestClient(api_module.app)


@pytest.fixture(autouse=True)
def _fresh_current_severity_cache():
    """
    /severity/current and /counties share a 5-minute cache of the live USGS
    fetch. Within a test session that would hand one test's faked fetch to
    the next, so every test starts with it empty.
    """
    mod = sys.modules.get("14_forecast_api")
    if mod is not None and hasattr(mod, "_CURRENT_SEVERITY_CACHE"):
        mod._CURRENT_SEVERITY_CACHE.update({"at": 0.0, "data": None})
    yield
