#!/usr/bin/env python3
"""
One-off generator for the tiny synthetic fixtures the test suite points
scripts/14_forecast_api.py at (via FLOODWATCH_DATA_DIR / FLOODWATCH_MODELS_DIR
env vars — see tests/conftest.py). These fixtures are checked into git;
this script only needs re-running if the real model's feature_cols or
forecast_horizons ever change shape.

Not a real trained model — a few estimators fit on random data, just
enough to load correctly and produce a response of the right shape so the
API layer (routing, validation, response schema, severity logic) can be
tested without needing the real ~170MB model or the external drive.

Usage:
  python3 tests/fixtures/generate_fixtures.py
"""

import json
from pathlib import Path

import joblib
import numpy as np
import xgboost as xgb
from sklearn.preprocessing import StandardScaler

FIXTURES_DIR = Path(__file__).parent
FORECAST_HORIZONS = [1, 2, 3, 4, 5, 6]

# Must match scripts/14_forecast_api.py's BUNDLE["feature_cols"] exactly —
# copied from the real trained bundle at the time this was written.
FEATURE_COLS = [
    'current_height', 'log_height', 'depth_above_action', 'pct_rank', 'rate_1h',
    'rate_3h', 'rate_6h', 'rate_12h', 'rate_24h', 'accel_1h', 'max_12h', 'max_24h',
    'max_48h', 'min_12h', 'min_24h', 'range_24h', 'frac_above_action_48h', 'rising',
    'hour', 'month', 'year', 'doy', 'month_sin', 'month_cos', 'hour_sin', 'hour_cos',
    'doy_sin', 'doy_cos', 'hurricane_season', 'spring_flood_season', 'latitude',
    'longitude', 'drainage_area_sq_mi', 'log_drain_area', 'elevation_ft',
    'coastal_flag', 'hill_country_flag', 'action_stage', 'minor_stage',
    'moderate_stage', 'major_stage', 'hist_p10', 'hist_p25', 'hist_p50', 'hist_p75',
    'hist_p90', 'hist_mean', 'hist_std', 'height_lag_1h', 'height_lag_2h',
    'height_lag_3h', 'height_lag_6h', 'height_lag_12h', 'height_lag_24h',
    'height_lag_36h', 'height_lag_48h', 'precip_1h', 'precip_3h', 'precip_6h',
    'precip_12h', 'precip_24h', 'precip_48h', 'max_hourly_precip_6h',
    'max_hourly_precip_24h', 'has_precip_data', 'up1_height', 'up1_rate_3h',
    'up1_max_6h', 'up1_max_24h', 'up1_travel_h', 'up1_has_data', 'up2_height',
    'up2_rate_3h', 'up2_max_6h', 'up2_max_24h', 'up2_travel_h', 'up2_has_data',
    'up3_height', 'up3_rate_3h', 'up3_max_6h', 'up3_max_24h', 'up3_travel_h',
    'up3_has_data', 'upstream_surge_flag',
]


def build_model_bundle():
    rng = np.random.RandomState(42)
    n = 500
    X = rng.normal(size=(n, len(FEATURE_COLS))).astype(np.float32)
    y_height = rng.uniform(0, 20, size=n).astype(np.float32)
    y_severity = rng.randint(0, 5, size=n).astype(np.int32)

    scaler = StandardScaler().fit(X)
    X_sc = scaler.transform(X)

    horizon_models_reg, horizon_models_cls = {}, {}
    horizon_models_q10, horizon_models_q90 = {}, {}

    for h in FORECAST_HORIZONS:
        reg = xgb.XGBRegressor(n_estimators=5, max_depth=2, tree_method="hist")
        reg.fit(X_sc, y_height)
        horizon_models_reg[h] = reg

        cls = xgb.XGBClassifier(n_estimators=5, max_depth=2, tree_method="hist",
                                 objective="multi:softmax", num_class=5, eval_metric="mlogloss")
        cls.fit(X_sc, y_severity)
        horizon_models_cls[h] = cls

        q10 = xgb.XGBRegressor(n_estimators=5, max_depth=2, tree_method="hist",
                                objective="reg:quantileerror", quantile_alpha=0.1)
        q10.fit(X_sc, y_height)
        horizon_models_q10[h] = q10

        q90 = xgb.XGBRegressor(n_estimators=5, max_depth=2, tree_method="hist",
                                objective="reg:quantileerror", quantile_alpha=0.9)
        q90.fit(X_sc, y_height)
        horizon_models_q90[h] = q90

    return {
        "model_type": "XGBoost_MultiHorizon",
        "feature_cols": FEATURE_COLS,
        "scaler": scaler,
        "horizon_models_reg": horizon_models_reg,
        "horizon_models_cls": horizon_models_cls,
        "horizon_models_q10": horizon_models_q10,
        "horizon_models_q90": horizon_models_q90,
        "eval_results": {h: {"mae": 0.1, "rmse": 0.2, "f1": 0.8} for h in FORECAST_HORIZONS},
        "cv_metrics": {},
        "forecast_horizons": FORECAST_HORIZONS,
        "severity_names": {0: "NONE", 1: "LOW", 2: "MODERATE", 3: "HIGH", 4: "CRITICAL"},
        "n_train": n,
        "n_test": 0,
    }


def write_flood_stages(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        "station_id,station_name,latitude,longitude,action_stage,minor_stage,moderate_stage,major_stage,source,county_code,county_name",
        # Clean, well-separated thresholds — deliberately round numbers so
        # severity-boundary tests can assert exact expected classes.
        "00000001,Test Ck at Alpha TX,32.5,-96.5,5.0,10.0,15.0,20.0,nws,48001,Test County",
        "00000002,Test Ck at Beta TX,29.0,-98.0,3.0,6.0,9.0,12.0,quantile,48002,Test County",
        "00000003,Test Ck at Coastal TX,28.0,-97.0,2.0,4.0,6.0,8.0,nws,48003,Coastal County",
        "00000004,Test Ck at Hill Country TX,30.5,-99.0,4.0,8.0,12.0,16.0,default,48004,Hill County",
    ]
    path.write_text("\n".join(rows) + "\n")


def write_horizon_reliability(path: Path):
    """
    Per-gauge horizon reliability (scripts/32), covering the three cases the
    API branches on:

      station 1  slow river   -- every horizon supported, nothing capped
      station 2  flashy creek -- floods arrive inside 6h, so long horizons are
                                 LIMITED and confidence is capped
      station 3  borrowed from neighbours -- only 2 own onsets, but profiled
                 anyway, because the gauge that most needs a horizon cap is
                 often the one that has flooded too rarely to profile (docs
                 5e: the Blanco at Wimberley, 2 onsets, ~90 minute rise)
      station 4  absent from the file entirely -> UNKNOWN
      station 5  too few onsets AND no neighbours -> UNKNOWN, caps nothing
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = ("station_id,source,official,n_onsets,median_rise_h,"
            "lead_frac_1h,lead_frac_2h,lead_frac_3h,lead_frac_4h,"
            "lead_frac_5h,lead_frac_6h,max_reliable_horizon,profile_source")
    rows = [
        cols,
        "00000001,nws,True,20,18.0,1.0,1.0,1.0,0.95,0.9,0.85,6,own",
        "00000002,quantile,False,12,2.0,1.0,0.5,0.25,0.1,0.05,0.0,2,own",
        "00000003,nws,True,2,1.5,1.0,0.6,0.2,0.1,0.0,0.0,2,neighbours",
        "00000005,nws,True,1,3.0,,,,,,,,unknown",
    ]
    path.write_text("\n".join(rows) + "\n")


def write_asos_map(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("station_id,icao\n1,TST\n")


def write_upstream_pairs(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({}))


def run():
    # Named fixture_data/fixture_models rather than data/models — this
    # repo's .gitignore excludes "data" and "models" ANYWHERE in the tree
    # (no leading slash, so it's not just a root-level rule), which would
    # silently exclude these fixtures from git and break CI. Verified via
    # `git check-ignore` before choosing this naming.
    models_dir = FIXTURES_DIR / "fixture_models"
    data_dir = FIXTURES_DIR / "fixture_data"
    models_dir.mkdir(parents=True, exist_ok=True)

    bundle = build_model_bundle()
    joblib.dump(bundle, models_dir / "forecast_model_xgb.pkl")
    print(f"✓ wrote {models_dir / 'forecast_model_xgb.pkl'}")

    (models_dir / "forecast_training_summary.json").write_text(json.dumps({
        "best_model": "XGBoost_MultiHorizon",
        "lstm_trained": False,
        "mean_height_mae_ft": 0.15,
        "mean_severity_f1": 0.85,
        "forecast_horizons": FORECAST_HORIZONS,
    }, indent=2))

    write_flood_stages(data_dir / "raw" / "flood_stages.csv")
    write_horizon_reliability(data_dir / "raw" / "gauge_horizon_reliability.csv")
    write_asos_map(data_dir / "raw" / "precipitation" / "asos" / "_usgs_to_asos_map.csv")
    write_upstream_pairs(data_dir / "raw" / "nhd" / "upstream_pairs.json")
    print(f"✓ wrote fixture data under {data_dir}")


if __name__ == "__main__":
    run()
