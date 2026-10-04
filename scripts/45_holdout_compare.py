#!/usr/bin/env python3
"""
Two bundles, scored only on time neither has seen, with honest error bars.

scripts/20 + 41 compare bundles on "unseen rows", but script 20's unseen rows
are the ones training's subsample skipped — mostly hours sitting between
training hours at the same gauge. That is fine for a model that is not
memorising individual hours. It is a real problem for a change that makes the
model fit particular rows harder, which is exactly what rare-class weighting
does: flood hours get 50-250x the weight, so a model can score better on
their unsampled neighbours an hour away without forecasting any better.

v7 (weighted) beat v6 on script 20 by 2-5x what the controlled ablation
(scripts/42) predicted, which is what that effect would look like. So this
scores both bundles only on rows after the training cutoff — chronologically
unseen by both — and resamples whole STATIONS for the confidence interval,
because hours at one gauge are nowhere near independent and a row bootstrap
would report error bars several times too narrow.

Usage:
  python3 scripts/45_holdout_compare.py OLD.pkl NEW.pkl [--labels v6 v7]
Output:
  data/holdout_compare_<old>_<new>.json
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
from sklearn.metrics import confusion_matrix

sys.path.insert(0, str(Path(__file__).parent))
train_mod = import_module("13_train_forecast_model")

DATASET_DIR = Path("data/processed/forecast_dataset")
MODELS_DIR  = Path("models")
HORIZONS    = (1, 3, 6)
N_BOOT      = 1000
CLASSES     = ["NONE", "LOW", "MODERATE", "HIGH", "CRITICAL"]
SCOPES      = {"nws": ("nws",), "estimated": ("calibrated", "calibrated_recent")}


def f1_from_cm(cm: np.ndarray, k: int):
    """sklearn's zero_division=0, except undefined (nan) when the class neither
    occurred nor was predicted — a bootstrap draw of dry gauges says nothing."""
    tp, pred, true = cm[k, k], cm[:, k].sum(), cm[k, :].sum()
    if pred == 0 and true == 0:
        return np.nan, np.nan, np.nan
    p = tp / pred if pred else 0.0
    r = tp / true if true else 0.0
    f = 2 * p * r / (p + r) if (p + r) else 0.0
    return p, r, f


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("bundles", nargs="+", metavar="BUNDLE",
                    help="OLD NEW to compare, or just one bundle to measure")
    ap.add_argument("--labels", nargs="+", default=None)
    ap.add_argument("--publish", action="store_true",
                    help="write the LAST bundle's official-gauge figures to "
                         "data/holdout_validation.json, which /health serves "
                         "and the dashboard badge shows — only for the live bundle")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    if len(args.bundles) > 2:
        ap.error("one or two bundles")
    labels = args.labels or (["old", "new"] if len(args.bundles) == 2 else ["live"])
    if len(labels) != len(args.bundles):
        ap.error("one label per bundle")
    lb = labels[-1]
    la = labels[0] if len(labels) == 2 else None

    cutoff = pd.Timestamp(json.loads(
        (MODELS_DIR / "forecast_training_summary.json").read_text())["train_test_cutoff"])
    print(f"cutoff {cutoff} — scoring only rows after it")

    bundles = {lab: joblib.load(path) for lab, path in zip(labels, args.bundles)}
    for b in bundles.values():
        assert b["feature_cols"] == bundles[lb]["feature_cols"], "feature sets differ"
    source_map = train_mod._load_station_source_map()

    # per-station confusion matrices: [model][h][station] -> 5x5
    cms = defaultdict(lambda: defaultdict(dict))
    station_source = {}

    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    if args.limit:
        files = files[:args.limit]
    for i, f in enumerate(files):
        sid = f.stem.lstrip("0") or f.stem
        src = source_map.get(sid, "unknown")
        if not any(src in s for s in SCOPES.values()):
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff]
        if len(df) < 24:
            continue
        station_source[sid] = src
        for name, b in bundles.items():
            X = b["scaler"].transform(df[b["feature_cols"]].fillna(0).to_numpy(dtype=np.float32))
            for h in HORIZONS:
                y = df[f"target_severity_{h}h"].to_numpy()
                ok = np.isfinite(y)
                pred = b["horizon_models_cls"][h].predict(X[ok])
                cms[name][h][sid] = confusion_matrix(y[ok].astype(int), pred, labels=range(5))
        if (i + 1) % 100 == 0:
            print(f"  {i+1}/{len(files)}")

    rng = np.random.default_rng(0)
    out = {"cutoff": str(cutoff), "labels": labels, "n_boot": N_BOOT, "results": {}}
    if la:
        print(f"\n{'scope':10s} {'h':>4s} {'class':9s} {la:>8s} {lb:>8s} {'delta':>8s}  95% CI (station bootstrap)")
    else:
        print(f"\n{'scope':10s} {'h':>4s} {'class':9s} {lb:>8s}  95% CI (station bootstrap)")
    for scope, srcs in SCOPES.items():
        sids = [s for s, src in station_source.items() if src in srcs]
        for h in HORIZONS:
            B = np.stack([cms[lb][h][s] for s in sids])
            A = np.stack([cms[la][h][s] for s in sids]) if la else None
            for k in (3, 4):
                pb, rb, fb = f1_from_cm(B.sum(0), k)
                support = int(B.sum(0)[k, :].sum())
                boots = []
                for _ in range(N_BOOT):
                    idx = rng.integers(0, len(sids), len(sids))
                    fbb = f1_from_cm(B[idx].sum(0), k)[2]
                    boots.append(fbb - f1_from_cm(A[idx].sum(0), k)[2] if la else fbb)
                lo, hi = np.nanpercentile(boots, [2.5, 97.5])
                row = {"stations": len(sids), "support": support,
                       lb: {"precision": pb, "recall": rb, "f1": fb}}
                if la:
                    pa, ra, fa = f1_from_cm(A.sum(0), k)
                    verdict = "better" if lo > 0 else "worse" if hi < 0 else "no evidence"
                    row.update({la: {"precision": pa, "recall": ra, "f1": fa},
                                "delta_f1": fb - fa, "ci95": [lo, hi], "verdict": verdict})
                    print(f"{scope:10s} T+{h}h {CLASSES[k]:9s} {fa:8.4f} {fb:8.4f} {fb-fa:+8.4f}  "
                          f"[{lo:+.4f}, {hi:+.4f}] {verdict:12s} "
                          f"P {pa:.3f}→{pb:.3f} R {ra:.3f}→{rb:.3f} n={support:,} ({len(sids)} stn)")
                else:
                    row["f1_ci95"] = [lo, hi]
                    print(f"{scope:10s} T+{h}h {CLASSES[k]:9s} {fb:8.4f}  [{lo:.4f}, {hi:.4f}]  "
                          f"P {pb:.3f} R {rb:.3f} n={support:,} ({len(sids)} stn)")
                out["results"].setdefault(scope, {}).setdefault(f"T+{h}h", {})[CLASSES[k]] = row

    dest = Path(f"data/holdout_compare_{la}_{lb}.json" if la else f"data/holdout_{lb}.json")
    dest.write_text(json.dumps(out, indent=2, default=float))
    print(f"\n✓ Saved {dest}")

    if args.publish:
        nws = out["results"]["nws"]
        pub = {
            "method": "chronological holdout — rows after the training cutoff "
                      "only, never seen in training (scripts/45)",
            "cutoff": str(cutoff),
            "population": "gauges with official NWS flood stages",
            "stations": nws["T+1h"]["HIGH"]["stations"],
            "by_horizon": {h: {c: {"f1": round(v[lb]["f1"], 3),
                                   "precision": round(v[lb]["precision"], 3),
                                   "recall": round(v[lb]["recall"], 3),
                                   "support": v["support"]}
                               for c, v in cl.items()}
                           for h, cl in nws.items()},
        }
        Path("data/holdout_validation.json").write_text(json.dumps(pub, indent=2))
        print("✓ Published data/holdout_validation.json (served by /health)")


if __name__ == "__main__":
    main()
