#!/usr/bin/env python3
"""
Did reading the live series by INDEX hurt forecasts at 5-minute gauges?

Until 2026-10-15 the API built its 48-point hourly input by taking every 4th
reading from the end — hourly only at 15-min gauges. ~194 Texas gauges
report every 5 minutes (77 official, most of the Hill Country), where every
"hourly" lag was 20 min apart. scripts/14 now picks readings by time.

This is a controlled replay of the two rules on the same real data: pull the
last few days of USGS readings, and for each gauge and each past hour t build
the live input exactly as the API does from readings up to t — once with the
old index rule, once with the time rule (upstream gauges built with the same
rule as the arm) — run the shipped model on both, and score each forecast
against the reading actually observed at t + h, alongside persistence.
Rainfall is withheld in both arms (no archive of the live feed), so absolute
errors differ slightly from live; the comparison between arms is the point.

Usage (API bundle via FLOODWATCH_DATA_DIR / FLOODWATCH_MODELS_DIR):
  python3 scripts/74_sampling_interval_replay.py [--days 5] [--control 120]
Output:
  data/sampling_interval_replay.json
"""

import argparse
import importlib
import json
import random
import sys
import time
from datetime import timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
api = importlib.import_module("14_forecast_api")

OUT = Path("data/sampling_interval_replay.json")
HORIZONS = (1, 2, 3, 4, 5, 6)
MOVED_FT = 0.25


def index_rule(parsed: dict, ts: dict) -> dict:
    """The pre-2026-10-15 parser output: every 4th reading from the end."""
    vals = [float(v["value"]) for v in ts["values"][0]["value"]
            if v.get("value") is not None and float(v["value"]) > -999]
    n = len(vals)
    idx = [max(0, n - 1 - i * 4) for i in range(48)][::-1]
    out = dict(parsed)
    out["heights_1h"] = [vals[i] for i in idx]
    out["rate_1h"] = (vals[-1] - vals[-5]) if n >= 5 else 0.0
    out["rate_6h"] = (vals[-1] - vals[-25]) if n >= 25 else 0.0
    out["max_height_24h"] = max(vals[-96:]) if n >= 96 else max(vals)
    return out


def mean_rule(parsed: dict, ts: dict) -> dict:
    """
    Candidate, not shipped (--arms ...,mean): each hourly point is the mean
    of the readings in the trailing hour ending k hours before the latest,
    the way training's rows are hourly means. Changes every gauge's inputs,
    so it would move the measured live lead times (§5u); measured here only.
    """
    pts = []
    for v in ts["values"][0]["value"]:
        t = api._parse_usgs_dt(v.get("dateTime"))
        try:
            val = float(v["value"])
        except (TypeError, ValueError):
            continue
        if t is not None and val > -999:
            pts.append((t, val))
    pts.sort()
    t_last = pts[-1][0]
    out, prev = [], pts[0][1]
    for k in range(47, -1, -1):
        hi, lo = t_last - timedelta(hours=k), t_last - timedelta(hours=k + 1)
        w = [v for t, v in pts if lo < t <= hi]
        prev = sum(w) / len(w) if w else prev
        out.append(prev)
    res = dict(parsed)
    res["heights_1h"] = out
    res["point_height_ft"] = parsed["current_height_ft"]     # persistence stays the latest reading
    res["current_height_ft"] = out[-1]
    return res


def truncated(ts: dict, t_end, window_h: int = 48) -> dict:
    pts = []
    for v in ts["values"][0]["value"]:
        t = api._parse_usgs_dt(v.get("dateTime"))
        if t is not None and t_end - timedelta(hours=window_h) <= t <= t_end:
            pts.append(v)
    out = dict(ts)
    out["values"] = [{"value": pts}]
    return out


def median_interval_min(ts: dict) -> float:
    t = [api._parse_usgs_dt(v.get("dateTime")) for v in ts["values"][0]["value"]]
    t = sorted(x for x in t if x is not None)
    d = sorted((t[i + 1] - t[i]).total_seconds() / 60 for i in range(len(t) - 1))
    return d[len(d) // 2] if d else float("nan")


def observed_at(ts: dict, target):
    """Reading at or just before target, within 20 min."""
    best = None
    for v in ts["values"][0]["value"]:
        t = api._parse_usgs_dt(v.get("dateTime"))
        try:
            val = float(v["value"])
        except (TypeError, ValueError):
            continue
        if t is None or val <= -999 or t > target:
            continue
        if best is None or t > best[0]:
            best = (t, val)
    if best and (target - best[0]).total_seconds() <= 1200:
        return best[1]
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=5)
    ap.add_argument("--control", type=int, default=120, help="15-min gauges sampled as a control")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--arms", default="index,time", help="any of index,time,mean")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]

    ids = list(api.STAGES)
    raw = {}
    for i in range(0, len(ids), 90):
        for ts in api._request_nwis(ids[i:i + 90], f"P{args.days}D"):
            sid = ts["sourceInfo"]["siteCode"][0]["value"]
            if ts["values"][0]["value"]:
                raw[sid] = ts
        time.sleep(1)
    interval = {s: median_interval_min(ts) for s, ts in raw.items()}
    five = sorted(s for s, m in interval.items() if m < 15)
    fifteen = sorted(s for s, m in interval.items() if m == 15)
    random.Random(args.seed).shuffle(fifteen)
    targets = [(s, "5min") for s in five] + [(s, "15min") for s in fifteen[:args.control]]
    newest = max(api._parse_usgs_dt(ts["values"][0]["value"][-1]["dateTime"]) for ts in raw.values())
    t_hi = newest.replace(minute=0, second=0, microsecond=0) - timedelta(hours=max(HORIZONS))
    t_lo = newest - timedelta(days=args.days) + timedelta(hours=49)
    times = []
    t = t_hi
    while t >= t_lo:
        times.append(t)
        t -= timedelta(hours=1)
    print(f"{len(raw)} gauges, {len(five)} at 5-min, {len(fifteen)} at 15-min; "
          f"{len(times)} issue hours {times[-1]} → {times[0]}", flush=True)

    api.fetch_live_precip = lambda icao: None
    arm_upstream: dict = {}
    api.fetch_live_usgs_batch_cached = lambda uids: {u: arm_upstream[u] for u in uids if u in arm_upstream}

    def parse(ts, arm):
        p = api._parse_usgs_timeseries(ts)
        if p is None:
            return None
        return index_rule(p, ts) if arm == "index" else mean_rule(p, ts) if arm == "mean" else p

    res = {g: {arm: {h: {"m": [], "p": [], "mm": [], "pm": []} for h in HORIZONS}
               for arm in arms} for g in ("5min", "15min")}
    started = time.time()
    for k, t0 in enumerate(times):
        cut = {s: truncated(ts, t0) for s, ts in raw.items()}
        for arm in arms:
            arm_upstream.clear()
            for s, ts in cut.items():
                if ts["values"][0]["value"]:
                    p = parse(ts, arm)
                    if p is not None:
                        arm_upstream[s] = p
            for sid, grp in targets:
                live = arm_upstream.get(sid)
                if live is None or (t0 - api._parse_usgs_dt(live["timestamp"].replace("Z", "+00:00"))).total_seconds() > 1800:
                    continue
                feats = api.build_features_from_live_series(
                    live["heights_1h"], sid, live["latitude"], live["longitude"], live["timestamp"])
                reading = api.GaugeReading(
                    station_id=sid, current_height_ft=live["current_height_ft"],
                    rate_1h=live["rate_1h"], rate_6h=live["rate_6h"], rate_24h=live["rate_24h"],
                    max_height_24h=live["max_height_24h"], latitude=live["latitude"],
                    longitude=live["longitude"], timestamp=live["timestamp"])
                fc = api.run_forecast(reading, prebuilt_feats=feats, include_shap=False)
                t_read = api._parse_usgs_dt(live["timestamp"].replace("Z", "+00:00"))
                for hf in fc.hourly_forecast:
                    h = hf.horizon_hours
                    if h not in HORIZONS:
                        continue
                    pred = hf.predicted_height_ft
                    obs = observed_at(raw[sid], t_read + timedelta(hours=h))
                    if obs is None:
                        continue
                    r = res[grp][arm][h]
                    now_ft = live.get("point_height_ft", live["current_height_ft"])
                    em, ep = abs(pred - obs), abs(now_ft - obs)
                    r["m"].append(em); r["p"].append(ep)
                    if abs(obs - now_ft) >= MOVED_FT:
                        r["mm"].append(em); r["pm"].append(ep)
        if k % 6 == 0:
            print(f"  {k + 1}/{len(times)} hours, {time.time() - started:.0f}s", flush=True)

    out = {"issue_hours": len(times), "from": str(times[-1]), "to": str(times[0]),
           "gauges": {"5min": len(five), "15min_control": min(args.control, len(fifteen))},
           "five_minute_gauges": five, "results": {}}
    for g, arms in res.items():
        for arm, hs in arms.items():
            for h, r in hs.items():
                if not r["m"]:
                    continue
                out["results"][f"{g}/{arm}/T+{h}h"] = {
                    "n": len(r["m"]), "mae_ft": round(float(np.mean(r["m"])), 4),
                    "persistence_mae_ft": round(float(np.mean(r["p"])), 4),
                    "moving_n": len(r["mm"]),
                    "mae_moving_ft": round(float(np.mean(r["mm"])), 3) if r["mm"] else None,
                    "persistence_mae_moving_ft": round(float(np.mean(r["pm"])), 3) if r["pm"] else None}
    for key, r in out["results"].items():
        print(f"{key:22s} n {r['n']:6d}  MAE {r['mae_ft']:.4f} vs persistence {r['persistence_mae_ft']:.4f}"
              f"  | moved n {r['moving_n']:5d}  {r['mae_moving_ft']} vs {r['persistence_mae_moving_ft']}")
    Path(args.out).write_text(json.dumps(out, indent=1))
    print(f"✓ {args.out}")


if __name__ == "__main__":
    main()
