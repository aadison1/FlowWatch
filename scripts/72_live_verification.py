#!/usr/bin/env python3
"""
Does the LIVE system forecast what then happens?

Every published number is a backtest on rows scripts/12 built. The scorecard
lists "how well the live system forecasts" as unknown: the live API builds
its own inputs from the USGS feed, and a train/serve defect (2026-10-05) once
made live forecasts much worse than the backtests without any number
noticing. This checks the running system against reality:

  record   save every new /forecast/statewide snapshot (each carries every
           gauge's live reading and its T+1..T+6 h forecast)
  score    for each forecast issued at snapshot time t for h hours ahead,
           the observed reading is the same gauge's live reading in the
           snapshot generated closest to t + h (within 10 min); compared
           with persistence (the reading at t), and severity class hits

Usage:
  python3 scripts/72_live_verification.py record --hours 5.5
  python3 scripts/72_live_verification.py score
Output:
  data/live_verification/snap_*.json.gz, data/live_verification.json
"""

import argparse
import gzip
import json
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

API = "http://127.0.0.1:8001"
DIR = Path("data/live_verification")
OUT = Path("data/live_verification.json")
MATCH_MIN = 10


def cmd_record(args):
    DIR.mkdir(parents=True, exist_ok=True)
    end = time.time() + args.hours * 3600
    seen = {p.name for p in DIR.glob("snap_*.json.gz")}
    while time.time() < end:
        try:
            d = json.load(urllib.request.urlopen(f"{API}/forecast/statewide", timeout=120))
            name = f"snap_{d['generated_utc'].replace(':', '').replace('-', '')}.json.gz"
            if name not in seen:
                keep = {"generated_utc": d["generated_utc"],
                        "stations": {k: {"cur": v.get("current_height_ft"), "data": v.get("data_status"),
                                         "official": v.get("threshold_confidence") == "official",
                                         "sev": v.get("current_severity"),
                                         "h": {str(x["h"]): [x.get("height_ft"), x.get("severity"), x.get("p_mod")]
                                               for x in v.get("hourly", [])}}
                                     for k, v in d["stations"].items()}}
                with gzip.open(DIR / name, "wt") as f:
                    json.dump(keep, f)
                seen.add(name)
                print(f"{datetime.utcnow():%H:%M} saved {name} ({len(keep['stations'])} gauges)", flush=True)
        except Exception as e:                       # the API restarting is not a reason to stop
            print(f"{datetime.utcnow():%H:%M} fetch failed: {type(e).__name__}", flush=True)
        time.sleep(300)


def cmd_score(args):
    snaps = []
    for p in sorted(DIR.glob("snap_*.json.gz")):
        with gzip.open(p, "rt") as f:
            d = json.load(f)
        snaps.append((datetime.strptime(d["generated_utc"], "%Y-%m-%dT%H:%M:%SZ"), d["stations"]))
    print(f"{len(snaps)} snapshots, {snaps[0][0]} → {snaps[-1][0]}" if snaps else "no snapshots")
    times = [t for t, _ in snaps]
    res = {}
    for h in range(1, 7):
        err_m, err_p, sev_ok, sev_n, n_moving, err_m_mv, err_p_mv = [], [], 0, 0, 0, [], []
        pairs = 0
        for t0, s0 in snaps:
            target = t0 + timedelta(hours=h)
            j = int(np.argmin([abs((t - target).total_seconds()) for t in times]))
            if abs((times[j] - target).total_seconds()) > MATCH_MIN * 60:
                continue
            pairs += 1
            s1 = snaps[j][1]
            for sid, a in s0.items():
                b = s1.get(sid)
                if not b or a.get("data") != "OK" or b.get("data") != "OK":
                    continue
                fc = (a["h"].get(str(h)) or [None])[0]
                if fc is None or a["cur"] is None or b["cur"] is None:
                    continue
                em, ep_ = abs(fc - b["cur"]), abs(a["cur"] - b["cur"])
                err_m.append(em); err_p.append(ep_)
                if abs(b["cur"] - a["cur"]) >= 0.25:          # the river actually moved
                    n_moving += 1; err_m_mv.append(em); err_p_mv.append(ep_)
                sev_n += 1
                sev_ok += (a["h"][str(h)][1] == b.get("sev"))
        if not err_m:
            continue
        res[f"T+{h}h"] = {"snapshot_pairs": pairs, "forecasts": len(err_m),
                          "mae_ft": float(np.mean(err_m)), "persistence_mae_ft": float(np.mean(err_p)),
                          "moving_forecasts": n_moving,
                          "mae_moving_ft": float(np.mean(err_m_mv)) if err_m_mv else None,
                          "persistence_mae_moving_ft": float(np.mean(err_p_mv)) if err_p_mv else None,
                          "severity_class_hit": sev_ok / sev_n}
        r = res[f"T+{h}h"]
        print(f"T+{h}h  pairs {pairs:3d}  n {len(err_m):6d}  MAE {r['mae_ft']:.4f} vs persistence "
              f"{r['persistence_mae_ft']:.4f} ft  | river moved ≥0.25 ft: n {n_moving}, MAE "
              f"{r['mae_moving_ft'] if r['mae_moving_ft'] is None else round(r['mae_moving_ft'], 3)} vs "
              f"{r['persistence_mae_moving_ft'] if r['persistence_mae_moving_ft'] is None else round(r['persistence_mae_moving_ft'], 3)}"
              f"  | class hit {r['severity_class_hit']:.4f}")
    OUT.write_text(json.dumps({"snapshots": len(snaps), "from": str(snaps[0][0]) if snaps else None,
                               "to": str(snaps[-1][0]) if snaps else None, "results": res}, indent=1))
    print(f"✓ {OUT}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--hours", type=float, default=5.5)
    sub.add_parser("score")
    args = ap.parse_args()
    {"record": cmd_record, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    main()
