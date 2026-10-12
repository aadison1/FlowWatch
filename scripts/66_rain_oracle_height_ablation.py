#!/usr/bin/env python3
"""
Would a rainfall forecast — even a perfect one — improve the HEIGHT forecast?

scripts/63 found that neither observed nor perfectly-foreseen rainfall, at
the gauge or averaged over its basin, lets a dedicated exceedance model warn
more floods at a given false alarm rate. But that model is weaker than the
shipped rule (v8's height forecast read as a flood probability), so it leaves
open whether rain would help the model that actually pages. This answers that
directly, with scripts/61's harness: v8's height models (change in height,
point + q10 + q90) refit on identical rows, split and seed, three arms:

  plain       the 84 v8 inputs
  basinpast   + observed AORC rainfall over the gauge's basin and its
                nearest 50 km (scripts/64): 1/3/6/24 h
  basin       + the rain that actually fell over the basin in the next
                1/3/6 h — a PERFECT forecast, the ceiling for HRRR/QPF

Scored on post-cutoff rows: onset recall at the paging threshold (20%),
FLASH onset recall (river below action stage now, at or above moderate at
T+h — the floods rainfall is supposed to rescue), quiet-river false pages,
and onset recall at a MATCHED quiet false page rate, so an arm cannot look
better by simply paging more.

Usage:
  python3 scripts/66_rain_oracle_height_ablation.py [--stations 140] [--seed 42]
Output:
  data/rain_oracle_height_ablation.json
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
exc = import_module("63_exceedance_model")

DATASET_DIR = Path("data/processed/forecast_dataset")
OUT_FILE = Path("data/rain_oracle_height_ablation.json")
HIGH = 3
TAU = 0.20
Z90 = 1.2815515655446004
REG = dict(n_estimators=600, max_depth=7, learning_rate=0.06, subsample=0.8,
           colsample_bytree=0.75, min_child_weight=5, gamma=0.1, reg_lambda=1.5,
           tree_method="hist", n_jobs=4, random_state=42)
AORC_END = pd.Timestamp("2025-12-31 17:00")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stations", type=int, default=140)
    ap.add_argument("--per-station", type=int, default=10000)
    ap.add_argument("--horizons", default="3,6")
    ap.add_argument("--seed", type=int, default=42, help="model seed (the rows stay seed 42)")
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]
    import xgboost as xgb
    from scipy.special import ndtr
    from sklearn.preprocessing import StandardScaler

    cutoff = ep.train_test_cutoff()
    stage_map = exc.load_official_stages()
    layout = exc.load_layout()
    files = sorted(f for f in DATASET_DIR.glob("*.parquet")
                   if not f.name.startswith(".") and f.stem.lstrip("0") in stage_map
                   and not any(pd.isna(v) for v in stage_map[f.stem.lstrip("0")]))
    rng = np.random.default_rng(42)
    pick = rng.choice(len(files), size=min(args.stations, len(files)), replace=False)
    frames = []
    for n, idx in enumerate(sorted(pick)):
        f = files[idx]
        key = f.stem.lstrip("0")
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] <= AORC_END]                 # the rain record ends 2025
        tgt = f"target_severity_{max(horizons)}h"
        if len(df) > args.per_station:
            ev = np.flatnonzero((df[tgt] >= HIGH).to_numpy())
            quiet = np.flatnonzero((df[tgt] < HIGH).to_numpy())
            keep_q = max(args.per_station - len(ev), 0)
            if len(quiet) > keep_q:
                quiet = rng.choice(quiet, size=keep_q, replace=False)
            df = df.iloc[np.sort(np.concatenate([ev, quiet]))].reset_index(drop=True)
        rain = exc.rain_block(key, [layout.get((key, k)) for k in (1, 2, 3)], df["datetime"], "basin")
        for c in rain.columns:
            df[f"rain__{c}"] = rain[c].to_numpy(np.float32)
        df["key"] = key
        frames.append(df)
        if (n + 1) % 20 == 0:
            print(f"  loaded {n+1}/{len(pick)}")
    data = pd.concat(frames, ignore_index=True).sort_values("datetime").reset_index(drop=True)
    frames.clear(); gc.collect()
    for c in data.columns:
        if data[c].dtype == np.float64:
            data[c] = data[c].astype(np.float32)
    base_cols = [c for c in data.columns if c not in ("datetime", "station_id", "key")
                 and not c.startswith("target_") and not c.startswith("rain__") and data[c].dtype.kind in "fiub"]
    past_cols = [f"rain__{c}" for c in exc.BASIN_PAST]
    fut_cols = [f"rain__{c}" for c in exc.BASIN_FUTURE]
    feat_cols = base_cols + past_cols + fut_cols
    arms = {"plain": np.arange(len(base_cols)),
            "basinpast": np.arange(len(base_cols) + len(past_cols)),
            "basin": np.arange(len(feat_cols))}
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
    print(f"{len(pick)} stations, {len(data):,} rows (train {train.sum():,} / test {test.sum():,}); "
          f"rain coverage {data[past_cols[0]].notna().mean():.1%}")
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
        flash = (now_cls < 1) & (sev_te >= HIGH)
        quiet = (now_cls < HIGH) & (sev_te < HIGH)
        results[str(h)] = {}
        pm = {}
        for arm, cols in arms.items():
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
            pm[arm] = p_mod
            pages = p_mod >= TAU
            row = {"onset_recall": float(pages[onset].mean()), "onsets": int(onset.sum()),
                   "flash_recall": float(pages[flash].mean()) if flash.any() else None,
                   "flash_onsets": int(flash.sum()),
                   "quiet_false_per_10k": float(pages[quiet].sum() / quiet.sum() * 1e4),
                   "mae": float(np.mean(np.abs(pred - y_te))),
                   "mae_flood": float(np.mean(np.abs(pred - y_te)[sev_te >= HIGH]))}
            results[str(h)][arm] = row
            print(f"T+{h}h {arm:9s} onset {row['onset_recall']:.3f} (n{row['onsets']}) | flash "
                  f"{row['flash_recall'] if row['flash_recall'] is None else round(row['flash_recall'], 3)} "
                  f"(n{row['flash_onsets']}) | quiet pages {row['quiet_false_per_10k']:.1f}/10k | "
                  f"MAE {row['mae']:.4f} flood {row['mae_flood']:.3f}")
        # matched: each arm's threshold set so its quiet false-page rate equals plain's at TAU
        target = (pm["plain"][quiet] >= TAU).mean()
        for arm in arms:
            q = pm[arm][quiet]
            thr = np.quantile(q, 1 - target) if target > 0 else 1.0
            results[str(h)][arm]["matched_threshold"] = float(thr)
            results[str(h)][arm]["matched_onset_recall"] = float((pm[arm][onset] >= thr).mean())
            results[str(h)][arm]["matched_flash_recall"] = (float((pm[arm][flash] >= thr).mean())
                                                            if flash.any() else None)
            print(f"T+{h}h {arm:9s} at plain's quiet false rate ({target*1e4:.1f}/10k): threshold "
                  f"{thr:.3f}, onset {results[str(h)][arm]['matched_onset_recall']:.3f}, flash "
                  f"{results[str(h)][arm]['matched_flash_recall']}")
        del pm; gc.collect()
    Path(args.out).write_text(json.dumps({"seed": args.seed, "tau": TAU, "stations": len(pick),
                                          "rain_end": str(AORC_END), "results": results}, indent=2))
    print(f"✓ Saved {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
