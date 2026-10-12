#!/usr/bin/env python3
"""
Basin-average rainfall at every official-stage gauge, from NOAA AORC.

§5h and scripts/63 tested rainfall sampled at points — the gauge itself, its
upstream gauges — and found it adds nothing measurable, even as a perfect
forecast. The one version never tested is the physically correct one: the
depth of rain over the whole contributing area. A convective cell over the
headwaters and none at the outlet reads as zero at a point and as a flood
in a basin average. This builds that quantity, two ways:

  basin   mean over every 1 km AORC cell inside the gauge's NLDI basin
  local   the same, restricted to basin cells within 50 km of the gauge —
          the part whose runoff arrives inside a six-hour forecast window

Basins are clipped to the AORC box below (Texas plus the Red / Canadian /
Pecos headwaters in NM and OK); the far upper Rio Grande in Colorado is
outside it, which only matters for the few main-stem Rio Grande gauges and
not at all for the six-hour question.

Training/measurement data only, like scripts/37. Resumes by year.

Usage:
  python3 scripts/64_basin_rainfall.py basins     # NLDI polygons, ~5 min
  python3 scripts/64_basin_rainfall.py aorc [--start 2007 --end 2025]
Output:
  data/raw/nhd/basins/{station}.geojson
  data/raw/precipitation/aorc_basin/{year}.parquet   (time x {sid}_basin/{sid}_local, inches)
"""

import argparse
import concurrent.futures as cf
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

STAGES_FILE = Path("data/raw/flood_stages.csv")
BASIN_INFO  = Path("data/raw/nhd/station_basin_info.json")
BASIN_DIR   = Path("data/raw/nhd/basins")
OUT_DIR     = Path("data/raw/precipitation/aorc_basin")
BUCKET      = "noaa-nws-aorc-v1-1-1km"
NLDI        = "https://api.water.usgs.gov/nldi/linked-data/comid/{}/basin?simplified=true"
OFFICIAL    = ("nws", "nws_spatial")
BOX         = (25.8, 37.0, -107.0, -93.5)       # lat0, lat1, lon0, lon1
LOCAL_KM    = 50.0
MM_PER_INCH = 25.4


def official_ids() -> list:
    df = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    return sorted(df.loc[df["source"].isin(OFFICIAL), "station_id"].str.strip().str.lstrip("0").unique())


def cmd_basins(args):
    import requests
    BASIN_DIR.mkdir(parents=True, exist_ok=True)
    info = json.loads(BASIN_INFO.read_text())
    ids = official_ids()
    todo = [s for s in ids if not (BASIN_DIR / f"{s}.geojson").exists()]
    print(f"{len(ids)} official gauges, {len(todo)} basins to fetch")
    missing = []

    def fetch(sid):
        rec = info.get(sid) or info.get(sid.zfill(8))
        if not rec or not rec.get("comid"):
            return sid, "no comid"
        for attempt in range(3):
            try:
                r = requests.get(NLDI.format(rec["comid"]), timeout=120)
                if r.status_code == 200:
                    (BASIN_DIR / f"{sid}.geojson").write_text(r.text)
                    return sid, None
                err = f"HTTP {r.status_code}"
            except Exception as e:                       # network: retry, then report
                err = type(e).__name__
            time.sleep(2 * (attempt + 1))
        return sid, err

    with cf.ThreadPoolExecutor(6) as ex:
        for sid, err in ex.map(fetch, todo):
            if err:
                missing.append((sid, err))
    print(f"✓ {len(ids) - len(missing)} basins; missing {len(missing)}: {missing[:10]}")


def grid_weights(lat, lon):
    """
    Two sparse (station x cell) averaging matrices over the AORC box: whole
    basin, and basin within LOCAL_KM of the gauge. Cells are tested by centre.
    """
    from matplotlib.path import Path as MPath
    from scipy import sparse
    stages = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    stages["sid"] = stages["station_id"].str.strip().str.lstrip("0")
    loc = stages.set_index("sid")[["latitude", "longitude"]]
    LON, LAT = np.meshgrid(lon, lat)
    pts = np.column_stack([LON.ravel(), LAT.ravel()])
    sids, rows_b, cols_b, rows_l, cols_l = [], [], [], [], []
    for f in sorted(BASIN_DIR.glob("*.geojson")):
        sid = f.stem
        try:
            geom = json.loads(f.read_text())["features"][0]["geometry"]
        except Exception:
            continue
        polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
        inside = np.zeros(len(pts), bool)
        for poly in polys:
            ring = np.asarray(poly[0])
            x0, y0 = ring.min(0); x1, y1 = ring.max(0)
            cand = np.flatnonzero((pts[:, 0] >= x0) & (pts[:, 0] <= x1) & (pts[:, 1] >= y0) & (pts[:, 1] <= y1))
            if len(cand):
                inside[cand[MPath(ring).contains_points(pts[cand])]] = True
        cells = np.flatnonzero(inside)
        if not len(cells):
            # a basin smaller than one cell: the cell under the gauge
            if sid in loc.index:
                la, lo = loc.loc[sid]
                cells = np.array([np.abs(lat - la).argmin() * len(lon) + np.abs(lon - lo).argmin()])
            else:
                continue
        k = len(sids)
        sids.append(sid)
        rows_b += [k] * len(cells); cols_b += list(cells)
        if sid in loc.index:
            la, lo = loc.loc[sid]
            dy = (pts[cells, 1] - la) * 111.0
            dx = (pts[cells, 0] - lo) * 111.0 * np.cos(np.radians(la))
            near = cells[np.hypot(dx, dy) <= LOCAL_KM]
            if not len(near):
                near = cells[:1]
        else:
            near = cells
        rows_l += [k] * len(near); cols_l += list(near)
    n = len(pts)
    def mean_matrix(r, c):
        m = sparse.csr_matrix((np.ones(len(r), np.float32), (r, c)), shape=(len(sids), n))
        cnt = np.asarray(m.sum(1)).ravel()
        return sparse.diags(1.0 / np.maximum(cnt, 1)).dot(m).tocsc().astype(np.float32)
    return sids, mean_matrix(rows_b, cols_b), mean_matrix(rows_l, cols_l)


def cmd_aorc(args):
    import s3fs
    import xarray as xr
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    fs = s3fs.S3FileSystem(anon=True)
    weights = None
    for year in range(args.start, args.end + 1):
        out = OUT_DIR / f"{year}.parquet"
        if out.exists():
            print(f"{year}: done, skipped")
            continue
        t0 = time.time()
        ds = xr.open_zarr(s3fs.S3Map(f"{BUCKET}/{year}.zarr", s3=fs), consolidated=True)
        lat_all, lon_all = ds["latitude"].values, ds["longitude"].values
        # snap the box to whole chunks so every read is one aligned chunk
        CT, CY, CX = 144, 128, 256
        y0 = (np.searchsorted(lat_all, BOX[0]) // CY) * CY
        y1 = -(-np.searchsorted(lat_all, BOX[1]) // CY) * CY
        x0 = (np.searchsorted(lon_all, BOX[2]) // CX) * CX
        x1 = -(-np.searchsorted(lon_all, BOX[3]) // CX) * CX
        lat, lon = lat_all[y0:y1], lon_all[x0:x1]
        if weights is None or weights[0] != (y0, y1, x0, x1):
            sids, wb, wl = grid_weights(lat, lon)
            weights = ((y0, y1, x0, x1), sids, wb, wl)
            print(f"grid {len(lat)}x{len(lon)}; {len(sids)} basins")
        _, sids, wb, wl = weights
        # raw zarr, not xarray/dask: int16 tenths of a mm, -32767 missing
        import zarr
        var = zarr.open_consolidated(s3fs.S3Map(f"{BUCKET}/{year}.zarr", s3=fs))["APCP_surface"]
        times = ds["time"].values
        nT, nX = len(times), len(lon)
        acc_b = np.zeros((nT, len(sids)), np.float32)
        acc_l = np.zeros((nT, len(sids)), np.float32)
        tiles = [(ty, tx) for ty in range(y0, y1, CY) for tx in range(x0, x1, CX)]
        # column index of each tile's cells in the box-flattened grid
        def tile_cols(ty, tx):
            yy = np.arange(ty - y0, min(ty + CY, y1) - y0)
            xx = np.arange(tx - x0, min(tx + CX, x1) - x0)
            return (yy[:, None] * nX + xx[None, :]).ravel()
        tiles = [(ty, tx, tile_cols(ty, tx)) for ty, tx in tiles]
        tiles = [(ty, tx, wb[:, c].tocsr(), wl[:, c].tocsr()) for ty, tx, c in tiles]
        tiles = [t_ for t_ in tiles if t_[2].nnz or t_[3].nnz]   # skip tiles no basin touches
        def read(args_):
            t, ty, tx = args_
            for attempt in range(4):
                try:
                    a = var[t:t + CT, ty:ty + CY, tx:tx + CX]
                    return np.where(a == -32767, 0, a).astype(np.float32) * 0.1   # mm
                except Exception:
                    time.sleep(2 * (attempt + 1))
            raise RuntimeError(f"AORC read failed {year} t={t} y={ty} x={tx}")
        with cf.ThreadPoolExecutor(12) as ex:
            for t in range(0, nT, CT):
                blocks = ex.map(read, [(t, ty, tx) for ty, tx, _, _ in tiles])
                for (ty, tx, mb, ml), a in zip(tiles, blocks):
                    flat = a.reshape(a.shape[0], -1)
                    acc_b[t:t + a.shape[0]] += (mb @ flat.T).T
                    acc_l[t:t + a.shape[0]] += (ml @ flat.T).T
        df = pd.DataFrame(np.hstack([acc_b, acc_l]) / MM_PER_INCH,
                          columns=[f"{s}_basin" for s in sids] + [f"{s}_local" for s in sids])
        df.insert(0, "datetime", pd.to_datetime(times))
        tmp = out.with_suffix(".tmp.parquet")
        df.to_parquet(tmp, index=False)
        tmp.replace(out)
        print(f"{year}: {len(tiles)} tiles x {-(-nT // CT)} time blocks in {time.time() - t0:.0f}s; "
              f"max basin-hour {df.iloc[:, 1:len(sids) + 1].to_numpy().max():.2f} in")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("basins")
    a = sub.add_parser("aorc")
    a.add_argument("--start", type=int, default=2007)
    a.add_argument("--end", type=int, default=2025)
    args = ap.parse_args()
    {"basins": cmd_basins, "aorc": cmd_aorc}[args.cmd](args)


if __name__ == "__main__":
    main()
