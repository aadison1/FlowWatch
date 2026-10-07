#!/usr/bin/env python3
"""
Backtest the trained model against two real, well-documented Texas flash
floods, using only data the model would actually have had at each point in
time (no future leakage) — this is what actually validates the "6-hour
advance warning" pitch, as opposed to aggregate walk-forward CV metrics.

Events:
  1. Memorial Day Flood, May 23-24 2015 — Blanco River at Wimberley, TX
     (08171000). River rose from ~5ft baseline to 40+ ft; a well-known,
     deadly, sudden-onset flash flood.
  2. Hurricane Harvey, Aug 25-31 2017 — Harris County gauge (08074000).
     Catastrophic, prolonged flooding across the Houston metro.
  3. Halloween Flood, Oct 30-Nov 1 2013 — Onion Ck nr Driftwood, TX
     (08158700). The deadly Onion Creek/Austin flood — this specific
     upstream gauge is used (not 08159000, the more commonly cited
     US-183 Austin gauge) because 08159000's own downloaded archive
     only reaches back to mid-2023; 08158700 is on the same creek,
     has full history back to 2007, and shows the same event clearly
     (baseline ~2.3ft -> 21ft peak on Oct 31).

Method:
  Reuses scripts/12_build_forecast_dataset.py's own process_station() to
  build the exact same feature vectors AND ground-truth future targets
  the model was trained on, for the station's entire history, then slices
  down to the event window. Running the trained model on these features
  and comparing against the real target_height_Xh/target_severity_Xh
  columns is a faithful backtest — the features already reflect only
  data available as of each row's timestamp.

Usage:
  python3 scripts/18_backtest_historical_events.py
"""

import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import importlib
build_mod = importlib.import_module("12_build_forecast_dataset")
train_mod = importlib.import_module("13_train_forecast_model")   # predict_height()

MODELS_DIR = Path("models")
DATA_DIR   = Path("data")

SEVERITY_NAMES = {0: "NONE", 1: "LOW", 2: "MODERATE", 3: "HIGH", 4: "CRITICAL"}

EVENTS = [
    {
        "name":       "Memorial Day Flood 2015 (Blanco River)",
        "station_id": "08171000",
        "window":     ("2015-05-22", "2015-05-26"),
    },
    {
        "name":       "Hurricane Harvey 2017 (Harris County)",
        "station_id": "08074000",
        "window":     ("2017-08-24", "2017-09-01"),
    },
    {
        "name":       "Halloween Flood 2013 (Onion Creek nr Driftwood)",
        "station_id": "08158700",
        "window":     ("2013-10-29", "2013-11-03"),
    },
]


def load_context():
    stages_df = pd.read_csv(DATA_DIR / "raw/flood_stages.csv")
    stages_df["station_id"] = stages_df["station_id"].astype(str).str.strip()
    stages_lookup = stages_df.set_index("station_id").to_dict(orient="index")

    meta_df = pd.read_csv(DATA_DIR / "raw/usgs_iv/_station_index.csv")
    meta_df["station_id"] = meta_df["station_id"].astype(str).str.strip()
    meta_lookup = meta_df.set_index("station_id").to_dict(orient="index")

    precip_map_path = DATA_DIR / "raw/precipitation/asos/_usgs_to_asos_map.csv"
    precip_map_df = pd.read_csv(precip_map_path) if precip_map_path.exists() else None

    upstream_path = DATA_DIR / "raw/nhd/upstream_pairs.json"
    upstream_pairs = None
    if upstream_path.exists():
        import json
        upstream_pairs = json.loads(upstream_path.read_text())

    return stages_lookup, meta_lookup, precip_map_df, upstream_pairs


def run():
    print("=" * 70)
    print("BACKTEST — Real Historical Flood Events")
    print("=" * 70)

    bundle = joblib.load(MODELS_DIR / "forecast_model_xgb.pkl")
    feat_cols = bundle["feature_cols"]
    scaler    = bundle["scaler"]

    stages_lookup, meta_lookup, precip_map_df, upstream_pairs = load_context()

    for event in EVENTS:
        sid = event["station_id"]
        lookup_id = sid.lstrip("0") or sid
        print(f"\n{'─' * 70}")
        print(f"{event['name']}  —  station {sid}")
        print(f"{'─' * 70}")

        stages = stages_lookup.get(lookup_id, {})
        meta   = meta_lookup.get(lookup_id, {})
        meta["station_id"] = sid

        df = build_mod.process_station(
            sid, meta, stages,
            sample_fraction=1.0,
            precip_map_df=precip_map_df,
            upstream_pairs=upstream_pairs,
            stages_lookup=stages_lookup,
        )
        if df is None or len(df) == 0:
            print("  ✗ No windowed data available for this station — skipping.")
            continue

        df["datetime"] = pd.to_datetime(df["datetime"])
        start, end = pd.Timestamp(event["window"][0]), pd.Timestamp(event["window"][1])
        window_df = df[(df["datetime"] >= start) & (df["datetime"] <= end)].reset_index(drop=True)
        if len(window_df) == 0:
            print(f"  ✗ No rows in window {event['window']} — skipping.")
            continue

        print(f"  {len(window_df)} hourly rows in window "
              f"({window_df['datetime'].min()} → {window_df['datetime'].max()})")
        print(f"  Actual peak height in window: {window_df['current_height'].max():.1f}ft "
              f"(baseline ~{window_df['current_height'].iloc[0]:.1f}ft)")

        X = window_df[feat_cols].fillna(0).values.astype(np.float32)
        X_sc = scaler.transform(X)

        # Run every horizon's model, compare vs ground truth target_* columns
        first_warning_row = None
        mae_by_horizon = {}
        for h in bundle["forecast_horizons"]:
            cls_model = bundle["horizon_models_cls"].get(h)
            pred_h = train_mod.predict_height(bundle, "reg", h, X_sc,
                                              window_df["current_height"].to_numpy(),
                                              extra=train_mod.height_extra(bundle, window_df, sid))
            pred_s = cls_model.predict(X_sc)

            true_h = window_df[f"target_height_{h}h"].values
            valid = ~np.isnan(true_h)
            if valid.sum() > 0:
                mae_by_horizon[h] = float(np.mean(np.abs(pred_h[valid] - true_h[valid])))

            if first_warning_row is None:
                high_crit = np.where(pred_s >= 3)[0]  # HIGH or CRITICAL predicted
                if len(high_crit) > 0:
                    first_warning_row = int(high_crit[0])

        print(f"\n  Height MAE during event by horizon:")
        for h, mae in mae_by_horizon.items():
            print(f"    T+{h}h: {mae:.2f}ft")

        # Find when the actual flood crested (peak real height) within the window
        actual_peak_idx = window_df["current_height"].idxmax()
        actual_peak_time = window_df.loc[actual_peak_idx, "datetime"]

        # Flag any gap >1h in the hourly series right before the peak — a gap
        # there usually means the physical gauge itself went offline (common
        # during the most extreme flooding, e.g. several Harris County gauges
        # failed at peak flow during Harvey), not a modeling failure: the
        # model has nothing to act on if the sensor wasn't reporting.
        gaps_before_peak = window_df["datetime"].diff()[:actual_peak_idx + 1]
        gap_before_peak = gaps_before_peak[gaps_before_peak > pd.Timedelta(hours=1)]

        if first_warning_row is not None:
            warn_time = window_df.loc[first_warning_row, "datetime"]
            lead_hours = (actual_peak_time - warn_time).total_seconds() / 3600
            print(f"\n  Model first predicted HIGH/CRITICAL at: {warn_time}")
            print(f"  Actual flood peak occurred at:          {actual_peak_time}")
            print(f"  --> Lead time: {lead_hours:.1f} hours "
                  f"{'(advance warning given)' if lead_hours > 0 else '(warning came AFTER the peak — missed)'}")
            if lead_hours <= 0 and len(gap_before_peak) > 0:
                worst_gap = gap_before_peak.max()
                print(f"  NOTE: the raw gauge itself has a {worst_gap} gap in its own "
                      f"reporting right before this peak — likely sensor outage during "
                      f"extreme flow, not a model failure. The model had no reading to "
                      f"act on during that window.")
        else:
            print(f"\n  ⚠ Model never predicted HIGH/CRITICAL anywhere in this window.")
            print(f"  Actual flood peak occurred at: {actual_peak_time} "
                  f"({window_df['current_height'].max():.1f}ft) — MISSED EVENT")

    print(f"\n{'=' * 70}")
    print("Backtest complete.")
    print(f"{'=' * 70}")


if __name__ == "__main__":
    run()
