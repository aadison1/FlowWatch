#!/usr/bin/env python3
"""
v8: retrain the height models to predict the CHANGE in height.

scripts/54 found v7's height regressor loses to persistence at 544 of 711
gauges on unseen time; scripts/55 found why and what fixes it. Predicting
absolute height with a tree ensemble leaves rounding error that dwarfs an
hour's movement, and gauges whose datum puts them at 160-200 ft sit far from
most of the training mass. Predicting the change, on the same rows and split:

                         absolute   change
  T+1h MAE                 0.126     0.015 ft
  T+1h flood-hour MAE      0.467     0.034
  gauges beating persistence  20%      89%
  phantom jumps / 10k       77.7      0.1
  T+6h MAE                 0.228     0.100
  T+6h height->sev F1 CRIT 0.678     0.929

Only the height models change — point forecast, q10 and q90 — so everything
validated about v7's severity classifier (its weights, calibration, holdout
F1) carries over untouched. Same sampled rows, same chronological split, the
same scaler: v7's, reused rather than refit.

The bundle gets `height_target = "delta"`; every consumer adds the current
height back (scripts/13 `predict_height`). Saved as forecast_model_xgb_v8.pkl
— NOT the live bundle. Deploying is a separate, measured decision.

Checkpointed per horizon on local disk (the drive has dropped mid-run three
times). Peak memory is kept down by freeing the 3.9 GB frame once the arrays
are extracted.

Usage:
  python3 scripts/56_retrain_height_delta.py [--base models/forecast_model_xgb_v7.pkl]
"""

import argparse
import gc
import json
import sys
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
train_mod = import_module("13_train_forecast_model")

MODELS_DIR = Path("models")
# On the external drive, not the laptop: the internal disk had ~3 GB free,
# training pushes macOS swap (which lives on that disk) to ~6 GB, and the
# first full run died with ENOSPC writing its T+2h checkpoint. If the drive
# drops mid-run the final bundle cannot be saved to models/ either, so this
# adds no new failure mode.
CKPT = Path("models").resolve().parent / "checkpoints" / "height_delta.checkpoint.pkl"
OUT = MODELS_DIR / "forecast_model_xgb_v8.pkl"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default=str(MODELS_DIR / "forecast_model_xgb_v7.pkl"))
    args = ap.parse_args()
    import xgboost as xgb

    base = joblib.load(args.base)
    print(f"base bundle {args.base}: {base.get('model_type')}, "
          f"height_target={base.get('height_target', 'absolute')}")

    train_mod.assert_storage_present("loading the dataset")
    df, feature_cols, _ = train_mod.load_dataset()
    assert feature_cols == base["feature_cols"], "feature set differs from the base bundle"
    split = int(len(df) * (1 - train_mod.TEST_FRACTION))
    horizons = list(base["forecast_horizons"])

    cur = df["current_height"].to_numpy(np.float32)
    tgt = {h: df[f"target_height_{h}h"].to_numpy(np.float32) for h in horizons}
    ok = {h: (df[f"target_height_{h}h"].notna() & df[f"target_severity_{h}h"].notna()).to_numpy()
          for h in horizons}
    X = df[feature_cols].to_numpy(np.float32)
    del df
    gc.collect()
    scaler = base["scaler"]
    scaler.copy = False                 # scale X in place: it is not needed raw again
    X = scaler.transform(X)
    scaler.copy = True                  # restored before it goes back in a bundle
    print(f"  {len(X):,} rows, split at {split:,} — peak RSS {train_mod._rss_mb()} MB")

    params = {"n_estimators": 600, "max_depth": 7, "learning_rate": 0.06, "subsample": 0.8,
              "colsample_bytree": 0.75, "min_child_weight": 5, "gamma": 0.1,
              "reg_lambda": 1.5, "random_state": 42, "tree_method": "hist", "n_jobs": 3}

    done = joblib.load(CKPT) if CKPT.exists() else {"reg": {}, "q10": {}, "q90": {}, "eval": {}}
    if done["reg"]:
        print(f"  resuming — horizons done: {sorted(done['reg'])}")
    for h in horizons:
        if h in done["reg"] and h in done["q10"] and h in done["q90"]:
            continue
        train_mod.assert_storage_present(f"T+{h}h")
        # No fancy indexing: X[rows] copies 6.1M x 84 floats (2 GB) on top of
        # X itself, and that is what got the first run SIGKILLed partway
        # through T+1h. Train on the contiguous slice instead and give rows
        # without a valid target weight 0 (their label is a placeholder) —
        # the fit is identical, the copy never happens.
        Xtr, Xte = X[:split], X[split:]                   # views
        w_tr = ok[h][:split].astype(np.float32)
        y_tr = np.where(ok[h][:split], tgt[h][:split] - cur[:split], 0.0).astype(np.float32)
        te = ok[h][split:]
        print(f"\n  T+{h}h: {int(w_tr.sum()):,} train rows")
        reg = xgb.XGBRegressor(**params)
        reg.fit(Xtr, y_tr, sample_weight=w_tr, verbose=False)
        y_te, cur_te = tgt[h][split:][te], cur[split:][te]
        pred = reg.predict(Xte)[te] + cur_te
        mae_new = float(np.mean(np.abs(pred - y_te)))
        mae_old = float(np.mean(np.abs(base["horizon_models_reg"][h].predict(Xte)[te] - y_te)))
        mae_persist = float(np.mean(np.abs(cur_te - y_te)))
        print(f"    MAE on the held-out 20%: v7 {mae_old:.4f}  v8 {mae_new:.4f}  "
              f"persistence {mae_persist:.4f} ft")
        done["reg"][h] = reg
        for q, name in ((0.1, "q10"), (0.9, "q90")):
            qm = xgb.XGBRegressor(**{**params, "n_estimators": 400},
                                  objective="reg:quantileerror", quantile_alpha=q)
            qm.fit(Xtr, y_tr, sample_weight=w_tr, verbose=False)
            done[name][h] = qm
        lo = done["q10"][h].predict(Xte)[te] + cur_te
        hi = done["q90"][h].predict(Xte)[te] + cur_te
        cover = float(np.mean((y_te >= np.minimum(lo, hi)) & (y_te <= np.maximum(lo, hi))))
        print(f"    80% interval coverage: {cover:.3f}")
        done["eval"][h] = {"mae_v7": mae_old, "mae_v8": mae_new, "mae_persistence": mae_persist,
                           "interval_coverage": cover}
        del reg, y_tr, w_tr, pred, lo, hi, y_te, cur_te
        gc.collect()
        CKPT.parent.mkdir(parents=True, exist_ok=True)
        train_mod.atomic_dump(done, CKPT)
        print(f"    ✓ checkpointed T+{h}h — peak RSS {train_mod._rss_mb()} MB")

    bundle = dict(base)
    bundle.update({
        "horizon_models_reg": done["reg"], "horizon_models_q10": done["q10"],
        "horizon_models_q90": done["q90"],
        "height_target": "delta",
        "height_models_eval": done["eval"],
        "lineage": f"v8 = height models retrained on change-in-height (scripts/56) "
                   f"+ classifiers, scaler, calibration from {Path(args.base).name}",
    })
    train_mod.atomic_dump(bundle, OUT)
    print(f"\n✓ Saved {OUT} (not deployed)")
    print(json.dumps({str(h): {k: round(v, 4) for k, v in e.items()}
                      for h, e in done["eval"].items()}, indent=2))
    CKPT.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
