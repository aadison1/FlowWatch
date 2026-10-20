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
    api_module._LAST_FULL.clear()
    _reset_sources(api_module)
    yield fake
    api_module._RAW_IV.clear()
    _reset_sources(api_module)


def _reset_sources(api_module):
    for st in api_module._SOURCE_STATE.values():
        st.update(fails=0, down_until=0.0, ok=0, failed=0)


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


# ── Two sources: legacy WaterServices (retiring Q1 2027) and the new API ────

def _wd_feature(site, tsid, t, value):
    return {"properties": {"monitoring_location_id": f"USGS-{site}", "time_series_id": tsid,
                           "time": t.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                           "value": None if value is None else str(value)}}


def test_a_chunk_legacy_fails_is_answered_by_the_new_api(api_module, usgs, monkeypatch):
    usgs.fail = True
    t0 = NOW - timedelta(hours=2)

    def items(collection, params):
        if collection == "continuous":
            return [_wd_feature("A", "ts-a", t0 + timedelta(minutes=15 * i), 5.0 + i / 100) for i in range(9)]
        return []
    monkeypatch.setattr(api_module, "_waterdata_items", items)
    monkeypatch.setattr(api_module, "USGS_SERIES_MAP", {"A": ("ts-a", 32.8, -96.8)})
    out = api_module.fetch_live_usgs_batch(["A"])
    assert out["A"]["current_height_ft"] == 5.08
    assert out["A"]["latitude"] == 32.8 and out["A"]["longitude"] == -96.8
    st = api_module.usgs_source_status()["sources"]
    assert st["nwis"]["requests_failed"] >= 1 and st["waterdata"]["requests_ok"] >= 1


def test_repeated_legacy_failures_make_the_new_api_preferred(api_module, usgs):
    for _ in range(api_module.USGS_SOURCE_TRIP):
        api_module._source_result("nwis", False)
    assert api_module._source_order()[0] == "waterdata"
    api_module._source_result("nwis", True)
    assert api_module._source_order()[0] == api_module.USGS_SOURCE


def test_new_api_reads_only_the_series_legacy_served(api_module, monkeypatch):
    """At ~20 Texas gauges legacy serves a sensor the new API calls Secondary;
    the other sensor read 14 ft different at one. Never mix or swap them."""
    t0 = NOW - timedelta(hours=1)
    feats = ([_wd_feature("A", "secondary", t0 + timedelta(minutes=15 * i), 22.6) for i in range(4)]
             + [_wd_feature("A", "primary", t0 + timedelta(minutes=15 * i), 8.3) for i in range(4)]
             + [_wd_feature("A", "secondary", t0 + timedelta(minutes=60), None)]           # MAINT: no value
             + [_wd_feature("B", "b1", t0, 1.0), _wd_feature("B", "b2", t0, 9.0)]          # mapped, no match
             + [_wd_feature("C", "c1", t0, 3.0), _wd_feature("C", "c2", t0, 4.0)])         # unmapped, ambiguous
    monkeypatch.setattr(api_module, "_waterdata_items",
                        lambda c, p: feats if c == "continuous" else [])
    monkeypatch.setattr(api_module, "USGS_SERIES_MAP",
                        {"A": ("secondary", 30.1, -97.1), "B": (None, 30.2, -97.2)})
    out = {ts["sourceInfo"]["siteCode"][0]["value"]: ts
           for ts in api_module._request_waterdata(["A", "B", "C"], "PT4H")}
    assert set(out) == {"A"}
    vals = out["A"]["values"][0]["value"]
    assert [float(v["value"]) for v in vals] == [22.6] * 4
    assert vals == sorted(vals, key=lambda v: v["dateTime"])


def test_hourly_series_is_by_time_at_five_minute_gauges(api_module):
    """194 gauges report every 5 min; 'every 4th reading' made each hourly lag 20 min."""
    start = NOW - timedelta(hours=48) + timedelta(minutes=5)
    vals = [{"value": str(round(i * 5 / 60, 4)),                       # height = hours since start
             "dateTime": (start + timedelta(minutes=5 * i)).strftime("%Y-%m-%dT%H:%M:%S.000+00:00")}
            for i in range(48 * 12)]
    p = api_module._parse_usgs_timeseries({"values": [{"value": vals}]})
    h = p["heights_1h"]
    assert len(h) == 48
    assert all(abs((h[k + 1] - h[k]) - 1.0) < 1e-6 for k in range(47))   # one hour apart
    assert abs(p["rate_1h"] - 1.0) < 1e-6 and abs(p["rate_6h"] - 6.0) < 1e-6


def test_hourly_series_unchanged_at_regular_fifteen_minute_gauges(api_module):
    ts = _ts("A", NOW - timedelta(hours=48) + timedelta(minutes=15), 192)
    raw = [float(v["value"]) for v in ts["values"][0]["value"]]
    p = api_module._parse_usgs_timeseries(ts)
    assert p["heights_1h"] == [raw[max(0, 191 - i * 4)] for i in range(48)][::-1]
    assert p["rate_1h"] == raw[-1] - raw[-5] and p["max_height_24h"] == max(raw[-96:])


def test_series_map_rerun_is_picked_up_without_a_restart(api_module, tmp_path, monkeypatch):
    import os
    hdr = "station_id,time_series_id,status,n_common,match_frac,flagged_primary,n_series,latitude,longitude\n"
    p = tmp_path / "raw" / "usgs_series_map.csv"
    p.parent.mkdir(parents=True)
    p.write_text(hdr + "8057000,old,matched,10,1.0,True,1,32.7,-96.8\n")
    monkeypatch.setattr(api_module, "DATA_DIR", tmp_path)
    monkeypatch.setattr(api_module, "USGS_SERIES_MAP", api_module.load_series_map())
    monkeypatch.setattr(api_module, "_SERIES_MAP_MTIME", None)
    assert api_module._waterdata_primary(["08057000"])["08057000"][0] == "old"
    p.write_text(hdr + "8057000,new,matched,10,1.0,True,1,32.7,-96.8\n")
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 5))
    assert api_module._waterdata_primary(["08057000"])["08057000"][0] == "new"


def test_a_site_legacy_leaves_out_is_asked_of_the_new_api(api_module, usgs, monkeypatch):
    """Review 2026-10-18: failover only on a raised request; a site legacy omitted aged into OUTAGE."""
    t0 = NOW - timedelta(hours=2)
    asked = []

    def items(collection, params):
        asked.append(collection)
        if collection == "continuous":
            return [_wd_feature("SILENT", "ts-s", t0 + timedelta(minutes=15 * i), 7.0 + i / 100) for i in range(9)]
        return []
    monkeypatch.setattr(api_module, "_waterdata_items", items)
    monkeypatch.setattr(api_module, "USGS_SERIES_MAP", {"SILENT": ("ts-s", 32.8, -96.8)})
    out = api_module.fetch_live_usgs_batch(["A", "SILENT"])
    assert "A" in out and out["SILENT"]["current_height_ft"] == 7.08
    st = api_module.usgs_source_status()["sources"]
    assert st["nwis"]["requests_ok"] >= 1 and st["waterdata"]["requests_ok"] >= 1


def test_a_reading_usgs_deleted_does_not_survive_the_merge(api_module):
    """Review 2026-10-18: a 25 ft provisional spike USGS later removed stayed as max_height_24h."""
    old = _ts("X", NOW - timedelta(hours=10), 40)
    spike_t = NOW - timedelta(hours=1)
    for v in old["values"][0]["value"]:
        if v["dateTime"] == spike_t.strftime("%Y-%m-%dT%H:%M:%S.000+00:00"):
            v["value"] = "25.0"
    new = _ts("X", NOW - timedelta(hours=2), 8)          # the revised 2 h, spike gone
    new["values"][0]["value"] = [v for v in new["values"][0]["value"]
                                 if v["dateTime"] != spike_t.strftime("%Y-%m-%dT%H:%M:%S.000+00:00")]
    merged = api_module._merge_timeseries(old, new, NOW)
    vals = [float(v["value"]) for v in merged["values"][0]["value"]]
    assert max(vals) < 10 and len(vals) == 39             # older readings kept, spike gone
