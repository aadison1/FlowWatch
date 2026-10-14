#!/usr/bin/env python3
"""
Are this system's flood stages still NWS's flood stages?

Every severity, every page and every published rate is judged against
data/raw/flood_stages.csv. Its official rows came from NWS's NWPS service when
scripts/11 last ran; NWS revises stages, and adds them to gauges that had
none. This fetches today's published categories for every Texas NWPS gauge
and compares, per USGS site:

  revised     official here, and NWS now publishes a different stage
  new         estimated here (calibrated / default / ...), NWS now publishes
              official stages — the gauge could become official and pageable
  dropped     official here, NWS no longer publishes a category for it
  same        official here and unchanged

Read-only: it writes an audit, never flood_stages.csv.

Usage:
  python3 scripts/71_nws_stage_audit.py
Output:
  data/nws_stage_audit.csv, data/nws_stage_audit.json
"""

import concurrent.futures as cf
import json
import sys
import time
from pathlib import Path

import pandas as pd
import requests

API = "https://api.water.noaa.gov/nwps/v1"
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_CSV = Path("data/nws_stage_audit.csv")
LID_MAP = Path("data/raw/nws_lid_usgs_map.csv")
OUT_JSON = Path("data/nws_stage_audit.json")
CATS = ("action", "minor", "moderate", "major")
OFFICIAL = ("nws", "nws_spatial")
TOL_FT = 0.05


def _num(v):
    try:
        v = float(v)
        return None if v <= -999 else v
    except (TypeError, ValueError):
        return None


def fetch_tx() -> pd.DataFrame:
    s = requests.Session()
    try:
        r = s.get(f"{API}/gauges", timeout=180)
        r.raise_for_status()
        tx = [g for g in r.json().get("gauges", []) if (g.get("state") or {}).get("abbreviation") == "TX"]
    except requests.RequestException as e:
        # the nationwide list endpoint times out under load; the Texas lids
        # scripts/44 recorded are the same set, queried one by one
        print(f"NWPS gauge list unavailable ({type(e).__name__}); using {LID_MAP}")
        tx = [{"lid": l} for l in pd.read_csv(LID_MAP)["lid"].dropna().unique()]
    print(f"{len(tx)} Texas NWPS gauges; fetching each one's flood categories...")

    def one(g):
        lid = g.get("lid")
        for attempt in range(3):
            try:
                d = s.get(f"{API}/gauges/{lid}", timeout=60)
                if d.status_code == 200:
                    d = d.json()
                    c = (d.get("flood") or {}).get("categories") or {}
                    return {"lid": lid, "usgs_id": str(d.get("usgsId") or "").strip(),
                            "name": d.get("name"), "wfo": (d.get("wfo") or {}).get("abbreviation"),
                            **{f"nws_{k}": _num((c.get(k) or {}).get("stage")) for k in CATS},
                            "units": ((d.get("flood") or {}).get("stageUnits"))}
            except requests.RequestException:
                pass
            time.sleep(1 + attempt)
        return {"lid": lid, "error": True}

    with cf.ThreadPoolExecutor(8) as ex:
        rows = list(ex.map(one, tx))
    return pd.DataFrame(rows)


def main() -> int:
    nws = fetch_tx()
    errs = int(nws.get("error", pd.Series(dtype=bool)).fillna(False).sum()) if "error" in nws else 0
    nws = nws[nws["usgs_id"].fillna("") != ""].copy()
    nws["key"] = nws["usgs_id"].str.lstrip("0")
    ours = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    ours["key"] = ours["station_id"].str.strip().str.lstrip("0")
    m = ours.merge(nws, on="key", how="left")
    def classify(r):
        has_nws = any(pd.notna(r[f"nws_{k}"]) for k in CATS)
        official = r["source"] in OFFICIAL
        if official and not has_nws:
            return "dropped" if pd.notna(r.get("lid")) else "no_nwps_match"
        if not has_nws:
            return "estimated_no_nws"
        if not official:
            return "new"
        diff = [k for k in CATS if (pd.isna(r[f"{k}_stage"]) != pd.isna(r[f"nws_{k}"])) or
                (pd.notna(r[f"{k}_stage"]) and abs(float(r[f"{k}_stage"]) - float(r[f"nws_{k}"])) > TOL_FT)]
        return "revised:" + ",".join(diff) if diff else "same"
    m["status"] = m.apply(classify, axis=1)
    m["kind"] = m["status"].str.split(":").str[0]
    cols = ["station_id", "station_name", "source", "county_name", "lid", "status"] + \
           [f"{k}_stage" for k in CATS] + [f"nws_{k}" for k in CATS]
    m[cols].to_csv(OUT_CSV, index=False)
    summary = {"fetched_utc": pd.Timestamp.utcnow().isoformat(), "nwps_errors": errs,
               "counts": m["kind"].value_counts().to_dict(),
               "revised": m[m.kind == "revised"][cols].to_dict("records"),
               "new_official": m[m.kind == "new"][cols].to_dict("records")}
    OUT_JSON.write_text(json.dumps(summary, indent=1, default=str))
    print(m["kind"].value_counts().to_string())
    for kind in ("revised", "new", "dropped"):
        sub = m[m.kind == kind]
        if len(sub):
            print(f"\n{kind} ({len(sub)}):")
            for r in sub.itertuples():
                ours_s = [getattr(r, f"{k}_stage") for k in CATS]
                nws_s = [getattr(r, f"nws_{k}") for k in CATS]
                print(f"  {r.station_id:>10s} {str(r.station_name)[:40]:40s} {r.source:20s} ours {ours_s}  NWS {nws_s}")
    print(f"\n✓ {OUT_CSV}, {OUT_JSON}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
