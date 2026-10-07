#!/usr/bin/env python3
"""
Is a confidence read off the height forecast honest?

If severity is the flood class of the forecast height (scripts/57: better
than the classifier on unseen time), the confidence has to describe that
same call. scripts/13 class_probability() integrates the height forecast —
mean from the point model, spread from v8's calibrated q10/q90 — over the
reported class's stage band. Nothing is fitted, so the whole post-cutoff
period is fair to score it on.

For every call, stated = that probability, right = the river really landed
in that class. Reported separately for HIGH+ calls (what pages), LOW and
MODERATE, and NONE, with the classifier-based confidence the API serves
today alongside for comparison.

Usage:
  python3 scripts/58_height_confidence_calibration.py [--model ...]
Output:
  data/height_confidence_calibration.json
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
calib = import_module("46_confidence_calibration")

DATASET_DIR = Path("data/processed/forecast_dataset")
MODELS_DIR = Path("models")
STAGES_FILE = Path("data/raw/flood_stages.csv")
HORIZONS = (1, 3, 6)
BINS = np.linspace(0, 1, 11)


def ece(stated, right):
    if len(stated) == 0:
        return None
    b = np.clip(np.digitize(stated, BINS) - 1, 0, 9)
    return float(sum(abs(right[b == i].sum() - stated[b == i].sum()) for i in range(10)) / len(stated))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", default=str(MODELS_DIR / "forecast_model_xgb.pkl"))
    args = ap.parse_args()
    b = joblib.load(args.model)
    cutoff = pd.Timestamp(json.loads(
        (MODELS_DIR / "forecast_training_summary.json").read_text())["train_test_cutoff"])
    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    sdf["key"] = sdf.station_id.str.strip().str.lstrip("0")
    stages = {r.key: [r.action_stage, r.minor_stage, r.moderate_stage, r.major_stage]
              for r in sdf.itertuples()}
    official = set(sdf[sdf.source == "nws"].key)
    corr = b.get("class_prior_correction")

    acc = defaultdict(lambda: {"h_stated": [], "c_stated": [], "right": [], "cls": []})
    exc = defaultdict(lambda: {"p": [], "hit": []})
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    for i, f in enumerate(files):
        key = f.stem.lstrip("0")
        if key not in stages:
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff]
        if len(df) < 24:
            continue
        X = b["scaler"].transform(df[b["feature_cols"]].fillna(0).to_numpy(np.float32))
        cur = df["current_height"].to_numpy()
        scope = "official" if key in official else "estimated"
        for h in HORIZONS:
            y = df[f"target_severity_{h}h"].to_numpy()
            ok = np.isfinite(y)
            if not ok.any():
                continue
            xe = train_mod.height_extra(b, df, key)
            xe = None if xe is None else xe[ok]
            pred = train_mod.predict_height(b, "reg", h, X[ok], cur[ok], extra=xe)
            q10 = train_mod.predict_height(b, "q10", h, X[ok], cur[ok], extra=xe)
            q90 = train_mod.predict_height(b, "q90", h, X[ok], cur[ok], extra=xe)
            st = np.maximum.accumulate(np.array([np.inf if pd.isna(v) else v for v in stages[key]], float))
            reported = np.searchsorted(st, pred, side="right")
            h_conf = train_mod.class_probability(pred, q10, q90, stages[key], reported)
            q = b["horizon_models_cls"][h].predict_proba(X[ok])
            if q.shape[1] < 5:
                q = np.pad(q, ((0, 0), (0, 5 - q.shape[1])))
            m, a = ((np.array(corr["multiplier"][h]), corr["alpha"][h]) if corr else (None, None))
            c_conf = calib.stated_confidence(q, reported, m, a)
            # the number a page quotes: P(height >= moderate stage)
            if np.isfinite(st[2]):
                from scipy.special import ndtr
                sig = np.maximum(np.abs(q90 - q10) / (2 * train_mod.Z90), 0.01)
                pm = 1 - ndtr((st[2] - pred) / sig)
                ex = exc[(scope, h)]
                ex["p"].append(pm); ex["hit"].append((y[ok] >= 3).astype(float))
            a_ = acc[(scope, h)]
            a_["h_stated"].append(h_conf); a_["c_stated"].append(c_conf)
            a_["right"].append((y[ok].astype(int) == reported).astype(float))
            a_["cls"].append(reported)
        if (i + 1) % 100 == 0:
            print(f"  {i+1}/{len(files)}")

    out = {}
    print(f"\n{'scope':10s} {'h':>4s} {'calls':>11s} {'n':>9s} | {'height conf':>11s} {'right':>6s} "
          f"{'ECE':>6s} | {'classifier conf':>15s} {'ECE':>6s}")
    for (scope, h), a in sorted(acc.items()):
        hs, cs = np.concatenate(a["h_stated"]), np.concatenate(a["c_stated"])
        r, c = np.concatenate(a["right"]), np.concatenate(a["cls"])
        for label, mask in (("HIGH+", c >= 3), ("LOW/MOD", (c >= 1) & (c < 3)), ("NONE", c == 0)):
            if not mask.any():
                continue
            row = {"n": int(mask.sum()), "height_stated": float(hs[mask].mean()),
                   "right": float(r[mask].mean()), "height_ece": ece(hs[mask], r[mask]),
                   "classifier_stated": float(cs[mask].mean()), "classifier_ece": ece(cs[mask], r[mask])}
            out.setdefault(scope, {}).setdefault(f"T+{h}h", {})[label] = row
            print(f"{scope:10s} T+{h}h {label:>11s} {row['n']:9,d} | {row['height_stated']:11.3f} "
                  f"{row['right']:6.3f} {row['height_ece']:6.3f} | {row['classifier_stated']:15.3f} "
                  f"{row['classifier_ece']:6.3f}")
    # Reliability of P(>= moderate stage) — what a page says. Bins chosen
    # around the paging threshold (0.20) rather than evenly: nearly every
    # hour is near 0, and the question is whether "20%" and "50%" mean it.
    edges = [0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.7, 0.9, 1.0001]
    print(f"\nP(>= moderate stage) reliability — stated vs observed")
    out["exceedance_moderate"] = {}
    for (scope, h), ex in sorted(exc.items()):
        pm, hit = np.concatenate(ex["p"]), np.concatenate(ex["hit"])
        rows = []
        for lo, hi in zip(edges[:-1], edges[1:]):
            m = (pm >= lo) & (pm < hi)
            if m.sum():
                rows.append({"bin": f"{lo:.2f}-{min(hi,1):.2f}", "n": int(m.sum()),
                             "stated": float(pm[m].mean()), "observed": float(hit[m].mean())})
        out["exceedance_moderate"][f"{scope} T+{h}h"] = rows
        print(f"  {scope} T+{h}h: " + "  ".join(
            f"[{r['bin']}] {r['stated']:.2f}->{r['observed']:.2f} (n{r['n']})" for r in rows if r["n"] >= 50))
    Path("data/height_confidence_calibration.json").write_text(json.dumps(out, indent=2))
    print("\n✓ Saved data/height_confidence_calibration.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
