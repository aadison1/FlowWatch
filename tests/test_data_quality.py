"""
Gauge data-quality / outage detection.

These tests exist because of Hurricane Harvey. The Buffalo Bayou gauge stopped
reporting for 13 hours immediately before the peak, and the API had no concept
of a stale reading — it would have kept forecasting from the last pre-failure
value at full confidence while the river rose 40 feet. See
docs/historical_event_validation.md.

The behaviour being pinned down here is: a forecast built on a dead gauge must
announce that, must not claim normal confidence, and must say so inside the
emergency-services payload (the only object a CAD/EOC system actually ingests).
"""

from datetime import timedelta

import pytest


@pytest.fixture
def now(api_module):
    return api_module._utcnow()


def ts_ago(now, hours):
    return (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ─── Status classification ────────────────────────────────────────────────────

@pytest.mark.parametrize("age_h,expected", [
    (0.1,  "OK"),
    (1.0,  "OK"),        # within normal 15-60min reporting jitter
    (2.0,  "DEGRADED"),
    (4.0,  "STALE"),
    (13.0, "OUTAGE"),    # the Harvey gap
])
def test_status_by_reading_age(api_module, now, age_h, expected):
    q = api_module.assess_data_quality(ts_ago(now, age_h), rate_1h=0.0, now=now)
    assert q["status"] == expected


def test_harvey_signature_gauge_dark_while_rising(api_module, now):
    """A gauge that goes quiet WHILE RISING is the specific dangerous case."""
    q = api_module.assess_data_quality(ts_ago(now, 13), rate_1h=2.5, now=now)

    assert q["status"] == "OUTAGE"
    assert q["gauge_dark_while_rising"] is True
    assert "GAUGE OUTAGE DURING RISING WATER" in q["summary"]


def test_outage_without_rising_water_is_not_flagged_as_dark_while_rising(api_module, now):
    """Still an outage, but not the same emergency — don't cry wolf."""
    q = api_module.assess_data_quality(ts_ago(now, 13), rate_1h=0.0, now=now)

    assert q["status"] == "OUTAGE"
    assert q["gauge_dark_while_rising"] is False


def test_midwindow_gap_degrades_a_currently_reporting_gauge(api_module, now):
    """
    A gauge reporting normally right now can still have a hole in the 48h
    history the features are built from.
    """
    q = api_module.assess_data_quality(
        ts_ago(now, 0.1), rate_1h=0.0, largest_gap_minutes=300, now=now)

    assert q["status"] == "DEGRADED"
    assert any("gap" in r for r in q["reasons"])


def test_missing_timestamp_is_unknown_not_ok(api_module, now):
    """Absence of evidence must not read as evidence of freshness."""
    q = api_module.assess_data_quality(None, rate_1h=0.0, now=now)

    assert q["status"] == "UNKNOWN"
    assert q["confidence_ceiling_pct"] is None


def test_future_timestamp_does_not_produce_negative_age(api_module, now):
    """Clock skew / a gauge reporting slightly ahead is not a data problem."""
    future = (now + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = api_module.assess_data_quality(future, rate_1h=0.0, now=now)

    assert q["reading_age_minutes"] >= 0
    assert q["status"] == "OK"


# ─── The -999 sentinel bug ────────────────────────────────────────────────────

def test_timestamp_comes_from_last_VALID_reading_not_last_row(api_module):
    """
    A failing sensor commonly emits -999 sentinels. Those are filtered out of
    the height series, but the reading timestamp used to be taken from the raw
    last row — so a gauge that had been emitting garbage for hours reported
    itself as freshly updated, which is exactly backwards.
    """
    ts = {
        "sourceInfo": {"geoLocation": {"geogLocation": {"latitude": 30.0,
                                                        "longitude": -97.0}}},
        "values": [{"value": [
            {"value": "5.0",    "dateTime": "2026-08-11T00:00:00.000+00:00"},
            {"value": "5.5",    "dateTime": "2026-08-11T01:00:00.000+00:00"},
            {"value": "-999.0", "dateTime": "2026-08-11T02:00:00.000+00:00"},
            {"value": "-999.0", "dateTime": "2026-08-11T12:00:00.000+00:00"},
        ]}],
    }
    parsed = api_module._parse_usgs_timeseries(ts)

    assert parsed is not None
    # 01:00 (last good reading), NOT 12:00 (last -999 row).
    assert parsed["timestamp"] == "2026-08-11T01:00:00Z"
    assert parsed["current_height_ft"] == 5.5
    assert parsed["n_readings"] == 2


def test_parse_reports_largest_gap_between_good_readings(api_module):
    ts = {
        "sourceInfo": {"geoLocation": {"geogLocation": {"latitude": 30.0,
                                                        "longitude": -97.0}}},
        "values": [{"value": [
            {"value": "5.0", "dateTime": "2026-08-11T00:00:00.000+00:00"},
            {"value": "5.5", "dateTime": "2026-08-11T01:00:00.000+00:00"},
            {"value": "6.0", "dateTime": "2026-08-11T14:00:00.000+00:00"},
        ]}],
    }
    parsed = api_module._parse_usgs_timeseries(ts)

    assert parsed["largest_gap_minutes"] == pytest.approx(13 * 60)
    assert parsed["history_hours"] == pytest.approx(14.0)


# ─── Effect on the forecast itself ────────────────────────────────────────────

def _reading(api_module, **kw):
    base = dict(station_id="08057000", current_height_ft=18.5, rate_1h=2.5,
                rate_6h=8.0, rate_24h=12.0, max_height_24h=19.0,
                latitude=32.8, longitude=-96.8)
    base.update(kw)
    return api_module.GaugeReading(**base)


def test_degraded_data_caps_forecast_confidence(api_module):
    """A forecast off a dead gauge must not report normal confidence."""
    reading = _reading(api_module)

    baseline = api_module.run_forecast(reading, include_shap=False)
    capped = api_module.run_forecast(
        reading, include_shap=False,
        data_quality={"status": "OUTAGE", "confidence_ceiling_pct": 5.0,
                      "gauge_dark_while_rising": True, "summary": "x"},
    )

    base_conf = [h.confidence_pct for h in baseline.hourly_forecast]
    cap_conf = [h.confidence_pct for h in capped.hourly_forecast]

    assert all(c <= b for c, b in zip(cap_conf, base_conf))
    # Floor holds: the forecast is still the best available estimate.
    assert all(c >= 10.0 for c in cap_conf)


def test_caller_supplied_reading_is_not_penalised(api_module):
    """
    POST /forecast exists to forecast from an arbitrary supplied reading,
    including a deliberately historical one. Penalising an old timestamp there
    would be wrong, so those readings are explicitly not assessed.
    """
    fc = api_module.run_forecast(
        _reading(api_module, timestamp="2015-05-24T06:00:00Z"), include_shap=False)

    assert fc.data_quality["status"] == "NOT_ASSESSED"
    assert fc.data_quality["confidence_ceiling_pct"] is None


def test_em_payload_carries_data_quality(api_module):
    """
    A CAD/EOC system ingests emergency_services_payload and nothing else — an
    outage warning outside it would never reach the dispatcher.
    """
    fc = api_module.run_forecast(
        _reading(api_module), include_shap=False,
        data_quality={"status": "OUTAGE", "confidence_ceiling_pct": 30.0,
                      "gauge_dark_while_rising": True,
                      "reading_age_minutes": 780.0,
                      "last_reading_utc": "2017-08-27T17:00:00Z",
                      "summary": "GAUGE OUTAGE DURING RISING WATER"},
    )
    dq = fc.emergency_services_payload["data_quality"]

    assert dq["status"] == "OUTAGE"
    assert dq["gauge_dark_while_rising"] is True
    assert dq["forecast_trustworthy"] is False


def test_healthy_gauge_reports_trustworthy(api_module, now):
    fc = api_module.run_forecast(
        _reading(api_module), include_shap=False,
        data_quality=api_module.assess_data_quality(
            ts_ago(now, 0.1), rate_1h=2.5, now=now),
    )

    assert fc.data_quality["status"] == "OK"
    assert fc.emergency_services_payload["data_quality"]["forecast_trustworthy"] is True


def test_forecast_hours_count_from_the_reading_not_from_now(api_module):
    """
    T+h is h hours after the newest reading — what the model forecasts. Live,
    USGS readings arrive ~70 min after they are taken (scripts/73), so valid
    times stamped from the clock described the wrong hour.
    """
    from datetime import timedelta
    taken = (api_module._utcnow() - timedelta(minutes=80)).replace(second=0, microsecond=0)
    r = api_module.GaugeReading(station_id="00000001", current_height_ft=4.0, rate_1h=0.0,
                                rate_3h=0.0, rate_6h=0.0, rate_24h=0.0, max_height_24h=4.0,
                                latitude=32.5, longitude=-96.5,
                                timestamp=taken.strftime("%Y-%m-%dT%H:%M:%SZ"))
    fc = api_module.run_forecast(r, include_shap=False)
    t1 = next(h for h in fc.hourly_forecast if h.horizon_hours == 1)
    assert t1.valid_time == (taken + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_reading_stamped_in_the_future_cannot_freeze_the_gauge(api_module):
    """Review 2026-10-18: a future-stamped reading became 'current' at age 0, status OK."""
    now = api_module._utcnow()
    pts = [{"value": str(5.0 + 0.5 * k), "dateTime": (now - api_module.timedelta(minutes=15 * (12 - k)))
            .strftime("%Y-%m-%dT%H:%M:%S.000+00:00")} for k in range(12)]
    pts.append({"value": "5.0", "dateTime": (now + api_module.timedelta(hours=1))
                .strftime("%Y-%m-%dT%H:%M:%S.000+00:00")})
    ts = {"values": [{"value": pts}], "sourceInfo": {"siteCode": [{"value": "00000001"}],
          "geoLocation": {"geogLocation": {"latitude": 30.0, "longitude": -97.0}}}}
    live = api_module._parse_usgs_timeseries(ts)
    assert live["current_height_ft"] == 10.5
    assert api_module._newest_reading(ts) < now + api_module.timedelta(minutes=1)
    merged = api_module._merge_timeseries(None, ts, now)
    assert len(merged["values"][0]["value"]) == 12


def test_dst_fall_back_night_parses_in_order(api_module, monkeypatch):
    """1 Nov 2026: 01:00-02:00 Central happens twice. USGS stamps local time with
    the offset (-05:00 then -06:00); the series must stay in true time order,
    with no reading lost or merged, and the latest reading must be the latest."""
    from datetime import datetime, timedelta, timezone
    monkeypatch.setattr(api_module, "_utcnow", lambda: datetime(2026, 11, 1, 9, 0))
    pts = []
    t = datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc)          # 22:00 CDT on 31 Oct
    k = 0
    while t <= datetime(2026, 11, 1, 8, 45, tzinfo=timezone.utc):
        off = timedelta(hours=-5) if t < datetime(2026, 11, 1, 7, 0, tzinfo=timezone.utc) else timedelta(hours=-6)
        local = t.astimezone(timezone(off))
        pts.append({"value": f"{5.0 + 0.01 * k:.2f}", "dateTime": local.isoformat(timespec="milliseconds")})
        t += timedelta(minutes=15); k += 1
    ts = {"values": [{"value": pts}], "sourceInfo": {"siteCode": [{"value": "00000001"}],
          "geoLocation": {"geogLocation": {"latitude": 30.0, "longitude": -97.0}}}}
    live = api_module._parse_usgs_timeseries(ts)
    assert live["current_height_ft"] == float(pts[-1]["value"])      # the true latest reading
    assert live["timestamp"].startswith("2026-11-01T08:45")
    hours = live["heights_1h"]
    assert hours == sorted(hours)                                    # rising series stays monotone
    assert live.get("n_readings", len(pts)) == len(pts)
