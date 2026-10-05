"""
Train/serve parity for the inputs the live API builds itself.

Both defects pinned here were found on 2026-10-05 by asking why a quiet gauge
was forecast to move 20+ ft in an hour live when the same model on that
gauge's training rows did not: the API made up long-term station statistics
from 48 h of data, and filled upstream slots in a different order and with
different fallback values than scripts/12 trained on.
"""

import numpy as np


def _series(level=10.0, n=48):
    return [level + 0.01 * i for i in range(n)]


def test_long_term_statistics_come_from_training_not_the_last_48h(api_module, monkeypatch):
    sid = "00000001"
    monkeypatch.setitem(api_module.STATIC_FEATURES, api_module._norm_sid(sid),
                        {"hist_p10": 1.0, "hist_p90": 30.0, "hist_std": 3.35,
                         "hist_mean": 12.0, "drainage_area_sq_mi": 249.0,
                         "log_drain_area": float(np.log1p(249.0))})
    f = api_module.build_features_from_live_series(_series(), sid, 32.5, -96.5,
                                                   "2026-10-05T12:00:00Z")
    assert f["hist_std"] == 3.35            # not the 48 h window's ~0.14
    assert f["drainage_area_sq_mi"] == 249.0  # not 0
    assert 0 < f["pct_rank"] < 1            # measured against the long-term range


def test_upstream_slots_follow_the_training_layout(api_module, monkeypatch):
    sid = "00000001"
    layout = {api_module._norm_sid(sid): [
        {"upstream_id": "08000001", "travel_h": 12.0, "fallback": False},
        {"upstream_id": "08000002", "travel_h": 30.0, "fallback": True},
    ]}
    monkeypatch.setattr(api_module, "UPSTREAM_LAYOUT", layout)
    live = {"08000001": {"heights_1h": [2.0] * 48}, "08000002": {"heights_1h": [99.0] * 48}}
    asked = []
    monkeypatch.setattr(api_module, "fetch_live_usgs_batch_cached",
                        lambda ids: asked.extend(ids) or {i: live[i] for i in ids})
    f = api_module.build_features_from_live_series(_series(10.0), sid, 32.5, -96.5,
                                                   "2026-10-05T12:00:00Z")
    current = f["current_height"]
    # slot 1: learned from real readings -> real readings
    assert f["up1_height"] == 2.0 and f["up1_travel_h"] == 12.0 and f["up1_has_data"] == 1.0
    # slot 2: learned as scripts/12's own-height fallback -> served that way,
    # and not even fetched
    assert f["up2_height"] == current and f["up2_rate_3h"] == 0.0
    assert f["up2_max_24h"] == current and f["up2_has_data"] == 1.0 and f["up2_travel_h"] == 30.0
    assert "08000002" not in asked
    # slot 3: no upstream in training -> has_data 0
    assert f["up3_has_data"] == 0.0 and f["up3_travel_h"] == 0.0


def test_a_station_training_had_no_upstream_for_gets_none_live(api_module, monkeypatch):
    """Pairs can exist with no history file; training then had no slots."""
    monkeypatch.setattr(api_module, "UPSTREAM_LAYOUT", {})
    monkeypatch.setitem(api_module.UPSTREAM_PAIRS, "1",
                        [{"upstream_id": "8000009", "travel_time_h": 5}])
    f = api_module.build_features_from_live_series(_series(), "00000001", 32.5, -96.5,
                                                   "2026-10-05T12:00:00Z")
    assert f["up1_has_data"] == 0.0
