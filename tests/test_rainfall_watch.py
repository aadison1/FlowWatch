"""
Rainfall watch thresholds (scripts/35).

Built because §5e found the Blanco River at Wimberley gets zero hours of
warning from a gauge-based forecast — the river rises in ~90 minutes, so six
hours out there is nothing in its level history to see. Rain precedes runoff,
so a rainfall layer can in principle fire before the river moves.

It largely does not work (see §5f), and the script is kept as the evidence for
why gridded radar rainfall is needed rather than point observations. These
tests pin the two pieces that decide whether the measurement is trustworthy at
all: the lookahead label, and the budget constraint that stops the threshold
optimising itself into a permanent alarm.
"""

from importlib import import_module

import numpy as np
import pytest

rw = import_module("35_rainfall_watch")


# ── the lookahead label ───────────────────────────────────────────

def test_future_high_sees_forward_within_the_window():
    is_high = np.array([0, 0, 0, 1, 0], dtype=bool)
    hours = np.arange(5, dtype=float)
    got = rw.future_high(is_high, hours, window_h=3)
    # rows 0..3 are within 3h of the HIGH at hour 3; row 4 is past it
    assert got.tolist() == [True, True, True, True, False]


def test_future_high_does_not_see_past_the_window():
    is_high = np.array([0, 0, 0, 0, 1], dtype=bool)
    hours = np.arange(5, dtype=float)
    got = rw.future_high(is_high, hours, window_h=2)
    assert got.tolist() == [False, False, True, True, True]


def test_future_high_uses_hours_not_row_positions():
    """
    A gauge that drops readings must not have its lookahead silently
    shortened. These five rows span 100 hours, not 5.
    """
    is_high = np.array([0, 0, 0, 0, 1], dtype=bool)
    hours = np.array([0.0, 1.0, 2.0, 99.0, 100.0])
    got = rw.future_high(is_high, hours, window_h=6)
    assert got.tolist() == [False, False, False, True, True]


def test_future_high_with_no_floods_is_all_false():
    assert not rw.future_high(np.zeros(10, dtype=bool), np.arange(10.0), 12).any()


def test_a_row_that_is_itself_high_counts():
    got = rw.future_high(np.array([1, 0], dtype=bool), np.array([0.0, 1.0]), 6)
    assert got[0]


# ── the budget constraint ─────────────────────────────────────────

def hours_for(n):
    return np.arange(n, dtype=float)


def test_threshold_stays_inside_the_alert_budget():
    """
    The first version maximised Youden's J and produced a watch that was on
    whenever it rained — POD 1.00 at FAR 0.993. The budget is what stops that.
    """
    n = 8766                      # one year, hourly
    rng = np.random.default_rng(0)
    x = rng.gamma(0.2, 0.2, size=n)
    y = np.zeros(n, dtype=bool)
    y[[100, 4000, 7000]] = True
    x[[100, 4000, 7000]] = 3.0    # real floods follow heavy rain

    thr, rate = rw.fit_threshold(x, y, hours_for(n), budget_per_year=6.0)
    assert thr is not None
    assert rate <= 6.0


def test_a_gauge_that_cannot_meet_the_budget_returns_nothing():
    """
    Returning the strictest cutoff anyway is how White Rk Ck ended up with a
    budget of 6 and a measured 48.9 watches a year — a silent 8x overspend.
    Saying the gauge cannot support a watch is the honest answer.
    """
    n = 8766
    x = np.full(n, 1.0)           # constant rain: every cutoff fires forever
    y = np.zeros(n, dtype=bool)
    y[[10, 20, 30]] = True
    thr, rate = rw.fit_threshold(x, y, hours_for(n), budget_per_year=1.0)
    assert thr is None and rate is None


def test_too_few_floods_to_fit_returns_nothing():
    n = 500
    x = np.linspace(0, 5, n)
    y = np.zeros(n, dtype=bool)
    y[10] = True                  # 1 onset, below MIN_ONSETS
    assert rw.fit_threshold(x, y, hours_for(n), 6.0) == (None, None)


def test_a_lower_threshold_is_preferred_when_both_fit_the_budget():
    """Most sensitive cutoff that stays in budget — detection is the point."""
    n = 8766
    x = np.zeros(n)
    x[[100, 200, 300]] = 1.0      # 3 episodes at 1.0
    x[[100]] = 5.0                # one of them much heavier
    y = np.zeros(n, dtype=bool)
    y[[100, 200, 300]] = True
    thr, rate = rw.fit_threshold(x, y, hours_for(n), budget_per_year=6.0)
    assert thr is not None and thr <= 1.0


def test_severity_ladder_matches_the_rest_of_the_project():
    stages = [10.0, 12.0, 15.0, 20.0]
    got = rw.severity(np.array([5.0, 10.0, 13.0, 16.0, 25.0]), stages)
    assert got.tolist() == [0, 1, 2, 3, 4]
