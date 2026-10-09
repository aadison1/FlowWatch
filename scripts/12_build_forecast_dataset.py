#!/usr/bin/env python3
"""
Build the sliding-window 6-hour flood forecast training dataset.

Features per sample:
  Gage height scalars + rates + rolling stats (existing)
  Precipitation from nearest ASOS station (NEW — script 15 data)
  Upstream gauge heights / surge flag (NEW — script 16 data)
  Station static + temporal + stage thresholds (existing)

Targets (per horizon h in {1..6}):
  target_height_h, target_severity_h, target_depth_h

Usage:
  python3 scripts/12_build_forecast_dataset.py
  python3 scripts/12_build_forecast_dataset.py --sample 0.3   # 30% for dev
"""

import argparse
import json
import math
import os
import sys
import warnings
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

warnings.filterwarnings("ignore")

# ─── Config ──────────────────────────────────────────────────────────────────

IV_DIR        = Path("data/raw/usgs_iv")
STAGES_FILE   = Path("data/raw/flood_stages.csv")
ASOS_DIR      = Path("data/raw/precipitation/asos")
AORC_DIR      = Path("data/raw/precipitation/aorc/by_station")
# "asos" = point observations from the nearest airport (median 17 km away,
# archive starts 2016-05-02). "aorc" = NOAA's 1 km gridded reanalysis at the
# gauge's own location, covering the whole record. See docs §5g for why this
# became a choice rather than a given. Override with PRECIP_SOURCE=aorc.
PRECIP_SOURCE = os.environ.get("PRECIP_SOURCE", "asos").lower()
PRECIP_MAP    = ASOS_DIR / "_usgs_to_asos_map.csv"
UPSTREAM_FILE = Path("data/raw/nhd/upstream_pairs.json")
OUTPUT_DIR    = Path("data/processed/forecast_dataset")
# mkdir lives in run(), not here: scripts 18 and 34 import this module for its
# helpers, and a module-level mkdir on the drive's dangling symlink made them
# (and the test suite) fail whenever NO NAME was unplugged -- the same trap
# scripts/13 fell into (CLAUDE.md gotcha 3).

LOOKBACK_HOURS = 48
FORECAST_HOURS = 6
STEP_HOURS     = 1
MIN_LOOKBACK_COMPLETENESS = 0.80

SEVERITY_CLASSES = {"NONE": 0, "LOW": 1, "MODERATE": 2, "HIGH": 3, "CRITICAL": 4}
SEVERITY_NAMES   = {v: k for k, v in SEVERITY_CLASSES.items()}

# Max upstream stations to pull features from
MAX_UPSTREAM = 3


# ─── Severity mapping ─────────────────────────────────────────────────────────

def height_to_severity(height: float, stages: dict) -> int:
    major    = stages.get("major_stage")
    moderate = stages.get("moderate_stage")
    minor    = stages.get("minor_stage")
    action   = stages.get("action_stage")
    if major    is not None and not np.isnan(major)    and height >= major:    return 4
    if moderate is not None and not np.isnan(moderate) and height >= moderate: return 3
    if minor    is not None and not np.isnan(minor)    and height >= minor:    return 2
    if action   is not None and not np.isnan(action)   and height >= action:   return 1
    return 0


# ─── Data Loaders ─────────────────────────────────────────────────────────────

def load_iv_series(station_id: str) -> Optional[pd.Series]:
    """Load hourly gage height series for a station."""
    pq_path = IV_DIR / f"{station_id}.parquet"
    if not pq_path.exists():
        pq_path = IV_DIR / f"{station_id.zfill(8)}.parquet"
    if not pq_path.exists():
        return None
    try:
        df = pd.read_parquet(pq_path, columns=["datetime", "gage_height_ft"])
        df["datetime"] = pd.to_datetime(df["datetime"])
        if df["datetime"].dt.tz is not None:
            df["datetime"] = df["datetime"].dt.tz_localize(None)
        df = df.sort_values("datetime").set_index("datetime")

        # USGS uses sentinel codes (e.g. -999999) for missing/erroneous readings, and a
        # handful of sites (usually lake/reservoir gauges) report absolute elevation
        # (NGVD/NAVD, hundreds-to-thousands of ft) instead of local stage. Neither is a
        # valid stage reading in this feature space, so null them out before resampling —
        # a station whose entire series is invalid naturally drops out downstream via
        # MIN_LOOKBACK_COMPLETENESS, rather than polluting hourly means with huge outliers.
        height = df["gage_height_ft"]
        invalid = (height <= -900000) | (height.abs() > 200)
        height = height.where(~invalid)

        s = height.resample("1h").mean()
        return s
    except Exception:
        return None


def load_aorc_series(station_id: str) -> Optional[pd.Series]:
    """Hourly gridded rainfall at this gauge's own location (scripts/37)."""
    sid = str(station_id)
    for cand in (sid, sid.zfill(8), sid.zfill(10), sid.lstrip("0") or sid):
        path = AORC_DIR / f"{cand}.parquet"
        if path.exists():
            try:
                df = pd.read_parquet(path)
            except Exception:
                return None
            df["datetime"] = pd.to_datetime(df["datetime"])
            if df["datetime"].dt.tz is not None:
                df["datetime"] = df["datetime"].dt.tz_localize(None)
            return df.set_index("datetime")["precip_in"].astype("float32")
    return None


def load_precip_series(station_id: str, precip_map_df: Optional[pd.DataFrame]) -> Optional[pd.Series]:
    """Hourly precipitation series for this gauge, from the configured source."""
    if PRECIP_SOURCE == "aorc":
        return load_aorc_series(station_id)
    if precip_map_df is None or precip_map_df.empty:
        return None
    sid_stripped = str(station_id).lstrip("0") or str(station_id)
    match = precip_map_df[precip_map_df["station_id"].astype(str) == sid_stripped]
    if match.empty:
        match = precip_map_df[precip_map_df["station_id"].astype(str) == str(station_id)]
    if match.empty:
        return None
    asos_id = str(match.iloc[0]["icao"])
    pq_path = ASOS_DIR / f"{asos_id}.parquet"
    if not pq_path.exists():
        return None
    try:
        df = pd.read_parquet(pq_path)
        # Normalize column names
        df["datetime"] = pd.to_datetime(df["datetime"])
        if df["datetime"].dt.tz is not None:
            df["datetime"] = df["datetime"].dt.tz_localize(None)
        df = df.sort_values("datetime").set_index("datetime")
        # min_count=1 so an hour with NO observation stays NaN instead of
        # becoming 0.0 rain. Plain .sum() returns 0.0 for an empty bin, which
        # silently converted every gap in the ASOS record — including the
        # entire pre-2016 period — into "it did not rain", and made
        # has_precip_data read as fully observed no matter what. This is the
        # upstream half of docs §5g; the feature-level fix alone does nothing
        # without it.
        s = pd.to_numeric(df["precip_in"], errors="coerce").resample("1h").sum(min_count=1)
        return s
    except Exception:
        return None


# ─── Feature Engineering ─────────────────────────────────────────────────────

def extract_station_baseline(heights: np.ndarray, stages: dict) -> dict:
    heights_clean = heights[~np.isnan(heights)]
    if len(heights_clean) == 0:
        return {}
    return {
        "hist_p10":  float(np.percentile(heights_clean, 10)),
        "hist_p25":  float(np.percentile(heights_clean, 25)),
        "hist_p50":  float(np.percentile(heights_clean, 50)),
        "hist_p75":  float(np.percentile(heights_clean, 75)),
        "hist_p90":  float(np.percentile(heights_clean, 90)),
        "hist_mean": float(np.nanmean(heights_clean)),
        "hist_std":  float(np.nanstd(heights_clean)),
        "action_stage":   stages.get("action_stage",   np.nan),
        "minor_stage":    stages.get("minor_stage",    np.nan),
        "moderate_stage": stages.get("moderate_stage", np.nan),
        "major_stage":    stages.get("major_stage",    np.nan),
    }


def build_sample_features(
    window: np.ndarray,
    timestamp: pd.Timestamp,
    station_meta: dict,
    baseline: dict,
    precip_window: Optional[np.ndarray] = None,     # shape (LOOKBACK_HOURS,)
    upstream_windows: Optional[list] = None,         # list of dicts
) -> dict:
    h = window

    current  = float(h[-1])
    prev_1h  = float(h[-2])  if len(h) >= 2  else current
    prev_3h  = float(h[-4])  if len(h) >= 4  else current
    prev_6h  = float(h[-7])  if len(h) >= 7  else current
    prev_12h = float(h[-13]) if len(h) >= 13 else current
    prev_24h = float(h[-25]) if len(h) >= 25 else current

    rate_1h  = current - prev_1h
    rate_3h  = current - prev_3h
    rate_6h  = current - prev_6h
    rate_12h = current - prev_12h
    rate_24h = current - prev_24h

    max_12h = float(np.nanmax(h[-12:])) if len(h) >= 12 else current
    max_24h = float(np.nanmax(h[-24:])) if len(h) >= 24 else current
    max_48h = float(np.nanmax(h))
    min_12h = float(np.nanmin(h[-12:])) if len(h) >= 12 else current
    min_24h = float(np.nanmin(h[-24:])) if len(h) >= 24 else current

    action_stage = baseline.get("action_stage", baseline.get("hist_p75", 10.0)) or 10.0
    if np.isnan(action_stage):
        action_stage = float(baseline.get("hist_p75", 10.0) or 10.0)
    n_above_action = float(np.sum(h >= action_stage)) / len(h)

    accel = rate_1h - (prev_1h - prev_3h)

    hist_p10 = baseline.get("hist_p10", 0.0) or 0.0
    hist_p90 = baseline.get("hist_p90", 1.0) or 1.0
    pct_rank = float(np.clip((current - hist_p10) / max(hist_p90 - hist_p10, 0.001), 0.0, 1.0))
    depth_above_action = float(current - action_stage)

    doy   = timestamp.dayofyear
    month = timestamp.month
    hour  = timestamp.hour
    year  = timestamp.year

    feats = {
        "current_height":    current,
        "log_height":        float(np.log1p(max(0, current))),
        "depth_above_action": depth_above_action,
        "pct_rank":          pct_rank,
        "rate_1h":   rate_1h,
        "rate_3h":   rate_3h,
        "rate_6h":   rate_6h,
        "rate_12h":  rate_12h,
        "rate_24h":  rate_24h,
        "accel_1h":  accel,
        "max_12h":  max_12h,
        "max_24h":  max_24h,
        "max_48h":  max_48h,
        "min_12h":  min_12h,
        "min_24h":  min_24h,
        "range_24h": max_24h - min_24h,
        "frac_above_action_48h": n_above_action,
        "rising": float(rate_3h > 0),
        "hour":           hour,
        "month":          month,
        "year":           year,
        "doy":            doy,
        "month_sin":      math.sin(2 * math.pi * month / 12),
        "month_cos":      math.cos(2 * math.pi * month / 12),
        "hour_sin":       math.sin(2 * math.pi * hour / 24),
        "hour_cos":       math.cos(2 * math.pi * hour / 24),
        "doy_sin":        math.sin(2 * math.pi * doy / 366),
        "doy_cos":        math.cos(2 * math.pi * doy / 366),
        "hurricane_season":   int(month in [6, 7, 8, 9, 10]),
        "spring_flood_season": int(month in [3, 4, 5]),
        "latitude":           station_meta.get("latitude", 30.0),
        "longitude":          station_meta.get("longitude", -97.0),
        "drainage_area_sq_mi": station_meta.get("drainage_area_sq_mi", 0.0) or 0.0,
        "log_drain_area":     float(np.log1p(station_meta.get("drainage_area_sq_mi") or 0)),
        "elevation_ft":       station_meta.get("elevation_ft", 500.0) or 500.0,
        "coastal_flag":       int((station_meta.get("latitude", 30.0) or 30.0) < 29.5),
        "hill_country_flag":  int(
            29.5 <= (station_meta.get("latitude", 30.0) or 30.0) <= 31.5 and
            -100 <= (station_meta.get("longitude", -97.0) or -97.0) <= -98
        ),
        "action_stage":     baseline.get("action_stage", np.nan),
        "minor_stage":      baseline.get("minor_stage",    np.nan),
        "moderate_stage":   baseline.get("moderate_stage", np.nan),
        "major_stage":      baseline.get("major_stage",    np.nan),
        "hist_p10":   baseline.get("hist_p10",   np.nan),
        "hist_p25":   baseline.get("hist_p25",   np.nan),
        "hist_p50":   baseline.get("hist_p50",   np.nan),
        "hist_p75":   baseline.get("hist_p75",   np.nan),
        "hist_p90":   baseline.get("hist_p90",   np.nan),
        "hist_mean":  baseline.get("hist_mean",  np.nan),
        "hist_std":   baseline.get("hist_std",   np.nan),
    }

    # Lagged heights
    for lag in [1, 2, 3, 6, 12, 24, 36, 48]:
        idx = len(h) - lag
        feats[f"height_lag_{lag}h"] = float(h[max(0, idx)]) if idx >= 0 else float(h[0])

    # ── Precipitation features ─────────────────────────────────────────────
    if precip_window is not None and len(precip_window) >= LOOKBACK_HOURS:
        # has_precip_data is the FRACTION of the window actually observed, not
        # "an ASOS series was joined". It used to be a flat 1.0 whenever a
        # series existed, while nan_to_num turned every missing hour into 0.0
        # rain — so for the ~45% of the record that predates the ASOS archive
        # (it begins 2016-05-02; the gauge record starts 2007) the model was
        # told, with confidence, that no rain fell. That covers the Halloween
        # 2013 and Memorial Day 2015 floods, two of the three events this
        # project validates against. See scripts/36 and docs §5g.
        #
        # Takes effect only on a dataset rebuild; v5 was trained on the old
        # binary flag.
        pw_raw = np.asarray(precip_window, dtype=float)
        observed = np.isfinite(pw_raw)
        pw = np.nan_to_num(pw_raw, nan=0.0)
        feats["precip_1h"]  = float(pw[-1])
        feats["precip_3h"]  = float(np.sum(pw[-3:]))
        feats["precip_6h"]  = float(np.sum(pw[-6:]))
        feats["precip_12h"] = float(np.sum(pw[-12:]))
        feats["precip_24h"] = float(np.sum(pw[-24:]))
        feats["precip_48h"] = float(np.sum(pw))
        feats["max_hourly_precip_6h"]  = float(np.max(pw[-6:]))
        feats["max_hourly_precip_24h"] = float(np.max(pw[-24:]))
        feats["has_precip_data"] = float(observed.mean())
    else:
        for col in ["precip_1h", "precip_3h", "precip_6h", "precip_12h",
                    "precip_24h", "precip_48h", "max_hourly_precip_6h", "max_hourly_precip_24h"]:
            feats[col] = 0.0
        feats["has_precip_data"] = 0.0

    # ── Upstream features ──────────────────────────────────────────────────
    surge_flag = 0
    for i in range(MAX_UPSTREAM):
        prefix = f"up{i+1}"
        if upstream_windows and i < len(upstream_windows):
            uw      = upstream_windows[i]
            up_h    = np.nan_to_num(uw["window"], nan=np.nan)
            travel  = uw.get("travel_time_h", 6)
            up_curr = float(np.nanmean(up_h[-3:])) if not np.all(np.isnan(up_h[-3:])) else np.nan
            up_prev3 = float(np.nanmean(up_h[-6:-3:])) if not np.all(np.isnan(up_h[-6:-3])) else up_curr
            up_rate3 = (up_curr - up_prev3) if (up_curr is not np.nan and up_prev3 is not np.nan) else 0.0
            up_max6  = float(np.nanmax(up_h[-6:]))  if not np.all(np.isnan(up_h[-6:]))  else np.nan
            up_max24 = float(np.nanmax(up_h[-24:])) if not np.all(np.isnan(up_h[-24:])) else np.nan

            feats[f"{prefix}_height"]     = up_curr if not np.isnan(up_curr) else current
            feats[f"{prefix}_rate_3h"]    = up_rate3
            feats[f"{prefix}_max_6h"]     = up_max6  if not np.isnan(up_max6)  else current
            feats[f"{prefix}_max_24h"]    = up_max24 if not np.isnan(up_max24) else current
            feats[f"{prefix}_travel_h"]   = float(travel)
            feats[f"{prefix}_has_data"]   = 1.0

            # Surge: upstream is above action stage
            up_action = uw.get("action_stage", action_stage)
            if not np.isnan(up_curr) and up_curr >= up_action:
                surge_flag = 1
        else:
            feats[f"{prefix}_height"]   = current
            feats[f"{prefix}_rate_3h"]  = rate_3h
            feats[f"{prefix}_max_6h"]   = max_12h
            feats[f"{prefix}_max_24h"]  = max_24h
            feats[f"{prefix}_travel_h"] = 0.0
            feats[f"{prefix}_has_data"] = 0.0

    feats["upstream_surge_flag"] = float(surge_flag)

    return feats


def add_targets(future_heights: np.ndarray, stages: dict) -> dict:
    targets = {}
    action = stages.get("action_stage", np.nan)
    if action is None or np.isnan(action):
        action = 0.0
    for h_ahead, height in enumerate(future_heights, start=1):
        if np.isnan(height):
            targets[f"target_height_{h_ahead}h"]   = np.nan
            targets[f"target_severity_{h_ahead}h"] = np.nan
            targets[f"target_depth_{h_ahead}h"]    = np.nan
        else:
            targets[f"target_height_{h_ahead}h"]   = float(height)
            targets[f"target_severity_{h_ahead}h"] = float(height_to_severity(height, stages))
            targets[f"target_depth_{h_ahead}h"]    = float(height - action)
    return targets


# ─── Per-Station Processing ───────────────────────────────────────────────────

def process_station(
    station_id: str,
    station_meta: dict,
    stages: dict,
    sample_fraction: float = 1.0,
    precip_map_df: Optional[pd.DataFrame] = None,
    upstream_pairs: Optional[dict] = None,
    stages_lookup: Optional[dict] = None,
) -> Optional[pd.DataFrame]:

    # Load main gage height series
    gage_series = load_iv_series(station_id)
    if gage_series is None or len(gage_series) < (LOOKBACK_HOURS + FORECAST_HOURS) * 2:
        return None

    gage_series = gage_series.dropna()
    if len(gage_series) < (LOOKBACK_HOURS + FORECAST_HOURS) * 2:
        return None

    baseline = extract_station_baseline(gage_series.values, stages)

    # Load precipitation series (aligned to same time axis)
    precip_series = load_precip_series(station_id, precip_map_df)

    # Load upstream station series
    sid_stripped = str(station_id).lstrip("0") or str(station_id)
    up_infos = []  # list of {series, travel_time_h, action_stage}
    if upstream_pairs:
        pairs = upstream_pairs.get(sid_stripped, upstream_pairs.get(station_id, []))
        for pair in pairs[:MAX_UPSTREAM]:
            up_id = pair.get("upstream_id", "")
            up_series = load_iv_series(up_id)
            if up_series is not None:
                up_stages = (stages_lookup or {}).get(up_id) or \
                            (stages_lookup or {}).get(up_id.zfill(8), {})
                up_action = up_stages.get("action_stage", np.nan)
                if up_action is None or (isinstance(up_action, float) and np.isnan(up_action)):
                    up_action = baseline.get("action_stage", 10.0)
                up_infos.append({
                    "series":       up_series,
                    "travel_time_h": pair.get("travel_time_h", 6),
                    "action_stage": up_action,
                })

    heights    = gage_series.values
    timestamps = gage_series.index
    total_hours = len(gage_series)
    n_windows   = total_hours - LOOKBACK_HOURS - FORECAST_HOURS

    step = max(1, int(1.0 / sample_fraction)) if sample_fraction < 1.0 else STEP_HOURS

    samples = []

    for i in range(0, n_windows, step):
        lookback_end = i + LOOKBACK_HOURS
        forecast_end = lookback_end + FORECAST_HOURS

        window = heights[i:lookback_end]
        future = heights[lookback_end:forecast_end]
        ts     = timestamps[lookback_end - 1]

        completeness = np.sum(~np.isnan(window)) / LOOKBACK_HOURS
        if completeness < MIN_LOOKBACK_COMPLETENESS:
            continue

        window = pd.Series(window).interpolate(method="linear", limit=4).values

        # Precipitation window (same time slice)
        precip_window = None
        if precip_series is not None:
            try:
                pw = precip_series.reindex(timestamps[i:lookback_end]).values
                precip_window = pw
            except Exception:
                pass

        # Upstream windows
        upstream_windows = []
        for up_info in up_infos:
            try:
                uw = up_info["series"].reindex(timestamps[i:lookback_end]).values
                upstream_windows.append({
                    "window":       uw,
                    "travel_time_h": up_info["travel_time_h"],
                    "action_stage":  up_info["action_stage"],
                })
            except Exception:
                pass

        feats   = build_sample_features(window, ts, station_meta, baseline,
                                        precip_window, upstream_windows)
        targets = add_targets(future, stages)

        samples.append({"station_id": station_id, "datetime": ts, **feats, **targets})

    if not samples:
        return None

    return pd.DataFrame(samples)


# ─── Main ─────────────────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stations", type=str, default=None)
    parser.add_argument("--sample",   type=float, default=1.0,
                        help="Fraction of windows (default 1.0 = all)")
    parser.add_argument("--min-data", type=int,   default=500)
    return parser.parse_args()


def run():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    args = parse_args()

    print("=" * 70)
    print("FORECAST DATASET BUILDER — 6-Hour Sliding Window")
    print("=" * 70)
    print(f"  Lookback:  {LOOKBACK_HOURS}h")
    print(f"  Forecast:  {FORECAST_HOURS}h (T+1h … T+{FORECAST_HOURS}h)")
    print(f"  Sample:    {args.sample * 100:.0f}% of windows")
    print()

    # Load flood stages
    if not STAGES_FILE.exists():
        print("✗ flood_stages.csv not found. Run script 11 first.")
        sys.exit(1)
    stages_df = pd.read_csv(STAGES_FILE)
    stages_df["station_id"] = stages_df["station_id"].astype(str).str.strip()
    stages_lookup = stages_df.set_index("station_id").to_dict(orient="index")
    print(f"Loaded flood stages for {len(stages_lookup)} stations")

    # Load station metadata
    index_path = IV_DIR / "_station_index.csv"
    if index_path.exists():
        meta_df = pd.read_csv(index_path)
        meta_df["station_id"] = meta_df["station_id"].astype(str).str.strip()
        meta_lookup = meta_df.set_index("station_id").to_dict(orient="index")
    else:
        meta_lookup = {}

    # Load precipitation map
    precip_map_df = None
    if PRECIP_MAP.exists():
        precip_map_df = pd.read_csv(PRECIP_MAP)
        print(f"Loaded precipitation map: {len(precip_map_df)} USGS→ASOS pairs")
    else:
        print("⚠  No precipitation map found (run script 15). Precip features will be zero.")

    # Load upstream pairs
    upstream_pairs = None
    if UPSTREAM_FILE.exists():
        upstream_pairs = json.loads(UPSTREAM_FILE.read_text())
        n_with_upstream = sum(1 for v in upstream_pairs.values() if len(v) > 0)
        print(f"Loaded river network: {n_with_upstream} stations with upstream pairs")
    else:
        print("⚠  No upstream pairs found (run script 16). Upstream features will be null.")

    # Discover IV station files
    iv_files = sorted(IV_DIR.glob("*.parquet"))
    # Exclude index files and macOS resource fork files (._filename)
    iv_files = [f for f in iv_files if not f.name.startswith(".") and not f.stem.startswith("_")]

    if args.stations:
        requested = set(s.strip() for s in args.stations.split(","))
        iv_files  = [f for f in iv_files if f.stem in requested]

    if not iv_files:
        print("✗ No IV parquet files found. Run script 10 first.")
        sys.exit(1)

    print(f"Processing {len(iv_files)} stations...\n")

    # Resume: find stations already written
    already_done = {f.stem for f in OUTPUT_DIR.glob("*.parquet") if not f.name.startswith(".")}
    if already_done:
        print(f"  Resuming — {len(already_done)} stations already written, skipping them\n")

    n_ok = n_skip = n_error = n_resume = 0
    total_samples = 0
    last_chunk_cols = None  # track columns for summary

    for i, pq_path in enumerate(iv_files):
        sid    = pq_path.stem
        out_path = OUTPUT_DIR / f"{sid}.parquet"

        # Skip stations already written (resumable build)
        if sid in already_done:
            n_resume += 1
            continue

        # stages_lookup / meta_lookup are keyed by the unpadded station_id from
        # flood_stages.csv / _station_index.csv (pandas int-inferred those columns
        # and dropped the leading zero), while `sid` here is the zero-padded IV
        # parquet stem (e.g. "07227420") — normalize before lookup or every
        # station silently falls back to the generic default stage thresholds.
        lookup_id = sid.lstrip("0") or sid
        stages = stages_lookup.get(lookup_id)
        if not stages:
            # This used to fall back to generic 5/10/15/20 ft stages without a
            # word, which labels a gauge whose normal level is 20+ ft as
            # permanently CRITICAL. A station script 11 never saw gets no
            # labels at all rather than invented ones.
            print(f"  ⚠  {sid}: not in {STAGES_FILE.name} — skipped (no thresholds)")
            n_skip += 1
            continue
        meta   = meta_lookup.get(lookup_id, {})
        meta["station_id"] = sid

        try:
            chunk = process_station(
                sid, meta, stages,
                sample_fraction=args.sample,
                precip_map_df=precip_map_df,
                upstream_pairs=upstream_pairs,
                stages_lookup=stages_lookup,
            )
        except Exception as e:
            print(f"  ⚠  {sid}: {e}")
            n_error += 1
            continue

        if chunk is None or len(chunk) == 0:
            n_skip += 1
        else:
            chunk.to_parquet(out_path, index=False)
            total_samples += len(chunk)
            last_chunk_cols = list(chunk.columns)
            n_ok += 1
            del chunk  # free memory immediately

        if (i + 1) % 50 == 0 or (i + 1) <= 5:
            written = n_ok + n_resume
            print(f"  [{i+1:4d}/{len(iv_files)}]  {written} written, {n_skip} skipped, "
                  f"{n_error} errors | {total_samples:,} new samples this run")

    total_files = len(list(OUTPUT_DIR.glob("*.parquet")))
    if total_files == 0:
        print("\n✗ No samples generated.")
        sys.exit(1)

    total_size_mb = sum(f.stat().st_size for f in OUTPUT_DIR.glob("*.parquet")) / 1e6
    cols = last_chunk_cols or []
    feat_cols   = [c for c in cols if not c.startswith("target_") and c not in ["station_id", "datetime"]]
    target_cols = [c for c in cols if c.startswith("target_")]

    print(f"\n{'=' * 70}")
    print(f"✓ FORECAST DATASET COMPLETE")
    print(f"{'=' * 70}")
    print(f"  Station files:   {total_files}")
    print(f"  New this run:    {n_ok:,} stations, {total_samples:,} samples")
    print(f"  Features:        {len(feat_cols)}")
    print(f"  Target columns:  {len(target_cols)}")
    print(f"  Total dir size:  {total_size_mb:.1f} MB")
    print(f"  Output dir:      {OUTPUT_DIR}")
    print(f"\nNext step: python3 scripts/13_train_forecast_model.py")

    print(f"\nNext step: python3 scripts/13_train_forecast_model.py")


if __name__ == "__main__":
    run()
