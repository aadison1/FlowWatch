"""
Elevation-datum gauges (scripts/65): forecast by re-referencing the model's
inputs, while the reading, stages and outputs stay in the gauge's own datum.

44 Texas gauges report water-surface elevation (Hurricane Bayou ~256 ft,
Cowhouse Ck ~835 ft). The model never saw a reading above 200 ft, so the
API refused them — 7 with official NWS stages, never paged for. What is
pinned here: the model is shown exactly what scripts/65's training-
equivalent rows hold (the gauge less its offset), ordinary gauges are
untouched, and nothing an emergency manager reads changes datum.
"""

import pytest

DATUM_SID = "00000009"          # an elevation-datum gauge, D = 254 ft
PLAIN_SID = "00000008"          # the same gauge already in stage form
D = 254.0
STAGES_ELEV = {"action_stage": 265.0, "minor_stage": 271.0, "moderate_stage": 277.0, "major_stage": 284.0}
STAGES_SHIFTED = {k: v - D for k, v in STAGES_ELEV.items()}
STATIC_SHIFTED = {"hist_p10": 1.5, "hist_p25": 1.8, "hist_p50": 2.2, "hist_p75": 2.9, "hist_p90": 4.0,
                  "hist_mean": 2.6, "hist_std": 1.75, "drainage_area_sq_mi": 120.0,
                  "log_drain_area": 4.8, "elevation_ft": 300.0}
HEIGHT_STATICS = ("hist_p10", "hist_p25", "hist_p50", "hist_p75", "hist_p90", "hist_mean")


@pytest.fixture
def datum_gauge(api_module, monkeypatch):
    meta = {"station_name": "Test Bayou (elevation)", "latitude": 31.3, "longitude": -95.4,
            "source": "nws", "county_code": "48225", "county_name": "Houston County"}
    monkeypatch.setitem(api_module.STAGES, DATUM_SID, {**meta, **STAGES_ELEV})
    monkeypatch.setitem(api_module.STAGES, PLAIN_SID, {**meta, **STAGES_SHIFTED})
    monkeypatch.setitem(api_module.DATUM_OFFSETS, api_module._norm_sid(DATUM_SID), D)
    # what scripts/50 writes: the datum gauge's constants in its own datum
    monkeypatch.setitem(api_module.STATIC_FEATURES, api_module._norm_sid(DATUM_SID),
                        {k: (v + D if k in HEIGHT_STATICS else v) for k, v in STATIC_SHIFTED.items()})
    monkeypatch.setitem(api_module.STATIC_FEATURES, api_module._norm_sid(PLAIN_SID), dict(STATIC_SHIFTED))
    return api_module


def _series(base):
    return [base + 0.05 * i for i in range(48)]          # a slow 2.35 ft rise


def test_model_sees_exactly_the_rereferenced_gauge(datum_gauge):
    api = datum_gauge
    ts = "2026-10-12T12:00:00Z"
    elev = api.build_features_from_live_series(_series(256.0), DATUM_SID, 31.3, -95.4, ts)
    stage = api.build_features_from_live_series(_series(256.0 - D), PLAIN_SID, 31.3, -95.4, ts)
    model_in = api.to_model_datum(elev, DATUM_SID)
    for c in api.BUNDLE["feature_cols"]:
        if c.startswith("precip") or c in ("has_precip_data", "max_hourly_precip_6h", "max_hourly_precip_24h"):
            continue
        assert model_in.get(c) == pytest.approx(stage.get(c), abs=1e-9), c


def test_ordinary_gauges_are_untouched(api_module):
    f = {"current_height": 12.0, "height_lag_1h": 11.9, "action_stage": 15.0, "up1_height": 12.0}
    assert api_module.to_model_datum(f, "00000001") is f


def test_missing_stage_and_real_upstream_are_not_shifted(datum_gauge):
    api = datum_gauge
    f = {"current_height": 256.0, "action_stage": 265.0, "major_stage": 0.0,
         "up1_height": 256.0, "up1_max_6h": 256.0, "up1_max_24h": 256.5,   # own-height fallback
         "up2_height": 31.4, "up2_max_6h": 31.9, "up2_max_24h": 33.0,       # a real upstream gauge
         "rate_3h": 0.15, "depth_above_action": -9.0}
    m = api.to_model_datum(f, DATUM_SID)
    assert m["current_height"] == 2.0 and m["action_stage"] == 11.0
    assert m["major_stage"] == 0.0                     # NWS set none: 0.0 as trained
    assert (m["up1_height"], m["up1_max_24h"]) == (2.0, 2.5)
    assert (m["up2_height"], m["up2_max_6h"]) == (31.4, 31.9)
    assert m["rate_3h"] == 0.15 and m["depth_above_action"] == -9.0


def test_domain_is_judged_after_rereferencing(datum_gauge):
    api = datum_gauge
    assert api.in_model_domain(DATUM_SID, 256.0)
    assert not api.in_model_domain("00000001", 256.0)   # an ordinary gauge at 256 ft is still refused
    assert not api.in_model_domain(DATUM_SID, 256.0 + 250)


@pytest.mark.parametrize("target", ["absolute", "delta"])
def test_forecast_is_served_in_the_gauges_own_datum(datum_gauge, monkeypatch, target):
    api = datum_gauge
    monkeypatch.setitem(api.BUNDLE, "height_target", target)
    reading = api.GaugeReading(station_id=DATUM_SID, current_height_ft=256.0, rate_1h=0.05,
                               rate_3h=0.15, rate_6h=0.3, rate_24h=1.0, max_height_24h=256.0,
                               latitude=31.3, longitude=-95.4)
    fc = api.run_forecast(reading, include_shap=False)
    for hf in fc.hourly_forecast:
        assert 230.0 < hf.predicted_height_ft < 300.0, (target, hf.predicted_height_ft)
        lo, hi = hf.confidence_interval_ft["low"], hf.confidence_interval_ft["high"]
        assert lo <= hf.predicted_height_ft <= hi


def test_stations_listing_judges_datum_by_the_stages_nws_set(datum_gauge):
    api = datum_gauge
    assert api._stages_in_domain(DATUM_SID, STAGES_ELEV)                       # re-referenced
    assert not api._stages_in_domain("00000001", STAGES_ELEV)                  # true elevation gauge, no offset
    assert api._stages_in_domain("00000001", {"action_stage": None, "moderate_stage": 15.0})
    assert api._stages_in_domain("00000001", {"action_stage": float("nan")})   # nothing set: servable


def test_estimated_ladders_narrower_than_any_nws_one_are_unrated(api_module):
    f = api_module.threshold_confidence_for
    assert f("x", {"source": "nws", "action_stage": 10.0, "major_stage": 10.5}) == "official"
    assert f("x", {"source": "calibrated", "action_stage": 17.05, "major_stage": 17.31}) == "unrated"
    assert f("x", {"source": "calibrated", "action_stage": 5.0, "major_stage": 12.0}) == "estimated"
    assert f("x", {"source": "calibrated", "action_stage": None, "major_stage": 12.0}) == "estimated"


def test_an_unrated_gauge_is_never_called_a_flood(api_module, monkeypatch):
    """Resaca del Rancho Viejo read WARNING (and sent it in the EM payload) on a 0.07 ft wiggle."""
    sid = "00000007"
    monkeypatch.setitem(api_module.STAGES, sid, {
        "station_name": "Test Resaca", "latitude": 26.0, "longitude": -97.4, "source": "calibrated",
        "county_code": "48061", "county_name": "Cameron County",
        "action_stage": 17.05, "minor_stage": 17.17, "moderate_stage": 17.22, "major_stage": 17.31})
    r = api_module.GaugeReading(station_id=sid, current_height_ft=17.2, rate_1h=0.0, rate_3h=0.0,
                                rate_6h=0.0, rate_24h=0.0, max_height_24h=17.2,
                                latitude=26.0, longitude=-97.4)
    fc = api_module.run_forecast(r, include_shap=False)
    assert fc.threshold_confidence == "unrated"
    assert fc.alert_level == "NOT_RATED"
    assert fc.emergency_services_payload["alert"]["level"] == "NOT_RATED"
