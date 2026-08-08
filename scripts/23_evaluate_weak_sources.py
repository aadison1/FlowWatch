#!/usr/bin/env python3
"""
Precisely evaluate the model on the WEAK_THRESHOLD_SOURCES stations
(nws_spatial, default_degenerate_quantile) that scripts/20's comprehensive
backtest deliberately skips.

Why this needs to exist: those 32 stations are loaded at frac=1.0 (no
subsampling) in scripts/13's load_dataset(), specifically to give the model
more real rows for their already-rare HIGH/CRITICAL examples. That means
every one of their rows was eligible for training, so scripts/20's normal
"exclude the training subsample, evaluate the rest" trick can't produce a
leakage-free slice for them — there's no rows-never-touched-by-sampling to
fall back on.

But there IS still a genuinely unseen slice: scripts/13 always holds out
the most recent 20% of rows (by a single global chronological cutoff,
computed after sorting the loaded data by datetime) as test_df, and never
fits on it regardless of any station's sampling fraction. This script
reproduces load_dataset() exactly (same source map, same fractions, same
random_state=42) to find that exact same cutoff datetime, then evaluates
the current model on only the post-cutoff rows for the weak-source
stations — a precise, leakage-free measurement instead of a guess.

Usage:
  python3 scripts/23_evaluate_weak_sources.py
"""

import sys
import warnings
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import f1_score

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).parent))

from importlib import import_module
train_mod = import_module("13_train_forecast_model")

MODELS_DIR = Path("models")
TEST_FRACTION = train_mod.TEST_FRACTION
WEAK_THRESHOLD_SOURCES = train_mod.WEAK_THRESHOLD_SOURCES
SEVERITY_NAMES = train_mod.SEVERITY_NAMES


def per_class_f1(y_true, y_pred, cls):
    tp = np.sum((y_true == cls) & (y_pred == cls))
    fp = np.sum((y_true != cls) & (y_pred == cls))
    fn = np.sum((y_true == cls) & (y_pred != cls))
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0
    return precision, recall, f1, int(tp + fn)


def run():
    print("=" * 70)
    print("WEAK-SOURCE STATION EVALUATION (nws_spatial, default_degenerate_quantile)")
    print("=" * 70)

    print("\nReproducing scripts/13's load_dataset() exactly to find the "
          "same train/test cutoff it used...")
    df, feature_cols, target_cols = train_mod.load_dataset()

    source_map = train_mod._load_station_source_map()
    df["_source"] = df["station_id"].astype(str).apply(
        lambda sid: source_map.get(sid.lstrip("0") or sid, "unknown")
    )

    split_idx = int(len(df) * (1 - TEST_FRACTION))
    cutoff_dt = df.iloc[split_idx]["datetime"]
    print(f"  Global train/test cutoff: {cutoff_dt}")

    test_mask = df.index >= split_idx  # df is already sorted by datetime
    bundle = joblib.load(MODELS_DIR / "forecast_model_xgb.pkl")
    scaler = bundle["scaler"]

    for source in sorted(WEAK_THRESHOLD_SOURCES):
        source_mask = df["_source"] == source
        eval_df = df[source_mask & test_mask].copy()
        print(f"\n{'─' * 60}")
        print(f"  source={source}  "
              f"rows total: {int(source_mask.sum()):,}  "
              f"| genuinely held-out (post-cutoff): {len(eval_df):,}")

        if len(eval_df) == 0:
            print("  No held-out rows for this source — cannot evaluate.")
            continue

        X = scaler.transform(eval_df[feature_cols].fillna(0).values.astype(np.float32))

        for h in bundle["forecast_horizons"]:
            sev_col = f"target_severity_{h}h"
            if sev_col not in eval_df.columns:
                continue
            mask = eval_df[sev_col].notna()
            if mask.sum() == 0:
                continue
            y_true = eval_df.loc[mask, sev_col].values.astype(int)
            y_pred = bundle["horizon_models_cls"][h].predict(X[mask.values])
            macro_f1 = f1_score(y_true, y_pred, average="macro", zero_division=0)
            print(f"\n  T+{h}h — macro_F1={macro_f1:.3f}  n={mask.sum():,}")
            for cls_id, name in [(3, "HIGH"), (4, "CRITICAL")]:
                p, r, f1, support = per_class_f1(y_true, y_pred, cls_id)
                print(f"      {name:9s}: precision={p:.3f} recall={r:.3f} "
                      f"f1={f1:.3f} support={support:,}")

    print("\n" + "=" * 70)
    print("DONE")
    print("=" * 70)


if __name__ == "__main__":
    run()
