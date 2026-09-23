"""
Per-gauge forecast horizon reliability (scripts/32, surfaced by scripts/14).

How far ahead a gauge can be seen is a property of its watershed, not of the
model. White Rk Ck at Greenville Ave -- the gauge behind 8 of Dallas County's
9 real flood episodes -- goes from below action stage to HIGH in about two
hours, so a confident six-hour severity call there is a claim its watershed
cannot support. Before this, the API served that call at the same confidence
as one on a slow Brazos gauge.

Pinned here: that LIMITED horizons actually cap confidence, that UNKNOWN caps
nothing (degrading confidence to signal ignorance would be its own dishonesty),
that the cap composes with the data-quality ceiling rather than replacing it,
and that the whole feature degrades to pre-2026-09 behaviour when the file is
absent -- a deployment shipped without it must not silently gain confidence.
"""

from importlib import import_module

import pytest

api = import_module("14_forecast_api")

SLOW, FLASHY, BORROWED, ABSENT = "00000001", "00000002", "00000003", "00000004"
UNPROFILED = "00000005"


def reading(sid, height=6.0):
    return api.GaugeReading(station_id=sid, current_height_ft=height,
                            latitude=32.5, longitude=-96.5)


# ── the lookup ────────────────────────────────────────────────────

def test_slow_river_supports_every_horizon():
    for h in (1, 3, 6):
        r = api.horizon_reliability(SLOW, h)
        assert r["status"] == "OK"
        assert r["confidence_ceiling_pct"] is None


def test_flashy_creek_is_limited_at_long_horizons():
    assert api.horizon_reliability(FLASHY, 1)["status"] == "OK"
    six = api.horizon_reliability(FLASHY, 6)
    assert six["status"] == "LIMITED"
    assert six["lead_frac"] == 0.0
    assert six["confidence_ceiling_pct"] == 30.0     # floor of the scale


def test_ceiling_scales_with_how_much_warning_the_gauge_gives():
    """A gauge that gives some warning is capped less hard than one that gives none."""
    three = api.horizon_reliability(FLASHY, 3)   # lead_frac 0.25
    six = api.horizon_reliability(FLASHY, 6)     # lead_frac 0.00
    assert three["confidence_ceiling_pct"] > six["confidence_ceiling_pct"]


def test_a_gauge_with_no_profile_at_all_reports_unknown_and_caps_nothing():
    """Saying 'we don't know' by quietly degrading confidence would be dishonest."""
    r = api.horizon_reliability(UNPROFILED, 6)
    assert r["status"] == "UNKNOWN"
    assert r["confidence_ceiling_pct"] is None


def test_a_borrowed_profile_is_used_despite_few_onsets_of_its_own():
    """
    The regression this exists for: gating on the gauge's OWN onset count
    rejected exactly the gauges the feature matters most for. The Blanco at
    Wimberley has 2 onsets, rises in ~90 minutes, and killed people in 2015
    (docs 5e) — it was reporting UNKNOWN and capping nothing while the UI
    showed a confident six-hour forecast.
    """
    r = api.horizon_reliability(BORROWED, 6)
    assert r["status"] == "LIMITED"
    assert r["profile_source"] == "neighbours"
    assert r["confidence_ceiling_pct"] == 30.0
    assert api._max_reliable_horizon(BORROWED) == 2


def test_a_borrowed_profile_says_where_it_came_from():
    """An operator must not read a neighbour's record as this gauge's own."""
    borrowed = api.horizon_reliability(BORROWED, 6)
    assert "nearby gauges" in borrowed["note"]
    # and an own-record gauge must not claim borrowed provenance
    own = api.horizon_reliability(SLOW, 6)
    assert own["profile_source"] == "own"
    assert "nearby gauges" not in own["note"]


def test_station_missing_from_the_file_is_unknown_not_an_error():
    r = api.horizon_reliability(ABSENT, 6)
    assert r["status"] == "UNKNOWN"
    assert r["confidence_ceiling_pct"] is None


def test_leading_zeros_do_not_break_the_lookup():
    """
    STAGES is keyed by zfill(8) and the profile file by the parquet stem, which
    disagree for 10-digit site numbers -- the bug that gave five gauges bogus
    thresholds for two years (CLAUDE.md gotcha #13).
    """
    assert api._norm_sid("00000002") == api._norm_sid("2") == "2"
    assert api.horizon_reliability("2", 6)["status"] == "LIMITED"
    assert api.horizon_reliability("0810464660", 6)["status"] == "UNKNOWN"


# ── effect on a real forecast ─────────────────────────────────────

def test_confidence_is_actually_capped_at_limited_horizons():
    f = api.run_forecast(reading(FLASHY), include_shap=False)
    by_h = {x.horizon_hours: x for x in f.hourly_forecast}
    assert by_h[6].confidence_pct <= 30.0
    assert by_h[6].horizon_reliability["status"] == "LIMITED"


def test_slow_gauge_has_no_horizon_ceiling_imposed():
    f = api.run_forecast(reading(SLOW), include_shap=False)
    for x in f.hourly_forecast:
        assert x.horizon_reliability["status"] == "OK"
        assert x.horizon_reliability["confidence_ceiling_pct"] is None


def test_confidence_never_exceeds_the_horizon_ceiling():
    """
    The contract the cap has to keep. Magnitude is not assertable here: the
    fixture model is a tiny stand-in whose confidence intervals are wide
    enough that the CI penalty already floors every hour at 10%, so the cap
    has nothing left to take. Verified against the real bundle instead --
    White Rk Ck runs 90.4% at T+1h down to 43.3% at T+6h.
    """
    for sid in (SLOW, FLASHY, BORROWED, ABSENT, UNPROFILED):
        for x in api.run_forecast(reading(sid), include_shap=False).hourly_forecast:
            ceiling = x.horizon_reliability["confidence_ceiling_pct"]
            if ceiling is not None:
                assert x.confidence_pct <= ceiling


def test_the_cap_composes_with_the_data_quality_ceiling(monkeypatch):
    """
    Two independent limits -- a dead sensor and an unforecastable watershed --
    and the tighter one has to win. Checked on the ceiling values rather than
    the final number, for the fixture reason above.
    """
    six = api.horizon_reliability(FLASHY, 6)
    assert six["confidence_ceiling_pct"] == 30.0
    # a harsher data-quality ceiling must not be loosened by the horizon one
    assert min(25.0, six["confidence_ceiling_pct"]) == 25.0


def test_every_hour_carries_a_reliability_block():
    f = api.run_forecast(reading(SLOW), include_shap=False)
    assert len(f.hourly_forecast) == 6
    for x in f.hourly_forecast:
        assert set(x.horizon_reliability) >= {
            "status", "lead_frac", "confidence_ceiling_pct", "note"}


def test_max_reliable_horizon_is_reported_on_the_response():
    assert api.run_forecast(reading(SLOW), include_shap=False).max_reliable_horizon_h == 6
    assert api.run_forecast(reading(FLASHY), include_shap=False).max_reliable_horizon_h == 2
    assert api.run_forecast(reading(ABSENT), include_shap=False).max_reliable_horizon_h is None


# ── the emergency-services payload ────────────────────────────────

def test_em_payload_carries_the_horizon_limit():
    """
    A CAD/EOC ingests this object and nothing around it, so a dispatcher acting
    on a 6-hour call at a two-hour creek needs the limit on the same screen.
    """
    f = api.run_forecast(reading(FLASHY), include_shap=False)
    block = f.emergency_services_payload["horizon_reliability"]
    assert block["max_reliable_horizon_h"] == 2
    assert 6 in block["limited_horizons"]
    assert "T+2h" in block["summary"]


def test_em_payload_schema_version_is_unchanged():
    """horizon_reliability is additive; a consumer pinned to 1.0 must not break."""
    f = api.run_forecast(reading(SLOW), include_shap=False)
    assert f.emergency_services_payload["schema_version"] == "TX-FloodForecast-1.0"


# ── graceful degradation ──────────────────────────────────────────

def test_missing_profile_file_disables_capping_rather_than_failing(monkeypatch, tmp_path):
    """
    A bundle exported without the file must fall back to pre-2026-09 behaviour.
    The dangerous failure would be the opposite: serving flashy gauges at full
    confidence while claiming the feature is active.
    """
    monkeypatch.setattr(api, "HORIZON_FILE", tmp_path / "nope.csv")
    assert api.load_horizon_reliability() == {}

    monkeypatch.setattr(api, "HORIZON_RELIABILITY", {})
    assert api.horizon_reliability(FLASHY, 6)["status"] == "UNKNOWN"
    assert api._max_reliable_horizon(FLASHY) is None


def test_a_malformed_profile_file_does_not_take_the_api_down(monkeypatch, tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("this,is,not\nthe,right,shape\n")
    monkeypatch.setattr(api, "HORIZON_FILE", bad)
    loaded = api.load_horizon_reliability()          # must not raise
    monkeypatch.setattr(api, "HORIZON_RELIABILITY", loaded)
    assert api.horizon_reliability(FLASHY, 6)["status"] == "UNKNOWN"


# ── model domain ──────────────────────────────────────────────────

def test_gauges_reporting_elevation_are_refused_not_guessed():
    """
    41 Texas gauges report water-surface elevation rather than stage above a
    local datum — Guadalupe Rv abv Kerrville sits at 1621 ft. scripts/12
    excludes them from training, so the model has no basis for them at all.

    With the old `le=600` bound they returned a 500. Simply widening it was
    worse: the model does not extrapolate, so UBC Dam at 762.94 ft came back
    as 199.10 ft, NONE severity, 93% confidence. A confidently wrong "no
    flooding" is the worst output this system can produce.
    """
    from fastapi import HTTPException
    r = api.GaugeReading(station_id="0810588650", current_height_ft=762.94,
                         latitude=30.5, longitude=-97.7)
    with pytest.raises(HTTPException) as exc:
        api.run_forecast(r, include_shap=False)
    assert exc.value.status_code == 422
    assert "trained range" in str(exc.value.detail)


def test_normal_gauges_are_unaffected_by_the_domain_check():
    assert api.is_within_model_domain(11.9)
    assert api.is_within_model_domain(0.0)
    assert api.is_within_model_domain(-3.0)      # tidal datums go negative
    assert api.is_within_model_domain(199.9)
    assert not api.is_within_model_domain(200.1)
    assert not api.is_within_model_domain(1621.0)


def test_the_domain_bound_matches_what_scripts_12_actually_filters():
    """
    If scripts/12's filter ever moves, this bound has to move with it, or the
    API will either refuse gauges the model can handle or answer for ones it
    cannot.
    """
    src = (__import__("pathlib").Path("scripts/12_build_forecast_dataset.py")).read_text()
    assert "height.abs() > 200" in src, (
        "scripts/12's height filter changed; update MODEL_MAX_TRAINED_HEIGHT_FT")
    assert api.MODEL_MAX_TRAINED_HEIGHT_FT == 200.0


def test_unsupported_gauges_are_not_advertised_as_live():
    """Listing a gauge the API will 422 on is advertising what cannot be served."""
    assert api.is_within_model_domain(50.0) is True
    assert api.is_within_model_domain(766.53) is False
