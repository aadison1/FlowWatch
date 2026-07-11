#!/usr/bin/env python3
"""
Hourly precipitation downloader for Texas gauge station locations.

Strategy:
  1. Fetch all Texas ASOS (airport weather) stations from Iowa State IEM.
  2. Match each USGS gauge to its nearest ASOS station (within 150 km).
  3. Download hourly precipitation for each unique ASOS station — 25 years.
  4. Save one parquet per ASOS station + a USGS→ASOS mapping CSV.

Why ASOS via IEM?
  - Free, no API key, well-maintained archive back to ~1997
  - Hourly resolution (matches our USGS hourly gage data)
  - IEM has quality-controlled records for all ~150 Texas ASOS stations
  - Easy to re-run / extend as time progresses

Limitations (and how we address them):
  - ASOS is point-based, not gridded. We use nearest-station assignment.
  - Some rural gauges may be 50–120 km from the nearest ASOS. In those
    cases the precipitation is still useful as a regional rain signal.
  - MRMS gridded radar (1 km) is planned as a Phase 2 improvement.

Output:
  data/raw/precipitation/asos/{ICAO}.parquet
    columns: [datetime, precip_in, precip_mm, quality]
  data/raw/precipitation/asos/_station_index.csv
    columns: [icao, name, latitude, longitude, n_readings, start_date, end_date]
  data/raw/precipitation/asos/_usgs_to_asos_map.csv
    columns: [station_id, icao, distance_km, has_precip_data]

Usage:
  python3 scripts/15_download_precipitation.py
  python3 scripts/15_download_precipitation.py --years 25
  python3 scripts/15_download_precipitation.py --test

Run from project root. Requires internet + NONAME drive mounted.
Resumable — skips ASOS stations already downloaded.
"""

import argparse
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ─── Config ──────────────────────────────────────────────────────────────────

PRECIP_DIR  = Path("data/raw/precipitation/asos")
PRECIP_DIR.mkdir(parents=True, exist_ok=True)

IV_INDEX    = Path("data/raw/usgs_iv/_station_index.csv")

DEFAULT_YEARS    = 25
CHUNK_YEARS      = 3       # IEM returns faster in smaller chunks
MAX_WORKERS      = 1       # IEM rate-limits aggressively — single worker only
REQUEST_DELAY    = 2.0
TIMEOUT_SECONDS  = 180
MAX_DISTANCE_KM  = 150     # Only match ASOS within this distance of a USGS gauge

IEM_NETWORK_URL  = "https://mesonet.agron.iastate.edu/geojson/network.php"
IEM_ASOS_URL     = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"

# ─── HTTP Session ─────────────────────────────────────────────────────────────

def make_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=2.0,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://",  adapter)
    session.headers.update({
        "User-Agent": "TX-FloodForecast-Research/1.0 (mr.aadi.soni@gmail.com)",
    })
    return session


# ─── ASOS Station Discovery ───────────────────────────────────────────────────

def fetch_tx_asos_stations(session: requests.Session) -> pd.DataFrame:
    """
    Fetch all Texas ASOS station metadata from Iowa State IEM GeoJSON endpoint.
    Returns DataFrame with [icao, name, latitude, longitude].
    """
    print("Fetching Texas ASOS station list from IEM...")
    params = {"network": "TX_ASOS"}
    resp = session.get(IEM_NETWORK_URL, params=params, timeout=60)
    resp.raise_for_status()
    data = resp.json()

    records = []
    for feature in data.get("features", []):
        props = feature.get("properties", {})
        geom  = feature.get("geometry", {})
        coords = geom.get("coordinates", [None, None])
        records.append({
            "icao":      props.get("sid", props.get("stid", "")),
            "name":      props.get("sname", props.get("name", "")),
            "longitude": coords[0],
            "latitude":  coords[1],
        })

    df = pd.DataFrame(records)
    df = df.dropna(subset=["latitude", "longitude"])
    df = df[df["icao"].str.len() >= 3].copy()
    df["latitude"]  = pd.to_numeric(df["latitude"],  errors="coerce")
    df["longitude"] = pd.to_numeric(df["longitude"], errors="coerce")
    df = df.dropna().reset_index(drop=True)

    print(f"  Found {len(df)} Texas ASOS stations")
    return df


# ─── Nearest-Station Matching ─────────────────────────────────────────────────

def haversine_km(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance between two lat/lon points in km."""
    R = 6371.0
    φ1, φ2 = math.radians(lat1), math.radians(lat2)
    dφ = math.radians(lat2 - lat1)
    dλ = math.radians(lon2 - lon1)
    a = math.sin(dφ/2)**2 + math.cos(φ1)*math.cos(φ2)*math.sin(dλ/2)**2
    return R * 2 * math.asin(math.sqrt(a))


def match_usgs_to_asos(
    usgs_df: pd.DataFrame,
    asos_df: pd.DataFrame,
) -> pd.DataFrame:
    """
    For each USGS gauge, find the nearest Texas ASOS station.
    Returns mapping DataFrame [station_id, icao, distance_km].
    Filters out matches beyond MAX_DISTANCE_KM.
    """
    print(f"\nMatching {len(usgs_df)} USGS stations to nearest ASOS (max {MAX_DISTANCE_KM} km)...")

    usgs_df = usgs_df.dropna(subset=["latitude", "longitude"]).copy()
    asos_arr = asos_df[["latitude", "longitude"]].values

    mapping_records = []
    for _, row in usgs_df.iterrows():
        sid  = str(row["station_id"])
        lat  = float(row["latitude"])
        lon  = float(row["longitude"])

        dists = [haversine_km(lat, lon, a[0], a[1]) for a in asos_arr]
        best_idx  = int(np.argmin(dists))
        best_dist = dists[best_idx]

        if best_dist <= MAX_DISTANCE_KM:
            mapping_records.append({
                "station_id":   sid,
                "icao":         asos_df.iloc[best_idx]["icao"],
                "distance_km":  round(best_dist, 2),
                "has_precip_data": False,  # filled in later
            })
        else:
            mapping_records.append({
                "station_id":   sid,
                "icao":         None,
                "distance_km":  round(best_dist, 2),
                "has_precip_data": False,
            })

    mapping_df = pd.DataFrame(mapping_records)
    matched = mapping_df["icao"].notna().sum()
    print(f"  Matched: {matched}/{len(mapping_df)} stations within {MAX_DISTANCE_KM} km")
    return mapping_df


# ─── ASOS Data Download ───────────────────────────────────────────────────────

def _fetch_asos_chunk(
    icao: str,
    start: datetime,
    end: datetime,
    session: requests.Session,
) -> Optional[pd.DataFrame]:
    """Download one date-range chunk of hourly ASOS precipitation from IEM."""
    params = {
        "station":     icao,
        "data":        "p01i",        # 1-hour precip accumulation (inches)
        "year1":       start.year,
        "month1":      start.month,
        "day1":        start.day,
        "year2":       end.year,
        "month2":      end.month,
        "day2":        end.day,
        "tz":          "UTC",
        "format":      "comma",
        "latlon":      "no",
        "direct":      "no",
        "report_type": "1",           # METAR (hourly observations)
    }

    time.sleep(REQUEST_DELAY)

    try:
        resp = session.get(IEM_ASOS_URL, params=params, timeout=TIMEOUT_SECONDS)
        resp.raise_for_status()
    except requests.exceptions.Timeout:
        print(f"    ⚠  {icao}: timeout ({start.year}–{end.year})")
        return None
    except Exception as e:
        print(f"    ⚠  {icao}: {e}")
        return None

    text = resp.text.strip()
    if not text or "ERROR" in text[:100].upper():
        return None

    # Parse CSV, skipping IEM comment lines
    try:
        lines = [l for l in text.splitlines() if not l.startswith("#")]
        if len(lines) < 2:
            return None
        df = pd.read_csv(StringIO("\n".join(lines)), low_memory=False)
    except Exception:
        return None

    if "p01i" not in df.columns or "valid" not in df.columns:
        return None

    df = df[["valid", "p01i"]].copy()
    df = df.rename(columns={"valid": "datetime_str", "p01i": "precip_in"})

    # Parse datetimes
    df["datetime"] = pd.to_datetime(df["datetime_str"], errors="coerce", utc=False)
    df = df.dropna(subset=["datetime"])

    # Handle IEM missing/trace values
    # IEM uses "M" for missing, "T" for trace
    df["precip_in"] = df["precip_in"].replace({"M": None, "T": 0.001})
    df["precip_in"] = pd.to_numeric(df["precip_in"], errors="coerce")
    df = df.dropna(subset=["precip_in"])
    df["precip_in"] = df["precip_in"].clip(lower=0)

    # Resample to strict hourly (ASOS reports can be at irregular minutes)
    df = df.set_index("datetime").sort_index()
    hourly = df["precip_in"].resample("1h").sum()

    result = pd.DataFrame({
        "datetime":  hourly.index.tz_localize(None) if hourly.index.tzinfo else hourly.index,
        "precip_in": hourly.values,
    })
    result["precip_mm"] = (result["precip_in"] * 25.4).round(3)
    return result[result["precip_in"] >= 0]


def download_asos_station(
    icao: str,
    start_dt: str,
    end_dt: str,
    session: Optional[requests.Session] = None,
) -> Optional[pd.DataFrame]:
    """Download full date range for one ASOS station, chunked by CHUNK_YEARS."""
    if session is None:
        session = make_session()

    start = datetime.strptime(start_dt, "%Y-%m-%d")
    end   = datetime.strptime(end_dt,   "%Y-%m-%d")

    chunks = []
    chunk_start = start
    while chunk_start < end:
        chunk_end = min(chunk_start + timedelta(days=CHUNK_YEARS * 365), end)
        df = _fetch_asos_chunk(icao, chunk_start, chunk_end, session)
        if df is not None and len(df) > 0:
            chunks.append(df)
        chunk_start = chunk_end + timedelta(days=1)

    if not chunks:
        return None

    result = pd.concat(chunks, ignore_index=True)
    result = (result
              .drop_duplicates(subset=["datetime"])
              .sort_values("datetime")
              .reset_index(drop=True))
    return result


# ─── Bulk Download ─────────────────────────────────────────────────────────────

def download_all_asos(
    asos_stations: list,   # list of ICAO codes to download
    asos_df: pd.DataFrame,
    start_dt: str,
    end_dt: str,
    years: int,
) -> pd.DataFrame:
    """Download precipitation for all needed ASOS stations. Resumable."""
    existing = {p.stem for p in PRECIP_DIR.glob("*.parquet") if not p.stem.startswith("_")}
    todo = [s for s in asos_stations if s not in existing]

    print(f"\nASOS download summary:")
    print(f"  Unique ASOS stations needed: {len(asos_stations)}")
    print(f"  Already downloaded:          {len(existing)}")
    print(f"  To download:                 {len(todo)}")
    print(f"  Date range:                  {start_dt} → {end_dt}")
    print(f"  Chunk size:                  {CHUNK_YEARS} years\n")

    if not todo:
        print("✓ All ASOS stations already downloaded")
        return _build_asos_index(asos_df, asos_stations)

    done = errors = 0
    station_stats = {}

    def dl_one(icao):
        s = make_session()
        return icao, download_asos_station(icao, start_dt, end_dt, s)

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(dl_one, icao): icao for icao in todo}

        for future in as_completed(futures):
            icao = futures[future]
            try:
                icao_result, df = future.result()
                if df is not None and len(df) >= 24:
                    out = PRECIP_DIR / f"{icao_result}.parquet"
                    df.to_parquet(out, index=False)
                    station_stats[icao_result] = {
                        "n_readings":   len(df),
                        "start_date":   str(df["datetime"].min().date()),
                        "end_date":     str(df["datetime"].max().date()),
                        "pct_complete": round(len(df) / (years * 365 * 24) * 100, 1),
                    }
                    done += 1
                    if done % 10 == 0 or done <= 5:
                        print(f"  [{done + errors}/{len(todo)}] {icao_result}: {len(df):,} hrs")
                else:
                    station_stats[icao_result] = {"n_readings": 0}
                    errors += 1
            except Exception as e:
                station_stats[futures[future]] = {"n_readings": 0, "error": str(e)}
                errors += 1

    print(f"\n  ✓ {done} ASOS stations saved ({errors} had no data)")
    return _build_asos_index(asos_df, asos_stations, station_stats)


def _build_asos_index(
    asos_df: pd.DataFrame,
    needed_icaos: list,
    stats: Optional[dict] = None,
) -> pd.DataFrame:
    records = []
    for icao in needed_icaos:
        pq  = PRECIP_DIR / f"{icao}.parquet"
        row = asos_df[asos_df["icao"] == icao].iloc[0].to_dict() \
              if (asos_df["icao"] == icao).any() else {"icao": icao}

        if pq.exists():
            try:
                df = pd.read_parquet(pq, columns=["datetime"])
                row["n_readings"] = len(df)
                row["start_date"] = str(pd.read_parquet(pq)["datetime"].min().date())
                row["end_date"]   = str(pd.read_parquet(pq)["datetime"].max().date())
                row["has_data"]   = True
            except Exception:
                row["has_data"] = False
        elif stats and icao in stats:
            row.update(stats[icao])
            row["has_data"] = stats[icao].get("n_readings", 0) > 0
        else:
            row["has_data"] = False

        records.append(row)

    index_df = pd.DataFrame(records)
    index_df.to_csv(PRECIP_DIR / "_station_index.csv", index=False)
    return index_df


# ─── Quick Test ───────────────────────────────────────────────────────────────

def quick_test(session: requests.Session) -> bool:
    """Test IEM ASOS API with Dallas Love Field — use a known wet month (Aug 2022)."""
    print("\n[TEST] Validating IEM ASOS API (KDAL — Aug 2022)...")
    start = datetime(2022, 8, 1)
    end   = datetime(2022, 8, 31)
    df = _fetch_asos_chunk("KDAL", start, end, session)
    if df is not None and len(df) > 0:
        print(f"  ✓ KDAL: {len(df)} hourly records, "
              f"total precip {df['precip_in'].sum():.2f} inches")
        return True
    else:
        print("  ✗ KDAL: no data returned")
        return False


# ─── Main ─────────────────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(description="Download ASOS hourly precipitation for TX gauges")
    parser.add_argument("--years",   type=int,  default=DEFAULT_YEARS,
                        help=f"Years of history (default: {DEFAULT_YEARS})")
    parser.add_argument("--workers", type=int,  default=MAX_WORKERS,
                        help=f"Parallel download threads (default: {MAX_WORKERS})")
    parser.add_argument("--test",    action="store_true",
                        help="API test only")
    return parser.parse_args()


def run():
    args = parse_args()

    print("=" * 70)
    print("ASOS PRECIPITATION DOWNLOADER — Texas Flood Forecast Project")
    print("=" * 70)
    print(f"  Source:   Iowa State IEM (mesonet.agron.iastate.edu)")
    print(f"  Variable: p01i — 1-hour precipitation accumulation (inches)")
    print(f"  History:  {args.years} years (chunks of {CHUNK_YEARS})")
    print(f"  Output:   {PRECIP_DIR}/")
    print()

    session = make_session()

    if not quick_test(session):
        print("\n✗ IEM ASOS API test failed. Check internet connection.")
        sys.exit(1)

    if args.test:
        print("\n✓ API test passed.")
        return

    # ── Step 1: Get ASOS station list ────────────────────────────────────
    print("\n[1/4] Fetching Texas ASOS stations from IEM...")
    try:
        asos_df = fetch_tx_asos_stations(session)
    except Exception as e:
        print(f"✗ Failed to fetch ASOS stations: {e}")
        sys.exit(1)

    # ── Step 2: Load USGS gauge index ────────────────────────────────────
    print("\n[2/4] Loading USGS station index...")
    if not IV_INDEX.exists():
        print(f"✗ USGS station index not found at {IV_INDEX}")
        print("  Run script 10 first: python3 scripts/10_download_iv_data.py")
        sys.exit(1)

    usgs_df = pd.read_csv(IV_INDEX)
    usgs_df["station_id"] = usgs_df["station_id"].astype(str).str.strip()
    usgs_df["latitude"]   = pd.to_numeric(usgs_df["latitude"],  errors="coerce")
    usgs_df["longitude"]  = pd.to_numeric(usgs_df["longitude"], errors="coerce")
    usgs_df = usgs_df.dropna(subset=["latitude", "longitude"])
    print(f"  Loaded {len(usgs_df)} USGS stations")

    # ── Step 3: Match gauges to ASOS ─────────────────────────────────────
    print("\n[3/4] Matching USGS gauges to nearest ASOS station...")
    mapping_df = match_usgs_to_asos(usgs_df, asos_df)

    needed_icaos = sorted(mapping_df["icao"].dropna().unique().tolist())
    print(f"  {len(needed_icaos)} unique ASOS stations needed")

    # Save preliminary mapping
    mapping_df.to_csv(PRECIP_DIR / "_usgs_to_asos_map.csv", index=False)

    # ── Step 4: Download ASOS precipitation ──────────────────────────────
    end_dt   = datetime.now().strftime("%Y-%m-%d")
    start_dt = (datetime.now() - timedelta(days=args.years * 365)).strftime("%Y-%m-%d")

    print(f"\n[4/4] Downloading ASOS precipitation: {start_dt} → {end_dt}")
    est_min = len(needed_icaos) * args.years / CHUNK_YEARS * 1.5 / 60
    print(f"  Estimated time: {est_min:.0f}–{est_min*2:.0f} minutes\n")

    t0 = time.time()
    index_df = download_all_asos(needed_icaos, asos_df, start_dt, end_dt, args.years)
    elapsed  = time.time() - t0

    # Update mapping with download status
    downloaded = {p.stem for p in PRECIP_DIR.glob("*.parquet") if not p.stem.startswith("_")}
    mapping_df["has_precip_data"] = mapping_df["icao"].isin(downloaded)
    mapping_df.to_csv(PRECIP_DIR / "_usgs_to_asos_map.csv", index=False)

    ok = (index_df.get("has_data", pd.Series(False))).sum() if "has_data" in index_df.columns else 0
    total_readings = index_df.get("n_readings", pd.Series(0)).sum()

    print(f"\n{'=' * 70}")
    print("✓ PRECIPITATION DOWNLOAD COMPLETE")
    print(f"{'=' * 70}")
    print(f"  ASOS stations downloaded:  {ok}")
    print(f"  Total hourly records:      {total_readings:,.0f}")
    print(f"  USGS gauges with precip:   {mapping_df['has_precip_data'].sum()}/{len(mapping_df)}")
    print(f"  Elapsed:                   {elapsed / 60:.1f} min")
    print(f"  Mapping:  {PRECIP_DIR}/_usgs_to_asos_map.csv")
    print(f"\nNext step: python3 scripts/16_build_river_network.py")


if __name__ == "__main__":
    run()
