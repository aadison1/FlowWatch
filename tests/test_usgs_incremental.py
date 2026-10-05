"""
Incremental USGS fetching (scripts/14 fetch_live_usgs_batch).

Each statewide sweep used to re-download 48 h of readings for every gauge,
and on 2026-10-05 USGS answered most of one sweep with 503s: 390 of 800
gauges went dark. Pinned: a cached site asks only for recent hours and
merges them; a site USGS fails to answer is still forecast from its last
series, aged honestly; a single /live request never falls back to cache.
"""

from datetime import datetime, timedelta

import pytest

NOW = datetime(2026, 10, 5, 12, 0)


def _ts(site, start, n, value=5.0):
    # a reading's value is a function of its time, as a real gauge's is, so
    # two overlapping responses agree wherever they overlap
    def at(t):
        return round(value + (t - (NOW - timedelta(hours=72))).total_seconds() / 360000, 4)
    vals = [{"value": str(at(start + timedelta(minutes=15 * i))),
             "dateTime": (start + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%S.000+00:00")}
            for i in range(n)]
    return {"sourceInfo": {"siteCode": [{"value": site}],
                           "geoLocation": {"geogLocation": {"latitude": 30.0, "longitude": -97.0}}},
            "values": [{"value": vals}]}


class FakeUSGS:
    def __init__(self):
        self.calls, self.fail = [], False

    def get(self, url, params=None, **kw):
        self.calls.append(dict(params))
        if self.fail:
            raise ConnectionError("503")
        sites = params["sites"].split(",")
        hours = int(params["period"][2:-1])
        start = NOW - timedelta(hours=hours) + timedelta(minutes=15)
        series = [_ts(s, start, hours * 4) for s in sites if s != "SILENT"]

        class R:
            def raise_for_status(self): pass
            def json(self): return {"value": {"timeSeries": series}}
        return R()


@pytest.fixture
def usgs(api_module, monkeypatch):
    import requests
    fake = FakeUSGS()
    monkeypatch.setattr(requests, "get", fake.get)
    monkeypatch.setattr(api_module, "_utcnow", lambda: NOW)
    monkeypatch.setattr(api_module.time, "sleep", lambda s: None)
    api_module._RAW_IV.clear()
    yield fake
    api_module._RAW_IV.clear()


def test_first_fetch_is_full_then_incremental(api_module, usgs):
    first = api_module.fetch_live_usgs_batch(["A", "B"])
    assert usgs.calls[-1]["period"] == "PT48H"
    assert len(first["A"]["heights_1h"]) == 48
    second = api_module.fetch_live_usgs_batch(["A", "B"])
    assert usgs.calls[-1]["period"] == api_module.USGS_INCREMENTAL_PERIOD
    # the merged series still spans the full window, not just the last 4 h
    assert second["A"]["history_hours"] >= 47
    assert second["A"]["current_height_ft"] == first["A"]["current_height_ft"]


def test_failed_sweep_serves_last_series_with_its_true_age(api_module, usgs):
    api_module.fetch_live_usgs_batch(["A"])
    usgs.fail = True
    out = api_module.fetch_live_usgs_batch(["A"])
    assert "A" in out, "a USGS outage must not erase a gauge that has history"
    # the reading timestamp is the last one actually received, so data quality
    # ages it rather than presenting it as fresh
    assert out["A"]["timestamp"] <= NOW.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_single_live_request_never_falls_back_to_cache(api_module, usgs):
    api_module.fetch_live_usgs_batch(["A"])
    usgs.fail = True
    assert api_module.fetch_live_usgs("A") is None


def test_quiet_site_omitted_by_an_incremental_answer_keeps_its_series(api_module, usgs):
    api_module._RAW_IV["SILENT"] = _ts("SILENT", NOW - timedelta(hours=40), 150)
    api_module._RAW_IV["SILENT"]["values"][0]["value"][-1]["dateTime"] = \
        (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.000+00:00")
    out = api_module.fetch_live_usgs_batch(["SILENT", "A"])
    assert "SILENT" in out


def test_merge_trims_to_the_window_and_prefers_revised_values(api_module):
    old = _ts("A", NOW - timedelta(hours=60), 60 * 4, value=1.0)
    new = _ts("A", NOW - timedelta(hours=2), 8, value=9.0)   # revised upward
    merged = api_module._merge_timeseries(old, new, NOW)
    pts = merged["values"][0]["value"]
    times = [api_module._parse_usgs_dt(v["dateTime"]) for v in pts]
    assert min(times) >= NOW - timedelta(hours=48)
    assert times == sorted(times)
    assert float(pts[-1]["value"]) >= 9.0       # revised/new values win


def test_raw_cache_survives_a_restart(api_module, usgs, tmp_path, monkeypatch):
    monkeypatch.setattr(api_module, "DATA_DIR", tmp_path)
    api_module.fetch_live_usgs_batch(["A"])
    api_module.save_raw_iv()
    api_module._RAW_IV.clear()                       # "restart"
    assert api_module.load_raw_iv() == 1
    api_module.fetch_live_usgs_batch(["A"])
    assert usgs.calls[-1]["period"] == api_module.USGS_INCREMENTAL_PERIOD


def test_unreadable_raw_cache_means_a_cold_start_not_a_crash(api_module, tmp_path, monkeypatch):
    monkeypatch.setattr(api_module, "DATA_DIR", tmp_path)
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "usgs_raw_iv.json").write_text("{ broken")
    assert api_module.load_raw_iv() == 0


def test_ten_digit_upstream_sites_get_their_leading_zero_back(api_module):
    assert api_module._usgs_site("8057000") == "08057000"
    assert api_module._usgs_site("810464660") == "0810464660"      # was "810464660"
    assert api_module._usgs_site("0810464660") == "0810464660"
