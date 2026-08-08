"""
API-level tests using FastAPI's TestClient against the fixture model/data
(see conftest.py). Live network calls (USGS/IEM) are monkeypatched at their
lowest-level functions so these tests are fast, deterministic, and never
touch the real internet — the caching/batching wrappers above them still
run their real logic against the stub.
"""

import pytest


@pytest.fixture(autouse=True)
def stub_live_network(api_module, monkeypatch):
    """Applied to every test in this file — no test here should ever make
    a real HTTP call to USGS/IEM regardless of which endpoint it hits."""
    monkeypatch.setattr(api_module, "_fetch_live_precip_uncached", lambda icao: None)
    monkeypatch.setattr(api_module, "fetch_live_usgs_batch", lambda station_ids: {})


def test_health(client, api_module):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["model_loaded"] is True
    assert body["stations_with_stages"] == len(api_module.STAGES)


def test_stations_list_includes_moderate_stage(client):
    # Regression check: /stations used to omit moderate_stage entirely,
    # which silently broke the frontend's client-side severity
    # interpolation (it needs all 4 thresholds, not just 3) — see
    # web/src/utils/interpolateSeverity.js.
    r = client.get("/stations")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 4
    station = next(s for s in body["stations"] if s["station_id"] == "00000001")
    assert station["action_stage"] == 5.0
    assert station["minor_stage"] == 10.0
    assert station["moderate_stage"] == 15.0
    assert station["major_stage"] == 20.0


def test_stations_county_filter(client):
    r = client.get("/stations", params={"county": "48003"})
    body = r.json()
    assert body["count"] == 1
    assert body["stations"][0]["station_id"] == "00000003"


def test_forecast_basic_shape(client):
    r = client.post("/forecast", json={
        "station_id": "00000001",
        "current_height_ft": 6.0,
        "rate_1h": 0.2,
        "latitude": 32.5,
        "longitude": -96.5,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["station_id"] == "00000001"
    assert len(body["hourly_forecast"]) == 6
    assert [h["horizon_hours"] for h in body["hourly_forecast"]] == [1, 2, 3, 4, 5, 6]
    for h in body["hourly_forecast"]:
        assert h["severity"] in ("NONE", "LOW", "MODERATE", "HIGH", "CRITICAL")
        assert "confidence_pct" in h
        assert "confidence_interval_ft" in h
    # Non-negotiable per CLAUDE.md: every prediction carries depth in feet.
    assert all("depth_above_action_ft" in h for h in body["hourly_forecast"])
    assert "emergency_services_payload" in body


def test_forecast_unknown_station_still_returns_a_forecast(client):
    # Falls back to default stage thresholds rather than erroring — a
    # gauge not in our threshold table shouldn't take down the endpoint.
    r = client.post("/forecast", json={
        "station_id": "99999999",
        "current_height_ft": 3.0,
    })
    assert r.status_code == 200
    assert len(r.json()["hourly_forecast"]) == 6


def test_forecast_rejects_out_of_range_height(client):
    r = client.post("/forecast", json={
        "station_id": "00000001",
        "current_height_ft": 99999.0,  # exceeds the le=600.0 field constraint
    })
    assert r.status_code == 422


def test_forecast_batch_partial_failure_does_not_kill_whole_request(client):
    # Regression check: BatchForecastRequest used to type readings as
    # List[GaugeReading], which meant Pydantic validated (and rejected)
    # the ENTIRE batch if any single reading was malformed. Fixed to
    # accept raw dicts and validate individually — one bad reading must
    # only fail that one reading, not the other 49.
    r = client.post("/forecast/batch", json={
        "readings": [
            {"station_id": "00000001", "current_height_ft": 6.0},
            {"station_id": "00000002", "current_height_ft": "not-a-number"},
        ]
    })
    assert r.status_code == 200
    body = r.json()
    assert len(body["forecasts"]) == 1
    assert body["forecasts"][0]["station_id"] == "00000001"
    assert len(body["errors"]) == 1


def test_forecast_statewide_returns_503_before_cache_is_populated(client):
    # This TestClient is used without the `with` context manager
    # (conftest.py), so the app's lifespan/startup handler never runs and
    # the statewide cache is never populated — this exercises the exact
    # "first refresh cycle still running" path a real cold-started API
    # would show, and confirms it degrades to a clean 503 rather than a
    # 500 or an empty-but-200 response that would look like real data.
    r = client.get("/forecast/statewide")
    assert r.status_code == 503


def test_counties_endpoint_returns_valid_geojson_shape(client):
    r = client.get("/counties")
    assert r.status_code == 200
    body = r.json()
    assert body["type"] == "FeatureCollection"
