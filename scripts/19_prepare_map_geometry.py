#!/usr/bin/env python3
"""
Prepare simplified, station-tagged GeoJSON for the map's flood-landscape
visualization (FEMA zones + stream corridors), so the frontend can color
real geography by nearby gauge severity instead of plotting station dots.

Two-stage tagging — real hydrology, not naive nearest-point distance:
  1. Streams -> station via HUC8 watershed match (same first-8-digit reach
     code prefix as the station's own NHD reachcode, from script 16's
     station_basin_info.json), falling back to nearest-station-by-distance
     for segments with no HUC8 match.
  2. FEMA zones -> station via nearest TAGGED stream segment (inheriting
     its station), since SFHA zones exist because of stream flooding —
     more geographically sound than nearest-gauge-by-crow-flies distance,
     which can wrongly cross a ridge into an unrelated watershed.

Then simplifies the (168MB) FEMA zones file via mapshaper — topology-aware,
so shared borders between adjacent polygons stay sealed, unlike running
shapely.simplify() independently per feature — down to a browser-viable size.

Usage:
  python3 scripts/19_prepare_map_geometry.py
"""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

DATA_DIR  = Path("data")
BOUND_DIR = DATA_DIR / "raw/boundaries"
NHD_DIR   = DATA_DIR / "raw/nhd"
OUT_DIR   = Path("web/public/geo")
OUT_DIR.mkdir(parents=True, exist_ok=True)

STREAMS_IN  = BOUND_DIR / "tx_streams.geojson"
COUNTIES_IN = BOUND_DIR / "tx_counties.geojson"
ZONES_IN    = BOUND_DIR / "tx_fema_flood_zones.geojson"
BASIN_INFO  = NHD_DIR / "station_basin_info.json"

STREAMS_OUT   = OUT_DIR / "tx_streams.tagged.geojson"
ZONES_OUT_RAW = OUT_DIR / "_tx_fema_zones.tagged.raw.geojson"  # pre-simplify, deleted after
ZONES_OUT     = OUT_DIR / "tx_fema_zones.simplified.geojson"
MANIFEST_OUT  = OUT_DIR / "geo_manifest.json"

# Texas-centric equal-area projection for accurate distance/nearest-neighbor
# math — the source files are WGS84 (plain lon/lat degrees), which distorts
# distance calculations across a state-sized area.
TX_ALBERS = "EPSG:3083"

MAX_ZONE_STREAM_DIST_KM    = 20.0
BORDER_KEEP_KM             = 5.0
MAX_STREAM_STATION_DIST_KM = 40.0


def load_stations() -> gpd.GeoDataFrame:
    stages_df = pd.read_csv(DATA_DIR / "raw/flood_stages.csv")
    stages_df["station_id"] = stages_df["station_id"].astype(str).str.strip()
    basins = json.loads(BASIN_INFO.read_text())

    records = []
    for sid, meta in stages_df.set_index("station_id").iterrows():
        lat, lon = meta.get("latitude"), meta.get("longitude")
        if pd.isna(lat) or pd.isna(lon):
            continue
        basin = basins.get(sid, {}) or basins.get(sid.lstrip("0"), {})
        reachcode = basin.get("reachcode")
        records.append({
            "station_id": sid,
            "huc8": (reachcode or "")[:8] or None,
            "latitude": lat,
            "longitude": lon,
        })
    df = pd.DataFrame(records)
    return gpd.GeoDataFrame(
        df, geometry=gpd.points_from_xy(df.longitude, df.latitude), crs="EPSG:4326"
    )


def tag_streams(streams: gpd.GeoDataFrame, stations: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    streams = streams.copy()
    streams["huc8"] = streams["REACHCODE"].astype(str).str[:8]
    streams["station_id"] = None
    streams["tag_method"] = None
    streams["tag_distance_km"] = np.nan

    stations_alb = stations.to_crs(TX_ALBERS)
    streams_alb = streams.to_crs(TX_ALBERS)
    seg_centroids_alb = streams_alb.geometry.centroid

    # Stage 1: HUC8 watershed match. Multiple stations can share a HUC8 —
    # resolve ties by nearest actual distance among same-watershed candidates.
    for huc8, station_idx in stations.groupby("huc8").groups.items():
        if not huc8:
            continue
        mask = streams["huc8"] == huc8
        if not mask.any():
            continue
        candidates_alb = stations_alb.loc[station_idx, ["station_id", "geometry"]]
        seg_pts = gpd.GeoDataFrame(
            geometry=seg_centroids_alb.loc[mask], crs=TX_ALBERS
        )
        nearest = gpd.sjoin_nearest(seg_pts, candidates_alb, distance_col="dist_m")
        nearest = nearest[~nearest.index.duplicated(keep="first")]
        streams.loc[nearest.index, "station_id"] = nearest["station_id"].values
        streams.loc[nearest.index, "tag_method"] = "huc8"
        streams.loc[nearest.index, "tag_distance_km"] = nearest["dist_m"].values / 1000.0

    # Stage 2: fallback nearest-station for anything still untagged
    untagged = streams["station_id"].isna()
    if untagged.any():
        seg_pts = gpd.GeoDataFrame(
            geometry=seg_centroids_alb.loc[untagged], crs=TX_ALBERS
        )
        nearest = gpd.sjoin_nearest(
            seg_pts, stations_alb[["station_id", "geometry"]], distance_col="dist_m"
        )
        nearest = nearest[~nearest.index.duplicated(keep="first")]
        dist_km = nearest["dist_m"].values / 1000.0
        within = dist_km <= MAX_STREAM_STATION_DIST_KM
        idx = nearest.index[within]
        streams.loc[idx, "station_id"] = nearest.loc[within, "station_id"].values
        streams.loc[idx, "tag_method"] = "nearest_fallback"
        streams.loc[idx, "tag_distance_km"] = dist_km[within]

    return streams


def tag_zones(zones: gpd.GeoDataFrame, tagged_streams: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    zones = zones.copy()
    zones_alb = zones.to_crs(TX_ALBERS)
    valid_streams = tagged_streams[tagged_streams["station_id"].notna()].to_crs(TX_ALBERS)

    nearest = gpd.sjoin_nearest(
        zones_alb[["geometry"]],
        valid_streams[["station_id", "geometry"]],
        distance_col="dist_m",
    )
    nearest = nearest[~nearest.index.duplicated(keep="first")]

    zones["station_id"] = nearest["station_id"]
    zones["tag_distance_km"] = nearest["dist_m"] / 1000.0
    beyond = zones["tag_distance_km"] > MAX_ZONE_STREAM_DIST_KM
    zones.loc[beyond, "station_id"] = None
    zones.loc[beyond, "tag_distance_km"] = np.nan
    return zones


def run():
    print("=" * 70)
    print("MAP GEOMETRY PREP — station-tagged, simplified GeoJSON for the frontend")
    print("=" * 70)

    print("\n[1/5] Loading stations...")
    stations = load_stations()
    print(f"  {len(stations)} stations with coordinates, {stations['huc8'].notna().sum()} with a HUC8")

    print("\n[2/5] Loading + tagging streams...")
    streams = gpd.read_file(STREAMS_IN)
    # Clip to Texas. The NHD extract follows whole river basins across the
    # state line, so the map used to draw 4,828 New Mexico segments — 4,672
    # in the "no gauge nearby" colour, dense enough near Santa Fe to read as
    # a flood colour, and 152 tagged to Texas gauges, which would paint New
    # Mexico with a Texas forecast. This system is Texas-only (CLAUDE.md §2).
    #
    # Not a hard cut at the state line: Texas's borders ARE rivers (Sabine,
    # Red, Rio Grande), and cutting there dropped border-river segments that
    # Texas-side flood zones are tagged through — 128 zones lost their gauge.
    # Whole segments within BORDER_KEEP_KM of Texas are kept.
    texas = (gpd.read_file(COUNTIES_IN).to_crs(TX_ALBERS).dissolve()
             .buffer(BORDER_KEEP_KM * 1000).to_crs(streams.crs))
    n_before = len(streams)
    streams = streams[streams.intersects(texas.iloc[0])].reset_index(drop=True)
    print(f"  kept segments within {BORDER_KEEP_KM:g} km of Texas: "
          f"{n_before} -> {len(streams)}")
    tagged_streams = tag_streams(streams, stations)
    n_huc8 = (tagged_streams["tag_method"] == "huc8").sum()
    n_fallback = (tagged_streams["tag_method"] == "nearest_fallback").sum()
    n_untagged = int(tagged_streams["station_id"].isna().sum())
    print(f"  {len(tagged_streams)} segments: {n_huc8} via HUC8, {n_fallback} via nearest fallback, {n_untagged} untagged")
    tagged_streams.to_file(STREAMS_OUT, driver="GeoJSON")
    print(f"  Saved {STREAMS_OUT} ({STREAMS_OUT.stat().st_size / 1e6:.1f} MB)")

    print("\n[3/5] Loading + tagging FEMA zones...")
    zones = gpd.read_file(ZONES_IN)
    # Same basin-shaped extract as the streams: 2,300 of 5,799 zones were
    # outside Texas. A zone that touches Texas is kept whole.
    tx_exact = gpd.read_file(COUNTIES_IN).to_crs(zones.crs).dissolve().iloc[0].geometry
    n_before = len(zones)
    zones = zones[zones.intersects(tx_exact)].reset_index(drop=True)
    print(f"  kept zones touching Texas: {n_before} -> {len(zones)}")
    tagged_zones = tag_zones(zones, tagged_streams)
    n_zone_tagged = int(tagged_zones["station_id"].notna().sum())
    print(f"  {len(tagged_zones)} zones: {n_zone_tagged} tagged, "
          f"{len(tagged_zones) - n_zone_tagged} no-data (beyond {MAX_ZONE_STREAM_DIST_KM}km)")
    tagged_zones.to_file(ZONES_OUT_RAW, driver="GeoJSON")
    raw_size_mb = ZONES_OUT_RAW.stat().st_size / 1e6
    print(f"  Saved pre-simplify file ({raw_size_mb:.1f} MB) — simplifying next...")

    print("\n[4/5] Simplifying FEMA zones via mapshaper (topology-aware)...")
    result = subprocess.run(
        ["npx", "--yes", "mapshaper",
         str(ZONES_OUT_RAW),
         "-simplify", "visvalingam", "10%", "keep-shapes",
         "-clean",
         "-o", str(ZONES_OUT), "format=geojson"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        print("  ✗ mapshaper failed:")
        print(result.stderr[-2000:])
        sys.exit(1)
    simplified_size_mb = ZONES_OUT.stat().st_size / 1e6
    print(f"  ✓ Simplified {raw_size_mb:.1f}MB -> {simplified_size_mb:.1f}MB")
    ZONES_OUT_RAW.unlink()

    print("\n[5/5] Writing manifest...")
    manifest = {
        "generated_utc": datetime.utcnow().isoformat() + "Z",
        "stations_total": int(len(stations)),
        "streams": {
            "total": int(len(tagged_streams)),
            "tagged_huc8": int(n_huc8),
            "tagged_fallback": int(n_fallback),
            "untagged": n_untagged,
            "output_file": str(STREAMS_OUT),
            "output_size_mb": round(STREAMS_OUT.stat().st_size / 1e6, 2),
        },
        "zones": {
            "total": int(len(tagged_zones)),
            "tagged": n_zone_tagged,
            "untagged": int(len(tagged_zones) - n_zone_tagged),
            "max_tag_distance_km": MAX_ZONE_STREAM_DIST_KM,
            "output_file": str(ZONES_OUT),
            "raw_size_mb": round(raw_size_mb, 2),
            "simplified_size_mb": round(simplified_size_mb, 2),
        },
    }
    MANIFEST_OUT.write_text(json.dumps(manifest, indent=2))
    print(f"  ✓ {MANIFEST_OUT}")

    print(f"\n{'=' * 70}")
    print("MAP GEOMETRY PREP COMPLETE")
    print(f"{'=' * 70}")


if __name__ == "__main__":
    run()
