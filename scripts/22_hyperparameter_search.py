#!/usr/bin/env python3
"""
Random search over XGBoost hyperparameters for the flood forecast model,
using genuine walk-forward CV (never a random split — see CLAUDE.md's
non-negotiable #10) to score each candidate.

Scope decisions, for tractability on an 8GB RAM machine:
  - Searches using T+1h as a representative horizon rather than all 6 —
    the current architecture already applies one shared hyperparameter
    set across all horizons (base_params_reg/cls in script 13), so tuning
    against one horizon and applying the winner everywhere matches how
    the model is actually structured.
  - Uses a subsample of the training data for search iterations (fast),
    then the winning config gets validated against the FULL genuine
    walk-forward CV (script 13's fixed implementation) before being
    adopted for a real retrain — the search itself is a fast approximate
    filter, not the final validation.
  - Scoring emphasizes HIGH/CRITICAL F1 alongside overall MAE, not just
    macro-F1/overall accuracy — those classes are what an emergency
    manager actually needs the model to get right, and they're a small
    minority of rows (macro-F1 already weights classes equally, but this
    adds an explicit tie-breaker favoring the rare/dangerous classes when
    two candidates are close).

Usage:
  python3 scripts/22_hyperparameter_search.py [--n-trials 20] [--sample-frac 0.15]
"""

import argparse
import json
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.metrics import f1_score, mean_absolute_error, mean_squared_error
from sklearn.preprocessing import StandardScaler

warnings.filterwarnings("ignore")

DATASET_DIR = Path("data/processed/forecast_dataset")
OUT_FILE    = Path("data/hyperparameter_search_results.json")
SEARCH_HORIZON = 1
N_CV_FOLDS  = 3   # fewer than script 13's 4 — this is a fast filter, not final validation

PARAM_SPACE = {
    "max_depth":        [4, 5, 6, 7, 8, 9],
    "learning_rate":    [0.02, 0.03, 0.05, 0.06, 0.08, 0.1],
    "n_estimators":     [200, 300, 400, 500],  # trimmed from up to 800 — see search's
                                                 # n_jobs/sample_frac comment below
    "subsample":        [0.6, 0.7, 0.8, 0.9, 1.0],
    "colsample_bytree": [0.6, 0.7, 0.75, 0.85, 1.0],
    "min_child_weight": [1, 3, 5, 8, 12],
    "reg_lambda":       [0.5, 1.0, 1.5, 2.0, 3.0],
    "gamma":            [0.0, 0.05, 0.1, 0.2, 0.3],
}


def load_sample(sample_frac: float) -> pd.DataFrame:
    station_files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    chunks = []
    for f in station_files:
        try:
            chunk = pd.read_parquet(f)
            if sample_frac < 1.0:
                chunk = chunk.sample(frac=sample_frac, random_state=42)
            float_cols = chunk.select_dtypes(include="float64").columns
            chunk[float_cols] = chunk[float_cols].astype("float32")
            chunks.append(chunk)
        except Exception:
            continue
    df = pd.concat(chunks, ignore_index=True)
    df["datetime"] = pd.to_datetime(df["datetime"])
    return df.sort_values("datetime").reset_index(drop=True)


def temporal_folds(df: pd.DataFrame, n_folds: int):
    n = len(df)
    fold_size = n // (n_folds + 1)
    splits = []
    for i in range(n_folds):
        train_end = fold_size * (i + 1)
        test_end = min(train_end + fold_size, n)
        splits.append((list(range(0, train_end)), list(range(train_end, test_end))))
    return splits


def sample_params(rng: np.random.RandomState) -> dict:
    return {k: rng.choice(v) for k, v in PARAM_SPACE.items()}


def score_candidate(params, df, feature_cols, height_col, severity_col, folds):
    """Genuine walk-forward CV score for one candidate — mean across folds."""
    maes, f1s, high_crit_f1s = [], [], []
    for tr_idx, te_idx in folds:
        train = df.iloc[tr_idx]
        test = df.iloc[te_idx]
        mask_tr = train[height_col].notna() & train[severity_col].notna()
        mask_te = test[height_col].notna() & test[severity_col].notna()
        if mask_tr.sum() < 500 or mask_te.sum() < 100:
            continue

        scaler = StandardScaler()
        Xtr = scaler.fit_transform(train.loc[mask_tr, feature_cols].values.astype(np.float32))
        Xte = scaler.transform(test.loc[mask_te, feature_cols].values.astype(np.float32))
        ytr_h = train.loc[mask_tr, height_col].values.astype(np.float32)
        yte_h = test.loc[mask_te, height_col].values.astype(np.float32)
        ytr_s = train.loc[mask_tr, severity_col].values.astype(np.int32)
        yte_s = test.loc[mask_te, severity_col].values.astype(np.int32)

        reg = xgb.XGBRegressor(**{**params, "tree_method": "hist", "n_jobs": 2, "random_state": 42})
        reg.fit(Xtr, ytr_h, verbose=False)
        pred_h = reg.predict(Xte)
        maes.append(float(mean_absolute_error(yte_h, pred_h)))

        cls = xgb.XGBClassifier(**{**params, "tree_method": "hist", "n_jobs": 2, "random_state": 42,
                                    "objective": "multi:softmax", "num_class": 5, "eval_metric": "mlogloss"})
        cls.fit(Xtr, ytr_s, verbose=False)
        pred_s = cls.predict(Xte)
        f1s.append(float(f1_score(yte_s, pred_s, average="macro", zero_division=0)))
        high_crit_mask = np.isin(yte_s, [3, 4])
        if high_crit_mask.sum() > 5:
            high_crit_f1s.append(float(f1_score(
                yte_s[high_crit_mask] >= 3, pred_s[high_crit_mask] >= 3,
                average="binary", zero_division=0,
            )))

    if not maes:
        return None
    return {
        "mae": float(np.mean(maes)),
        "f1_macro": float(np.mean(f1s)),
        "high_crit_f1": float(np.mean(high_crit_f1s)) if high_crit_f1s else None,
        "n_folds_used": len(maes),
    }


def composite_score(result: dict) -> float:
    """Lower MAE is better, higher F1 is better — normalize into one comparable score.
    Weighted toward high_crit_f1 since that's what actually matters for real alerts."""
    if result is None:
        return -1e9
    mae_score = -result["mae"]  # more negative = worse
    f1_score_ = result["f1_macro"]
    hc_score = result["high_crit_f1"] if result["high_crit_f1"] is not None else result["f1_macro"]
    return mae_score * 2.0 + f1_score_ * 3.0 + hc_score * 5.0


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n-trials", type=int, default=20)
    parser.add_argument("--sample-frac", type=float, default=0.15)
    args = parser.parse_args()

    print("=" * 70)
    print(f"HYPERPARAMETER SEARCH — {args.n_trials} trials, "
          f"{args.sample_frac*100:.0f}% data sample, T+{SEARCH_HORIZON}h, {N_CV_FOLDS}-fold CV")
    print("=" * 70)

    print("\nLoading sampled dataset...")
    t0 = time.time()
    df = load_sample(args.sample_frac)
    print(f"  {len(df):,} rows loaded in {time.time()-t0:.0f}s")

    target_cols = [c for c in df.columns if c.startswith("target_")]
    exclude = {"station_id", "datetime"} | set(target_cols)
    feature_cols = [c for c in df.columns if c not in exclude]
    height_col = f"target_height_{SEARCH_HORIZON}h"
    severity_col = f"target_severity_{SEARCH_HORIZON}h"

    folds = temporal_folds(df, N_CV_FOLDS)
    rng = np.random.RandomState(42)

    # Always include the current production params as trial 0 — a search
    # that can't even confirm it beats the status quo isn't worth adopting.
    current_params = {
        "max_depth": 7, "learning_rate": 0.06, "n_estimators": 600,
        "subsample": 0.8, "colsample_bytree": 0.75, "min_child_weight": 5,
        "reg_lambda": 1.5, "gamma": 0.1,
    }

    trials = [("current_production", current_params)]
    for i in range(args.n_trials):
        trials.append((f"trial_{i}", sample_params(rng)))

    results = []
    for name, params in trials:
        t0 = time.time()
        result = score_candidate(params, df, feature_cols, height_col, severity_col, folds)
        elapsed = time.time() - t0
        score = composite_score(result)
        results.append({"name": name, "params": params, "result": result,
                         "composite_score": score, "elapsed_s": round(elapsed, 1)})
        if result:
            hc = f"{result['high_crit_f1']:.3f}" if result["high_crit_f1"] is not None else "N/A"
            print(f"  [{name:20s}] MAE={result['mae']:.3f}ft F1={result['f1_macro']:.3f} "
                  f"HIGH/CRIT_F1={hc} score={score:.3f} ({elapsed:.0f}s)")
        else:
            print(f"  [{name:20s}] FAILED (insufficient fold data)")

    results.sort(key=lambda r: r["composite_score"], reverse=True)
    best = results[0]

    print(f"\n{'=' * 70}")
    print(f"BEST CANDIDATE: {best['name']}")
    print(f"{'=' * 70}")
    print(json.dumps(best, indent=2, default=str))

    current = next(r for r in results if r["name"] == "current_production")
    if best["name"] == "current_production":
        print("\nNo trial beat the current production hyperparameters — keeping them as-is.")
    else:
        improvement = best["composite_score"] - current["composite_score"]
        print(f"\nImprovement over current production: {improvement:+.3f} composite score")

    OUT_FILE.write_text(json.dumps(results, indent=2, default=str))
    print(f"\n✓ Saved full results to {OUT_FILE}")


if __name__ == "__main__":
    run()
