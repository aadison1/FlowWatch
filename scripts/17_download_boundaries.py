#!/usr/bin/env python3
"""
Download all geographic boundary data needed for the Texas flood dashboard.

Data sources:
  1. Texas county polygons        — Census TIGER REST API (GeoJSON)
  2. Texas ZIP code polygons      — Census TIGER REST API (GeoJSON, paginated)
  3. FEMA flood zone polygons     — FEMA NFHL REST API (ArcGIS, paginated by county)
  4. Texas river/stream index     — NHD via USGS National Map (line features)

Why each layer:
  - Counties:   choropleth risk map, county-level EM alerts
  - ZIP codes:  "type your zip" location lookup feature
  - FEMA zones: show historically flood-prone areas on the map (static context)
  - Streams:    visual river overlay on the interactive map

Output:
  data/raw/boundaries/
    tx_counties.geojson          — 254 Texas counties
    tx_zipcodes.geojson          — ~1,900 Texas ZIP code tabulation areas
    tx_fema_flood_zones.geojson  — FEMA Special Flood Hazard Areas (A, AE, VE zones)
    tx_streams.geojson           — Major Texas rivers and streams (NHD)
    _manifest.json               — what was downloaded and when

All files are valid GeoJSON (WGS84 / EPSG:4326).

Usage:
  python3 scripts/17_download_boundaries.py
  python3 scripts/17_download_boundaries.py --skip-fema   # FEMA is largest; skip if pressed
  python3 scripts/17_download_boundaries.py --skip-streams
  python3 scripts/17_download_boundaries.py --test

Run from project root. Requires internet access. Files are small-medium (5–200 MB).
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ─── Config ──────────────────────────────────────────────────────────────────

BOUNDS_DIR = Path("data/raw/boundaries")
BOUNDS_DIR.mkdir(parents=True, exist_ok=True)

TIMEOUT_SECONDS = 120
REQUEST_DELAY   = 0.3

# ArcGIS REST API page size limit
ARCGIS_PAGE_SIZE = 1000

# Census TIGER ArcGIS REST endpoints (authoritative, free, no API key)
CENSUS_COUNTY_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services"
    "/TIGERweb/tigerWMS_Current/MapServer/82/query"
)
CENSUS_ZIP_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services"
    "/TIGERweb/tigerWMS_Current/MapServer/2/query"
)

# FEMA NFHL via ArcGIS REST (National Flood Hazard Layer)
FEMA_SFHA_URL = (
    "https://hazards.fema.gov/arcgis/rest/services"
    "/public/NFHL/MapServer/28/query"
)

# USGS National Map — NHD Flowlines for Texas
# NHD MedRes flowlines (Strahler order >= 4 = named rivers and large streams)
NHD_FLOWLINE_URL = (
    "https://hydro.nationalmap.gov/arcgis/rest/services"
    "/nhd/MapServer/4/query"
)

# Texas bounding box (generous margin)
TX_BBOX_STR = "-107.0,25.5,-93.0,37.0"   # minX,minY,maxX,maxY
TX_STATE_FIPS = "48"

# ─── HTTP Session ─────────────────────────────────────────────────────────────

def make_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=1.5,
        status_forcelist=[429, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.headers.update({
        "User-Agent": "TX-FloodForecast-Research/1.0 (mr.aadi.soni@gmail.com)",
        "Accept": "application/json",
    })
    return session


# ─── ArcGIS Paginated Fetch ───────────────────────────────────────────────────

def fetch_arcgis_geojson(
    url: str,
    where: str,
    out_fields: str,
    label: str,
    session: requests.Session,
    geometry_filter: str = None,
    extra_params: dict = None,
) -> dict:
    """
    Fetch a potentially large ArcGIS REST FeatureServer layer as GeoJSON,
    handling pagination automatically.

    Returns a GeoJSON FeatureCollection.
    """
    features = []
    offset = 0

    while True:
        params = {
            "where":          where,
            "outFields":      out_fields,
            "outSR":          "4326",      # WGS84
            "f":              "geojson",
            "resultOffset":   offset,
            "resultRecordCount": ARCGIS_PAGE_SIZE,
            "returnGeometry": "true",
        }
        if geometry_filter:
            params["geometry"]     = geometry_filter
            params["geometryType"] = "esriGeometryEnvelope"
            params["inSR"]         = "4326"
        if extra_params:
            params.update(extra_params)

        time.sleep(REQUEST_DELAY)
        try:
            resp = session.get(url, params=params, timeout=TIMEOUT_SECONDS)
            resp.raise_for_status()
            data = resp.json()
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError,
                requests.exceptions.RetryError, requests.exceptions.HTTPError) as e:
            print(f"    ⚠  {type(e).__name__} at offset {offset} — retrying once...")
            time.sleep(10)
            try:
                resp = session.get(url, params=params, timeout=TIMEOUT_SECONDS * 2)
                resp.raise_for_status()
                data = resp.json()
            except Exception as e2:
                print(f"    ✗ Failed: {e2}")
                break

        if "error" in data:
            print(f"    ✗ ArcGIS error: {data['error']}")
            break

        page_features = data.get("features", [])
        features.extend(page_features)

        print(f"    {label}: {len(features):,} features fetched...", end="\r")

        # ArcGIS signals "no more pages" via exceededTransferLimit=False
        if not data.get("exceededTransferLimit", False):
            break
        if len(page_features) < ARCGIS_PAGE_SIZE:
            break

        offset += len(page_features)

    print(f"    {label}: {len(features):,} features total      ")
    return {
        "type": "FeatureCollection",
        "features": features,
    }


# ─── 1. Texas Counties ────────────────────────────────────────────────────────

def download_counties(session: requests.Session) -> bool:
    out = BOUNDS_DIR / "tx_counties.geojson"
    if out.exists():
        print(f"  ✓ Counties already downloaded ({out.name})")
        return True

    print("  Downloading Texas county polygons from Census TIGER...")
    geojson = fetch_arcgis_geojson(
        url=CENSUS_COUNTY_URL,
        where=f"STATE='{TX_STATE_FIPS}'",
        out_fields="GEOID,NAME,BASENAME,COUNTY,STATE,AREALAND,AREAWATER",
        label="TX counties",
        session=session,
    )

    if len(geojson["features"]) == 0:
        print("  ✗ No county features returned")
        return False

    out.write_text(json.dumps(geojson))
    print(f"  ✓ Saved {len(geojson['features'])} counties → {out.name}")
    return True


# ─── 2. Texas ZIP Codes ───────────────────────────────────────────────────────

def download_zipcodes(session: requests.Session) -> bool:
    out = BOUNDS_DIR / "tx_zipcodes.geojson"
    if out.exists():
        print(f"  ✓ ZIP codes already downloaded ({out.name})")
        return True

    print("  Downloading Texas ZIP code polygons from Census TIGER...")
    print("  (Tiling Texas into 2°×2° grid — full bbox times out the server)")

    # Texas bbox: lon -107 to -93, lat 25.5 to 37
    # Split into 2-degree tiles to avoid server timeout on large requests
    lon_min, lon_max = -107.0, -93.0
    lat_min, lat_max = 25.5, 37.0
    step = 2.0

    all_features = {}  # keyed by GEOID to deduplicate tiles that overlap
    tile = 0
    lon = lon_min
    while lon < lon_max:
        lat = lat_min
        while lat < lat_max:
            tile += 1
            bbox = f"{lon},{lat},{min(lon+step, lon_max)},{min(lat+step, lat_max)}"
            chunk = fetch_arcgis_geojson(
                url=CENSUS_ZIP_URL,
                where="1=1",
                out_fields="ZCTA5,GEOID,AREALAND,AREAWATER",
                label=f"tile {tile}",
                session=session,
                geometry_filter=bbox,
            )
            for f in chunk["features"]:
                props = f.get("properties", {})
                gid = props.get("GEOID") or props.get("ZCTA5") or ""
                if gid and gid not in all_features:
                    all_features[gid] = f
            lat += step
        lon += step

    features = list(all_features.values())
    if len(features) == 0:
        print("  ✗ No ZIP code features returned")
        return False

    # Add a 'zip' property for easy lookup
    for f in features:
        props = f.get("properties", {})
        props["zip"] = (props.get("ZCTA5") or props.get("GEOID") or "")[:5]
        f["properties"] = props

    geojson = {"type": "FeatureCollection", "features": features}
    out.write_text(json.dumps(geojson))
    print(f"  ✓ Saved {len(features):,} ZIP codes → {out.name}")
    return True


# ─── 3. FEMA Flood Zones ──────────────────────────────────────────────────────

def download_fema_zones(session: requests.Session) -> bool:
    out = BOUNDS_DIR / "tx_fema_flood_zones.geojson"
    if out.exists():
        print(f"  ✓ FEMA zones already downloaded ({out.name})")
        return True

    print("  Downloading FEMA Special Flood Hazard Areas (SFHA) for Texas...")
    print("  (Tiling Texas into 2°×2° grid — FEMA times out on full-state bbox)")

    lon_min, lon_max = -107.0, -93.0
    lat_min, lat_max = 25.5, 37.0
    step = 2.0

    all_features = {}
    tile = 0
    lon = lon_min
    while lon < lon_max:
        lat = lat_min
        while lat < lat_max:
            tile += 1
            bbox = f"{lon},{lat},{min(lon+step, lon_max)},{min(lat+step, lat_max)}"
            chunk = fetch_arcgis_geojson(
                url=FEMA_SFHA_URL,
                where="SFHA_TF = 'T'",
                out_fields="FLD_ZONE,ZONE_SUBTY,SFHA_TF,STUDY_TYP",
                label=f"FEMA tile {tile}",
                session=session,
                geometry_filter=bbox,
            )
            for f in chunk["features"]:
                props = f.get("properties", {})
                oid = props.get("OBJECTID") or props.get("FLD_AR_ID") or id(f)
                if oid not in all_features:
                    all_features[oid] = f
            lat += step
        lon += step

    features = list(all_features.values())
    if len(features) == 0:
        print("  ✗ No FEMA zone features returned")
        return False

    geojson = {"type": "FeatureCollection", "features": features}
    out.write_text(json.dumps(geojson))
    size_mb = out.stat().st_size / 1_048_576
    print(f"  ✓ Saved {len(features):,} FEMA zones → {out.name} ({size_mb:.1f} MB)")
    return True


# ─── 4. Texas Streams / Rivers ────────────────────────────────────────────────

def download_streams(session: requests.Session) -> bool:
    out = BOUNDS_DIR / "tx_streams.geojson"
    if out.exists():
        print(f"  ✓ Streams already downloaded ({out.name})")
        return True

    print("  Downloading Texas major rivers and streams from USGS NHD...")
    print("  (Strahler stream order >= 4 — named rivers and large tributaries)")

    geojson = fetch_arcgis_geojson(
        url=NHD_FLOWLINE_URL,
        # StreamOrder >= 4 keeps major rivers without downloading every tiny creek
        where="StreamOrde >= 4",
        out_fields="GNIS_NAME,StreamOrde,LENGTHKM,REACHCODE",
        label="NHD streams",
        session=session,
        geometry_filter=TX_BBOX_STR,
    )

    if len(geojson["features"]) == 0:
        # Fallback: try without stream order filter
        print("  StreamOrder filter returned nothing, trying named streams only...")
        geojson = fetch_arcgis_geojson(
            url=NHD_FLOWLINE_URL,
            where="GNIS_NAME IS NOT NULL AND GNIS_NAME <> ''",
            out_fields="GNIS_NAME,StreamOrde,LENGTHKM,REACHCODE",
            label="NHD named streams",
            session=session,
            geometry_filter=TX_BBOX_STR,
        )

    if len(geojson["features"]) == 0:
        print("  ✗ No stream features returned")
        return False

    out.write_text(json.dumps(geojson))
    size_mb = out.stat().st_size / 1_048_576
    print(f"  ✓ Saved {len(geojson['features']):,} stream segments → {out.name} ({size_mb:.1f} MB)")
    return True


# ─── Quick Test ───────────────────────────────────────────────────────────────

def quick_test(session: requests.Session) -> bool:
    """Test Census TIGER API with a tiny county query (1 result)."""
    print("\n[TEST] Census TIGER API — fetching Travis County (Austin)...")
    params = {
        "where":          "STATE='48' AND BASENAME='Travis'",
        "outFields":      "NAME,BASENAME,GEOID",
        "outSR":          "4326",
        "f":              "geojson",
        "resultRecordCount": 1,
        "returnGeometry": "true",
    }
    try:
        resp = session.get(CENSUS_COUNTY_URL, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        features = data.get("features", [])
        if features:
            props = features[0].get("properties", {})
            name = props.get("BASENAME") or props.get("NAME", "?")
            print(f"  ✓ Got: {name} County")
            return True
    except Exception as e:
        print(f"  ✗ {e}")
    return False


# ─── Manifest ─────────────────────────────────────────────────────────────────

def save_manifest(results: dict):
    manifest = {
        "downloaded_at": datetime.now().isoformat(),
        "layers": results,
    }
    (BOUNDS_DIR / "_manifest.json").write_text(json.dumps(manifest, indent=2))


# ─── Main ─────────────────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(description="Download TX geographic boundary data")
    parser.add_argument("--skip-fema",    action="store_true",
                        help="Skip FEMA flood zones (large dataset, slow)")
    parser.add_argument("--skip-streams", action="store_true",
                        help="Skip NHD stream lines")
    parser.add_argument("--test",         action="store_true",
                        help="API test only")
    return parser.parse_args()


def run():
    args = parse_args()

    print("=" * 70)
    print("BOUNDARY DATA DOWNLOADER — Texas Flood Forecast Project")
    print("=" * 70)
    print(f"  Output: {BOUNDS_DIR}/")
    print()

    session = make_session()

    if not quick_test(session):
        print("\n✗ Census TIGER API test failed. Check internet connection.")
        sys.exit(1)

    if args.test:
        print("\n✓ API test passed.")
        return

    results = {}

    print("\n[1/4] County polygons...")
    results["counties"] = download_counties(session)

    print("\n[2/4] ZIP code polygons...")
    results["zipcodes"] = download_zipcodes(session)

    if not args.skip_fema:
        print("\n[3/4] FEMA flood zones...")
        results["fema_zones"] = download_fema_zones(session)
    else:
        print("\n[3/4] FEMA flood zones — SKIPPED (--skip-fema)")
        results["fema_zones"] = False

    if not args.skip_streams:
        print("\n[4/4] River/stream lines...")
        results["streams"] = download_streams(session)
    else:
        print("\n[4/4] Stream lines — SKIPPED (--skip-streams)")
        results["streams"] = False

    save_manifest(results)

    print(f"\n{'=' * 70}")
    print("✓ BOUNDARY DOWNLOAD COMPLETE")
    print(f"{'=' * 70}")
    for layer, ok in results.items():
        status = "✓" if ok else "✗"
        print(f"  {status}  {layer}")

    print(f"\n  Files saved to: {BOUNDS_DIR}/")
    print(f"\nAll data collection steps complete.")
    print("Next step: python3 scripts/12_build_forecast_dataset.py")
    print("  (Re-run after all downloads to incorporate new features into training data)")


if __name__ == "__main__":
    run()
