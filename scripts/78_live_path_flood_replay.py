#!/usr/bin/env python3
"""
Every unseen flood, replayed through the LIVE code: what would the running
system actually have paged, and when?

The published live figures (§5u: 80% of floods warned before onset, 65% an
hour ahead, median 2.8 h) are the backtest minus a measured data delay — an
estimate. scripts/76 showed, for Kerr County, how to measure instead: real
archived USGS readings through the code that serves. This does that for all
304 moderate floods at NWS's 336 official gauges since the training cutoff.

  events   (needs the drive) list the floods exactly as scripts/47's stream
           metric does — onset = first hourly row at/above the moderate
           stage — with each flood's backtest lead under the shipped rule
           (prob20, reliable-horizon gate, raw upstream wave)
  replay   (bundle + network) for each flood, fetch the gauge's and its
           upstream gauges' archived readings, then every 15 min from 8 h
           before onset to 1 h after, build /live exactly as the API does
           (clock pinned) and apply scripts/33's paging rule, with the data
           delay D the system lives with today: readings up to t − D,
           D = 42 min (median age, §5u) and 27 / 57 (its IQR), plus 0 to
           check against the backtest

A flood counts as warned if a page comes before onset (lead > 0), as the
stream metric's lead does. Leads beyond the 8 h window are capped at 8 h.
Onset here is the first RAW reading at/above moderate within the onset hour
(the backtest labels an hour by its start). Rainfall is withheld (no archive
of the live feed). A page already firing at the start of the window is
counted from the window start.

Usage:
  python3 scripts/78_live_path_flood_replay.py events
  python3 scripts/78_live_path_flood_replay.py replay [--limit N]
  python3 scripts/78_live_path_flood_replay.py publish
Output:
  data/live_path_flood_events.json, data/live_path_flood_replay.json,
  data/live_path_operation.json  (publish: what /health → live_operation and
                                  the dashboard badge quote; ships in the bundle)
"""

import argparse
import csv
import importlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
ep = importlib.import_module("28_episode_false_alarms")      # importable without the drive

EVENTS = Path("data/live_path_flood_events.json")
OPERATION = Path("data/live_path_operation.json")
CENTRAL_MIN, RANGE_MIN = 42, (27, 57)     # median and IQR age of the newest reading (scripts/73)
OUT = Path("data/live_path_flood_replay.json")
WINDOW_BEFORE_H, WINDOW_AFTER_H = 8, 1
STEP = timedelta(minutes=15)
DELAYS_MIN = (0, 27, 42, 57)
HIGH = 3
SHIPPED_SHORT_HOLD_MIN = 15  # scripts/33 --short-hold-minutes (10 = the next 15-min poll; replay steps are 15)
SHIPPED_CLEAR_POLLS = 8     # scripts/33 --clear-polls (2 h of quiet; was 2 until 2026-10-18)
LOOKAHEAD_H = 6          # scripts/47: an alert this long before onset is a warning for it


def backtest_streams(screen_tau=None):
    """
    Per official gauge on unseen time, the shipped paging stream as the
    backtest computes it (prob20 within the reliable horizon + raw upstream
    wave, scripts/47/70/77): yields (sid, stages, t0, hours, current, obs, fire).
    Needs the drive. Shared by the events phase here and scripts/79/82.
    With `screen_tau`, also yields a screen: hours where the backtest's
    chance of moderate flooding reached screen_tau at any paging horizon, or
    an official upstream gauge was at moderate and up >= 6 ft in 3 h —
    where a live page could plausibly come (scripts/82).
    """
    import joblib
    import pandas as pd
    gs = importlib.import_module("47_gated_alert_stream")
    exc = importlib.import_module("63_exceedance_model")
    raw_wave_mod = importlib.import_module("77_raw_upstream_wave")
    bundle = joblib.load("models/forecast_model_xgb.pkl")
    stages, layout = exc.load_official_stages(), exc.load_layout()
    cutoff = ep.train_test_cutoff()
    rel = pd.read_csv(raw_wave_mod.RELIAB, dtype={"station_id": str})
    max_h = {r.station_id.lstrip("0"): (int(r.max_reliable_horizon) if pd.notna(r.max_reliable_horizon) else None)
             for r in rel.itertuples()}
    gauges = {str(g).lstrip("0") for g in json.loads(raw_wave_mod.NWS_GAUGES.read_text())["gauge_ids"]}
    all_files = {f.stem.lstrip("0"): f for f in raw_wave_mod.DATASET_DIR.glob("*.parquet")
                 if not f.name.startswith(".")}
    fc = bundle["feature_cols"]
    cache = {}
    for sid in sorted(gauges):
        f, st = all_files.get(sid), stages.get(sid)
        if f is None or st is None or any(pd.isna(v) for v in st):
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff].sort_values("datetime").reset_index(drop=True)
        if len(df) < 24:
            continue
        t0 = df["datetime"].iloc[0]
        hours = ((df["datetime"] - t0).dt.total_seconds() // 3600).to_numpy()
        cur = df["current_height"].to_numpy()
        obs = ep.height_to_severity(cur, st)
        X = bundle["scaler"].transform(df[fc].fillna(0).to_numpy(np.float32))
        xe = ep.train_mod.height_extra(bundle, df, sid)
        q0 = np.zeros((len(df), 5))
        mh = max_h.get(sid)
        fire = obs >= HIGH
        screen = np.zeros(len(df), dtype=bool)
        for h in gs.ALL_HORIZONS:
            if mh is not None and h > mh:
                continue
            hp = tuple(ep.train_mod.predict_height(bundle, k, h, X, cur, extra=xe) for k in ("reg", "q10", "q90"))
            f20 = gs.rule_severity_and_confidence("prob20", q0, *hp, cur, st, None)[0] >= HIGH
            fire |= gs.persisted(f20, hours, 2 if h >= 4 else 1)
            if screen_tau is not None:
                screen |= gs.rule_severity_and_confidence(
                    f"prob{int(round(screen_tau * 100))}", q0, *hp, cur, st, None)[0] >= HIGH
        fire |= raw_wave_mod.raw_wave(df, sid, layout, stages, all_files, cutoff, cache, 10.0)
        if screen_tau is None:
            yield sid, st, t0, hours, cur, obs, fire
        else:
            screen |= raw_wave_mod.raw_wave(df, sid, layout, stages, all_files, cutoff, cache, 6.0)
            yield sid, st, t0, hours, cur, obs, fire, screen


def cmd_events(args):
    events = []
    for sid, st, t0, hours, cur, obs, fire in backtest_streams():
        evs = ep.episodes(obs >= HIGH, hours)
        alerts = ep.episodes(fire, hours)
        for e0, e1 in evs:
            starts = [a0 for a0, a1 in alerts if a0 <= e1 and a1 >= e0 - LOOKAHEAD_H]
            events.append({"station_id": sid.zfill(8) if len(sid) <= 8 else sid.zfill(10),
                           "onset_hour_utc": str(t0 + timedelta(hours=float(e0))),
                           "moderate_stage": float(st[2]),
                           "backtest_lead_h": float(e0 - min(starts)) if starts else None})
    EVENTS.write_text(json.dumps({"cutoff": str(ep.train_test_cutoff()), "floods": len(events),
                                  "events": events}, indent=1))
    warned = [e for e in events if e["backtest_lead_h"] is not None]
    print(f"{len(events)} floods; backtest warned {len(warned)} "
          f"(>= 1 h: {sum(e['backtest_lead_h'] >= 1 for e in warned)})")
    print(f"✓ {EVENTS}")


class LivePath:
    """
    The live code, driven by archived readings: fetch a window of USGS's IV
    archive, then at each 15-min step build /live as the API does (clock
    pinned, USGS stubbed with the readings up to t − delay) and apply
    scripts/33's paging rule. Shared by scripts/78 (floods) and 79 (false
    alarms) so both measure exactly the same thing.
    """

    def __init__(self):
        self.api = importlib.import_module("14_forecast_api")
        self.disp = importlib.import_module("33_alert_dispatcher")
        self.rep = importlib.import_module("74_sampling_interval_replay")
        api, disp = self.api, self.disp
        self.layout = {}
        with open(Path(api.DATA_DIR) / "raw/upstream_training_layout.csv", newline="") as f:
            for r in csv.DictReader(f):
                if r.get("upstream_id"):
                    s = str(r["station_id"]).strip()
                    u = str(r["upstream_id"]).strip()
                    self.layout.setdefault(s.zfill(8) if len(s) <= 8 else s.zfill(10), set()).add(
                        u.zfill(8) if len(u) <= 8 else u.zfill(10))
        api.fetch_live_precip = lambda icao: None
        self.view: dict = {}
        api.fetch_live_usgs_batch = lambda sids, allow_cached=True: {s: self.view[s] for s in sids if s in self.view}
        api.fetch_live_usgs_batch_cached = lambda uids: {u: self.view[u] for u in uids if u in self.view}
        _run = api.run_forecast
        api.run_forecast = lambda *a, **k: _run(*a, **{**k, "include_shap": False})   # SHAP never pages
        disp.ALERT_TAU = 0.20
        self.pargs = SimpleNamespace(alert_on="probability", reliable_horizon_gate=True, max_horizon=6,
                                     upstream_wave=True)

    def fetch(self, sid, start, end):
        """{site: legacy timeSeries} for the gauge and its upstream gauges, or {} on failure."""
        import requests
        sites = sorted({sid} | self.layout.get(sid, set()))
        raw = {}
        for attempt in range(3):
            try:
                r = requests.get("https://nwis.waterservices.usgs.gov/nwis/iv/", params={
                    "sites": ",".join(sites), "parameterCd": "00065", "format": "json",
                    "startDT": start.strftime("%Y-%m-%dT%H:%MZ"), "endDT": end.strftime("%Y-%m-%dT%H:%MZ")},
                    timeout=120, headers={"User-Agent": "TX-FloodForecast-API/1.0"})
                r.raise_for_status()
                for ts in r.json()["value"]["timeSeries"]:
                    s = ts["sourceInfo"]["siteCode"][0]["value"]
                    if ts["values"][0]["value"] and len(ts["values"][0]["value"]) > len(
                            (raw.get(s) or {"values": [{"value": []}]})["values"][0]["value"]):
                        raw[s] = ts
                return raw
            except Exception as e:
                print(f"  fetch {sid} failed ({type(e).__name__}); retry", flush=True)
                time.sleep(5)
        return raw

    def _prepare(self, raw):
        """Parse each series' times once (rep.truncated re-parsed every
        timestamp at every step — quadratic on a weeks-long window)."""
        out = {}
        for s, ts in raw.items():
            times = [self.api._parse_usgs_dt(v.get("dateTime")) for v in ts["values"][0]["value"]]
            ok = all(t is not None for t in times) and all(a <= b for a, b in zip(times, times[1:]))
            out[s] = times if ok else None
        return out

    def _window(self, ts, times, t_end, window_h=48):
        """Exactly rep.truncated(ts, t_end): readings in [t_end - 48 h, t_end]."""
        if times is None:
            return self.rep.truncated(ts, t_end, window_h)
        import bisect
        lo = bisect.bisect_left(times, t_end - timedelta(hours=window_h))
        hi = bisect.bisect_right(times, t_end)
        out = dict(ts)
        out["values"] = [{"value": ts["values"][0]["value"][lo:hi]}]
        return out

    def episodes(self, raw, sid, t_from, t_to, delay_min, clear_polls=SHIPPED_CLEAR_POLLS,
                 short_hold_min=SHIPPED_SHORT_HOLD_MIN):
        """
        Live paging episodes [{start, end, by}] for `sid` over [t_from, t_to],
        with scripts/33's episode logic: a NEW page needs confirming (60 min
        for calls 4+ h out), and an open episode closes only after
        `clear_polls` consecutive quiet polls (its --clear-polls default), so
        a call flickering at the threshold is one page, not several.
        `short_hold_min` > 0 also holds forecast calls under 4 h that long
        (scripts/80); upstream waves, CRITICAL and "already flooding" never wait.
        """
        api, disp, rep = self.api, self.disp, self.rep
        high = disp.SEV_CODE["HIGH"]
        pending, cur_ep, eps, quiet = None, None, [], 0
        prepared = self._prepare(raw)
        t = t_from
        while t <= t_to:
            cutoff = t - timedelta(minutes=delay_min)
            api._utcnow = (lambda now=t: now)
            self.view.clear()
            for s, ts in raw.items():
                cut = self._window(ts, prepared[s], cutoff)
                if cut["values"][0]["value"]:
                    p = api._parse_usgs_timeseries(cut)
                    if p is not None:
                        self.view[s] = p
            tripped, at_threshold = None, False
            if sid in self.view:
                try:
                    fc = api._live_forecast_uncached(sid, "xgboost")
                except Exception:
                    fc = None
                if fc is not None:
                    h, peak = disp.triggering_horizon(fc, high, disp.paging_horizon(fc, self.pargs))
                    h, peak, wave = disp.upstream_trigger(fc, self.pargs, h, peak)
                    if h is not None:
                        at_threshold = True
                        pending = pending or {"first_seen_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ")}
                        now = t.replace(tzinfo=timezone.utc)
                        ok = disp.confirmed(pending, peak, h, now, 60.0, 4)
                        if ok and short_hold_min and not wave and 1 <= h < 4:
                            ok = disp.confirmed(pending, peak, h, now, short_hold_min, 1)
                        if cur_ep or ok:
                            tripped = ("upstream wave" if wave else
                                       ("already flooding" if h == 0 else f"forecast T+{h}h"))
            if tripped and cur_ep is None:
                cur_ep, quiet = {"start": t, "end": t, "by": tripped}, 0
            elif tripped:
                cur_ep["end"], quiet = t, 0
            elif cur_ep is not None:
                quiet += 1
                if quiet >= clear_polls:
                    eps.append(cur_ep)
                    cur_ep, pending, quiet = None, None, 0
            # A call held for confirmation stays pending while the gauge is at
            # threshold, as in scripts/33; it is forgotten only when the gauge
            # drops below. (Until 2026-10-16 this reset it on every held poll,
            # so a held call could never page.)
            if not at_threshold:
                pending = None
            t += STEP
        if cur_ep is not None:
            eps.append(cur_ep)
        return eps


def readings_of(api, ts):
    return sorted((api._parse_usgs_dt(v["dateTime"]), float(v["value"])) for v in ts["values"][0]["value"]
                  if v.get("value") not in (None, "") and float(v["value"]) > -999)


def cmd_replay(args):
    lp = LivePath()
    api = lp.api
    events = json.loads(EVENTS.read_text())["events"][: args.limit]
    out, started = [], time.time()
    for n, ev in enumerate(events):
        sid = ev["station_id"]
        onset_hour = datetime.fromisoformat(ev["onset_hour_utc"])
        raw = lp.fetch(sid, onset_hour - timedelta(hours=WINDOW_BEFORE_H + 49),
                       onset_hour + timedelta(hours=WINDOW_AFTER_H + 1))
        rec = {**ev, "sites": sorted({sid} | lp.layout.get(sid, set())), "archive_sites": sorted(raw)}
        if sid not in raw:
            rec["skipped"] = "no archived readings"
            out.append(rec)
            continue
        onset = next((t for t, v in readings_of(api, raw[sid])
                      if onset_hour - timedelta(hours=1) <= t and v >= ev["moderate_stage"]), None)
        rec["onset_raw_utc"] = str(onset) if onset else None
        if onset is None:
            rec["skipped"] = "archived readings never reach moderate near the onset hour"
            out.append(rec)
            continue
        rec["leads"] = {}
        for d in DELAYS_MIN:
            # Scored as scripts/47's stream metric scores it: an episode warns
            # for this flood if it is still live within LOOKAHEAD_H before
            # onset (one that ended earlier — e.g. the tail of a previous
            # flood — does not); lead = onset minus the earliest such start.
            eps = lp.episodes(raw, sid, onset_hour - timedelta(hours=WINDOW_BEFORE_H),
                              onset + timedelta(hours=WINDOW_AFTER_H), d)
            warn = [e for e in eps if e["end"] >= onset - timedelta(hours=LOOKAHEAD_H)]
            first = min(warn, key=lambda e: e["start"]) if warn else None
            rec["leads"][str(d)] = ({"page_utc": str(first["start"]), "by": first["by"],
                                     "lead_h": round((onset - first["start"]).total_seconds() / 3600, 2)}
                                    if first else None)
        out.append(rec)
        if (n + 1) % 10 == 0:
            print(f"  {n + 1}/{len(events)} floods, {time.time() - started:.0f}s", flush=True)
        time.sleep(0.5)

    done = [r for r in out if "leads" in r]
    summary = {}
    for d in DELAYS_MIN:
        st = stream_stats(done, d) if done else {}
        summary[str(d)] = {"floods": len(done), **st}
    bt = np.array([r["backtest_lead_h"] if r["backtest_lead_h"] is not None else np.nan for r in done], float)
    summary["backtest_same_floods"] = {"warned_before_onset": float((bt > 0).mean()) if len(done) else None,
                                       "warned_1h_before": float((bt >= 1).mean()) if len(done) else None}
    res = {"floods_listed": len(events), "replayed": len(done),
           "skipped": {k: sum(1 for r in out if r.get("skipped") == k) for k in {r.get("skipped") for r in out} - {None}},
           "summary": summary, "floods": out}
    Path(args.out).write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps({k: res[k] for k in ("floods_listed", "replayed", "skipped", "summary")}, indent=1))
    print(f"✓ {args.out}")


def stream_stats(done, d):
    """scripts/47's definitions: warned = a page before onset; median lead over
    floods that drew any page, late ones included."""
    L = np.array([(r["leads"][str(d)] or {}).get("lead_h", np.nan) if r["leads"][str(d)] else np.nan
                  for r in done], dtype=float)
    return {"warned_before_onset": float((L > 0).mean()), "warned_1h_before": float((L >= 1).mean()),
            "median_lead_h": float(np.nanmedian(L)) if np.isfinite(L).any() else None}


def _live_far(far_path: Path = Path("data/live_far_full.json")) -> dict:
    """
    The live false alarm rate: measured by scripts/82 (every plausible hour
    replayed) when it has been run, else scripts/80's sampled estimate.
    """
    try:
        f = json.loads(Path(far_path).read_text())["summary"]
        return {"false_alarm_rate": f["live_far"],
                "false_pages": f["live_false_pages_total"], "true_pages": f["live_true_pages"]}
    except (OSError, KeyError, ValueError):
        pass
    try:
        r = json.loads(Path("data/live_paging_hold.json").read_text())["results"][str(SHIPPED_SHORT_HOLD_MIN)]
        e = r["estimated_live_far"]
        return {"false_alarm_rate_estimate": sorted([e["by_stretch_count"], e["by_hour"]])}
    except (OSError, KeyError, ValueError):
        return {}


def cmd_publish(args):
    res = json.loads(Path(args.replay).read_text())
    done = [r for r in res["floods"] if "leads" in r]
    c = stream_stats(done, CENTRAL_MIN)
    lo, hi = stream_stats(done, RANGE_MIN[1]), stream_stats(done, RANGE_MIN[0])
    op = {"delay_h": {"central": round(CENTRAL_MIN / 60, 2), "range": [round(m / 60, 2) for m in RANGE_MIN]},
          "data_age_min": CENTRAL_MIN,
          "central": {k: round(v, 3) for k, v in c.items()},
          "range": {k: [round(lo[k], 3), round(hi[k], 3)] for k in c},
          "floods": len(done),
          **_live_far(Path(args.far)),
          "method": ("measured: each unseen flood's archived USGS readings run through the live code "
                     "and paging rule every 15 min (scripts/78), with the newest reading as old as it "
                     "is today (median 42 min, IQR 27-57; scripts/73)")}
    Path(args.out).write_text(json.dumps(op, indent=1))
    print(json.dumps(op, indent=1))
    print(f"✓ {args.out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("events")
    pb = sub.add_parser("publish")
    pb.add_argument("--replay", default=str(OUT))
    pb.add_argument("--far", default="data/live_far_full.json")
    pb.add_argument("--out", default=str(OPERATION))
    r = sub.add_parser("replay")
    r.add_argument("--limit", type=int, default=None)
    r.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    {"events": cmd_events, "replay": cmd_replay, "publish": cmd_publish}[args.cmd](args)


if __name__ == "__main__":
    main()
