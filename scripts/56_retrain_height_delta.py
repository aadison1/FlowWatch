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

--upstream-relative (v9 candidate): the same retrain from the v8 bundle, with
scripts/61's six upstream-relative inputs appended for the height models only
(upstream height and 3 h rise against that gauge's own action-to-moderate
band). The bundle records them as `height_extra_inputs` plus each station's
`upstream_rel_stages`, and every reader passes them via predict_height(extra=).
Saved as forecast_model_xgb_v9.pkl — again NOT the live bundle.

Usage:
  python3 scripts/56_retrain_height_delta.py [--base models/forecast_model_xgb_v7.pkl]
  python3 scripts/56_retrain_height_delta.py --upstream-relative   # v9, from v8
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


LAYOUT_FILE = Path("data/raw/upstream_training_layout.csv")
STAGES_FILE = Path("data/raw/flood_stages.csv")


def upstream_rel_stages() -> dict:
    """{station: [[action, moderate] or None] * 3} in training's slot order
    (scripts/51), any stage source — the same table scripts/61 measured."""
    import pandas as pd
    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    st = {r.station_id.strip().lstrip("0"): (r.action_stage, r.moderate_stage)
          for r in sdf.itertuples()}
    lay = pd.read_csv(LAYOUT_FILE, dtype={"station_id": str, "upstream_id": str})
    out = {}
    for r in lay.itertuples():
        sid, k = r.station_id.lstrip("0"), int(r.slot)
        a_m = st.get(str(r.upstream_id).lstrip("0"))
        row = out.setdefault(sid, [None, None, None])
        if a_m and pd.notna(a_m[0]) and pd.notna(a_m[1]) and a_m[1] > a_m[0]:
            row[k - 1] = [float(a_m[0]), float(a_m[1])]
    return out


def load_arrays(base: dict, rel_stages: dict = None):
    """
    The rows scripts/13 trained on, straight into preallocated float32 arrays.

    load_dataset() materialises all 102 columns as a 3.85 GB frame and then a
    2.56 GB feature matrix from it; on this 8 GB machine, with ~3 GB of disk
    left for swap, the kernel killed two runs for it. This reads only the
    features, current height and height targets, applies load_dataset()'s
    exact per-station sample (same fraction, same seed — sample() picks rows
    from the row count and seed alone), and fills arrays in place. No frame,
    no sort: the train/test split is v7's recorded cutoff, so v8 is scored
    on exactly the time v7 never saw.
    """
    import pandas as pd
    import pyarrow.parquet as pq
    summary = json.loads((MODELS_DIR / "forecast_training_summary.json").read_text())
    cutoff = pd.Timestamp(summary["train_test_cutoff"])
    fc = base["feature_cols"]
    horizons = list(base["forecast_horizons"])
    source_map = train_mod._load_station_source_map()
    files = sorted(f for f in train_mod.DATASET_FILE.glob("*.parquet") if not f.name.startswith("."))

    def frac_for(f):
        src = source_map.get(f.stem.lstrip("0") or f.stem, "unknown")
        return 1.0 if src in train_mod.WEAK_THRESHOLD_SOURCES else train_mod.SAMPLE_FRACTION

    sizes = []
    for f in files:
        n = pq.ParquetFile(f).metadata.num_rows
        fr = frac_for(f)
        sizes.append(n if fr >= 1.0 else int(round(fr * n)))
    total = sum(sizes)
    n_extra = len(train_mod.UPSTREAM_REL_INPUTS) if rel_stages is not None else 0
    X = np.empty((total, len(fc) + n_extra), dtype=np.float32)
    cur = np.empty(total, dtype=np.float32)
    tgt = {h: np.empty(total, dtype=np.float32) for h in horizons}
    ok = {h: np.empty(total, dtype=bool) for h in horizons}
    is_test = np.empty(total, dtype=bool)
    cols = ["datetime"] + fc + [f"target_height_{h}h" for h in horizons] + \
           [f"target_severity_{h}h" for h in horizons]
    pos = 0
    for f, n in zip(files, sizes):
        chunk = pd.read_parquet(f, columns=cols)
        if frac_for(f) < 1.0:
            chunk = chunk.sample(frac=frac_for(f), random_state=42)
        assert len(chunk) == n, f"{f.name}: sampled {len(chunk)} rows, expected {n}"
        sl = slice(pos, pos + n)
        X[sl, :len(fc)] = chunk[fc].fillna(0).to_numpy(np.float32)
        if n_extra:
            X[sl, len(fc):] = train_mod.upstream_relative_inputs(
                chunk, rel_stages.get(f.stem.lstrip("0") or f.stem))
        cur[sl] = chunk["current_height"].to_numpy(np.float32)
        is_test[sl] = (pd.to_datetime(chunk["datetime"]) > cutoff).to_numpy()
        for h in horizons:
            tgt[h][sl] = chunk[f"target_height_{h}h"].to_numpy(np.float32)
            ok[h][sl] = (chunk[f"target_height_{h}h"].notna()
                         & chunk[f"target_severity_{h}h"].notna()).to_numpy()
        pos += n
        del chunk
    print(f"  loaded {total:,} rows from {len(files)} stations, cutoff {cutoff} — "
          f"peak RSS {train_mod._rss_mb()} MB")
    return X, cur, tgt, ok, is_test


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default=None,
                    help="default: v7 (the v8 build), or v8 with --upstream-relative")
    ap.add_argument("--upstream-relative", action="store_true",
                    help="v9 candidate: add scripts/61's upstream-relative height inputs")
    args = ap.parse_args()
    global CKPT, OUT
    if args.upstream_relative:
        args.base = args.base or str(MODELS_DIR / "forecast_model_xgb_v8.pkl")
        CKPT = CKPT.with_name("height_upstream_rel.checkpoint.pkl")
        OUT = MODELS_DIR / "forecast_model_xgb_v9.pkl"
    args.base = args.base or str(MODELS_DIR / "forecast_model_xgb_v7.pkl")
    import xgboost as xgb

    base = joblib.load(args.base)
    print(f"base bundle {args.base}: {base.get('model_type')}, "
          f"height_target={base.get('height_target', 'absolute')}")

    train_mod.assert_storage_present("loading the dataset")
    rel = upstream_rel_stages() if args.upstream_relative else None
    X, cur, tgt, ok, is_test = load_arrays(base, rel)
    horizons = list(base["forecast_horizons"])
    scaler = base["scaler"]
    if rel is None:
        scaler.copy = False             # scale X in place: it is not needed raw again
        X = scaler.transform(X)
        scaler.copy = True              # restored before it goes back in a bundle
    else:
        # Scale only the 84 base columns, in place and in row blocks: a
        # transform() of the column slice would copy ~2.6 GB. The extras are
        # already dimensionless (fractions of a stage band) and stay raw.
        nf = len(base["feature_cols"])
        mean, scale = scaler.mean_.astype(np.float32), scaler.scale_.astype(np.float32)
        for i in range(0, len(X), 500_000):
            blk = X[i:i + 500_000, :nf]
            blk -= mean
            blk /= scale
    print(f"  {len(X):,} rows, {int(is_test.sum()):,} after the cutoff — "
          f"peak RSS {train_mod._rss_mb()} MB")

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
        # The whole matrix goes in; test rows and rows without a target get
        # weight 0. No subset of X is ever materialised.
        Xtr = Xte = X
        w_tr = (ok[h] & ~is_test).astype(np.float32)
        y_tr = np.where(ok[h], tgt[h] - cur, 0.0).astype(np.float32)
        te = ok[h] & is_test
        print(f"\n  T+{h}h: {int(w_tr.sum()):,} train rows")
        reg = xgb.XGBRegressor(**params)
        reg.fit(Xtr, y_tr, sample_weight=w_tr, verbose=False)
        y_te, cur_te = tgt[h][te], cur[te]
        pred = reg.predict(Xte)[te] + cur_te
        mae_new = float(np.mean(np.abs(pred - y_te)))
        if rel is None:
            mae_old = float(np.mean(np.abs(base["horizon_models_reg"][h].predict(Xte)[te] - y_te)))
        else:   # v8's own figure on the same held-out rows (scripts/56's first run)
            mae_old = float(base["height_models_eval"][h]["mae_v8"])
        mae_persist = float(np.mean(np.abs(cur_te - y_te)))
        old, new = ("v8", "v9") if rel is not None else ("v7", "v8")
        print(f"    MAE on the held-out 20%: {old} {mae_old:.4f}  {new} {mae_new:.4f}  "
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
        done["eval"][h] = ({"mae_v7": mae_old, "mae_v8": mae_new} if rel is None else
                           {"mae_v7": float(base["height_models_eval"][h]["mae_v7"]),
                            "mae_v8": mae_old, "mae_v9": mae_new}) | {
                           "mae_persistence": mae_persist, "interval_coverage": cover}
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
        "lineage": (f"v8 = height models retrained on change-in-height (scripts/56) "
                    f"+ classifiers, scaler, calibration from {Path(args.base).name}"
                    if rel is None else
                    f"v9 = v8 + upstream-relative height inputs (scripts/61, 56 "
                    f"--upstream-relative); classifiers, scaler, calibration from "
                    f"{Path(args.base).name}"),
    })
    if rel is not None:
        bundle["height_extra_inputs"] = list(train_mod.UPSTREAM_REL_INPUTS)
        bundle["upstream_rel_stages"] = rel
    train_mod.atomic_dump(bundle, OUT)
    print(f"\n✓ Saved {OUT} (not deployed)")
    print(json.dumps({str(h): {k: round(v, 4) for k, v in e.items()}
                      for h, e in done["eval"].items()}, indent=2))
    CKPT.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
