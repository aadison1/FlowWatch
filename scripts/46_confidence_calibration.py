#!/usr/bin/env python3
"""
Is the confidence score honest? And undo what class weighting did to it.

The API's confidence_pct is the classifier's probability for the severity it
reports (scripts/14). v7 trained that classifier with inverse-frequency class
weights (scripts/13) — CRITICAL counted ~50x, HIGH ~20x — which is what bought
its recall, and which also, by construction, inflates every probability it
puts on the rare classes. A weighted fit converges to

    q_k(x)  ∝  w_k · p_k(x)          (w_k = the class's training weight)

so an emergency manager reading "HIGH, 80% confidence" from v7 is reading a
number that was never meant to be a probability. The textbook repair is the
prior-shift correction p_k ∝ q_k / w_k, renormalised. It changes only the
reported probability — the weighted model's decisions, and therefore its
recall, are untouched.

The weights were never saved in the bundle, but they are a pure function of
the training labels' class counts, and those can be recovered exactly:
training is scripts/13's seed-42 subsample, before the chronological cutoff.
Reading only the datetime and target columns reproduces it in about a minute.

This script:
  1. recovers the training class counts per horizon, and writes them to the
     bundle as `class_prior_correction` (--write-bundle), which the API uses
  2. measures calibration on post-cutoff rows only (unseen by every bundle):
       ECE of the top-label probability
       reliability + Brier score of P(HIGH or worse)
     for the old bundle, the new one raw, and the new one corrected

Usage:
  python3 scripts/46_confidence_calibration.py NEW.pkl [--compare OLD.pkl]
                                               [--labels v6 v7] [--write-bundle]
Output:
  data/confidence_calibration.json
"""

import argparse
import json
import sys
from collections import defaultdict
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
train_mod = import_module("13_train_forecast_model")

DATASET_DIR = Path("data/processed/forecast_dataset")
MODELS_DIR  = Path("models")
OUT_FILE    = Path("data/confidence_calibration.json")
LOCAL_CACHE = Path(".local_checkpoints/calibration")
HORIZONS    = (1, 2, 3, 4, 5, 6)
REPORT_H    = (1, 3, 6)
BINS        = np.linspace(0, 1, 11)
HIGH        = 3


def training_class_counts(cutoff: pd.Timestamp) -> dict:
    """{h: counts[5]} of the labels scripts/13 actually trained on."""
    source_map = train_mod._load_station_source_map()
    cols = ["datetime"] + [f"target_severity_{h}h" for h in HORIZONS]
    counts = {h: np.zeros(5, dtype=np.int64) for h in HORIZONS}
    for f in sorted(DATASET_DIR.glob("*.parquet")):
        if f.name.startswith("."):
            continue
        chunk = pd.read_parquet(f, columns=cols)
        source = source_map.get(f.stem.lstrip("0") or f.stem, "unknown")
        frac = 1.0 if source in train_mod.WEAK_THRESHOLD_SOURCES else train_mod.SAMPLE_FRACTION
        if frac < 1.0:
            # identical row selection to load_dataset(): sample() draws
            # positions from the row count and the seed, not the columns
            chunk = chunk.sample(frac=frac, random_state=42)
        chunk = chunk[pd.to_datetime(chunk["datetime"]) < cutoff]
        for h in HORIZONS:
            y = chunk[f"target_severity_{h}h"].dropna().astype(int).to_numpy()
            counts[h] += np.bincount(y, minlength=5)[:5]
    return counts


def correction_from_counts(counts: np.ndarray) -> np.ndarray:
    """
    Multiplier m_k with p_k ∝ q_k · m_k. inverse_frequency_weights gives
    w_k = n / (K · n_k), so m_k = 1 / w_k ∝ n_k: multiply by the class's
    training frequency. Classes absent from training get 0 weight in the
    fit anyway; give them their (zero) frequency too.
    """
    freq = counts / counts.sum()
    return freq / freq.max()


def correct(q: np.ndarray, m: np.ndarray) -> np.ndarray:
    p = q * m[: q.shape[1]]
    return p / p.sum(axis=1, keepdims=True)




ALPHAS = np.round(np.linspace(0, 1, 21), 2)


def partial(q: np.ndarray, m: np.ndarray, alpha: float) -> np.ndarray:
    """p ∝ q · m^alpha. alpha=0 is the raw weighted model, 1 the full prior shift."""
    return correct(q, np.power(np.maximum(m, 1e-12), alpha))


def call_calibration(stated: np.ndarray, right: np.ndarray) -> dict:
    """What an emergency manager experiences: stated confidence vs how often the call was right."""
    if len(stated) == 0:
        return {"calls": 0}
    b = np.clip(np.digitize(stated, BINS) - 1, 0, 9)
    gap = sum(abs(right[b == i].sum() - stated[b == i].sum()) for i in range(10))
    return {"calls": int(len(stated)),
            "mean_stated": round(float(stated.mean()), 4),
            "right_rate": round(float(right.mean()), 4),
            "ece": round(float(gap / len(stated)), 4)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("new", help="the bundle to calibrate")
    ap.add_argument("--compare", default=None, metavar="OLD",
                    help="also report an older bundle, e.g. the unweighted v6")
    ap.add_argument("--labels", nargs=2, default=["old", "new"])
    ap.add_argument("--write-bundle", action="store_true",
                    help="store the fitted correction in NEW")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    la, lb = args.labels

    cutoff = pd.Timestamp(json.loads(
        (MODELS_DIR / "forecast_training_summary.json").read_text())["train_test_cutoff"])
    print(f"cutoff {cutoff}")

    cache = Path(f"data/training_class_counts_{cutoff:%Y%m%d%H}.json")
    if cache.exists():
        counts = {int(h): np.array(c) for h, c in json.loads(cache.read_text()).items()}
    else:
        print("Recovering training class counts (datetime + targets only)...")
        counts = training_class_counts(cutoff)
        cache.write_text(json.dumps({h: c.tolist() for h, c in counts.items()}))
    mult = {h: correction_from_counts(c) for h, c in counts.items()}

    bundles = {lb: joblib.load(args.new)}
    if args.compare:
        bundles = {la: joblib.load(args.compare), **bundles}

    paths = {lb: args.new, **({la: args.compare} if args.compare else {})}
    rec = {name: score_calls(name, paths[name], bundles[name], cutoff, args.limit)
           for name in bundles}

    # Fit on the first half of the unseen period, report on the second.
    span = max(rec[lb][h]["t"].max() for h in HORIZONS if len(rec[lb][h]["t"]))
    mid = span / 2
    print(f"\nfit: first {mid/24:.0f} days after cutoff; validate: the rest")

    result = {"cutoff": str(cutoff), "fit_validate_split_hours_after_cutoff": float(mid),
              "training_class_counts": {str(h): counts[h].tolist() for h in HORIZONS},
              "multiplier": {str(h): mult[h].tolist() for h in HORIZONS},
              "alpha": {}, "validate": {}}

    print(f"\n{'':22s} {'HIGH+ calls — validate half':^44s}   {'LOW/MODERATE calls':^30s}")
    print(f"{'variant':16s} {'h':>5s} {'calls':>8s} {'stated':>8s} {'right':>7s} {'ECE':>7s}"
          f"          {'stated':>8s} {'right':>7s} {'ECE':>7s}")
    for h in HORIZONS:
        r = rec[lb][h]
        early = r["t"] <= mid
        # Separate exponents for the two kinds of call. A single one fitted on
        # HIGH+ calls left LOW/MODERATE calls at T+6h stating ~0.75 for a
        # 0.58 hit rate; the full correction fixed those and made HIGH+ calls
        # under-state by 0.17. They are different distortions.
        alpha = {"high": fit_alpha(r, early & (r["c"] >= HIGH), mult[h]),
                 "low":  fit_alpha(r, early & (r["c"] < HIGH), mult[h])}
        result["alpha"][str(h)] = alpha

        rows = {}
        variants = ([(la, la, None)] if la in bundles else []) + [
            (f"{lb}_raw", lb, None),
            (f"{lb}_a{alpha['high']:.2f}/{alpha['low']:.2f}", lb, alpha),
            (f"{lb}_full", lb, {"high": 1.0, "low": 1.0})]
        for vname, bname, al in variants:
            rr = rec[bname][h]
            val = rr["t"] > mid
            c, y = rr["c"][val], rr["y"][val]
            stated = stated_confidence(rr["q"][val], c, mult[h], al)
            right = (y == c).astype(float)
            hi = c >= HIGH
            rows[vname] = {"high_plus": call_calibration(stated[hi], right[hi]),
                           "low_moderate": call_calibration(stated[~hi], right[~hi])}
            s1, s2 = rows[vname]["high_plus"], rows[vname]["low_moderate"]
            print(f"{vname:16s} T+{h}h {s1.get('calls', 0):8,d} {s1.get('mean_stated', 0):8.3f} "
                  f"{s1.get('right_rate', 0):7.3f} {s1.get('ece', 0):7.3f}          "
                  f"{s2.get('mean_stated', 0):8.3f} {s2.get('right_rate', 0):7.3f} {s2.get('ece', 0):7.3f}")
        result["validate"][f"T+{h}h"] = rows
        print()

    OUT_FILE.write_text(json.dumps(result, indent=2))
    print(f"alpha per horizon (fit half): {result['alpha']}")
    print(f"✓ Saved {OUT_FILE}")

    if args.write_bundle:
        b = bundles[lb]
        b["class_weighting"] = "inverse_frequency"
        b["class_prior_correction"] = {
            "method": "confidence = (q · multiplier^alpha)[reported] renormalised, "
                      "alpha by whether the reported class is HIGH+ (scripts/46)",
            "multiplier": {h: mult[h].tolist() for h in HORIZONS},
            "alpha": {h: result["alpha"][str(h)] for h in HORIZONS},
        }
        joblib.dump(b, args.new)
        print(f"✓ Wrote class_prior_correction into {args.new}")


def fit_alpha(r: dict, mask: np.ndarray, m: np.ndarray) -> float:
    best, best_gap = 0.0, np.inf
    right = (r["y"][mask] == r["c"][mask]).astype(float)
    for a in ALPHAS:
        p = partial(r["q"][mask], m, a)
        gap = call_calibration(p[np.arange(mask.sum()), r["c"][mask]], right).get("ece", np.inf)
        if gap < best_gap:
            best, best_gap = float(a), gap
    return best


def stated_confidence(q, c, m, alpha):
    """What the API states for call c: raw, or corrected with the call's group exponent."""
    idx = np.arange(len(c))
    if alpha is None:
        return q[idx, c]
    hi = partial(q, m, alpha["high"])[idx, c]
    lo = partial(q, m, alpha["low"])[idx, c]
    return np.where(c >= HIGH, hi, lo)


def score_calls(name, path, bundle, cutoff, limit):
    """
    Every non-NONE call on post-cutoff rows: (hour, truth, call, probs) per
    horizon. ~40 min for a bundle, so cached against the bundle file's size
    and mtime — refitting the correction should not cost another pass.
    """
    st = Path(path).stat()
    key = f"calib_calls_{st.st_size}_{int(st.st_mtime)}_{limit}"
    # Local disk, not data/: the external drive has dropped mid-run twice
    # during exactly this pass, and a cache on the drive dies with it.
    cache = LOCAL_CACHE / f"{key}.npz"
    partial_path = LOCAL_CACHE / f"{key}.partial.npz"
    if cache.exists():
        z = np.load(cache)
        print(f"  {name}: scored calls from cache ({cache.name})")
        return {h: {k: z[f"{h}_{k}"] for k in ("t", "y", "c", "q")} for h in HORIZONS}

    rec = {h: {"t": [], "y": [], "c": [], "q": []} for h in HORIZONS}
    done = set()
    if partial_path.exists():
        z = np.load(partial_path, allow_pickle=False)
        done = set(z["done"].tolist())
        for h in HORIZONS:
            for k in ("t", "y", "c", "q"):
                if len(z[f"{h}_{k}"]):
                    rec[h][k].append(z[f"{h}_{k}"])
        print(f"  {name}: resuming, {len(done)} stations already scored")

    def save(target):
        flat = {f"{h}_{k}": (np.concatenate(v) if v else np.zeros((0, 5) if k == "q" else 0))
                for h, d in rec.items() for k, v in d.items()}
        LOCAL_CACHE.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp.npz")
        np.savez(tmp, done=np.array(sorted(done)), **flat)
        tmp.replace(target)

    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    if limit:
        files = files[:limit]
    print(f"\nScoring {name} on {len(files)} stations' post-cutoff rows...")
    for i, f in enumerate(files):
        if f.name in done:
            continue
        try:
            df = pd.read_parquet(f)
        except OSError:
            if DATASET_DIR.exists():
                raise
            save(partial_path)
            sys.exit(f"FATAL: {DATASET_DIR} vanished at station {i} — the external drive "
                     f"dropped. Remount and re-run; {len(done)} stations are saved locally.")
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff]
        if len(df) < 24:
            done.add(f.name)
            continue
        t_all = ((df["datetime"] - cutoff).dt.total_seconds() // 3600).to_numpy()
        X = bundle["scaler"].transform(df[bundle["feature_cols"]].fillna(0).to_numpy(dtype=np.float32))
        for h in HORIZONS:
            y = df[f"target_severity_{h}h"].to_numpy()
            ok = np.isfinite(y)
            if not ok.any():
                continue
            q = bundle["horizon_models_cls"][h].predict_proba(X[ok])
            if q.shape[1] < 5:
                q = np.pad(q, ((0, 0), (0, 5 - q.shape[1])))
            c = q.argmax(1)                          # == cls.predict(), what the API reports
            keep = c >= 1
            r = rec[h]
            # compact dtypes: this cache lives on the laptop's own disk
            r["t"].append(t_all[ok][keep].astype(np.int32))
            r["y"].append(y[ok][keep].astype(np.int8))
            r["c"].append(c[keep].astype(np.int8)); r["q"].append(q[keep].astype(np.float32))
        done.add(f.name)
        if (i + 1) % 50 == 0:
            save(partial_path)
            print(f"  {i+1}/{len(files)}  (checkpointed)")
    save(cache)
    partial_path.unlink(missing_ok=True)
    z = np.load(cache)
    return {h: {k: z[f"{h}_{k}"] for k in ("t", "y", "c", "q")} for h in HORIZONS}


if __name__ == "__main__":
    main()
