#!/usr/bin/env python3
"""
Predict the change in height instead of the height?

scripts/54 found the height regressor loses to persistence ("the river reads
in an hour what it reads now") at 544 of 711 gauges on unseen time — median
skill -0.74 at T+1h. The likely cause is structural: the regressor predicts
ABSOLUTE height, and a tree ensemble's output is piecewise constant, so its
rounding error is large next to how little a river moves in an hour — and a
gauge reading 160 ft or 197 ft sits far from most of the training mass. A
model of the CHANGE starts from persistence for free and only has to learn
the movement.

That matters beyond MAE: the API escalates severity on predicted height
(max(classifier, threshold-from-height)), so a phantom +0.8 ft wobble is
what reads CRITICAL at a gauge with a sub-foot stage band.

Controlled: same rows, split, seeds and scripts/13 regressor parameters;
only the target differs. Scored on post-cutoff rows:

  MAE                    all / quiet hours / flood hours (target >= HIGH)
  skill vs persistence   per-station median
  phantom jumps          |pred - now| > 2 ft where |actual - now| < 0.2 ft
  height->severity F1    HIGH / CRITICAL at official gauges, the escalation path

Usage:
  python3 scripts/55_delta_target_ablation.py [--stations 140] [--seeds 42,7]
Output:
  data/delta_target_ablation.json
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
OUT_FILE = Path("data/delta_target_ablation.json")
HIGH = 3
REG = dict(n_estimators=600, max_depth=7, learning_rate=0.06, subsample=0.8,
           colsample_bytree=0.75, min_child_weight=5, gamma=0.1, reg_lambda=1.5,
           tree_method="hist", n_jobs=3)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stations", type=int, default=140)
    ap.add_argument("--per-station", type=int, default=10000)
    ap.add_argument("--horizons", default="1,6")
    ap.add_argument("--seeds", default="42,7")
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]
    seeds = [int(s) for s in args.seeds.split(",")]
    import xgboost as xgb
    from sklearn.preprocessing import StandardScaler

    cutoff = ep.train_test_cutoff()
    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    sdf["key"] = sdf.station_id.str.strip().str.lstrip("0")
    stages = {r.key: [r.action_stage, r.minor_stage, r.moderate_stage, r.major_stage]
              for r in sdf.itertuples()}
    official = set(sdf[sdf.source.isin(["nws", "nws_spatial"])].key)

    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    rng = np.random.default_rng(42)
    pick = rng.choice(len(files), size=min(args.stations, len(files)), replace=False)
    frames = []
    for idx in sorted(pick):
        f = files[idx]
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
        df["key"] = f.stem.lstrip("0")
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
    print(f"{len(pick)} stations, {len(data):,} rows (train {train.sum():,} / test {test.sum():,})")

    X = data[feat_cols].fillna(0).to_numpy(np.float32)
    sc = StandardScaler().fit(X[train])
    Xtr, Xte = sc.transform(X[train]), sc.transform(X[test])
    del X; gc.collect()
    cur = data["current_height"].to_numpy(np.float64)
    keys = data["key"].to_numpy()

    results = {}
    for h in horizons:
        y = data[f"target_height_{h}h"].to_numpy(np.float64)
        sev = data[f"target_severity_{h}h"].to_numpy()
        ok_tr, ok_te = np.isfinite(y[train]), np.isfinite(y[test])
        y_te, cur_te = y[test][ok_te], cur[test][ok_te]
        sev_te, key_te = sev[test][ok_te], keys[test][ok_te]
        flood = sev_te >= HIGH
        quiet_actual = np.abs(y_te - cur_te) < 0.2
        persist_err = np.abs(cur_te - y_te)
        results[str(h)] = {}
        for arm in ("absolute", "delta"):
            target = y[train][ok_tr] - (cur[train][ok_tr] if arm == "delta" else 0)
            runs = []
            for seed in seeds:
                m = xgb.XGBRegressor(**REG, random_state=seed)
                m.fit(Xtr[ok_tr], target, verbose=False)
                pred = m.predict(Xte[ok_te]).astype(np.float64) + (cur_te if arm == "delta" else 0)
                err = np.abs(pred - y_te)
                # per-station skill vs persistence
                df_s = pd.DataFrame({"k": key_te, "e": err, "p": persist_err})
                g = df_s.groupby("k").mean()
                g = g[g.p > 0]
                # height -> severity on official gauges (the escalation path)
                off = np.array([k in official for k in key_te])
                pred_sev = np.array([np.searchsorted(np.maximum.accumulate(
                    np.nan_to_num(np.asarray(stages.get(k, [np.inf] * 4), float), nan=np.inf)),
                    v, side="right") for k, v in zip(key_te[off], pred[off])])
                hi = cw.prf(sev_te[off].astype(int), pred_sev, 3)
                cr = cw.prf(sev_te[off].astype(int), pred_sev, 4)
                runs.append({
                    "mae": err.mean(), "mae_quiet": err[~flood].mean(), "mae_flood": err[flood].mean(),
                    "median_station_skill": float(np.median(1 - g.e / g.p)),
                    "stations_beating_persistence": float((g.e < g.p).mean()),
                    "phantom_jumps_per_10k": float(((np.abs(pred - cur_te) > 2) & quiet_actual).sum()
                                                   / len(pred) * 1e4),
                    "height_sev_high_f1": hi[2], "height_sev_critical_f1": cr[2]})
                del m; gc.collect()
            agg = {k: round(float(np.mean([r[k] for r in runs])), 4) for k in runs[0]}
            agg.update({f"{k}_spread": round(float(np.ptp([r[k] for r in runs])), 4) for k in runs[0]})
            results[str(h)][arm] = agg
            print(f"T+{h}h {arm:8s} MAE {agg['mae']:.4f} (quiet {agg['mae_quiet']:.4f}, flood "
                  f"{agg['mae_flood']:.3f}) | median skill {agg['median_station_skill']:+.3f}, "
                  f"beats persistence at {agg['stations_beating_persistence']:.0%} | phantom "
                  f"{agg['phantom_jumps_per_10k']:.1f}/10k | height-sev F1 HIGH "
                  f"{agg['height_sev_high_f1']:.3f} CRIT {agg['height_sev_critical_f1']:.3f}")
    OUT_FILE.write_text(json.dumps({"stations": int(len(pick)), "rows": int(len(data)),
                                    "results": results}, indent=2))
    print(f"✓ Saved {OUT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
