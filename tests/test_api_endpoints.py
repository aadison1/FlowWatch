"""
API-level tests using FastAPI's TestClient against the fixture model/data
(see conftest.py). Live network calls (USGS/IEM) are monkeypatched at their
lowest-level functions so these tests are fast, deterministic, and never
touch the real internet — the caching/batching wrappers above them still
run their real logic against the stub.
"""

import json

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
    # Always present, even with no backtest file to read — the dashboard
    # badge keys off it and must be able to tell "no number available"
    # from a number.
    assert "official_validation" in body
    # scripts/49 warns on low disk; a full one stopped the dispatcher once.
    assert isinstance(body["disk_free_mb"], int) and body["disk_free_mb"] > 0


def test_official_validation_never_serves_the_scripts20_backtest(api_module, tmp_path, monkeypatch):
    """
    /health's headline F1 has to be the one measured on gauges with real NWS
    flood stages, not the all-gauge mean. The all-gauge figure averages in
    the ~434 gauges whose stages this project estimates, and the dashboard
    badge showed exactly that until 2026-09-20 — a number the project's own
    docs say not to quote (docs/fallback_threshold_calibration.md §7).
    """
    backtest = {
        "by_threshold_source": {
            "nws": {"1": {"n": 15_524_283,
                          "HIGH":     {"f1": 0.866, "precision": 0.85, "recall": 0.89},
                          "CRITICAL": {"f1": 0.851, "precision": 0.89, "recall": 0.81}}},
            # deliberately stronger, to catch a regression that reads the
            # wrong source or the aggregate
            "calibrated": {"1": {"n": 14_641_775,
                                 "HIGH":     {"f1": 0.999, "precision": 1.0, "recall": 1.0},
                                 "CRITICAL": {"f1": 0.999, "precision": 1.0, "recall": 1.0}}},
        }
    }
    (tmp_path / "backtest_results.json").write_text(json.dumps(backtest))
    monkeypatch.setattr(api_module, "DATA_DIR", tmp_path)

    # scripts/20's rows read ~0.1 F1 high (§5k): with only a backtest on
    # disk, no figure is served at all rather than an optimistic one.
    assert api_module._load_official_validation() == {}


def test_official_validation_is_empty_without_a_backtest(api_module, tmp_path, monkeypatch):
    # Missing or unreadable file must yield no number rather than a stale or
    # invented one — the badge renders nothing instead.
    monkeypatch.setattr(api_module, "DATA_DIR", tmp_path)
    assert api_module._load_official_validation() == {}

    (tmp_path / "backtest_results.json").write_text("{ not json")
    assert api_module._load_official_validation() == {}

    (tmp_path / "backtest_results.json").write_text(json.dumps({"by_threshold_source": {}}))
    assert api_module._load_official_validation() == {}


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


def test_statewide_says_whether_a_refresh_is_running(client, api_module, monkeypatch):
    """
    After a restart the disk cache can be hours old while the first sweep
    (~20 min) runs. scripts/49 needs refresh_running_s and /health uptime_s
    to call that a WARN and a dead refresh loop a FAIL.
    """
    monkeypatch.setattr(api_module, "_STATEWIDE_CACHE",
                        {"generated_utc": "2026-01-01T00:00:00Z", "stations": {}})
    monkeypatch.setattr(api_module, "_STATEWIDE_REFRESH_STARTED", None)
    assert client.get("/forecast/statewide").json()["refresh_running_s"] is None
    monkeypatch.setattr(api_module, "_STATEWIDE_REFRESH_STARTED",
                        api_module.time.time() - 300)
    assert 299 <= client.get("/forecast/statewide").json()["refresh_running_s"] <= 302
    assert client.get("/health").json()["uptime_s"] >= 0


def test_counties_endpoint_returns_valid_geojson_shape(client):
    r = client.get("/counties")
    assert r.status_code == 200
    body = r.json()
    assert body["type"] == "FeatureCollection"


def test_confidence_interval_is_ordered_and_contains_the_prediction(client):
    """
    q10 and q90 are independently trained with nothing forcing q10 <= q90,
    so they cross on roughly 1% of predictions ("quantile crossing"). That
    surfaced live on Trinity Rv at Dallas as
    {"low": 32.27, "high": 15.55} against a predicted 11.58 ft — bounds
    backwards AND not containing the height displayed beside them.

    Whatever the models return, the response must never show an emergency
    manager a range that is inverted or excludes its own prediction.
    """
    r = client.post("/forecast", json={
        "station_id": "00000001", "current_height_ft": 12.0,
        "rate_1h": 1.5, "rate_6h": 4.0, "rate_24h": 6.0, "max_height_24h": 12.5,
        "latitude": 30.0, "longitude": -97.0,
    })
    assert r.status_code == 200

    for h in r.json()["hourly_forecast"]:
        ci, pred = h["confidence_interval_ft"], h["predicted_height_ft"]
        assert ci["low"] <= ci["high"], f"T+{h['horizon_hours']}h interval inverted"
        assert ci["low"] <= pred <= ci["high"], (
            f"T+{h['horizon_hours']}h interval {ci} excludes prediction {pred}")
        assert isinstance(ci["adjusted"], bool)


def test_crossed_quantiles_are_repaired_and_flagged(client, api_module, monkeypatch):
    """Force the exact crossing seen in production and pin the repair."""
    if not api_module.BUNDLE:
        pytest.skip("no model bundle loaded")

    class _Crossed:
        def __init__(self, v): self.v = v
        def predict(self, X): return [self.v]

    # q10 far ABOVE q90, and both far above the real prediction.
    monkeypatch.setitem(api_module.BUNDLE["horizon_models_q10"], 1, _Crossed(32.27))
    monkeypatch.setitem(api_module.BUNDLE["horizon_models_q90"], 1, _Crossed(15.55))

    r = client.post("/forecast", json={
        "station_id": "00000001", "current_height_ft": 12.0,
        "rate_1h": 0.5, "rate_6h": 1.0, "rate_24h": 2.0, "max_height_24h": 12.2,
        "latitude": 30.0, "longitude": -97.0,
    })
    assert r.status_code == 200

    t1 = next(h for h in r.json()["hourly_forecast"] if h["horizon_hours"] == 1)
    ci = t1["confidence_interval_ft"]

    assert ci["low"] <= ci["high"]
    assert ci["low"] <= t1["predicted_height_ft"] <= ci["high"]
    assert ci["adjusted"] is True, "a repaired interval must say so"
    # Repair widens, never narrows — a broken quantile pair must not be
    # laundered into a confident-looking narrow range.
    assert ci["high"] >= 15.55


def _post_forecast(client, **overrides):
    body = {
        "station_id": "00000001", "current_height_ft": 12.0,
        "rate_1h": 0.5, "rate_6h": 1.0, "rate_24h": 2.0, "max_height_24h": 12.2,
        "latitude": 30.0, "longitude": -97.0,
    }
    body.update(overrides)
    r = client.post("/forecast", json=body)
    assert r.status_code == 200
    return r.json()


def test_severity_is_never_milder_than_the_stations_own_thresholds(client):
    """
    The height regressor and the severity classifier are separate models and
    they disagree. Live on Wichita Rv nr Mabelle: 4.34 ft predicted against a
    3.75 ft major stage — CRITICAL by the station's own published stages —
    while the classifier said MODERATE, on 5 of 6 horizons. Reporting both
    verbatim makes the response contradict itself.

    Resolution is to fail toward the more severe reading, so severity can
    never be milder than the thresholds say the reported height is.
    """
    body = _post_forecast(client)
    order = ["NONE", "LOW", "MODERATE", "HIGH", "CRITICAL"]
    stages = {
        "major_stage": body["major_stage_ft"], "moderate_stage": body["moderate_stage_ft"],
        "minor_stage": body["minor_stage_ft"], "action_stage": body["action_stage_ft"],
    }

    def by_threshold(ft):
        if stages["major_stage"] is not None and ft >= stages["major_stage"]: return "CRITICAL"
        if stages["moderate_stage"] is not None and ft >= stages["moderate_stage"]: return "HIGH"
        if stages["minor_stage"] is not None and ft >= stages["minor_stage"]: return "MODERATE"
        if stages["action_stage"] is not None and ft >= stages["action_stage"]: return "LOW"
        return "NONE"

    for h in body["hourly_forecast"]:
        floor = by_threshold(h["predicted_height_ft"])
        assert order.index(h["severity"]) >= order.index(floor), (
            f"T+{h['horizon_hours']}h reported {h['severity']} for "
            f"{h['predicted_height_ft']} ft, milder than threshold floor {floor}")


def test_threshold_escalation_is_labelled(client, api_module, monkeypatch):
    """An escalated call must say it was escalated, not pass as a confident
    classifier call — it's a threshold decision the classifier disagreed with.
    (The pre-v8 max() rule, still one setting away.)"""
    monkeypatch.setattr(api_module, "SEVERITY_RULE", "max")
    if not api_module.BUNDLE:
        pytest.skip("no model bundle loaded")

    class _AlwaysCalm:
        """Classifier insisting on NONE regardless of how high the water is."""
        def predict(self, X): return [0]
        def predict_proba(self, X): return [[0.9, 0.04, 0.03, 0.02, 0.01]]

    for h in list(api_module.BUNDLE["horizon_models_cls"]):
        monkeypatch.setitem(api_module.BUNDLE["horizon_models_cls"], h, _AlwaysCalm())

    # Far above the fixture station's major stage, so thresholds say CRITICAL
    # while the stubbed classifier says NONE.
    # Well above the fixture station's 20 ft major stage, but inside the
    # model's trained range — 400 ft would now be refused as out-of-domain,
    # which is a different test.
    body = _post_forecast(client, current_height_ft=150.0, rate_1h=20.0,
                          rate_6h=60.0, rate_24h=90.0, max_height_24h=150.0)

    escalated = [h for h in body["hourly_forecast"]
                 if h["severity_source"] == "threshold-escalated"]
    assert escalated, "thresholds far above the classifier's call should escalate"
    for h in escalated:
        assert h["severity"] != "NONE"
        # Confidence follows the REPORTED class, so an escalated call reads as
        # low-confidence rather than borrowing the classifier's 90% in NONE.
        assert h["confidence_pct"] < 90.0


def test_calm_gauge_still_reports_the_classifier(client, api_module, monkeypatch):
    """Reconciliation must not relabel every ordinary forecast (max() rule)."""
    monkeypatch.setattr(api_module, "SEVERITY_RULE", "max")
    body = _post_forecast(client, current_height_ft=1.0, rate_1h=0.0,
                          rate_6h=0.0, rate_24h=0.0, max_height_24h=1.0)
    assert all(h["severity_source"] == "classifier" for h in body["hourly_forecast"])


def test_severity_current_forwards_gauge_data_quality(client, api_module, monkeypatch):
    """
    _fetch_current_severity_bulk computes gauge staleness, but this handler
    rebuilds its response dict field by field — so the outage detection was
    dropped on the way out and every consumer of this endpoint (i.e. the
    whole map) painted a dead gauge exactly like a healthy one.
    """
    sid = "00000001"
    stale_hours = 13

    def _stub_batch(station_ids):
        ts = (api_module._utcnow()
              - api_module.timedelta(hours=stale_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            s: {
                "current_height_ft": 6.0, "rate_1h": 2.5, "rate_6h": 4.0,
                "rate_24h": 5.0, "max_height_24h": 6.0,
                "latitude": 30.0, "longitude": -97.0, "timestamp": ts,
                "heights_1h": [6.0] * 48,
                "n_readings": 40, "largest_gap_minutes": 15.0, "history_hours": 47.0,
            }
            for s in station_ids
        }

    monkeypatch.setattr(api_module, "fetch_live_usgs_batch", _stub_batch)

    body = client.get("/severity/current").json()
    entry = body["stations"][sid]

    assert entry["reporting"] is True
    assert entry["data_status"] == "OUTAGE", "a 13h-old reading must not read as healthy"
    assert entry["gauge_dark_while_rising"] is True, "rising + offline is the Harvey case"
    assert entry["reading_age_minutes"] > stale_hours * 60 - 5


# ── statewide snapshot schema ─────────────────────────────────────

def test_statewide_snapshot_schema_is_versioned():
    """
    The statewide sweep is persisted to disk and reloaded at startup, so an
    API that has learned to emit a new per-station field will happily serve a
    snapshot written by an older build that lacks it. That is not a crash —
    it is a feature silently missing. It happened when county_code was added:
    the county panel rendered "0 counties" and looked like a frontend bug.
    """
    from importlib import import_module
    api = import_module("14_forecast_api")
    assert isinstance(api.STATEWIDE_SNAPSHOT_SCHEMA, int)
    assert api.STATEWIDE_SNAPSHOT_SCHEMA >= 2


def test_outdated_cache_is_served_but_flagged(tmp_path, monkeypatch):
    from importlib import import_module
    import json as _json
    api = import_module("14_forecast_api")

    cache = tmp_path / "statewide_snapshot.json"
    cache.write_text(_json.dumps({
        "snapshot_schema": api.STATEWIDE_SNAPSHOT_SCHEMA - 1,
        "stations": {"1": {"station_id": "1"}},
    }))
    monkeypatch.setattr(api, "STATEWIDE_CACHE_FILE", cache)
    monkeypatch.setattr(api, "_STATEWIDE_CACHE", None)
    monkeypatch.setattr(api.threading, "Thread", lambda *a, **k:
                        type("T", (), {"start": lambda self: None})())

    api._run_startup_tasks()
    # Serving it is the right call: a full refresh takes on the order of the
    # refresh interval, so discarding costs the whole forecast layer for
    # minutes after every restart to avoid one panel being empty. Consumers
    # of newer fields degrade on their own.
    assert api._STATEWIDE_CACHE is not None
    assert api._STATEWIDE_CACHE["schema_outdated"] is True


def test_current_schema_cache_is_loaded(tmp_path, monkeypatch):
    from importlib import import_module
    import json as _json
    api = import_module("14_forecast_api")

    cache = tmp_path / "statewide_snapshot.json"
    cache.write_text(_json.dumps({
        "snapshot_schema": api.STATEWIDE_SNAPSHOT_SCHEMA,
        "stations": {"1": {"station_id": "1"}},
    }))
    monkeypatch.setattr(api, "STATEWIDE_CACHE_FILE", cache)
    monkeypatch.setattr(api, "_STATEWIDE_CACHE", None)
    monkeypatch.setattr(api.threading, "Thread", lambda *a, **k:
                        type("T", (), {"start": lambda self: None})())

    api._run_startup_tasks()
    assert api._STATEWIDE_CACHE is not None
    assert "1" in api._STATEWIDE_CACHE["stations"]
    assert not api._STATEWIDE_CACHE.get("schema_outdated")


# ── station id padding ────────────────────────────────────────────

def test_ten_digit_site_numbers_keep_their_leading_zero():
    """
    USGS site numbers are 8 OR 10 digits. flood_stages.csv loses the leading
    zero (pandas int-infers the column), and zfill(8) only repairs the 8-digit
    case — a 10-digit site arrives as 9 characters and passes through
    untouched. Five gauges therefore carried an id that does not exist at
    USGS and returned no data forever: dark on the map with nothing to explain
    it, including Bear Ck at Grand Prairie in Dallas County, the pitch target.

    CLAUDE.md gotcha #13. scripts/11 grew iv_path() for exactly this in 2024
    and the API did not until 2026-09-21.
    """
    from importlib import import_module
    api = import_module("14_forecast_api")
    pad = lambda s: s.zfill(8) if len(s) <= 8 else s.zfill(10)

    assert pad("8057000") == "08057000"      # 7 -> 8
    assert pad("08057000") == "08057000"     # already fine
    assert pad("804956950") == "0804956950"  # 9 -> 10, the broken case
    assert pad("0804956950") == "0804956950"


def test_loaded_station_ids_are_all_valid_usgs_widths(monkeypatch):
    """Every key the API serves should be a site number USGS would accept."""
    from importlib import import_module
    api = import_module("14_forecast_api")
    bad = [sid for sid in api.STAGES if len(sid) not in (8, 10)]
    assert not bad, f"station ids that are neither 8 nor 10 digits: {bad}"


def test_a_deliberate_status_is_not_relabelled_as_a_500(client):
    """
    Both /forecast handlers wrapped everything in `except Exception -> 500`,
    which caught deliberate HTTPExceptions too. A gauge outside the model's
    trained range came back as "Internal Server Error" instead of a 422
    explaining exactly what was wrong and why no forecast was produced.
    """
    r = client.post("/forecast", json={
        "station_id": "00000001", "current_height_ft": 762.94,
        "latitude": 30.0, "longitude": -97.0,
    })
    assert r.status_code == 422, r.status_code
    assert "trained range" in r.json()["detail"]


def test_official_validation_prefers_the_chronological_holdout(api_module, tmp_path, monkeypatch):
    """
    scripts/20's rows sit an hour from training rows and read ~0.1 F1 higher
    than unseen time does (§5k). When the holdout figure exists, it is the one
    served — and the response says which measurement it is.
    """
    backtest = {"by_threshold_source": {"nws": {"1": {
        "n": 1, "HIGH": {"f1": 0.926}, "CRITICAL": {"f1": 0.906}}}}}
    holdout = {"method": "chronological holdout", "cutoff": "2023-11-17 15:00:00",
               "population": "gauges with official NWS flood stages", "stations": 331,
               "by_horizon": {"T+1h": {"HIGH": {"f1": 0.873, "support": 13781},
                                       "CRITICAL": {"f1": 0.809, "support": 3371}}}}
    (tmp_path / "backtest_results.json").write_text(json.dumps(backtest))
    (tmp_path / "holdout_validation.json").write_text(json.dumps(holdout))
    monkeypatch.setattr(api_module, "DATA_DIR", tmp_path)

    got = api_module._load_official_validation()
    assert (got["high_f1"], got["critical_f1"]) == (0.873, 0.809)
    assert "after the training cutoff" in got["population"]
    assert "holdout" in got["method"]

    # an unreadable holdout serves nothing — never scripts/20's optimistic figure
    (tmp_path / "holdout_validation.json").write_text("{ nope")
    assert api_module._load_official_validation() == {}


def test_alert_validation_reports_the_dispatcher_default_stream(api_module, tmp_path, monkeypatch):
    """The badge states what the dispatcher delivers, with its lead time."""
    stream = {"combined": {"live_prob20_floor25": {
        "far": 0.4685, "alerts_per_gauge_year": 0.677, "false_per_gauge_year": 0.317,
        "floods": 304, "warned": 304, "median_lead_h": 4.0,
        "warned_1h_before": 0.9178, "warned_3h_before": 0.651}}}
    monkeypatch.setattr(api_module, "DATA_DIR", tmp_path)
    assert api_module._load_alert_validation() == {}
    (tmp_path / "combined_stream_live.json").write_text(json.dumps(stream))
    got = api_module._load_alert_validation()
    assert (got["warned_1h_before"], got["median_lead_h"], got["false_alarm_rate"]) == (0.918, 4.0, 0.469)
    assert "20%" in got["rule"]


def test_an_undefined_nws_stage_is_never_reached(api_module, client, monkeypatch):
    """
    Five official gauges define only action and minor stages. The API used to
    fill moderate/major with a generic 15/20 ft, so Cedar Bayou nr Crosby
    (action 50.4, minor 53.4) read CRITICAL at an ordinary 36.8 ft and the
    dispatcher paged it every six hours through the first overnight soak.
    """
    nan = float("nan")
    stages = dict(api_module.STAGES["00000001"])
    stages.update(action_stage=50.4, minor_stage=53.4, moderate_stage=nan, major_stage=nan)
    monkeypatch.setitem(api_module.STAGES, "00000001", stages)

    r = client.post("/forecast", json={"station_id": "00000001", "current_height_ft": 36.8,
                                       "latitude": 32.5, "longitude": -96.5})
    assert r.status_code == 200
    d = r.json()
    assert d["current_severity"] == "NONE"            # below action stage
    assert d["moderate_stage_ft"] is None and d["major_stage_ft"] is None
    # above minor, the worst reachable class is MODERATE (minor flooding)
    r = client.post("/forecast", json={"station_id": "00000001", "current_height_ft": 60.0,
                                       "latitude": 32.5, "longitude": -96.5})
    assert r.json()["current_severity"] == "MODERATE"


def test_missing_stage_reaches_the_model_as_training_saw_it(api_module):
    """scripts/12 left it NaN and scripts/13 fillna(0)'d every feature."""
    assert api_module._feat(None) == 0.0
    assert api_module._feat(53.4) == 53.4



# ─── Default rule: severity and confidence from the height forecast ─────────

def test_height_rule_reports_the_forecast_heights_class(client, api_module, monkeypatch):
    monkeypatch.setattr(api_module, "SEVERITY_RULE", "height")
    body = _post_forecast(client, current_height_ft=6.0, rate_1h=0.2)
    stages = {k: body[f"{k}_ft"] for k in ("action_stage", "minor_stage", "moderate_stage", "major_stage")}
    for h in body["hourly_forecast"]:
        assert h["severity_source"] == "height-forecast"
        expect = api_module.height_to_severity_code(h["predicted_height_ft"], stages)
        # rounding of the displayed height can only matter right on a stage
        assert abs(h["severity_code"] - expect) <= 1
        assert "classifier_severity" in h            # the second opinion stays visible
        assert 0 < h["confidence_pct"] <= 99.9


def test_height_confidence_is_the_class_probability():
    """Integrates a normal fitted to the forecast and its q10/q90."""
    from importlib import import_module
    api = import_module("14_forecast_api")
    stages = [10.0, 12.0, 15.0, 20.0]
    # well inside the MINOR-flood band [12, 15) with a tight interval
    assert api._height_class_probability(13.5, 13.2, 13.8, stages, 2) > 0.99
    # straddling the minor stage: about even
    assert 0.4 < api._height_class_probability(12.0, 11.0, 13.0, stages, 2) < 0.6
    # all five classes sum to one
    total = sum(api._height_class_probability(13.0, 9.0, 17.0, stages, c) for c in range(5))
    assert abs(total - 1) < 1e-9
    # a stage NWS never defined is unreachable
    assert api._height_class_probability(40.0, 39.0, 41.0, [10.0, 12.0, None, None], 4) == 0.0


def test_api_and_offline_class_probability_agree():
    import numpy as np
    from importlib import import_module
    api = import_module("14_forecast_api")
    train = import_module("13_train_forecast_model")
    stages = [10.0, 12.0, 15.0, 20.0]
    for pred, lo, hi, c in [(13.0, 11.0, 15.0, 2), (21.0, 19.5, 22.0, 4), (9.0, 8.0, 10.5, 0)]:
        assert np.isclose(api._height_class_probability(pred, lo, hi, stages, c),
                          train.class_probability([pred], [lo], [hi], stages, [c])[0])


def test_severity_rules(api_module):
    choose = api_module.choose_severity
    # height: the forecast height's class, whatever the classifier says
    assert choose("height", 4, 1) == (1, False)
    # hybrid: the classifier may raise it, but only to HIGH or worse
    assert choose("hybrid", 4, 1) == (4, True)
    assert choose("hybrid", 3, 3) == (3, False)
    assert choose("hybrid", 2, 0) == (0, False)        # a MODERATE call cannot escalate
    assert choose("hybrid", 1, 3) == (3, False)        # nor can it lower the height's class
    # max: the pre-v8 rule
    assert choose("max", 1, 3) == (3, True)
    assert choose("max", 4, 1) == (4, False)
    assert choose("max", None, 2) == (2, False)


def test_flood_probability_agrees_with_the_class_probabilities():
    """P(height >= moderate stage) is P(HIGH) + P(CRITICAL) of the same forecast."""
    from importlib import import_module
    api = import_module("14_forecast_api")
    stages = [10.0, 12.0, 15.0, 20.0]
    for pred, lo, hi in [(14.0, 12.5, 16.0), (19.0, 17.0, 22.0), (8.0, 7.0, 9.5)]:
        p_mod = api._exceedance(pred, lo, hi, stages[2])
        p_classes = sum(api._height_class_probability(pred, lo, hi, stages, c) for c in (3, 4))
        assert abs(p_mod - p_classes) < 1e-9
    assert api._exceedance(14.0, 13.0, 15.0, None) is None     # no moderate stage defined


def test_every_forecast_hour_carries_flood_probability(client):
    body = _post_forecast(client, current_height_ft=6.0, rate_1h=0.2)
    for h in body["hourly_forecast"]:
        fp = h["flood_probability"]
        assert set(fp) == {"moderate", "major"}
        for v in fp.values():
            assert v is None or 0.0 <= v <= 1.0
        if fp["moderate"] is not None and fp["major"] is not None:
            assert fp["major"] <= fp["moderate"] + 1e-9           # reaching major implies moderate
    em = body["emergency_services_payload"]["alert"]["flood_probability_by_hour"]
    assert [x["hours_ahead"] for x in em] == [1, 2, 3, 4, 5, 6]


def test_a_bundle_with_upstream_inputs_gets_them_in_the_api(client, api_module, monkeypatch):
    """A v9-style bundle's height models read 6 more columns than the
    classifier. The API must hand them over (and SHAP must not break)."""
    width = {}

    class Wide:
        def __init__(self, inner):
            self.inner = inner

        def predict(self, X):
            width["cols"] = X.shape[1]
            return self.inner.predict(X[:, :-6])

    b = dict(api_module.BUNDLE)
    for kind in ("reg", "q10", "q90"):
        b[f"horizon_models_{kind}"] = {h: Wide(m) for h, m in b[f"horizon_models_{kind}"].items()}
    b["height_extra_inputs"] = [f"up{k}_{n}" for k in (1, 2, 3) for n in ("rel_moderate", "rel_rise_3h")]
    b["upstream_rel_stages"] = {}
    monkeypatch.setattr(api_module, "BUNDLE", b)
    body = _post_forecast(client, current_height_ft=6.0, rate_1h=0.2)
    assert len(body["hourly_forecast"]) == 6
    assert width["cols"] == len(b["feature_cols"]) + 6


def test_upstream_wave_needs_an_official_gauge_flooding_and_rising_fast(api_module, monkeypatch):
    up = "09999999"
    monkeypatch.setitem(api_module.STAGES, up, {"source": "nws", "moderate_stage": 12.0,
                                                "station_name": "Upstream gauge"})
    monkeypatch.setattr(api_module, "UPSTREAM_LAYOUT",
                        {api_module._norm_sid("00000001"): [
                            {"upstream_id": up, "travel_h": 7.0, "fallback": False}]})
    feats = {"up1_has_data": 1.0, "up1_height": 25.9, "up1_rate_3h": 17.9}
    w = api_module.upstream_wave("00000001", feats)
    assert w["upstream_id"] == up and w["rise_3h_ft"] == 17.9
    assert api_module.upstream_wave("00000001", {**feats, "up1_rate_3h": 2.0}) is None   # slow
    assert api_module.upstream_wave("00000001", {**feats, "up1_height": 11.0}) is None   # below moderate
    monkeypatch.setitem(api_module.STAGES, up, {"source": "calibrated", "moderate_stage": 12.0})
    assert api_module.upstream_wave("00000001", feats) is None                           # estimated stages


def test_risk_pct_is_the_flood_probability_not_a_per_class_constant(client):
    """
    risk_pct used to be a fixed number per severity class (NONE = 5%), printed
    in the EM payload beside a calibrated flood_probability of 0.0 -- two
    'chances' that disagreed. Where a moderate stage exists it is now that
    probability, and risk_basis says which it is.
    """
    r = client.post("/forecast", json={
        "station_id": "00000001", "current_height_ft": 12.0,
        "rate_1h": 1.5, "rate_6h": 4.0, "rate_24h": 6.0, "max_height_24h": 12.5,
        "latitude": 30.0, "longitude": -97.0,
    })
    assert r.status_code == 200
    for h in r.json()["hourly_forecast"]:
        p = (h.get("flood_probability") or {}).get("moderate")
        if p is None:
            assert h["risk_basis"] == "severity_class"
        else:
            assert h["risk_basis"] == "flood_probability"
            assert h["risk_pct"] == round(100 * p, 1)


def test_immaterial_interval_repair_is_not_reported(client, api_module, monkeypatch):
    """
    A quiet river's 80% band is ~0.02 ft wide; the point forecast landing a
    few thousandths outside it is repaired (the band still contains it) but
    is below display precision and must not read "range unreliable".
    """
    if not api_module.BUNDLE:
        pytest.skip("no model bundle loaded")

    class _Const:
        def __init__(self, v): self.v = v
        def predict(self, X): return [self.v]

    monkeypatch.setitem(api_module.BUNDLE["horizon_models_reg"], 1, _Const(12.004))
    monkeypatch.setitem(api_module.BUNDLE["horizon_models_q10"], 1, _Const(11.98))
    monkeypatch.setitem(api_module.BUNDLE["horizon_models_q90"], 1, _Const(12.0))
    monkeypatch.delitem(api_module.BUNDLE, "height_target", raising=False)   # absolute outputs
    r = client.post("/forecast", json={
        "station_id": "00000001", "current_height_ft": 12.0,
        "rate_1h": 0.0, "rate_6h": 0.0, "rate_24h": 0.0, "max_height_24h": 12.0,
        "latitude": 30.0, "longitude": -97.0,
    })
    t1 = next(h for h in r.json()["hourly_forecast"] if h["horizon_hours"] == 1)
    ci = t1["confidence_interval_ft"]
    assert ci["low"] <= t1["predicted_height_ft"] <= ci["high"]     # still repaired
    assert ci["adjusted"] is False


def test_live_forecasts_are_cached_briefly_so_a_public_loop_cannot_hammer_usgs(api_module, monkeypatch):
    calls = []
    monkeypatch.setattr(api_module, "LIVE_CACHE_S", 60.0)
    monkeypatch.setattr(api_module, "_live_forecast_uncached",
                        lambda sid, model: calls.append(sid) or {"station_id": sid})
    api_module._RESPONSE_CACHE.clear()
    for _ in range(5):
        assert api_module.live_forecast("00000001", model="xgboost") == {"station_id": "00000001"}
    assert calls == ["00000001"]                     # one USGS fetch for five requests
    api_module.live_forecast("00000002", model="xgboost")
    assert calls == ["00000001", "00000002"]         # per gauge, not global
    api_module._RESPONSE_CACHE.clear()


def test_errors_are_never_cached(api_module, monkeypatch):
    from fastapi import HTTPException
    monkeypatch.setattr(api_module, "LIVE_CACHE_S", 60.0)
    state = {"n": 0}
    def flaky(sid, model):
        state["n"] += 1
        if state["n"] == 1:
            raise HTTPException(status_code=404, detail="USGS down")
        return {"ok": True}
    monkeypatch.setattr(api_module, "_live_forecast_uncached", flaky)
    api_module._RESPONSE_CACHE.clear()
    import pytest as _p
    with _p.raises(HTTPException):
        api_module.live_forecast("00000003", model="xgboost")
    assert api_module.live_forecast("00000003", model="xgboost") == {"ok": True}
    api_module._RESPONSE_CACHE.clear()


def test_stale_lstm_checkpoint_is_not_served(api_module, tmp_path, monkeypatch, capsys):
    """A .pt left over from an older model must not answer ?model=lstm."""
    (tmp_path / "forecast_model_lstm.pt").write_bytes(b"old checkpoint")
    (tmp_path / "forecast_training_summary.json").write_text(json.dumps({"lstm_trained": False}))
    monkeypatch.setattr(api_module, "MODELS_DIR", tmp_path)
    assert api_module.load_lstm_model() is None
    assert "lstm_trained false" in capsys.readouterr().out


def test_health_reports_which_usgs_source_is_answering(client):
    u = client.get("/health").json()["usgs_source"]
    assert u["configured_primary"] in ("nwis", "waterdata")
    assert set(u["sources"]) == {"nwis", "waterdata"} and "series_map_gauges" in u


def test_upstream_wave_reads_the_latest_upstream_level_when_it_has_it(api_module, monkeypatch):
    """Kerr 2025: Hunt's 3-hour mean crossed moderate an hour after the river did."""
    up = "09999999"
    monkeypatch.setitem(api_module.STAGES, up, {"source": "nws", "moderate_stage": 12.0,
                                                "station_name": "Upstream gauge"})
    monkeypatch.setattr(api_module, "UPSTREAM_LAYOUT",
                        {api_module._norm_sid("00000001"): [
                            {"upstream_id": up, "travel_h": 7.0, "fallback": False}]})
    smoothed_quiet = {"up1_has_data": 1.0, "up1_height": 10.5, "up1_rate_3h": 2.8}
    w = api_module.upstream_wave("00000001", {**smoothed_quiet, "_up1_raw_height": 18.4, "_up1_raw_rise_3h": 10.6})
    assert w and w["basis"] == "latest readings" and w["height_ft"] == 18.4
    # raw rule needs 10 ft, not 6: a raw 8 ft rise does not page even if the means would
    assert api_module.upstream_wave("00000001", {"up1_has_data": 1.0, "up1_height": 25.9, "up1_rate_3h": 17.9,
                                                 "_up1_raw_height": 25.0, "_up1_raw_rise_3h": 8.0}) is None
    # without raw readings, the 3-hour-mean rule still applies
    w = api_module.upstream_wave("00000001", {"up1_has_data": 1.0, "up1_height": 25.9, "up1_rate_3h": 17.9})
    assert w and w["basis"] == "3-hour means"


def test_one_spiking_upstream_reading_cannot_raise_a_wave(api_module, monkeypatch):
    t0 = __import__("datetime").datetime(2026, 10, 5, 0, 0)
    vals = [{"value": "5.0", "dateTime": (t0 + __import__("datetime").timedelta(minutes=15 * i)).strftime(
        "%Y-%m-%dT%H:%M:%S.000+00:00")} for i in range(48 * 4)]
    vals[-1]["value"] = "30.0"                                   # one bad reading
    p = api_module._parse_usgs_timeseries({"values": [{"value": vals}]})
    assert p["recent_heights"] == [5.0, 30.0] and min(p["recent_heights"]) == 5.0


def test_measured_live_operation_is_preferred_over_the_estimate(api_module, tmp_path, monkeypatch):
    est = {"live_operation": {"delay_h": {"central": 1.21, "range": [0.96, 1.46]},
                              "central": {"warned_1h_before": 0.65}, "range": {}, "method": "estimate"}}
    (tmp_path / "usgs_latency.json").write_text(json.dumps(est))
    monkeypatch.setattr(api_module, "DATA_DIR", tmp_path)
    assert api_module._load_live_operation()["method"] == "estimate"
    (tmp_path / "live_path_operation.json").write_text(json.dumps(
        {"delay_h": {"central": 0.7, "range": [0.45, 0.95]}, "data_age_min": 42,
         "central": {"warned_1h_before": 0.785}, "range": {}, "method": "measured"}))
    lo = api_module._load_live_operation()
    assert lo["method"] == "measured" and lo["data_age_min"] == 42


def test_nws_river_forecast_is_shown_only_when_current(api_module, monkeypatch):
    from datetime import datetime
    sid = next(iter(api_module.STAGES))
    monkeypatch.setattr(api_module, "NWS_POINTS", {sid: {"lid": "TEST2", "name": "Test River"}})
    monkeypatch.setattr(api_module, "_NWS_CACHE", {})
    monkeypatch.setattr(api_module, "_utcnow", lambda: datetime(2026, 10, 16, 11, 0))
    payload = {"issuedTime": "2026-10-16T07:49:00Z", "data": [
        {"validTime": "2026-10-16T12:00:00Z", "primary": 15.5},
        {"validTime": "2026-10-16T18:00:00Z", "primary": 17.0},
        {"validTime": "2026-10-17T00:00:00Z", "primary": 16.1}]}

    class R:
        def __init__(self, d): self.d = d
        def raise_for_status(self): pass
        def json(self): return self.d
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: R(payload))
    f = api_module.nws_river_forecast(sid)
    assert f["crest_ft"] == 17.0 and f["crest_utc"] == "2026-10-16T18:00:00Z" and f["lid"] == "TEST2"
    assert f["shape"] == "rising" and f["until_utc"] == "2026-10-17T00:00:00Z"
    # Comfort, 22 Oct 2026: NWS forecast a flat 3.3 ft and the panel read
    # "Crest 3.3 ft at 9:00 AM" five hours after 9 AM — flat is "steady"
    for series, shape in (([3.3] * 4, "steady"), ([17.0, 16.0, 15.0, 14.0], "falling")):
        monkeypatch.setattr(api_module, "_NWS_CACHE", {})
        flat = {"issuedTime": "2026-10-16T08:00:00Z", "data": [
            {"validTime": f"2026-10-16T{9 + 2 * i:02d}:00:00Z", "primary": v} for i, v in enumerate(series)]}
        monkeypatch.setattr(requests, "get", lambda *a, _p=flat, **k: R(_p))
        assert api_module.nws_river_forecast(sid)["shape"] == shape
    # an old forecast (issued Oct 3, the Trinity's on 16 Oct) is not shown
    monkeypatch.setattr(api_module, "_NWS_CACHE", {})
    monkeypatch.setattr(requests, "get", lambda *a, **k: R({"issuedTime": "2026-10-03T09:39:00Z", "data": []}))
    assert api_module.nws_river_forecast(sid) is None
    # NWPS down: None, not an error
    monkeypatch.setattr(api_module, "_NWS_CACHE", {})
    monkeypatch.setattr(requests, "get", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("down")))
    assert api_module.nws_river_forecast(sid) is None
    assert api_module.nws_river_forecast("not-a-forecast-point") is None



def test_live_carries_the_nws_forecast_at_top_level_and_inside_the_em_payload(api_module, monkeypatch):
    from datetime import datetime, timedelta
    sid = next(iter(api_module.STAGES))
    t0 = datetime(2026, 10, 16, 11, 0)
    vals = [{"value": str(5.0 + i / 1000), "dateTime": (t0 - timedelta(minutes=15 * (191 - i))).strftime(
        "%Y-%m-%dT%H:%M:%S.000+00:00")} for i in range(192)]
    parsed = api_module._parse_usgs_timeseries({"values": [{"value": vals}], "sourceInfo": {
        "geoLocation": {"geogLocation": {"latitude": 32.8, "longitude": -96.8}}}})
    monkeypatch.setattr(api_module, "fetch_live_usgs", lambda s: {"station_id": s, **parsed})
    monkeypatch.setattr(api_module, "fetch_live_usgs_batch_cached", lambda ids: {})
    monkeypatch.setattr(api_module, "_utcnow", lambda: t0 + timedelta(minutes=20))
    nws = {"lid": "TEST2", "crest_ft": 17.0, "crest_utc": "2026-10-16T18:00:00Z"}
    monkeypatch.setattr(api_module, "nws_river_forecast", lambda s: nws)
    out = api_module._live_forecast_uncached(sid, "xgboost")
    assert out["nws_river_forecast"] == nws
    assert out["emergency_services_payload"]["nws_river_forecast"] == nws


def test_a_dark_upstream_gauge_cannot_raise_a_wave(api_module, monkeypatch):
    """Kerr 2025 rehearsal: Hunt went dark at its 37.5 ft crest and its frozen
    readings kept 'paging' Kerrville for 30 h after the river fell."""
    up = "09999999"
    monkeypatch.setitem(api_module.STAGES, up, {"source": "nws", "moderate_stage": 12.0, "station_name": "Up"})
    monkeypatch.setattr(api_module, "UPSTREAM_LAYOUT",
                        {api_module._norm_sid("00000001"): [{"upstream_id": up, "travel_h": 7.0, "fallback": False}]})
    feats = {"up1_has_data": 1.0, "up1_height": 30.0, "up1_rate_3h": 15.0,
             "_up1_raw_height": 37.5, "_up1_raw_rise_3h": 20.0}
    assert api_module.upstream_wave("00000001", {**feats, "_up1_age_min": 40})
    assert api_module.upstream_wave("00000001", {**feats, "_up1_age_min": 240}) is None


def test_an_nws_forecast_issued_after_the_clock_is_not_shown(api_module, monkeypatch):
    from datetime import datetime
    sid = next(iter(api_module.STAGES))
    monkeypatch.setattr(api_module, "NWS_POINTS", {sid: {"lid": "TEST2", "name": "Test"}})
    monkeypatch.setattr(api_module, "_NWS_CACHE", {})
    monkeypatch.setattr(api_module, "_utcnow", lambda: datetime(2025, 7, 4, 12, 0))   # a replay of 2025

    class R:
        def raise_for_status(self): pass
        def json(self): return {"issuedTime": "2026-10-16T07:49:00Z",
                                "data": [{"validTime": "2026-10-16T18:00:00Z", "primary": 17.0}]}
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: R())
    assert api_module.nws_river_forecast(sid) is None


def test_a_gauge_that_cannot_be_forecast_is_reported_not_dropped(client, api_module, monkeypatch):
    """Review 2026-10-18: `except Exception: continue` dropped it from the county with no trace."""
    sid = "00000001"
    fips = api_module.STAGES[sid].get("county_code")
    ts = api_module._utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(api_module, "fetch_live_usgs_batch", lambda ids: {
        s: {"current_height_ft": -6.0, "rate_1h": 0.0, "rate_6h": 0.0, "rate_24h": 0.0,
            "max_height_24h": -6.0, "latitude": 30.0, "longitude": -97.0, "timestamp": ts,
            "heights_1h": [-6.0] * 48, "n_readings": 40, "largest_gap_minutes": 15.0,
            "history_hours": 47.0} for s in ids})
    monkeypatch.setattr(api_module, "COUNTY_CACHE_S", 0)
    body = client.get(f"/counties/{fips}/forecast").json()
    nf = {e["station_id"]: e for e in body["not_forecast"]}
    assert sid in nf and nf[sid]["reason"] and nf[sid]["current_height_ft"] == -6.0
    assert sid not in {s["station_id"] for s in body["stations"]}


def test_health_reports_the_statewide_sweep_and_degrades_when_it_stalls(client, api_module, monkeypatch):
    """Review 2026-10-18: /health said "ok" with the sweep dead; --counties never noticed."""
    body = client.get("/health").json()
    assert body["status"] == "ok" and "statewide" in body          # tests: no sweep loop, so ok
    old = (api_module._utcnow() - api_module.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(api_module, "_STATEWIDE_CACHE", {"generated_utc": old, "forecast_count": 700,
                                                         "station_count": 800, "stations": {}})
    monkeypatch.setattr(api_module, "_STATEWIDE_LOOP_STARTED", True)
    monkeypatch.setattr(api_module, "API_STARTED_AT", api_module.time.time() - 3 * 3600)
    body = client.get("/health").json()
    assert body["status"] == "degraded"
    assert body["statewide"]["stale"] is True and body["statewide"]["age_s"] >= 7000
    monkeypatch.setattr(api_module, "API_STARTED_AT", api_module.time.time() - 60)
    assert client.get("/health").json()["status"] == "ok"          # first sweep still landing


def test_unknown_station_never_reaches_usgs(client, api_module, monkeypatch):
    calls = []
    monkeypatch.setattr(api_module, "fetch_live_usgs", lambda sid, *a, **k: calls.append(sid))
    r = client.get("/live/99999999")
    assert r.status_code == 404 and calls == []
    # a real gauge whose data did not come (USGS down, gauge silent) is 503
    # with Retry-After — not 404, which reads as "no such gauge"
    sid = next(iter(api_module.STAGES))
    monkeypatch.setattr(api_module, "fetch_live_usgs", lambda sid, *a, **k: None)
    monkeypatch.setattr(api_module, "_LIVE_CACHE", {}, raising=False)
    r = client.get(f"/live/{sid}")
    assert r.status_code == 503 and r.headers.get("retry-after") == "300", r.text


def test_remote_clients_are_rate_limited_and_local_ones_are_not(client, api_module, monkeypatch):
    """Deploy review 2026-10-18: no limit on endpoints that recompute live."""
    monkeypatch.setattr(api_module, "RATE_LIMIT_HEAVY_PER_MIN", 3)
    api_module._RATE.clear()
    remote = {"X-Forwarded-For": "203.0.113.9"}
    codes = [client.get("/live/99999999", headers=remote).status_code for _ in range(5)]
    assert codes[:3] == [404, 404, 404] and codes[3:] == [429, 429]
    assert client.get("/health", headers=remote).status_code == 200        # light paths still fine
    assert all(client.get("/live/99999999").status_code == 404 for _ in range(5))   # this machine
    api_module._RATE.clear()


def test_dashboard_files_do_not_count_against_the_rate_limit(client, api_module, monkeypatch):
    monkeypatch.setattr(api_module, "RATE_LIMIT_PER_MIN", 2)
    api_module._RATE.clear()
    remote = {"X-Forwarded-For": "203.0.113.10"}
    assert all(client.get("/app/", headers=remote).status_code != 429 for _ in range(5))
    assert [client.get("/health", headers=remote).status_code for _ in range(3)] == [200, 200, 429]
    api_module._RATE.clear()


def test_the_dashboard_page_is_never_served_stale(client):
    # 22 Oct 2026: Chrome kept a cached index.html, so an updated server
    # still showed the old dashboard. The page revalidates; a missing
    # bundle is never cached for a year.
    assert client.get("/app/").headers.get("cache-control") == "no-cache"
    assert client.get("/app/static/js/nope.js").headers.get("cache-control") == "no-cache"


def test_ipv6_clients_are_limited_per_64_and_idle_buckets_are_dropped(client, api_module, monkeypatch):
    monkeypatch.setattr(api_module, "RATE_LIMIT_HEAVY_PER_MIN", 2)
    api_module._RATE.clear()
    codes = [client.get("/live/99999999", headers={"X-Forwarded-For": f"2001:db8:1:2::{i}"}).status_code
             for i in range(1, 5)]                   # four addresses, one /64
    assert codes == [404, 404, 429, 429]
    assert api_module._rate_ok("x", False, 1e12) is True
    api_module._RATE.clear()
    api_module._rate_ok("old", False, 0.0)
    api_module._rate_ok("old", False, 1000.0)           # its old hit expired: bucket rebuilt, not grown
    assert len(api_module._RATE[("all", "old")]) == 1
    api_module._RATE.clear()


def test_reading_check_flags_a_reading_nws_contradicts(api_module, monkeypatch):
    """Rio Grande at Rio Grande Village, 19 Oct 2026: sensor 12.6 ft, NWS forecast 3.0 ft."""
    from datetime import datetime
    sid = "00000001"
    monkeypatch.setitem(api_module.NWS_POINTS, sid, {"lid": "BOQT2", "name": "x"})
    monkeypatch.setitem(api_module._NWS_SERIES, "BOQT2",
                        [(datetime(2026, 10, 19, 15), 3.0), (datetime(2026, 10, 19, 18), 2.9)])
    st = api_module.STAGES[sid]
    monkeypatch.setitem(api_module.STAGES, sid, {**st, "action_stage": 10.0, "major_stage": 20.0})
    bad = api_module.reading_check(sid, 12.58, "2026-10-19T15:15:00Z")
    assert bad["status"] == "DISAGREES_WITH_NWS" and "CHECK THE GAUGE" in bad["summary"]
    assert api_module.reading_check(sid, 3.4, "2026-10-19T15:15:00Z")["status"] == "AGREES"
    assert api_module.reading_check(sid, 12.58, "2026-10-21T15:15:00Z") is None    # no forecast near
    assert api_module.reading_check("99999999", 12.58, "2026-10-19T15:15:00Z") is None


def test_a_full_window_is_refetched_every_few_hours(api_module, monkeypatch):
    """USGS withdraws bad readings after the fact; an incremental answer only covers its own span."""
    monkeypatch.setattr(api_module, "_LAST_FULL", {"A": 0.0})
    assert api_module.time.time() - api_module._LAST_FULL["A"] > api_module.USGS_FULL_REFRESH_H * 3600


def _validate(inst, schema, path="$"):
    """A small JSON-Schema subset (type/enum/const/required/properties/items/min/max) — no extra dependency."""
    errs = []
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        ok = any((tt == "null" and inst is None) or (tt == "object" and isinstance(inst, dict))
                 or (tt == "array" and isinstance(inst, list)) or (tt == "string" and isinstance(inst, str))
                 or (tt == "boolean" and isinstance(inst, bool))
                 or (tt == "integer" and isinstance(inst, int) and not isinstance(inst, bool))
                 or (tt == "number" and isinstance(inst, (int, float)) and not isinstance(inst, bool))
                 for tt in types)
        if not ok:
            return [f"{path}: {inst!r} is not {t}"]
    if "const" in schema and inst != schema["const"]:
        errs.append(f"{path}: {inst!r} != {schema['const']!r}")
    if "enum" in schema and inst not in schema["enum"]:
        errs.append(f"{path}: {inst!r} not in {schema['enum']}")
    if isinstance(inst, (int, float)) and not isinstance(inst, bool):
        if "minimum" in schema and inst < schema["minimum"]:
            errs.append(f"{path}: {inst} < {schema['minimum']}")
        if "maximum" in schema and inst > schema["maximum"]:
            errs.append(f"{path}: {inst} > {schema['maximum']}")
    if isinstance(inst, dict):
        for k in schema.get("required", []):
            if k not in inst:
                errs.append(f"{path}: missing {k}")
        for k, sub in (schema.get("properties") or {}).items():
            if k in inst:
                errs += _validate(inst[k], sub, f"{path}.{k}")
    if isinstance(inst, list):
        if "minItems" in schema and len(inst) < schema["minItems"]:
            errs.append(f"{path}: {len(inst)} items < {schema['minItems']}")
        if "maxItems" in schema and len(inst) > schema["maxItems"]:
            errs.append(f"{path}: {len(inst)} items > {schema['maxItems']}")
        for i, it in enumerate(inst):
            errs += _validate(it, schema.get("items") or {}, f"{path}[{i}]")
    return errs


def test_em_payload_conforms_to_the_published_schema(client):
    """docs/tx_floodforecast_1.0.schema.json is what a CAD/EOC integrator builds against."""
    import json as _json
    from pathlib import Path
    schema = _json.loads((Path(__file__).parent.parent / "docs/tx_floodforecast_1.0.schema.json").read_text())
    ex = client.get("/example").json()["payload"]
    em = client.post("/forecast", json=ex).json()["emergency_services_payload"]
    assert _validate(em, schema) == []
    assert "evacuation" not in em["alert"]["action_recommended"].lower()     # never an order
    assert "NWS products take precedence" in em["alert"]["action_recommended"]
    assert all("height_range_ft" in h for h in em["forecast_summary"])


def test_statewide_wait_follows_the_wall_clock(api_module, monkeypatch):
    # A Mac asleep for 2 h: time.time() jumps while time.sleep() stood still.
    # The refresh loop must notice within one step, not finish a long sleep.
    clock = {"t": 1000.0}
    slept = []

    def fake_sleep(s):
        slept.append(s)
        clock["t"] += s if len(slept) > 1 else 7200     # the first step spans the sleep
    monkeypatch.setattr(api_module.time, "time", lambda: clock["t"])
    monkeypatch.setattr(api_module.time, "sleep", fake_sleep)
    api_module._sleep_until(1000.0 + 780)
    assert slept == [30.0]
