"""
Randomised stress test of the alert dispatcher (scripts/33): thousands of
15-minute cycles of random rivers — rising, falling, flapping at a stage,
gauges going dark, dropping out of the feed, failing to forecast, flood
waves upstream, deliveries failing — through the real main(), in both the
statewide and the county mode.

After every cycle it checks what a paging system must never do:

  - crash, or exit with a code nobody handles;
  - page NEW for a gauge that already has an open alert, or REMINDER /
    ESCALATION / ALL_CLEAR for one that has none;
  - send two flood messages for one gauge in one cycle;
  - give an all-clear from a gauge that is dark, missing, or still at or
    above its minor flood stage;
  - repeat a "gauge not reporting" notice within one outage;
  - stay silent when an official, reporting gauge is already in moderate
    flooding and has no alert open (the h=0 call is never held).

Scenario-based tests elsewhere pin specific behaviour; this one hunts for the
combinations nobody thought to write down.
"""

import json
import random
from datetime import datetime, timedelta, timezone
from importlib import import_module

import pytest

d = import_module("33_alert_dispatcher")

SEV = ["NONE", "LOW", "MODERATE", "HIGH", "CRITICAL"]
STAGES = {"action": 10.0, "minor": 12.0, "moderate": 14.0, "major": 16.0}
FLOOD_KINDS = {"NEW", "ESCALATION", "REMINDER", "ALL_CLEAR"}
OK_EXITS = {0, 3, 4, 6, 7}


class River:
    def __init__(self, rng, sid, official):
        self.rng, self.sid, self.official = rng, sid, official
        self.level = rng.choice([0, 0, 0, 1, 2])
        self.status = "OK"
        self.present = True
        self.not_forecast = False
        self.wave = None
        self.cap = rng.choice([None, 3, 6])

    def step(self):
        r = self.rng
        if r.random() < 0.25:                          # rivers move, and flap at stages
            self.level = max(0, min(4, self.level + r.choice([-1, 1, 1, -1, 2, -2])))
        if self.status == "OK" and r.random() < 0.03:
            self.status = r.choice(["STALE", "OUTAGE", "DEGRADED"])
        elif self.status != "OK" and r.random() < 0.15:
            self.status = r.choice(["OK", "OK", "DEGRADED", "STALE"])
        self.present = r.random() > (0.08 if self.status in ("STALE", "OUTAGE") else 0.02)
        self.not_forecast = r.random() < 0.02
        self.wave = ({"upstream_id": "UP", "upstream_name": "Upstream Ck", "height_ft": 20.0,
                      "moderate_stage_ft": 14.0, "rise_3h_ft": 12.0, "est_travel_h": 2.0}
                     if self.official and r.random() < 0.03 else None)

    def height(self):
        return [8.0, 10.5, 12.5, 14.5, 16.5][self.level] + self.rng.uniform(-0.3, 0.3)

    def hourly(self):
        out = []
        for h in range(1, 7):
            code = max(0, min(4, self.level + self.rng.choice([-1, 0, 0, 1])))
            p_mod = {0: 0.0, 1: 0.05, 2: 0.25, 3: 0.8, 4: 0.99}[code]
            p_maj = {3: 0.1, 4: 0.7}.get(code, 0.0)
            out.append((h, code, p_mod, p_maj))
        return out

    def snapshot(self, county):
        hrs = self.hourly()
        self._hrs = hrs
        return {"threshold_confidence": "official" if self.official else "estimated",
                "county_code": county, "station_name": f"Gauge {self.sid}",
                "current_severity": SEV[self.level], "current_height_ft": round(self.height(), 2),
                "data_status": self.status, "max_reliable_horizon_h": self.cap,
                "upstream_wave": self.wave,
                "hourly": [{"h": h, "severity_code": c, "severity": SEV[c], "p_mod": p, "p_maj": q}
                           for h, c, p, q in hrs]}

    def live(self, now, county):
        hrs = getattr(self, "_hrs", self.hourly())
        return {"station_id": self.sid, "station_name": f"Gauge {self.sid}", "county_code": county,
                "threshold_confidence": "official" if self.official else "estimated",
                "current_severity": SEV[self.level], "current_height_ft": round(self.height(), 2),
                "action_stage_ft": STAGES["action"], "minor_stage_ft": STAGES["minor"],
                "moderate_stage_ft": STAGES["moderate"], "major_stage_ft": STAGES["major"],
                "max_reliable_horizon_h": self.cap, "upstream_wave": self.wave,
                "data_quality": {"status": self.status,
                                 "reading_age_minutes": 40 if self.status == "OK" else 400},
                "hourly_forecast": [{"horizon_hours": h, "severity_code": c, "severity": SEV[c],
                                     "valid_time": (now + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                     "confidence_pct": 60.0,
                                     "flood_probability": {"moderate": p, "major": q},
                                     "horizon_reliability": {"status": "OK"}}
                                    for h, c, p, q in hrs]}


@pytest.mark.parametrize("seed,mode", [(s, m) for s in range(6) for m in ("statewide", "county")])
def test_dispatcher_invariants_under_random_rivers(tmp_path, monkeypatch, seed, mode):
    rng = random.Random(seed * 7919 + (mode == "county"))
    county = "48113"
    rivers = [River(rng, f"0805700{i}", official=(i != 3)) for i in range(4)]
    now = datetime(2026, 5, 1, tzinfo=timezone.utc)
    attempts, delivered = [], []

    def webhook(event, url, fmt="json"):
        attempts.append((now, event))
        ok = rng.random() > 0.1                          # one delivery in ten fails
        if ok:
            delivered.append((now, event))
        return ok

    monkeypatch.setattr(d, "sink_webhook", webhook)
    monkeypatch.setattr(d, "sink_audit", lambda e, p: None)
    state_path, audit = tmp_path / "s.json", tmp_path / "a.jsonl"
    args = ["33", "--state", str(state_path), "--audit-log", str(audit), "--webhook", "http://hook.test/x"]
    if mode == "county":
        args += ["--counties", county]
    dark_open = {}                                       # sid -> a GAUGE_DARK went out this outage

    for cycle in range(240):                             # 60 hours
        for rv in rivers:
            rv.step()
        snaps = {rv.sid: rv.snapshot(county) for rv in rivers if rv.present and not rv.not_forecast}
        nf = [{"station_id": rv.sid, "station_name": f"Gauge {rv.sid}", "county_code": county,
               "threshold_confidence": "official" if rv.official else "estimated",
               "current_height_ft": round(rv.height(), 2), "current_severity": SEV[rv.level],
               "reason": "ValueError: fuzz"} for rv in rivers if rv.present and rv.not_forecast]
        by_id = {rv.sid: rv for rv in rivers}

        def get_json(path, timeout=None, snaps=snaps, nf=nf):
            if path.startswith("/forecast/statewide"):
                return {"age_seconds": 60, "station_count": len(snaps), "stations": snaps, "not_forecast": nf}
            if path.startswith("/counties/"):
                return {"stations": [{"station_id": k, **v} for k, v in snaps.items()], "not_forecast": nf}
            sid = path.split("/")[2].split("?")[0]
            rv = by_id.get(sid)
            if rv is None or sid not in snaps:
                raise d.urllib.error.URLError("gauge not in the feed")
            return rv.live(now, county)

        monkeypatch.setattr(d, "get_json", get_json)
        monkeypatch.setattr(d, "utcnow", lambda now=now: now)
        before = d.load_state(state_path)["episodes"] if state_path.exists() else {}
        before = {k: dict(v) for k, v in before.items()}
        n_att = len(attempts)
        monkeypatch.setattr("sys.argv", args)
        rc = d.main()
        assert rc in OK_EXITS, f"cycle {cycle}: exit {rc}"
        cyc = [e for t, e in attempts[n_att:]]

        per_sid = {}
        for e in cyc:
            if e["kind"] in FLOOD_KINDS:
                per_sid.setdefault(e["station_id"], []).append(e["kind"])
        for sid, kinds in per_sid.items():
            assert len(kinds) == 1, f"cycle {cycle} {sid}: {kinds}"
        for e in cyc:
            sid, kind = e["station_id"], e["kind"]
            rv = by_id[sid]
            if kind == "NEW":
                assert sid not in before, f"cycle {cycle}: NEW for {sid} with an alert open"
            if kind in ("ESCALATION", "REMINDER", "ALL_CLEAR"):
                assert sid in before, f"cycle {cycle}: {kind} for {sid} with no alert open"
            if kind == "ALL_CLEAR":
                assert rv.present and sid in snaps, f"cycle {cycle}: all-clear for a missing gauge"
                assert rv.status not in ("STALE", "OUTAGE"), f"cycle {cycle}: all-clear from a dark gauge"
                assert rv.level < 2, f"cycle {cycle}: all-clear at {SEV[rv.level]} (minor or worse)"
            if kind == "GAUGE_DARK" and not e["message"].startswith("GAUGE NOT REPORTING: Gauge "
                                                                   f"{sid} has dropped out"):
                assert not dark_open.get(sid), f"cycle {cycle}: second GAUGE_DARK in one outage for {sid}"
                if e in [x for _, x in delivered]:
                    dark_open[sid] = True
        for rv in rivers:
            if rv.present and rv.status == "OK" and not rv.not_forecast:
                dark_open[rv.sid] = False

        # an official, reporting gauge already in moderate flooding with no
        # alert open must be paged (attempted) this very cycle: h=0 is never held
        for rv in rivers:
            if (rv.official and rv.present and not rv.not_forecast and rv.level >= 3
                    and rv.sid not in before and rv.status not in ("STALE", "OUTAGE")):
                assert any(e["station_id"] == rv.sid and e["kind"] == "NEW" for e in cyc), \
                    f"cycle {cycle}: {rv.sid} at {SEV[rv.level]} with no alert open was not paged"
        now += timedelta(minutes=15)

    # the state file stays small and sane after 60 hours of chaos
    st = json.loads(state_path.read_text())
    assert set(st) >= {"episodes", "pending"} and len(st["episodes"]) <= len(rivers)
