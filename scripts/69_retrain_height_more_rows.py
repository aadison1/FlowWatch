#!/usr/bin/env python3
"""
v10 candidate: v8's height models refit on three times the training rows.

scripts/67 (§5s) refit v8's height models on 24% instead of 8% of each
gauge's pre-cutoff hours, on 131 gauges: flood-hour error at T+6h -6%,
official gauges -3%, onset recall at a matched false page rate +5 points at
T+6h. A full refit at 24% is ~18M training rows — 6 GB as a float matrix,
which this 8 GB machine cannot hold (v8's 6M-row refit peaked at 4.1 GB).

So the rows are never materialised. An xgboost DataIter streams one gauge
at a time into a QuantileDMatrix, which keeps only each value's histogram
bin (one byte, not four); the labels for all six horizons are held as plain
arrays (~0.5 GB) and swapped in with set_label/set_weight. Everything else
is v8's: the scaler, the change-in-height target, the parameters, rows
without a target weighted 0, the weak-threshold gauges kept whole, the
classifiers and calibration. Only the three height models per horizon
change.

Checkpointed per horizon. Saved as forecast_model_xgb_v10.pkl — NOT the live
bundle; deploying is a separate, measured decision (scripts/47 --combined
against v8 on the same 304 floods).

Usage:
  caffeinate -i python3 scripts/69_retrain_height_more_rows.py [--fraction 0.24]
"""

import argparse
import gc
import json
import sys
import zlib
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
train_mod = import_module("13_train_forecast_model")

MODELS_DIR = Path("models")
BASE = MODELS_DIR / "forecast_model_xgb.pkl"            # v8, live
OUT = MODELS_DIR / "forecast_model_xgb_v10.pkl"
CKPT = Path("models").resolve().parent / "checkpoints" / "height_v10.checkpoint.pkl"
PARAMS = {"max_depth": 7, "eta": 0.06, "subsample": 0.8, "colsample_bytree": 0.75,
          "min_child_weight": 5, "gamma": 0.1, "lambda": 1.5, "seed": 42,
          "tree_method": "hist", "nthread": 6, "max_bin": 256}
ROUNDS = {"reg": 600, "q10": 400, "q90": 400}


def plan(fraction):
    """Per station: (file, row mask) — pre-cutoff rows only, sampled by one
    deterministic uniform draw per row (weak-threshold gauges kept whole)."""
    import pandas as pd
    import pyarrow.parquet as pq
    summary = json.loads((MODELS_DIR / "forecast_training_summary.json").read_text())
    cutoff = pd.Timestamp(summary["train_test_cutoff"])
    source_map = train_mod._load_station_source_map()
    files = sorted(f for f in train_mod.DATASET_FILE.glob("*.parquet") if not f.name.startswith("."))
    out = []
    for f in files:
        key = f.stem.lstrip("0") or f.stem
        dt = pd.to_datetime(pq.read_table(f, columns=["datetime"]).column(0).to_pandas())
        u = np.random.default_rng(zlib.crc32(key.encode())).random(len(dt))
        frac = 1.0 if source_map.get(key, "unknown") in train_mod.WEAK_THRESHOLD_SOURCES else fraction
        mask = (dt <= cutoff).to_numpy() & (u < frac)
        if mask.any():
            out.append((f, mask))
    return out, cutoff


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--fraction", type=float, default=0.24)
    ap.add_argument("--smoke", type=str, default=None, metavar="OUT",
                    help="5 stations, 10 rounds, no checkpoint, bundle written to OUT")
    args = ap.parse_args()
    global CKPT, OUT
    if args.smoke:
        ROUNDS.update(reg=60, q10=60, q90=60)
        OUT = Path(args.smoke)
        CKPT = Path(args.smoke).with_suffix(".ckpt.pkl")
    import pandas as pd
    import xgboost as xgb

    train_mod.assert_storage_present("loading the dataset")
    base = joblib.load(BASE)
    assert base.get("height_target") == "delta" and not base.get("height_extra_inputs"), \
        "base must be v8 (delta target, no extra inputs)"
    fc = base["feature_cols"]
    horizons = list(base["forecast_horizons"])
    mean = base["scaler"].mean_.astype(np.float32)
    scale = base["scaler"].scale_.astype(np.float32)

    stations, cutoff = plan(args.fraction)
    if args.smoke:
        stations = stations[::150]
    n = int(sum(m.sum() for _, m in stations))
    print(f"{len(stations)} stations, {n:,} pre-cutoff rows at {args.fraction:.0%} "
          f"(cutoff {cutoff}) — peak RSS {train_mod._rss_mb()} MB")

    # labels: change in height per horizon, weight 0 where the target is missing
    cur = np.empty(n, np.float32)
    dy = {h: np.empty(n, np.float32) for h in horizons}
    w = {h: np.empty(n, np.float32) for h in horizons}
    pos = 0
    lab_cols = ["current_height"] + [f"target_height_{h}h" for h in horizons] + \
               [f"target_severity_{h}h" for h in horizons]
    for f, m in stations:
        c = pd.read_parquet(f, columns=lab_cols)[m]
        sl = slice(pos, pos + len(c))
        cur[sl] = c["current_height"].to_numpy(np.float32)
        for h in horizons:
            ok = (c[f"target_height_{h}h"].notna() & c[f"target_severity_{h}h"].notna()).to_numpy()
            dy[h][sl] = np.where(ok, c[f"target_height_{h}h"].to_numpy(np.float32) - cur[sl], 0.0)
            w[h][sl] = ok.astype(np.float32)
        pos += len(c)
    assert pos == n
    print(f"  labels for {len(horizons)} horizons — peak RSS {train_mod._rss_mb()} MB")

    class Rows(xgb.DataIter):
        """One station per batch, scaled exactly as the bundle's scaler does."""
        def __init__(self):
            self.i = 0
            super().__init__(cache_prefix=None)

        def next(self, input_data):
            if self.i == len(stations):
                return False
            f, m = stations[self.i]
            X = pd.read_parquet(f, columns=fc)[m][fc].fillna(0).to_numpy(np.float32)
            X -= mean
            X /= scale
            input_data(data=X)
            self.i += 1
            return True

        def reset(self):
            self.i = 0

    dtrain = xgb.QuantileDMatrix(Rows(), max_bin=PARAMS["max_bin"])
    assert dtrain.num_row() == n, (dtrain.num_row(), n)
    print(f"  QuantileDMatrix {dtrain.num_row():,} x {dtrain.num_col()} — peak RSS {train_mod._rss_mb()} MB")

    done = joblib.load(CKPT) if CKPT.exists() else {"reg": {}, "q10": {}, "q90": {}, "rows": n,
                                                     "fraction": args.fraction}
    if done.get("fraction") != args.fraction:
        raise SystemExit(f"checkpoint {CKPT} is for fraction {done.get('fraction')}; move it aside")
    for h in horizons:
        if all(h in done[k] for k in ("reg", "q10", "q90")):
            print(f"  T+{h}h: done (checkpoint)")
            continue
        train_mod.assert_storage_present(f"T+{h}h")
        dtrain.set_label(dy[h])
        dtrain.set_weight(w[h])
        print(f"\n  T+{h}h: {int(w[h].sum()):,} rows with a target")
        for name in ("reg", "q10", "q90"):
            if h in done[name]:
                continue
            p = dict(PARAMS)
            if name == "reg":
                p["objective"] = "reg:squarederror"
            else:
                p.update(objective="reg:quantileerror", quantile_alpha=0.1 if name == "q10" else 0.9)
            booster = xgb.train(p, dtrain, num_boost_round=ROUNDS[name])
            # back into the sklearn wrapper every reader calls .predict(X) on
            m = xgb.XGBRegressor()
            m.load_model(bytearray(booster.save_raw("ubj")))
            done[name][h] = m
            del booster
            gc.collect()
            CKPT.parent.mkdir(parents=True, exist_ok=True)
            train_mod.atomic_dump(done, CKPT)
            print(f"    ✓ {name} — checkpointed, peak RSS {train_mod._rss_mb()} MB", flush=True)

    bundle = dict(base)
    bundle.update({
        "horizon_models_reg": done["reg"], "horizon_models_q10": done["q10"],
        "horizon_models_q90": done["q90"],
        "height_target": "delta",
        "lineage": (f"v10 = v8 with height models refit on {args.fraction:.0%} of pre-cutoff rows "
                    f"({n:,}; v8: 8%) via a streamed QuantileDMatrix (scripts/69); classifiers, "
                    f"scaler, calibration from v8"),
    })
    bundle.pop("height_models_eval", None)          # v8's held-out figures do not describe v10
    train_mod.atomic_dump(bundle, OUT)
    print(f"\n✓ Saved {OUT} (not deployed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
