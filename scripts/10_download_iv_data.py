#!/usr/bin/env python3
"""
USGS Instantaneous Values (IV) downloader for Texas gauge stations.

Downloads up to 25 years of hourly gage-height (param 00065) and optionally
discharge (param 00060) for every active Texas stream gauge. Long date ranges
are split into 5-year chunks to avoid USGS API timeouts.

Output:
  data/raw/usgs_iv/{station_id}.parquet
    columns: [datetime, gage_height_ft, quality_code]
  data/raw/usgs_discharge/{station_id}.parquet       (with --discharge)
    columns: [datetime, discharge_cfs, quality_code]
  data/raw/usgs_iv/_station_index.csv

Usage:
  python3 scripts/10_download_iv_data.py
  python3 scripts/10_download_iv_data.py --years 25
  python3 scripts/10_download_iv_data.py --discharge        # also download flow
  python3 scripts/10_download_iv_data.py --stations 08158000,08075000
  python3 scripts/10_download_iv_data.py --test

Run from the project root. Requires internet + NONAME drive mounted.
Resumable — skips stations already downloaded.
"""

import argparse
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ─── Config ──────────────────────────────────────────────────────────────────

IV_DIR         = Path("data/raw/usgs_iv")
DISCHARGE_DIR  = Path("data/raw/usgs_discharge")
IV_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_YEARS  = 25    # Full 25-year historical record
CHUNK_YEARS    = 5     # Split requests into 5-year windows (USGS API stability)
END_DATE       = datetime.now().strftime("%Y-%m-%d")
START_DATE     = (datetime.now() - timedelta(days=DEFAULT_YEARS * 365)).strftime("%Y-%m-%d")

PARAM_GAGE_HEIGHT = "00065"   # Stream gage height, feet
PARAM_DISCHARGE   = "00060"   # Discharge, cubic feet per second

MAX_WORKERS      = 4
REQUEST_DELAY    = 0.3
TIMEOUT_SECONDS  = 120

USGS_IV_URL   = "https://waterservices.usgs.gov/nwis/iv/"
USGS_SITE_URL = "https://waterservices.usgs.gov/nwis/site/"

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
    session.mount("http://", adapter)
    session.headers.update({
        "User-Agent": "TX-FloodForecast-Research/1.0 (mr.aadi.soni@gmail.com)",
        "Accept": "application/json",
    })
    return session


# ─── Station Discovery ────────────────────────────────────────────────────────

def discover_tx_stations(session: requests.Session) -> pd.DataFrame:
    """Query USGS site service for all active Texas stream gauges with gage height data."""
    print("Discovering active TX stream gauge stations...")

    params = {
        "stateCd": "tx",
        "siteType": "ST",
        "parameterCd": PARAM_GAGE_HEIGHT,
        "siteStatus": "active",
        "siteOutput": "expanded",
        "format": "rdb",
    }

    resp = session.get(USGS_SITE_URL, params=params, timeout=TIMEOUT_SECONDS)
    resp.raise_for_status()

    lines = [l for l in resp.text.splitlines() if not l.startswith("#")]
    if len(lines) < 3:
        raise ValueError("Empty or malformed response from USGS site service")

    header = lines[0].split("\t")
    data_lines = [l.split("\t") for l in lines[2:] if l.strip()]
    df = pd.DataFrame(data_lines, columns=header)

    def safe_float(series):
        return pd.to_numeric(series, errors="coerce")

    df = df.rename(columns={
        "site_no":       "station_id",
        "station_nm":    "station_name",
        "dec_lat_va":    "latitude",
        "dec_long_va":   "longitude",
        "drain_area_va": "drainage_area_sq_mi",
        "alt_va":        "elevation_ft",
        "huc_cd":        "huc_code",
        "county_cd":     "county_code",
    })

    keep = ["station_id", "station_name", "latitude", "longitude",
            "drainage_area_sq_mi", "elevation_ft", "huc_code", "county_code"]
    existing = [c for c in keep if c in df.columns]
    df = df[existing].copy()

    df["latitude"]            = safe_float(df["latitude"])
    df["longitude"]           = safe_float(df["longitude"])
    df["drainage_area_sq_mi"] = safe_float(df.get("drainage_area_sq_mi", pd.Series()))
    df["elevation_ft"]        = safe_float(df.get("elevation_ft", pd.Series()))
    df["station_id"]          = df["station_id"].str.strip()

    df = df.dropna(subset=["latitude", "longitude"])
    df = df[(df["latitude"].between(25.0, 37.0)) &
            (df["longitude"].between(-107.0, -93.0))].copy()
    df = df.reset_index(drop=True)

    print(f"  Found {len(df):,} active TX stream gauge stations")
    return df


# ─── IV Data Download ─────────────────────────────────────────────────────────

def _fetch_iv_window(
    station_id: str,
    start_dt: str,
    end_dt: str,
    param: str,
    session: requests.Session,
) -> Optional[pd.DataFrame]:
    """Download one date-range window of IV data for a single parameter."""
    params = {
        "sites":       station_id,
        "parameterCd": param,
        "startDT":     start_dt,
        "endDT":       end_dt,
        "format":      "json",
    }
    time.sleep(REQUEST_DELAY)

    try:
        resp = session.get(USGS_IV_URL, params=params, timeout=TIMEOUT_SECONDS)
        resp.raise_for_status()
        data = resp.json()
    except requests.exceptions.Timeout:
        print(f"    ⚠  {station_id}: timeout ({start_dt}→{end_dt})")
        return None
    except Exception as e:
        print(f"    ⚠  {station_id}: {e}")
        return None

    try:
        time_series = data["value"]["timeSeries"]
    except (KeyError, TypeError):
        return None

    if not time_series:
        return None

    ts = None
    for t in time_series:
        codes = [vc.get("value", "") for vc in t.get("variable", {}).get("variableCode", [])]
        if param in codes:
            ts = t
            break

    if ts is None:
        return None

    values = ts.get("values", [{}])[0].get("value", [])
    if not values:
        return None

    col_name = "gage_height_ft" if param == PARAM_GAGE_HEIGHT else "discharge_cfs"
    records = []
    for v in values:
        val = v.get("value")
        dt  = v.get("dateTime")
        qc  = v.get("qualifiers", [""])
        if val is None or val in ("", "-999999"):
            continue
        try:
            records.append({
                "datetime":  pd.to_datetime(dt, utc=True).tz_localize(None),
                col_name:    float(val),
                "quality_code": ",".join(qc) if isinstance(qc, list) else str(qc),
            })
        except (ValueError, TypeError):
            continue

    if not records:
        return None

    df = pd.DataFrame(records).sort_values("datetime").reset_index(drop=True)
    df = df.set_index("datetime")
    df[col_name] = pd.to_numeric(df[col_name], errors="coerce")

    hourly    = df[col_name].resample("1h").mean()
    qc_hourly = df["quality_code"].resample("1h").first()

    return pd.DataFrame({
        "datetime":    hourly.index,
        col_name:      hourly.values,
        "quality_code": qc_hourly.values,
    }).dropna(subset=[col_name])


def download_iv_for_station(
    station_id: str,
    start_dt: str,
    end_dt: str,
    session: Optional[requests.Session] = None,
    param: str = PARAM_GAGE_HEIGHT,
) -> Optional[pd.DataFrame]:
    """
    Download IV data for one station, chunking by CHUNK_YEARS to avoid timeouts.
    Returns a single concatenated hourly DataFrame, or None.
    """
    if session is None:
        session = make_session()

    start = datetime.strptime(start_dt, "%Y-%m-%d")
    end   = datetime.strptime(end_dt,   "%Y-%m-%d")

    chunks = []
    chunk_start = start
    while chunk_start < end:
        chunk_end = min(chunk_start + timedelta(days=CHUNK_YEARS * 365), end)
        df = _fetch_iv_window(
            station_id,
            chunk_start.strftime("%Y-%m-%d"),
            chunk_end.strftime("%Y-%m-%d"),
            param,
            session,
        )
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

def download_all_stations(
    stations_df: pd.DataFrame,
    start_dt: str,
    end_dt: str,
    years: int = DEFAULT_YEARS,
    also_discharge: bool = False,
) -> pd.DataFrame:
    """
    Download gage height (and optionally discharge) for all stations.
    Parallel with rate limiting. Resumable — skips already-downloaded stations.
    """
    station_ids = stations_df["station_id"].tolist()
    total = len(station_ids)

    existing_iv = {p.stem for p in IV_DIR.glob("*.parquet") if not p.stem.startswith("_")}
    todo = [s for s in station_ids if s not in existing_iv]

    print(f"\nDownload summary:")
    print(f"  Total stations:   {total:,}")
    print(f"  Already done:     {len(existing_iv):,}")
    print(f"  To download:      {len(todo):,}")
    print(f"  Date range:       {start_dt} → {end_dt}")
    print(f"  Chunk size:       {CHUNK_YEARS} years")
    print(f"  Workers:          {MAX_WORKERS}")
    if also_discharge:
        DISCHARGE_DIR.mkdir(parents=True, exist_ok=True)
        existing_disch = {p.stem for p in DISCHARGE_DIR.glob("*.parquet") if not p.stem.startswith("_")}
        print(f"  Discharge mode:   ON ({len(existing_disch)} already done)")
    print()

    if not todo and not also_discharge:
        print("✓ All stations already downloaded")
        return _build_station_index(stations_df)

    stats = {}
    done = errors = 0

    def download_one(sid: str):
        s = make_session()
        df_iv = download_iv_for_station(sid, start_dt, end_dt, s, PARAM_GAGE_HEIGHT)

        df_disch = None
        if also_discharge and sid not in existing_disch:
            df_disch = download_iv_for_station(sid, start_dt, end_dt, s, PARAM_DISCHARGE)

        return sid, df_iv, df_disch

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(download_one, sid): sid for sid in todo}

        for future in as_completed(futures):
            sid = futures[future]
            try:
                station_id, df_iv, df_disch = future.result()

                if df_iv is not None and len(df_iv) >= 24:
                    out = IV_DIR / f"{station_id}.parquet"
                    df_iv.to_parquet(out, index=False)
                    stats[station_id] = {
                        "n_readings":   len(df_iv),
                        "start_date":   str(df_iv["datetime"].min().date()),
                        "end_date":     str(df_iv["datetime"].max().date()),
                        "pct_complete": round(len(df_iv) / (years * 365 * 24) * 100, 1),
                    }
                    done += 1
                else:
                    stats[station_id] = {"n_readings": 0}
                    errors += 1

                if df_disch is not None and len(df_disch) >= 24:
                    (DISCHARGE_DIR / f"{station_id}.parquet").write_bytes(
                        df_disch.to_parquet(index=False)
                    )

                if done % 25 == 0 or done <= 5:
                    pct = (done + errors + len(existing_iv)) / total * 100
                    print(f"  [{pct:4.0f}%] {done} done, {errors} errors ({sid})")

            except Exception as e:
                stats[futures[future]] = {"n_readings": 0, "error": str(e)}
                errors += 1

    print(f"\n  ✓ Done: {done:,} stations saved ({errors} had no usable data)")
    return _build_station_index(stations_df, stats)


def _build_station_index(
    stations_df: pd.DataFrame,
    download_stats: Optional[dict] = None,
) -> pd.DataFrame:
    records = []
    for sid in stations_df["station_id"].tolist():
        pq  = IV_DIR / f"{sid}.parquet"
        row = stations_df[stations_df["station_id"] == sid].iloc[0].to_dict() \
              if (stations_df["station_id"] == sid).any() else {}

        if pq.exists():
            try:
                df = pd.read_parquet(pq, columns=["datetime", "gage_height_ft"])
                row.update({
                    "n_readings": len(df),
                    "start_date": str(df["datetime"].min().date()),
                    "end_date":   str(df["datetime"].max().date()),
                    "has_data":   True,
                })
            except Exception:
                row.update({"n_readings": 0, "has_data": False})
        elif download_stats and sid in download_stats:
            row.update(download_stats[sid])
            row["has_data"] = download_stats[sid].get("n_readings", 0) > 0
        else:
            row.update({"n_readings": 0, "has_data": False})

        records.append(row)

    index_df = pd.DataFrame(records)
    index_path = IV_DIR / "_station_index.csv"
    index_df.to_csv(index_path, index=False)
    return index_df


# ─── Quick Test ───────────────────────────────────────────────────────────────

def quick_test(session: requests.Session) -> bool:
    TEST_STATIONS = ["08158000", "08075000", "08167500"]
    TEST_START    = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    TEST_END      = datetime.now().strftime("%Y-%m-%d")

    print("\n[TEST] Validating USGS IV API (3 known stations, 30-day window)...")
    ok = 0
    for sid in TEST_STATIONS:
        df = _fetch_iv_window(sid, TEST_START, TEST_END, PARAM_GAGE_HEIGHT, session)
        if df is not None and len(df) > 0:
            print(f"  ✓ {sid}: {len(df)} hourly readings")
            ok += 1
        else:
            print(f"  ✗ {sid}: no data")
    return ok >= 2


# ─── Main ─────────────────────────────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(description="Download USGS IV gage height data for Texas")
    parser.add_argument("--years",     type=int,  default=DEFAULT_YEARS,
                        help=f"Years of history to download (default: {DEFAULT_YEARS})")
    parser.add_argument("--stations",  type=str,  default=None,
                        help="Comma-separated station IDs (default: all TX active stations)")
    parser.add_argument("--workers",   type=int,  default=MAX_WORKERS,
                        help=f"Parallel download threads (default: {MAX_WORKERS})")
    parser.add_argument("--discharge", action="store_true",
                        help="Also download discharge (00060) to data/raw/usgs_discharge/")
    parser.add_argument("--test",      action="store_true",
                        help="Run quick API test only (3 stations, 30 days)")
    return parser.parse_args()


def run():
    args = parse_args()

    print("=" * 70)
    print("USGS IV DATA DOWNLOADER — Texas Flood Forecast Project")
    print("=" * 70)
    print(f"  Gage height:  param {PARAM_GAGE_HEIGHT} → data/raw/usgs_iv/")
    if args.discharge:
        print(f"  Discharge:    param {PARAM_DISCHARGE} → data/raw/usgs_discharge/")
    print(f"  History:      {args.years} years (chunks of {CHUNK_YEARS})")
    print(f"  Resolution:   15-min readings resampled to hourly")
    print()

    session = make_session()

    if not quick_test(session):
        print("\n✗ USGS IV API test failed. Check internet connection.")
        sys.exit(1)

    if args.test:
        print("\n✓ Quick test passed. Run without --test to download all stations.")
        return

    end_dt   = datetime.now().strftime("%Y-%m-%d")
    start_dt = (datetime.now() - timedelta(days=args.years * 365)).strftime("%Y-%m-%d")

    if args.stations:
        station_ids = [s.strip() for s in args.stations.split(",")]
        print(f"\nMode: specific stations ({len(station_ids)} provided)")
        stations_df = pd.DataFrame({"station_id": station_ids})
        try:
            meta = discover_tx_stations(session)
            matched = meta[meta["station_id"].isin(station_ids)]
            if len(matched) > 0:
                stations_df = matched.copy()
        except Exception:
            pass
    else:
        print("\nMode: all active TX gauge stations")
        try:
            stations_df = discover_tx_stations(session)
        except Exception as e:
            print(f"✗ Station discovery failed: {e}")
            sys.exit(1)

    n = len(stations_df)
    est_hrs = n * args.years / CHUNK_YEARS * 0.5 / 60
    print(f"\nStarting: {n:,} stations, {start_dt} → {end_dt}")
    print(f"Estimated time: {est_hrs:.0f}–{est_hrs*2:.0f} minutes at {MAX_WORKERS} workers\n")

    t0 = time.time()
    index_df = download_all_stations(
        stations_df, start_dt, end_dt,
        years=args.years,
        also_discharge=args.discharge,
    )
    elapsed = time.time() - t0

    has_data = index_df.get("has_data", pd.Series(False, index=index_df.index))
    ok = has_data.sum() if hasattr(has_data, "sum") else 0
    total_readings = index_df.get("n_readings", pd.Series(0)).sum()

    print(f"\n{'=' * 70}")
    print("✓ DOWNLOAD COMPLETE")
    print(f"{'=' * 70}")
    print(f"  Stations with data:    {ok:,}")
    print(f"  Total hourly readings: {total_readings:,.0f}")
    print(f"  Elapsed:               {elapsed / 60:.1f} min")
    print(f"  Index:                 {IV_DIR}/_station_index.csv")
    print(f"\nNext step: python3 scripts/11_compute_flood_stages.py")


if __name__ == "__main__":
    run()
