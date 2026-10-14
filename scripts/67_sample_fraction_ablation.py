#!/usr/bin/env python3
"""
Would v8's height forecast improve with more of its own training rows?

v8's height models (scripts/56) were fit on the rows scripts/13 sampled:
SAMPLE_FRACTION = 8% of every station's hours (100% only for nws_spatial /
default_degenerate_quantile). The short-record `calibrated_recent` gauges —
the weakest category — therefore train on 8% of an already short record.
Before any retrain, one controlled ablation, scripts/61's harness and v8's
height-model parameters, identical stations and test rows, three arms:

  A  8%  of pre-cutoff rows (what v8 had)
  B  24% — A's rows are a strict subset of B's (one uniform draw per row),
           so the only difference is how much data
  C  8%, but every pre-cutoff row of calibrated_recent gauges

Scored on a fixed 30% of post-cutoff rows: height MAE (all hours and flood
hours), by threshold source, and onset recall at the paging threshold at a
matched quiet-river false page rate — the same yardsticks as scripts/61/66.

Usage:
  python3 scripts/67_sample_fraction_ablation.py [--stations 80] [--horizons 1,6]
Output:
  data/sample_fraction_ablation.json
"""

import argparse
import gc
import json
import sys
import zlib
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")
train_mod = import_module("13_train_forecast_model")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE = Path("data/sample_fraction_ablation.json")
HIGH, TAU, Z90 = 3, 0.20, 1.2815515655446004
BASE, MORE, TEST_KEEP = train_mod.SAMPLE_FRACTION, 0.24, 0.30
REG = dict(n_estimators=600, max_depth=7, learning_rate=0.06, subsample=0.8,
           colsample_bytree=0.75, min_child_weight=5, gamma=0.1, reg_lambda=1.5,
           tree_method="hist", n_jobs=4, random_state=42)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stations", type=int, default=80)
    ap.add_argument("--horizons", default="1,6")
    ap.add_argument("--seed", type=int, default=42, help="model seed (the rows stay fixed)")
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]
    import xgboost as xgb
    from scipy.special import ndtr
    from sklearn.preprocessing import StandardScaler

    cutoff = ep.train_test_cutoff()
    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    sdf["key"] = sdf.station_id.str.strip().str.lstrip("0")
    stage_map = {r.key: [r.action_stage, r.minor_stage, r.moderate_stage, r.major_stage] for r in sdf.itertuples()}
    source = dict(zip(sdf.key, sdf.source))
    files = sorted(f for f in DATASET_DIR.glob("*.parquet")
                   if not f.name.startswith(".") and f.stem.lstrip("0") in stage_map)
    rng = np.random.default_rng(42)
    pick = set(rng.choice(len(files), size=min(args.stations, len(files)), replace=False).tolist())
    pick |= {i for i, f in enumerate(files) if source.get(f.stem.lstrip("0")) == "calibrated_recent"}
    frames = []
    for n, i in enumerate(sorted(pick)):
        f = files[i]
        key = f.stem.lstrip("0")
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        u = np.random.default_rng(zlib.crc32(key.encode())).random(len(df))
        pre = (df["datetime"] <= cutoff).to_numpy()
        recent = source.get(key) == "calibrated_recent"
        keep = np.where(pre, (u < MORE) | recent, u < TEST_KEEP)
        df = df[keep].reset_index(drop=True)
        df["_u"] = u[keep].astype(np.float32)
        df["_recent"] = recent
        df["key"] = key
        for c in df.columns:
            if df[c].dtype == np.float64:
                df[c] = df[c].astype(np.float32)
        frames.append(df)
        if (n + 1) % 40 == 0:
            print(f"  loaded {n+1}/{len(pick)}")
    data = pd.concat(frames, ignore_index=True)
    frames.clear(); gc.collect()
    feat_cols = [c for c in data.columns if c not in ("datetime", "station_id", "key", "_u", "_recent")
                 and not c.startswith("target_") and data[c].dtype.kind in "fiub"]
    train_all = (data.datetime <= cutoff).to_numpy()
    test = ~train_all
    u = data["_u"].to_numpy()
    recent = data["_recent"].to_numpy()
    arms = {"A_8pct": train_all & (u < BASE),
            "B_24pct": train_all,
            "C_8pct_recent_all": train_all & ((u < BASE) | recent)}
    X = data[feat_cols].fillna(0).to_numpy(np.float32)
    sc = StandardScaler(copy=False).fit(X[arms["A_8pct"]])  # one scaler for every arm
    X = sc.transform(X)
    cur = data["current_height"].to_numpy(np.float64)
    keys = data["key"].to_numpy()
    targets = {h: (data[f"target_height_{h}h"].to_numpy(np.float64), data[f"target_severity_{h}h"].to_numpy())
               for h in horizons}
    del data; gc.collect()                                   # the frame and X never coexist past here
    src_te = np.array([source.get(k, "?") for k in keys[test]])
    st_te = np.array([np.maximum.accumulate(np.array([np.inf if pd.isna(v) else float(v)
                                                      for v in stage_map[k]])) for k in keys[test]])
    now_cls = np.array([np.searchsorted(s, c, side="right") for s, c in zip(st_te, cur[test])])
    print(f"{len(pick)} stations; train rows A {arms['A_8pct'].sum():,} / B {arms['B_24pct'].sum():,} / "
          f"C {arms['C_8pct_recent_all'].sum():,}; test {test.sum():,}")

    results = {}
    for h in horizons:
        y, sev = targets[h]
        ok_te = np.isfinite(y[test])
        y_te, cur_te, sev_te = y[test][ok_te], cur[test][ok_te], sev[test][ok_te]
        st, nc, src = st_te[ok_te], now_cls[ok_te], src_te[ok_te]
        onset, quiet, flood = (nc < HIGH) & (sev_te >= HIGH), (nc < HIGH) & (sev_te < HIGH), sev_te >= HIGH
        results[str(h)] = {}
        pm = {}
        for arm, mask in arms.items():
            tr = mask & np.isfinite(y)
            out = {}
            for name, extra in (("reg", {}), ("q10", {"objective": "reg:quantileerror", "quantile_alpha": 0.1, "n_estimators": 400}),
                                ("q90", {"objective": "reg:quantileerror", "quantile_alpha": 0.9, "n_estimators": 400})):
                m = xgb.XGBRegressor(**{**REG, **extra, "random_state": args.seed})
                m.fit(X[tr], (y[tr] - cur[tr]), verbose=False)
                out[name] = m.predict(X[test][ok_te]).astype(np.float64) + cur_te
                del m; gc.collect()
            err = np.abs(out["reg"] - y_te)
            sigma = np.maximum(np.abs(out["q90"] - out["q10"]) / (2 * Z90), 0.01)
            with np.errstate(invalid="ignore"):
                p = 1 - ndtr((st[:, 2] - out["reg"]) / sigma)
            pm[arm] = p
            row = {"train_rows": int(tr.sum()), "mae": float(err.mean()), "mae_flood": float(err[flood].mean()),
                   "persistence_mae": float(np.abs(cur_te - y_te).mean()),
                   "coverage80": float(np.mean((y_te >= np.minimum(out["q10"], out["q90"])) &
                                               (y_te <= np.maximum(out["q10"], out["q90"])))),
                   "onset_recall": float((p[onset] >= TAU).mean()), "onsets": int(onset.sum()),
                   "quiet_false_per_10k": float((p[quiet] >= TAU).sum() / quiet.sum() * 1e4),
                   "by_source": {s: {"mae": float(err[src == s].mean()), "rows": int((src == s).sum()),
                                     "mae_flood": float(err[(src == s) & flood].mean()) if ((src == s) & flood).any() else None}
                                 for s in sorted(set(src))}}
            results[str(h)][arm] = row
            print(f"T+{h}h {arm:18s} rows {row['train_rows']:>9,}  MAE {row['mae']:.4f}  flood {row['mae_flood']:.3f}  "
                  f"cover {row['coverage80']:.3f}  onset {row['onset_recall']:.3f}  quiet {row['quiet_false_per_10k']:.1f}/10k  "
                  f"recent MAE {row['by_source'].get('calibrated_recent', {}).get('mae', float('nan')):.4f}")
        target = (pm["A_8pct"][quiet] >= TAU).mean()
        for arm in arms:
            thr = float(np.quantile(pm[arm][quiet], 1 - target)) if target > 0 else 1.0
            results[str(h)][arm]["matched_onset_recall"] = float((pm[arm][onset] >= thr).mean())
            print(f"T+{h}h {arm:18s} at A's quiet false rate: onset {results[str(h)][arm]['matched_onset_recall']:.3f}")
    Path(args.out).write_text(json.dumps({"stations": len(pick), "fractions": [BASE, MORE], "seed": args.seed,
                                          "results": results}, indent=2))
    print(f"✓ Saved {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
