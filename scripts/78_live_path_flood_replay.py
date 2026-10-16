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
LOOKAHEAD_H = 6          # scripts/47: an alert this long before onset is a warning for it


def cmd_events(args):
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
    cache, events = {}, []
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
        evs = ep.episodes(obs >= HIGH, hours)
        if not evs:
            continue
        X = bundle["scaler"].transform(df[fc].fillna(0).to_numpy(np.float32))
        xe = ep.train_mod.height_extra(bundle, df, sid)
        q0 = np.zeros((len(df), 5))
        mh = max_h.get(sid)
        fire = obs >= HIGH
        for h in gs.ALL_HORIZONS:
            if mh is not None and h > mh:
                continue
            hp = tuple(ep.train_mod.predict_height(bundle, k, h, X, cur, extra=xe) for k in ("reg", "q10", "q90"))
            f20 = gs.rule_severity_and_confidence("prob20", q0, *hp, cur, st, None)[0] >= HIGH
            fire |= gs.persisted(f20, hours, 2 if h >= 4 else 1)
        fire |= raw_wave_mod.raw_wave(df, sid, layout, stages, all_files, cutoff, cache, 10.0)
        alerts = ep.episodes(fire, hours)
        for e0, e1 in evs:
            starts = [a0 for a0, a1 in alerts if a0 <= e1 and a1 >= e0 - gs.LOOKAHEAD_H]
            events.append({"station_id": sid.zfill(8) if len(sid) <= 8 else sid.zfill(10),
                           "onset_hour_utc": str(t0 + timedelta(hours=float(e0))),
                           "moderate_stage": float(st[2]),
                           "backtest_lead_h": float(e0 - min(starts)) if starts else None,
                           "upstream": [layout[(sid, k)] for k in (1, 2, 3) if (sid, k) in layout]})
    EVENTS.write_text(json.dumps({"cutoff": str(cutoff), "floods": len(events), "events": events}, indent=1))
    warned = [e for e in events if e["backtest_lead_h"] is not None]
    print(f"{len(events)} floods; backtest warned {len(warned)} "
          f"(>= 1 h: {sum(e['backtest_lead_h'] >= 1 for e in warned)})")
    print(f"✓ {EVENTS}")


def cmd_replay(args):
    import requests
    api = importlib.import_module("14_forecast_api")
    disp = importlib.import_module("33_alert_dispatcher")
    rep = importlib.import_module("74_sampling_interval_replay")
    events = json.loads(EVENTS.read_text())["events"][: args.limit]

    layout = {}
    with open(Path(api.DATA_DIR) / "raw/upstream_training_layout.csv", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("upstream_id"):
                s = str(r["station_id"]).strip()
                u = str(r["upstream_id"]).strip()
                layout.setdefault(s.zfill(8) if len(s) <= 8 else s.zfill(10), set()).add(
                    u.zfill(8) if len(u) <= 8 else u.zfill(10))

    api.fetch_live_precip = lambda icao: None
    view: dict = {}
    api.fetch_live_usgs_batch = lambda sids, allow_cached=True: {s: view[s] for s in sids if s in view}
    api.fetch_live_usgs_batch_cached = lambda uids: {u: view[u] for u in uids if u in view}
    _run = api.run_forecast
    api.run_forecast = lambda *a, **k: _run(*a, **{**k, "include_shap": False})   # SHAP never pages
    disp.ALERT_TAU = 0.20
    pargs = SimpleNamespace(alert_on="probability", reliable_horizon_gate=True, max_horizon=6,
                            upstream_wave=True)
    HIGH_CODE = disp.SEV_CODE["HIGH"]

    out, started = [], time.time()
    for n, ev in enumerate(events):
        sid = ev["station_id"]
        onset_hour = datetime.fromisoformat(ev["onset_hour_utc"])
        sites = sorted({sid} | layout.get(sid, set()))
        start = onset_hour - timedelta(hours=WINDOW_BEFORE_H + 49)
        end = onset_hour + timedelta(hours=WINDOW_AFTER_H + 1)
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
                break
            except Exception as e:
                print(f"  fetch {sid} failed ({type(e).__name__}); retry", flush=True)
                time.sleep(5)
        rec = {**ev, "sites": sites, "archive_sites": sorted(raw)}
        if sid not in raw:
            rec["skipped"] = "no archived readings"
            out.append(rec)
            continue
        pts = [(api._parse_usgs_dt(v["dateTime"]), float(v["value"])) for v in raw[sid]["values"][0]["value"]
               if v.get("value") not in (None, "") and float(v["value"]) > -999]
        onset = next((t for t, v in sorted(pts) if onset_hour - timedelta(hours=1) <= t and v >= ev["moderate_stage"]),
                     None)
        rec["onset_raw_utc"] = str(onset) if onset else None
        if onset is None:
            rec["skipped"] = "archived readings never reach moderate near the onset hour"
            out.append(rec)
            continue
        rec["leads"] = {}
        for d in DELAYS_MIN:
            # Alert episodes over the whole window, scored as scripts/47's
            # stream metric scores them: an episode warns for this flood if it
            # is still live within LOOKAHEAD_H before onset (one that ended
            # earlier — e.g. the tail of a previous flood — does not), and the
            # lead is onset minus the start of the earliest such episode.
            pending, cur_ep, eps = None, None, []
            t = onset_hour - timedelta(hours=WINDOW_BEFORE_H)
            while t <= onset + timedelta(hours=WINDOW_AFTER_H):
                cutoff = t - timedelta(minutes=d)
                api._utcnow = (lambda now=t: now)
                view.clear()
                for s, ts in raw.items():
                    cut = rep.truncated(ts, cutoff)
                    if cut["values"][0]["value"]:
                        p = api._parse_usgs_timeseries(cut)
                        if p is not None:
                            view[s] = p
                tripped = None
                if sid in view:
                    try:
                        fc = api._live_forecast_uncached(sid, "xgboost")
                    except Exception:
                        fc = None
                    if fc is not None:
                        h, peak = disp.triggering_horizon(fc, HIGH_CODE, disp.paging_horizon(fc, pargs))
                        h, peak, wave = disp.upstream_trigger(fc, pargs, h, peak)
                        if h is not None:
                            pending = pending or {"first_seen_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ")}
                            if cur_ep or disp.confirmed(pending, peak, h, t.replace(tzinfo=timezone.utc), 60.0, 4):
                                tripped = ("upstream wave" if wave else
                                           ("already flooding" if h == 0 else f"forecast T+{h}h"))
                if tripped and cur_ep is None:
                    cur_ep = {"start": t, "end": t, "by": tripped}
                elif tripped:
                    cur_ep["end"] = t
                elif cur_ep is not None:
                    eps.append(cur_ep)
                    cur_ep, pending = None, None
                elif not tripped:
                    pending = None
                t += STEP
            if cur_ep is not None:
                eps.append(cur_ep)
            look = timedelta(hours=LOOKAHEAD_H)
            warn = [e for e in eps if e["end"] >= onset - look]
            first = min(warn, key=lambda e: e["start"]) if warn else None
            rec["leads"][str(d)] = ({"page_utc": str(first["start"]), "by": first["by"],
                                     "lead_h": round((onset - first["start"]).total_seconds() / 3600, 2)}
                                    if first else None)
        out.append(rec)
        if (n + 1) % 10 == 0:
            print(f"  {n + 1}/{len(events)} floods, {time.time() - started:.0f}s", flush=True)
        time.sleep(0.5)

    summary = {}
    done = [r for r in out if "leads" in r]
    for d in DELAYS_MIN:
        leads = np.array([(r["leads"][str(d)] or {}).get("lead_h", np.nan) if r["leads"][str(d)] else np.nan
                          for r in done], dtype=float)
        before = leads > 0
        summary[str(d)] = {"floods": len(done), "warned_before_onset": float(before.mean()) if len(done) else None,
                           "warned_1h_before": float((leads >= 1).mean()) if len(done) else None,
                           "median_lead_h_of_warned": float(np.median(leads[before])) if before.any() else None,
                           "median_lead_h_all": float(np.nanmedian(np.where(np.isnan(leads), -99, leads)))
                           if len(done) else None}
    bt = np.array([r["backtest_lead_h"] if r["backtest_lead_h"] is not None else np.nan for r in done], float)
    summary["backtest_same_floods"] = {"warned_before_onset": float((bt > 0).mean()) if len(done) else None,
                                       "warned_1h_before": float((bt >= 1).mean()) if len(done) else None}
    res = {"floods_listed": len(events), "replayed": len(done),
           "skipped": {k: sum(1 for r in out if r.get("skipped") == k) for k in {r.get("skipped") for r in out} - {None}},
           "summary": summary, "floods": out}
    OUT.write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps({k: res[k] for k in ("floods_listed", "replayed", "skipped", "summary")}, indent=1))
    print(f"✓ {OUT}")


def stream_stats(done, d):
    """scripts/47's definitions: warned = a page before onset; median lead over
    floods that drew any page, late ones included."""
    L = np.array([(r["leads"][str(d)] or {}).get("lead_h", np.nan) if r["leads"][str(d)] else np.nan
                  for r in done], dtype=float)
    return {"warned_before_onset": float((L > 0).mean()), "warned_1h_before": float((L >= 1).mean()),
            "median_lead_h": float(np.nanmedian(L)) if np.isfinite(L).any() else None}


def cmd_publish(args):
    res = json.loads(OUT.read_text())
    done = [r for r in res["floods"] if "leads" in r]
    c = stream_stats(done, CENTRAL_MIN)
    lo, hi = stream_stats(done, RANGE_MIN[1]), stream_stats(done, RANGE_MIN[0])
    op = {"delay_h": {"central": round(CENTRAL_MIN / 60, 2), "range": [round(m / 60, 2) for m in RANGE_MIN]},
          "data_age_min": CENTRAL_MIN,
          "central": {k: round(v, 3) for k, v in c.items()},
          "range": {k: [round(lo[k], 3), round(hi[k], 3)] for k in c},
          "floods": len(done),
          "method": ("measured: each unseen flood's archived USGS readings run through the live code "
                     "and paging rule every 15 min (scripts/78), with the newest reading as old as it "
                     "is today (median 42 min, IQR 27-57; scripts/73)")}
    OPERATION.write_text(json.dumps(op, indent=1))
    print(json.dumps(op, indent=1))
    print(f"✓ {OPERATION}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("events")
    sub.add_parser("publish")
    r = sub.add_parser("replay")
    r.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    {"events": cmd_events, "replay": cmd_replay, "publish": cmd_publish}[args.cmd](args)


if __name__ == "__main__":
    main()
