"""
Alert dispatcher (scripts/33) — the part that decides whether a phone rings.

Two failure modes matter here and they pull in opposite directions. Paging an
EOC every fifteen minutes through a fourteen-hour flood gets the system muted,
which is how a warning system dies. Staying silent through a real one is worse.
So the state machine below is tested directly rather than inferred from a dry
run, and the two asymmetries this project has already committed to are pinned:

  - a CRITICAL is never suppressed for low confidence (a wide prediction
    interval is uncertainty about magnitude, not about direction)
  - a stale statewide sweep must stop dispatch loudly rather than quietly
    report yesterday's quiet rivers

Expected volume, from docs 5b/5c: ~0.59 alert episodes per official gauge per
year. Roughly 14/year across Dallas County's five official gauges.
"""

import json
from datetime import datetime, timedelta, timezone
from importlib import import_module

import pytest

d = import_module("33_alert_dispatcher")

T0 = datetime(2026, 9, 21, 12, 0, tzinfo=timezone.utc)
HIGH, CRIT = d.SEV_CODE["HIGH"], d.SEV_CODE["CRITICAL"]


def episode(sev="HIGH", notified=T0, quiet=0):
    return {"severity": sev, "peak_severity": sev,
            "started_utc": d.iso(T0), "last_seen_utc": d.iso(T0),
            "last_notified_utc": d.iso(notified), "notify_count": 1,
            "quiet_polls": quiet}


# ── the state machine ─────────────────────────────────────────────

def test_a_quiet_station_going_high_is_a_new_alert():
    assert d.decide(None, HIGH, T0, 6.0) == "NEW"


def test_an_ongoing_episode_is_silent():
    """The anti-fatigue core: a flood that is already known about does not re-page."""
    assert d.decide(episode(), HIGH, T0 + timedelta(minutes=15), 6.0) == "SILENT"


def test_fifteen_minute_polling_through_a_long_flood_pages_once():
    """
    A 14-hour HIGH episode polled every 15 minutes is 56 polls. With a 6-hour
    reminder that must be 1 page plus 2 reminders, not 56.
    """
    ep = episode()
    kinds = []
    for i in range(1, 57):
        now = T0 + timedelta(minutes=15 * i)
        k = d.decide(ep, HIGH, now, 6.0)
        kinds.append(k)
        if k != "SILENT":
            ep["last_notified_utc"] = d.iso(now)
    assert kinds.count("SILENT") == 54
    assert kinds.count("REMINDER") == 2


def test_worsening_escalates_immediately():
    """An escalation does not wait for the reminder window."""
    assert d.decide(episode("HIGH"), CRIT, T0 + timedelta(minutes=15), 6.0) == "ESCALATION"


def test_improving_within_an_episode_does_not_re_page():
    assert d.decide(episode("CRITICAL"), HIGH, T0 + timedelta(minutes=15), 6.0) == "SILENT"


def test_reminder_fires_only_after_the_window():
    assert d.decide(episode(), HIGH, T0 + timedelta(hours=5, minutes=59), 6.0) == "SILENT"
    assert d.decide(episode(), HIGH, T0 + timedelta(hours=6), 6.0) == "REMINDER"


def test_an_unparseable_timestamp_reminds_rather_than_going_silent():
    """Corrupt state must fail toward warning, never toward silence."""
    ep = episode()
    ep["last_notified_utc"] = "not-a-time"
    assert d.decide(ep, HIGH, T0, 6.0) == "REMINDER"
    del ep["last_notified_utc"]
    assert d.decide(ep, HIGH, T0, 6.0) == "REMINDER"


# ── clearing ──────────────────────────────────────────────────────

def test_one_quiet_poll_does_not_clear():
    """A river hovering at threshold would otherwise flap CLEAR/NEW forever."""
    assert d.decide_clear(episode(quiet=1), clear_polls=2) is False


def test_two_quiet_polls_clear():
    assert d.decide_clear(episode(quiet=2), clear_polls=2) is True


# ── what trips an alert ───────────────────────────────────────────

def station(current="NONE", hourly=None, official=True, county="48113"):
    return {
        "current_severity": current,
        "threshold_confidence": "official" if official else "estimated",
        "county_code": county,
        "hourly": [{"h": h, "severity_code": c} for h, c in (hourly or [])],
    }


def test_earliest_qualifying_horizon_wins():
    """Lead time is the product, so the alert is stamped with the earliest hour."""
    h, peak = d.triggering_horizon(
        station(hourly=[(1, 0), (2, 0), (3, 3), (4, 4)]), HIGH, 6)
    assert h == 3
    assert peak == CRIT


def test_current_severity_alone_can_trigger_at_horizon_zero():
    h, _ = d.triggering_horizon(station(current="CRITICAL"), HIGH, 6)
    assert h == 0


def test_horizons_beyond_the_window_are_ignored():
    h, _ = d.triggering_horizon(station(hourly=[(6, 4)]), HIGH, max_horizon=3)
    assert h is None


def test_nothing_above_threshold_does_not_trigger():
    h, peak = d.triggering_horizon(station(hourly=[(1, 2), (2, 2)]), HIGH, 6)
    assert h is None and peak == d.SEV_CODE["MODERATE"]


class Args:
    official_only = True
    counties = set()
    max_horizon = 6


def test_estimated_gauges_are_excluded_by_default():
    """
    docs 5c: estimated-threshold gauges produce the overwhelming majority of
    alerts raised on rivers that never left their banks.
    """
    sweep = {"stations": {"1": station(current="CRITICAL", official=False)}}
    assert d.candidates(sweep, Args(), HIGH) == []


def test_estimated_gauges_can_be_opted_back_in():
    a = Args(); a.official_only = False
    sweep = {"stations": {"1": station(current="CRITICAL", official=False)}}
    assert len(d.candidates(sweep, a, HIGH)) == 1


def test_county_filter_needs_the_field_the_api_actually_sends():
    """
    Regression: the statewide snapshot did not carry county_code, so this
    filter matched nothing and an operator configuring Dallas-only alerting
    would have received silence during a flood. The synthetic fixture here had
    the field when the real payload did not, which is how it went unnoticed —
    so this asserts against the API's real snapshot keys.
    """
    import sys
    sys.path.insert(0, "scripts")
    src = (__import__("pathlib").Path("scripts/14_forecast_api.py")).read_text()
    snap = src.split('snapshot[sid] = {')[1].split('}')[0]
    assert '"county_code"' in snap, "statewide snapshot must carry county_code"


def test_county_filter_selects_only_that_county():
    a = Args(); a.counties = {"48113"}
    sweep = {"stations": {
        "1": station(current="CRITICAL", county="48113"),
        "2": station(current="CRITICAL", county="48201"),
    }}
    got = d.candidates(sweep, a, HIGH)
    assert [c["station_id"] for c in got] == ["1"]


# ── state persistence ─────────────────────────────────────────────

def test_state_round_trips(tmp_path):
    p = tmp_path / "state.json"
    d.save_state(p, {"episodes": {"1": episode()}, "version": 1})
    assert d.load_state(p)["episodes"]["1"]["severity"] == "HIGH"


def test_state_is_written_atomically(tmp_path):
    """A kill mid-write must not leave a truncated state file behind."""
    p = tmp_path / "state.json"
    d.save_state(p, {"episodes": {}, "version": 1})
    assert not list(tmp_path.glob("*.tmp"))


def test_corrupt_state_starts_fresh_rather_than_crashing(tmp_path):
    """
    Re-alerting open episodes once is noisy but safe. Refusing to run because
    a state file is corrupt means not warning at all, which is not.
    """
    p = tmp_path / "state.json"
    p.write_text("{ this is not json")
    assert d.load_state(p) == {"episodes": {}, "version": 1}


def test_missing_state_is_not_an_error(tmp_path):
    assert d.load_state(tmp_path / "nope.json")["episodes"] == {}


# ── message construction ──────────────────────────────────────────

def test_limited_horizon_alerts_say_so_in_the_message():
    e = d.build_event("NEW", "1", {"station_name": "White Rk Ck"}, 6, "HIGH", 40.0,
                      {"status": "LIMITED"})
    assert "watch signal" in e["message"]


def test_low_confidence_critical_is_marked_not_hidden():
    e = d.build_event("NEW", "1", {"station_name": "Cedar Bayou"}, 1, "CRITICAL",
                      10.0, {}, low_confidence=True)
    assert e["low_confidence"] is True
    assert "uncertain in magnitude, not in direction" in e["message"]


def test_event_carries_the_em_payload():
    """A CAD/EOC ingests this and nothing else."""
    detail = {"station_name": "X", "emergency_services_payload": {"schema_version": "TX-FloodForecast-1.0"}}
    e = d.build_event("NEW", "1", detail, 1, "HIGH", 80.0, {})
    assert e["payload"]["schema_version"] == "TX-FloodForecast-1.0"


def test_audit_sink_appends_one_json_object_per_line(tmp_path):
    log = tmp_path / "alerts.jsonl"
    for i in range(3):
        d.sink_audit({"kind": "NEW", "n": i}, log)
    lines = log.read_text().strip().splitlines()
    assert len(lines) == 3
    assert [json.loads(x)["n"] for x in lines] == [0, 1, 2]


# ── a county that was not checked is not a quiet county ───────────

def test_an_unpolled_county_does_not_count_toward_all_clear():
    """
    Regression, found live: Harris County (55 gauges) timed out against the
    original 30s limit, the dispatcher reported "0 stations at/above HIGH" and
    exited 0. Two of those in a row would have declared an active CRITICAL
    episode over because the network was slow.
    """
    ep = episode()
    ep["county"] = "48201"
    assert d.was_checked(ep, {"48113"}) is False       # Harris not polled
    assert d.was_checked(ep, {"48201", "48113"}) is True


def test_statewide_mode_treats_everything_as_checked():
    """None means the sweep covered every station, so clears are legitimate."""
    assert d.was_checked(episode(), None) is True


def test_an_episode_with_no_recorded_county_is_not_cleared_by_a_county_poll():
    """State written before counties were recorded must fail safe, not clear."""
    assert d.was_checked(episode(), {"48113"}) is False


# ── exit codes are the operator's only signal ─────────────────────

def test_exit_codes_are_distinct_and_documented():
    """
    Every non-zero exit means alerts are not being delivered, and cron is the
    only thing watching. 2 unreachable API, 3 stale sweep, 4 empty county
    filter, 5 bad flags, 6 a county that could not be polled.
    """
    src = (__import__("pathlib").Path("scripts/33_alert_dispatcher.py")).read_text()
    for code in ("return 2", "return 3", "return 4", "return 5", "return 6", "return 7"):
        assert code in src, f"missing {code}"
    doc = (__import__("pathlib").Path("docs/alerting.md")).read_text()
    for code in ("2", "3", "4", "6", "7"):
        assert code in doc


# ── confirmation of long-horizon NEW calls ───────────────────────────

CT0 = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
C_HIGH, C_CRIT = d.SEV_CODE["HIGH"], d.SEV_CODE["CRITICAL"]


def _pending(minutes_ago):
    return {"first_seen_utc": (CT0 - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")}


def test_confirmation_off_pages_on_first_sight():
    assert d.confirmed(None, C_HIGH, 6, CT0, 0, 4)


def test_long_horizon_high_waits_until_it_has_held():
    assert not d.confirmed(None, C_HIGH, 6, CT0, 60, 4)            # first sighting
    assert not d.confirmed(_pending(30), C_HIGH, 6, CT0, 60, 4)    # held 30 of 60 min
    assert d.confirmed(_pending(60), C_HIGH, 6, CT0, 60, 4)        # held long enough


def test_critical_and_short_horizons_are_never_delayed():
    # CRITICAL is never suppressed by the confidence floor; it is never delayed either
    assert d.confirmed(None, C_CRIT, 6, CT0, 60, 4)
    # a T+1h call is imminent: waiting an hour would spend its whole lead
    assert d.confirmed(None, C_HIGH, 1, CT0, 60, 4)
    assert d.confirmed(None, C_HIGH, 3, CT0, 60, 4)
    assert not d.confirmed(None, C_HIGH, 4, CT0, 60, 4)


def test_unreadable_pending_timestamp_pages_rather_than_goes_quiet():
    assert d.confirmed({"first_seen_utc": "garbage"}, C_HIGH, 6, CT0, 60, 4)


# ── probability alerting (default) ───────────────────────────────────

def test_probability_mode_pages_on_the_chance_of_each_stage(monkeypatch):
    monkeypatch.setattr(d, "ALERT_TAU", 0.20)
    H, C, M = d.SEV_CODE["HIGH"], d.SEV_CODE["CRITICAL"], d.SEV_CODE["MODERATE"]
    assert d._code_for_hour(0, 0.25, 0.01) == H        # 25% chance of moderate -> page
    assert d._code_for_hour(0, 0.60, 0.30) == C        # 30% chance of major -> CRITICAL
    assert d._code_for_hour(4, 0.10, 0.05) == M        # median says CRITICAL, chance low -> no page
    assert d._code_for_hour(1, 0.19, None) == 1


def test_probability_mode_reads_both_api_shapes(monkeypatch):
    monkeypatch.setattr(d, "ALERT_TAU", 0.20)
    snapshot = {"hourly": [{"h": 1, "severity_code": 0, "p_mod": 0.05, "p_maj": 0.0},
                           {"h": 3, "severity_code": 1, "p_mod": 0.35, "p_maj": 0.02}]}
    full = {"hourly_forecast": [{"horizon_hours": 3, "severity_code": 1,
                                 "flood_probability": {"moderate": 0.35, "major": 0.02}}]}
    assert dict(d.hourly_codes(snapshot)) == {1: 0, 3: d.SEV_CODE["HIGH"]}
    assert dict(d.hourly_codes(full)) == {3: d.SEV_CODE["HIGH"]}
    h, peak = d.triggering_horizon(snapshot, d.SEV_CODE["HIGH"], 6)
    assert (h, peak) == (3, d.SEV_CODE["HIGH"])


def test_missing_probabilities_fall_back_to_severity_not_silence(monkeypatch):
    """An older API, or the heuristic path, sends no probabilities."""
    monkeypatch.setattr(d, "ALERT_TAU", 0.20)
    st = {"hourly": [{"h": 2, "severity_code": d.SEV_CODE["CRITICAL"]}]}
    assert dict(d.hourly_codes(st)) == {2: d.SEV_CODE["CRITICAL"]}


def test_severity_mode_ignores_probabilities(monkeypatch):
    monkeypatch.setattr(d, "ALERT_TAU", None)
    st = {"hourly": [{"h": 2, "severity_code": 1, "p_mod": 0.9, "p_maj": 0.9}]}
    assert dict(d.hourly_codes(st)) == {2: 1}


def test_a_probability_page_leads_with_the_probability():
    e = d.build_event("NEW", "08041788", {"station_name": "Bairds Bayou"}, 6, "HIGH",
                      40.0, {}, probability=34.0)
    assert e["message"].startswith("34% chance of moderate flooding 6 h after the latest reading at Bairds Bayou")
    assert e["flood_probability_pct"] == 34.0
    crit = d.build_event("NEW", "x", {"station_name": "X"}, 3, "CRITICAL", 40.0, {}, probability=22.0)
    assert "major flooding" in crit["message"]
    # a flood already under way is reported as such, not as a probability
    now = d.build_event("NEW", "x", {"station_name": "X"}, 0, "HIGH", 90.0, {}, probability=None)
    assert "flooding forecast now" in now["message"]


def test_a_page_from_a_stale_or_dark_gauge_says_so():
    """Probability pages skip the confidence floor that capped stale gauges."""
    stale = {"station_name": "X", "data_quality": {"status": "STALE", "reading_age_minutes": 190}}
    e = d.build_event("NEW", "x", stale, 3, "HIGH", 50.0, {}, probability=30.0)
    assert "STALE" in e["message"] and "190 min" in e["message"]
    dark = {"station_name": "X", "data_quality": {"status": "OUTAGE", "gauge_dark_while_rising": True}}
    e = d.build_event("NEW", "x", dark, 3, "HIGH", 50.0, {}, probability=30.0)
    assert "stopped reporting while the river was rising" in e["message"]
    ok = {"station_name": "X", "data_quality": {"status": "OK"}}
    assert "NOTE" not in d.build_event("NEW", "x", ok, 3, "HIGH", 50.0, {}, probability=30.0)["message"]


# ─── Upstream flood wave (§5q, Kerr County 2025) ─────────────────────────────

from types import SimpleNamespace

WAVE = {"upstream_id": "08165500", "upstream_name": "Guadalupe Rv at Hunt, TX",
        "height_ft": 25.9, "moderate_stage_ft": 12.0, "rise_3h_ft": 17.9, "est_travel_h": 7.0}


def _quiet_station(wave=None):
    return {"threshold_confidence": "official", "county_code": "48265",
            "current_severity": "NONE", "upstream_wave": wave,
            "hourly": [{"h": h, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0} for h in range(1, 7)]}


def _args(**kw):
    base = dict(official_only=True, counties=set(), max_horizon=6, upstream_wave=False)
    return SimpleNamespace(**{**base, **kw})


def test_an_upstream_wave_pages_only_when_switched_on():
    sweep = {"stations": {"08166200": _quiet_station(WAVE)}}
    assert d.candidates(sweep, _args(), d.SEV_CODE["HIGH"]) == []
    got = d.candidates(sweep, _args(upstream_wave=True), d.SEV_CODE["HIGH"])
    assert len(got) == 1 and got[0]["upstream_wave"] == WAVE
    assert got[0]["peak_code"] == d.SEV_CODE["HIGH"] and got[0]["horizon"] == 1


def test_no_wave_no_page_and_a_forecast_trip_is_not_relabelled():
    assert d.candidates({"stations": {"x": _quiet_station()}}, _args(upstream_wave=True),
                        d.SEV_CODE["HIGH"]) == []
    st = _quiet_station(WAVE)
    st["hourly"][1].update(severity_code=3, p_mod=0.6)
    got = d.candidates({"stations": {"x": st}}, _args(upstream_wave=True), d.SEV_CODE["HIGH"])
    assert got[0]["upstream_wave"] is None          # its own forecast tripped first


def test_an_upstream_wave_page_says_what_was_seen_upstream():
    ev = d.build_event("NEW", "08166200", {"station_name": "Guadalupe Rv at Kerrville, TX"},
                       1, "HIGH", None, {}, upstream=WAVE)
    assert ev["trigger"] == "upstream_wave"
    assert "Hunt" in ev["message"] and "17.9 ft in 3 h" in ev["message"]
    assert "chance" not in ev["message"]            # no probability the model never gave


# ─── Delivery failures (found live 2026-10-07: disk full mid-cycle) ──────────

def _dargs(tmp_path, **kw):
    base = dict(stdout=False, dry_run=False, webhook="", email="",
                audit_log=str(tmp_path / "alerts.jsonl"))
    return SimpleNamespace(**{**base, **kw})


EV = {"kind": "NEW", "station_id": "x", "severity": "HIGH", "message": "m"}


def test_the_page_goes_out_before_the_audit_write(tmp_path, monkeypatch):
    """A full disk must not stop the webhook from firing."""
    calls = []
    monkeypatch.setattr(d, "sink_webhook", lambda e, u: calls.append("webhook") or True)
    def full_disk(e, p):
        calls.append("audit")
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(d, "sink_audit", full_disk)
    delivered, recorded = d.dispatch(EV, _dargs(tmp_path, webhook="http://hook"))
    assert calls == ["webhook", "audit"]
    assert delivered is True and recorded is False


def test_a_dead_webhook_is_not_delivered(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "sink_webhook", lambda e, u: False)
    delivered, recorded = d.dispatch(EV, _dargs(tmp_path, webhook="http://hook"))
    assert delivered is False and recorded is True


def test_with_no_sink_the_audit_log_is_the_delivery(tmp_path, monkeypatch):
    assert d.dispatch(EV, _dargs(tmp_path)) == (True, True)
    monkeypatch.setattr(d, "sink_audit", lambda e, p: (_ for _ in ()).throw(OSError(28, "full")))
    assert d.dispatch(EV, _dargs(tmp_path)) == (False, False)


def _run_main(tmp_path, monkeypatch, *extra):
    st = _quiet_station()
    st["hourly"][0].update(severity_code=3, p_mod=0.6)
    sweep = {"age_seconds": 60, "station_count": 1, "stations": {"08057000": st}}
    monkeypatch.setattr(d, "get_json", lambda path, timeout=None: sweep)
    monkeypatch.setattr(d, "enrich", lambda sid: {"station_name": "Trinity Rv at Dallas",
                                                  "hourly": st["hourly"]})
    monkeypatch.setattr("sys.argv", ["33", "--confirm-minutes", "0", "--short-hold-minutes", "0",
                                     "--state", str(tmp_path / "state.json"),
                                     "--audit-log", str(tmp_path / "alerts.jsonl"), *extra])
    rc = d.main()
    return rc, d.load_state(tmp_path / "state.json")


def test_a_page_that_reached_nobody_is_retried_next_cycle(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "sink_webhook", lambda e, u: False)
    rc, state = _run_main(tmp_path, monkeypatch, "--webhook", "http://hook")
    assert rc == 7
    assert "08057000" not in state["episodes"]      # not marked notified
    sent = []
    monkeypatch.setattr(d, "sink_webhook", lambda e, u: sent.append(e["kind"]) or True)
    rc, state = _run_main(tmp_path, monkeypatch, "--webhook", "http://hook")
    assert rc == 0 and sent == ["NEW"]
    assert state["episodes"]["08057000"]["notify_count"] == 1


def test_a_full_disk_still_pages_and_exits_seven(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(d, "sink_webhook", lambda e, u: sent.append(e["kind"]) or True)
    def full_disk(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(d, "sink_audit", full_disk)
    monkeypatch.setattr(d, "save_state", full_disk)
    rc, _ = _run_main(tmp_path, monkeypatch, "--webhook", "http://hook")
    assert sent == ["NEW"] and rc == 7


# ─── What a probability page quotes (found live 2026-10-09) ──────────────────

def _fresh(pmod, pmaj):
    return {"station_name": "Clarks Ck", "current_severity": "NONE",
            "hourly_forecast": [{"horizon_hours": h + 1, "severity_code": 0,
                                 "flood_probability": {"moderate": a, "major": b}}
                                for h, (a, b) in enumerate(zip(pmod, pmaj))]}


def test_a_critical_page_quotes_the_hour_major_crossed(monkeypatch):
    """Moderate crosses at 2h, major at 4h: the CRITICAL page must say 4h,
    not 'N% chance of major flooding in 2h' with N below the threshold."""
    monkeypatch.setattr(d, "ALERT_TAU", 0.20)
    det = _fresh([0.1, 0.3, 0.5, 0.7, 0.8, 0.8], [0.0, 0.05, 0.1, 0.25, 0.4, 0.5])
    h, peak = d.triggering_horizon(det, d.SEV_CODE["HIGH"], 6)
    assert (h, d.SEVERITY_ORDER[peak]) == (2, "CRITICAL")
    assert d.alert_probability(det, h, "CRITICAL") == (25.0, 4)
    assert d.alert_probability(det, h, "HIGH") == (30.0, 2)


def _main_with(tmp_path, monkeypatch, fresh):
    st = _quiet_station()
    st["hourly"][2].update(severity_code=3, p_mod=0.5)       # snapshot trips at 3h
    sweep = {"age_seconds": 60, "station_count": 1, "stations": {"08163720": st}}
    monkeypatch.setattr(d, "get_json", lambda path, timeout=None: sweep)
    monkeypatch.setattr(d, "enrich", lambda sid: fresh)
    sent = []
    monkeypatch.setattr(d, "sink_audit", lambda e, p: sent.append(e))
    monkeypatch.setattr("sys.argv", ["33", "--confirm-minutes", "0", "--short-hold-minutes", "0",
                                     "--state", str(tmp_path / "s.json"),
                                     "--audit-log", str(tmp_path / "a.jsonl")])
    return d.main(), sent


def test_the_fresh_forecast_decides_and_the_page_never_quotes_below_threshold(tmp_path, monkeypatch):
    rc, sent = _main_with(tmp_path, monkeypatch, _fresh([0.0] * 6, [0.0] * 6))
    assert rc == 0 and sent == []                        # receded since the snapshot
    rc, sent = _main_with(tmp_path, monkeypatch, _fresh([0, 0, 0, 0.3, 0.4, 0.4], [0] * 6))
    assert len(sent) == 1 and sent[0]["flood_probability_pct"] == 30.0
    assert "4 h after the latest reading" in sent[0]["message"]   # the fresh trip hour


def test_a_failed_detail_fetch_pages_from_the_snapshot_rather_than_dropping(tmp_path, monkeypatch):
    rc, sent = _main_with(tmp_path, monkeypatch, None)
    assert rc == 0 and len(sent) == 1
    assert sent[0]["kind"] == "NEW" and sent[0]["flood_probability_pct"] == 50.0


def test_upstream_wave_paging_is_on_by_default(tmp_path, monkeypatch):
    """Since 2026-10-10 (§5q): a quiet gauge with a flood wave above it pages
    with no flag, and --no-upstream-wave restores forecast-only paging."""
    sweep = {"age_seconds": 60, "station_count": 1,
             "stations": {"08166200": _quiet_station(WAVE)}}
    monkeypatch.setattr(d, "get_json", lambda path, timeout=None: sweep)
    monkeypatch.setattr(d, "enrich", lambda sid: {"station_name": "Guadalupe Rv at Kerrville, TX",
                                                  **_quiet_station(WAVE)})
    for extra, expect in (([], 1), (["--no-upstream-wave"], 0)):
        sent = []
        monkeypatch.setattr(d, "sink_audit", lambda e, p: sent.append(e))
        monkeypatch.setattr("sys.argv", ["33", "--confirm-minutes", "0",
                                         "--state", str(tmp_path / f"s{expect}.json"),
                                         "--audit-log", str(tmp_path / "a.jsonl"), *extra])
        assert d.main() == 0
        assert len(sent) == expect
        if expect:
            assert sent[0]["trigger"] == "upstream_wave" and "Hunt" in sent[0]["message"]


# ── reliable-horizon gate (docs §5t) ───────────────────────────────

def _late_only(cap):
    """A gauge whose 20% chance of moderate flooding appears only at +5/+6 h."""
    return {"current_severity": "NONE", "threshold_confidence": "official",
            "county_code": "48113", "max_reliable_horizon_h": cap,
            "hourly": [{"h": h, "severity_code": 0, "p_mod": 0.3 if h >= 5 else 0.01, "p_maj": 0.0}
                       for h in range(1, 7)]}


def test_no_page_from_beyond_the_gauges_reliable_horizon(monkeypatch):
    monkeypatch.setattr(d, "ALERT_TAU", 0.20)
    a = _args(alert_on="probability", reliable_horizon_gate=True)
    assert d.candidates({"stations": {"x": _late_only(4)}}, a, d.SEV_CODE["HIGH"]) == []
    # a gauge whose floods can be seen six hours out is untouched
    assert len(d.candidates({"stations": {"x": _late_only(6)}}, a, d.SEV_CODE["HIGH"])) == 1
    # no profile -> the full window, as before
    assert len(d.candidates({"stations": {"x": _late_only(None)}}, a, d.SEV_CODE["HIGH"])) == 1


def test_reliable_horizon_gate_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(d, "ALERT_TAU", 0.20)
    a = _args(alert_on="probability", reliable_horizon_gate=False)
    assert len(d.candidates({"stations": {"x": _late_only(4)}}, a, d.SEV_CODE["HIGH"])) == 1


def test_the_gate_never_holds_back_a_river_already_in_flood(monkeypatch):
    monkeypatch.setattr(d, "ALERT_TAU", 0.20)
    st = {**_late_only(1), "current_severity": "HIGH"}
    a = _args(alert_on="probability", reliable_horizon_gate=True)
    got = d.candidates({"stations": {"x": st}}, a, d.SEV_CODE["HIGH"])
    assert len(got) == 1 and got[0]["horizon"] == 0


def test_a_page_says_when_not_just_in_how_many_hours():
    detail = {"station_name": "X", "hourly_forecast": [{"horizon_hours": 3, "valid_time": "2026-10-14T23:15:00Z"}]}
    e = d.build_event("NEW", "x", detail, 3, "HIGH", 50.0, {}, probability=30.0)
    assert "by 6:15 PM CDT (23:15 UTC, 3 h after the latest reading)" in e["message"]


def test_test_page_goes_through_the_configured_sink_and_is_audited(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(d, "sink_webhook", lambda e, url: sent.append((e["kind"], url)) or True)
    monkeypatch.setattr("sys.argv", ["33", "--test-page", "--webhook", "https://hook.test/x",
                                     "--audit-log", str(tmp_path / "a.jsonl"), "--state", str(tmp_path / "s.json")])
    assert d.main() == 0
    assert sent == [("TEST", "https://hook.test/x")]
    assert '"kind": "TEST"' in (tmp_path / "a.jsonl").read_text()
    assert not (tmp_path / "s.json").exists()          # never touches alert state


def test_test_page_with_no_sink_says_nothing_was_sent(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOODWATCH_WEBHOOK", raising=False)
    monkeypatch.delenv("FLOODWATCH_ALERT_EMAIL", raising=False)
    monkeypatch.setattr("sys.argv", ["33", "--test-page", "--audit-log", str(tmp_path / "a.jsonl")])
    assert d.main() == 5


def test_page_times_follow_daylight_saving():
    assert d.local_time("2026-12-01T18:00:00Z") == "12:00 PM CST"
    assert d.local_time("2026-07-01T18:00:00Z") == "1:00 PM CDT"


def test_chat_webhooks_get_readable_text_and_cad_gets_the_full_event(monkeypatch):
    import json as _j
    e = d.build_event("NEW", "08057200", {"station_name": "White Rk Ck"}, 3, "HIGH", None, {}, probability=34.0)
    monkeypatch.setenv("FLOODWATCH_PUBLIC_URL", "https://flowwatch.example/")
    text = _j.loads(d.webhook_body(e, "text"))["text"]
    assert text.startswith("[NEW] HIGH (moderate flood) — White Rk Ck (08057200)")
    assert "34%" in text and "https://flowwatch.example/app/" in text and "localhost" not in text
    assert _j.loads(d.webhook_body(e, "json"))["kind"] == "NEW"


def test_short_hold_holds_only_short_forecast_calls():
    from types import SimpleNamespace
    a = SimpleNamespace(confirm_minutes=60, confirm_min_horizon=4, short_hold_minutes=15)
    c = {"peak_code": C_HIGH}
    assert not d.held_long_enough(None, c, 2, CT0, a)                      # first sight of a T+2h call
    assert d.held_long_enough(_pending(15), c, 2, CT0, a)                  # still there a poll later
    assert d.held_long_enough(None, c, 0, CT0, a)                          # already flooding: never held
    assert d.held_long_enough(None, {**c, "upstream_wave": {"x": 1}}, 1, CT0, a)   # wave: never held
    assert d.held_long_enough(None, {"peak_code": C_CRIT}, 2, CT0, a)      # CRITICAL: never held
    assert d.held_long_enough(None, c, 2, CT0, SimpleNamespace(confirm_minutes=60, confirm_min_horizon=4,
                                                               short_hold_minutes=0))   # off by default



def test_by_default_a_short_call_waits_one_poll(tmp_path, monkeypatch):
    """The shipped default (docs §5y): a T+1h call is held to the next poll."""
    st = _quiet_station()
    st["hourly"][0].update(severity_code=3, p_mod=0.6)
    sweep = {"age_seconds": 60, "station_count": 1, "stations": {"08057000": st}}
    monkeypatch.setattr(d, "get_json", lambda path, timeout=None: sweep)
    monkeypatch.setattr(d, "enrich", lambda sid: {"station_name": "Trinity Rv at Dallas", "hourly": st["hourly"]})
    monkeypatch.setattr("sys.argv", ["33", "--state", str(tmp_path / "state.json"),
                                     "--audit-log", str(tmp_path / "alerts.jsonl")])
    d.main()
    state = d.load_state(tmp_path / "state.json")
    assert "08057000" not in state["episodes"] and "08057000" in state.get("pending", {})


def test_a_page_carries_nws_river_forecast_when_there_is_one():
    ev = {"kind": "NEW", "severity": "HIGH", "station_name": "Pease Rv nr Vernon", "station_id": "07308200",
          "message": "m", "issued_utc": "2026-10-16T11:00:00Z",
          "nws_river_forecast": {"crest_ft": 17.0, "crest_utc": "2026-10-16T18:00:00Z",
                                 "crest_category": "moderate", "url": "https://water.noaa.gov/gauges/VERT2"}}
    t = d.human_text(ev)
    assert "NWS river forecast: crest 17.0 ft" in t and "(moderate)" in t and "VERT2" in t
    assert "NWS river forecast" not in d.human_text({**ev, "nws_river_forecast": None})
    steady = {**ev["nws_river_forecast"], "crest_ft": 3.3, "crest_category": "below action", "shape": "steady"}
    t = d.human_text({**ev, "nws_river_forecast": steady})
    assert "steady near 3.3 ft" in t and " at " not in t.split("NWS river forecast:")[1].split("—")[0]
    t = d.human_text({**ev, "nws_river_forecast": {**ev["nws_river_forecast"], "shape": "falling"}})
    assert "crested 17.0 ft" in t and "falling" in t


def test_email_tls_modes_match_office_relays(monkeypatch):
    import smtplib
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None): calls.append((type(self).__name__, host, port))
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): calls.append("starttls")
        def login(self, u, p): calls.append("login")
        def send_message(self, m): calls.append(("to", m["To"]))

    class FakeSSL(FakeSMTP):
        pass
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSSL)
    monkeypatch.setenv("FLOODWATCH_SMTP_HOST", "relay.example.gov")
    ev = {"kind": "TEST", "severity": "TEST", "station_name": "FlowWatch test page", "station_id": "TEST",
          "message": "m", "issued_utc": "x", "payload": {}}
    to = "a@example.gov, b@example.gov"
    for mode, expect in (("starttls", ["FakeSMTP", "starttls"]), ("ssl", ["FakeSSL"]), ("none", ["FakeSMTP"])):
        calls.clear()
        monkeypatch.setenv("FLOODWATCH_SMTP_TLS", mode)
        assert d.sink_email(ev, to)
        names = [c[0] if isinstance(c, tuple) and c[0] != "to" else c for c in calls if c != ("to", to)]
        assert names == expect, (mode, calls)
        assert ("to", to) in calls                                  # both recipients, one message


def test_an_upstream_wave_all_clear_waits_for_the_water():
    """Kerr 2025 rehearsal: the wave rule stopped at Kerrville's crest and
    Comfort was cleared 15 minutes before it flooded."""
    from datetime import timedelta
    ep = {"wave_seen_utc": "2026-01-01T12:00:00Z"}
    t = d.datetime(2026, 1, 1, 12, 0, tzinfo=d.timezone.utc)
    assert d.wave_still_travelling(ep, t + timedelta(hours=2, minutes=30), 6)
    assert not d.wave_still_travelling(ep, t + timedelta(hours=6, minutes=15), 6)
    assert not d.wave_still_travelling({"wave_seen_utc": None}, t, 6)          # forecast-only episode
    assert not d.wave_still_travelling(ep, t + timedelta(hours=1), 0)           # switched off


def test_county_mode_applies_the_reliable_horizon_gate_too(monkeypatch):
    """--counties (the Dallas pilot setup) once bypassed the gate the statewide path applies."""
    st = _quiet_station()
    st["hourly"][5].update(severity_code=3, p_mod=0.6)          # only T+6h trips
    st["max_reliable_horizon_h"] = 4                             # this gauge is reliable to +4 h
    st["station_id"] = "08057000"
    monkeypatch.setattr(d, "get_json", lambda path, timeout=None: {"stations": [st]})
    monkeypatch.setattr(d, "ALERT_TAU", 0.20)
    a = _args(counties={"48113"}, timeout_s=5, alert_on="probability", reliable_horizon_gate=True)
    out, polled, failed = d.collect_direct(a, d.SEV_CODE["HIGH"])
    assert out == [] and polled == {"48113"}
    out, _, _ = d.collect_direct(_args(counties={"48113"}, timeout_s=5, alert_on="probability",
                                       reliable_horizon_gate=False), d.SEV_CODE["HIGH"])
    assert len(out) == 1                                          # without the gate it would page


def test_no_all_clear_while_the_river_is_still_out_of_its_banks():
    assert d.still_out_of_banks({"current_severity": "MODERATE"})       # minor flooding
    assert d.still_out_of_banks({"current_severity": "HIGH"})
    assert not d.still_out_of_banks({"current_severity": "LOW"})        # action stage: may clear
    assert not d.still_out_of_banks({})                                 # unknown: do not hold


def test_a_river_flipping_at_the_major_stage_escalates_once():
    """Lower Trinity May 2024 rehearsal: 8 ESCALATIONs a gauge from HIGH <-> CRITICAL flips."""
    ep = episode("CRITICAL")
    ep["severity"] = "HIGH"                      # a reminder at HIGH reset the latest level
    assert d.decide(ep, CRIT, T0 + timedelta(minutes=15), 6.0) == "SILENT"


def test_reminders_go_daily_after_the_first_day():
    ep = episode()
    day2 = T0 + timedelta(hours=30)
    ep["last_notified_utc"] = d.iso(day2 - timedelta(hours=7))
    assert d.decide(ep, HIGH, day2, 6.0) == "SILENT"           # 7 h since the last: not yet, after day 1
    ep["last_notified_utc"] = d.iso(day2 - timedelta(hours=24))
    assert d.decide(ep, HIGH, day2, 6.0) == "REMINDER"


def test_pages_about_a_river_already_in_flood_say_what_it_reads():
    det = {"station_name": "Guadalupe Rv at Hunt, TX", "current_height_ft": 13.03,
           "moderate_stage_ft": 12.0, "major_stage_ft": 20.0, "minor_stage_ft": 10.0}
    e = d.build_event("NEW", "08165500", det, 0, "HIGH", 96.0, {})
    assert e["message"] == "Guadalupe Rv at Hunt, TX is in moderate flooding now: 13.0 ft (moderate stage 12.0 ft)."
    e = d.build_event("ESCALATION", "08165500", {**det, "current_height_ft": 21.4}, 0, "CRITICAL", 50.0, {})
    assert "now in major flooding: 21.4 ft (major stage 20.0 ft)" in e["message"]
    e = d.build_event("REMINDER", "08165500", det, 0, "HIGH", 96.0, {})
    assert e["message"].startswith("Still a moderate-flood alert at Guadalupe Rv at Hunt, TX") and "13.0 ft" in e["message"]
    e = d.build_event("ALL_CLEAR", "08165500", {**det, "current_height_ft": 8.2}, 0, "HIGH", None, {})
    assert "below its minor flood stage (10.0 ft)" in e["message"]


def test_a_page_never_says_a_river_is_in_major_flooding_before_it_is():
    det = {"station_name": "Hunt", "current_height_ft": 18.4, "current_severity": "HIGH",
           "moderate_stage_ft": 12.0, "major_stage_ft": 22.0}
    m = d.build_event("ESCALATION", "x", det, 0, "CRITICAL", 50.0, {}, probability=50.0)["message"]
    assert "now in major flooding" not in m
    assert m == "Hunt is in moderate flooding at 18.4 ft and now forecast to reach major flooding (major stage 22.0 ft): 50% chance."


def test_a_whole_flood_through_main_pages_like_the_rehearsals(tmp_path, monkeypatch):
    """
    The real main() over a scripted three-day flood, every 15 min: a rise, a
    river flipping at its major stage, a long plateau, a recession that sits
    in minor flooding, then quiet. Pins the dress-rehearsal fixes (scripts/83):
    one escalation, daily reminders after day 1, no all-clear while out of
    banks, the all-clear after 2 h of quiet.
    """
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc)
    sent = []
    monkeypatch.setattr(d, "sink_audit", lambda e, p: sent.append(e))
    state = {"t": t0}

    def scene(t):
        h = (t - t0).total_seconds() / 3600
        if h < 2:
            return "NONE", 0.0, 0.0, 5.0
        if h < 4:
            return "LOW", 0.6, 0.0, 9.0           # forecast: moderate likely
        if h < 60:                                 # in flood; major chance flips every hour
            return "HIGH", 0.9, (0.6 if int(h) % 2 else 0.1), 14.0
        if h < 64:
            return "MODERATE", 0.05, 0.0, 11.0    # receding, still in minor flooding
        return "NONE", 0.0, 0.0, 6.0

    def station(t):
        cur, p_mod, p_maj, ft = scene(t)
        return {"station_id": "08057000", "station_name": "Test Rv", "threshold_confidence": "official",
                "county_code": "48113", "current_severity": cur, "current_height_ft": ft,
                "moderate_stage_ft": 12.0, "major_stage_ft": 16.0, "minor_stage_ft": 10.0,
                "max_reliable_horizon_h": 6, "upstream_wave": None,
                "hourly": [{"h": k, "severity_code": 0, "p_mod": p_mod, "p_maj": p_maj} for k in range(1, 7)],
                "hourly_forecast": [{"horizon_hours": k, "severity_code": 0,
                                     "flood_probability": {"moderate": p_mod, "major": p_maj},
                                     "valid_time": (t + timedelta(hours=k)).strftime("%Y-%m-%dT%H:%M:%SZ")}
                                    for k in range(1, 7)]}

    def get_json(path, timeout=None):
        st = station(state["t"])
        if path.startswith("/forecast/statewide"):
            return {"age_seconds": 60, "station_count": 1, "stations": {"08057000": st}}
        return st
    monkeypatch.setattr(d, "get_json", get_json)
    t = t0
    while t <= t0 + timedelta(hours=70):
        state["t"] = t
        monkeypatch.setattr(d, "utcnow", lambda now=t: now)
        monkeypatch.setattr("sys.argv", ["33", "--state", str(tmp_path / "s.json"),
                                         "--audit-log", str(tmp_path / "a.jsonl")])
        assert d.main() == 0
        t += timedelta(minutes=15)
    kinds = [e["kind"] for e in sent]
    assert kinds[0] == "NEW" and kinds.count("NEW") == 1
    assert kinds.count("ESCALATION") == 1                     # not one per HIGH<->CRITICAL flip
    assert kinds.count("ALL_CLEAR") == 1 and kinds[-1] == "ALL_CLEAR"
    clear = next(e for e in sent if e["kind"] == "ALL_CLEAR")
    # quiet since hour 60, but the river sat in minor flooding until hour 64:
    # the all-clear waits for it, then goes at once (the 2 h of quiet are done)
    assert clear["issued_utc"] == (t0 + timedelta(hours=64)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert 3 <= kinds.count("REMINDER") <= 7                  # 6-hourly on day 1, then daily


def test_no_all_clear_from_a_dark_gauge(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    sent = []
    monkeypatch.setattr(d, "sink_audit", lambda e, p: sent.append(e))
    ep = {"severity": "HIGH", "peak_severity": "HIGH", "started_utc": d.iso(t0), "last_seen_utc": d.iso(t0),
          "last_notified_utc": d.iso(t0), "notify_count": 1, "quiet_polls": 20, "county": "48113"}
    d.save_state(tmp_path / "s.json", {"episodes": {"08074000": ep}, "pending": {}})
    quiet = {"station_id": "08074000", "threshold_confidence": "official", "county_code": "48113",
             "current_severity": "LOW", "hourly": [{"h": 1, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0}]}
    for status, expect in (("OUTAGE", []), ("OK", ["ALL_CLEAR"])):
        detail = {**quiet, "station_name": "Buffalo Bayou", "data_quality": {"status": status}}
        monkeypatch.setattr(d, "get_json", lambda path, timeout=None: (
            {"age_seconds": 60, "station_count": 1, "stations": {"08074000": quiet}}
            if path.startswith("/forecast/statewide") else detail))
        monkeypatch.setattr(d, "utcnow", lambda: t0 + timedelta(hours=6))
        monkeypatch.setattr("sys.argv", ["33", "--state", str(tmp_path / "s.json"), "--audit-log", str(tmp_path / "a.jsonl")])
        sent.clear()
        assert d.main() == 0
        assert [e["kind"] for e in sent] == expect, status


def _dark_run(tmp_path, monkeypatch, stations, t, extra=(), detail=None, rc=0):
    sent = []
    monkeypatch.setattr(d, "sink_audit", lambda e, p: sent.append(e))

    def fake(path, timeout=None):
        if path.startswith("/forecast/statewide"):
            return {"age_seconds": 60, "station_count": len(stations), "stations": stations}
        if path.startswith("/counties/"):
            return {"stations": [{"station_id": k, **v} for k, v in stations.items()]}
        sid = path.split("/")[2].split("?")[0]
        return detail or {**stations[sid], "station_id": sid, "station_name": "Buffalo Bayou at Houston"}
    monkeypatch.setattr(d, "get_json", fake)
    monkeypatch.setattr(d, "utcnow", lambda: t)
    monkeypatch.setattr("sys.argv", ["33", "--state", str(tmp_path / "s.json"),
                                     "--audit-log", str(tmp_path / "a.jsonl"), *extra])
    assert d.main() == rc
    return [e["kind"] for e in sent], sent


def test_gauge_dark_at_action_stage_notifies_once_per_outage(tmp_path, monkeypatch):
    """Harvey rehearsal: Buffalo Bayou went dark with no episode open and rose unseen."""
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2017, 8, 27, tzinfo=timezone.utc)
    quiet = [{"h": 1, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0}]
    st = {"threshold_confidence": "official", "county_code": "48201", "current_severity": "LOW",
          "current_height_ft": 27.7, "hourly": quiet}
    dark = {"08074000": {**st, "data_status": "OUTAGE"}}
    back = {"08074000": {**st, "data_status": "OK"}}
    kinds, sent = _dark_run(tmp_path, monkeypatch, dark, t0)
    assert kinds == ["GAUGE_DARK"]
    assert "27.7 ft" in sent[0]["message"] and "cannot see this river" in sent[0]["message"]
    assert d.human_text(sent[0]).startswith("[GAUGE NOT REPORTING] Buffalo Bayou")
    assert _dark_run(tmp_path, monkeypatch, dark, t0 + timedelta(minutes=15))[0] == []      # once per outage
    assert _dark_run(tmp_path, monkeypatch, back, t0 + timedelta(minutes=30))[0] == []      # back: silent
    assert _dark_run(tmp_path, monkeypatch, dark, t0 + timedelta(minutes=45))[0] == ["GAUGE_DARK"]  # new outage


def test_gauge_dark_is_narrow(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    t0 = datetime(2017, 8, 27, tzinfo=timezone.utc)
    quiet = [{"h": 1, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0}]
    base = {"threshold_confidence": "official", "county_code": "48201", "current_severity": "LOW",
            "current_height_ft": 27.7, "hourly": quiet, "data_status": "STALE"}
    cases = {
        "below action": {**base, "current_severity": "NONE"},
        "estimated stage": {**base, "threshold_confidence": "estimated"},
        "reporting": {**base, "data_status": "DEGRADED"},
    }
    for label, st in cases.items():
        (tmp_path / "s.json").unlink(missing_ok=True)
        assert _dark_run(tmp_path, monkeypatch, {"08074000": st}, t0)[0] == [], label
    (tmp_path / "s.json").unlink(missing_ok=True)
    assert _dark_run(tmp_path, monkeypatch, {"08074000": base}, t0, ["--no-dark-gauge-notice"])[0] == []


def test_gauge_dark_not_sent_while_an_episode_is_open(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    t0 = datetime(2017, 8, 27, tzinfo=timezone.utc)
    ep = {"severity": "HIGH", "peak_severity": "HIGH", "started_utc": d.iso(t0), "last_seen_utc": d.iso(t0),
          "last_notified_utc": d.iso(t0), "notify_count": 1, "quiet_polls": 0, "county": "48201"}
    d.save_state(tmp_path / "s.json", {"episodes": {"08074000": ep}, "pending": {}})
    st = {"threshold_confidence": "official", "county_code": "48201", "current_severity": "HIGH",
          "current_height_ft": 38.0, "data_status": "OUTAGE",
          "hourly": [{"h": 1, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0}]}
    kinds, _ = _dark_run(tmp_path, monkeypatch, {"08074000": st}, t0)
    assert "GAUGE_DARK" not in kinds


def test_gauge_dark_in_county_mode(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    t0 = datetime(2017, 8, 27, tzinfo=timezone.utc)
    st = {"threshold_confidence": "official", "county_code": "48201", "current_severity": "MODERATE",
          "current_height_ft": 30.1, "data_quality": {"status": "OUTAGE"},
          "hourly_forecast": [{"horizon_hours": 1, "severity_code": 0,
                               "flood_probability": {"moderate": 0.0, "major": 0.0}}]}
    kinds, sent = _dark_run(tmp_path, monkeypatch, {"08074000": st}, t0, ["--counties", "48201"])
    assert kinds == ["GAUGE_DARK"] and "in minor flooding" in sent[0]["message"]
    (tmp_path / "s.json").unlink()
    assert _dark_run(tmp_path, monkeypatch, {"08074000": st}, t0, ["--counties", "48113"])[0] == []


# ── review fixes, 2026-10-18 ──────────────────────────────────

def _ep(t, county="48113", **kw):
    return {"severity": "HIGH", "peak_severity": "HIGH", "started_utc": d.iso(t), "last_seen_utc": d.iso(t),
            "last_notified_utc": d.iso(t), "notify_count": 1, "quiet_polls": 20, "county": county, **kw}


def test_no_all_clear_for_a_gauge_missing_from_the_feed(tmp_path, monkeypatch):
    """A USGS outage drops gauges from the API's response; absent is not quiet."""
    from datetime import datetime, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    d.save_state(tmp_path / "s.json", {"episodes": {"08057000": _ep(t0)}, "pending": {}})
    other = {"threshold_confidence": "official", "county_code": "48113", "current_severity": "NONE",
             "data_status": "OK", "hourly": [{"h": 1, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0}]}
    kinds, sent = _dark_run(tmp_path, monkeypatch, {"08057200": other}, t0, detail={})
    # no all-clear; one notice that the gauge left the feed (regression review)
    assert kinds == ["GAUGE_DARK"] and "dropped out of the live feed" in sent[0]["message"]
    assert "08057000" in d.load_state(tmp_path / "s.json")["episodes"]


def test_no_all_clear_without_a_fresh_forecast(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    d.save_state(tmp_path / "s.json", {"episodes": {"08057000": _ep(t0)}, "pending": {}})
    quiet = {"threshold_confidence": "official", "county_code": "48113", "current_severity": "NONE",
             "data_status": "OK", "hourly": [{"h": 1, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0}]}
    monkeypatch.setattr(d, "enrich", lambda sid: None)
    kinds, _ = _dark_run(tmp_path, monkeypatch, {"08057000": quiet}, t0)
    assert kinds == []


def test_empty_county_or_sweep_is_a_failure_not_a_quiet_night(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    d.save_state(tmp_path / "s.json", {"episodes": {"08057000": _ep(t0)}, "pending": {}})
    monkeypatch.setattr(d, "sink_audit", lambda e, p: None)
    monkeypatch.setattr(d, "utcnow", lambda: t0)
    for mode, rc in ((["--counties", "48113"], 6), ([], 3)):
        monkeypatch.setattr(d, "get_json", lambda path, timeout=None: (
            {"stations": []} if path.startswith("/counties/") else
            {"age_seconds": 60, "station_count": 0, "stations": {}}))
        monkeypatch.setattr("sys.argv", ["33", "--state", str(tmp_path / "s.json"),
                                         "--audit-log", str(tmp_path / "a.jsonl"), *mode])
        assert d.main() == rc, mode
        assert "08057000" in d.load_state(tmp_path / "s.json")["episodes"]


def test_a_failed_new_page_is_retried_without_restarting_its_hold(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    st = {"threshold_confidence": "official", "county_code": "48113", "current_severity": "LOW",
          "station_name": "Elm Fk", "data_status": "OK",
          "hourly": [{"h": 5, "severity_code": 3, "p_mod": 0.6, "p_maj": 0.0}]}
    ok = {"v": False}
    monkeypatch.setattr(d, "dispatch", lambda e, a: (ok["v"], True))
    for minutes, deliver in ((0, False), (60, False), (75, True)):
        ok["v"] = deliver
        _dark_run(tmp_path, monkeypatch, {"08055500": st}, t0 + timedelta(minutes=minutes),
                  rc=0 if deliver or minutes == 0 else 7)
        eps = d.load_state(tmp_path / "s.json")["episodes"]
        assert ("08055500" in eps) == deliver, minutes      # paged at the first good delivery
    assert d.load_state(tmp_path / "s.json")["pending"] == {}


def test_statewide_episode_clears_after_switching_to_county_mode(tmp_path, monkeypatch):
    """Episodes opened statewide carried county "" and never cleared in --counties mode."""
    from datetime import datetime, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    d.save_state(tmp_path / "s.json", {"episodes": {"08057000": _ep(t0, county="")}, "pending": {}})
    quiet = {"threshold_confidence": "official", "county_code": "48113", "current_severity": "NONE",
             "station_name": "Trinity Rv at Dallas", "data_quality": {"status": "OK"},
             "hourly_forecast": [{"horizon_hours": 1, "severity_code": 0,
                                  "flood_probability": {"moderate": 0.0, "major": 0.0}}]}
    kinds, _ = _dark_run(tmp_path, monkeypatch, {"08057000": quiet}, t0, ["--counties", "48113"])
    assert kinds == ["ALL_CLEAR"]


def test_statewide_candidates_record_their_county():
    import argparse
    args = argparse.Namespace(official_only=True, counties=set(), max_horizon=6, reliable_horizon_gate=True,
                              upstream_wave=False, alert_on="probability", min_probability=0.2)
    sweep = {"stations": {"08057000": {"threshold_confidence": "official", "county_code": "48113",
                                       "hourly": [{"h": 1, "severity_code": 3, "p_mod": 0.9, "p_maj": 0.0}]},
                          "08000001": {"threshold_confidence": "unrated", "county_code": "48113",
                                       "hourly": [{"h": 1, "severity_code": 4, "p_mod": 1.0, "p_maj": 1.0}]}}}
    args.official_only = False
    out = d.candidates(sweep, args, d.SEV_CODE["HIGH"])
    assert [c["station_id"] for c in out] == ["08057000"] and out[0]["county"] == "48113"


def test_gauge_dark_flapping_between_degraded_and_stale_is_one_outage(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    st = {"threshold_confidence": "official", "county_code": "48201", "current_severity": "LOW",
          "current_height_ft": 27.7, "hourly": [{"h": 1, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0}]}
    sent = []
    for i, status in enumerate(["STALE", "DEGRADED", "STALE", "DEGRADED", "STALE", "OK", "STALE"]):
        k, ev = _dark_run(tmp_path, monkeypatch, {"08074000": {**st, "data_status": status}},
                          t0 + timedelta(minutes=15 * i))
        sent += ev
    assert [e["kind"] for e in sent] == ["GAUGE_DARK", "GAUGE_DARK"]       # first outage, and after OK
    assert all(e["severity"] == "NONE" and e["gauge_severity"] == "LOW" for e in sent)


def test_network_oddities_do_not_crash_a_cycle(tmp_path, monkeypatch):
    import http.client
    monkeypatch.setattr(d, "get_json", lambda *a, **k: (_ for _ in ()).throw(http.client.IncompleteRead(b"")))
    assert d.enrich("08057000") is None
    assert d.sink_webhook({"kind": "NEW"}, "http://[bad") is False
    monkeypatch.setattr("sys.argv", ["33", "--state", str(tmp_path / "s.json"), "--webhook", "hooks.example.com/x"])
    assert d.main() == 5


def test_null_timestamps_in_state_do_not_crash():
    from datetime import datetime, timezone
    now = datetime(2026, 5, 1, tzinfo=timezone.utc)
    ep = {"severity": "HIGH", "peak_severity": "HIGH", "last_notified_utc": None, "started_utc": None}
    assert d.decide(ep, d.SEV_CODE["HIGH"], now, 6) == "REMINDER"


def test_a_gauge_the_api_could_not_forecast_gets_one_notice(tmp_path, monkeypatch):
    """Review 2026-10-18: errored gauges vanished from /counties/{fips}/forecast with no log."""
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    ok = {"station_id": "08057200", "threshold_confidence": "official", "county_code": "48113",
          "current_severity": "NONE", "data_quality": {"status": "OK"},
          "hourly_forecast": [{"horizon_hours": 1, "severity_code": 0,
                               "flood_probability": {"moderate": 0.0, "major": 0.0}}]}
    nf = {"station_id": "08057000", "station_name": "Trinity Rv at Dallas", "county_code": "48113",
          "threshold_confidence": "official", "current_height_ft": 31.2, "current_severity": "MODERATE",
          "reason": "ValueError: boom"}
    sent = []
    monkeypatch.setattr(d, "sink_audit", lambda e, p: sent.append(e))
    monkeypatch.setattr(d, "get_json", lambda path, timeout=None: (
        {"stations": [ok], "not_forecast": [nf]} if path.startswith("/counties/") else None))
    for i in range(2):
        monkeypatch.setattr(d, "utcnow", lambda i=i: t0 + timedelta(minutes=15 * i))
        monkeypatch.setattr("sys.argv", ["33", "--state", str(tmp_path / "s.json"),
                                         "--audit-log", str(tmp_path / "a.jsonl"), "--counties", "48113"])
        assert d.main() == 0
    assert [e["kind"] for e in sent] == ["GAUGE_DARK"]
    assert sent[0]["message"].startswith("FORECAST UNAVAILABLE: Trinity Rv at Dallas is in minor flooding at 31.2 ft")
    assert d.human_text(sent[0]).startswith("[FORECAST UNAVAILABLE] Trinity Rv at Dallas")


def test_a_bad_setting_refuses_to_run_rather_than_degrade(tmp_path, monkeypatch):
    """Deploy review: 'starttls   # note' meant plain SMTP with a login; 'text  # x' meant JSON to Slack."""
    base = ["33", "--state", str(tmp_path / "s.json"), "--audit-log", str(tmp_path / "a.jsonl")]
    monkeypatch.setenv("FLOODWATCH_WEBHOOK_FORMAT", "text   # chat")
    monkeypatch.setattr("sys.argv", base + ["--webhook", "https://hooks.example.com/x"])
    assert d.main() == 5
    monkeypatch.delenv("FLOODWATCH_WEBHOOK_FORMAT")
    monkeypatch.setenv("FLOODWATCH_SMTP_TLS", "starttls             # 587")
    monkeypatch.setattr("sys.argv", base + ["--email", "a@example.gov"])
    assert d.main() == 5


def test_an_absent_gauge_is_said_once_then_closed_so_its_next_flood_pages_new(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    d.save_state(tmp_path / "s.json", {"episodes": {"08057000": _ep(t0, station_name="Trinity Rv")}, "pending": {}})
    other = {"threshold_confidence": "official", "county_code": "48113", "current_severity": "NONE",
             "data_status": "OK", "hourly": [{"h": 1, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0}]}
    assert _dark_run(tmp_path, monkeypatch, {"08057200": other}, t0, detail={})[0] == ["GAUGE_DARK"]
    assert _dark_run(tmp_path, monkeypatch, {"08057200": other}, t0 + timedelta(hours=1), detail={})[0] == []
    _dark_run(tmp_path, monkeypatch, {"08057200": other}, t0 + timedelta(hours=49), detail={})
    assert "08057000" not in d.load_state(tmp_path / "s.json")["episodes"]
    flooding = {"threshold_confidence": "official", "county_code": "48113", "current_severity": "HIGH",
                "data_status": "OK", "station_name": "Trinity Rv",
                "hourly": [{"h": 1, "severity_code": 3, "p_mod": 0.9, "p_maj": 0.0}]}
    kinds, _ = _dark_run(tmp_path, monkeypatch, {"08057000": flooding, "08057200": other},
                         t0 + timedelta(hours=50))
    assert kinds == ["NEW"]


def test_dark_gauge_with_an_open_episode_that_stopped_tripping_gets_the_notice(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    d.save_state(tmp_path / "s.json", {"episodes": {"08074000": _ep(t0, county="48201", quiet_polls=0)},
                                        "pending": {}})
    st = {"threshold_confidence": "official", "county_code": "48201", "current_severity": "MODERATE",
          "current_height_ft": 31.0, "data_status": "OUTAGE",
          "hourly": [{"h": 1, "severity_code": 0, "p_mod": 0.0, "p_maj": 0.0}]}
    kinds, _ = _dark_run(tmp_path, monkeypatch, {"08074000": st}, t0)
    assert kinds == ["GAUGE_DARK"]


def test_one_empty_county_is_not_an_outage_but_all_empty_is(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    ok = {"station_id": "08057200", "threshold_confidence": "official", "county_code": "48113",
          "current_severity": "NONE", "data_quality": {"status": "OK"},
          "hourly_forecast": [{"horizon_hours": 1, "severity_code": 0,
                               "flood_probability": {"moderate": 0.0, "major": 0.0}}]}
    monkeypatch.setattr(d, "sink_audit", lambda e, p: None)
    monkeypatch.setattr(d, "utcnow", lambda: t0)
    for answers, rc in (({"48113": [ok], "48085": []}, 0), ({"48113": [], "48085": []}, 6)):
        monkeypatch.setattr(d, "get_json", lambda path, timeout=None, a=answers: {"stations": a[path.split("/")[2]]})
        monkeypatch.setattr("sys.argv", ["33", "--state", str(tmp_path / "s.json"), "--audit-log",
                                         str(tmp_path / "a.jsonl"), "--counties", "48113,48085"])
        assert d.main() == rc


def test_past_the_deadline_the_cycle_stops_fetching_and_still_saves(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(d, "get_json", lambda path, timeout=None: calls.append(path) or {"stations": []})
    monkeypatch.setattr(d.time, "monotonic", lambda: 1000.0)
    monkeypatch.setattr("sys.argv", ["33", "--state", str(tmp_path / "s.json"), "--audit-log",
                                     str(tmp_path / "a.jsonl"), "--counties", "48113", "--deadline-s", "5"])
    import itertools
    clock = itertools.count(1000, 10)          # each call 10 s later: past the deadline at once
    monkeypatch.setattr(d.time, "monotonic", lambda: float(next(clock)))
    assert d.main() == 6 and calls == []       # not polled: exit 6, nothing fetched
    assert (tmp_path / "s.json").exists()      # state saved


def test_a_page_carries_a_reading_nws_contradicts():
    detail = {"station_name": "Rio Grande at Rio Grande Village", "current_height_ft": 12.6,
              "reading_check": {"status": "DISAGREES_WITH_NWS", "nws_ft": 3.0, "reading_ft": 12.6,
                                "summary": "CHECK THE GAUGE: NWS's river forecast puts this river at 3.0 ft"}}
    e = d.build_event("NEW", "08375300", detail, 3, "HIGH", 40, {}, probability=24)
    assert "CHECK THE GAUGE" in e["message"]
    e = d.build_event("GAUGE_DARK", "08375300", detail, 0, "LOW", None, {})
    assert "CHECK THE GAUGE" in e["message"]


def test_a_reminder_from_a_dark_gauge_says_last_reading_not_reads():
    detail = {"station_name": "Guadalupe Rv at Hunt", "current_height_ft": 37.5, "major_stage_ft": 22.0,
              "data_quality": {"status": "OUTAGE", "reading_age_minutes": 1080}}
    e = d.build_event("REMINDER", "08165500", detail, 0, "CRITICAL", None, {})
    assert "last reading, 18 h ago, was 37.5 ft" in e["message"] and "reads 37.5" not in e["message"]
    detail["data_quality"] = {"status": "OK"}
    assert "The gauge reads 37.5 ft" in d.build_event("REMINDER", "08165500", detail, 0, "CRITICAL", None, {})["message"]


def test_teams_webhook_body_is_an_adaptive_card_message():
    """Teams Workflows webhooks expect a message envelope with an Adaptive Card attachment."""
    import json as _json
    e = d.build_event("NEW", "08057200", {"station_name": "White Rk Ck", "current_height_ft": 70.1},
                      2, "HIGH", 60, {}, probability=34)
    body = _json.loads(d.webhook_body(e, "teams"))
    assert body["type"] == "message"
    att = body["attachments"][0]
    assert att["contentType"] == "application/vnd.microsoft.card.adaptive"
    card = att["content"]
    assert card["type"] == "AdaptiveCard" and card["body"][0]["text"].startswith("[NEW] HIGH")
    assert any("34% chance" in b["text"] for b in card["body"])
