#!/usr/bin/env python3
"""
Would an honest upstream has_data flag improve the model?

scripts/12 fills an upstream slot whose gauge has no reading in a window with
the station's own height and leaves has_data = 1 (scripts/51). 25% of all
upstream training values are that fallback, so the model cannot tell a real
upstream reading from a copy of the station — and the API has to imitate the
fallback to stay consistent with what it learned.

The fallback rows are identifiable in the existing dataset (has_data == 1 and
the upstream height exactly equal to the station's), so the fix can be tested
without a 5-hour rebuild: rewrite those rows as scripts/12's own "no upstream"
case — has_data 0, travel 0, the station's own rate and maxima — and train
both arms on the same rows, split and seeds. Only the upstream encoding
differs. Inverse-frequency class weights, as v7 trains.

Stations: official-stage gauges with enough HIGH+ events and at least one
upstream slot the defect actually touched, since elsewhere the arms are
identical by construction.

Usage:
  python3 scripts/52_upstream_flag_ablation.py [--stations 80] [--seeds 42,7,1234]
Output:
  data/upstream_flag_ablation.json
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
cw = import_module("42_class_weight_ablation")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
LAYOUT_FILE = Path("data/raw/upstream_training_layout.csv")
OUT_FILE = Path("data/upstream_flag_ablation.json")
HIGH = 3


def honest_flag(df: pd.DataFrame) -> int:
    """Rewrite scripts/12's in-slot fallback as its no-upstream case. In place."""
    n = 0
    for k in (1, 2, 3):
        fake = (df[f"up{k}_has_data"] == 1) & (df[f"up{k}_height"] == df["current_height"])
        n += int(fake.sum())
        df.loc[fake, f"up{k}_rate_3h"] = df.loc[fake, "rate_3h"]
        df.loc[fake, f"up{k}_max_6h"] = df.loc[fake, "max_12h"]
        df.loc[fake, f"up{k}_max_24h"] = df.loc[fake, "max_24h"]
        df.loc[fake, f"up{k}_travel_h"] = 0.0
        df.loc[fake, f"up{k}_has_data"] = 0.0
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stations", type=int, default=80)
    ap.add_argument("--per-station", type=int, default=12000)
    ap.add_argument("--horizons", default="1,6")
    ap.add_argument("--seeds", default="42,7,1234")
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]
    seeds = [int(s) for s in args.seeds.split(",")]

    import xgboost as xgb
    from sklearn.preprocessing import StandardScaler

    print("=" * 74)
    print("UPSTREAM has_data ABLATION — official-stage gauges the defect touches")
    print("=" * 74)
    cutoff = ep.train_test_cutoff()

    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    official = {s.strip().lstrip("0") for s in sdf[sdf.source.isin(["nws", "nws_spatial"])].station_id}
    lay = pd.read_csv(LAYOUT_FILE, dtype={"station_id": str})
    touched = {s.lstrip("0") for s in lay[(lay.frac_fallback > 0.02)].station_id}

    rng = np.random.default_rng(42)
    frames, used = [], []
    for f in sorted(DATASET_DIR.glob("*.parquet")):
        sid = f.stem.lstrip("0")
        if f.name.startswith(".") or len(used) >= args.stations or sid not in official or sid not in touched:
            continue
        df = pd.read_parquet(f)
        tgt = f"target_severity_{max(horizons)}h"
        if (df[tgt] >= HIGH).sum() < 40:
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
        used.append(f.stem)
    data = pd.concat(frames, ignore_index=True).sort_values("datetime").reset_index(drop=True)
    frames.clear(); gc.collect()
    for c in data.columns:                     # halve it: 8 GB machine, live API running
        if data[c].dtype == np.float64:
            data[c] = data[c].astype(np.float32)
    feat_cols = [c for c in data.columns if c not in ("datetime", "station_id")
                 and not c.startswith("target_") and data[c].dtype.kind in "fiub"]
    train = (data.datetime <= cutoff).to_numpy()
    test = ~train

    fixed = data.copy()
    n_fake = honest_flag(fixed)
    print(f"  {len(used)} stations, {len(data):,} rows (train {train.sum():,} / test {test.sum():,})")
    print(f"  {n_fake:,} upstream slot-rows rewritten "
          f"({n_fake / (3 * len(data)):.1%} of all slot-rows)\n")

    results = {}
    for arm, frame in (("as_trained", data), ("honest_flag", fixed)):
        X = frame[feat_cols].fillna(0).to_numpy(dtype=np.float32)
        sc = StandardScaler().fit(X[train])
        Xtr, Xte = sc.transform(X[train]), sc.transform(X[test])
        del X; gc.collect()
        results[arm] = {}
        for h in horizons:
            yall = frame[f"target_severity_{h}h"].to_numpy()
            ftr, fte = np.isfinite(yall[train]), np.isfinite(yall[test])
            ytr, yte = yall[train][ftr].astype(int), yall[test][fte].astype(int)
            w = cw.weights_for(ytr, "inverse")
            per = {"HIGH": [], "CRITICAL": []}; support = {}
            for seed in seeds:
                clf = xgb.XGBClassifier(
                    n_estimators=300, max_depth=7, learning_rate=0.07, subsample=0.8,
                    colsample_bytree=0.75, min_child_weight=5, gamma=0.1, reg_lambda=1.5,
                    n_jobs=3, tree_method="hist", objective="multi:softmax", num_class=5,
                    random_state=seed, eval_metric="mlogloss")
                clf.fit(Xtr[ftr], ytr, sample_weight=w, verbose=False)
                pred = clf.predict(Xte[fte])
                for cls, name in ((3, "HIGH"), (4, "CRITICAL")):
                    p, r, f1, n = cw.prf(yte, pred, cls)
                    per[name].append((p, r, f1)); support[name] = n
                del clf; gc.collect()
            row = {}
            for name, arr in per.items():
                arr = np.array(arr)
                row[name] = {"precision": round(float(arr[:, 0].mean()), 4),
                             "recall": round(float(arr[:, 1].mean()), 4),
                             "f1": round(float(arr[:, 2].mean()), 4),
                             "f1_spread": round(float(arr[:, 2].max() - arr[:, 2].min()), 4),
                             "support": support[name]}
            results[arm][str(h)] = row
            print(f"  {arm:12s} T+{h}h  HIGH f1 {row['HIGH']['f1']:.4f} "
                  f"(p {row['HIGH']['precision']:.3f} r {row['HIGH']['recall']:.3f}) | "
                  f"CRIT f1 {row['CRITICAL']['f1']:.4f} "
                  f"(p {row['CRITICAL']['precision']:.3f} r {row['CRITICAL']['recall']:.3f})")
        del Xtr, Xte; gc.collect()

    print(f"\n  {'horizon':>8s} {'class':9s} {'delta f1':>9s} {'noise':>7s}  verdict")
    verdicts = {}
    for h in horizons:
        for name in ("HIGH", "CRITICAL"):
            a, b = results["as_trained"][str(h)][name], results["honest_flag"][str(h)][name]
            d = b["f1"] - a["f1"]
            noise = max(a["f1_spread"], b["f1_spread"])
            v = "better" if d > noise else "worse" if d < -noise else "no evidence"
            verdicts[f"T+{h}h {name}"] = v
            print(f"  {'T+'+str(h)+'h':>8s} {name:9s} {d:+9.4f} {noise:7.4f}  {v}")
    OUT_FILE.write_text(json.dumps({"stations": used, "rows": int(len(data)),
                                    "rewritten_slot_rows": n_fake, "results": results,
                                    "verdicts": verdicts}, indent=2))
    print(f"\n✓ Saved {OUT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
