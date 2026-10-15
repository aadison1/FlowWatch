#!/usr/bin/env python3
"""
Which series in USGS's new Water Data API is the one the model knows?

The legacy WaterServices IV endpoint — the source of every training row and
every live forecast so far — is being retired (Q1 2027; the WaterServices
test tool says 22 Feb 2027). scripts/14 can already read the replacement
(api.waterdata.usgs.gov, OGC "continuous"), but the new API returns every
gage-height series at a site, and its "Primary" flag is not the series
legacy serves: measured 2026-10-15, at ~20 gauges legacy serves a sensor the
new API calls "Secondary", 14 ft away at one (07332605: 22.63 vs 8.28 ft).
Feeding the model the other sensor would be a silent datum change.

So, while legacy still answers, record for each gauge the new-API series
whose readings reproduce legacy's exactly. The API reads this map first and
trusts the Primary flag only for gauges not in it. Re-run it while legacy
is up (monthly is plenty); a gauge with no legacy data on the day keeps
its previous match, and the running API picks the new file up without a
restart. After legacy is gone the map is frozen at its last good state,
which is the point.

Usage:
  python3 scripts/75_usgs_series_map.py [--hours 48]
Output:
  data/raw/usgs_series_map.csv  (station_id, time_series_id, status, n_common,
                                 match_frac, flagged_primary, n_series,
                                 latitude, longitude)
"""

import argparse
import csv
import importlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

OUT_NAME = "raw/usgs_series_map.csv"
MATCH_TOL_FT = 0.005
MIN_COMMON = 8
MIN_MATCH = 0.95
COLS = ["station_id", "time_series_id", "status", "n_common", "match_frac",
        "flagged_primary", "n_series", "latitude", "longitude"]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--hours", type=int, default=48)
    args = ap.parse_args()
    api = importlib.import_module("14_forecast_api")
    ids = list(api.STAGES)
    period = f"PT{args.hours}H"
    rows = []
    for i in range(0, len(ids), 90):
        chunk = ids[i:i + 90]
        legacy = {}
        for ts in api._request_nwis(chunk, period):
            sid = ts["sourceInfo"]["siteCode"][0]["value"]
            pts = {}
            for v in ts["values"][0]["value"]:
                try:
                    val = float(v["value"])
                except (TypeError, ValueError):
                    continue
                t = api._parse_usgs_dt(v.get("dateTime"))
                if t is not None and val > -999:
                    pts[t] = val
            if pts:
                legacy[sid] = pts
        meta = {}
        for f in api._waterdata_items("time-series-metadata", {
                "monitoring_location_id": ",".join(f"USGS-{s}" for s in chunk),
                "parameter_code": "00065", "statistic_id": "00011",
                "properties": "monitoring_location_id,primary", "limit": 10000}):
            sid = str(f["properties"].get("monitoring_location_id", ""))[5:]
            c = (f.get("geometry") or {}).get("coordinates") or [None, None]
            meta.setdefault(sid, {})[f["id"]] = (f["properties"].get("primary") == "Primary", c[1], c[0])
        series = {}
        for f in api._waterdata_items("continuous", {
                "monitoring_location_id": ",".join(f"USGS-{s}" for s in chunk),
                "parameter_code": "00065", "time": period, "skipGeometry": "true",
                "properties": "monitoring_location_id,time_series_id,time,value", "limit": 50000}):
            p = f["properties"]
            if p.get("value") is None:
                continue
            sid = str(p["monitoring_location_id"])[5:]
            series.setdefault(sid, {}).setdefault(p["time_series_id"], {})[
                api._parse_usgs_dt(p["time"])] = float(p["value"])
        for sid in chunk:
            m = meta.get(sid, {})
            flagged = [k for k, v in m.items() if v[0]]
            lat = lon = None
            for k in flagged + list(m):
                if m[k][1] is not None:
                    lat, lon = m[k][1], m[k][2]
                    break
            row = {"station_id": sid, "time_series_id": "", "status": "", "n_common": 0,
                   "match_frac": "", "flagged_primary": "", "n_series": len(m),
                   "latitude": lat, "longitude": lon}
            if not m:
                row["status"] = "not_in_new_api"
            elif sid not in legacy:
                row["status"] = "no_legacy_data"
            else:
                best = None
                for tsid, pts in series.get(sid, {}).items():
                    common = set(pts) & set(legacy[sid])
                    if not common:
                        continue
                    frac = sum(abs(pts[t] - legacy[sid][t]) <= MATCH_TOL_FT for t in common) / len(common)
                    if best is None or (frac, len(common)) > (best[1], best[2]):
                        best = (tsid, frac, len(common))
                if best and best[2] >= MIN_COMMON and best[1] >= MIN_MATCH:
                    row.update(time_series_id=best[0], status="matched", n_common=best[2],
                               match_frac=round(best[1], 4), flagged_primary=m.get(best[0], (False,))[0])
                else:
                    row.update(status="no_match", n_common=best[2] if best else 0,
                               match_frac=round(best[1], 4) if best else "")
            rows.append(row)
        time.sleep(1)
    out = api.DATA_DIR / OUT_NAME
    out.parent.mkdir(parents=True, exist_ok=True)
    # A gauge legacy has no data for today keeps its earlier match: a quiet
    # or briefly dark gauge must not lose its pinned sensor on a refresh.
    kept = 0
    if out.exists():
        with open(out, newline="") as f:
            prior = {r["station_id"]: r for r in csv.DictReader(f)}
        for r in rows:
            old = prior.get(r["station_id"])
            if r["status"] != "matched" and old and old.get("status") == "matched":
                r.update({k: old[k] for k in COLS})
                r["status"] = "matched"
                kept += 1
    tmp = out.with_suffix(".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(out)
    from collections import Counter
    st = Counter(r["status"] for r in rows)
    not_primary = [r["station_id"] for r in rows if r["status"] == "matched" and not r["flagged_primary"]]
    print(f"{len(rows)} gauges: {dict(st)} ({kept} matches kept from the previous map)")
    print(f"matched to a series the new API does NOT flag Primary: {len(not_primary)} "
          f"({', '.join(not_primary[:30])}{' …' if len(not_primary) > 30 else ''})")
    print(f"✓ {out}")


if __name__ == "__main__":
    main()
