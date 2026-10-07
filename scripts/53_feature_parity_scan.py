#!/usr/bin/env python3
"""
Does the live API build the model's inputs the way training did?

Two silent train/serve mismatches were found on 2026-10-05 only because a
quiet gauge was forecast to jump 20 ft in an hour (scripts/50, 51). Neither
raised an error: the model just received inputs it had never seen. This scan
is the systematic version of the check that found them.

For every live gauge it builds the feature vector exactly as the API does,
then compares each of the 84 inputs against that same gauge's own training
rows. A value outside the gauge's training range at a handful of gauges is
weather — a river lower than its record, a short-record gauge seeing its
first October. The SAME feature out of range at many gauges at once is a
skew, and the report ranks features by exactly that.

Also reports the predicted one-hour change across gauges — on a quiet day
nearly every river should barely move, so a fat tail there is the symptom
that started this.

Usage:
  python3 scripts/53_feature_parity_scan.py [--max-share 0.10]
  (needs the drive and network; reads the runtime bundle like the API does
   when FLOODWATCH_DATA_DIR / FLOODWATCH_MODELS_DIR point at it)
Exit 1 if any feature is out of range at more than --max-share of gauges.
"""

import argparse
import collections
import json
import sys
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
DATASET_DIR = Path("data/processed/forecast_dataset")
train_mod = import_module("13_train_forecast_model")   # predict_height()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--max-share", type=float, default=0.10,
                    help="fail if any feature is out of range at more than this share of gauges")
    ap.add_argument("--json", default="data/feature_parity_scan.json")
    args = ap.parse_args()

    api = import_module("14_forecast_api")
    b = api.BUNDLE
    fc = b["feature_cols"]
    ids = list(api.STAGES.keys())
    api._prefetch_upstream_live_for_stations(ids)
    api._prefetch_precip_for_stations(ids)
    live = api.fetch_live_usgs_batch(ids)

    out_of_range, example, jumps, n = collections.Counter(), {}, [], 0
    for sid in ids:
        l = live.get(sid)
        if not l or not l.get("heights_1h") or abs(l["current_height_ft"]) > 200:
            continue
        path = DATASET_DIR / f"{api._usgs_site(sid)}.parquet"
        if not path.exists():
            continue
        f = api.build_features_from_live_series(l["heights_1h"], sid, l["latitude"],
                                                l["longitude"], l["timestamp"])
        d = pd.read_parquet(path, columns=fc)
        lo, hi = d.quantile(0.001), d.quantile(0.999)
        n += 1
        for c in fc:
            v = f.get(c)
            v = 0.0 if v is None else float(v)
            if pd.isna(lo[c]):
                continue
            if not (lo[c] - 1e-6 <= v <= hi[c] + 1e-6):
                out_of_range[c] += 1
                example.setdefault(c, {"station": sid, "live": v,
                                       "train_range": [float(lo[c]), float(hi[c])]})
        X = b["scaler"].transform(np.array([[f.get(c) or 0 for c in fc]], np.float32))
        pred = train_mod.predict_height(b, "reg", 1, X, [l["current_height_ft"]],
                                        extra=train_mod.height_extra(b, dict(f), sid))[0]
        jumps.append(abs(float(pred) - l["current_height_ft"]))

    j = np.array(jumps)
    print(f"\n{n} live gauges scanned")
    print(f"predicted 1-h change: median {np.median(j):.3f} ft, p95 {np.percentile(j, 95):.2f}, "
          f"p99 {np.percentile(j, 99):.2f}, >5 ft at {(j > 5).sum()} gauges")
    print(f"\nfeatures out of the gauge's own training range (worst first):")
    worst = 0.0
    for c, k in out_of_range.most_common(15):
        share = k / n
        worst = max(worst, share)
        e = example[c]
        print(f"  {c:26s} {k:4d} ({share:5.1%})  e.g. {e['station']} live {e['live']:.4g} "
              f"train [{e['train_range'][0]:.4g}, {e['train_range'][1]:.4g}]")
    Path(args.json).write_text(json.dumps({
        "gauges": n, "median_1h_change_ft": float(np.median(j)),
        "p99_1h_change_ft": float(np.percentile(j, 99)),
        "out_of_range": {c: {"gauges": k, "example": example[c]}
                         for c, k in out_of_range.most_common()}}, indent=2))
    ok = worst <= args.max_share
    print(f"\n{'✓' if ok else '✗'} worst feature out of range at {worst:.1%} of gauges "
          f"(limit {args.max_share:.0%})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
