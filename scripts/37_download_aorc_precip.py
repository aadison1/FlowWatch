#!/usr/bin/env python3
"""
Gridded rainfall at every gauge, from NOAA AORC.

§5g established that this project's rainfall channel is effectively empty: the
ASOS archive starts 2016-05-02 against a gauge record from 2007, and missing
hours were encoded as 0.0 rain and flagged as observed. Checked against
reality, the model was told 0.00 in fell during floods that delivered 6.54,
5.84 and 40.62 inches.

AORC is NOAA's Analysis of Record for Calibration: 1 km hourly precipitation
over CONUS, 1979-present, public on S3 as Zarr. It fixes both failures §5f
identified at once — it covers the whole gauge record, and it samples the
gauge's own location rather than an airport a median of 17 km away.

It is cheap, which was not obvious. 800 gauges fall in only **38 distinct
spatial chunks**, and precipitation compresses extremely well (mostly zeros),
so a chunk-year pulls in about two seconds. The whole record is minutes, not
the ~200 GB download a naive chunk-size calculation predicts.

**This is training data, not a serving path.** The API reads live ASOS from
IEM. Swapping the training source without a matching live gridded source
(MRMS QPE) would be train/serve skew, and would likely make live performance
worse rather than better — the model would lean on a signal that degrades at
inference. The immediate purpose is to measure how much rainfall is worth,
honestly, before anyone invests in the live half.

Resumes by year: a year already written is skipped.

Usage:
  python3 scripts/37_download_aorc_precip.py [--start 2007] [--end 2025]
Output:
  data/raw/precipitation/aorc/{year}.parquet   (time x station, inches)
"""

import argparse
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_DIR     = Path("data/raw/precipitation/aorc")
BUCKET      = "noaa-nws-aorc-v1-1-1km"
MM_PER_INCH = 25.4


def load_gauges() -> pd.DataFrame:
    d = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    d["station_id"] = d.station_id.str.strip().apply(
        lambda s: s.zfill(8) if len(s) <= 8 else s.zfill(10))
    d = d.dropna(subset=["latitude", "longitude"])
    return d[["station_id", "latitude", "longitude"]].drop_duplicates("station_id")


def fetch_year(year: int, gauges: pd.DataFrame, fs, xr, s3fs_mod,
               radius_deg: float = 0.0) -> pd.DataFrame:
    """
    Hourly precipitation (inches) for every gauge, one year, as time x station.

    `radius_deg > 0` returns the MEAN over a box of that half-width around each
    gauge instead of the single nearest cell. A flood is driven by rain over
    the contributing basin, not by rain at the outlet, so a point value can be
    the wrong quantity even when it is perfectly accurate. 0.25° is roughly a
    28 km half-width, a crude but honest stand-in for a catchment average.
    """
    store = s3fs_mod.S3Map(f"{BUCKET}/{year}.zarr", s3=fs)
    ds = xr.open_zarr(store, consolidated=True)
    var = ds["APCP_surface"]

    if radius_deg <= 0:
        # Vectorised nearest-neighbour selection: one pass, not 800.
        sel = var.sel(
            latitude=xr.DataArray(gauges.latitude.values, dims="station"),
            longitude=xr.DataArray(gauges.longitude.values, dims="station"),
            method="nearest",
        )
        arr = np.asarray(sel.values, dtype="float32")     # (time, station)
        if arr.shape[0] != ds.sizes["time"]:
            arr = arr.T
    else:
        # One bounding box covering every gauge, pulled once, then averaged
        # per gauge in memory — far cheaper than 800 separate area selections.
        pad = radius_deg
        lo_la, hi_la = gauges.latitude.min() - pad, gauges.latitude.max() + pad
        lo_lo, hi_lo = gauges.longitude.min() - pad, gauges.longitude.max() + pad
        box = var.sel(latitude=slice(lo_la, hi_la), longitude=slice(lo_lo, hi_lo))
        lats = box.latitude.values
        lons = box.longitude.values
        cube = np.asarray(box.values, dtype="float32")    # (time, lat, lon)
        n_t = cube.shape[0]
        arr = np.empty((n_t, len(gauges)), dtype="float32")
        for i, (la, lo) in enumerate(zip(gauges.latitude.values, gauges.longitude.values)):
            ia = np.flatnonzero((lats >= la - pad) & (lats <= la + pad))
            io = np.flatnonzero((lons >= lo - pad) & (lons <= lo + pad))
            if not len(ia) or not len(io):
                arr[:, i] = np.nan
                continue
            arr[:, i] = cube[:, ia[0]:ia[-1] + 1, io[0]:io[-1] + 1].mean(axis=(1, 2))
        del cube

    out = pd.DataFrame(arr / MM_PER_INCH, columns=gauges.station_id.values)
    out.insert(0, "datetime", pd.to_datetime(ds.time.values))
    return out


def transpose(out_dir: Path) -> None:
    """
    Rewrite year-major files as one file per station.

    scripts/12 walks stations one at a time, so it wants a station's whole
    series in a single small read. Going back to 19 year-files per station
    would be ~14k reads; this pays that cost once.
    """
    dest = out_dir / "by_station"
    dest.mkdir(parents=True, exist_ok=True)
    years = sorted(f for f in out_dir.glob("*.parquet") if not f.name.startswith("._"))
    if not years:
        return
    print(f"\n  transposing {len(years)} year-files -> per-station series")
    frames = []
    for f in years:
        d = pd.read_parquet(f)
        d["datetime"] = pd.to_datetime(d["datetime"])
        frames.append(d)
    allyears = pd.concat(frames, ignore_index=True).sort_values("datetime")
    stations = [c for c in allyears.columns if c != "datetime"]
    dt = allyears["datetime"].to_numpy()
    for i, sid in enumerate(stations):
        out = pd.DataFrame({"datetime": dt,
                            "precip_in": allyears[sid].to_numpy(dtype="float32")})
        out.to_parquet(dest / f"{sid}.parquet", index=False)
        if (i + 1) % 200 == 0:
            print(f"    [{i+1}/{len(stations)}]")
    print(f"  wrote {len(stations)} station files to {dest}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--start", type=int, default=2007)
    ap.add_argument("--end", type=int, default=2025)
    ap.add_argument("--out-dir", default=str(OUT_DIR))
    ap.add_argument("--radius-deg", type=float, default=0.0,
                    help="average rainfall over a box of this half-width "
                         "instead of the nearest cell (0.25 ~= 28 km), as a "
                         "stand-in for basin-average rain")
    ap.add_argument("--by-station", action="store_true",
                    help="also write one file per station, which is the shape "
                         "scripts/12 reads")
    args = ap.parse_args()

    try:
        import s3fs
        import xarray as xr
    except ImportError:
        print("needs `pip install zarr s3fs xarray` — deliberately not in "
              "requirements.txt, this is a data-acquisition script",
              file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    gauges = load_gauges()
    print("=" * 70)
    print("AORC GRIDDED PRECIPITATION")
    print("=" * 70)
    print(f"  {len(gauges)} gauges | {args.start}–{args.end} | -> {out_dir}\n")

    fs = s3fs.S3FileSystem(anon=True)
    total_t0 = time.time()
    for year in range(args.start, args.end + 1):
        dest = out_dir / f"{year}.parquet"
        if dest.exists():
            print(f"  {year}  already present, skipping")
            continue
        t0 = time.time()
        try:
            df = fetch_year(year, gauges, fs, xr, s3fs, args.radius_deg)
        except Exception as e:
            print(f"  {year}  FAILED: {type(e).__name__}: {e}")
            continue
        # Write to a temp name first: a kill mid-write would otherwise leave a
        # truncated parquet that the resume logic treats as complete.
        tmp = dest.with_suffix(".parquet.tmp")
        df.to_parquet(tmp, index=False)
        tmp.replace(dest)
        wet = float((df.iloc[:, 1:].to_numpy() > 0).mean())
        print(f"  {year}  {len(df):5d} hours  {wet:6.2%} wet  "
              f"{dest.stat().st_size/1e6:5.1f} MB  {time.time()-t0:5.1f}s")

    if args.by_station:
        transpose(out_dir)

    print(f"\n✓ done in {(time.time()-total_t0)/60:.1f} min")
    # The external drive is exFAT and macOS writes AppleDouble "._name" side
    # files next to every real one; they are not years.
    have = sorted(p.stem for p in out_dir.glob("*.parquet")
                  if not p.name.startswith("._"))
    print(f"  years on disk: {len(have)}  ({have[0] if have else '—'}–{have[-1] if have else '—'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
