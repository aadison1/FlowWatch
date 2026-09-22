#!/usr/bin/env python3
"""
What the precipitation features actually contain.

Found while investigating why §5f's rainfall watch performed so poorly: the
ASOS precipitation archive this project trains on **begins 2016-05-02**, while
the gauge record goes back to 2007. Roughly 45% of the training period has no
rainfall observations at all.

That alone would be a known limitation. The problem is how it is encoded.
`scripts/12` builds the precipitation block like this:

    if precip_window is not None and len(precip_window) >= LOOKBACK_HOURS:
        pw = np.nan_to_num(precip_window, nan=0.0)      # missing -> 0.0 rain
        ...
        feats["has_precip_data"] = 1.0

So a station that has an ASOS mapping gets `has_precip_data = 1` and eight
precipitation features reading exactly 0.0 for every hour before the archive
starts. **Missing rainfall is indistinguishable from no rainfall, and is
labelled as valid data.** During the Halloween 2013 and Memorial Day 2015
floods — two of the three events this project validates against — the model
was told, with confidence, that no rain fell.

To be fair to the existing code, it gets the larger case right: the 465
stations with no ASOS mapping at all are honestly flagged 0, and the model can
learn to ignore their precipitation block. The defect is narrower and sits in
the stations that *do* have a mapping, before their archive begins.

`--compare-aorc` then checks what the rain actually was, against NOAA's AORC
reanalysis (1 km hourly, 1979-present, public on S3 as Zarr). It needs
`zarr` and `s3fs`, which are not in requirements.txt — this is an
investigation, not part of the pipeline — and skips cleanly without them.

Usage:
  python3 scripts/36_precip_coverage_audit.py [--compare-aorc]
Output:
  data/precip_coverage_audit.csv
"""

import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

DATASET_DIR = Path("data/processed/forecast_dataset")
ASOS_DIR    = Path("data/raw/precipitation/asos")
OUT_FILE    = Path("data/precip_coverage_audit.csv")

PRECIP_COLS = ["precip_1h", "precip_3h", "precip_6h", "precip_12h",
               "precip_24h", "precip_48h",
               "max_hourly_precip_6h", "max_hourly_precip_24h"]


def archive_span() -> tuple:
    """Earliest and latest observation in the downloaded ASOS parquets."""
    lo, hi = None, None
    for f in sorted(ASOS_DIR.glob("*.parquet")):
        if f.name.startswith(("_", ".")):
            continue
        try:
            d = pd.read_parquet(f)
        except Exception:
            continue
        tc = next((c for c in d.columns if "time" in c.lower() or "valid" in c.lower()), None)
        if tc is None:
            continue
        s = pd.to_datetime(d[tc], errors="coerce").dropna()
        if not len(s):
            continue
        lo = s.min() if lo is None else min(lo, s.min())
        hi = s.max() if hi is None else max(hi, s.max())
    return lo, hi


# The three events this project validates against, with the gauge coordinates
# scripts/18 uses.
EVENTS = [
    ("08171000", "Blanco R. Wimberley",   29.9938, -98.0886, "2015-05-22", "2015-05-26"),
    ("08158700", "Onion Ck Driftwood",    30.1869, -98.0031, "2013-10-29", "2013-11-03"),
    ("08074000", "Buffalo Bayou Houston", 29.7608, -95.4130, "2017-08-24", "2017-09-01"),
]


def compare_aorc() -> None:
    """
    What the model was told it rained, against what actually fell.

    AORC is a 1 km hourly reanalysis going back to 1979 — it covers the whole
    gauge record, unlike the ASOS archive, and it is gridded rather than a
    point observation at an airport a median of 17 km away (§5f).
    """
    try:
        import s3fs
        import xarray as xr
    except ImportError:
        print("\n  (skipping AORC comparison — needs `pip install zarr s3fs`)")
        return

    print("\n" + "=" * 70)
    print("WHAT THE MODEL WAS TOLD vs WHAT FELL")
    print("=" * 70)
    fs = s3fs.S3FileSystem(anon=True)
    print(f"\n  {'event':24s} {'AORC in':>9s} {'ASOS in':>9s}   verdict")
    for sid, name, lat, lon, t0, t1 in EVENTS:
        try:
            ds = xr.open_zarr(
                s3fs.S3Map(f"noaa-nws-aorc-v1-1-1km/{t0[:4]}.zarr", s3=fs),
                consolidated=True)
            v = ds["APCP_surface"].sel(latitude=lat, longitude=lon, method="nearest")
            aorc_in = float(np.nansum(v.sel(time=slice(t0, t1)).values)) / 25.4
        except Exception as e:
            print(f"  {name:24s} AORC unavailable ({type(e).__name__})")
            continue
        try:
            df = pd.read_parquet(DATASET_DIR / f"{sid}.parquet",
                                 columns=["datetime", "precip_1h", "has_precip_data"])
        except Exception:
            continue
        df["datetime"] = pd.to_datetime(df["datetime"])
        w = df[(df.datetime >= t0) & (df.datetime <= t1)]
        asos_in = float(w.precip_1h.sum())
        flagged = bool((w.has_precip_data.fillna(0) > 0).any())
        verdict = ("flagged as valid data" if flagged and asos_in == 0
                   else "honestly unflagged" if asos_in == 0 else "")
        print(f"  {name:24s} {aorc_in:9.2f} {asos_in:9.2f}   {verdict}")
    print("\n  Every one of these is a flood this project validates against.")


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--compare-aorc", action="store_true",
                    help="check the ASOS record against NOAA AORC reanalysis")
    args = ap.parse_args()

    print("=" * 70)
    print("PRECIPITATION COVERAGE AUDIT")
    print("=" * 70)

    lo, hi = archive_span()
    print(f"\n  ASOS archive spans: {lo} -> {hi}")

    rows = []
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    for i, f in enumerate(files):
        try:
            df = pd.read_parquet(f, columns=["datetime", "precip_1h", "has_precip_data"])
        except Exception:
            continue
        if not len(df):
            continue
        df["datetime"] = pd.to_datetime(df["datetime"])
        wet = df.precip_1h.fillna(0) > 0
        flagged = df.has_precip_data.fillna(0) > 0
        first_wet = df.datetime[wet].min() if wet.any() else pd.NaT
        # Rows the flag calls valid but which predate the archive entirely.
        # Not "dry hours" — hours for which no observation exists.
        fabricated = int((flagged & (df.datetime < lo)).sum()) if lo is not None else 0
        rows.append({
            "station_id": f.stem,
            "rows": len(df),
            "record_start": df.datetime.min(),
            "has_asos_mapping": bool(flagged.any()),
            "frac_flagged": float(flagged.mean()),
            "ever_records_rain": bool(wet.any()),
            "frac_hours_wet": float(wet.mean()),
            "first_rain": first_wet,
            "rows_flagged_before_archive": fabricated,
        })
        if (i + 1) % 200 == 0:
            print(f"  [{i+1:4d}/{len(files)}]")

    d = pd.DataFrame(rows)
    d.to_csv(OUT_FILE, index=False)

    total = int(d["rows"].sum())
    mapped = d[d.has_asos_mapping]
    unmapped = d[~d.has_asos_mapping]
    fab = int(d.rows_flagged_before_archive.sum())

    print("\n" + "=" * 70)
    print("FINDINGS")
    print("=" * 70)
    print(f"\n  stations                                  {len(d)}")
    print(f"  with no ASOS mapping (honestly flagged 0) {len(unmapped)} "
          f"({len(unmapped)/len(d):.0%})  — {int(unmapped['rows'].sum()):,} rows")
    print(f"  with an ASOS mapping                      {len(mapped)} "
          f"— {int(mapped['rows'].sum()):,} rows")
    print(f"\n  total rows                                {total:,}")
    print(f"  rows flagged has_precip_data=1 that PREDATE the archive:")
    print(f"      {fab:,}  ({fab/total:.1%} of the dataset)")
    print("      these read 0.0 rain for all eight precipitation features,")
    print("      and nothing in the row says the data is missing.")

    if len(mapped):
        yrs = mapped.first_rain.dropna().dt.year.value_counts().sort_index()
        print(f"\n  first observed rainfall, by year (mapped stations):")
        for y, n in yrs.items():
            bar = "#" * min(int(n / 3), 50)
            print(f"      {y}  {n:4d}  {bar}")
        print("      The cliff is the download window, not the weather.")

    print(f"\n✓ Saved {OUT_FILE}")

    if args.compare_aorc:
        compare_aorc()


if __name__ == "__main__":
    main()
