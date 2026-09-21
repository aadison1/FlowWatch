#!/usr/bin/env python3
"""
What a "false alarm" was actually wrong by.

`scripts/28` and `scripts/29` score an alert false whenever the observed
severity never reached HIGH. That is the right definition, but it flattens two
very different mistakes into one number:

  Trinity Rv at Dallas peaked at 37.05 ft in the test period against a 38.0 ft
  HIGH threshold. It never crossed, so all nine of the model's HIGH alerts
  there score as false alarms -- a 100% false alarm rate on the single most
  important gauge in the Dallas pitch. The river was 0.95 ft short on a gauge
  that ranges 11-37 ft.

An emergency manager who was told "major flooding" while the Trinity sat one
foot under its moderate stage was not sent to a dry riverbed. Calling that
identical to an alert raised while the river is at its median level is not
honest in either direction: it overstates the failure here, and it would
understate it somewhere a gauge really was at baseline.

So this reclassifies every false alert episode by how close the river actually
came, using the observed severity during the episode window:

  near_miss    observed reached MODERATE -- one class below the alert
  low          observed reached LOW
  quiet        observed never left NONE -- the alert has no support at all

`quiet` is the number that should worry anyone. `near_miss` is a calibration
problem, not a credibility problem.

Reads the episode intervals `scripts/29` cached, so it does not re-run the
model and needs no GPU-scale time -- a couple of minutes over the parquets.

Usage:
  python3 scripts/30_near_miss_decomposition.py [--horizons 1,3,6]
Output:
  data/false_alarm_decomposition.json
"""

import argparse
import json
import sys
import warnings
from collections import defaultdict
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")
cl = import_module("29_county_alert_load")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
CACHE_FILE  = Path("data/episode_intervals.json")
OUT_FILE    = Path("data/false_alarm_decomposition.json")

LABELS = {0: "quiet", 1: "low", 2: "near_miss"}


def classify(max_sev: int) -> str:
    """An alert episode's worst observed severity -> what it was wrong by."""
    return LABELS.get(int(max_sev), "hit")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--horizons", default="1,3,6")
    ap.add_argument("--rule", default="shipped", choices=["shipped", "classifier"])
    ap.add_argument("--cache", default=str(CACHE_FILE))
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]

    print("=" * 70)
    print(f"FALSE ALARM DECOMPOSITION  (rule: {args.rule})")
    print("=" * 70)

    cache = json.loads(Path(args.cache).read_text())
    cutoff = ep.train_test_cutoff()
    print(f"  cutoff {cutoff}, tolerance {ep.MATCH_TOLERANCE_H}h\n")

    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str, "county_code": str})
    sdf["station_id"] = sdf["station_id"].str.strip()
    sdf["county_code"] = sdf["county_code"].fillna("").str.strip()
    sources = dict(zip(sdf["station_id"], sdf["source"]))
    counties = dict(zip(sdf["station_id"], sdf["county_code"]))
    names = dict(zip(sdf["station_id"], sdf["station_name"]))

    # [scope][horizon][label] -> count
    counts = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    worst = defaultdict(list)   # per-station quiet-alert counts, for naming names

    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    for i, f in enumerate(files):
        sid = f.stem.lstrip("0") or f.stem
        needed = any(sid in cache.get(f"{args.rule}|{h}", {}) for h in horizons)
        if not needed:
            continue
        official = sources.get(sid) in ("nws", "nws_spatial")
        cols = ["datetime"] + [f"target_severity_{h}h" for h in horizons]
        try:
            df = pd.read_parquet(f, columns=cols)
        except Exception as e:
            print(f"  ⚠  {f.name}: {e}")
            continue
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff].sort_values("datetime")
        if len(df) < 24:
            continue
        hours_all = ((df["datetime"] - cl.EPOCH).dt.total_seconds() // 3600).to_numpy()

        for h in horizons:
            entry = cache.get(f"{args.rule}|{h}", {}).get(sid)
            if not entry:
                continue
            y = df[f"target_severity_{h}h"].to_numpy()
            valid = np.isfinite(y)
            hours, sev = hours_all[valid], y[valid]
            events = [tuple(e) for e in entry["events"]]

            tol = ep.MATCH_TOLERANCE_H
            for a0, a1 in entry["alerts"]:
                # False = matches no event, by scripts/28's own predicate, so
                # the two scripts cannot drift apart on what counts as a hit.
                if any(ep.overlaps((a0, a1), e) for e in events):
                    continue
                win = (hours >= a0 - tol) & (hours <= a1 + tol)
                label = classify(sev[win].max() if win.any() else 0)
                counts["all"][h][label] += 1
                if official:
                    counts["official"][h][label] += 1
                if counties.get(sid) == cl.DALLAS_FIPS:
                    counts["dallas"][h][label] += 1
                if label == "quiet" and h == horizons[0]:
                    worst[sid] += [1]

        if (i + 1) % 200 == 0:
            print(f"  [{i+1:4d}/{len(files)}]")

    result = {
        "rule": args.rule,
        "cutoff_utc": str(cutoff),
        "definition": {k: v for k, v in LABELS.items()},
        "counts": {s: {str(h): dict(d) for h, d in hs.items()} for s, hs in counts.items()},
    }
    Path(args.out).write_text(json.dumps(result, indent=2))

    print("\n" + "=" * 70)
    print("WHAT THE FALSE ALARMS WERE WRONG BY")
    print("=" * 70)
    for scope in ("official", "all", "dallas"):
        if scope not in counts:
            continue
        print(f"\n{scope}")
        for h in horizons:
            d = counts[scope][h]
            tot = sum(d.values())
            if not tot:
                continue
            nm, lo, q = d.get("near_miss", 0), d.get("low", 0), d.get("quiet", 0)
            print(f"  T+{h}h  n={tot:5d}   "
                  f"near-miss {nm:5d} ({nm/tot:5.1%})   "
                  f"low {lo:5d} ({lo/tot:5.1%})   "
                  f"quiet {q:5d} ({q/tot:5.1%})")

    print("\n" + "=" * 70)
    print(f"GAUGES WITH THE MOST UNSUPPORTED (quiet) ALERTS — T+{horizons[0]}h")
    print("=" * 70)
    top = sorted(((sum(v), k) for k, v in worst.items()), reverse=True)[:12]
    for n, sid in top:
        print(f"  {sid:11s} {str(names.get(sid,''))[:40]:40s} "
              f"{sources.get(sid,'?'):18s} {n:4d}")

    print(f"\n✓ Saved {args.out}")


if __name__ == "__main__":
    main()
