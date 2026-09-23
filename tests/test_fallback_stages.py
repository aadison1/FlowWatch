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


# ── regional position borrowing (scripts/40 bake-off) ─────────────

def test_regional_positions_prefer_nearby_gauges():
    """
    A flashy Hill Country creek and a wide coastal river do not share a
    relationship between record statistics and flood stage. Borrowing the
    position vector from nearby calibrated gauges instead of from all of
    Texas lifted HIGH+ F1 from 0.386 to 0.461 in leave-one-out against real
    NWS stages (scripts/40), almost entirely via precision.
    """
    rp = stages_mod.RangePositions(
        global_=np.array([1.0, 1.0, 1.0, 1.0]),
        per_gauge=np.array([[0.1, 0.2, 0.3, 0.4]] * 6 + [[9.0, 9.0, 9.0, 9.0]] * 6),
        gauge_ids=[f"near{i}" for i in range(6)] + [f"far{i}" for i in range(6)],
    )
    rp.attach_coords({**{f"near{i}": (30.0, -98.0) for i in range(6)},
                      **{f"far{i}": (36.0, -103.0) for i in range(6)}})
    got = rp.for_station("x", 30.01, -98.01)
    assert np.allclose(got, [0.1, 0.2, 0.3, 0.4]), got


def test_regional_falls_back_to_global_when_too_few_neighbours():
    """Below the minimum, a regional median is noisier than the global one."""
    rp = stages_mod.RangePositions(
        global_=np.array([0.5, 0.7, 0.9, 1.1]),
        per_gauge=np.array([[0.1, 0.2, 0.3, 0.4]] * 2),
        gauge_ids=["a", "b"],
    )
    rp.attach_coords({"a": (30.0, -98.0), "b": (30.0, -98.0)})
    assert np.allclose(rp.for_station("x", 30.0, -98.0), [0.5, 0.7, 0.9, 1.1])


def test_regional_falls_back_to_global_without_coordinates():
    rp = stages_mod.RangePositions(
        global_=np.array([0.5, 0.7, 0.9, 1.1]),
        per_gauge=np.array([[0.1, 0.2, 0.3, 0.4]] * 8),
        gauge_ids=[f"g{i}" for i in range(8)],
    )
    rp.attach_coords({f"g{i}": (30.0, -98.0) for i in range(8)})
    assert np.allclose(rp.for_station("x", None, None), [0.5, 0.7, 0.9, 1.1])
    assert np.allclose(rp.for_station("x", np.nan, -98.0), [0.5, 0.7, 0.9, 1.1])


def test_distant_gauges_beyond_the_radius_are_not_borrowed_from():
    """400 km is the reach; a gauge in another state's worth of distance is not a neighbour."""
    rp = stages_mod.RangePositions(
        global_=np.array([0.5, 0.7, 0.9, 1.1]),
        per_gauge=np.array([[0.1, 0.2, 0.3, 0.4]] * 8),
        gauge_ids=[f"g{i}" for i in range(8)],
    )
    rp.attach_coords({f"g{i}": (25.0, -106.0) for i in range(8)})   # ~1000 km away
    assert np.allclose(rp.for_station("x", 34.0, -94.0), [0.5, 0.7, 0.9, 1.1])


def test_a_plain_vector_still_works():
    """
    scripts/26's leave-one-out harness passes a bare position vector, and the
    tests above do too. That path must keep working.
    """
    import inspect
    src = inspect.getsource(stages_mod.compute_fallback_stages)
    assert "isinstance(positions, RangePositions)" in src


# ── plausibility guard ────────────────────────────────────────────

def test_stages_the_record_sits_above_constantly_get_pushed_up(iv_dir):
    """
    Moderate flooding is rare by definition. A stage set the gauge's own
    record exceeds for a quarter of its life is mis-placed, whatever produced
    it — and that tail was real: 27 of 358 estimated gauges sat above their
    own moderate stage more than 1% of the time.
    """
    rng = np.random.default_rng(1)
    # a record with a strong upward drift, which drags median far below the
    # later normal level and puts the computed stages inside everyday values
    n = 3 * 8766
    heights = np.linspace(1.0, 20.0, n) + rng.normal(0, 0.05, n)
    write_iv(iv_dir, "00000042", "2015-01-01", heights)

    positions = np.array([0.541, 0.717, 0.896, 1.068])
    st = stages_mod.compute_fallback_stages("00000042", positions)
    assert st is not None
    frac = float((heights >= st["moderate_stage"]).mean())
    assert frac <= stages_mod.MAX_FRACTION_ABOVE_MODERATE + 1e-6, (
        f"record sits above moderate {frac:.2%} of the time")


def test_the_guard_shifts_rather_than_squashes(iv_dir):
    """
    The band WIDTH comes from the NWS-calibrated positions and is the part
    worth keeping; only its placement is wrong. A rescale would throw away
    the calibration.
    """
    rng = np.random.default_rng(2)
    n = 3 * 8766
    heights = np.linspace(1.0, 20.0, n) + rng.normal(0, 0.05, n)
    write_iv(iv_dir, "00000043", "2015-01-01", heights)
    positions = np.array([0.541, 0.717, 0.896, 1.068])

    st = stages_mod.compute_fallback_stages("00000043", positions)
    p50, hmax = float(np.median(heights)), float(heights.max())
    scale = stages_mod.RANGE_SCALE
    unguarded = [p50 + scale * p * (hmax - p50) for p in positions]

    got = [st[c] for c in stages_mod.STAGE_COLS]
    widths_before = np.diff(unguarded)
    widths_after = np.diff(got)
    assert np.allclose(widths_after, widths_before, atol=0.02), (
        f"spacing changed: {widths_before} -> {widths_after}")


def test_a_normal_gauge_is_untouched_by_the_guard(iv_dir):
    """The guard must not move stages that were already plausible."""
    rng = np.random.default_rng(3)
    heights = 2.0 + rng.gamma(1.0, 0.25, size=3 * 8766)
    heights[4000] = 18.0                      # one real flood
    write_iv(iv_dir, "00000044", "2015-01-01", heights)
    positions = np.array([0.541, 0.717, 0.896, 1.068])

    st = stages_mod.compute_fallback_stages("00000044", positions)
    p50, hmax = float(np.median(heights)), float(heights.max())
    expected = p50 + stages_mod.RANGE_SCALE * positions[2] * (hmax - p50)
    assert abs(st["moderate_stage"] - round(expected, 2)) < 0.02


def test_moderate_never_exceeds_the_highest_reading_on_record(iv_dir):
    """
    A gauge whose moderate stage sits above anything it has ever produced
    cannot contribute a single HIGH+ example, and its upper stages describe
    water the river has never reached. Major above the record max is by
    design (calibrated position 1.068); moderate above it is not.

    Found by checking the rebuilt dataset, not by the bake-off — leave-one-out
    scores on NWS gauges, which flood, while this lands on quiet records.
    """
    rng = np.random.default_rng(7)
    heights = 3.0 + rng.normal(0, 0.15, size=3 * 8766)   # very quiet record
    write_iv(iv_dir, "00000045", "2015-01-01", heights)
    wide = np.array([1.2, 1.6, 2.0, 2.6])                # deliberately wide
    st = stages_mod.compute_fallback_stages("00000045", wide)
    assert st is not None
    # compared at the same precision the stages are stored in: they are
    # rounded to 2dp, so a max of 3.6092 legitimately caps at 3.61
    assert st["moderate_stage"] <= round(float(heights.max()), 2) + 1e-9, st
    # and the ladder is still ordered
    vals = [st[c] for c in stages_mod.STAGE_COLS]
    assert all(b >= a for a, b in zip(vals, vals[1:])), vals
