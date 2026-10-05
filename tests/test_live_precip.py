"""
Live ASOS precipitation: the batched statewide fetch must produce exactly
what the per-station fetch does — the model was trained on the per-station
semantics (sum every sub-hourly report within a clock hour; M and T are 0).
"""

from datetime import datetime, timezone

END = datetime(2026, 10, 5, 12, 30, tzinfo=timezone.utc)

CSV = """station,valid,p01i
DFW,2026-10-05 11:05,0.02
DFW,2026-10-05 11:55,0.10
DFW,2026-10-05 12:05,T
AUS,2026-10-05 10:15,M
AUS,2026-10-05 12:10,0.50
"""


def test_reports_within_an_hour_are_summed_and_missing_is_zero(api_module):
    rows = api_module._parse_asos_csv(CSV)
    dfw = api_module._hourly_precip_from_rows(rows["DFW"], END)
    assert len(dfw) == 48
    assert abs(dfw[-2] - 0.12) < 1e-9          # 11:00 hour: 0.02 + 0.10
    assert dfw[-1] == 0.0                      # 12:00 hour: trace counts as 0
    aus = api_module._hourly_precip_from_rows(rows["AUS"], END)
    assert aus[-1] == 0.5 and aus[-3] == 0.0   # "M" is 0, not an error


def test_batched_fetch_matches_single_station_fetch(api_module, monkeypatch):
    def fake_request(stations, end, timeout):
        keep = [l for l in CSV.splitlines()
                if l.startswith("station") or l.split(",")[0] in stations]
        return "\n".join(keep)
    monkeypatch.setattr(api_module, "_asos_request", fake_request)
    monkeypatch.setattr(api_module, "_utcnow", lambda: END)
    monkeypatch.setattr(api_module.time, "sleep", lambda s: None)
    batch = api_module._fetch_live_precip_batch(["DFW", "AUS", "XXX"])
    for icao in ("DFW", "AUS"):
        assert batch[icao] == api_module._fetch_live_precip_uncached(icao)
    # a station the batch did not return is absent, so the caller falls back
    assert "XXX" not in batch


def test_a_station_with_no_data_is_asked_once_not_once_per_gauge(api_module, monkeypatch):
    """81% of a sweep's forecast phase was re-asking IEM about silent stations."""
    calls = []
    monkeypatch.setattr(api_module, "_fetch_live_precip_uncached",
                        lambda icao: calls.append(icao) or None)
    api_module._PRECIP_CACHE.pop("ZZZ", None)
    for _ in range(5):                      # five gauges mapped to one silent station
        assert api_module.fetch_live_precip("ZZZ") is None
    assert calls == ["ZZZ"]
    api_module._PRECIP_CACHE.pop("ZZZ", None)
