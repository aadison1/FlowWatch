#!/usr/bin/env python3
"""
Build the upstream/downstream river network for Texas USGS gauge stations.

Uses the USGS Network Linked Data Index (NLDI) API to trace which gauge
stations sit upstream of each of our monitored gauges, and how far apart
they are along the river network.

Why this matters:
  If a gauge upstream spikes, the downstream gauge WILL flood — we just
  need to know how many hours later. This lets the model "see around the
  corner" and issue earlier warnings than any single-station model can.

What we build:
  For each USGS station we have IV data for:
    - List of upstream USGS stations (within 500 km river-distance)
    - Straight-line distance (km) between each pair
    - Estimated flow travel time (hours) — rough, based on 3 km/h river velocity

Output:
  data/raw/nhd/upstream_pairs.json
    {
      "08158000": [
        {"upstream_id": "08155200", "distance_km": 87.3, "travel_time_h": 29},
        ...
      ],
      ...
    }
  data/raw/nhd/upstream_pairs.csv   (flat version for easy pandas loading)
    columns: [station_id, upstream_id, distance_km, travel_time_h]
  data/raw/nhd/station_basin_info.json
    For each station: drainage_area, main_stem info from NLDI

Usage:
  python3 scripts/16_build_river_network.py
  python3 scripts/16_build_river_network.py --max-distance 300  # km upstream
  python3 scripts/16_build_river_network.py --test

Run from project root. Requires internet access.
Resumable — skips stations already processed.
"""

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Optional

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ─── Config ──────────────────────────────────────────────────────────────────

NHD_DIR  = Path("data/raw/nhd")
NHD_DIR.mkdir(parents=True, exist_ok=True)

IV_INDEX = Path("data/raw/usgs_iv/_station_index.csv")

PAIRS_JSON = NHD_DIR / "upstream_pairs.json"
PAIRS_CSV  = NHD_DIR / "upstream_pairs.csv"
BASIN_JSON = NHD_DIR / "station_basin_info.json"

# NLDI API - USGS Network Linked Data Index
NLDI_BASE = "https://api.water.usgs.gov/nldi/linked-data"

DEFAULT_MAX_DISTANCE_KM = 500   # Trace upstream this far (river distance)
REQUEST_DELAY           = 0.4   # Be polite to USGS NLDI
TIMEOUT_SECONDS         = 60

# Approximate river flow velocity for travel time estimation.
# Texas rivers average ~2-5 km/h. We use 3 km/h as a conservative middle.
FLOW_VELOCITY_KM_H = 3.0

# ─── HTTP Session ─────────────────────────────────────────────────────────────

def make_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.headers.update({
        "User-Agent": "TX-FloodForecast-Research/1.0 (mr.aadi.soni@gmail.com)",
        "Accept": "application/json",
    })
    return session


# ─── NLDI Queries ─────────────────────────────────────────────────────────────

def get_upstream_sites(
    station_id: str,
    max_distance_km: int,
    session: requests.Session,
) -> Optional[list]:
    """
    Query NLDI for all USGS gauge sites upstream of this station.
    Returns list of dicts with upstream site IDs and locations.
    """
    time.sleep(REQUEST_DELAY)

    url = (f"{NLDI_BASE}/nwissite/USGS-{station_id.zfill(8)}"
           f"/navigation/UM/nwissite")
    params = {"distance": max_distance_km}

    try:
        resp = session.get(url, params=params, timeout=TIMEOUT_SECONDS)
        if resp.status_code == 404:
            # Station not in NLDI (not uncommon for smaller gauges)
            return []
        resp.raise_for_status()
        data = resp.json()
    except requests.exceptions.Timeout:
        print(f"    ⚠  {station_id}: NLDI timeout")
        return None
    except Exception as e:
        print(f"    ⚠  {station_id}: {e}")
        return None

    sites = []
    for feature in data.get("features", []):
        props = feature.get("properties", {})
        geom  = feature.get("geometry",   {})
        coords = geom.get("coordinates", [None, None])

        site_id = props.get("identifier", "")
        # NLDI returns "USGS-08158000" format — strip prefix and leading zeros
        # to match the format in our _station_index.csv (e.g. "8158000" not "08158000")
        if site_id.startswith("USGS-"):
            site_id = site_id[5:]
        site_id = site_id.lstrip("0") or site_id
        if not site_id or site_id == station_id:
            continue

        sites.append({
            "upstream_id": site_id,
            "name":        props.get("name", ""),
            "longitude":   coords[0],
            "latitude":    coords[1],
        })

    return sites


def get_station_basin_info(
    station_id: str,
    session: requests.Session,
) -> Optional[dict]:
    """Query NLDI for basin/catchment information for this station."""
    time.sleep(REQUEST_DELAY)

    url = f"{NLDI_BASE}/nwissite/USGS-{station_id.zfill(8)}"
    try:
        resp = session.get(url, timeout=TIMEOUT_SECONDS)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return None

    features = data.get("features", [])
    if not features:
        return None

    props = features[0].get("properties", {})
    geom  = features[0].get("geometry",   {})
    coords = geom.get("coordinates", [None, None])

    return {
        "station_id":       station_id,
        "nldi_name":        props.get("name", ""),
        "longitude":        coords[0],
        "latitude":         coords[1],
        "comid":            props.get("comid"),
        "reachcode":        props.get("reachcode"),
    }


# ─── Distance + Travel Time ───────────────────────────────────────────────────

def haversine_km(lat1, lon1, lat2, lon2) -> float:
    """Straight-line distance in km."""
    if None in (lat1, lon1, lat2, lon2):
        return float("nan")
    R = 6371.0
    φ1, φ2 = math.radians(lat1), math.radians(lat2)
    dφ = math.radians(lat2 - lat1)
    dλ = math.radians(lon2 - lon1)
    a = math.sin(dφ/2)**2 + math.cos(φ1)*math.cos(φ2)*math.sin(dλ/2)**2
    return R * 2 * math.asin(math.sqrt(a))


def estimate_travel_hours(distance_km: float) -> int:
    """
    Rough travel time in hours based on straight-line distance.
    River path is typically 1.3–1.6x straight-line distance.
    We use 1.4x multiplier + 3 km/h velocity.
    """
    river_km = distance_km * 1.4
    return max(1, round(river_km / FLOW_VELOCITY_KM_H))


# ─── Main Network Builder ─────────────────────────────────────────────────────

def build_network(
    our_stations: set,
    usgs_df: pd.DataFrame,
    max_distance_km: int,
    session: requests.Session,
) -> tuple:
    """
    For each station we have data for, query NLDI for upstream sites.
    Returns (pairs_dict, basin_dict).
    """
    # Load progress if resuming
    pairs_dict = {}
    basin_dict = {}
    processed  = set()

    if PAIRS_JSON.exists():
        try:
            pairs_dict = json.loads(PAIRS_JSON.read_text())
            processed  = set(pairs_dict.keys())
            print(f"  Resuming — {len(processed)} stations already processed")
        except Exception:
            pass

    if BASIN_JSON.exists():
        try:
            basin_dict = json.loads(BASIN_JSON.read_text())
        except Exception:
            pass

    # Build lat/lon lookup for our stations
    coord_lookup = {}
    for _, row in usgs_df.iterrows():
        sid = str(row["station_id"]).strip()
        lat = row.get("latitude")
        lon = row.get("longitude")
        if pd.notna(lat) and pd.notna(lon):
            coord_lookup[sid] = (float(lat), float(lon))

    todo = sorted(our_stations - processed)
    print(f"  Stations to process: {len(todo)}")

    done = skipped = errors = 0

    for i, station_id in enumerate(todo, 1):
        if i % 50 == 0 or i <= 5:
            print(f"  [{i}/{len(todo)}] {station_id} — "
                  f"{done} paired, {skipped} not in NLDI, {errors} errors")

        # Get basin info
        basin_info = get_station_basin_info(station_id, session)
        if basin_info:
            basin_dict[station_id] = basin_info

        # Get upstream sites
        upstream_sites = get_upstream_sites(station_id, max_distance_km, session)

        if upstream_sites is None:
            # API error — skip but don't mark as processed so we can retry
            errors += 1
            continue

        if len(upstream_sites) == 0:
            # Station not in NLDI or has no upstream gauges
            pairs_dict[station_id] = []
            skipped += 1
        else:
            # Only keep upstream stations we also have IV data for
            our_lat, our_lon = coord_lookup.get(station_id, (None, None))

            pairs = []
            for site in upstream_sites:
                up_id = site["upstream_id"]
                if up_id not in our_stations:
                    continue  # we don't have data for this upstream gauge

                up_lat = site.get("latitude")
                up_lon = site.get("longitude")

                if up_lat is None or up_lon is None:
                    up_coords = coord_lookup.get(up_id)
                    if up_coords:
                        up_lat, up_lon = up_coords

                dist_km = haversine_km(our_lat, our_lon, up_lat, up_lon) \
                          if (our_lat and up_lat) else float("nan")

                pairs.append({
                    "upstream_id":    up_id,
                    "distance_km":    round(dist_km, 1) if not math.isnan(dist_km) else None,
                    "travel_time_h":  estimate_travel_hours(dist_km) if not math.isnan(dist_km) else None,
                    "upstream_name":  site.get("name", ""),
                })

            # Sort by distance (nearest first)
            pairs.sort(key=lambda x: x["distance_km"] or 9999)
            pairs_dict[station_id] = pairs
            done += 1

        # Save progress after every 25 stations
        if (i % 25 == 0) or (i == len(todo)):
            PAIRS_JSON.write_text(json.dumps(pairs_dict, indent=2))
            BASIN_JSON.write_text(json.dumps(basin_dict, indent=2))

    return pairs_dict, basin_dict


# ─── Quick Test ───────────────────────────────────────────────────────────────

def quick_test(session: requests.Session) -> bool:
    """Test NLDI API with Trinity River at Dallas (08057000) — known to have upstream gauges."""
    print("\n[TEST] NLDI API — upstream sites for 08057000 (Trinity Rv at Dallas)...")
    sites = get_upstream_sites("08057000", 500, session)
    if sites is None:
        print("  ✗ API returned error")
        return False
    if len(sites) == 0:
        print("  ✗ No upstream USGS sites found — API may be broken or endpoint changed")
        return False
    print(f"  ✓ Found {len(sites)} upstream USGS sites within 500 km")
    for s in sites[:3]:
        print(f"      {s['upstream_id']}  {s.get('name', '')[:50]}")
    return True


# ─── Main ─────────────────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(description="Build upstream river network for TX gauges")
    parser.add_argument("--max-distance", type=int, default=DEFAULT_MAX_DISTANCE_KM,
                        help=f"Max upstream river distance in km (default: {DEFAULT_MAX_DISTANCE_KM})")
    parser.add_argument("--test",         action="store_true",
                        help="Run quick API test only")
    return parser.parse_args()


def run():
    args = parse_args()

    print("=" * 70)
    print("RIVER NETWORK BUILDER — Texas Flood Forecast Project")
    print("=" * 70)
    print(f"  API:          USGS NLDI (labs.waterdata.usgs.gov)")
    print(f"  Max distance: {args.max_distance} km upstream")
    print(f"  Output:       {NHD_DIR}/")
    print()

    session = make_session()

    if not quick_test(session):
        print("\n✗ NLDI API test failed. Check internet connection.")
        sys.exit(1)

    if args.test:
        print("\n✓ API test passed.")
        return

    # Load USGS station index
    if not IV_INDEX.exists():
        print(f"✗ USGS station index not found at {IV_INDEX}")
        print("  Run script 10 first.")
        sys.exit(1)

    usgs_df = pd.read_csv(IV_INDEX)
    usgs_df["station_id"] = usgs_df["station_id"].astype(str).str.strip()
    usgs_df["latitude"]   = pd.to_numeric(usgs_df.get("latitude",  pd.Series()), errors="coerce")
    usgs_df["longitude"]  = pd.to_numeric(usgs_df.get("longitude", pd.Series()), errors="coerce")

    # Only process stations we actually have data for
    if "has_data" in usgs_df.columns:
        usgs_df = usgs_df[usgs_df["has_data"] == True].copy()
    elif "n_readings" in usgs_df.columns:
        usgs_df = usgs_df[usgs_df["n_readings"] > 0].copy()

    our_stations = set(usgs_df["station_id"].tolist())
    print(f"Processing {len(our_stations)} stations with IV data\n")

    t0 = time.time()
    pairs_dict, basin_dict = build_network(
        our_stations, usgs_df, args.max_distance, session
    )
    elapsed = time.time() - t0

    # Save final JSON
    PAIRS_JSON.write_text(json.dumps(pairs_dict, indent=2))
    BASIN_JSON.write_text(json.dumps(basin_dict, indent=2))

    # Save flat CSV version
    flat_records = []
    for station_id, pairs in pairs_dict.items():
        for pair in pairs:
            flat_records.append({
                "station_id":    station_id,
                "upstream_id":   pair["upstream_id"],
                "distance_km":   pair["distance_km"],
                "travel_time_h": pair["travel_time_h"],
            })

    pairs_csv_df = pd.DataFrame(flat_records)
    pairs_csv_df.to_csv(PAIRS_CSV, index=False)

    # Summary stats
    stations_with_pairs = sum(1 for p in pairs_dict.values() if len(p) > 0)
    total_pairs = sum(len(p) for p in pairs_dict.values())
    avg_pairs   = total_pairs / max(stations_with_pairs, 1)

    print(f"\n{'=' * 70}")
    print("✓ RIVER NETWORK COMPLETE")
    print(f"{'=' * 70}")
    print(f"  Stations processed:      {len(pairs_dict):,}")
    print(f"  Stations with upstream:  {stations_with_pairs:,}")
    print(f"  Total upstream pairs:    {total_pairs:,}")
    print(f"  Avg upstream per gauge:  {avg_pairs:.1f}")
    print(f"  Elapsed:                 {elapsed / 60:.1f} min")
    print(f"  Pairs JSON:  {PAIRS_JSON}")
    print(f"  Pairs CSV:   {PAIRS_CSV}")
    print(f"\nNext step: python3 scripts/17_download_boundaries.py")


if __name__ == "__main__":
    run()
