#!/usr/bin/env python3
"""
Would weighting flood hours make the height forecast see onsets sooner?

Paging is on P(height >= moderate stage) from the change-in-height models
(§5p). Fast-rising floods are where it is weakest — 60% warned an hour ahead
— and the named-flood replay showed why: a model of the change, fit mostly on
calm hours, shrinks large rises toward zero. Upweighting flood-relevant rows
is the standard remedy; this measures it before any retrain.

Two arms on identical rows, split and seed, scripts/56's parameters: the
point model and the q10/q90 models trained on the change in height,

  plain      unweighted (v8)
  weighted   rows whose target is MODERATE or worse weighted x WEIGHT

Scored on post-cutoff rows, at the paging threshold P(>= moderate) >= 0.20:

  onset recall   rows where the river is below HIGH now and >= HIGH at the
                 target hour — the moment a warning is worth the most —
                 that would page
  quiet false    rows below HIGH now and at the target hour that would page
  MAE            all / flood hours, so a gain cannot hide a loss elsewhere

Usage:
  python3 scripts/59_flood_weight_ablation.py [--weight 10] [--stations 140]
Output:
  data/flood_weight_ablation.json
"""

import argparse
import gc
import json
import sys
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE = Path("data/flood_weight_ablation.json")
HIGH = 3
TAU = 0.20
Z90 = 1.2815515655446004
REG = dict(n_estimators=600, max_depth=7, learning_rate=0.06, subsample=0.8,
           colsample_bytree=0.75, min_child_weight=5, gamma=0.1, reg_lambda=1.5,
           tree_method="hist", n_jobs=3, random_state=42)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stations", type=int, default=140)
    ap.add_argument("--per-station", type=int, default=10000)
    ap.add_argument("--weight", type=float, default=10.0)
    ap.add_argument("--horizons", default="3,6")
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]
    import xgboost as xgb
    from scipy.special import ndtr
    from sklearn.preprocessing import StandardScaler

    cutoff = ep.train_test_cutoff()
    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    sdf["key"] = sdf.station_id.str.strip().str.lstrip("0")
    stage_map = {r.key: [r.action_stage, r.minor_stage, r.moderate_stage, r.major_stage]
                 for r in sdf.itertuples()}

    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    rng = np.random.default_rng(42)                  # same stations as scripts/55
    pick = rng.choice(len(files), size=min(args.stations, len(files)), replace=False)
    frames = []
    for idx in sorted(pick):
        f = files[idx]
        key = f.stem.lstrip("0")
        if key not in stage_map:
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        tgt = f"target_severity_{max(horizons)}h"
        if len(df) > args.per_station:
            ev = np.flatnonzero((df[tgt] >= HIGH).to_numpy())
            quiet = np.flatnonzero((df[tgt] < HIGH).to_numpy())
            keep_q = max(args.per_station - len(ev), 0)
            if len(quiet) > keep_q:
                quiet = rng.choice(quiet, size=keep_q, replace=False)
            df = df.iloc[np.sort(np.concatenate([ev, quiet]))].reset_index(drop=True)
        df["key"] = key
        frames.append(df)
    data = pd.concat(frames, ignore_index=True).sort_values("datetime").reset_index(drop=True)
    frames.clear(); gc.collect()
    for c in data.columns:
        if data[c].dtype == np.float64:
            data[c] = data[c].astype(np.float32)
    feat_cols = [c for c in data.columns if c not in ("datetime", "station_id", "key")
                 and not c.startswith("target_") and data[c].dtype.kind in "fiub"]
    train = (data.datetime <= cutoff).to_numpy()
    test = ~train
    X = data[feat_cols].fillna(0).to_numpy(np.float32)
    sc = StandardScaler().fit(X[train])
    Xtr, Xte = sc.transform(X[train]), sc.transform(X[test])
    del X; gc.collect()
    cur = data["current_height"].to_numpy(np.float64)
    keys = data["key"].to_numpy()
    st_te = np.array([np.maximum.accumulate(np.array([np.inf if pd.isna(v) else float(v)
                                                      for v in stage_map[k]])) for k in keys[test]])
    print(f"{len(pick)} stations, {len(data):,} rows (train {train.sum():,} / test {test.sum():,})")

    now_cls_te = np.array([np.searchsorted(s, c, side="right") for s, c in zip(st_te, cur[test])])
    results = {}
    for h in horizons:
        y = data[f"target_height_{h}h"].to_numpy(np.float64)
        sev = data[f"target_severity_{h}h"].to_numpy()
        ok_tr, ok_te = np.isfinite(y[train]), np.isfinite(y[test])
        ytr = (y[train] - cur[train])[ok_tr]
        flood_w = np.where(sev[train][ok_tr] >= 2, args.weight, 1.0).astype(np.float32)
        y_te, cur_te, sev_te = y[test][ok_te], cur[test][ok_te], sev[test][ok_te]
        st, now_cls = st_te[ok_te], now_cls_te[ok_te]
        onset = (now_cls < HIGH) & (sev_te >= HIGH)
        quiet = (now_cls < HIGH) & (sev_te < HIGH)
        flood = sev_te >= HIGH
        results[str(h)] = {}
        for arm, w in (("plain", None), ("weighted", flood_w)):
            models = {}
            for name, extra in (("reg", {}), ("q10", {"objective": "reg:quantileerror", "quantile_alpha": 0.1,
                                                       "n_estimators": 400}),
                                ("q90", {"objective": "reg:quantileerror", "quantile_alpha": 0.9,
                                         "n_estimators": 400})):
                m = xgb.XGBRegressor(**{**REG, **extra})
                m.fit(Xtr[ok_tr], ytr, sample_weight=w, verbose=False)
                models[name] = m.predict(Xte[ok_te]).astype(np.float64) + cur_te
                del m; gc.collect()
            pred, lo, hi = models["reg"], models["q10"], models["q90"]
            sigma = np.maximum(np.abs(hi - lo) / (2 * Z90), 0.01)
            with np.errstate(invalid="ignore"):
                p_mod = 1 - ndtr((st[:, 2] - pred) / sigma)
            pages = p_mod >= TAU
            cover = np.mean((y_te >= np.minimum(lo, hi)) & (y_te <= np.maximum(lo, hi)))
            row = {"onset_recall": float(pages[onset].mean()), "onsets": int(onset.sum()),
                   "quiet_false_rate": float(pages[quiet].mean()),
                   "quiet_false_per_10k": float(pages[quiet].sum() / quiet.sum() * 1e4),
                   "mae": float(np.mean(np.abs(pred - y_te))),
                   "mae_flood": float(np.mean(np.abs(pred - y_te)[flood])),
                   "interval_coverage": float(cover)}
            results[str(h)][arm] = row
            print(f"T+{h}h {arm:9s} onset recall {row['onset_recall']:.3f} (n{row['onsets']}) | "
                  f"quiet pages {row['quiet_false_per_10k']:.1f}/10k | MAE {row['mae']:.4f} "
                  f"flood {row['mae_flood']:.3f} | 80% coverage {row['interval_coverage']:.3f}")
    OUT_FILE.write_text(json.dumps({"weight": args.weight, "tau": TAU, "results": results}, indent=2))
    print(f"✓ Saved {OUT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
