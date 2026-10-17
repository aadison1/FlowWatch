#!/usr/bin/env python3
"""
The live false alarm rate, measured rather than estimated from a sample.

scripts/79/80 put the shipped system's live false alarm rate at 46–53%: the
backtest's false alarms replayed in full, but quiet stretches (river at or
above minor, no backtest page) sampled 200 of 952 and capped at 48 h, then
scaled two ways — and the rest of the record not looked at at all. This
replaces the sample with a complete pass over everywhere a live page could
plausibly come:

  windows  (needs the drive) every hour, at NWS's 336 gauges on unseen time,
           that is not already covered (within 3 h of a backtest page — those
           are scripts/79's false windows — or within 6 h of a flood) and
           where EITHER the backtest's chance of moderate flooding reached 5%
           at a paging horizon, OR an official gauge upstream was at moderate
           and up >= 6 ft in 3 h, OR the river was at/above minor stage.
           A live page needs a 20% chance; the screen is checked against the
           live-only pages scripts/79 found in its sample.
  replay   (bundle + network) every window, in full, through the live code
           with the shipped policy (one-poll hold, data 42 min old); a page
           starting inside a window is false unless an archived reading
           reaches the moderate stage within 6 h after it.

  live false pages = scripts/80's false pages at the backtest false windows
                     (shipped hold) + the pages found here, no scaling;
  live FAR = that / (that + scripts/80's live true pages)

Usage:
  python3 scripts/82_live_far_full.py windows
  python3 scripts/82_live_far_full.py replay [--limit N]
Output:
  data/live_far_windows.json, data/live_far_full.json
"""

import argparse
import importlib
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
lpf = importlib.import_module("78_live_path_flood_replay")
ep = lpf.ep

WINDOWS = Path("data/live_far_windows.json")
OUT = Path("data/live_far_full.json")
SCREEN_TAU = 0.05
ALERT_PAD_H = 3            # scripts/79 replays backtest false alarms +-3 h
EVENT_PAD_H = 6
MERGE_GAP_H = 3
MINOR = 2
DELAY = 42


def cmd_windows(args):
    wins, hours_total = [], 0.0
    screen_at = {}                                  # sid -> set of screened hour stamps
    for sid, st, t0, hours, cur, obs, fire, screen in lpf.backtest_streams(screen_tau=SCREEN_TAU):
        alerts = ep.episodes(fire, hours)
        events = ep.episodes(obs >= lpf.HIGH, hours)
        covered = np.zeros(len(hours), dtype=bool)
        for a0, a1 in alerts:
            covered |= (hours >= a0 - ALERT_PAD_H) & (hours <= a1 + ALERT_PAD_H)
        for e0, e1 in events:
            covered |= (hours >= e0 - EVENT_PAD_H) & (hours <= e1 + EVENT_PAD_H)
        mask = (screen | (obs >= MINOR)) & ~covered
        full_sid = sid.zfill(8) if len(sid) <= 8 else sid.zfill(10)
        screen_at[full_sid] = {str(t0 + timedelta(hours=float(h)))[:13] for h in hours[screen | (obs >= MINOR)]}
        merged = []
        for w0, w1 in ep.episodes(mask, hours):
            if merged and w0 - merged[-1][1] <= MERGE_GAP_H:
                merged[-1][1] = w1
            else:
                merged.append([w0, w1])
        for w0, w1 in merged:
            wins.append({"station_id": full_sid, "start": str(t0 + timedelta(hours=float(w0))),
                         "end": str(t0 + timedelta(hours=float(w1))), "moderate_stage": float(st[2])})
            hours_total += w1 - w0 + 1
    # Check the screen against the live-only pages scripts/79 found in its sample
    hit = miss = 0
    try:
        q = json.loads(Path("data/live_path_false_alarms.json").read_text())["quiet"]
        for r in q:
            for e in r.get("live") or []:
                if e["true"]:
                    continue
                t = datetime.fromisoformat(e["start"])
                near = {str(t + timedelta(hours=k))[:13] for k in (-1, 0, 1)}
                if near & screen_at.get(r["station_id"], set()):
                    hit += 1
                else:
                    miss += 1
    except (OSError, KeyError, ValueError):
        pass
    WINDOWS.write_text(json.dumps({"windows": wins, "hours": hours_total,
                                   "screen_check": {"live_only_pages_in_screen": hit, "outside": miss}}, indent=1))
    print(f"{len(wins)} windows, {hours_total:.0f} h to replay; screen covers {hit} of {hit + miss} "
          f"live-only pages scripts/79 found")
    print(f"✓ {WINDOWS}")


def cmd_replay(args):
    W = json.loads(WINDOWS.read_text())
    wins = W["windows"][: args.limit]
    lp = lpf.LivePath()
    look = timedelta(hours=6)
    false_pages, true_pages, done, started = [], 0, 0, time.time()
    for n, w in enumerate(wins):
        sid = w["station_id"]
        a = datetime.fromisoformat(w["start"])
        b = datetime.fromisoformat(w["end"])
        raw = lp.fetch(sid, a - timedelta(hours=50), b + look + timedelta(hours=1))
        if sid not in raw:
            continue
        done += 1
        pts = lpf.readings_of(lp.api, raw[sid])
        # start an hour early so a call already held at the window edge can mature;
        # count only pages that START inside the window
        for e in lp.episodes(raw, sid, a - timedelta(hours=1), b, DELAY):
            if not (a <= e["start"] <= b + timedelta(minutes=59)):
                continue
            true = any(e["start"] - timedelta(hours=1) <= t <= e["end"] + look and v >= w["moderate_stage"]
                       for t, v in pts)
            if true:
                true_pages += 1
            else:
                false_pages.append({"station_id": sid, "start": str(e["start"]), "end": str(e["end"]), "by": e["by"]})
        if (n + 1) % 50 == 0:
            print(f"  {n + 1}/{len(wins)} windows, {len(false_pages)} false pages so far, "
                  f"{time.time() - started:.0f}s", flush=True)
        time.sleep(0.2)
    hold = json.loads(Path("data/live_paging_hold.json").read_text())["results"][str(lpf.SHIPPED_SHORT_HOLD_MIN)]
    f_bt, tp = hold["false_pages_at_backtest_false_windows"], hold["live_true_pages"]
    total_false = f_bt + len(false_pages)
    summary = {"windows": len(wins), "replayed": done, "hours": W["hours"],
               "screen_check": W.get("screen_check"),
               "false_pages_outside_backtest_alerts": len(false_pages),
               "true_pages_found_in_windows": true_pages,
               "false_pages_at_backtest_false_windows": f_bt, "live_true_pages": tp,
               "live_false_pages_total": total_false,
               "live_far": round(total_false / (total_false + tp), 3) if tp else None,
               "years": 2.6, "gauges": 336}
    OUT.write_text(json.dumps({"summary": summary, "false_pages": false_pages}, indent=1))
    print(json.dumps(summary, indent=1))
    print(f"✓ {OUT}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("windows")
    r = sub.add_parser("replay")
    r.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    {"windows": cmd_windows, "replay": cmd_replay}[args.cmd](args)


if __name__ == "__main__":
    main()
