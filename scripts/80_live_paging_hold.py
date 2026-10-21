#!/usr/bin/env python3
"""
Should a forecast call be held for a poll before it pages?

scripts/79 found the live system pages falsely more than the backtest says
(estimated live FAR 59–72% vs 47.3%): at gauges sitting near a threshold the
forecast's chance of moderate flooding crosses 20% for a single 15-minute
poll, drops, and crosses again — each one a page. The backtest, hourly and
on hourly means, cannot see that. The dispatcher already holds calls 4+ h
out for 60 min before they page; calls under 4 h page at first sight.

This scores holding calls under 4 h too — they must still be there `hold`
minutes later — on the same live-path harness and the same floods, false-
alarm windows and quiet sample as scripts/78/79 (data 42 min old). Upstream
waves, CRITICAL calls and rivers already flooding never wait.

  hold 0   shipped
  hold 15  one more poll
  hold 30  two more polls

Usage (bundle + network; scripts/78 events and scripts/79 windows first):
  python3 scripts/80_live_paging_hold.py [--holds 0,15,30] [--quiet-sample 200]
Output:
  data/live_paging_hold.json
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
fa = importlib.import_module("79_live_path_false_alarms")

OUT = Path("data/live_paging_hold.json")
DALLAS_OUT = Path("data/live_paging_hold_dallas.json")
DELAY = fa.DELAY_MIN


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--holds", default="0,15,30")
    ap.add_argument("--taus", default="0.2",
                    help="paging thresholds (scripts/33 --min-probability) to score")
    ap.add_argument("--clear-polls", default="8",
                    help="quiet polls before an episode closes (scripts/33 --clear-polls); "
                         "each combination with --holds is scored")
    ap.add_argument("--quiet-sample", type=int, default=200)
    ap.add_argument("--out", default=None)
    ap.add_argument("--dallas", action="store_true",
                    help="Dallas County's official gauges only, every quiet stretch "
                         "(no sampling); writes data/live_paging_hold_dallas.json")
    args = ap.parse_args()
    holds = [(int(h), int(c), float(t)) for h in args.holds.split(",") for c in args.clear_polls.split(",")
             for t in args.taus.split(",")]

    def run(fn, hold, *a, **k):
        lp.disp.ALERT_TAU = hold[2]
        return fn(*a, short_hold_min=hold[0], clear_polls=hold[1], **k)
    lp = lpf.LivePath()
    events = json.loads(lpf.EVENTS.read_text())["events"]
    W = json.loads(fa.WINDOWS.read_text())
    if args.dallas:
        keep = {str(g).lstrip("0") for g in json.loads(Path("data/dallas_official_gauges.json").read_text())["gauge_ids"]}
        events = [e for e in events if e["station_id"].lstrip("0") in keep]
        W = {**W, **{k: [w for w in W[k] if w["station_id"].lstrip("0") in keep]
                     for k in ("false_windows", "quiet_windows")}}
        args.quiet_sample = len(W["quiet_windows"])
    out = Path(args.out or (DALLAS_OUT if args.dallas else OUT))
    quiet = W["quiet_windows"]
    sample = quiet if args.quiet_sample >= len(quiet) else random.Random(0).sample(quiet, args.quiet_sample)
    look = timedelta(hours=lpf.LOOKAHEAD_H)
    leads = {h: [] for h in holds}
    true_pages = {h: 0 for h in holds}          # live pages that warned for a flood
    false_bt = {h: 0 for h in holds}
    false_q = {h: 0 for h in holds}
    q_hours = 0.0
    started = time.time()

    for n, ev in enumerate(events):
        sid = ev["station_id"]
        oh = datetime.fromisoformat(ev["onset_hour_utc"])
        raw = lp.fetch(sid, oh - timedelta(hours=lpf.WINDOW_BEFORE_H + 49), oh + timedelta(hours=lpf.WINDOW_AFTER_H + 1))
        if sid not in raw:
            continue
        onset = next((t for t, v in lpf.readings_of(lp.api, raw[sid])
                      if oh - timedelta(hours=1) <= t and v >= ev["moderate_stage"]), None)
        if onset is None:
            continue
        for hold in holds:
            eps = run(lp.episodes, hold, raw, sid, oh - timedelta(hours=lpf.WINDOW_BEFORE_H),
                      onset + timedelta(hours=lpf.WINDOW_AFTER_H), DELAY)
            warn = [e for e in eps if e["end"] >= onset - look]
            true_pages[hold] += len(warn)
            leads[hold].append((onset - min(e["start"] for e in warn)).total_seconds() / 3600 if warn else np.nan)
        if (n + 1) % 25 == 0:
            print(f"  floods {n + 1}/{len(events)}, {time.time() - started:.0f}s", flush=True)

    def window_false(w, hold):
        sid = w["station_id"]
        t_a = datetime.fromisoformat(w["start"]) - timedelta(hours=fa.PAD_H)
        t_b = datetime.fromisoformat(w["end"]) + timedelta(hours=fa.PAD_H)
        eps = run(lp.episodes, hold, w["_raw"], sid, t_a, t_b, DELAY)
        pts = w["_pts"]
        return sum(not any(e["start"] - timedelta(hours=1) <= t <= e["end"] + look and v >= w["moderate_stage"]
                           for t, v in pts) for e in eps)

    for kind, ws in (("false", W["false_windows"]), ("quiet", sample)):
        for n, w in enumerate(ws):
            sid = w["station_id"]
            t_a = datetime.fromisoformat(w["start"]) - timedelta(hours=fa.PAD_H)
            t_b = datetime.fromisoformat(w["end"]) + timedelta(hours=fa.PAD_H)
            raw = lp.fetch(sid, t_a - timedelta(hours=49), t_b + look + timedelta(hours=1))
            if sid not in raw:
                continue
            w = {**w, "_raw": raw, "_pts": lpf.readings_of(lp.api, raw[sid])}
            if kind == "quiet":
                q_hours += (datetime.fromisoformat(w["end"]) - datetime.fromisoformat(w["start"])).total_seconds() / 3600 + 1
            for hold in holds:
                (false_bt if kind == "false" else false_q)[hold] += window_false(w, hold)
            if (n + 1) % 25 == 0:
                print(f"  {kind} {n + 1}/{len(ws)}, {time.time() - started:.0f}s", flush=True)

    bt = W["backtest"]
    q_total_h = sum(w["hours"] for w in quiet)
    res = {}
    for hold in holds:
        L = np.array(leads[hold], float)
        by_count = false_bt[hold] + false_q[hold] * len(quiet) / len(sample)
        by_hour = false_bt[hold] + false_q[hold] / q_hours * q_total_h
        tp = true_pages[hold]
        key = (str(hold[0]) + ("" if hold[1] == lpf.SHIPPED_CLEAR_POLLS else f"/clear{hold[1]}")
               + ("" if abs(hold[2] - 0.2) < 1e-9 else f"/tau{hold[2]:g}"))
        res[key] = {
            "floods": len(L), "warned_before_onset": round(float((L > 0).mean()), 3),
            "warned_1h_before": round(float((L >= 1).mean()), 3),
            "median_lead_h": float(np.nanmedian(L)),
            "live_true_pages": tp,
            "false_pages_at_backtest_false_windows": false_bt[hold],
            "false_pages_in_quiet_sample": false_q[hold],
            # denominator: the live system's own true pages (it can page more
            # than once ahead of a flood, as it can before a false alarm)
            "estimated_live_far": {"by_stretch_count": round(by_count / (by_count + tp), 3),
                                   "by_hour": round(by_hour / (by_hour + tp), 3)}}
        r = res[key]
        print(f"tau {hold[2]:g}, hold {hold[0]:2d} min, clear {hold[1]}: before onset {r['warned_before_onset']:.1%}, >=1 h {r['warned_1h_before']:.1%}, "
              f"median {r['median_lead_h']} h | false: {false_bt[hold]} at backtest false windows, "
              f"{false_q[hold]} in quiet sample; {tp} true pages | live FAR {r['estimated_live_far']}")
    prior = json.loads(out.read_text())["results"] if out.exists() else {}
    out.write_text(json.dumps({"data_delay_min": DELAY, "results": {**prior, **res}}, indent=1))
    print(f"✓ {out}")


if __name__ == "__main__":
    main()
