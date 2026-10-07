#!/usr/bin/env python3
"""
Which severity rule is best now that the height forecast is good?

The API reports severity = max(classifier, severity implied by the forecast
height against the gauge's flood stages). That rule was chosen (2026-08-13)
when the height forecast was the weak partner — v7's lost to persistence at
most gauges, and its phantom moves were a source of false CRITICALs. v8's
height models forecast the change and beat persistence everywhere (§5o); in
scripts/55's controlled test the height-derived severity reached F1 0.93 for
CRITICAL at T+6h, against the classifier's 0.68 on the holdout. Different
samples, so not a comparison — this makes it one.

Three rules, on post-cutoff rows only (unseen by every model), station
bootstrap intervals on the differences, as scripts/45:

  persistence today's flood category carried forward (the baseline)
  classifier  the severity classifier alone
  height      flood-stage category of the forecast height alone
  shipped     max(classifier, height) — what the API serves today

Usage:
  python3 scripts/57_severity_rule_holdout.py [--model models/forecast_model_xgb.pkl]
Output:
  data/severity_rule_holdout.json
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
from sklearn.metrics import confusion_matrix

sys.path.insert(0, str(Path(__file__).parent))
train_mod = import_module("13_train_forecast_model")
hc = import_module("45_holdout_compare")

DATASET_DIR = Path("data/processed/forecast_dataset")
MODELS_DIR = Path("models")
STAGES_FILE = Path("data/raw/flood_stages.csv")
HORIZONS = (1, 3, 6)
RULES = ("persistence", "classifier", "height", "shipped")
N_BOOT = 1000


def height_severity(height, stages):
    """scripts/14's ladder; a stage NWS never defined can't be reached."""
    st = np.array([np.inf if pd.isna(v) else float(v) for v in stages])
    st = np.maximum.accumulate(st)
    return np.searchsorted(st, height, side="right")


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
    source = dict(zip(sdf.key, sdf.source))

    cms = defaultdict(lambda: defaultdict(dict))      # [rule][h][sid] -> 5x5
    scope_of = {}
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    for i, f in enumerate(files):
        key = f.stem.lstrip("0")
        src = source.get(key)
        scope = "official" if src in ("nws",) else "estimated" if src in ("calibrated", "calibrated_recent") else None
        if scope is None or key not in stages:
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff]
        if len(df) < 24:
            continue
        scope_of[key] = scope
        X = b["scaler"].transform(df[b["feature_cols"]].fillna(0).to_numpy(np.float32))
        cur = df["current_height"].to_numpy()
        for h in HORIZONS:
            y = df[f"target_severity_{h}h"].to_numpy()
            ok = np.isfinite(y)
            cls = b["horizon_models_cls"][h].predict(X[ok])
            xe = train_mod.height_extra(b, df, key)
            hgt = height_severity(train_mod.predict_height(b, "reg", h, X[ok], cur[ok],
                                                           extra=None if xe is None else xe[ok]),
                                  stages[key])
            # persistence: today's flood category, carried forward — the
            # baseline row-level F1 is flattered by, since a long flood is
            # still a flood in an hour whatever the model says
            pers = height_severity(cur[ok], stages[key])
            preds = {"persistence": pers, "classifier": cls, "height": hgt,
                     "shipped": np.maximum(cls, hgt)}
            for rule, p in preds.items():
                cms[rule][h][key] = confusion_matrix(y[ok].astype(int), p, labels=range(5))
        if (i + 1) % 100 == 0:
            print(f"  {i+1}/{len(files)}")

    rng = np.random.default_rng(0)
    out = {}
    print(f"\n{'scope':10s} {'h':>4s} {'class':9s} " + " ".join(f"{r:>11s}" for r in RULES)
          + "   shipped-classifier [95% CI]   height-classifier [95% CI]")
    for scope in ("official", "estimated"):
        sids = [s for s, sc in scope_of.items() if sc == scope]
        for h in HORIZONS:
            M = {r: np.stack([cms[r][h][s] for s in sids]) for r in RULES}
            for k, name in ((3, "HIGH"), (4, "CRITICAL")):
                f1 = {r: hc.f1_from_cm(M[r].sum(0), k) for r in RULES}
                diffs = {"shipped": [], "height": []}
                for _ in range(N_BOOT):
                    idx = rng.integers(0, len(sids), len(sids))
                    base = hc.f1_from_cm(M["classifier"][idx].sum(0), k)[2]
                    for r in diffs:
                        diffs[r].append(hc.f1_from_cm(M[r][idx].sum(0), k)[2] - base)
                ci = {r: np.nanpercentile(v, [2.5, 97.5]).tolist() for r, v in diffs.items()}
                out.setdefault(scope, {}).setdefault(f"T+{h}h", {})[name] = {
                    "stations": len(sids),
                    **{r: {"precision": f1[r][0], "recall": f1[r][1], "f1": f1[r][2]} for r in RULES},
                    "ci95_vs_classifier": ci}
                print(f"{scope:10s} T+{h}h {name:9s} " + " ".join(f"{f1[r][2]:11.4f}" for r in RULES)
                      + f"   [{ci['shipped'][0]:+.3f}, {ci['shipped'][1]:+.3f}]"
                      + f"           [{ci['height'][0]:+.3f}, {ci['height'][1]:+.3f}]")
                print(f"{'':25s}" + " ".join(f"  P{f1[r][0]:.2f}/R{f1[r][1]:.2f}" for r in RULES))
    Path("data/severity_rule_holdout.json").write_text(json.dumps(out, indent=2, default=float))
    print("\n✓ Saved data/severity_rule_holdout.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
