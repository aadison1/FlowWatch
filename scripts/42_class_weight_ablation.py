#!/usr/bin/env python3
"""
Does weighting the rare severity classes help?

Comparing v5 against v6 on identical labels (scripts/41) showed v6 losing
CRITICAL *precision* at official-stage gauges — 0.894 -> 0.869 at T+1h — while
recall held. Looking for the cause turned up something else: `scripts/13`
passes no class weights at all. CLAUDE.md claims "inverse-frequency class
weights"; the code has `cls.fit(Xtr, ytr_s)` and nothing more.

That matters because CRITICAL is roughly 0.4% of rows. An unweighted
multiclass fit optimises overall log-loss, which is dominated by the 99% of
hours where nothing is happening, and a flood warning system is not trying to
be right about quiet weather.

This is a controlled ablation on the same rows: only the sample weights differ.

  none          what scripts/13 does today
  inverse       w = n / (k * count(class)) — the textbook version
  sqrt_inverse  w = sqrt of the above, a gentler correction that usually
                trades less precision away for the same recall
  capped        inverse, clipped at 50x, so a class with 300 examples in
                7M rows cannot dominate the objective outright

Scored on official-stage gauges only, because those labels did not move in
the v6 rebuild and are the population the product rests on. Multiple seeds,
because scripts/39 established that a delta smaller than the arms' own
seed-to-seed spread is not a result.

Usage:
  python3 scripts/42_class_weight_ablation.py [--stations 90] [--seeds 42,7]
Output:
  data/class_weight_ablation.json
"""

import argparse
import gc
import json
import sys
import warnings
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE    = Path("data/class_weight_ablation.json")
HIGH = 3


def weights_for(y: np.ndarray, scheme: str) -> np.ndarray | None:
    if scheme == "none":
        return None
    classes, counts = np.unique(y, return_counts=True)
    n, k = len(y), len(classes)
    inv = {c: n / (k * cnt) for c, cnt in zip(classes, counts)}
    if scheme == "sqrt_inverse":
        inv = {c: np.sqrt(v) for c, v in inv.items()}
    elif scheme == "capped":
        inv = {c: min(v, 50.0) for c, v in inv.items()}
    elif scheme != "inverse":
        raise ValueError(scheme)
    return np.array([inv[v] for v in y], dtype="float32")


def prf(y_true, y_pred, cls):
    tp = int(((y_pred == cls) & (y_true == cls)).sum())
    fp = int(((y_pred == cls) & (y_true != cls)).sum())
    fn = int(((y_pred != cls) & (y_true == cls)).sum())
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0), tp + fn


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stations", type=int, default=90)
    ap.add_argument("--per-station", type=int, default=12000)
    ap.add_argument("--horizons", default="1,6")
    ap.add_argument("--seeds", default="42,7")
    ap.add_argument("--schemes", default="none,inverse,sqrt_inverse,capped")
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]
    seeds = [int(s) for s in args.seeds.split(",")]
    schemes = args.schemes.split(",")

    import xgboost as xgb
    from sklearn.preprocessing import StandardScaler

    print("=" * 74)
    print("CLASS WEIGHT ABLATION — official-stage gauges")
    print("=" * 74)
    cutoff = ep.train_test_cutoff()
    print(f"  split at {cutoff}\n")

    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    sdf["station_id"] = sdf.station_id.str.strip()
    official = set(sdf[sdf.source.isin(["nws", "nws_spatial"])].station_id)

    rng = np.random.default_rng(42)
    frames, used = [], []
    for f in sorted(DATASET_DIR.glob("*.parquet")):
        if f.name.startswith(".") or len(used) >= args.stations:
            continue
        sid = f.stem
        if not (sid in official or (sid.lstrip("0") or sid) in official):
            continue
        try:
            df = pd.read_parquet(f)
        except Exception:
            continue
        tgt = f"target_severity_{max(horizons)}h"
        if tgt not in df.columns or (df[tgt] >= HIGH).sum() < 40:
            continue
        df["datetime"] = pd.to_datetime(df["datetime"])
        if len(df) > args.per_station:
            ev = np.flatnonzero((df[tgt] >= HIGH).to_numpy())
            quiet = np.flatnonzero((df[tgt] < HIGH).to_numpy())
            keep_q = max(args.per_station - len(ev), 0)
            if len(quiet) > keep_q:
                quiet = rng.choice(quiet, size=keep_q, replace=False)
            df = df.iloc[np.sort(np.concatenate([ev, quiet]))].reset_index(drop=True)
        frames.append(df)
        used.append(sid)
    if not frames:
        print("no usable official stations")
        return 1

    data = pd.concat(frames, ignore_index=True).sort_values("datetime").reset_index(drop=True)
    frames.clear(); gc.collect()
    for c in data.columns:
        if data[c].dtype == np.float64:
            data[c] = data[c].astype(np.float32)

    feat_cols = [c for c in data.columns
                 if c not in ("datetime", "station_id") and not c.startswith("target_")
                 and data[c].dtype.kind in "fiub"]
    train = (data.datetime <= cutoff).to_numpy()
    test = ~train
    print(f"  {len(used)} official stations, {len(data):,} rows "
          f"(train {train.sum():,} / test {test.sum():,})\n")

    X = data[feat_cols].fillna(0).to_numpy(dtype=np.float32)
    sc = StandardScaler().fit(X[train])
    Xtr, Xte = sc.transform(X[train]), sc.transform(X[test])
    del X; gc.collect()

    results = {}
    for scheme in schemes:
        results[scheme] = {}
        for h in horizons:
            col = f"target_severity_{h}h"
            yall = data[col].to_numpy()
            mtr = train & np.isfinite(yall)
            mte = test & np.isfinite(yall)
            ytr = yall[mtr].astype(int)
            yte = yall[mte].astype(int)
            if (yte >= HIGH).sum() < 20:
                continue
            w = weights_for(ytr, scheme)
            per = {"HIGH": [], "CRITICAL": []}
            support = {}
            for seed in seeds:
                clf = xgb.XGBClassifier(
                    n_estimators=300, max_depth=7, learning_rate=0.07,
                    subsample=0.8, colsample_bytree=0.75, min_child_weight=5,
                    gamma=0.1, reg_lambda=1.5, n_jobs=3, tree_method="hist",
                    objective="multi:softmax", num_class=5, random_state=seed,
                    eval_metric="mlogloss")
                clf.fit(Xtr[np.isfinite(yall[train])], ytr,
                        sample_weight=w, verbose=False)
                pred = clf.predict(Xte[np.isfinite(yall[test])])
                for cls, name in ((3, "HIGH"), (4, "CRITICAL")):
                    p, r, f1, n = prf(yte, pred, cls)
                    per[name].append((p, r, f1)); support[name] = n
                del clf; gc.collect()
            row = {}
            for name in ("HIGH", "CRITICAL"):
                arr = np.array(per[name])
                row[name] = {
                    "precision": round(float(arr[:, 0].mean()), 4),
                    "recall": round(float(arr[:, 1].mean()), 4),
                    "f1": round(float(arr[:, 2].mean()), 4),
                    "f1_spread": round(float(arr[:, 2].max() - arr[:, 2].min()), 4),
                    "support": support[name]}
            results[scheme][str(h)] = row
            print(f"  {scheme:13s} T+{h}h  "
                  f"HIGH f1 {row['HIGH']['f1']:.4f} (p {row['HIGH']['precision']:.3f} "
                  f"r {row['HIGH']['recall']:.3f}) | "
                  f"CRIT f1 {row['CRITICAL']['f1']:.4f} (p {row['CRITICAL']['precision']:.3f} "
                  f"r {row['CRITICAL']['recall']:.3f})")

    print("\n" + "=" * 74)
    print("vs the current unweighted fit")
    print("=" * 74)
    base = results.get("none", {})
    print(f"  {'scheme':14s} {'horizon':>8s} {'class':9s} {'delta f1':>9s} {'noise':>7s}  verdict")
    for scheme in schemes:
        if scheme == "none":
            continue
        for h in horizons:
            k = str(h)
            if k not in base or k not in results[scheme]:
                continue
            for name in ("HIGH", "CRITICAL"):
                a, b = base[k][name], results[scheme][k][name]
                d = b["f1"] - a["f1"]
                noise = max(a["f1_spread"], b["f1_spread"])
                v = "better" if d > noise else "worse" if d < -noise else "no evidence"
                print(f"  {scheme:14s} {'T+'+k+'h':>8s} {name:9s} {d:+9.4f} {noise:7.4f}  {v}")

    Path(args.out).write_text(json.dumps(
        {"stations": used, "rows": int(len(data)), "results": results}, indent=2))
    print(f"\n✓ Saved {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
