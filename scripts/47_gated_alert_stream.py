#!/usr/bin/env python3
"""
Episode false alarms of what actually pages someone, not of raw model calls.

scripts/28 counts every hour the shipped severity rule says HIGH+. But the
dispatcher (scripts/33) does not page on every such hour: at official gauges
it drops a HIGH whose confidence_pct is under 25% (a CRITICAL always pages).
That floor was invisible to every episode metric so far, and it matters more
from v7 on, for a specific reason:

  v7's class-weighted classifier made T+6h episode FAR at official gauges
  worse than v5's — 52.3% -> 64.2%, +25% alerts, mostly short flickers — and
  also inflated the probabilities confidence_pct is read from (scripts/46).
  A flicker at inflated confidence clears the floor; the same flicker at an
  honest confidence may not. So whether v7's T+6h cost is real for an
  operator depends on the confidence being calibrated.

This reproduces the API's per-hour confidence exactly enough to gate on:
shipped severity = max(classifier, threshold-from-height), confidence =
100 * p[shipped class] minus the interval-width penalty, clipped to [10, 99]
— then applies the floor, and scores episodes as scripts/28 does. It omits
the data-quality and horizon-reliability ceilings, which only ever lower
confidence, so the gated counts here are an upper bound on what would page.

Usage:
  python3 scripts/47_gated_alert_stream.py \\
      --bundle v5=models/forecast_model_xgb_v5.pkl \\
      --bundle v7=models/forecast_model_xgb_v7.pkl \\
      [--calibration data/confidence_calibration.json] [--floors 0,25]
Output:
  data/gated_alert_stream.json
"""

import argparse
import json
import sys
from collections import defaultdict
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")
calib = import_module("46_confidence_calibration")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE    = Path("data/gated_alert_stream.json")
HORIZONS    = (1, 3, 6)
HIGH, CRITICAL = 3, 4
OFFICIAL    = ("nws", "nws_spatial")


def api_confidence(p_reported, pred_h, q10, q90, current):
    """scripts/14's confidence_pct, less the ceilings (which only lower it)."""
    lo, hi = np.minimum(q10, q90), np.maximum(q10, q90)
    lo, hi = np.minimum(lo, pred_h), np.maximum(hi, pred_h)
    penalty = np.minimum(30.0, (hi - lo) / np.maximum(0.1, current) * 30.0)
    return np.clip(p_reported * 100 - penalty, 10.0, 99.0)


def persisted(flag: np.ndarray, hours: np.ndarray, k: int) -> np.ndarray:
    """
    True where `flag` has held for k consecutive hourly runs, ending now.

    v7's T+6h false alarms are short flickers — 31% raised on a river that
    never left its banks, against 4.5% for v5 — and a flicker by definition
    does not persist. Requiring the call in two consecutive sweeps costs at
    most an hour of lead on a real flood. A gap in the hour index breaks a
    run, so an outage cannot stitch two separate calls together.
    """
    if k <= 1:
        return flag
    run = np.zeros(len(flag), dtype=int)
    for i in range(len(flag)):
        if flag[i]:
            run[i] = run[i - 1] + 1 if i and flag[i - 1] and hours[i] - hours[i - 1] == 1 else 1
    return run >= k


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bundle", action="append", required=True, help="label=path")
    ap.add_argument("--calibration", default=None,
                    help="optional scripts/46 JSON; adds a '<label>_cal' variant for the last bundle")
    ap.add_argument("--rules", default="shipped",
                    help="severity rules to compare: shipped = max(classifier, "
                         "height), height = forecast height's flood category alone")
    ap.add_argument("--floors", default="0,25")
    ap.add_argument("--persist", default="1,2",
                    help="consecutive hourly runs a call must hold before it pages; "
                         "1 = page on first sight (the dispatcher today)")
    ap.add_argument("--stations-from", default=None, metavar="JSON",
                    help="restrict to a JSON file's gauge_ids, e.g. scripts/44's "
                         "output, so the model is scored on exactly NWS's gauges")
    ap.add_argument("--out", default=str(OUT_FILE))
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    floors = [float(x) for x in args.floors.split(",")]
    persists = [int(x) for x in args.persist.split(",")]
    gates = [(fl, k) for fl in floors for k in persists]

    bundles = dict(b.split("=", 1) for b in args.bundle)
    bundles = {k: joblib.load(v) for k, v in bundles.items()}
    last = list(bundles)[-1]

    # Each bundle is gated with the confidence correction it carries — what
    # the API serves (scripts/14 reported_probability). A bundle without one
    # is read raw. --calibration adds a "<last>_cal" variant from a
    # scripts/46 JSON, for testing a correction not yet written into a bundle.
    def own_correction(b):
        c = b.get("class_prior_correction")
        if not c:
            return None
        return {int(h): (np.array(c["multiplier"][h]),
                         a if isinstance(a, dict) else {"high": a, "low": a})
                for h, a in c["alpha"].items()}
    rules = args.rules.split(",")
    variants = {(k if rule == "shipped" else f"{k}_{rule}"): (k, own_correction(b), rule)
                for k, b in bundles.items() for rule in rules}
    cal_path = Path(args.calibration) if args.calibration else None
    if cal_path is not None and cal_path.is_file():
        c = json.loads(cal_path.read_text())
        # an early scripts/46 stored one exponent per horizon; it now stores
        # one for HIGH+ calls and one for the rest
        corr = {int(h): (np.array(c["multiplier"][h]),
                         a if isinstance(a, dict) else {"high": a, "low": a})
                for h, a in c["alpha"].items()}
        variants[f"{last}_cal"] = (last, corr, "shipped")
        print(f"calibration for {last}: alpha {c['alpha']}")

    cutoff = ep.train_test_cutoff()
    stages_df = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    stages_df["station_id"] = stages_df["station_id"].str.strip()
    stages_df = stages_df[stages_df["source"].isin(OFFICIAL)]
    stages = {r["station_id"]: [r[c] for c in ep.STAGE_COLS] for _, r in stages_df.iterrows()}
    if args.stations_from:
        keep = set(json.loads(Path(args.stations_from).read_text())["gauge_ids"])
        stages = {k: v for k, v in stages.items() if k in keep}

    tallies = defaultdict(lambda: defaultdict(lambda: defaultdict(ep.Tally)))
    suppressed = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))

    files = sorted(f for f in DATASET_DIR.glob("*.parquet")
                   if not f.name.startswith(".") and (f.stem.lstrip("0") or f.stem) in stages)
    if args.limit:
        files = files[:args.limit]
    print(f"cutoff {cutoff}; {len(files)} official gauges\n")

    for i, f in enumerate(files):
        sid = f.stem.lstrip("0") or f.stem
        st = stages[sid]
        if any(pd.isna(v) for v in st):
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff].sort_values("datetime")
        if len(df) < 24:
            continue
        hours = ((df["datetime"] - df["datetime"].iloc[0]).dt.total_seconds() // 3600).to_numpy()
        years = (hours[-1] - hours[0] + 1) / 8766.0
        current = df["current_height"].to_numpy()

        preds = {}
        for name, b in bundles.items():
            X = b["scaler"].transform(df[b["feature_cols"]].fillna(0).to_numpy(dtype=np.float32))
            preds[name] = {h: (b["horizon_models_cls"][h].predict_proba(X),
                               ep.train_mod.predict_height(b, "reg", h, X, current),
                               ep.train_mod.predict_height(b, "q10", h, X, current),
                               ep.train_mod.predict_height(b, "q90", h, X, current))
                           for h in HORIZONS}

        for h in HORIZONS:
            y = df[f"target_severity_{h}h"].to_numpy()
            ok = np.isfinite(y)
            if ok.sum() < 24:
                continue
            ev = ep.episodes(y[ok] >= HIGH, hours[ok])
            for vname, (bname, corr, rule) in variants.items():
                q, pred_h, q10, q90 = preds[bname][h]
                if q.shape[1] < 5:
                    q = np.pad(q, ((0, 0), (0, 5 - q.shape[1])))
                cls = q.argmax(1)                              # the call is always raw
                from_height = ep.height_to_severity(pred_h, st)
                shipped = np.maximum(cls, from_height) if rule == "shipped" else from_height
                m, alpha = corr[h] if corr else (None, None)   # confidence may be corrected
                conf = api_confidence(calib.stated_confidence(q, shipped, m, alpha),
                                      pred_h, q10, q90, current)
                for floor, k in gates:
                    fire = (shipped >= HIGH) & ((conf >= floor) | (shipped == CRITICAL))
                    fire = persisted(fire[ok], hours[ok], k)
                    al = ep.episodes(fire, hours[ok])
                    hits, caught = ep.match(al, ev)
                    tallies[vname][(floor, k)][h].add(al, ev, hits, caught, years)
                    suppressed[vname][(floor, k)][h] += int(((shipped[ok] >= HIGH) & ~fire).sum())
        if (i + 1) % 50 == 0:
            print(f"  {i+1}/{len(files)}")

    result = {"cutoff": str(cutoff), "scope": "official gauges", "floors": floors,
              "note": "gated = what the dispatcher would page on, less the "
                      "data-quality / horizon-reliability ceilings (upper bound)",
              "results": {v: {f"floor{fl:g}_persist{k}": {
                                  f"T+{h}h": {**t.summary(), "suppressed_hours": suppressed[v][(fl, k)][h]}
                                  for h, t in hs.items()}
                              for (fl, k), hs in fls.items()}
                          for v, fls in tallies.items()}}
    Path(args.out).write_text(json.dumps(result, indent=2))

    print(f"\n{'variant':10s} {'floor':>5s} {'k':>2s} {'h':>4s} {'FAR':>6s} {'POD':>6s} "
          f"{'alerts/yr':>9s} {'false/yr':>8s} {'episodes':>8s}")
    for v in variants:
        for fl, k in gates:
            for h in HORIZONS:
                m = tallies[v][(fl, k)][h].summary()
                if not m["alert_episodes"]:
                    continue
                print(f"{v:10s} {fl:5.0f} {k:2d} T+{h}h {m['episode_false_alarm_rate']:6.3f} "
                      f"{m['episode_pod']:6.3f} {m['alerts_per_station_year']:9.2f} "
                      f"{m['false_alerts_per_station_year']:8.2f} {m['alert_episodes']:8,d}")
    print(f"\n✓ Saved {args.out}")


if __name__ == "__main__":
    main()
