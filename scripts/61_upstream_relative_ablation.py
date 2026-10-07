#!/usr/bin/env python3
"""
Would upstream gauges read against THEIR OWN flood stages make the height
forecast see a routed flood coming?

Kerr County 2025 (unseen): the model read the Guadalupe at Hunt in record
flood, rising 18 ft in three hours, and forecast Kerrville three hours
downstream to rise five feet. Its upstream inputs are raw heights — 25 ft
means flood at one gauge and a dry Tuesday at another — so a tree has to
learn each upstream gauge's scale separately, from rare events. These arms
add, per upstream slot, the upstream height minus that gauge's own moderate
stage and its 3 h rise scaled by its action-to-moderate band (scripts/51's
slot layout, any stage source), on identical rows, split and seed:

  plain      the 84 v8 inputs
  relative   plus 6 upstream-relative inputs

Scored on post-cutoff rows as scripts/59 does (onset recall at the paging
threshold, quiet false pages, MAE), plus onset recall restricted to rows
where an upstream gauge is above its moderate stage — the routed floods
this is for.

Usage:
  python3 scripts/61_upstream_relative_ablation.py [--stations 140]
Output:
  data/upstream_relative_ablation.json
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
OUT_FILE = Path("data/upstream_relative_ablation.json")
LAYOUT_FILE = Path("data/raw/upstream_training_layout.csv")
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
    ap.add_argument("--all-stations", action="store_true",
                    help="sample from every station, not only those with a staged upstream gauge")
    ap.add_argument("--horizons", default="3,6")
    ap.add_argument("--seed", type=int, default=42, help="model seed (the rows stay seed 42)")
    ap.add_argument("--out", default=str(OUT_FILE))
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

    lay = pd.read_csv(LAYOUT_FILE, dtype={"station_id": str, "upstream_id": str})
    layout = {(r.station_id.lstrip("0"), int(r.slot)): r.upstream_id.lstrip("0")
              for r in lay.itertuples()}
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    if not args.all_stations:       # the hypothesis is about gauges with an upstream gauge
        files = [f for f in files if any(layout.get((f.stem.lstrip("0"), k)) in stage_map
                                         for k in (1, 2, 3))]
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
        # upstream read against its own stages; 0 where the slot has no
        # staged gauge (training's fillna(0) convention for missing inputs)
        up_above = np.zeros(len(df), dtype=bool)
        for k in (1, 2, 3):
            st_up = stage_map.get(layout.get((key, k)), [np.nan] * 4)
            act, mod = float(st_up[0]), float(st_up[2])
            staged = bool(np.isfinite(mod) and np.isfinite(act) and mod > act)
            ok = staged & (df[f"up{k}_has_data"].to_numpy() > 0)
            band = (mod - act) if staged else 1.0
            rel = (df[f"up{k}_height"].to_numpy() - mod) / band
            rise = df[f"up{k}_rate_3h"].to_numpy() / band
            df[f"up{k}_rel_moderate"] = np.where(ok, rel, 0.0).astype(np.float32)
            df[f"up{k}_rel_rise_3h"] = np.where(ok, rise, 0.0).astype(np.float32)
            up_above |= ok & (rel >= 0)
        df["_up_above"] = up_above
        frames.append(df)
    data = pd.concat(frames, ignore_index=True).sort_values("datetime").reset_index(drop=True)
    frames.clear(); gc.collect()
    for c in data.columns:
        if data[c].dtype == np.float64:
            data[c] = data[c].astype(np.float32)
    feat_cols = [c for c in data.columns if c not in ("datetime", "station_id", "key", "_up_above")
                 and not c.startswith("target_") and data[c].dtype.kind in "fiub"]
    rel_cols = [c for c in feat_cols if "_rel_" in c]
    plain_idx = np.array([i for i, c in enumerate(feat_cols) if c not in rel_cols])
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
        y_te, cur_te, sev_te = y[test][ok_te], cur[test][ok_te], sev[test][ok_te]
        st, now_cls = st_te[ok_te], now_cls_te[ok_te]
        onset = (now_cls < HIGH) & (sev_te >= HIGH)
        quiet = (now_cls < HIGH) & (sev_te < HIGH)
        flood = sev_te >= HIGH
        routed = onset & data["_up_above"].to_numpy()[test][ok_te]
        results[str(h)] = {}
        for arm, cols in (("plain", plain_idx), ("relative", np.arange(Xtr.shape[1]))):
            models = {}
            for name, extra in (("reg", {}), ("q10", {"objective": "reg:quantileerror", "quantile_alpha": 0.1,
                                                       "n_estimators": 400}),
                                ("q90", {"objective": "reg:quantileerror", "quantile_alpha": 0.9,
                                         "n_estimators": 400})):
                m = xgb.XGBRegressor(**{**REG, **extra, "random_state": args.seed})
                m.fit(Xtr[ok_tr][:, cols], ytr, verbose=False)
                models[name] = m.predict(Xte[ok_te][:, cols]).astype(np.float64) + cur_te
                del m; gc.collect()
            pred, lo, hi = models["reg"], models["q10"], models["q90"]
            sigma = np.maximum(np.abs(hi - lo) / (2 * Z90), 0.01)
            with np.errstate(invalid="ignore"):
                p_mod = 1 - ndtr((st[:, 2] - pred) / sigma)
            pages = p_mod >= TAU
            cover = np.mean((y_te >= np.minimum(lo, hi)) & (y_te <= np.maximum(lo, hi)))
            row = {"onset_recall": float(pages[onset].mean()), "onsets": int(onset.sum()),
                   "routed_onset_recall": float(pages[routed].mean()) if routed.any() else None,
                   "routed_onsets": int(routed.sum()),
                   "quiet_false_rate": float(pages[quiet].mean()),
                   "quiet_false_per_10k": float(pages[quiet].sum() / quiet.sum() * 1e4),
                   "mae": float(np.mean(np.abs(pred - y_te))),
                   "mae_flood": float(np.mean(np.abs(pred - y_te)[flood])),
                   "interval_coverage": float(cover)}
            results[str(h)][arm] = row
            rr = row["routed_onset_recall"]
            print(f"T+{h}h {arm:9s} onset recall {row['onset_recall']:.3f} (n{row['onsets']}) | "
                  f"routed {rr if rr is None else round(rr, 3)} (n{row['routed_onsets']}) | "
                  f"quiet pages {row['quiet_false_per_10k']:.1f}/10k | MAE {row['mae']:.4f} "
                  f"flood {row['mae_flood']:.3f} | 80% coverage {row['interval_coverage']:.3f}")
    Path(args.out).write_text(json.dumps({"seed": args.seed, "tau": TAU, "relative_inputs": rel_cols, "results": results}, indent=2))
    print(f"✓ Saved {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
