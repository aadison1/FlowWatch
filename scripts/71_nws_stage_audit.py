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
import os
import sys
import time
from pathlib import Path

import pandas as pd
import requests

API = "https://api.water.noaa.gov/nwps/v1"
# Reads the drive (data/) by default, or a runtime bundle via
# FLOODWATCH_DATA_DIR; writes beside the alert state when FLOODWATCH_STATE_DIR
# is set, which is how scripts/48 runs it weekly on a server (/health then
# reports it as nws_stage_audit).
DATA = Path(os.environ.get("FLOODWATCH_DATA_DIR") or "data")
OUT_DIR = Path(os.environ.get("FLOODWATCH_STATE_DIR") or "data")
STAGES_FILE = DATA / "raw/flood_stages.csv"
OUT_CSV = OUT_DIR / "nws_stage_audit.csv"
LID_MAP = DATA / "raw/nws_lid_usgs_map.csv"
OUT_JSON = OUT_DIR / "nws_stage_audit.json"
# Revisions looked at and deliberately kept until the next retrain (stages
# are model inputs: serving a stage the model was not trained with skews
# that gauge's forecast). An acknowledged revision is reported as such while
# NWS's published values stay exactly as acknowledged; any further change
# flags again.
ACK_FILE = DATA / "raw/nws_stage_ack.json"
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
        # a Texas bounding box (as scripts/81): the nationwide list is the
        # endpoint that times out
        r = s.get(f"{API}/gauges", timeout=180,
                  params={"bbox.xmin": -106.7, "bbox.ymin": 25.8, "bbox.xmax": -93.5,
                          "bbox.ymax": 36.6, "srid": "EPSG_4326"})
        r.raise_for_status()
        tx = [g for g in r.json().get("gauges", []) if (g.get("state") or {}).get("abbreviation") == "TX"]
    except requests.RequestException as e:
        # the nationwide list endpoint times out under load; the Texas lids
        # scripts/44 recorded are the same set, queried one by one
        if not LID_MAP.exists():
            raise SystemExit(f"NWPS gauge list unavailable ({type(e).__name__}) and no {LID_MAP}")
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
    if "usgs_id" not in nws:
        raise SystemExit("NWS stage audit: every NWPS lookup failed — nothing to compare")
    nws = nws[nws["usgs_id"].fillna("") != ""].copy()
    nws["key"] = nws["usgs_id"].str.lstrip("0")
    ours = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    ours["key"] = ours["station_id"].str.strip().str.lstrip("0")
    m = ours.merge(nws, on="key", how="left")
    def classify(r):
        has_nws = any(pd.notna(r[f"nws_{k}"]) for k in CATS)
        official = r["source"] in OFFICIAL
        if official and not has_nws:
            # nws_spatial stages are borrowed from a neighbouring NWS gauge by
            # design: no categories at this site's own lid is expected
            if r["source"] == "nws_spatial":
                return "spatial"
            return "dropped" if pd.notna(r.get("lid")) else "no_nwps_match"
        if not has_nws:
            return "estimated_no_nws"
        if not official:
            return "new"
        diff = [k for k in CATS if (pd.isna(r[f"{k}_stage"]) != pd.isna(r[f"nws_{k}"])) or
                (pd.notna(r[f"{k}_stage"]) and abs(float(r[f"{k}_stage"]) - float(r[f"nws_{k}"])) > TOL_FT)]
        return "revised:" + ",".join(diff) if diff else "same"
    m["status"] = m.apply(classify, axis=1)
    try:
        ack = json.loads(ACK_FILE.read_text()).get("gauges", {})
    except (FileNotFoundError, json.JSONDecodeError):
        ack = {}
    def acknowledged(r):
        a = ack.get(str(r["station_id"]).lstrip("0"))
        if not a or not str(r["status"]).startswith("revised"):
            return r["status"]
        same = all((pd.isna(r[f"nws_{k}"]) and a.get(k) is None) or
                   (pd.notna(r[f"nws_{k}"]) and a.get(k) is not None and abs(float(r[f"nws_{k}"]) - a[k]) <= TOL_FT)
                   for k in CATS)
        return "acknowledged" if same else r["status"]
    m["status"] = m.apply(acknowledged, axis=1)
    m["kind"] = m["status"].str.split(":").str[0]
    cols = ["station_id", "station_name", "source", "county_name", "lid", "status"] + \
           [f"{k}_stage" for k in CATS] + [f"nws_{k}" for k in CATS]
    m[cols].to_csv(OUT_CSV, index=False)
    summary = {"fetched_utc": pd.Timestamp.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "nwps_errors": errs,
               "counts": m["kind"].value_counts().to_dict(),
               "dropped": m[m.kind == "dropped"][cols].to_dict("records"),
               "revised": m[m.kind == "revised"][cols].to_dict("records"),
               "new_official": m[m.kind == "new"][cols].to_dict("records")}
    tmp = OUT_JSON.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(summary, indent=1, default=str))
    tmp.replace(OUT_JSON)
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
