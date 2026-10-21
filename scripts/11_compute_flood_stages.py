#!/usr/bin/env python3
"""
Compute per-station flood severity thresholds for the 5-class output:
  NONE / LOW / MODERATE / HIGH / CRITICAL

Two-source approach (best available wins per station):

  1. NWS AHPS official stages (preferred — operationally meaningful)
     NWS defines action/minor/moderate/major flood stages for ~300 TX gauges.
     Dallas County Emergency Management uses these exact thresholds.
     Source: api.water.noaa.gov/nwps/v1/gauges

  2. NWS-calibrated estimates (fallback for gauges without NWS stages)
     Each stage is placed near the relative position within the gauge's
     own record that real NWS stages occupy at real NWS gauges:
       stage = median + RANGE_SCALE * position * (max - median)

     `position` is borrowed from the nearest calibrated NWS gauges rather than
     averaged over all of Texas (scripts/40: HIGH+ F1 0.386 -> 0.461 in
     leave-one-out, almost all of it precision), and the resulting ladder is
     shifted up if the gauge's own record sits above its moderate stage more
     than MAX_FRACTION_ABOVE_MODERATE of the time.
     where `position` per stage is the median over every NWS gauge that has
     both official stages and enough history (see calibrate_range_positions).
     Fit only on readings before THRESHOLD_FIT_END — see that constant.

     This replaced a 60/75/88/95th-percentile rule that put "action stage"
     at a level real gauges sit above ~40% of the time. Scored against real
     stages at ~300 NWS gauges on held-out hours, that rule's HIGH+ calls
     were ~98% false alarms (~900 false HIGH+ hours per gauge-year, median).
     This one's median is ~0. It still recovers real stages only loosely
     (HIGH+ F1 ~0.37) — where a river floods depends on channel geometry a
     stage record can't show — so these stay "estimated", never official.
     Validation and the RANGE_SCALE tuning curve:
     scripts/26_validate_fallback_stages.py.

Output:
  data/raw/flood_stages.csv
    station_id, station_name, latitude, longitude, action_stage,
    minor_stage, moderate_stage, major_stage, source, county_code, county_name

Usage:
  python3 scripts/11_compute_flood_stages.py                  # full run (refetches NWS)
  python3 scripts/11_compute_flood_stages.py --fallback-only  # keep existing NWS rows,
                                                              # recompute everything else
"""

import argparse
import sys
import time
import warnings
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

warnings.filterwarnings("ignore")

# ─── Config ──────────────────────────────────────────────────────────────────

IV_DIR          = Path("data/raw/usgs_iv")
OUTPUT_FILE     = Path("data/raw/flood_stages.csv")
COUNTIES_FILE   = Path("data/raw/boundaries/tx_counties.geojson")
# Output dir is created in run(), not here: scripts/26 and the tests import
# this module, and mkdir on a dangling `data` symlink (drive unplugged)
# raises a baffling FileExistsError — the same trap scripts/13 hit.


def assign_counties(df: pd.DataFrame) -> pd.DataFrame:
    """
    Spatially join each station's lat/lon against TX county polygons to fill
    `county_code` (FIPS GEOID) + `county_name`. Powers /counties choropleth
    and the /stations?county= filter in the API.

    Boundaries (script 17) may not exist yet on a from-scratch pipeline run
    since it runs after this script — degrade gracefully rather than fail.
    """
    df["county_code"] = ""
    df["county_name"] = ""

    if not COUNTIES_FILE.exists():
        print("  ⚠  No county boundaries yet (run script 17) — county_code left blank")
        return df

    try:
        import geopandas as gpd
        from shapely.geometry import Point

        counties = gpd.read_file(COUNTIES_FILE)[["GEOID", "NAME", "geometry"]]
        counties = counties.rename(columns={"GEOID": "county_code", "NAME": "county_name"})

        pts = gpd.GeoDataFrame(
            df, geometry=[Point(xy) for xy in zip(df["longitude"], df["latitude"])],
            crs=counties.crs,
        )
        joined = gpd.sjoin(pts, counties, how="left", predicate="within")
        joined = joined.drop(columns=["geometry", "index_right",
                                       "county_code_left", "county_name_left"],
                              errors="ignore")
        joined = joined.rename(columns={"county_code_right": "county_code",
                                         "county_name_right": "county_name"})
        joined = joined.drop_duplicates(subset="station_id", keep="first")

        joined["county_code"] = joined["county_code"].apply(
            lambda v: str(int(v)).zfill(5) if pd.notna(v) else ""
        )
        joined["county_name"] = joined["county_name"].fillna("")

        # Border gauges (Red River, Rio Grande) sit in the river, outside every
        # Texas county polygon, and came out blank — so in --counties mode they
        # could never page (launch review 2026-10-21: Red Rv nr Burkburnett,
        # Rio Grande nr Presidio, Rio Grande Village). Nearest county instead.
        blank = joined["county_code"] == ""
        if blank.any():
            proj = counties.to_crs(3083)                       # Texas Albers, metres
            for i in joined.index[blank]:
                pt = gpd.GeoSeries([Point(joined.at[i, "longitude"], joined.at[i, "latitude"])],
                                   crs=counties.crs).to_crs(3083).iloc[0]
                j = proj.distance(pt).idxmin()
                if proj.distance(pt).min() < 5000:             # within 5 km of a Texas county
                    joined.at[i, "county_code"] = str(int(counties.at[j, "county_code"])).zfill(5)
                    joined.at[i, "county_name"] = counties.at[j, "county_name"]

        n_matched = (joined["county_code"] != "").sum()
        print(f"  ✓ County join: {n_matched}/{len(joined)} stations matched")
        return pd.DataFrame(joined)
    except Exception as e:
        print(f"  ⚠  County join failed ({e}) — county_code left blank")
        return df

# NWS API
NWS_API_BASE  = "https://api.water.noaa.gov/nwps/v1"
REQUEST_DELAY = 0.3   # Be polite to NWS servers

STAGE_COLS = ["action_stage", "minor_stage", "moderate_stage", "major_stage"]

# Fallback thresholds are fit only on readings before this instant. The
# range rule anchors on a gauge's record max, and a max falling inside
# script 13's chronological test period would carry that period's biggest
# flood into both the features and the labels the model is scored on.
# Deliberately a constant rather than read from script 13: that cutoff is
# derived from the sampled dataset and shifts between builds (2023-11-18
# 13:00 for v4, 2023-11-17 15:00 for v5), so pinning a date is what keeps
# this side of the split stable. Note v5's cutoff landed 9 hours BEFORE this
# constant — checked directly rather than assumed: 0 of 363 fallback gauges
# have their fit-window max inside that 9-hour overlap, so no threshold
# carries test-period information. Re-check if the cutoff moves much
# earlier, or just move this date back.
THRESHOLD_FIT_END = pd.Timestamp("2023-11-18", tz="UTC")
MIN_FIT_HOURS     = 8766   # one year of hourly readings

# Calibrated positions are scaled by this before use. Median-unbiased stage
# estimates are not label-unbiased: an estimate too high misses every hour
# of a flood, and long records whose max is a once-in-decades flood push
# estimates high. At 1.0 the estimates caught only ~28% of real HIGH+ hours.
# 0.9 maximizes HIGH+ F1 on a tuning window entirely before the test cutoff
# (fit < 2019, tune 2019 → THRESHOLD_FIT_END), doubling recall to ~0.63 for
# a small precision cost; 0.8 trades to recall ~0.77 at ~4x the false-alarm
# tail. scripts/26_validate_fallback_stages.py reproduces the whole curve.
RANGE_SCALE = 0.9

# Gauges whose pre-cutoff record is shorter than MIN_FIT_HOURS fall back to
# their full record and get this source instead, so every backtest breaks
# them out separately — their thresholds have seen the test period.
SOURCE_CALIBRATED        = "calibrated"
SOURCE_CALIBRATED_RECENT = "calibrated_recent"

# Map NWS 4-class to our 5-class system
# NWS: action → minor → moderate → major
# Ours: NONE → LOW → MODERATE → HIGH → CRITICAL
# action stage = watch level (LOW); major = CRITICAL
NWS_STAGE_MAP = {
    "action":   "LOW",        # Action stage = elevated attention (LOW)
    "minor":    "MODERATE",   # Minor flood stage = notable flooding
    "moderate": "HIGH",       # Moderate flood = significant event
    "major":    "CRITICAL",   # Major flood = emergency level
}


# ─── HTTP Session ─────────────────────────────────────────────────────────────

def make_session() -> requests.Session:
    session = requests.Session()
    retry   = Retry(total=3, backoff_factor=1.0, status_forcelist=[429, 500, 502, 503, 504])
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.mount("http://",  HTTPAdapter(max_retries=retry))
    session.headers.update({
        "User-Agent": "TX-FloodForecast-Research/1.0 (mr.aadi.soni@gmail.com)",
        "Accept": "application/json",
    })
    return session


# ─── NWS AHPS Stages ─────────────────────────────────────────────────────────

def fetch_nws_stages_for_state(session: requests.Session) -> Optional[pd.DataFrame]:
    """
    Fetch Texas gauge flood stages from NWS NWPS API.

    Two API quirks drove earlier failures here:
      1. GET /gauges ignores the `state` query param — it always returns the
         full ~12.7k-gauge national list, so state has to be filtered client-side
         on each gauge's `state.abbreviation`.
      2. The list endpoint's gauge objects have no flood-stage data at all —
         thresholds only live on the per-gauge detail endpoint
         GET /gauges/{lid}, under flood.categories.{action,minor,moderate,major}.stage
         (feet), with -9999 as NWS's "not set" sentinel.
    So: pull the full list once, filter to TX, then fetch the detail endpoint
    per TX gauge to get real thresholds.
    """
    print("  Querying NWS NWPS API for Texas gauge flood stages...")

    all_gauges = None
    for attempt in range(3):
        try:
            resp = session.get(f"{NWS_API_BASE}/gauges", timeout=120)
            resp.raise_for_status()
            all_gauges = resp.json().get("gauges", [])
            break
        except requests.exceptions.RequestException as e:
            print(f"    ⚠  Attempt {attempt + 1}/3 failed ({e})"
                  + ("" if attempt == 2 else ", retrying..."))
            time.sleep(3)

    if not all_gauges:
        print("    ⚠  NWS API unavailable — will use quantile thresholds for all stations")
        return None

    tx_gauges = [g for g in all_gauges if g.get("state", {}).get("abbreviation") == "TX"]
    print(f"    Got {len(all_gauges)} NWS gauges nationwide, {len(tx_gauges)} in Texas")
    print(f"    Fetching per-gauge flood stage detail ({len(tx_gauges)} requests)...")

    records = []
    for i, g in enumerate(tx_gauges, start=1):
        lid = g.get("lid", "")
        if not lid:
            continue
        try:
            resp = session.get(f"{NWS_API_BASE}/gauges/{lid}", timeout=30)
            resp.raise_for_status()
            detail = resp.json()
        except requests.exceptions.RequestException:
            continue
        finally:
            time.sleep(REQUEST_DELAY)

        categories = (detail.get("flood") or {}).get("categories") or {}
        action   = _safe_float((categories.get("action")   or {}).get("stage"))
        minor    = _safe_float((categories.get("minor")    or {}).get("stage"))
        moderate = _safe_float((categories.get("moderate") or {}).get("stage"))
        major    = _safe_float((categories.get("major")    or {}).get("stage"))

        if minor is None and major is None:
            continue  # nothing usable for this gauge

        usgs_id = str(detail.get("usgsId") or g.get("usgsId") or "").strip()

        records.append({
            "nws_lid":        lid,
            "usgs_id":        usgs_id,
            "latitude":       _safe_coord(detail.get("latitude") or g.get("latitude")),
            "longitude":      _safe_coord(detail.get("longitude") or g.get("longitude")),
            "action_stage":   action,
            "minor_stage":    minor,
            "moderate_stage": moderate,
            "major_stage":    major,
            "station_name":   detail.get("name", g.get("name", "")),
        })

        if i % 100 == 0:
            print(f"    ...{i}/{len(tx_gauges)} gauges checked, {len(records)} with usable stages")

    df = pd.DataFrame(records)
    print(f"    {len(df)} NWS gauges with real flood stages defined")
    return df


def _safe_float(val) -> Optional[float]:
    """For flood-stage heights, which are always positive; -9999 etc. -> None."""
    if val is None:
        return None
    try:
        f = float(val)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _safe_coord(val) -> Optional[float]:
    """For lat/lon, which can be negative (Texas longitudes are ~ -93 to -106)."""
    if val is None:
        return None
    try:
        f = float(val)
        return f if -180 <= f <= 180 else None
    except (TypeError, ValueError):
        return None


def match_nws_to_usgs(nws_df: pd.DataFrame, stations_df: pd.DataFrame) -> dict:
    """
    Match NWS gauge records to USGS station IDs.
    Uses:
      1. Direct USGS ID if NWS provides it
      2. Spatial proximity (nearest station within 0.05° lat/lon ≈ 3.5 miles)
    Returns: {usgs_station_id: {action, minor, moderate, major}}
    """
    result = {}
    n_rejected = [0]  # mutable cell, incremented inside the loop below
    # stations_df["station_id"] comes from _station_index.csv read without an
    # explicit dtype, so pandas infers it numeric and strips leading zeros
    # (e.g. "07227420" -> "7227420") — normalize the NWS usgsId (which keeps
    # its full zero-padded USGS site number) the same way before comparing.
    known_ids = set(stations_df["station_id"].values)

    for _, nws in nws_df.iterrows():
        usgs_id = str(nws.get("usgs_id", "")).strip().lstrip("0") or str(nws.get("usgs_id", "")).strip()

        # Try direct match
        if usgs_id and usgs_id in known_ids:
            result[usgs_id] = {
                "action_stage":   nws["action_stage"],
                "minor_stage":    nws["minor_stage"],
                "moderate_stage": nws["moderate_stage"],
                "major_stage":    nws["major_stage"],
                "source":         "nws",
            }
            continue

        # Try spatial match
        if pd.notna(nws["latitude"]) and pd.notna(nws["longitude"]) and \
           "latitude" in stations_df.columns and "longitude" in stations_df.columns:
            dists = np.sqrt(
                (stations_df["latitude"]  - nws["latitude"])**2 +
                (stations_df["longitude"] - nws["longitude"])**2
            )
            nearest_idx = dists.idxmin()
            if dists[nearest_idx] < 0.05:  # ~3.5 miles
                sid = stations_df.loc[nearest_idx, "station_id"]
                if sid not in result:  # Don't overwrite direct match
                    major = nws["major_stage"]
                    if _spatial_match_is_plausible(sid, major):
                        result[sid] = {
                            "action_stage":   nws["action_stage"],
                            "minor_stage":    nws["minor_stage"],
                            "moderate_stage": nws["moderate_stage"],
                            "major_stage":    major,
                            "source":         "nws_spatial",
                        }
                    else:
                        n_rejected[0] += 1

    print(f"  Matched {len(result)} USGS stations to NWS flood stages "
          f"({n_rejected[0]} spatial candidates rejected as implausible)")
    return result


def _spatial_match_is_plausible(station_id: str, major_stage) -> bool:
    """
    Nearest-NWS-gauge-by-lat/lon matching has no guarantee the matched gauge
    shares the same measurement datum as our USGS station — e.g. one station
    (08045550) matched to thresholds of 594-599ft while every comparable
    station nearby sits in the 0-35ft range, because the matched NWS gauge
    evidently reports elevation (NGVD/NAVD) rather than local stage. Comparing
    the matched major_stage against this station's own historical max height
    catches datum mismatches like that before they turn into severity labels
    that are either always-NONE or always-CRITICAL regardless of real
    conditions. Backtest evidence: nws_spatial-sourced stations scored
    catastrophically (HIGH F1 = 0.118) before this check existed, vs. 0.9+
    for direct nws matches.
    """
    if major_stage is None or (isinstance(major_stage, float) and np.isnan(major_stage)):
        return False
    try:
        pq_path = iv_path(station_id)
        if pq_path is None:
            return True  # no data to check against — allow it through
        heights = pd.read_parquet(pq_path, columns=["gage_height_ft"])["gage_height_ft"].dropna()
        heights = heights[(heights > -900000) & (heights.abs() <= 200)]
        if len(heights) < 100:
            return True
        station_max = float(heights.max())
        if station_max <= 0:
            return True
        ratio = major_stage / station_max
        return 0.2 <= ratio <= 5.0
    except Exception:
        return True  # fail open — don't let a read error silently drop a station


# ─── NWS-Calibrated Fallback Stages ──────────────────────────────────────────

def iv_path(station_id: str) -> Optional[Path]:
    """
    The IV parquet for a station ID that may have lost its leading zero.
    _station_index.csv is read with inferred dtypes, so "07227420" arrives
    as "7227420" and "0810464660" as "810464660". zfill(8) restores only the
    first: before this helper, the five 10-digit gauges looked like they had
    no data and silently got the generic 5/10/15/20 ft "default" thresholds
    — against everyday levels above 20 ft, i.e. permanently CRITICAL.
    """
    for cand in (station_id, station_id.zfill(8), "0" + station_id):
        p = IV_DIR / f"{cand}.parquet"
        if p.exists():
            return p
    return None


def load_fit_heights(station_id: str) -> Optional[tuple]:
    """
    (heights, used_full_record) for fitting fallback thresholds: positive
    readings before THRESHOLD_FIT_END, or the full record when there's less
    than a year of those. None if the gauge has no usable data.
    """
    pq_path = iv_path(station_id)
    if pq_path is None:
        return None

    try:
        df = pd.read_parquet(pq_path, columns=["datetime", "gage_height_ft"]).dropna()
        df = df[df["gage_height_ft"] > 0]
        if len(df) < 100:
            return None
        before = df[pd.to_datetime(df["datetime"], utc=True) < THRESHOLD_FIT_END]
    except Exception:
        return None

    if len(before) >= MIN_FIT_HOURS:
        return before["gage_height_ft"].to_numpy(), False
    return df["gage_height_ft"].to_numpy(), True


# How many NWS gauges a fallback station borrows its stage positions from,
# and how far it will reach for them. Chosen by bake-off (scripts/40): the
# gain over a single global vector holds across k=6..24 and 200..500 km, and
# k=16/400 km was the best of them. Below ~5 usable neighbours the regional
# median is noisier than the global one, so it falls back.
# A gauge whose own record sits at/above its moderate stage more often than
# this has stages placed too low to mean anything. See the guard in
# compute_fallback_stages.
MAX_FRACTION_ABOVE_MODERATE = 0.01

REGIONAL_K       = 16
REGIONAL_MAX_KM  = 400.0
REGIONAL_MIN     = 5


class RangePositions:
    """
    Where real NWS stages sit inside their own gauge's record.

    Carries the per-gauge matrix, not just its median, so a fallback station
    can borrow from its *neighbours* instead of from all of Texas. A flashy
    Hill Country creek and a wide coastal river do not share a relationship
    between record statistics and flood stage, and scripts/40 measured what
    assuming they do costs: HIGH+ F1 0.386 global against 0.461 regional,
    almost all of it precision (0.292 -> 0.401).
    """

    def __init__(self, global_, per_gauge, gauge_ids):
        self.global_ = global_
        self.per_gauge = per_gauge
        self.gauge_ids = gauge_ids
        self.coords = {}

    def attach_coords(self, coords: dict) -> None:
        self.coords = coords

    def for_station(self, station_id: str, lat, lon) -> np.ndarray:
        """Median position vector of the nearest calibrated NWS gauges."""
        if not self.coords or lat is None or lon is None or pd.isna(lat) or pd.isna(lon):
            return self.global_
        pts, rows = [], []
        for i, sid in enumerate(self.gauge_ids):
            c = self.coords.get(sid)
            if c is None or pd.isna(c[0]) or pd.isna(c[1]):
                continue
            pts.append(c)
            rows.append(i)
        if len(pts) < REGIONAL_MIN:
            return self.global_
        arr = np.asarray(pts, dtype=float)
        d = np.hypot((arr[:, 0] - lat) * 111.0,
                     (arr[:, 1] - lon) * 111.0 * np.cos(np.radians(float(lat))))
        order = np.argsort(d)[:REGIONAL_K]
        order = order[d[order] <= REGIONAL_MAX_KM]
        if len(order) < REGIONAL_MIN:
            return self.global_
        return np.median(self.per_gauge[[rows[i] for i in order]], axis=0)


def calibrate_range_positions(nws_dict: dict) -> "RangePositions":
    """
    Where real NWS stages sit within their own gauge's record, as
    (stage - median) / (max - median), one median position per stage.

    Measured on direct-matched NWS gauges only (nws_spatial matches can be
    on a different datum), with monotone stages and a full year of history
    before THRESHOLD_FIT_END — the same window fallback stations are fit on,
    so the positions transfer. On the 2026-07 stage set, 307 gauges gave
    action 0.541 / minor 0.717 / moderate 0.896 / major 1.068: real major
    flood stage typically sits just above the highest reading on record.
    RANGE_SCALE is applied on top of these, in compute_fallback_stages.
    """
    positions = []
    used_ids = []
    for sid, st in nws_dict.items():
        if st.get("source") != "nws":
            continue
        stages = np.array([st.get(c) for c in STAGE_COLS], dtype=float)
        if np.isnan(stages).any() or (np.diff(stages) < 0).any():
            continue
        fit = load_fit_heights(sid)
        if fit is None or fit[1]:
            continue
        heights = fit[0]
        p50, hmax = float(np.median(heights)), float(heights.max())
        if hmax - p50 <= 0:
            continue
        positions.append((stages - p50) / (hmax - p50))
        used_ids.append(sid)

    if len(positions) < 30:
        raise RuntimeError(
            f"Only {len(positions)} NWS gauges usable for calibration — too few to "
            "trust. Is the drive mounted and data/raw/usgs_iv populated?")
    result = np.median(np.vstack(positions), axis=0)
    print(f"  Calibrated on {len(positions)} NWS gauges: " + "  ".join(
        f"{c.split('_')[0]}={p:.3f}" for c, p in zip(STAGE_COLS, result)))
    return RangePositions(global_=result,
                          per_gauge=np.vstack(positions),
                          gauge_ids=list(used_ids))


def compute_fallback_stages(station_id: str, positions, lat=None, lon=None) -> Optional[dict]:
    """
    Estimated thresholds for a gauge without official NWS stages, placed at
    the calibrated `positions` within its own record. None if no data.

    `positions` may be a plain vector (the old global behaviour, still used by
    tests and by scripts/26's leave-one-out harness) or a RangePositions, in
    which case the gauge borrows from its nearest calibrated NWS neighbours.
    """
    fit = load_fit_heights(station_id)
    if fit is None:
        return None
    heights, used_full_record = fit

    q60 = float(np.percentile(heights, 60))
    q95 = float(np.percentile(heights, 95))

    # A handful of stations have a heavily discretized/plateaued reading
    # history (e.g. a sensor parked at one value for most of its record)
    # where q60 through q95 collapse to (near) the same number. That makes
    # "major_stage" == the station's everyday reading, so height >= major
    # is true essentially always — a live gauge sitting at its completely
    # normal level gets misreported as CRITICAL.
    #
    # Cutoff is intentionally tight (0.05ft ~ half an inch): a broad sample
    # of quantile-sourced stations showed a continuous spread distribution
    # from 0 up past a foot, and only the near-zero end (~8/800 stations)
    # is genuinely degenerate rather than just a legitimately low-variance
    # small creek — a loose cutoff (e.g. 0.5ft) swept ~70 fine stations'
    # real thresholds into this fallback along with the actually-broken ones.
    #
    # The universal (5/10/15/20ft) default doesn't help here either: a
    # station like 07332605 sits at a genuine ~22.6ft baseline its entire
    # recorded history (max ever seen: 23.8ft) — a fixed absolute default
    # would misclassify its everyday, completely normal level as CRITICAL
    # just as badly as the degenerate quantile did, since the "default" was
    # only ever calibrated for small streams starting near 0ft. Anchor to
    # this station's own observed baseline/spread instead, so thresholds
    # scale to whatever elevation or datum this particular gauge uses.
    if (q95 - q60) < 0.05:
        baseline = float(np.median(heights))
        # Backtest evidence: an earlier version of this fallback used
        # max(std, 0.1), which for a truly flat station (std ~0.08-0.1,
        # its entire recorded history spanning under 1.2ft) produced an
        # action-to-major spread of only ~1.2ft — tight enough that
        # ordinary measurement noise crosses it, producing labels that
        # are closer to random than real. HIGH-class F1 for this fallback
        # dropped from 0.839 to 0.688 after that version shipped. A
        # degenerate station's std isn't a meaningful signal of real
        # variability in the first place (that's exactly what makes it
        # degenerate) — floor at 1.0 instead of 0.1 (10x wider), landing
        # near real NWS stations' actual median spread (~10ft) rather
        # than quantile stations' tighter typical spread (~1.5ft), since
        # we have zero evidence this station's true flood behavior looks
        # like either and a wider band is the more conservative failure
        # mode (fewer false elevated-severity calls on ordinary noise).
        spread   = max(float(heights.std()), 1.0)
        return {
            "action_stage":   round(baseline + spread * 3,  2),
            "minor_stage":    round(baseline + spread * 6,  2),
            "moderate_stage": round(baseline + spread * 10, 2),
            "major_stage":    round(baseline + spread * 15, 2),
            "source":         "default_degenerate_quantile",
        }

    p50  = float(np.median(heights))
    hmax = float(heights.max())
    pos = (positions.for_station(station_id, lat, lon)
           if isinstance(positions, RangePositions) else positions)
    vals = [p50 + RANGE_SCALE * p * (hmax - p50) for p in pos]

    # Plausibility guard. Moderate flooding is by definition rare, so a stage
    # set that the gauge's own record sits above for more than a per cent of
    # its life is mis-placed, whatever produced it. Measured across the 358
    # estimated gauges the median sits above moderate 0.05% of the time — but
    # the tail reaches 27%, i.e. a gauge that would read HIGH for a quarter of
    # its existence. That tail predates regional borrowing (27 gauges before,
    # 36 after), so this is a standing defect rather than a regression.
    #
    # The correction is a shift, not a rescale: the band WIDTH comes from the
    # NWS-calibrated positions and is the part worth keeping, while its
    # placement is what the record got wrong. Move the whole ladder up until
    # moderate sits at the 99th percentile, preserving spacing and monotonicity.
    frac_above_moderate = float((heights >= vals[2]).mean())
    if frac_above_moderate > MAX_FRACTION_ABOVE_MODERATE:
        target = float(np.percentile(heights, 100 * (1 - MAX_FRACTION_ABOVE_MODERATE)))
        shift = target - vals[2]
        if shift > 0:
            vals = [v + shift for v in vals]

    # The same guard in the other direction. Regional positions are wider than
    # the global ones, and on a quiet record that pushed MODERATE above the
    # highest reading the gauge has ever produced — 26 gauges that could not
    # contribute a single HIGH+ example to training, and whose upper three
    # stages described water the river has never reached. Major above the
    # record max is by design (its calibrated position is 1.068); moderate
    # above it is not.
    #
    # The leave-one-out bake-off says this ceiling is free: HIGH+ F1 0.461
    # either way, with recall slightly better capped (0.541 -> 0.547). The
    # validation population is NWS gauges, which flood; the gauges this
    # protects are the quiet ones, which are underrepresented there — so the
    # bake-off could not have found this on its own.
    if vals[2] > hmax:
        vals = [v - (vals[2] - hmax) for v in vals]

    stages = {c: round(v, 2) for c, v in zip(STAGE_COLS, vals)}
    stages["source"] = SOURCE_CALIBRATED_RECENT if used_full_record else SOURCE_CALIBRATED
    return stages


# ─── Severity Classification Logic ───────────────────────────────────────────

def gage_height_to_severity(height: float, stages: dict) -> str:
    """
    Map a gage height reading to a severity class given stage thresholds.

    Classes (matching NOAA AHPS terminology + our extension):
      NONE:     below action stage (normal flow)
      LOW:      action stage → minor flood stage (watch)
      MODERATE: minor → moderate flood stage (advisory)
      HIGH:     moderate → major flood stage (warning)
      CRITICAL: above major flood stage (emergency)
    """
    major    = stages.get("major_stage")
    moderate = stages.get("moderate_stage")
    minor    = stages.get("minor_stage")
    action   = stages.get("action_stage")

    if major    is not None and height >= major:    return "CRITICAL"
    if moderate is not None and height >= moderate: return "HIGH"
    if minor    is not None and height >= minor:    return "MODERATE"
    if action   is not None and height >= action:   return "LOW"
    return "NONE"


def depth_above_action_stage(height: float, stages: dict) -> float:
    """
    Depth above action stage in feet. Negative = below action stage.
    This is what the model should predict (interpretable for emergency managers).
    """
    action = stages.get("action_stage", 0.0) or 0.0
    return round(height - action, 3)


# ─── Main ─────────────────────────────────────────────────────────────────────

def load_existing_nws_stages() -> dict:
    """
    NWS rows from the current flood_stages.csv, keyed like match_nws_to_usgs.
    --fallback-only uses these instead of refetching, so recomputing the
    estimates can't also silently shift official stages (NWS revises them)
    and confound any before/after comparison.
    """
    if not OUTPUT_FILE.exists():
        print(f"✗ {OUTPUT_FILE} not found — --fallback-only needs a previous full run.")
        sys.exit(1)
    prev = pd.read_csv(OUTPUT_FILE, dtype={"station_id": str})
    prev = prev[prev["source"].isin(["nws", "nws_spatial"])]
    return {
        r["station_id"].strip(): {**{c: r[c] for c in STAGE_COLS}, "source": r["source"]}
        for _, r in prev.iterrows()
    }


def run():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fallback-only", action="store_true",
                        help="Keep the NWS rows already in flood_stages.csv and only "
                             "recompute stations without official stages")
    args = parser.parse_args()
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)

    print("=" * 70)
    print("FLOOD SEVERITY THRESHOLDS — NWS AHPS + NWS-Calibrated Fallback")
    print("=" * 70)
    print()

    # Load station metadata
    index_path = IV_DIR / "_station_index.csv"
    if index_path.exists():
        stations_df = pd.read_csv(index_path)
        stations_df["station_id"] = stations_df["station_id"].astype(str).str.strip()
        print(f"Loaded {len(stations_df)} stations from IV index")
    else:
        # Fall back to peak flow station list
        peak_path = Path("data/raw/usgs_peak_flows_texas.csv")
        if peak_path.exists():
            peaks = pd.read_csv(peak_path)
            stations_df = peaks[["station_id", "station_name", "latitude", "longitude"]].drop_duplicates()
            stations_df["station_id"] = stations_df["station_id"].astype(str).str.strip()
            print(f"Loaded {len(stations_df)} stations from peak flow data")
        else:
            print("✗ No station data found. Run script 10 first.")
            sys.exit(1)

    # ── Step 1: NWS AHPS official stages ────────────────────────
    nws_dict = {}
    if args.fallback_only:
        print("\n[1/3] Reusing NWS stages from the existing flood_stages.csv...")
        nws_dict = load_existing_nws_stages()
        print(f"  {len(nws_dict)} stations with NWS stages")
    else:
        print("\n[1/3] Fetching NWS AHPS official flood stages...")
        session = make_session()
        try:
            nws_df = fetch_nws_stages_for_state(session)
            if nws_df is not None and len(nws_df) > 0:
                nws_dict = match_nws_to_usgs(nws_df, stations_df)
        except Exception as e:
            print(f"  ⚠  NWS fetch failed: {e}")

    # ── Step 2: NWS-calibrated estimates for remaining stations ──
    print(f"\n[2/3] Calibrating fallback thresholds against NWS stages "
          f"(fit on readings before {THRESHOLD_FIT_END.date()})...")
    positions = calibrate_range_positions(nws_dict)
    if isinstance(positions, RangePositions):
        positions.attach_coords({
            str(r["station_id"]).strip(): (r.get("latitude"), r.get("longitude"))
            for _, r in stations_df.iterrows()
        })
        print(f"  Regional borrowing: nearest {REGIONAL_K} NWS gauges within "
              f"{REGIONAL_MAX_KM:.0f} km (scripts/40: HIGH+ F1 0.386 -> 0.461)")
    n_nws = len(nws_dict)
    n_quantile = 0
    n_no_data  = 0

    stage_records = []

    for _, row in stations_df.iterrows():
        sid = str(row["station_id"]).strip()

        if sid in nws_dict:
            stages = nws_dict[sid]
        else:
            stages = compute_fallback_stages(
                sid, positions, row.get("latitude"), row.get("longitude"))
            if stages is not None:
                n_quantile += 1
            else:
                # No IV data available — use Texas state-wide defaults
                # These are based on analysis of TX gauges and are conservative
                stages = {
                    "action_stage":   5.0,    # feet — typical for small TX stream
                    "minor_stage":    10.0,
                    "moderate_stage": 15.0,
                    "major_stage":    20.0,
                    "source":         "default",
                }
                n_no_data += 1

        # Compute our 5 severity boundary thresholds
        # These are the gage heights AT which severity changes
        stage_records.append({
            "station_id":      sid,
            "station_name":    row.get("station_name", ""),
            "latitude":        row.get("latitude"),
            "longitude":       row.get("longitude"),

            # NWS-style 4-stage threshold
            "action_stage":    stages.get("action_stage"),
            "minor_stage":     stages.get("minor_stage"),
            "moderate_stage":  stages.get("moderate_stage"),
            "major_stage":     stages.get("major_stage"),

            # Our 5-class mapping (for reference / labeling)
            # severity_NONE:    height < action_stage
            # severity_LOW:     action <= height < minor
            # severity_MODERATE: minor <= height < moderate
            # severity_HIGH:    moderate <= height < major
            # severity_CRITICAL: height >= major
            "source": stages.get("source", "unknown"),
        })

    # ── Step 3: Save ─────────────────────────────────────────────
    print(f"\n[3/3] Saving flood stage thresholds...")
    out_df = pd.DataFrame(stage_records)
    out_df = assign_counties(out_df)
    out_df.to_csv(OUTPUT_FILE, index=False)

    # Summary stats
    print(f"\n{'=' * 70}")
    print(f"✓ FLOOD STAGES COMPLETE — {len(out_df)} stations")
    print(f"{'=' * 70}")
    print(f"  NWS AHPS official:  {n_nws} stations")
    print(f"  Estimated from IV:  {n_quantile} stations")
    for src, n in out_df["source"].value_counts().items():
        print(f"    {src:28s} {n}")
    print(f"  Default fallback:   {n_no_data} stations")
    print(f"  Output: {OUTPUT_FILE}")

    # Sample output
    nws_examples = out_df[out_df["source"].isin(["nws", "nws_spatial"])].head(5)
    if len(nws_examples) > 0:
        print(f"\n  Sample NWS-sourced stages:")
        for _, r in nws_examples.iterrows():
            print(f"    {r['station_id']:12s}  action={r['action_stage']}ft  "
                  f"minor={r['minor_stage']}ft  major={r['major_stage']}ft")

    print(f"\nNext step: python3 scripts/12_build_forecast_dataset.py")


if __name__ == "__main__":
    run()
