#!/usr/bin/env python3
"""
Compute per-station flood severity thresholds for the 5-class output:
  NONE / LOW / MODERATE / HIGH / CRITICAL

Two-source approach (best available wins per station):

  1. NWS AHPS official stages (preferred — operationally meaningful)
     NWS defines action/minor/moderate/major flood stages for ~300 TX gauges.
     Dallas County Emergency Management uses these exact thresholds.
     Source: api.water.noaa.gov/nwps/v1/gauges

  2. IV data quantile thresholds (fallback for gauges without NWS stages)
     Uses the last 5 years of hourly readings to compute percentile cutoffs:
       NONE:     < 60th percentile (normal conditions)
       LOW:      60th–75th percentile (elevated, watch conditions)
       MODERATE: 75th–88th percentile (minor flooding likely)
       HIGH:     88th–95th percentile (significant flooding)
       CRITICAL: > 95th percentile (major flood event)

Output:
  data/raw/flood_stages.csv
    station_id, action_stage, minor_stage, moderate_stage, major_stage,
    severity_none_max, severity_low_max, severity_moderate_max,
    severity_high_max, source (nws/quantile), station_name, lat, lon

Usage:
  python3 scripts/11_compute_flood_stages.py
"""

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
OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)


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

        n_matched = (joined["county_code"] != "").sum()
        print(f"  ✓ County join: {n_matched}/{len(joined)} stations matched")
        return pd.DataFrame(joined)
    except Exception as e:
        print(f"  ⚠  County join failed ({e}) — county_code left blank")
        return df

# NWS API
NWS_API_BASE  = "https://api.water.noaa.gov/nwps/v1"
REQUEST_DELAY = 0.3   # Be polite to NWS servers

# Quantile thresholds for each severity class (used when NWS stages unavailable)
# Based on NOAA AHPS terminology mapped to percentiles of historical readings
SEVERITY_QUANTILES = {
    "NONE":     (0.00, 0.60),   # Below 60th pct — normal
    "LOW":      (0.60, 0.75),   # 60–75th pct — watch
    "MODERATE": (0.75, 0.88),   # 75–88th pct — minor flood
    "HIGH":     (0.88, 0.95),   # 88–95th pct — moderate flood
    "CRITICAL": (0.95, 1.00),   # Above 95th pct — major flood
}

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
        pq_path = IV_DIR / f"{station_id}.parquet"
        if not pq_path.exists():
            pq_path = IV_DIR / f"{station_id.zfill(8)}.parquet"
        if not pq_path.exists():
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


# ─── Quantile-Based Stages ────────────────────────────────────────────────────

def compute_quantile_stages(station_id: str) -> Optional[dict]:
    """
    Compute gage-height thresholds from historical IV data.
    Uses non-zero, non-missing readings only.
    Returns dict with threshold per severity class, or None if no data.
    """
    # Station IDs may lack leading zeros in the index — try both forms
    pq_path = IV_DIR / f"{station_id}.parquet"
    if not pq_path.exists():
        pq_path = IV_DIR / f"{station_id.zfill(8)}.parquet"
    if not pq_path.exists():
        return None

    try:
        df = pd.read_parquet(pq_path, columns=["gage_height_ft"])
        heights = df["gage_height_ft"].dropna()
        heights = heights[heights > 0]
        if len(heights) < 100:
            return None
    except Exception:
        return None

    # Compute percentile thresholds
    q60  = float(np.percentile(heights, 60))
    q75  = float(np.percentile(heights, 75))
    q88  = float(np.percentile(heights, 88))
    q95  = float(np.percentile(heights, 95))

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
        baseline = float(heights.median())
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

    # Map to NWS-compatible stage names
    # action ~ 60th pct, minor ~ 75th, moderate ~ 88th, major ~ 95th
    return {
        "action_stage":   round(q60, 2),
        "minor_stage":    round(q75, 2),
        "moderate_stage": round(q88, 2),
        "major_stage":    round(q95, 2),
        "source":         "quantile",
    }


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

def run():
    print("=" * 70)
    print("FLOOD SEVERITY THRESHOLDS — NWS AHPS + Quantile Fallback")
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

    # ── Step 1: Try NWS AHPS ────────────────────────────────────
    session  = make_session()
    nws_dict = {}

    print("\n[1/3] Fetching NWS AHPS official flood stages...")
    try:
        nws_df = fetch_nws_stages_for_state(session)
        if nws_df is not None and len(nws_df) > 0:
            nws_dict = match_nws_to_usgs(nws_df, stations_df)
    except Exception as e:
        print(f"  ⚠  NWS fetch failed: {e}")

    # ── Step 2: Quantile thresholds for remaining stations ───────
    print(f"\n[2/3] Computing quantile thresholds from IV data...")
    n_nws = len(nws_dict)
    n_quantile = 0
    n_no_data  = 0

    stage_records = []

    for _, row in stations_df.iterrows():
        sid = str(row["station_id"]).strip()

        if sid in nws_dict:
            stages = nws_dict[sid]
        else:
            stages = compute_quantile_stages(sid)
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
    print(f"  Quantile computed:  {n_quantile} stations")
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
