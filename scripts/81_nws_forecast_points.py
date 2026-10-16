#!/usr/bin/env python3
"""
Which FlowWatch gauges are also NWS river forecast points?

FlowWatch is meant to sit beside NWS, not replace it — and at the gauges
where NWS's River Forecast Centers issue a forecast, an emergency manager
should see that forecast next to this system's. On 16 Oct 2026 NWS forecast
the Pease River near Vernon to crest at 17.0 ft (its moderate stage) while
this model, which has no upstream gauge for it, forecast a flat 14.7 ft; an
EM looking only at FlowWatch would not have known NWS expected more.

This maps each FlowWatch gauge to its NWS gauge (the National Water
Prediction Service, api.water.noaa.gov/nwps): every NWPS gauge in a Texas
bounding box within 2 km of one of ours, confirmed by NWPS's own usgsId.
The API reads the map and attaches NWS's current forecast to /live
(scripts/14 nws_river_forecast).

Usage:
  python3 scripts/81_nws_forecast_points.py
Output:
  data/raw/nws_forecast_points.csv (station_id, lid, nws_name, distance_m,
                                    forecast_point)
"""

import csv
import importlib
import math
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent))

NWPS = "https://api.water.noaa.gov/nwps/v1"
BBOX = {"bbox.xmin": -106.7, "bbox.ymin": 25.8, "bbox.xmax": -93.5, "bbox.ymax": 36.6, "srid": "EPSG_4326"}
MAX_M = 2000.0
HEADERS = {"User-Agent": "TX-FloodForecast-API/1.0"}


def dist_m(a, b, c, d):
    r = 6371000.0
    p1, p2 = math.radians(a), math.radians(c)
    dp, dl = p2 - p1, math.radians(d - b)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def main() -> int:
    api = importlib.import_module("14_forecast_api")
    ours = {sid: (float(st["latitude"]), float(st["longitude"]))
            for sid, st in api.STAGES.items() if st.get("latitude") and st.get("longitude")}
    gauges = requests.get(f"{NWPS}/gauges", params=BBOX, timeout=120, headers=HEADERS).json()["gauges"]
    print(f"{len(gauges)} NWPS gauges in the box; {len(ours)} FlowWatch gauges")
    rows = []
    for g in gauges:
        lat, lon = g.get("latitude"), g.get("longitude")
        if lat is None or lon is None:
            continue
        near = min(((dist_m(lat, lon, *ll), sid) for sid, ll in ours.items()), default=None)
        if not near or near[0] > MAX_M:
            continue
        try:
            d = requests.get(f"{NWPS}/gauges/{g['lid']}", timeout=60, headers=HEADERS).json()
        except (requests.RequestException, ValueError):
            continue
        usgs = str(d.get("usgsId") or "").strip()
        if not usgs:
            continue
        sid = usgs.zfill(8) if len(usgs) <= 8 else usgs.zfill(10)
        if sid not in ours:
            continue
        rows.append({"station_id": sid, "lid": g["lid"], "nws_name": d.get("name", ""),
                     "distance_m": round(dist_m(lat, lon, *ours[sid])),
                     "forecast_point": bool((g.get("pedts") or {}).get("forecast"))})
        time.sleep(0.2)
    out = api.DATA_DIR / "raw/nws_forecast_points.csv"
    tmp = out.with_suffix(".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["station_id", "lid", "nws_name", "distance_m", "forecast_point"])
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: r["station_id"]))
    tmp.replace(out)
    official = {s for s, st in api.STAGES.items() if st.get("source") in ("nws", "nws_spatial")}
    fp = [r for r in rows if r["forecast_point"]]
    print(f"{len(rows)} FlowWatch gauges matched to an NWS gauge by usgsId; {len(fp)} are NWS forecast "
          f"points ({sum(r['station_id'] in official for r in fp)} of them official-stage gauges)")
    print(f"✓ {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
