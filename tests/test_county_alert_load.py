"""
County-level alert load (scripts/29).

§5b measures false alarms per gauge, but the pitch target is a county: Dallas
has 18 gauges, Harris 55. What an emergency manager experiences is those
gauges' summed alert stream, and whether alerts arrive in bunches (one storm,
five gauges) or independently. That distinction is entirely a property of the
interval union, so it is pinned here.

Also pinned: exposure. The first run of scripts/29 reported Titus County at
8766 alerts/year -- exactly hours-per-year -- because a county's observation
window was derived from the span of its *alerts* rather than from when its
gauges were reporting. A county whose only alert lasted one hour got a
one-hour year. Every rate in the output divides by this, so it is the single
most load-bearing quantity in the script.
"""

from importlib import import_module

import pytest

cl = import_module("29_county_alert_load")
ep = import_module("28_episode_false_alarms")

GAP = 2


# ── the union: what turns many gauges into one county alert ───────

def test_disjoint_intervals_stay_separate():
    assert cl.union([(0.0, 2.0), (50.0, 52.0)], GAP) == [(0.0, 2.0), (50.0, 52.0)]


def test_overlapping_gauges_collapse_to_one_county_alert():
    """One storm crossing a basin lights five gauges. That is one alert."""
    storm = [(10.0, 20.0), (11.0, 18.0), (12.0, 25.0), (10.0, 14.0), (19.0, 30.0)]
    assert cl.union(storm, GAP) == [(10.0, 30.0)]


def test_intervals_within_the_merge_gap_join():
    assert cl.union([(0.0, 5.0), (7.0, 9.0)], GAP) == [(0.0, 9.0)]


def test_intervals_beyond_the_merge_gap_do_not_join():
    assert cl.union([(0.0, 5.0), (8.0, 9.0)], GAP) == [(0.0, 5.0), (8.0, 9.0)]


def test_union_is_order_independent():
    a = [(50.0, 52.0), (0.0, 2.0), (1.0, 3.0)]
    assert cl.union(a, GAP) == cl.union(sorted(a), GAP) == [(0.0, 3.0), (50.0, 52.0)]


def test_a_contained_interval_does_not_truncate_its_container():
    """Sorting by start alone can shrink an interval if max() is dropped."""
    assert cl.union([(0.0, 100.0), (5.0, 6.0)], GAP) == [(0.0, 100.0)]


def test_empty_union():
    assert cl.union([], GAP) == []


# ── exposure: the regression that produced 8766 alerts/year ───────

def test_alert_rate_uses_reporting_window_not_alert_span():
    """
    A county with one 1-hour alert over a full year of reporting alerts once
    per year, not 8766 times.
    """
    t = cl.CountyTally()
    year = cl.HOURS_PER_YEAR
    t.add("A", alerts=[(100.0, 100.0)], events=[(100.0, 100.0)], hits=1,
          obs_lo=0.0, obs_hi=year - 1)

    s = t.summary(years=(t.obs_hi - t.obs_lo + 1) / cl.HOURS_PER_YEAR, gap=GAP, tol=1)
    assert s["county_alerts_per_year"] == pytest.approx(1.0, abs=0.01)
    assert s["raw_alerts_per_year"] == pytest.approx(1.0, abs=0.01)


def test_exposure_spans_all_gauges_in_the_county():
    """Wall-clock exposure is the union of gauges' windows, not one gauge's."""
    t = cl.CountyTally()
    t.add("A", [], [], 0, obs_lo=0.0, obs_hi=100.0)
    t.add("B", [], [], 0, obs_lo=90.0, obs_hi=500.0)
    assert (t.obs_lo, t.obs_hi) == (0.0, 500.0)


def test_gauge_years_sum_while_county_years_do_not():
    """
    Two gauges reporting over the same year give 2 gauge-years but 1 county
    year -- the county did not experience two years.
    """
    t = cl.CountyTally()
    year = cl.HOURS_PER_YEAR
    for sid in ("A", "B"):
        t.add(sid, [], [], 0, obs_lo=0.0, obs_hi=year - 1)
    s = t.summary(years=1.0, gap=GAP, tol=1)
    assert s["gauge_years"] == pytest.approx(2.0, abs=0.05)
    assert s["years"] == 1.0


# ── the clustering factor ─────────────────────────────────────────

def test_simultaneous_gauge_alerts_produce_clustering_above_one():
    t = cl.CountyTally()
    year = cl.HOURS_PER_YEAR
    for sid in ("A", "B", "C"):
        t.add(sid, alerts=[(10.0, 20.0)], events=[(10.0, 20.0)], hits=1,
              obs_lo=0.0, obs_hi=year - 1)
    s = t.summary(years=1.0, gap=GAP, tol=1)
    assert s["raw_alert_episodes"] == 3
    assert s["county_alert_episodes"] == 1
    assert s["clustering_factor"] == 3.0


def test_scattered_gauge_alerts_do_not_cluster():
    t = cl.CountyTally()
    year = cl.HOURS_PER_YEAR
    for i, sid in enumerate(("A", "B", "C")):
        lo = 1000.0 * (i + 1)
        t.add(sid, alerts=[(lo, lo + 2)], events=[(lo, lo + 2)], hits=1,
              obs_lo=0.0, obs_hi=year - 1)
    s = t.summary(years=1.0, gap=GAP, tol=1)
    assert s["clustering_factor"] == 1.0


# ── county FAR and POD ────────────────────────────────────────────

def test_county_far_counts_unioned_alerts_not_gauge_alerts():
    """
    Three gauges falsely alerting in one storm is one wrong county alert, not
    three -- which is the entire reason to measure at county level.
    """
    t = cl.CountyTally()
    year = cl.HOURS_PER_YEAR
    for sid in ("A", "B", "C"):
        t.add(sid, alerts=[(10.0, 12.0)], events=[], hits=0,
              obs_lo=0.0, obs_hi=year - 1)
    # one real event elsewhere, caught by nobody
    t.add("D", alerts=[], events=[(900.0, 910.0)], hits=0, obs_lo=0.0, obs_hi=year - 1)

    s = t.summary(years=1.0, gap=GAP, tol=1)
    assert s["raw_far"] == 1.0
    assert s["county_far"] == 1.0
    assert s["county_alert_episodes"] == 1          # not 3
    assert s["county_false_alerts_per_year"] == pytest.approx(1.0, abs=0.01)
    assert s["county_pod"] == 0.0


def test_one_county_alert_covering_several_gauges_events_catches_all():
    t = cl.CountyTally()
    year = cl.HOURS_PER_YEAR
    t.add("A", alerts=[(0.0, 100.0)], events=[(5.0, 6.0)], hits=1, obs_lo=0.0, obs_hi=year)
    t.add("B", alerts=[], events=[(50.0, 51.0)], hits=0, obs_lo=0.0, obs_hi=year)
    s = t.summary(years=1.0, gap=GAP, tol=1)
    assert s["county_pod"] == 1.0
    assert s["county_far"] == 0.0


def test_a_county_that_never_alerts_reports_no_far():
    t = cl.CountyTally()
    t.add("A", [], [(5.0, 6.0)], 0, obs_lo=0.0, obs_hi=cl.HOURS_PER_YEAR)
    s = t.summary(years=1.0, gap=GAP, tol=1)
    assert s["county_far"] is None
    assert s["county_alerts_per_year"] == 0.0
    assert s["county_pod"] == 0.0


# ── the global epoch ──────────────────────────────────────────────

def test_epoch_precedes_the_test_period():
    """
    Cross-gauge union only works if every station's hours share an origin,
    and the origin has to sit before any data it indexes or hours go negative.
    """
    import pandas as pd
    assert cl.EPOCH < pd.Timestamp("2023-11-17 15:00:00")


# ── what a false alarm was wrong by (scripts/30) ──────────────────

nm = import_module("30_near_miss_decomposition")


def test_false_alarm_labels_track_observed_severity():
    """
    The pitch now rests on this split: a false alarm raised while the river sat
    one class below HIGH is a calibration miss, one raised on a quiet river is
    a fabrication. Trinity at Dallas peaked 0.95 ft under its moderate stage
    and scored nine false alarms -- all near-miss, none quiet.
    """
    assert nm.classify(0) == "quiet"
    assert nm.classify(1) == "low"
    assert nm.classify(2) == "near_miss"


def test_severity_at_or_above_high_is_not_a_false_alarm_at_all():
    """Codes 3/4 mean the event happened, so they never reach the decomposer."""
    assert nm.classify(3) == "hit"
    assert nm.classify(4) == "hit"


def test_decomposer_uses_the_same_overlap_predicate_as_scripts_28():
    """
    scripts/30 decides which alerts were false. If its notion of 'matched an
    event' ever diverged from scripts/28's, the two sections of the doc would
    be describing different sets of alerts. It calls 28's predicate directly;
    this pins that it exists and behaves.
    """
    assert ep.MATCH_TOLERANCE_H == 1
    assert ep.overlaps((4.0, 5.0), (6.0, 10.0)) is True     # within tolerance
    assert ep.overlaps((4.0, 5.0), (40.0, 50.0)) is False   # nowhere near
    assert ep.overlaps((0.0, 100.0), (50.0, 51.0)) is True  # contained


def test_match_is_built_on_that_predicate():
    """A regression here would silently change every FAR in the docs."""
    alerts = [(0.0, 3.0), (50.0, 51.0)]
    events = [(1.0, 4.0)]
    assert ep.match(alerts, events) == (1, 1)
    for a in alerts:
        expected = any(ep.overlaps(a, e) for e in events)
        assert (ep.match([a], events)[0] == 1) == expected


# ── rise time vs horizon (scripts/31) ─────────────────────────────

rt = import_module("31_rise_time_feasibility")


def hrs(n):
    import numpy as np
    return np.arange(n).astype("datetime64[h]")


def test_rise_time_is_measured_from_the_last_quiet_hour():
    """
    §5d's entire argument is this number: how long the river took to get from
    below action stage to HIGH. Six hours of warning is only available if the
    rise took longer than six hours.
    """
    import numpy as np
    # last reading below action (10) is hour 1; HIGH (20) is crossed at hour 5,
    # so the gauge gave 4 hours of warning -- the intervening hours are already
    # above action stage and so are part of the rise, not of the quiet period.
    h = np.array([5., 5., 12., 15., 18., 21., 22., 12.])
    assert rt.rise_times(h, hrs(8), action=10.0, high=20.0) == [4.0]


def test_a_flashy_gauge_reports_a_short_rise():
    """White Rk Ck goes quiet to HIGH in 2 hours; that must not read as 2 days."""
    import numpy as np
    h = np.array([1., 1., 1., 1., 1., 25., 1.])
    assert rt.rise_times(h, hrs(7), action=10.0, high=20.0) == [1.0]


def test_only_upcrossings_count_not_every_high_hour():
    """A ten-hour flood is one onset, not ten."""
    import numpy as np
    h = np.array([1., 25., 25., 25., 25., 1.])
    assert len(rt.rise_times(h, hrs(6), action=10.0, high=20.0)) == 1


def test_two_separate_floods_are_two_onsets():
    import numpy as np
    h = np.array([1., 25., 1., 1., 25., 1.])
    assert len(rt.rise_times(h, hrs(6), action=10.0, high=20.0)) == 2


def test_a_gauge_that_starts_already_high_has_no_measurable_rise():
    """With no prior below-action reading the warning time is unknowable."""
    import numpy as np
    h = np.array([25., 25., 25.])
    assert rt.rise_times(h, hrs(3), action=10.0, high=20.0) == []


def test_implausibly_long_gaps_are_discarded():
    """
    A river that was last quiet a month ago did not 'rise' for a month; that
    is a separate event and would inflate the median warning time.
    """
    import numpy as np
    n = 24 * 20
    h = np.full(n, 15.0)      # sits between action and HIGH for weeks
    h[0] = 1.0                # last quiet reading, 20 days earlier
    h[-1] = 25.0
    assert rt.rise_times(h, hrs(n), action=10.0, high=20.0) == []


def test_never_reaching_high_gives_no_onsets():
    import numpy as np
    assert rt.rise_times(np.array([1., 5., 12., 15.]), hrs(4), 10.0, 20.0) == []
