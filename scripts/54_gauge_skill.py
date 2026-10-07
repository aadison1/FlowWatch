#!/usr/bin/env python3
"""
Per-gauge forecast skill: where does the model beat "the river stays put"?

Statewide metrics average over gauges the model forecasts well and gauges it
does not. The live system found the second kind on its own: 08069800 and
08067690 read ~197 ft (an elevation-style datum just under the 200 ft domain
limit, short records) and are forecast to DROP 15 ft in an hour on a quiet
day — on their own training rows too, so it is the model, not the plumbing.

The honest yardstick for a height forecast is persistence: predicting that
the gauge reads in an hour what it reads now. A model that loses to that at a
gauge has no business being served there at ordinary confidence. This scores
every gauge on post-cutoff rows (unseen by the model) at T+1h and T+6h:

  skill = 1 - MAE(model) / MAE(persistence)

  POOR   skill < 0 at T+1h — worse than no forecast at all
  OK     otherwise
  (fewer than MIN_ROWS post-cutoff rows -> not listed -> UNKNOWN)

The API reads the CSV, reports `model_skill` on every forecast and in the EM
payload, and caps confidence on POOR gauges — the same shape as the
per-gauge horizon-reliability caps (scripts/32).

Usage:
  python3 scripts/54_gauge_skill.py          # needs the drive, ~15 min
Output:
  data/raw/gauge_model_skill.csv  (shipped in the runtime bundle)
"""

import json
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from importlib import import_module
train_mod = import_module("13_train_forecast_model")

DATASET_DIR = Path("data/processed/forecast_dataset")
MODELS_DIR = Path("models")
OUT_FILE = Path("data/raw/gauge_model_skill.csv")
MIN_ROWS = 500
HORIZONS = (1, 6)


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", default=str(MODELS_DIR / "forecast_model_xgb.pkl"))
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()
    cutoff = pd.Timestamp(json.loads(
        (MODELS_DIR / "forecast_training_summary.json").read_text())["train_test_cutoff"])
    b = joblib.load(args.model)
    fc = b["feature_cols"]
    rows = []
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    for i, f in enumerate(files):
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff]
        if len(df) < MIN_ROWS:
            continue
        X = b["scaler"].transform(df[fc].fillna(0).to_numpy(np.float32))
        rec = {"station_id": f.stem, "rows": len(df)}
        for h in HORIZONS:
            y = df[f"target_height_{h}h"].to_numpy()
            ok = np.isfinite(y)
            xe = train_mod.height_extra(b, df, f.stem)
            pred = train_mod.predict_height(b, "reg", h, X[ok], df["current_height"].to_numpy()[ok],
                                            extra=None if xe is None else xe[ok])
            mae_m = float(np.mean(np.abs(pred - y[ok])))
            mae_p = float(np.mean(np.abs(df["current_height"].to_numpy()[ok] - y[ok])))
            rec[f"mae_model_{h}h"] = round(mae_m, 4)
            rec[f"mae_persistence_{h}h"] = round(mae_p, 4)
            rec[f"skill_{h}h"] = round(1 - mae_m / mae_p, 4) if mae_p > 0 else None
        rec["status"] = "POOR" if (rec["skill_1h"] is not None and rec["skill_1h"] < 0) else "OK"
        rows.append(rec)
        if (i + 1) % 100 == 0:
            print(f"  {i+1}/{len(files)}")
    out = pd.DataFrame(rows)
    Path(args.out).write_text(out.to_csv(index=False))
    poor = out[out.status == "POOR"].sort_values("skill_1h")
    print(f"\n✓ {len(out)} gauges scored on post-cutoff rows -> {args.out}")
    print(f"  skill at T+1h: median {out.skill_1h.median():.3f}; "
          f"at T+6h: median {out.skill_6h.median():.3f}")
    print(f"  POOR (worse than persistence at T+1h): {len(poor)}")
    print(poor[["station_id", "rows", "mae_model_1h", "mae_persistence_1h", "skill_1h",
                "skill_6h"]].head(15).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
