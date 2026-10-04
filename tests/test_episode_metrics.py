"""
Episode-level false alarm accounting (scripts/28).

§5b of docs/nws_baseline_comparison.md is the false-alarm number this project
quotes externally, and two things underneath it have already failed once each
elsewhere in this codebase:

  - the train/test cutoff. scripts/20's "unseen data" guarantee silently broke
    when a sampling constant got hand-copied and drifted (see CLAUDE.md gotcha
    #3). The cutoff is the same kind of load-bearing value, it moves between
    builds (2023-11-18 13:00 for v4, 2023-11-17 15:00 for v5), and a stale or
    hardcoded one turns the whole measurement into an in-sample number with no
    error raised.
  - episode construction itself. Merging and matching decide whether one flood
    counts as one alert or fourteen, which moves FAR by tens of points.

Neither needs the external drive: the cutoff comes from the training summary
and the episode helpers are pure array logic.
"""

import ast
import json
import re
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ep = import_module("28_episode_false_alarms")


# ── the cutoff ────────────────────────────────────────────────────

def test_cutoff_comes_from_the_recorded_value(tmp_path, monkeypatch):
    """The recorded cutoff is used verbatim, without touching the dataset."""
    (tmp_path / "forecast_training_summary.json").write_text(
        json.dumps({"train_test_cutoff": "2023-11-17 15:00:00"})
    )
    monkeypatch.setattr(ep, "MODELS_DIR", tmp_path)
    # Point the fallback at nothing, so reaching it would raise rather than
    # quietly return some other datetime.
    monkeypatch.setattr(ep, "DATASET_DIR", tmp_path / "does-not-exist")

    assert ep.train_test_cutoff() == pd.Timestamp("2023-11-17 15:00:00")


def test_missing_cutoff_falls_back_rather_than_assuming_one(tmp_path, monkeypatch):
    """
    A bundle without the field must recompute, not default to a constant.
    Silently assuming v5's cutoff for a differently-split model would report
    training rows as held-out.
    """
    (tmp_path / "forecast_training_summary.json").write_text(json.dumps({"best_model": "x"}))
    monkeypatch.setattr(ep, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(ep, "DATASET_DIR", tmp_path / "does-not-exist")

    with pytest.raises(Exception):
        ep.train_test_cutoff()


@pytest.mark.parametrize("script", [
    "28_episode_false_alarms.py",
    "29_county_alert_load.py",
    "30_near_miss_decomposition.py",
    "31_rise_time_feasibility.py",
])
def test_no_hardcoded_cutoff_date_in_the_source(script):
    """
    The v4->v5 shift is exactly the drift this guards against.

    Scans string *values* rather than raw text, so that discussing a date in a
    docstring is fine and baking one into a constant is not -- the risk is a
    date the code uses, not a date it mentions. scripts/29's EPOCH is exempt:
    it is a fixed indexing origin, not a cutoff, and a test below pins it.
    """
    src = Path(__file__).parent.parent / "scripts" / script
    tree = ast.parse(src.read_text())

    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            d = ast.get_docstring(node, clean=False)
            if d is not None:
                docstrings.add(d)

    offenders = [
        n.value for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
        and n.value not in docstrings
        and re.search(r"\b20\d{2}-\d{2}-\d{2}\b", n.value)
        and n.value != cl_epoch_literal()
    ]
    assert not offenders, (
        f"literal date(s) in {script}: {offenders} -- the cutoff can now drift "
        "from the model with no error"
    )


def cl_epoch_literal():
    """scripts/29's deliberate indexing origin, which is not a cutoff."""
    return "2000-01-01"


# ── episode construction ──────────────────────────────────────────

def hours(n):
    return np.arange(n, dtype=float)


def test_a_single_run_is_one_episode():
    flag = np.array([0, 0, 1, 1, 1, 0, 0], dtype=bool)
    assert ep.episodes(flag, hours(7)) == [(2.0, 4.0)]


def test_short_dropouts_merge_and_long_gaps_do_not():
    """
    An operator does not experience a one-hour flicker as two alerts, which is
    the entire reason MERGE_GAP_H exists. A genuinely separate alert a day
    later must still count separately.
    """
    monkey = ep.MERGE_GAP_H
    assert monkey == 2, "default swept in docs 5b; update the table if changed"

    flicker = np.array([1, 1, 0, 1, 1], dtype=bool)
    assert ep.episodes(flicker, hours(5)) == [(0.0, 4.0)]

    separate = np.zeros(30, dtype=bool)
    separate[[0, 1, 20, 21]] = True
    assert ep.episodes(separate, hours(30)) == [(0.0, 1.0), (20.0, 21.0)]


def test_a_reporting_gap_is_not_read_as_a_continuous_episode():
    """
    Episodes are built on each row's hour-index, not its position, so a gauge
    that goes dark mid-flood and returns days later does not get one giant
    merged alert spanning the outage.
    """
    flag = np.array([1, 1, 1, 1], dtype=bool)
    with_gap = np.array([0.0, 1.0, 100.0, 101.0])  # ~4 days off the air
    assert ep.episodes(flag, with_gap) == [(0.0, 1.0), (100.0, 101.0)]


def test_no_alerts_is_no_episodes():
    assert ep.episodes(np.zeros(10, dtype=bool), hours(10)) == []


# ── matching ──────────────────────────────────────────────────────

def test_overlapping_alert_counts_as_a_hit():
    hits, matched = ep.match([(5.0, 9.0)], [(6.0, 12.0)])
    assert (hits, matched) == (1, 1)


def test_alert_just_outside_the_event_still_matches_within_tolerance():
    """Predicting the flood an hour early is a hit, not a false alarm."""
    assert ep.MATCH_TOLERANCE_H == 1
    hits, _ = ep.match([(4.0, 5.0)], [(6.0, 10.0)])
    assert hits == 1


def test_alert_far_from_any_event_is_a_false_alarm():
    hits, matched = ep.match([(4.0, 5.0)], [(40.0, 50.0)])
    assert (hits, matched) == (0, 0)


def test_one_long_alert_covering_several_events_catches_all_of_them():
    """
    POD counts events caught; FAR counts alerts wasted. One sprawling alert
    over three events is one alert and three catches -- not three alerts.
    """
    hits, matched = ep.match([(0.0, 100.0)], [(5.0, 6.0), (20.0, 21.0), (80.0, 81.0)])
    assert (hits, matched) == (1, 3)


def test_far_and_pod_move_in_opposite_directions_on_the_same_tally():
    """A tally that alerts twice, once wrongly, on one event: FAR .5, POD 1."""
    t = ep.Tally()
    alerts = [(0.0, 3.0), (50.0, 51.0)]
    events = [(1.0, 4.0)]
    hits, caught = ep.match(alerts, events)
    t.add(alerts, events, hits, caught, years=1.0)
    s = t.summary()
    assert s["episode_false_alarm_rate"] == 0.5
    assert s["episode_pod"] == 1.0
    assert s["alerts_per_station_year"] == 2.0
    assert s["false_alerts_per_station_year"] == 1.0


# ── the severity ladder ───────────────────────────────────────────

def test_height_to_severity_matches_the_project_ladder():
    stages = [10.0, 12.0, 15.0, 20.0]  # action, minor, moderate, major
    got = ep.height_to_severity(np.array([5.0, 10.0, 13.0, 16.0, 25.0]), stages)
    assert got.tolist() == [0, 1, 2, 3, 4]


def test_non_monotone_stages_do_not_invert_the_ladder():
    """
    Estimated stages on near-flat gauges have come out out-of-order before;
    searchsorted on an unsorted array silently returns nonsense.
    """
    got = ep.height_to_severity(np.array([13.0]), [10.0, 12.0, 11.0, 20.0])
    assert 0 <= int(got[0]) <= 4


# ─── scripts/47: persistence gating ──────────────────────────────────────────

def test_persistence_requires_consecutive_hours_and_a_gap_breaks_the_run():
    import numpy as np
    from importlib import import_module
    gated = import_module("47_gated_alert_stream")
    flag = np.array([1, 1, 0, 1, 1, 1, 1, 0], bool)
    hours = np.array([0, 1, 2, 3, 4, 6, 7, 8])      # no reading at hour 5
    assert gated.persisted(flag, hours, 1).tolist() == flag.tolist()
    assert gated.persisted(flag, hours, 2).astype(int).tolist() == [0, 1, 0, 0, 1, 0, 1, 0]
    # a one-hour flicker never pages under k=2
    assert not gated.persisted(np.array([0, 1, 0], bool), np.arange(3), 2).any()


def test_api_confidence_matches_the_server_formula():
    import numpy as np
    from importlib import import_module
    gated = import_module("47_gated_alert_stream")
    # crossed quantiles are sorted and widened to contain the prediction,
    # then the width penalty applies, then the [10, 99] clip — as in scripts/14
    conf = gated.api_confidence(np.array([0.9]), np.array([10.0]), np.array([12.0]),
                                np.array([9.0]), np.array([10.0]))
    assert np.isclose(conf[0], 90 - min(30, (12 - 9) / 10 * 30))
    assert gated.api_confidence(np.array([0.01]), np.array([1.0]), np.array([1.0]),
                                np.array([1.0]), np.array([1.0]))[0] == 10.0
