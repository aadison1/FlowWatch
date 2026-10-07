#!/usr/bin/env python3
"""
Comprehensive backtest of the trained XGBoost model against the ENTIRE
existing forecast dataset (all ~736 stations, ~78M windows spanning
2007-2026) — not a sample, not 2 hand-picked events. This is what actually
tells us where the model is weak: aggregate metrics look great (F1 0.87)
but that's dominated by the ~80% of rows that are NONE-severity, easy
cases. What matters for a real emergency-warning system is how well it
does specifically on HIGH/CRITICAL rows, and whether performance holds up
across regions, seasons, and threshold-quality tiers.

Processes one station file at a time (never concatenates the full 78M
rows into memory at once) — this machine has crashed from OOM twice this
project already running much smaller in-memory operations.

Usage:
  python3 scripts/20_comprehensive_backtest.py
"""

import json
import sys
import warnings
from collections import defaultdict
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

MODELS_DIR  = Path("models")
DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE    = Path("data/backtest_results.json")

SEVERITY_NAMES = {0: "NONE", 1: "LOW", 2: "MODERATE", 3: "HIGH", 4: "CRITICAL"}
N_CLASSES = 5

# Imported from the training script rather than copied, because this script's
# entire "evaluated on unseen data" guarantee depends on reproducing scripts/13's
# sampling EXACTLY. Hand-maintained copies of these two values drifted apart
# once already (frac 0.10 here vs 0.05 there) and silently turned every number
# this script produces into a partly-in-sample result — no error, no warning,
# just untrustworthy output. Importing makes that class of bug impossible.
#
# (scripts/13 creates models/ and data/eda_plots/ at import time, so this needs
# the external drive mounted — which this script already requires anyway.)
sys.path.insert(0, str(Path(__file__).parent))
train_mod = import_module("13_train_forecast_model")

WEAK_THRESHOLD_SOURCES = train_mod.WEAK_THRESHOLD_SOURCES
SAMPLE_FRACTION        = train_mod.SAMPLE_FRACTION


def load_station_source_map():
    df = pd.read_csv(STAGES_FILE)
    df["station_id"] = df["station_id"].astype(str).str.strip()
    return dict(zip(df["station_id"], df["source"]))


def confusion_matrix(y_true, y_pred, n_classes=N_CLASSES):
    cm = np.zeros((n_classes, n_classes), dtype=np.int64)
    valid = ~np.isnan(y_true)
    yt = y_true[valid].astype(int)
    yp = y_pred[valid].astype(int)
    np.add.at(cm, (yt, yp), 1)
    return cm


def cm_to_metrics(cm):
    """Per-class precision/recall/F1 + macro F1 from an accumulated confusion matrix."""
    metrics = {}
    f1s = []
    for c in range(N_CLASSES):
        tp = cm[c, c]
        fp = cm[:, c].sum() - tp
        fn = cm[c, :].sum() - tp
        support = cm[c, :].sum()
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall    = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0
        metrics[SEVERITY_NAMES[c]] = {
            "precision": round(float(precision), 4),
            "recall":    round(float(recall), 4),
            "f1":        round(float(f1), 4),
            "support":   int(support),
        }
        if support > 0:
            f1s.append(f1)
    metrics["macro_f1"] = round(float(np.mean(f1s)), 4) if f1s else 0.0
    metrics["accuracy"] = round(float(np.trace(cm) / cm.sum()), 4) if cm.sum() > 0 else 0.0
    return metrics


class Accumulator:
    """Accumulates MAE/RMSE sums and a confusion matrix without holding raw rows."""
    def __init__(self):
        self.n = 0
        self.abs_err_sum = 0.0
        self.sq_err_sum = 0.0
        self.cm = np.zeros((N_CLASSES, N_CLASSES), dtype=np.int64)

    def update(self, true_h, pred_h, true_s, pred_s):
        valid = ~np.isnan(true_h)
        err = pred_h[valid] - true_h[valid]
        self.n += int(valid.sum())
        self.abs_err_sum += float(np.abs(err).sum())
        self.sq_err_sum += float((err ** 2).sum())
        self.cm += confusion_matrix(true_s, pred_s)

    def summary(self):
        mae = self.abs_err_sum / self.n if self.n else None
        rmse = float(np.sqrt(self.sq_err_sum / self.n)) if self.n else None
        out = {"n": self.n, "mae": round(mae, 4) if mae is not None else None,
               "rmse": round(rmse, 4) if rmse is not None else None}
        out.update(cm_to_metrics(self.cm))
        return out


def run(model_path: Path | None = None, out_path: Path | None = None):
    """
    `model_path` lets an older bundle be scored against the CURRENT dataset.
    That is the only fair way to choose between two models after the labels
    have changed: comparing each model's own historical backtest compares
    different ground truths, not different models.
    """
    print("=" * 70)
    print("COMPREHENSIVE BACKTEST — full historical dataset, all stations")
    print("=" * 70)

    model_path = model_path or (MODELS_DIR / "forecast_model_xgb.pkl")
    print(f"  model: {model_path}")
    bundle = joblib.load(model_path)
    feat_cols = bundle["feature_cols"]
    scaler = bundle["scaler"]
    horizons = bundle["forecast_horizons"]
    source_map = load_station_source_map()

    station_files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    print(f"\nProcessing {len(station_files)} station files...\n")

    # Breakdown dimensions, one Accumulator set per horizon per group
    overall = {h: Accumulator() for h in horizons}
    by_region = defaultdict(lambda: {h: Accumulator() for h in horizons})
    by_source = defaultdict(lambda: {h: Accumulator() for h in horizons})
    by_season = defaultdict(lambda: {h: Accumulator() for h in horizons})

    n_rows_total = 0
    n_errors = 0

    for i, f in enumerate(station_files):
        sid = f.stem
        lookup_id = sid.lstrip("0") or sid
        source = source_map.get(lookup_id, "unknown")

        try:
            df = pd.read_parquet(f)
        except Exception as e:
            n_errors += 1
            continue
        if len(df) == 0:
            continue

        # scripts/13's WEAK_THRESHOLD_SOURCES (nws_spatial,
        # default_degenerate_quantile — 32 stations total) are now loaded
        # at frac=1.0, not subsampled, specifically to give the model more
        # real rows for their already-rare HIGH/CRITICAL examples. That
        # means every row from these stations was eligible for training,
        # so there's no way to reconstruct a genuinely-unseen slice for
        # them without also knowing scripts/13's exact global chronological
        # train/test cutoff (not persisted anywhere right now). Rather than
        # risk leakage by under-excluding, skip these stations here
        # entirely — trades away independent backtest visibility for this
        # narrow category (32/736 stations) for a guarantee of zero
        # leakage on it.
        if source in WEAK_THRESHOLD_SOURCES:
            continue

        # Exclude every row that COULD have been in training. scripts/13's
        # load_dataset() samples SAMPLE_FRACTION per station with
        # random_state=42 before training (for every station NOT in
        # WEAK_THRESHOLD_SOURCES above). Reusing that exact same call
        # reproduces which rows were selected, and dropping them (not just
        # resampling the full file with the same seed, which was the original
        # bug here: produces a *different* subsample but doesn't guarantee zero
        # overlap with the training sample) guarantees every row evaluated
        # below is something the model has never seen in any capacity. The
        # fraction is imported from scripts/13, not retyped, so it cannot
        # silently drift out of sync again.
        train_sample_idx = df.sample(frac=SAMPLE_FRACTION, random_state=42).index
        unseen = df.drop(index=train_sample_idx)
        if len(unseen) == 0:
            continue

        # Downcast + subsample very large station files to keep this
        # tractable — still thousands of rows per station, millions overall.
        # Different random_state than the training sample's, purely to keep
        # subsampling-of-the-already-clean-set unbiased.
        if len(unseen) > 50000:
            df = unseen.sample(n=50000, random_state=7)
        else:
            df = unseen

        X = df[feat_cols].fillna(0).values.astype(np.float32)
        X_sc = scaler.transform(X)

        region = (
            "coastal" if df["coastal_flag"].iloc[0] == 1 else
            "hill_country" if df["hill_country_flag"].iloc[0] == 1 else
            "central"
        )
        months = df["month"].values if "month" in df.columns else None

        for h in horizons:
            cls_model = bundle["horizon_models_cls"][h]
            pred_h = train_mod.predict_height(bundle, "reg", h, X_sc, df["current_height"].to_numpy(),
                                              extra=train_mod.height_extra(bundle, df, sid))
            pred_s = cls_model.predict(X_sc)
            true_h = df[f"target_height_{h}h"].values
            true_s = df[f"target_severity_{h}h"].values

            overall[h].update(true_h, pred_h, true_s, pred_s)
            by_region[region][h].update(true_h, pred_h, true_s, pred_s)
            by_source[source][h].update(true_h, pred_h, true_s, pred_s)

            if months is not None:
                for season, mask in [
                    ("winter", np.isin(months, [12, 1, 2])),
                    ("spring", np.isin(months, [3, 4, 5])),
                    ("summer", np.isin(months, [6, 7, 8])),
                    ("fall",   np.isin(months, [9, 10, 11])),
                ]:
                    if mask.any():
                        by_season[season][h].update(
                            true_h[mask], pred_h[mask], true_s[mask], pred_s[mask]
                        )

        n_rows_total += len(df)
        if (i + 1) % 100 == 0:
            print(f"  [{i+1:4d}/{len(station_files)}] stations processed, "
                  f"{n_rows_total:,} rows evaluated so far, {n_errors} errors")

    print(f"\nDone: {n_rows_total:,} total rows evaluated across {len(station_files)} stations, {n_errors} file errors")

    results = {
        "n_stations": len(station_files),
        "n_rows_evaluated": n_rows_total,
        "overall": {str(h): overall[h].summary() for h in horizons},
        "by_region": {r: {str(h): acc[h].summary() for h in horizons} for r, acc in by_region.items()},
        "by_threshold_source": {s: {str(h): acc[h].summary() for h in horizons} for s, acc in by_source.items()},
        "by_season": {s: {str(h): acc[h].summary() for h in horizons} for s, acc in by_season.items()},
    }
    dest = out_path or OUT_FILE
    dest.write_text(json.dumps(results, indent=2))
    print(f"\n✓ Saved {dest}")

    print("\n" + "=" * 70)
    print("SUMMARY — Overall, per horizon")
    print("=" * 70)
    for h in horizons:
        s = overall[h].summary()
        print(f"  T+{h}h: MAE={s['mae']:.3f}ft RMSE={s['rmse']:.3f}ft macro_F1={s['macro_f1']:.3f} "
              f"n={s['n']:,}")
        for cls in ["HIGH", "CRITICAL"]:
            m = s[cls]
            print(f"      {cls:9s}: precision={m['precision']:.3f} recall={m['recall']:.3f} "
                  f"f1={m['f1']:.3f} support={m['support']:,}")

    print("\n" + "=" * 70)
    print("BACKTEST COMPLETE")
    print("=" * 70)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default=None,
                    help="bundle to score (default models/forecast_model_xgb.pkl). "
                         "Point it at an older one to compare models against the "
                         "same current labels.")
    ap.add_argument("--out", default=None, help="where to write results")
    a = ap.parse_args()
    run(Path(a.model) if a.model else None,
        Path(a.out) if a.out else None)
