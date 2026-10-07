#!/usr/bin/env python3
"""
Train the 6-hour flood forecast model.

Two model tiers:

  TIER 1 — XGBoost (fast, interpretable, SHAP-ready)
    Multi-output regression: predict gage height at T+1h … T+6h
    Separate XGBClassifier per severity horizon (T+1h, T+3h, T+6h)
    Quantile regression (XGBoost native) for confidence intervals

  TIER 2 — LSTM (deep learning, captures temporal dynamics)
    Sequence-to-sequence: 48-timestep input → 6-step forecast
    Multi-task output: regression head (height) + classification head (severity)
    MC Dropout for uncertainty quantification → confidence score
    Auto-enabled when MPS (Apple Silicon) or CUDA is available

Evaluation:
  Walk-forward temporal CV (4 folds — each fold is 1 year of test data)
  Per-horizon metrics: MAE, RMSE for regression | F1-macro for classification
  Confusion matrix for severity classes
  Calibration curve for confidence scores

Outputs:
  models/forecast_model_xgb.pkl       — XGBoost bundle
  models/forecast_model_lstm.pt       — LSTM state dict (if trained)
  models/forecast_training_summary.json
  data/eda_plots/forecast_*.png       — evaluation plots

Usage:
  python3 scripts/13_train_forecast_model.py
  python3 scripts/13_train_forecast_model.py --no-lstm   # XGBoost only
"""

import argparse
import gc
import json
import warnings
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import (
    f1_score, mean_absolute_error, mean_squared_error,
    confusion_matrix, classification_report,
)
from sklearn.preprocessing import StandardScaler

warnings.filterwarnings("ignore")

# ─── Config ──────────────────────────────────────────────────────────────────

DATASET_FILE = Path("data/processed/forecast_dataset")
MODELS_DIR   = Path("models")
EDA_DIR      = Path("data/eda_plots")
STAGES_FILE  = Path("data/raw/flood_stages.csv")
# Local disk (not data/ or models/, both symlinks to the external drive) —
# see the comment at checkpoint_path's definition in train_xgboost().
LOCAL_CHECKPOINT_DIR = Path(".local_checkpoints")


def _ensure_output_dirs() -> None:
    """
    Create the output directories, at point of use rather than at import.

    These used to be module-level `mkdir` calls, which meant merely IMPORTING
    this module required the external drive to be mounted — and both
    scripts/20 and scripts/23 import it purely to read SAMPLE_FRACTION and
    WEAK_THRESHOLD_SOURCES. Worse, `mkdir(exist_ok=True)` still raises
    FileExistsError when the path is a *dangling symlink*, which is exactly
    what models/ and data/ are whenever the NO NAME drive is unplugged — so
    the failure was a confusing FileExistsError about a file that doesn't
    exist, rather than anything pointing at the real cause.
    """
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    EDA_DIR.mkdir(parents=True, exist_ok=True)

# Stations whose flood-stage thresholds come from these sources have very
# few stations each (17 and 15, per data/raw/flood_stages.csv), so their
# already-rare HIGH/CRITICAL rows get hit hardest by subsampling — the
# comprehensive backtest (script 20) showed nws_spatial's HIGH F1 actively
# regressing (0.182 -> 0.091) purely from the 0.10 -> 0.05 sample_fraction
# cut needed to stop the OOM kills. These sources are exempted from
# subsampling entirely (frac=1.0) rather than sharing the global fraction.
WEAK_THRESHOLD_SOURCES = {"nws_spatial", "default_degenerate_quantile"}

# Per-station row sampling fraction used by load_dataset(). Module-level rather
# than only a default argument because scripts/20 and scripts/23 must reproduce
# this EXACT value to reconstruct which rows were eligible for training — they
# import it from here instead of hardcoding a copy. A copy drifted from this
# value once already (0.10 vs 0.05) and silently invalidated script 20's
# "unseen data" guarantee with no error; importing it makes that impossible.
SAMPLE_FRACTION = 0.08

FORECAST_HORIZONS = [1, 2, 3, 4, 5, 6]   # hours ahead
N_CV_FOLDS        = 4                      # temporal walk-forward folds
TEST_FRACTION     = 0.20                   # fraction of data held out for final test

SEVERITY_NAMES = {0: "NONE", 1: "LOW", 2: "MODERATE", 3: "HIGH", 4: "CRITICAL"}

# Feature columns (all non-target, non-identifier columns)
EXCLUDE_COLS = {"station_id", "datetime"}


# ─── Device Detection ─────────────────────────────────────────────────────────

def get_device():
    """Detect best available device: MPS (Apple Silicon) > CUDA > CPU."""
    try:
        import torch
        if torch.backends.mps.is_available():
            return torch.device("mps")
        if torch.cuda.is_available():
            return torch.device("cuda")
        return torch.device("cpu")
    except ImportError:
        return None


# ─── Data Loading ─────────────────────────────────────────────────────────────

def _load_station_source_map() -> dict:
    stages = pd.read_csv(STAGES_FILE)
    stages["station_id"] = stages["station_id"].astype(str).str.strip()
    return dict(zip(stages["station_id"], stages["source"]))


def load_dataset(sample_fraction: float = SAMPLE_FRACTION):
    print(f"Loading forecast dataset from {DATASET_FILE}...")

    if not DATASET_FILE.exists() or not any(DATASET_FILE.glob("*.parquet")):
        raise FileNotFoundError(
            f"Dataset not found at {DATASET_FILE}. Run script 12 first."
        )

    # Read one file at a time and subsample — the full dataset (now 736
    # stations after the degenerate-quantile rebuild, vs. far fewer before)
    # won't fit in this machine's actual 8GB RAM. Went 0.10 -> 0.07 -> 0.05
    # after the training process was silently OOM-killed 5 runs in a row
    # (no traceback — SIGKILL from the kernel), consistently right around
    # T+5h/T+6h of final-model training even after gc.collect() cleanup and
    # n_jobs=2. 0.05 finally completed cleanly; bumped back up to 0.08 now
    # that per-horizon checkpointing (see checkpoint_path below) makes a
    # kill mid-run cheap to recover from instead of losing everything —
    # true 100%-in-RAM training isn't feasible on this hardware (that needs
    # XGBoost's external-memory API, a separate, riskier change deferred by
    # explicit choice). `df` + X_train_sc + X_test_sc all stay resident for
    # the whole training function, so shrinking the row count at the source
    # shrinks all of them at once. Walk-forward CV F1 was stable across
    # folds (±0.02-0.03) at every fraction tried so far, so this is not
    # expected to meaningfully change overall model quality — it's WEAK_
    # THRESHOLD_SOURCES below (exempted from subsampling entirely) that
    # actually needed more real rows, not the bulk of the data.
    source_map = _load_station_source_map()
    station_files = sorted(
        f for f in DATASET_FILE.glob("*.parquet") if not f.name.startswith(".")
    )
    chunks = []
    for f in station_files:
        try:
            chunk = pd.read_parquet(f)
            lookup_id = f.stem.lstrip("0") or f.stem
            source = source_map.get(lookup_id, "unknown")
            frac = 1.0 if source in WEAK_THRESHOLD_SOURCES else sample_fraction
            if frac < 1.0:
                chunk = chunk.sample(frac=frac, random_state=42)
            # Downcast to float32 now rather than at training time — the
            # concatenated 7.8M-row frame stays resident for the whole run,
            # and everything downstream gets cast to float32 anyway.
            float_cols = chunk.select_dtypes(include="float64").columns
            chunk[float_cols] = chunk[float_cols].astype("float32")
            chunks.append(chunk)
        except Exception as e:
            print(f"  ⚠  skipping {f.name}: {e}")
    print(f"  Loaded {len(chunks)} station files, concatenating — "
          f"peak RSS {_rss_mb()}MB")
    # Peak memory during load, not during training, is what killed the
    # 2026-09-27 run: swap was 3.2GB of 4GB used and the boot volume 98%
    # full, so the kernel had nowhere to grow. Three copies were avoidable.
    #
    #   copy=False       lets pandas reuse aligned blocks instead of
    #                    duplicating every column into the result
    #   chunks.clear()   drops the per-station references immediately, so the
    #                    inputs are freed before the sort rather than after
    #   ignore_index     sorts and renumbers in one pass; sort_values()
    #                    followed by reset_index(drop=True) materialised the
    #                    whole 7.6M x 102 frame twice
    df = pd.concat(chunks, ignore_index=True, copy=False)
    chunks.clear()
    del chunks
    gc.collect()
    print(f"  Concatenated — peak RSS {_rss_mb()}MB")
    df["datetime"] = pd.to_datetime(df["datetime"])
    df = df.sort_values("datetime", ignore_index=True)
    gc.collect()
    print(f"  Sorted — peak RSS {_rss_mb()}MB")

    # Identify feature columns
    target_cols  = [c for c in df.columns if c.startswith("target_")]
    feature_cols = [c for c in df.columns
                    if c not in EXCLUDE_COLS and c not in target_cols]

    print(f"  Samples:  {len(df):,}")
    print(f"  Features: {len(feature_cols)}")
    print(f"  Targets:  {len(target_cols)}")
    print(f"  Date range: {df['datetime'].min().date()} → {df['datetime'].max().date()}")
    print(f"  Frame in memory: {df.memory_usage(deep=True).sum() / 1e9:.2f}GB — peak RSS {_rss_mb()}MB")

    # Fill remaining NaNs with 0 (already handled by build step, but safety net)
    df[feature_cols] = df[feature_cols].fillna(0)

    return df, feature_cols, target_cols


# ─── Temporal Cross-Validation ────────────────────────────────────────────────

def temporal_train_test_splits(df: pd.DataFrame, n_folds: int = N_CV_FOLDS):
    """
    Walk-forward temporal CV splits.
    Each fold: train on past, test on next chunk.
    Returns list of (train_idx, test_idx) tuples of positional np.int32
    indices — `list(range(...))` here cost ~36 bytes per row (a boxed int
    plus its pointer), so the four folds' indices alone held ~0.5GB of the
    8GB before anything was trained.
    """
    n = len(df)
    fold_size = n // (n_folds + 1)

    splits = []
    for i in range(n_folds):
        train_end = fold_size * (i + 1)
        test_end  = min(train_end + fold_size, n)
        train_idx = np.arange(0, train_end, dtype=np.int32)
        test_idx  = np.arange(train_end, test_end, dtype=np.int32)
        splits.append((train_idx, test_idx))

    return splits


def _rss_mb() -> int:
    """
    Peak resident set size so far, in MB (ru_maxrss high-water mark).

    Printed at each memory high-water point because this script's failure
    mode is a silent SIGKILL — without a trajectory in the log, an OOM death
    leaves nothing at all to diagnose. macOS-specific unit handling: ru_maxrss
    is bytes on Darwin and kilobytes on Linux, and this only ever runs on the
    MacBook, so it's not worth branching on.
    """
    try:
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(rss / (1024 * 1024))
    except Exception:
        return -1


# ─── XGBoost Model ────────────────────────────────────────────────────────────

def train_xgboost(
    df: pd.DataFrame,
    feature_cols: list,
    test_fraction: float = TEST_FRACTION,
):
    """
    Train XGBoost multi-output forecast:
      - Regression: predict gage height at each horizon
      - Classification: predict severity class at each horizon
      - Quantile: 10th/90th percentile for confidence intervals

    Uses temporal train/test split (no future leakage).
    """
    try:
        import xgboost as xgb
    except ImportError:
        import subprocess, sys
        subprocess.run([sys.executable, "-m", "pip", "install", "xgboost", "-q",
                        "--break-system-packages"])
        import xgboost as xgb

    print("\n" + "─" * 60)
    print("XGBOOST FORECAST MODEL")
    print("─" * 60)

    # Temporal split
    split_idx = int(len(df) * (1 - test_fraction))
    train_df  = df.iloc[:split_idx]
    test_df   = df.iloc[split_idx:]

    # copy=False scales in place, so X_*_sc IS the array that was just built
    # from the frame rather than a second one. Keeping both the unscaled and
    # scaled train+test matrices alive cost ~2.5GB of the 8GB for the whole
    # function, and the unscaled ones are never read again — that duplication
    # is what SIGKILLed the first run on the recalibrated labels, in CV.
    # It also makes every scaler.transform() below in-place on its own
    # freshly-built temporary.
    scaler = StandardScaler(copy=False)

    X_train_sc = scaler.fit_transform(train_df[feature_cols].values.astype(np.float32))
    gc.collect()
    X_test_sc  = scaler.transform(test_df[feature_cols].values.astype(np.float32))
    gc.collect()
    print(f"  Train {X_train_sc.shape[0]:,} rows / test {X_test_sc.shape[0]:,} rows scaled — "
          f"peak RSS {_rss_mb()}MB")

    # Walk-forward CV — genuinely: cv_splits was computed here before but never
    # actually used anywhere in this function. Every "CV" metric printed was
    # really just the single held-out test_df evaluated below, computed twice
    # under two different labels. That's not a random-split leak (still
    # temporally ordered), but it's not walk-forward *cross-validation*
    # either — one train/test boundary tells you nothing about whether
    # performance holds up across different time windows, which is the
    # entire point of walk-forward CV. Fixed by actually training+evaluating
    # across all N_CV_FOLDS folds and reporting the fold-to-fold spread.
    assert_storage_present("start of walk-forward CV")
    print(f"\nWalk-forward CV ({N_CV_FOLDS} folds)...")
    cv_splits = temporal_train_test_splits(train_df, n_folds=N_CV_FOLDS)

    # CV results are checkpointed per horizon, not just the final models.
    # The existing checkpoint only starts after this loop, and this loop is
    # where every loss has actually happened: five SIGKILLs historically, and
    # on 2026-09-26 a five-hour run wiped out when the external drive
    # disconnected mid-CV with `.local_checkpoints/` still empty. A phase that
    # takes hours and saves nothing is the wrong shape regardless of what
    # kills it.
    LOCAL_CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    cv_checkpoint_path = LOCAL_CHECKPOINT_DIR / "forecast_cv.checkpoint.pkl"
    if cv_checkpoint_path.exists():
        try:
            cv_metrics.update(joblib.load(cv_checkpoint_path))
            print(f"  Resuming CV — horizons already done: "
                  f"{sorted(cv_metrics.keys())}")
        except Exception as e:
            print(f"  CV checkpoint unreadable ({e}); starting CV from scratch")

    horizon_models_reg   = {}   # {h: xgb_regressor}
    horizon_models_cls   = {}   # {h: xgb_classifier}
    horizon_models_q10   = {}   # {h: xgb_quantile_10th}
    horizon_models_q90   = {}   # {h: xgb_quantile_90th}
    cv_metrics           = {}   # {h: {mae_mean, mae_std, rmse_mean, rmse_std, f1_mean, f1_std, per_fold: [...]}}

    base_params_reg = {
        "n_estimators":      600,
        "max_depth":         7,
        "learning_rate":     0.06,
        "subsample":         0.8,
        "colsample_bytree":  0.75,
        "min_child_weight":  5,
        "gamma":             0.1,
        "reg_lambda":        1.5,
        "random_state":      42,
        "tree_method":       "hist",
        # Capped rather than -1 (all cores): this machine has 8GB RAM (not
        # 16GB) and has now OOM-killed this script silently (no traceback,
        # SIGKILL from the kernel under memory pressure) three times.
        # Fewer parallel histogram-building threads = lower peak RAM.
        "n_jobs":            2,
    }

    base_params_cls = {**base_params_reg, "n_estimators": 500}

    # ── Genuine walk-forward CV: train+evaluate across all N_CV_FOLDS folds,
    # not just the one held-out split evaluated below. Uses a lighter
    # n_estimators than the final model (this multiplies training cost by
    # N_CV_FOLDS, and the point here is checking fold-to-fold *stability*,
    # not squeezing out the last bit of per-fold accuracy).
    cv_params_reg = {**base_params_reg, "n_estimators": 200}
    cv_params_cls = {**base_params_cls, "n_estimators": 200}

    for h in FORECAST_HORIZONS:
        height_col   = f"target_height_{h}h"
        severity_col = f"target_severity_{h}h"
        if height_col not in df.columns:
            continue
        if h in cv_metrics:
            print(f"\n  Horizon T+{h}h — CV already checkpointed, skipping")
            continue

        # Fold rows are taken straight out of the already-scaled training
        # matrix. Materializing fold_train = train_df.iloc[tr_idx] instead
        # copied all 102 columns of up to 4.6M rows (~1.9GB), then copied the
        # features out of it twice more (.loc -> .values -> astype) — several
        # GB per fold on an 8GB machine, and the reason this loop, not the
        # final training, is where the recalibrated run was SIGKILLed twice.
        # X_train_sc rows correspond 1:1 and in order to train_df rows, so
        # positional fold indices address it directly.
        heights_col_vals = train_df[height_col].to_numpy(dtype=np.float32)
        sev_col_vals     = train_df[severity_col].to_numpy(dtype=np.float32)

        fold_maes, fold_rmses, fold_f1s = [], [], []
        for fold_i, (tr_idx, te_idx) in enumerate(cv_splits):
            mask_tr = np.isfinite(heights_col_vals[tr_idx]) & np.isfinite(sev_col_vals[tr_idx])
            mask_te = np.isfinite(heights_col_vals[te_idx]) & np.isfinite(sev_col_vals[te_idx])
            if mask_tr.sum() < 100 or mask_te.sum() < 20:
                continue  # fold too small to be meaningful (e.g. sparse early history)

            rows_tr, rows_te = tr_idx[mask_tr], te_idx[mask_te]
            Xtr_fold = X_train_sc[rows_tr]
            Xte_fold = X_train_sc[rows_te]
            ytr_h_fold = heights_col_vals[rows_tr]
            yte_h_fold = heights_col_vals[rows_te]
            ytr_s_fold = sev_col_vals[rows_tr].astype(np.int32)
            yte_s_fold = sev_col_vals[rows_te].astype(np.int32)

            fold_reg = xgb.XGBRegressor(**cv_params_reg)
            fold_reg.fit(Xtr_fold, ytr_h_fold, verbose=False)
            fold_pred_h = fold_reg.predict(Xte_fold)

            fold_cls = xgb.XGBClassifier(**cv_params_cls, objective="multi:softmax",
                                          num_class=5, eval_metric="mlogloss")
            fold_cls.fit(Xtr_fold, ytr_s_fold,
                         sample_weight=inverse_frequency_weights(ytr_s_fold),
                         verbose=False)
            fold_pred_s = fold_cls.predict(Xte_fold)

            fold_maes.append(float(mean_absolute_error(yte_h_fold, fold_pred_h)))
            fold_rmses.append(float(np.sqrt(mean_squared_error(yte_h_fold, fold_pred_h))))
            fold_f1s.append(float(f1_score(yte_s_fold, fold_pred_s, average="macro", zero_division=0)))
            print(f"    fold {fold_i + 1}/{len(cv_splits)}: {len(rows_tr):,} train rows, "
                  f"peak RSS {_rss_mb()}MB")
            del (fold_reg, fold_cls, Xtr_fold, Xte_fold, ytr_h_fold, yte_h_fold,
                 ytr_s_fold, yte_s_fold, fold_pred_h, fold_pred_s)
            gc.collect()

        print(f"\n  Horizon T+{h}h — walk-forward CV across {len(fold_maes)} folds:")
        if fold_maes:
            print(f"    MAE:  {np.mean(fold_maes):.3f}ft (±{np.std(fold_maes):.3f})  "
                  f"per-fold: {[round(x,3) for x in fold_maes]}")
            print(f"    RMSE: {np.mean(fold_rmses):.3f}ft (±{np.std(fold_rmses):.3f})")
            print(f"    F1:   {np.mean(fold_f1s):.3f} (±{np.std(fold_f1s):.3f})  "
                  f"per-fold: {[round(x,3) for x in fold_f1s]}")
        cv_metrics[h] = {
            "mae_mean": round(float(np.mean(fold_maes)), 4) if fold_maes else None,
            "mae_std":  round(float(np.std(fold_maes)), 4) if fold_maes else None,
            "rmse_mean": round(float(np.mean(fold_rmses)), 4) if fold_rmses else None,
            "rmse_std":  round(float(np.std(fold_rmses)), 4) if fold_rmses else None,
            "f1_mean":  round(float(np.mean(fold_f1s)), 4) if fold_f1s else None,
            "f1_std":   round(float(np.std(fold_f1s)), 4) if fold_f1s else None,
            "n_folds":  len(fold_maes),
        }
        atomic_dump(cv_metrics, cv_checkpoint_path)
        assert_storage_present(f"end of CV horizon T+{h}h")

    # ── Final production model: trained on ALL of train_df, evaluated on
    # the single held-out test_df — this is the model that actually gets
    # saved and deployed. The CV above tells you how stable that choice of
    # hyperparameters is across time; this is the model itself.
    #
    # Checkpointed per-horizon: this machine has silently SIGKILLed this
    # script 5 times now, always around T+5h/T+6h of this exact loop, after
    # burning through the entire CV phase first. Losing all of that on every
    # retry is the actual problem now, not just peak memory — so each
    # horizon's 4 models are dumped to disk as soon as they're trained, and
    # a resumed run skips any horizon already present in the checkpoint.
    # Local disk, deliberately NOT under MODELS_DIR (a symlink to the
    # external "NO NAME" drive, which has disconnected mid-run repeatedly
    # in this project) — a checkpoint that depends on the same flaky drive
    # it's meant to protect against defeats the purpose. Only the final
    # bundle save at the end of this function needs the drive.
    LOCAL_CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    checkpoint_path = LOCAL_CHECKPOINT_DIR / "forecast_model_xgb.checkpoint.pkl"
    if checkpoint_path.exists():
        ckpt = joblib.load(checkpoint_path)
        horizon_models_reg.update(ckpt.get("horizon_models_reg", {}))
        horizon_models_cls.update(ckpt.get("horizon_models_cls", {}))
        horizon_models_q10.update(ckpt.get("horizon_models_q10", {}))
        horizon_models_q90.update(ckpt.get("horizon_models_q90", {}))
        print(f"\n  Resuming final training — {len(horizon_models_reg)} horizon(s) "
              f"already checkpointed: {sorted(horizon_models_reg.keys())}")

    print(f"\nTraining final production models on full training set...")
    for h in FORECAST_HORIZONS:
        height_col   = f"target_height_{h}h"
        severity_col = f"target_severity_{h}h"

        if height_col not in df.columns:
            continue

        if h in horizon_models_reg and h in horizon_models_cls \
                and h in horizon_models_q10 and h in horizon_models_q90:
            print(f"\n  Horizon T+{h}h: already checkpointed, skipping")
            continue

        print(f"\n  Horizon T+{h}h:")

        # Get valid samples (both targets present)
        mask_train = train_df[height_col].notna() & train_df[severity_col].notna()
        mask_test  = test_df[height_col].notna() & test_df[severity_col].notna()

        Xtr = X_train_sc[mask_train.values]
        ytr_h  = train_df.loc[mask_train, height_col].values.astype(np.float32)
        ytr_s  = train_df.loc[mask_train, severity_col].values.astype(np.int32)

        Xte = X_test_sc[mask_test.values]
        yte_h  = test_df.loc[mask_test, height_col].values.astype(np.float32)
        yte_s  = test_df.loc[mask_test, severity_col].values.astype(np.int32)

        # ── Regression model ────────────────────────────────────
        # No early_stopping_rounds is set, so an eval_set here doesn't
        # change the trained model at all — it just makes XGBoost track
        # eval metrics every round for a result nothing downstream reads
        # (pred_h below is a fresh manual .predict() call regardless).
        # Dropped as pure memory/compute overhead on an 8GB machine.
        reg = xgb.XGBRegressor(**base_params_reg)
        reg.fit(Xtr, ytr_h, verbose=False)
        pred_h = reg.predict(Xte)
        mae    = float(mean_absolute_error(yte_h, pred_h))
        rmse   = float(np.sqrt(mean_squared_error(yte_h, pred_h)))
        print(f"    Regression  MAE={mae:.3f}ft  RMSE={rmse:.3f}ft")
        horizon_models_reg[h] = reg

        # ── Classification model ─────────────────────────────────
        cls = xgb.XGBClassifier(
            **base_params_cls,
            objective="multi:softmax",
            num_class=5,
            eval_metric="mlogloss",
        )
        cls.fit(Xtr, ytr_s, sample_weight=inverse_frequency_weights(ytr_s),
                verbose=False)
        pred_s = cls.predict(Xte)
        f1     = float(f1_score(yte_s, pred_s, average="macro", zero_division=0))
        print(f"    Classifier  F1-macro={f1:.3f}")
        horizon_models_cls[h] = cls

        # ── Quantile models for confidence interval ──────────────
        for q, qname in [(0.1, "q10"), (0.9, "q90")]:
            qm = xgb.XGBRegressor(
                **{**base_params_reg, "n_estimators": 400},
                objective="reg:quantileerror",
                quantile_alpha=q,
            )
            qm.fit(Xtr, ytr_h, verbose=False)
            if qname == "q10":
                horizon_models_q10[h] = qm
            else:
                horizon_models_q90[h] = qm

        # The CV loop above already does this per-fold (added after this
        # exact OOM pattern first showed up there) — this loop trains on
        # the FULL training set with the full n_estimators, so it's heavier
        # per-iteration, yet had no equivalent cleanup. That asymmetry is
        # what let memory climb across horizons until the kernel silently
        # SIGKILLed the process (no Python traceback, since SIGKILL can't
        # be caught) partway through T+5h/T+6h on the last two runs.
        del Xtr, Xte, ytr_h, ytr_s, yte_h, yte_s
        gc.collect()

        try:
            atomic_dump({
                "horizon_models_reg": horizon_models_reg,
                "horizon_models_cls": horizon_models_cls,
                "horizon_models_q10": horizon_models_q10,
                "horizon_models_q90": horizon_models_q90,
            }, checkpoint_path)
            print(f"    ✓ checkpointed T+{h}h to {checkpoint_path}")
        except OSError as e:
            # A failed checkpoint write should never take down the whole
            # run — worst case we just lose this one horizon's safety net.
            print(f"    ⚠  checkpoint write failed for T+{h}h ({e}) — continuing anyway")

    # ── Final evaluation on held-out test set ─────────────────────
    print("\n  Final test set evaluation:")
    all_maes  = []
    all_rmses = []
    all_f1s   = []

    eval_results = {}
    for h in FORECAST_HORIZONS:
        if h not in horizon_models_reg:
            continue
        height_col   = f"target_height_{h}h"
        severity_col = f"target_severity_{h}h"
        mask = test_df[height_col].notna() & test_df[severity_col].notna()

        Xte = X_test_sc[mask.values]
        yte_h = test_df.loc[mask, height_col].values
        yte_s = test_df.loc[mask, severity_col].values.astype(int)

        pred_h = horizon_models_reg[h].predict(Xte)
        pred_s = horizon_models_cls[h].predict(Xte)

        mae  = float(mean_absolute_error(yte_h, pred_h))
        rmse = float(np.sqrt(mean_squared_error(yte_h, pred_h)))
        f1   = float(f1_score(yte_s, pred_s, average="macro", zero_division=0))
        all_maes.append(mae)
        all_rmses.append(rmse)
        all_f1s.append(f1)
        print(f"    T+{h}h: MAE={mae:.3f}ft  RMSE={rmse:.3f}ft  F1={f1:.3f}")
        eval_results[h] = {"mae": mae, "rmse": rmse, "f1": f1}

    print(f"\n  Mean across horizons:")
    print(f"    MAE:  {np.mean(all_maes):.3f}ft")
    print(f"    RMSE: {np.mean(all_rmses):.3f}ft")
    print(f"    F1:   {np.mean(all_f1s):.3f}")

    # ── Detailed classification report for T+1h ──────────────────
    h_report = 1
    if h_report in horizon_models_cls:
        height_col   = f"target_height_{h_report}h"
        severity_col = f"target_severity_{h_report}h"
        mask = test_df[height_col].notna()
        pred_s = horizon_models_cls[h_report].predict(X_test_sc[mask.values])
        true_s = test_df.loc[mask, severity_col].values.astype(int)
        print(f"\n  Classification report (T+1h):")
        target_names = [SEVERITY_NAMES.get(i, str(i)) for i in sorted(set(true_s) | set(pred_s))]
        print(classification_report(
            true_s, pred_s,
            target_names=[SEVERITY_NAMES.get(i, str(i)) for i in range(5)],
            zero_division=0,
        ))

    # ── Save bundle ───────────────────────────────────────────────
    # Undo the in-place scaling used during training before this scaler goes
    # into the bundle: script 14 and script 20 both call transform() on arrays
    # they keep using afterwards, and an in-place scaler would overwrite them
    # with z-scores. Training is the only place the copy is worth saving.
    scaler.copy = True

    bundle = {
        "model_type":          "XGBoost_MultiHorizon",
        "feature_cols":        feature_cols,
        "scaler":              scaler,
        "horizon_models_reg":  horizon_models_reg,
        "horizon_models_cls":  horizon_models_cls,
        "horizon_models_q10":  horizon_models_q10,
        "horizon_models_q90":  horizon_models_q90,
        "eval_results":        eval_results,
        "cv_metrics":          cv_metrics,  # genuine walk-forward CV — see comment above the CV loop
        "forecast_horizons":   FORECAST_HORIZONS,
        "severity_names":      SEVERITY_NAMES,
        "n_train":             int(len(train_df)),
        "n_test":              int(len(test_df)),
        # The classifier's probabilities are inflated on the rare classes by
        # the weighting, and undoing that needs the class counts it was fit
        # on. v7 didn't store them and scripts/46 had to reconstruct them
        # from the sampling seed; store them. scripts/46 then fits the
        # correction the API applies (class_prior_correction) — re-run it.
        "class_weighting":     "inverse_frequency",
        "training_class_counts": {
            h: np.bincount(train_df[f"target_severity_{h}h"].dropna().astype(int),
                           minlength=5)[:5].tolist()
            for h in FORECAST_HORIZONS
        },
    }

    out_path = MODELS_DIR / "forecast_model_xgb.pkl"
    atomic_dump(bundle, out_path)
    print(f"\n  ✓ Saved XGBoost bundle to {out_path}")

    if checkpoint_path.exists():
        checkpoint_path.unlink()

    return bundle, eval_results


# ─── LSTM Model ───────────────────────────────────────────────────────────────

def build_lstm_model(n_features: int, n_horizons: int = 6, n_severity_classes: int = 5):
    """
    LSTM encoder + multi-task decoder.

    Architecture:
      Input:      (batch, seq_len=48, n_features) — not all features are time-varying;
                  we use the lagged heights + rates as the sequence, and concat static
                  features at the decoder stage.

      Encoder:    2-layer bidirectional LSTM (64 hidden units each direction)
                  Dropout 0.25 between layers

      Decoder:
        Regression head: Linear(128 → n_horizons)       — height prediction
        Severity head:   Linear(128 → n_horizons × 5)   — per-horizon 5-class softmax
    """
    import torch
    import torch.nn as nn

    class FloodLSTM(nn.Module):
        def __init__(self, n_features, n_horizons=6, n_classes=5,
                     hidden_size=64, n_layers=2, dropout=0.25):
            super().__init__()
            self.hidden_size = hidden_size
            self.n_layers    = n_layers
            self.n_horizons  = n_horizons
            self.n_classes   = n_classes

            self.lstm = nn.LSTM(
                input_size   = n_features,
                hidden_size  = hidden_size,
                num_layers   = n_layers,
                batch_first  = True,
                dropout      = dropout if n_layers > 1 else 0,
                bidirectional = True,
            )
            self.norm = nn.LayerNorm(hidden_size * 2)
            self.drop = nn.Dropout(dropout)

            # Regression head: predict height at each horizon
            self.reg_head = nn.Sequential(
                nn.Linear(hidden_size * 2, 128),
                nn.ReLU(),
                nn.Dropout(dropout),
                nn.Linear(128, n_horizons),
            )

            # Classification head: predict severity class at each horizon
            self.cls_head = nn.Sequential(
                nn.Linear(hidden_size * 2, 128),
                nn.ReLU(),
                nn.Dropout(dropout),
                nn.Linear(128, n_horizons * n_classes),
            )

        def forward(self, x):
            # x: (batch, seq_len, features)
            lstm_out, _ = self.lstm(x)
            # Use last time step output from both directions
            context = lstm_out[:, -1, :]   # (batch, hidden*2)
            context = self.norm(context)
            context = self.drop(context)

            height_pred  = self.reg_head(context)           # (batch, n_horizons)
            severity_raw = self.cls_head(context)           # (batch, n_horizons * n_classes)
            severity_logits = severity_raw.view(
                -1, self.n_horizons, self.n_classes
            )                                               # (batch, n_horizons, n_classes)

            return height_pred, severity_logits

    return FloodLSTM(n_features, n_horizons, n_severity_classes)


def prepare_sequences(df: pd.DataFrame, feature_cols: list, lookback: int = 48):
    """
    Prepare sequence data for LSTM.
    Uses the `height_lag_*h` columns as the time series dimension
    and other features as static context (broadcast across timesteps).
    """
    # Time-varying features: lagged heights and rates
    seq_cols = [c for c in feature_cols if c.startswith("height_lag_") or
                c in ["current_height", "rate_1h", "rate_3h", "rate_6h",
                       "hour_sin", "hour_cos"]]

    # Static features: everything else (station metadata, temporal scalars)
    static_cols = [c for c in feature_cols if c not in seq_cols]

    # For LSTM input we create a (batch, seq_len, features) tensor.
    # Simplification: broadcast static features across all time steps.
    # This gives the LSTM context for why this station matters.
    n_seq_feats    = len(seq_cols)
    n_static_feats = len(static_cols)
    total_feats    = n_seq_feats + n_static_feats  # Concat at each step

    X_seq    = df[seq_cols].fillna(0).values.astype(np.float32)
    X_static = df[static_cols].fillna(0).values.astype(np.float32)

    # Broadcast static: shape (N, 1, n_static) → will be repeated along seq_len
    # We use seq_len = len(seq_cols) (treating each feature as one time step)
    # This is the "tabular → sequence" trick for LSTM on tabular data

    return X_seq, X_static, seq_cols, static_cols


def train_lstm(
    df_ref: dict,
    feature_cols: list,
    xgb_eval_results: dict,
    device_str: str = "cpu",
):
    """
    Train LSTM model. Only runs when MPS or CUDA is available (too slow on CPU).

    Takes `df_ref = {"df": df}` rather than `df` directly: popping it here
    means this function becomes the sole holder of the reference, so the
    later `del df` actually frees the ~7.97M-row frame instead of merely
    dropping one of two live references (see call site for why that matters).
    """
    import torch
    import torch.nn as nn
    from torch.utils.data import TensorDataset, DataLoader

    df = df_ref.pop("df")
    device = torch.device(device_str)
    print(f"\n{'─' * 60}")
    print(f"LSTM FORECAST MODEL (device: {device})")
    print(f"{'─' * 60}")

    # Temporal split
    split_idx = int(len(df) * (1 - TEST_FRACTION))
    n_test    = len(df) - split_idx

    # Target columns — slice only these 12 columns directly, rather than
    # materializing full train_df/test_df copies of the whole (7.97M x 102)
    # frame. That duplication (on top of `df` itself staying resident) is
    # what drove memory to ~18-20GB and hung the process on a 16GB machine.
    height_cols   = [f"target_height_{h}h"   for h in FORECAST_HORIZONS]
    severity_cols = [f"target_severity_{h}h" for h in FORECAST_HORIZONS]
    heights_arr = df[height_cols].fillna(0).values.astype(np.float32)
    sevs_arr    = df[severity_cols].fillna(0).values.astype(np.int64)
    ytr_h, yte_h = heights_arr[:split_idx], heights_arr[split_idx:]
    ytr_s, yte_s = sevs_arr[:split_idx],    sevs_arr[split_idx:]
    del heights_arr, sevs_arr

    # Prepare features (using seq_cols as the "sequence")
    X_seq, X_static, seq_cols, static_cols = prepare_sequences(df, feature_cols)
    n_features_total = len(seq_cols) + len(static_cols)

    # `df` isn't needed past this point — drop the reference so the ~7.97M-row
    # frame the caller loaded can actually be reclaimed instead of sitting in
    # memory alongside everything built below.
    del df
    gc.collect()

    # Combine seq + static as a single feature vector per sample
    X_all = np.hstack([X_seq, X_static])
    del X_seq, X_static
    gc.collect()

    scaler = StandardScaler()
    X_all_sc = scaler.fit_transform(X_all)
    del X_all
    gc.collect()

    Xtr = X_all_sc[:split_idx]
    Xte = X_all_sc[split_idx:]

    # Build CPU-resident tensors — NOT moved to the GPU/MPS device yet. Moving
    # the full 6.4M/1.6M-row split onto MPS in one shot is what deadlocked the
    # previous run; each mini-batch gets moved to `device` inside the loop
    # instead, matching normal PyTorch DataLoader practice.
    Xtr_t  = torch.FloatTensor(Xtr).unsqueeze(1)   # (N, 1, features)
    Xte_t  = torch.FloatTensor(Xte).unsqueeze(1)
    ytr_ht = torch.FloatTensor(ytr_h)
    yte_ht = torch.FloatTensor(yte_h)
    ytr_st = torch.LongTensor(ytr_s)
    yte_st = torch.LongTensor(yte_s)
    del Xtr, Xte, X_all_sc
    gc.collect()

    # Build dataset and loaders (batches only move to `device` when used)
    # Batch sizes trimmed (was 512/1024) for headroom on this 8GB machine,
    # which has OOM-crashed twice training alongside other running apps.
    train_dataset = TensorDataset(Xtr_t, ytr_ht, ytr_st)
    train_loader  = DataLoader(train_dataset, batch_size=256, shuffle=False)
    test_dataset  = TensorDataset(Xte_t, yte_ht, yte_st)
    test_loader   = DataLoader(test_dataset, batch_size=512, shuffle=False)

    # Build model
    model = build_lstm_model(n_features=n_features_total).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=3e-4, weight_decay=1e-5)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=30)

    reg_criterion = nn.MSELoss()
    cls_criterion = nn.CrossEntropyLoss()
    alpha_reg = 1.0   # Weight for regression loss
    alpha_cls = 0.5   # Weight for classification loss

    print(f"  Parameters: {sum(p.numel() for p in model.parameters()):,}")
    print(f"  Training on {len(train_dataset):,} samples, testing on {n_test:,}")

    best_val_loss = float("inf")
    best_state    = None

    def run_eval(loader):
        """Batched forward pass over `loader` — never materializes the full
        test set as activations at once, and only ever holds one batch on
        the GPU/MPS device at a time."""
        all_h_pred, all_s_pred = [], []
        val_reg_sum, val_cls_sum, n_batches = 0.0, 0.0, 0
        with torch.no_grad():
            for Xb, yh, ys in loader:
                Xb, yh, ys = Xb.to(device), yh.to(device), ys.to(device)
                h_pred, s_logits = model(Xb)
                val_reg_sum += reg_criterion(h_pred, yh).item()
                bs, nh, nc = s_logits.shape
                val_cls_sum += cls_criterion(
                    s_logits.view(bs * nh, nc), ys.view(bs * nh)
                ).item()
                n_batches += 1
                all_h_pred.append(h_pred.cpu().numpy())
                all_s_pred.append(s_logits.argmax(dim=-1).cpu().numpy())
        h_pred_np = np.concatenate(all_h_pred, axis=0)
        s_pred_np = np.concatenate(all_s_pred, axis=0)
        return (val_reg_sum / n_batches), (val_cls_sum / n_batches), h_pred_np, s_pred_np

    EPOCHS = 40
    for epoch in range(1, EPOCHS + 1):
        model.train()
        total_loss = 0.0

        for Xb, yh, ys in train_loader:
            Xb, yh, ys = Xb.to(device), yh.to(device), ys.to(device)
            optimizer.zero_grad()
            h_pred, s_logits = model(Xb)

            loss_reg = reg_criterion(h_pred, yh)
            # s_logits: (batch, n_horizons, n_classes) → need (batch*n_horizons, n_classes)
            bs, nh, nc = s_logits.shape
            loss_cls = cls_criterion(
                s_logits.view(bs * nh, nc),
                ys.view(bs * nh),
            )
            loss = alpha_reg * loss_reg + alpha_cls * loss_cls
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            total_loss += loss.item()

        scheduler.step()

        # Validation
        if epoch % 5 == 0 or epoch == EPOCHS:
            model.eval()
            val_reg, val_cls, h_pred_np, _ = run_eval(test_loader)
            val_loss = alpha_reg * val_reg + alpha_cls * val_cls
            mae = mean_absolute_error(yte_h.flatten(), h_pred_np.flatten())

            print(f"  Epoch {epoch:3d}/{EPOCHS}  "
                  f"train={total_loss/len(train_loader):.4f}  "
                  f"val={val_loss:.4f}  height_MAE={mae:.3f}ft")

            if val_loss < best_val_loss:
                best_val_loss = val_loss
                best_state    = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    # Final evaluation
    model.load_state_dict(best_state)
    model.eval()
    _, _, h_pred_np, s_pred_np = run_eval(test_loader)

    print("\n  Final test performance:")
    for i, h in enumerate(FORECAST_HORIZONS):
        mae  = float(mean_absolute_error(yte_h[:, i], h_pred_np[:, i]))
        rmse = float(np.sqrt(mean_squared_error(yte_h[:, i], h_pred_np[:, i])))
        f1   = float(f1_score(yte_s[:, i], s_pred_np[:, i],
                               average="macro", zero_division=0))
        print(f"    T+{h}h: MAE={mae:.3f}ft  RMSE={rmse:.3f}ft  F1={f1:.3f}")

    # Save
    save_path = MODELS_DIR / "forecast_model_lstm.pt"
    torch.save({
        "model_state":     best_state,
        "scaler_mean":     scaler.mean_.tolist(),
        "scaler_scale":    scaler.scale_.tolist(),
        "feature_cols":    feature_cols,
        "seq_cols":        seq_cols,
        "static_cols":     static_cols,
        "n_features":      n_features_total,
        "forecast_horizons": FORECAST_HORIZONS,
        "severity_names":  SEVERITY_NAMES,
    }, save_path)
    print(f"\n  ✓ Saved LSTM to {save_path}")

    return model


# ─── Plots ────────────────────────────────────────────────────────────────────

def plot_horizon_performance(eval_results: dict, model_name: str):
    """Bar chart: MAE and F1 per forecast horizon."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    horizons = sorted(eval_results.keys())
    maes = [eval_results[h]["mae"] for h in horizons]
    f1s  = [eval_results[h]["f1"]  for h in horizons]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4))

    colors = ["#2196F3"] * len(horizons)
    ax1.bar([f"T+{h}h" for h in horizons], maes, color=colors, edgecolor="white", linewidth=0.5)
    ax1.set_title(f"{model_name} — Height MAE by Forecast Horizon", fontsize=12)
    ax1.set_ylabel("Mean Absolute Error (feet)", fontsize=11)
    ax1.set_xlabel("Forecast Horizon", fontsize=11)
    ax1.grid(axis="y", alpha=0.4)

    colors2 = ["#4CAF50"] * len(horizons)
    ax2.bar([f"T+{h}h" for h in horizons], f1s, color=colors2, edgecolor="white", linewidth=0.5)
    ax2.set_title(f"{model_name} — Severity F1-macro by Horizon", fontsize=12)
    ax2.set_ylabel("F1-macro Score", fontsize=11)
    ax2.set_xlabel("Forecast Horizon", fontsize=11)
    ax2.set_ylim(0, 1)
    ax2.grid(axis="y", alpha=0.4)

    plt.suptitle("Flood Forecast Model Performance (6-Hour Window)", fontsize=13, y=1.02)
    plt.tight_layout()
    out = EDA_DIR / "forecast_horizon_performance.png"
    plt.savefig(out, dpi=130, bbox_inches="tight")
    plt.close()
    print(f"  ✓ {out}")


def plot_confusion_matrix(eval_results: dict, df: pd.DataFrame,
                           feature_cols: list, bundle: dict):
    """Confusion matrix for T+1h severity classification."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    try:
        split_idx = int(len(df) * (1 - TEST_FRACTION))
        test_df   = df.iloc[split_idx:]

        scaler  = bundle["scaler"]
        cls_1h  = bundle["horizon_models_cls"][1]
        X_test  = scaler.transform(test_df[feature_cols].fillna(0).values.astype(np.float32))
        y_true  = test_df["target_severity_1h"].dropna().values.astype(int)
        X_test  = X_test[test_df["target_severity_1h"].notna().values]
        y_pred  = cls_1h.predict(X_test)

        cm = confusion_matrix(y_true, y_pred, labels=[0, 1, 2, 3, 4])
        # Normalize by row (true class)
        cm_norm = cm.astype(float) / (cm.sum(axis=1, keepdims=True) + 1e-10)

        names = ["NONE", "LOW", "MOD", "HIGH", "CRIT"]
        fig, ax = plt.subplots(figsize=(7, 6))
        im = ax.imshow(cm_norm, cmap="Blues", vmin=0, vmax=1)
        plt.colorbar(im, ax=ax, label="Fraction of true class")
        ax.set_xticks(range(5))
        ax.set_yticks(range(5))
        ax.set_xticklabels(names)
        ax.set_yticklabels(names)
        ax.set_xlabel("Predicted Severity", fontsize=11)
        ax.set_ylabel("True Severity", fontsize=11)
        ax.set_title("Confusion Matrix — Severity Classification (T+1h)", fontsize=12)

        for i in range(5):
            for j in range(5):
                ax.text(j, i, f"{cm_norm[i,j]:.2f}", ha="center", va="center",
                        color="white" if cm_norm[i,j] > 0.5 else "black", fontsize=9)

        plt.tight_layout()
        out = EDA_DIR / "forecast_confusion_matrix.png"
        plt.savefig(out, dpi=130, bbox_inches="tight")
        plt.close()
        print(f"  ✓ {out}")

    except Exception as e:
        print(f"  ⚠  Confusion matrix failed: {e}")


def plot_forecast_example(df: pd.DataFrame, bundle: dict, feature_cols: list):
    """
    Pick a high-severity event from the test set, show the forecast vs actual.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    try:
        split_idx  = int(len(df) * (1 - TEST_FRACTION))
        test_df    = df.iloc[split_idx:].reset_index(drop=True)
        scaler     = bundle["scaler"]

        # Find a high-severity event (CRITICAL or HIGH at T+1h)
        high_mask = test_df.get("target_severity_1h", pd.Series(dtype=float)) >= 3
        if high_mask.sum() == 0:
            high_mask = test_df.get("target_severity_1h", pd.Series(dtype=float)) >= 2

        if high_mask.sum() == 0:
            return

        idx = test_df[high_mask].index[len(test_df[high_mask]) // 2]
        row = test_df.loc[idx]

        X  = scaler.transform([row[feature_cols].fillna(0).values.astype(np.float32)])
        actual   = [row.get(f"target_height_{h}h", np.nan) for h in FORECAST_HORIZONS]
        pred_reg = [bundle["horizon_models_reg"][h].predict(X)[0] for h in FORECAST_HORIZONS
                    if h in bundle["horizon_models_reg"]]
        pred_q10 = [bundle["horizon_models_q10"][h].predict(X)[0] for h in FORECAST_HORIZONS
                    if h in bundle["horizon_models_q10"]]
        pred_q90 = [bundle["horizon_models_q90"][h].predict(X)[0] for h in FORECAST_HORIZONS
                    if h in bundle["horizon_models_q90"]]

        horizons_h = list(FORECAST_HORIZONS[:len(pred_reg)])

        fig, ax = plt.subplots(figsize=(9, 4))
        ax.plot(horizons_h, actual[:len(horizons_h)], "o-", color="#E53935",
                lw=2, ms=6, label="Actual")
        ax.plot(horizons_h, pred_reg, "s--", color="#1565C0",
                lw=2, ms=6, label="Predicted")

        if pred_q10 and pred_q90:
            ax.fill_between(horizons_h, pred_q10, pred_q90,
                            alpha=0.2, color="#1565C0", label="80% confidence interval")

        # Add stage lines
        action   = row.get("action_stage", np.nan)
        minor    = row.get("minor_stage",  np.nan)
        moderate = row.get("moderate_stage", np.nan)
        major    = row.get("major_stage",  np.nan)

        stage_colors = {"Action": (action, "#FFA726"),
                        "Minor":  (minor,  "#EF6C00"),
                        "Moderate": (moderate, "#D32F2F"),
                        "Major":  (major,   "#880E4F")}

        all_heights = [v for v in actual[:len(horizons_h)] + pred_reg if not np.isnan(v)]
        y_min, y_max = min(all_heights), max(all_heights)

        for sname, (sval, scolor) in stage_colors.items():
            if not np.isnan(sval) and y_min <= sval <= y_max * 1.3:
                ax.axhline(sval, color=scolor, linestyle=":", lw=1.2, alpha=0.8)
                ax.text(0.5, sval + 0.05, sname, color=scolor, fontsize=8, alpha=0.9)

        ax.set_xlabel("Forecast Horizon (hours ahead)", fontsize=11)
        ax.set_ylabel("Gage Height (feet)", fontsize=11)
        ax.set_title(f"6-Hour Forecast Example — High Severity Event\n"
                     f"Station: {row.get('station_id', '?')} | "
                     f"{row.get('datetime', '').strftime('%Y-%m-%d %H:%M') if hasattr(row.get('datetime', ''), 'strftime') else ''}",
                     fontsize=11)
        ax.legend(fontsize=9)
        ax.grid(alpha=0.3)

        plt.tight_layout()
        out = EDA_DIR / "forecast_example_event.png"
        plt.savefig(out, dpi=130, bbox_inches="tight")
        plt.close()
        print(f"  ✓ {out}")

    except Exception as e:
        print(f"  ⚠  Forecast example plot failed: {e}")


# ─── Main ─────────────────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-lstm",  action="store_true",
                        help="Skip LSTM training (XGBoost only)")
    parser.add_argument("--force-lstm", action="store_true",
                        help="Force LSTM training even on CPU (slow)")
    return parser.parse_args()


def assert_storage_present(where: str) -> None:
    """
    Fail loudly the moment the data drive goes away.

    `data/` and `models/` are symlinks to an external disk that has now
    disconnected mid-run twice. When it does, this script does not crash — it
    blocks on dead I/O and sits there at 0% CPU and 200KB RSS looking like a
    long training step. The 2026-09-26 run held that state for hours before
    anyone noticed. A fast, named failure is worth far more than a process
    that appears busy.
    """
    for path, label in ((DATASET_FILE, "dataset"), (MODELS_DIR, "models")):
        if not Path(path).exists():
            raise RuntimeError(
                f"{label}/ is unreachable at {where} — the external drive has "
                f"disconnected. Remount it (diskutil list external; diskutil "
                f"mount diskNsM) and re-run: per-horizon and per-CV-fold "
                f"checkpoints in {LOCAL_CHECKPOINT_DIR}/ let this resume "
                f"rather than restart."
            )


Z90 = 1.2815515655446004          # standard normal 90th percentile


def class_probability(pred, q10, q90, stages, cls) -> np.ndarray:
    """
    Probability the river lands in flood class `cls` (0..4), from the height
    forecast and its calibrated 80% interval (v8: coverage 0.80-0.815).

    Treats the forecast as normal with mean `pred` and sigma from the q10-q90
    spread, and integrates it over the class's stage band — [minor, moderate)
    for MODERATE, >= major for CRITICAL, and so on. A stage NWS never defined
    is unreachable (infinite). This is the confidence that matches a
    severity read off the forecast height: same forecast, same thresholds.
    """
    from scipy.special import ndtr            # vectorised normal CDF
    pred, q10, q90, cls = (np.atleast_1d(np.asarray(x, dtype=np.float64))
                           for x in (pred, q10, q90, cls))
    st = np.array([np.inf if (v is None or (isinstance(v, float) and np.isnan(v))) else float(v)
                   for v in stages])
    st = np.maximum.accumulate(st)
    edges = np.concatenate([[-np.inf], st, [np.inf]])          # 6 edges, 5 classes
    sigma = np.maximum(np.abs(q90 - q10) / (2 * Z90), 0.01)
    ci = cls.astype(int)
    lo, hi = edges[ci], edges[ci + 1]
    with np.errstate(invalid="ignore"):
        return ndtr((hi - pred) / sigma) - ndtr((lo - pred) / sigma)   # ndtr(±inf) = 1 / 0


def atomic_dump(obj, path) -> None:
    """
    joblib.dump to a temp file, then rename over the target.

    Dumping straight onto a checkpoint path means a failed write destroys the
    previous good checkpoint along with the new one: on 2026-10-07 a full
    disk (macOS swap had eaten it) interrupted the T+2h save of v8's height
    retrain, and the T+1h checkpoint underneath it was left truncated —
    EOFError, an hour of training gone. A rename is atomic on one filesystem.
    """
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    joblib.dump(obj, tmp)
    tmp.replace(path)


UPSTREAM_REL_INPUTS = [f"up{k}_{n}" for k in (1, 2, 3) for n in ("rel_moderate", "rel_rise_3h")]


def upstream_relative_inputs(frame, rel_stages) -> np.ndarray:
    """
    Upstream gauges read against THEIR OWN flood stages (scripts/61): per
    upstream slot, (height - moderate stage) / (moderate - action) and the
    3 h rise over the same band. `rel_stages` is the station's
    [[action, moderate] or None] * 3, in training's slot order (scripts/51).
    0 where a slot has no staged gauge or no data — training's fillna(0).
    `frame` is a DataFrame or a dict of feature values (one row).
    """
    if isinstance(frame, dict):
        frame = pd.DataFrame([frame])
    n = len(frame)
    out = np.zeros((n, 6), dtype=np.float32)
    for k in (1, 2, 3):
        st = rel_stages[k - 1] if rel_stages and k - 1 < len(rel_stages) else None
        if not st or st[0] is None or st[1] is None:
            continue
        act, mod = float(st[0]), float(st[1])
        if not (np.isfinite(act) and np.isfinite(mod) and mod > act):
            continue
        def col(c):
            return (pd.to_numeric(frame[c], errors="coerce").to_numpy(np.float64)
                    if c in frame else np.full(n, np.nan))
        has = np.nan_to_num(col(f"up{k}_has_data")) > 0
        band = mod - act
        out[:, 2 * (k - 1)] = np.where(has, np.nan_to_num((col(f"up{k}_height") - mod) / band), 0.0)
        out[:, 2 * (k - 1) + 1] = np.where(has, np.nan_to_num(col(f"up{k}_rate_3h") / band), 0.0)
    return out


def height_extra(bundle: dict, frame, station_id):
    """
    The extra height-model inputs a bundle needs for one station's rows, or
    None for a bundle without them (v8 and earlier). Pass the result to
    predict_height(extra=...), masked the same way as X.
    """
    if not bundle.get("height_extra_inputs"):
        return None
    key = str(station_id).strip().lstrip("0")
    return upstream_relative_inputs(frame, bundle["upstream_rel_stages"].get(key))


def predict_height(bundle: dict, kind: str, h: int, X, current, extra=None) -> np.ndarray:
    """
    Absolute predicted height (ft) from a bundle's height model — "reg", "q10"
    or "q90" — whatever that bundle's models were trained to predict.

    From v8 they predict the CHANGE in height (bundle["height_target"] ==
    "delta", scripts/56), so the current height has to be added back. Every
    consumer goes through here: reading a delta bundle as absolute would put
    every gauge at roughly zero feet, and the reverse would double it — both
    silent. Bundles without the key (v7 and earlier) are absolute.
    """
    if bundle.get("height_extra_inputs"):
        # v9+: the height models also read upstream gauges against their own
        # stages. Refuse rather than guess: forecasting without them would be
        # silently wrong at exactly the gauges they exist for.
        if extra is None:
            raise ValueError("this bundle's height models need extra=height_extra(bundle, "
                             "frame, station_id) — upstream-relative inputs")
        X = np.hstack([np.asarray(X, dtype=np.float32), np.asarray(extra, dtype=np.float32)])
    pred = np.asarray(bundle[f"horizon_models_{kind}"][h].predict(X), dtype=np.float64)
    if bundle.get("height_target", "absolute") == "delta":
        pred = pred + np.asarray(current, dtype=np.float64)
    return pred


def inverse_frequency_weights(y: np.ndarray) -> np.ndarray:
    """
    Per-sample weights so the rare severity classes count.

    CRITICAL is about 0.4% of rows. An unweighted multiclass fit optimises
    overall log-loss, which is dominated by the 99% of hours where nothing is
    happening — and a flood warning system is not trying to be right about
    quiet weather. Measured on official-stage gauges (scripts/42), the
    unweighted fit sits at CRITICAL precision 0.969 / recall 0.552 at T+6h:
    it almost never calls CRITICAL and is nearly always right when it does,
    which is the wrong side of this project's own "over-warning is
    recoverable, under-warning is not".

    Weighting moves recall without costing precision — T+1h CRITICAL recall
    0.687 -> 0.733 at precision 0.980 -> 0.982, F1 +0.032; T+6h recall
    0.552 -> 0.606, F1 +0.043. sqrt-inverse was weaker and a 50x cap never
    binds at these frequencies, so plain inverse frequency it is.

    NOTE: CLAUDE.md claimed this was already here. It was not — the code ran
    `cls.fit(Xtr, ytr_s)` with no sample_weight until 2026-09-26.
    """
    classes, counts = np.unique(y, return_counts=True)
    n, k = len(y), len(classes)
    table = {c: n / (k * cnt) for c, cnt in zip(classes, counts)}
    return np.array([table[v] for v in y], dtype="float32")


def run():
    args = parse_args()

    print("=" * 70)
    print("TEXAS FLOOD FORECAST MODEL TRAINING")
    print("6-Hour Multi-Horizon | 5-Class Severity | Confidence Intervals")
    print("=" * 70)

    _ensure_output_dirs()

    # Load data
    df, feature_cols, target_cols = load_dataset()

    # ── XGBoost (always runs) ────────────────────────────────────
    xgb_bundle, xgb_eval = train_xgboost(df, feature_cols)

    # ── Plots (moved ahead of LSTM — both only need xgb_eval/xgb_bundle) ──
    print("\nGenerating evaluation plots...")
    try:
        plot_horizon_performance(xgb_eval, "XGBoost")
    except Exception as e:
        print(f"  ⚠  Horizon performance plot failed: {e}")

    try:
        plot_confusion_matrix(xgb_eval, df, feature_cols, xgb_bundle)
    except Exception as e:
        print(f"  ⚠  Confusion matrix failed: {e}")

    try:
        plot_forecast_example(df, xgb_bundle, feature_cols)
    except Exception as e:
        print(f"  ⚠  Forecast example plot failed: {e}")

    # Cache what the summary JSON needs — nothing below this point touches
    # `df` again, which is what makes it possible to actually free it (not
    # just drop the name) before LSTM training's heavy allocations begin.
    n_total = len(df)
    # The instant train stops and test begins. Recorded because everything
    # downstream that wants a genuinely-unseen slice needs it, and it was
    # never persisted: scripts/23 reloads the entire 7.6M-row dataset for
    # ~10 minutes purely to recompute this one timestamp, and scripts/28
    # reproduces the sampling by hand. It also shifts between builds
    # (2023-11-18 13:00 for v4, 2023-11-17 15:00 for v5), so remembering it
    # is the difference between an honest holdout and an assumed one.
    train_test_cutoff = str(df.iloc[int(n_total * (1 - TEST_FRACTION))]["datetime"])

    # ── LSTM (GPU only by default) ───────────────────────────────
    lstm_trained = False
    if not args.no_lstm:
        device = get_device()
        if device is not None and (str(device) in ("mps", "cuda") or args.force_lstm):
            device_str = str(device)
            print(f"\nDevice detected: {device_str} — training LSTM...")
            try:
                # Python keeps an object alive as long as ANY reference to it
                # exists. Just calling train_lstm(df, ...) and `del df` inside
                # that function does NOT free it — this frame's own `df` name
                # still references it for the whole call. Surrendering the
                # only reference into a dict, then having train_lstm pop it,
                # is what lets its later `del df` actually reach refcount 0
                # and free the ~7.97M-row frame before LSTM's own tensors
                # are built — this was the dominant contributor to the
                # ~18-20GB footprint that deadlocked the previous run.
                df_ref = {"df": df}
                del df
                gc.collect()
                train_lstm(df_ref, feature_cols, xgb_eval, device_str=device_str)
                lstm_trained = True
            except Exception as e:
                print(f"  ⚠  LSTM training failed: {e}")
                print("  Continuing with XGBoost only.")
        else:
            print(f"\n  LSTM: skipped (CPU-only detected — run on Mac with MPS or GPU machine)")
            print(f"  Override: python3 scripts/13_train_forecast_model.py --force-lstm")

    # ── Summary JSON ──────────────────────────────────────────────
    mean_mae  = float(np.mean([v["mae"]  for v in xgb_eval.values()]))
    mean_rmse = float(np.mean([v["rmse"] for v in xgb_eval.values()]))
    mean_f1   = float(np.mean([v["f1"]   for v in xgb_eval.values()]))

    summary = {
        "best_model":        "XGBoost_MultiHorizon",
        "lstm_trained":      lstm_trained,
        "n_train":           int(n_total * (1 - TEST_FRACTION)),
        "n_test":            int(n_total * TEST_FRACTION),
        "train_test_cutoff":  train_test_cutoff,
        "forecast_horizons": FORECAST_HORIZONS,
        "mean_height_mae_ft": round(mean_mae,  4),
        "mean_height_rmse_ft": round(mean_rmse, 4),
        "mean_severity_f1":   round(mean_f1,   4),
        "per_horizon":        {f"T+{k}h": v for k, v in xgb_eval.items()},
        "walk_forward_cv":    {f"T+{k}h": v for k, v in xgb_bundle.get("cv_metrics", {}).items()},
        "feature_count":     len(feature_cols),
    }

    summary_path = MODELS_DIR / "forecast_training_summary.json"
    with open(summary_path, "w") as f:
        json.dump(summary, f, indent=2)

    print(f"\n{'=' * 70}")
    print(f"✓ TRAINING COMPLETE")
    print(f"{'=' * 70}")
    print(f"  Height MAE:    {mean_mae:.3f}ft (average across 6 horizons)")
    print(f"  Height RMSE:   {mean_rmse:.3f}ft")
    print(f"  Severity F1:   {mean_f1:.3f}")
    print(f"  LSTM trained:  {'Yes' if lstm_trained else 'No (GPU required)'}")
    print(f"  Summary:       {summary_path}")
    print(f"\nNext step: python3 scripts/14_forecast_api.py")


if __name__ == "__main__":
    # Training is launched detached (nohup ... > log), where stdout is a file
    # and Python block-buffers it: the v7 run's log sat empty for hours while
    # training was healthy, indistinguishable from a hang. Line-buffer so the
    # log is the progress record it is supposed to be.
    import sys
    sys.stdout.reconfigure(line_buffering=True)
    run()
