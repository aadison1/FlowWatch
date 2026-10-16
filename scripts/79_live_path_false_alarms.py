#!/usr/bin/env python3
"""
Does the LIVE system page falsely more often than the backtest says?

The published false alarm rate (47.3%, scripts/47/70/77) comes from hourly
means. The live system reads raw readings — noisier, and at 5-minute gauges
much noisier — so a river sitting near its flood stage could flicker pages
that hourly rows never show. scripts/78 measured the warning side through
the live code; this measures the false side, where false pages come from:

  windows  (needs the drive) from the backtest's shipped stream at NWS's 336
           gauges on unseen time:
             false    every backtest alert not followed by moderate flooding
             quiet    every stretch with the river at or above its MINOR
                      stage but no backtest alert and no flood within 6 h —
                      where a noisy live input would page and hourly means
                      would not (capped at 48 h each; sampled if many)
  replay   (bundle + network) each window through the live code (scripts/78's
           LivePath, data 42 min old as today), every 15 min:
             - does the live system page at a backtest false alarm?
             - does it page where the backtest stayed quiet?
           A live page is false if no archived reading reaches the moderate
           stage within 6 h of it.

  live false pages ≈ (backtest false alarms the live system repeats, counted
                      as live episodes) + (live-only pages in quiet stretches,
                      scaled up if sampled); live FAR = live false /
                      (live false + the backtest's true pages)

Usage:
  python3 scripts/79_live_path_false_alarms.py windows
  python3 scripts/79_live_path_false_alarms.py replay [--quiet-sample 150]
Output:
  data/live_path_false_windows.json, data/live_path_false_alarms.json
"""

import argparse
import importlib
import json
import random
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
lpf = importlib.import_module("78_live_path_flood_replay")
ep = lpf.ep

WINDOWS = Path("data/live_path_false_windows.json")
OUT = Path("data/live_path_false_alarms.json")
PAD_H = 3                  # replay this long either side of a window
LOOKAHEAD_H = lpf.LOOKAHEAD_H
QUIET_CAP_H = 48
DELAY_MIN = 42
MINOR = 2


def cmd_windows(args):
    false_w, quiet_w = [], []
    true_alerts = all_alerts = 0
    for sid, st, t0, hours, cur, obs, fire in lpf.backtest_streams():
        events = ep.episodes(obs >= lpf.HIGH, hours)
        alerts = ep.episodes(fire, hours)
        all_alerts += len(alerts)
        near = np.zeros(len(hours), dtype=bool)
        for a0, a1 in alerts:
            near |= (hours >= a0 - LOOKAHEAD_H) & (hours <= a1 + LOOKAHEAD_H)
            is_true = any(a0 <= e1 and a1 >= e0 - LOOKAHEAD_H for e0, e1 in events)
            true_alerts += is_true
            if not is_true:
                false_w.append({"station_id": sid.zfill(8) if len(sid) <= 8 else sid.zfill(10),
                                "start": str(t0 + timedelta(hours=float(a0))),
                                "end": str(t0 + timedelta(hours=float(a1))),
                                "moderate_stage": float(st[2])})
        for e0, e1 in events:
            near |= (hours >= e0 - LOOKAHEAD_H) & (hours <= e1 + LOOKAHEAD_H)
        for q0, q1 in ep.episodes((obs >= MINOR) & ~near, hours):
            quiet_w.append({"station_id": sid.zfill(8) if len(sid) <= 8 else sid.zfill(10),
                            "start": str(t0 + timedelta(hours=float(q0))),
                            "end": str(t0 + timedelta(hours=float(min(q1, q0 + QUIET_CAP_H)))),
                            "hours": float(q1 - q0 + 1), "moderate_stage": float(st[2])})
    out = {"backtest": {"alerts": all_alerts, "true": true_alerts, "false": len(false_w)},
           "false_windows": false_w, "quiet_windows": quiet_w}
    WINDOWS.write_text(json.dumps(out, indent=1))
    print(f"backtest: {all_alerts} pages, {true_alerts} true, {len(false_w)} false; "
          f"{len(quiet_w)} quiet stretches at/above minor stage ({sum(w['hours'] for w in quiet_w):.0f} h)")
    print(f"✓ {WINDOWS}")


def live_pages(lp, w):
    """Live paging episodes in a window, each marked true/false against the archive."""
    sid = w["station_id"]
    t_a = datetime.fromisoformat(w["start"]) - timedelta(hours=PAD_H)
    t_b = datetime.fromisoformat(w["end"]) + timedelta(hours=PAD_H)
    raw = lp.fetch(sid, t_a - timedelta(hours=49), t_b + timedelta(hours=LOOKAHEAD_H + 1))
    if sid not in raw:
        return None
    pts = lpf.readings_of(lp.api, raw[sid])
    eps = lp.episodes(raw, sid, t_a, t_b, DELAY_MIN)
    for e in eps:
        e["true"] = any(e["start"] - timedelta(hours=1) <= t <= e["end"] + timedelta(hours=LOOKAHEAD_H)
                        and v >= w["moderate_stage"] for t, v in pts)
    return [{"start": str(e["start"]), "end": str(e["end"]), "by": e["by"], "true": e["true"]} for e in eps]


def cmd_replay(args):
    W = json.loads(WINDOWS.read_text())
    lp = lpf.LivePath()
    quiet = W["quiet_windows"]
    sample = quiet if args.quiet_sample >= len(quiet) else random.Random(0).sample(quiet, args.quiet_sample)
    res = {"false": [], "quiet": []}
    started = time.time()
    for kind, ws in (("false", W["false_windows"]), ("quiet", sample)):
        for n, w in enumerate(ws):
            res[kind].append({**w, "live": live_pages(lp, w)})
            if (n + 1) % 25 == 0:
                print(f"  {kind} {n + 1}/{len(ws)}, {time.time() - started:.0f}s", flush=True)
            time.sleep(0.3)

    bt = W["backtest"]
    f_done = [r for r in res["false"] if r["live"] is not None]
    q_done = [r for r in res["quiet"] if r["live"] is not None]
    repeats = [r for r in f_done if any(not e["true"] for e in r["live"])]
    live_false_at_bt_false = sum(sum(not e["true"] for e in r["live"]) for r in f_done)
    q_false = sum(sum(not e["true"] for e in r["live"]) for r in q_done)
    q_scale = len(quiet) / len(q_done) if q_done else float("nan")
    f_scale = len(W["false_windows"]) / len(f_done) if f_done else float("nan")
    # Quiet stretches are capped at 48 h for the replay, so scale two ways
    # and report both: by stretch count (pages come mostly as a river first
    # rises into minor flooding) and by hour (pages spread evenly in time).
    hrs = lambda w: (datetime.fromisoformat(w["end"]) - datetime.fromisoformat(w["start"])).total_seconds() / 3600 + 1
    q_hours_replayed = sum(hrs(r) for r in q_done)
    q_hours_total = sum(w["hours"] for w in quiet)
    est_by_count = live_false_at_bt_false * f_scale + q_false * q_scale
    est_by_hour = live_false_at_bt_false * f_scale + (q_false / q_hours_replayed * q_hours_total
                                                       if q_hours_replayed else float("nan"))
    est_false = est_by_count
    summary = {
        "data_delay_min": DELAY_MIN,
        "backtest": {**bt, "far": bt["false"] / bt["alerts"]},
        "backtest_false_alarms_replayed": len(f_done),
        "of_them_live_also_pages_falsely": len(repeats),
        "live_false_pages_at_those_windows": live_false_at_bt_false,
        "quiet_stretches": len(quiet), "quiet_replayed": len(q_done),
        "live_only_false_pages_in_sample": q_false,
        "quiet_hours_replayed": round(q_hours_replayed), "quiet_hours_total": round(q_hours_total),
        "estimated_live_false_pages": {"by_stretch_count": round(est_by_count, 1),
                                       "by_hour": round(est_by_hour, 1)},
        "estimated_live_far": {"by_stretch_count": round(est_by_count / (est_by_count + bt["true"]), 3),
                               "by_hour": round(est_by_hour / (est_by_hour + bt["true"]), 3)},
        "note": "true pages taken from the backtest (a data delay moves pages, not counts); "
                "live false pages from the replays, quiet-stretch pages scaled by the sampling fraction",
    }
    OUT.write_text(json.dumps({"summary": summary, **res}, indent=1, default=str))
    print(json.dumps(summary, indent=1))
    print(f"✓ {OUT}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("windows")
    r = sub.add_parser("replay")
    r.add_argument("--quiet-sample", type=int, default=200)
    args = ap.parse_args()
    {"windows": cmd_windows, "replay": cmd_replay}[args.cmd](args)


if __name__ == "__main__":
    main()
