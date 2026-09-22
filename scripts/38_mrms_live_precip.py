#!/usr/bin/env python3
"""
Live gridded rainfall at every gauge, from MRMS — the serving half of §5g.

`scripts/37` pulls AORC, which is 1 km gridded rainfall covering the whole
gauge record and is the right thing to *train* on. It is a reanalysis, though,
published with months of latency, so it cannot serve. Training on gridded rain
while serving an airport observation a median of 17 km away would be
train/serve skew, and would likely make live forecasts worse rather than
better — the model would lean on a signal that degrades at inference.

MRMS MultiSensor QPE is the matching live product: radar-plus-gauge
precipitation on the same ~1 km CONUS grid, hourly, public on S3, current to
within about an hour. It overlaps AORC from 2020-10 onward, which means the
two can be compared directly rather than assumed equivalent — `--validate`
does exactly that, and reports how far apart they are at the gauge points this
project cares about. That number is the size of the train/serve gap, and it
should be known before anything is retrained on it.

Serving design: one hourly file is ~0.6 MB and decodes in about seven seconds,
so fetching 48 of them per forecast request is not viable. Instead this
maintains a rolling cache — each new hour is fetched once, extracted at all 800
gauge points, and appended. A request then reads a small parquet.

Usage:
  python3 scripts/38_mrms_live_precip.py --hours 48        # refresh the cache
  python3 scripts/38_mrms_live_precip.py --validate 2023-05-01 2023-05-08
Output:
  data/raw/precipitation/mrms/recent.parquet   (time x station, inches)
"""

import argparse
import gzip
import os
import sys
import tempfile
import time
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

STAGES_FILE = Path("data/raw/flood_stages.csv")
AORC_DIR    = Path("data/raw/precipitation/aorc")
OUT_DIR     = Path("data/raw/precipitation/mrms")
CACHE_FILE  = OUT_DIR / "recent.parquet"

BUCKET = "noaa-mrms-pds"
PRODUCT = "CONUS/MultiSensor_QPE_01H_Pass2_00.00"
MM_PER_INCH = 25.4
# MRMS encodes "no radar coverage" and "missing" as large negatives.
MISSING_BELOW = -0.5


def load_gauges() -> pd.DataFrame:
    d = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    d["station_id"] = d.station_id.str.strip().apply(
        lambda s: s.zfill(8) if len(s) <= 8 else s.zfill(10))
    return (d.dropna(subset=["latitude", "longitude"])
             [["station_id", "latitude", "longitude"]]
             .drop_duplicates("station_id").reset_index(drop=True))


def extract(key: str, gauges: pd.DataFrame, fs, xr) -> np.ndarray | None:
    """Rainfall (inches) at each gauge from one hourly MRMS GRIB2."""
    try:
        raw = gzip.decompress(fs.cat(f"{BUCKET}/{key}" if not key.startswith(BUCKET) else key))
    except Exception as e:
        print(f"    fetch failed: {type(e).__name__}", file=sys.stderr)
        return None
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".grib2", delete=False) as fh:
            fh.write(raw)
            tmp = fh.name
        ds = xr.open_dataset(tmp, engine="cfgrib", backend_kwargs={"indexpath": ""})
        da = ds[list(ds.data_vars)[0]]
        vals = da.sel(
            latitude=xr.DataArray(gauges.latitude.values, dims="s"),
            # MRMS longitudes are 0-360; gauge longitudes are negative.
            longitude=xr.DataArray(gauges.longitude.values % 360, dims="s"),
            method="nearest",
        ).values.astype("float32")
    except Exception as e:
        print(f"    decode failed: {type(e).__name__}", file=sys.stderr)
        return None
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    # No-coverage stays NaN rather than becoming 0.0 rain. That conflation is
    # the whole subject of §5g and must not be recreated here.
    vals = np.where(vals < MISSING_BELOW, np.nan, vals)
    return vals / MM_PER_INCH


def keys_for_window(fs, start: datetime, end: datetime) -> list:
    out = []
    day = start.date()
    while day <= end.date():
        prefix = f"{BUCKET}/{PRODUCT}/{day:%Y%m%d}/"
        try:
            out.extend(fs.ls(prefix))
        except Exception:
            pass
        day += timedelta(days=1)
    keep = []
    for k in out:
        stamp = k.rsplit("_", 1)[-1].split(".")[0]      # YYYYMMDD-HHMMSS
        try:
            ts = datetime.strptime(stamp, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if start <= ts <= end:
            keep.append((ts, k))
    return sorted(keep)


def fetch_window(start, end, gauges, fs, xr, label="") -> pd.DataFrame:
    keys = keys_for_window(fs, start, end)
    print(f"  {label}{len(keys)} hourly MRMS files to read")
    rows, stamps = [], []
    for i, (ts, k) in enumerate(keys):
        v = extract(k, gauges, fs, xr)
        if v is None:
            continue
        rows.append(v)
        stamps.append(ts)
        if (i + 1) % 12 == 0:
            print(f"    [{i+1}/{len(keys)}]")
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(np.vstack(rows), columns=gauges.station_id.values)
    df.insert(0, "datetime", pd.to_datetime(stamps).tz_localize(None))
    return df


def validate(start_s: str, end_s: str, gauges, fs, xr) -> None:
    """
    How far apart are MRMS and AORC at these gauges?

    This is the size of the train/serve gap. AORC is what a retrained model
    would learn from; MRMS is what it would be fed live. If they disagree
    badly, training on AORC is a trap.
    """
    start = pd.Timestamp(start_s, tz="UTC").to_pydatetime()
    end = pd.Timestamp(end_s, tz="UTC").to_pydatetime()
    year = start.year
    apath = AORC_DIR / f"{year}.parquet"
    if not apath.exists():
        print(f"  no AORC for {year} at {apath} — run scripts/37 first")
        return

    mrms = fetch_window(start, end, gauges, fs, xr, label="validation window: ")
    if mrms.empty:
        print("  no MRMS data retrieved")
        return

    aorc = pd.read_parquet(apath)
    aorc["datetime"] = pd.to_datetime(aorc["datetime"])
    aorc = aorc[(aorc.datetime >= pd.Timestamp(start_s)) & (aorc.datetime <= pd.Timestamp(end_s))]

    shared_t = sorted(set(mrms.datetime) & set(aorc.datetime))
    shared_s = [c for c in mrms.columns if c != "datetime" and c in aorc.columns]
    if not shared_t or not shared_s:
        print("  no overlapping hours/stations")
        return
    m = mrms.set_index("datetime").loc[shared_t, shared_s].to_numpy(dtype="float64")
    a = aorc.set_index("datetime").loc[shared_t, shared_s].to_numpy(dtype="float64")
    ok = np.isfinite(m) & np.isfinite(a)

    print("\n" + "=" * 66)
    print("MRMS (serving) vs AORC (training) — the train/serve gap")
    print("=" * 66)
    print(f"  {len(shared_t)} hours x {len(shared_s)} gauges, "
          f"{ok.sum():,} comparable cells")
    print(f"  total rainfall   MRMS {m[ok].sum():9.1f} in   AORC {a[ok].sum():9.1f} in"
          f"   ratio {m[ok].sum()/max(a[ok].sum(),1e-9):.3f}")
    wet = ok & ((m > 0.01) | (a > 0.01))
    if wet.sum() > 10:
        corr = np.corrcoef(m[wet], a[wet])[0, 1]
        print(f"  wet-hour correlation                     {corr:.3f}  (n={wet.sum():,})")
        print(f"  median abs difference on wet hours       {np.median(np.abs(m[wet]-a[wet])):.4f} in")
    # storm totals per gauge are what the 6h/24h features actually use
    mt, at = np.nansum(np.where(ok, m, np.nan), 0), np.nansum(np.where(ok, a, np.nan), 0)
    big = at > 0.5
    if big.sum() > 3:
        c2 = np.corrcoef(mt[big], at[big])[0, 1]
        print(f"  per-gauge storm-total correlation        {c2:.3f}  (n={int(big.sum())} gauges)")
    print("\n  High agreement here means training on AORC and serving MRMS is sound.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--hours", type=int, default=48,
                    help="how many recent hours to keep in the serving cache")
    ap.add_argument("--validate", nargs=2, metavar=("START", "END"),
                    help="compare MRMS against AORC over a historical window")
    ap.add_argument("--out", default=str(CACHE_FILE))
    args = ap.parse_args()

    try:
        import s3fs
        import xarray as xr
    except ImportError:
        print("needs `pip install cfgrib eccodes s3fs xarray`", file=sys.stderr)
        return 1

    gauges = load_gauges()
    fs = s3fs.S3FileSystem(anon=True)
    print("=" * 66)
    print("MRMS LIVE PRECIPITATION")
    print("=" * 66)
    print(f"  {len(gauges)} gauges\n")

    if args.validate:
        validate(args.validate[0], args.validate[1], gauges, fs, xr)
        return 0

    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=args.hours)
    t0 = time.time()
    df = fetch_window(start, end, gauges, fs, xr)
    if df.empty:
        print("  no data retrieved")
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        old = pd.read_parquet(out)
        old["datetime"] = pd.to_datetime(old["datetime"])
        df = (pd.concat([old, df], ignore_index=True)
                .drop_duplicates("datetime", keep="last")
                .sort_values("datetime"))
        df = df[df.datetime >= pd.Timestamp(start).tz_localize(None)]
    tmp = out.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, index=False)
    tmp.replace(out)

    vals = df.iloc[:, 1:].to_numpy()
    print(f"\n  cache: {len(df)} hours, {df.datetime.min()} -> {df.datetime.max()}")
    print(f"  {np.isfinite(vals).mean():.1%} of cells have radar coverage, "
          f"{(vals > 0).sum():,} wet gauge-hours")
    print(f"  {out}  ({out.stat().st_size/1e6:.1f} MB)  in {time.time()-t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
