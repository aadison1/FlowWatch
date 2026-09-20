"""
Estimated flood stages for gauges without official NWS stages (scripts/11).

Until 2026-09 these were the gauge's own 60/75/88/95th percentiles, which put
"major flood" at a level every gauge exceeds 5% of the time: on a day with
zero NWS alerts statewide the map showed 12 CRITICAL gauges, and scored
against real stages at NWS gauges ~98% of those HIGH+ calls were false.

Pinned here: the replacement's shape, that it never fits on data from the
model's test period, and the 10-digit-site-number lookup that silently sent
five gauges to generic 5/10/15/20 ft thresholds.
"""

from importlib import import_module

import numpy as np
import pandas as pd
import pytest

stages_mod = import_module("11_compute_flood_stages")

POSITIONS = np.array([0.5, 0.7, 0.9, 1.05])
CUTOFF = stages_mod.THRESHOLD_FIT_END


def write_iv(dir_, name, start, heights):
    t = pd.date_range(start, periods=len(heights), freq="h", tz="UTC")
    pd.DataFrame({"datetime": t, "gage_height_ft": heights}).to_parquet(dir_ / f"{name}.parquet")


@pytest.fixture
def iv_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(stages_mod, "IV_DIR", tmp_path)
    return tmp_path


def test_stages_are_monotone_and_placed_within_the_record(iv_dir):
    rng = np.random.default_rng(0)
    heights = 2.0 + rng.gamma(1.0, 0.3, size=3 * 8766)
    heights[5000] = 14.0  # one real flood in the record
    write_iv(iv_dir, "08000001", CUTOFF - pd.Timedelta(days=4 * 365), heights)

    st = stages_mod.compute_fallback_stages("8000001", POSITIONS)
    levels = [st[c] for c in stages_mod.STAGE_COLS]
    assert levels == sorted(levels)
    p50 = np.median(heights[heights > 0])
    expected_major = p50 + stages_mod.RANGE_SCALE * POSITIONS[-1] * (14.0 - p50)
    assert st["major_stage"] == pytest.approx(expected_major, abs=0.01)
    # the old rule put major at the 95th percentile — a few inches above normal
    assert st["major_stage"] > np.percentile(heights, 95) + 5
    assert st["source"] == stages_mod.SOURCE_CALIBRATED


def test_a_flood_after_the_test_cutoff_does_not_move_the_thresholds(iv_dir):
    rng = np.random.default_rng(1)
    pre = 3.0 + rng.gamma(1.0, 0.2, size=2 * 8766)
    post = 3.0 + rng.gamma(1.0, 0.2, size=2000)
    start = CUTOFF - pd.Timedelta(hours=len(pre))

    write_iv(iv_dir, "08000002", start, np.concatenate([pre, post]))
    baseline = stages_mod.compute_fallback_stages("8000002", POSITIONS)

    post[1000] = 40.0  # record flood inside the model's test period
    write_iv(iv_dir, "08000002", start, np.concatenate([pre, post]))
    with_flood = stages_mod.compute_fallback_stages("8000002", POSITIONS)

    assert with_flood == baseline


def test_short_pre_cutoff_record_falls_back_to_full_record_and_says_so(iv_dir):
    heights = np.linspace(1.0, 5.0, 8766)
    write_iv(iv_dir, "08000003", CUTOFF - pd.Timedelta(days=30), heights)

    st = stages_mod.compute_fallback_stages("8000003", POSITIONS)
    assert st["source"] == stages_mod.SOURCE_CALIBRATED_RECENT


def test_ten_digit_site_number_with_stripped_zero_is_found(iv_dir):
    # _station_index.csv turns "0810464660" into "810464660"; zfill(8) can't undo that
    write_iv(iv_dir, "0810464660", CUTOFF - pd.Timedelta(days=3 * 365), np.full(2 * 8766, 4.0))
    assert stages_mod.iv_path("810464660") == iv_dir / "0810464660.parquet"


def test_no_data_returns_none_rather_than_inventing_thresholds(iv_dir):
    assert stages_mod.compute_fallback_stages("8999999", POSITIONS) is None
