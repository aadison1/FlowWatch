#!/usr/bin/env python3
"""
Does the LIVE system forecast what then happens?

Every published number is a backtest on rows scripts/12 built. The live API
builds its own inputs from the USGS feed, and a train/serve defect
(2026-10-05) once made live forecasts much worse than the backtests without
any number noticing. This checks the running system against reality:

  record   save every new /forecast/statewide snapshot (each carries every
           gauge's live reading and its T+1..T+6 h forecast)
  score    for each forecast issued at snapshot time t for h hours ahead,
           the observed reading is the same gauge's live reading in the
           snapshot generated closest to t + h (within 10 min); compared
           with persistence (the reading at t), and severity class hits

Since 2026-10-15 scripts/48 runs this continuously (record_once every
dispatch cycle, score_dir hourly over the last 7 days, written to
<state>/live_skill.json and served in /health as `live_skill`), so live
accuracy is monitored rather than measured once.

Usage:
  python3 scripts/72_live_verification.py record --hours 5.5
  python3 scripts/72_live_verification.py score [--dir DIR]
Output:
  data/live_verification/snap_*.json.gz, data/live_verification.json
"""

import argparse
import gzip
import json
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

API = "http://127.0.0.1:8001"
DIR = Path("data/live_verification")
OUT = Path("data/live_verification.json")
MATCH_MIN = 10
MOVED_FT = 0.25


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def compact(d: dict) -> dict:
    """What scoring needs from a statewide snapshot, ~64 KB gzipped."""
    return {"generated_utc": d["generated_utc"],
            "stations": {k: {"cur": v.get("current_height_ft"), "data": v.get("data_status"),
                             "official": v.get("threshold_confidence") == "official",
                             "sev": v.get("current_severity"),
                             "h": {str(x["h"]): [x.get("height_ft"), x.get("severity"), x.get("p_mod")]
                                   for x in v.get("hourly", [])}}
                         for k, v in d["stations"].items()}}


def record_once(api: str, directory: Path) -> str | None:
    """Save the current statewide snapshot if it is new; the file name, or None."""
    directory.mkdir(parents=True, exist_ok=True)
    d = json.load(urllib.request.urlopen(f"{api}/forecast/statewide", timeout=120))
    name = f"snap_{d['generated_utc'].replace(':', '').replace('-', '')}.json.gz"
    path = directory / name
    if path.exists():
        return None
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as f:
        json.dump(compact(d), f)
    tmp.replace(path)
    return name


def prune(directory: Path, days: float = 7.0) -> int:
    """Delete snapshots older than `days` (scoring needs at most 6 h + the window)."""
    cutoff = _now() - timedelta(days=days)
    gone = 0
    for p in directory.glob("snap_*.json.gz"):
        try:
            t = datetime.strptime(p.name[5:20], "%Y%m%dT%H%M%S")
        except ValueError:
            continue
        if t < cutoff:
            p.unlink(missing_ok=True)
            gone += 1
    return gone


def score_dir(directory: Path) -> dict:
    """Live MAE against persistence and severity-class hits, per horizon."""
    snaps = []
    for p in sorted(directory.glob("snap_*.json.gz")):
        try:
            with gzip.open(p, "rt") as f:
                d = json.load(f)
        except (OSError, json.JSONDecodeError, EOFError):
            continue
        snaps.append((datetime.strptime(d["generated_utc"], "%Y-%m-%dT%H:%M:%SZ"), d["stations"]))
    out = {"snapshots": len(snaps), "from": str(snaps[0][0]) if snaps else None,
           "to": str(snaps[-1][0]) if snaps else None, "results": {}}
    if len(snaps) < 2:
        return out
    times = np.array([t.timestamp() for t, _ in snaps])
    for h in range(1, 7):
        em, ep, em_mv, ep_mv, hit, n_cls, pairs = [], [], [], [], 0, 0, 0
        for t0, s0 in snaps:
            target = t0.timestamp() + 3600 * h
            j = int(np.argmin(np.abs(times - target)))
            if abs(times[j] - target) > MATCH_MIN * 60:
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
                e_m, e_p = abs(fc - b["cur"]), abs(a["cur"] - b["cur"])
                em.append(e_m); ep.append(e_p)
                if abs(b["cur"] - a["cur"]) >= MOVED_FT:
                    em_mv.append(e_m); ep_mv.append(e_p)
                n_cls += 1
                hit += a["h"][str(h)][1] == b.get("sev")
        if em:
            out["results"][f"T+{h}h"] = {
                "snapshot_pairs": pairs, "forecasts": len(em),
                "mae_ft": round(float(np.mean(em)), 4), "persistence_mae_ft": round(float(np.mean(ep)), 4),
                "moving_forecasts": len(em_mv),
                "mae_moving_ft": round(float(np.mean(em_mv)), 3) if em_mv else None,
                "persistence_mae_moving_ft": round(float(np.mean(ep_mv)), 3) if ep_mv else None,
                "severity_class_hit": round(hit / n_cls, 4)}
    return out


def cmd_record(args):
    end = time.time() + args.hours * 3600
    while time.time() < end:
        try:
            name = record_once(API, Path(args.dir))
            if name:
                print(f"{_now():%H:%M} saved {name}", flush=True)
        except Exception as e:                       # the API restarting is not a reason to stop
            print(f"{_now():%H:%M} fetch failed: {type(e).__name__}", flush=True)
        time.sleep(300)


def cmd_score(args):
    res = score_dir(Path(args.dir))
    print(f"{res['snapshots']} snapshots, {res['from']} → {res['to']}")
    for k, r in res["results"].items():
        print(f"{k}  pairs {r['snapshot_pairs']:3d}  n {r['forecasts']:6d}  MAE {r['mae_ft']:.4f} vs persistence "
              f"{r['persistence_mae_ft']:.4f} ft  | river moved ≥{MOVED_FT} ft: n {r['moving_forecasts']}, MAE "
              f"{r['mae_moving_ft']} vs {r['persistence_mae_moving_ft']}  | class hit {r['severity_class_hit']:.4f}")
    OUT.write_text(json.dumps(res, indent=1))
    print(f"✓ {OUT}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--hours", type=float, default=5.5)
    r.add_argument("--dir", default=str(DIR))
    s = sub.add_parser("score")
    s.add_argument("--dir", default=str(DIR))
    args = ap.parse_args()
    {"record": cmd_record, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    main()
