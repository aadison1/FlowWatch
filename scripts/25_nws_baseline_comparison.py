#!/usr/bin/env python3
"""
Compare this model's warning lead time against what the National Weather
Service actually issued, for the same three named historical events that
scripts/18_backtest_historical_events.py backtests.

Why this exists: docs/historical_event_validation.md can say "the model
would have given 4.0 hours of advance warning," but that number means
nothing to an emergency manager on its own — they already receive NWS
warnings for free. The only question that matters to them is whether this
system says something useful EARLIER, or more specifically, than what
already lands on their desk. That comparison was explicitly listed as
"not yet done" in that document. This script does it.

Source: the Iowa Environmental Mesonet's NWS warning archive (the same
IEM this project already uses for ASOS precipitation in script 15). IEM
archives every NWS VTEC product with issuance timestamps and the actual
warned geometry, which is what makes a real comparison possible.

Method:
  For each event, download every Flash Flood Warning (FF.W) and Flood
  Warning (FL.W) issued by the responsible NWS forecast office during the
  event window, then test which of them actually covered the gauge's
  physical coordinates — not just "was somewhere in the county," but a
  real point-in-polygon test against the warned geometry. The earliest
  such issuance is when NWS first told anyone standing at that gauge that
  they were in trouble. Lead time is measured from there to the gauge's
  observed peak, using exactly the same peak timestamps script 18 uses,
  so both sides of the comparison are measured the same way.

  Both geometry types IEM archives are checked independently:
    - GTYPE=P — the storm-based warning polygon (the precise warned area)
    - GTYPE=C — the county/zone (UGC) the warning was filed against
  They should agree closely; reporting both is a cross-check that the
  point-in-polygon test isn't quietly wrong.

READ docs/nws_baseline_comparison.md BEFORE QUOTING THESE NUMBERS. FF.W
and this model are not the same kind of product and the comparison has
real limits — they are written up there, not here.

Usage:
  python3 scripts/25_nws_baseline_comparison.py

Requires network. Does NOT require the external drive or a trained model
— the model side of the comparison is read from MODEL_RESULTS below.
"""

import json
import sys
import tempfile
from pathlib import Path

import pandas as pd
import requests

try:
    import geopandas as gpd
    from shapely.geometry import Point
except ImportError:
    sys.exit(
        "geopandas/shapely required for the point-in-polygon test.\n"
        "  pip install -r requirements-geo.txt"
    )

IEM_ENDPOINT = "https://mesonet.agron.iastate.edu/cgi-bin/request/gis/watchwarn.py"
TIMEOUT_S = 180

OUT_FILE = Path("data/nws_baseline_comparison.json")

# Phenomena compared, by VTEC code.
#   FF.W — Flash Flood Warning. The short-fuse "flash flooding is imminent
#          or occurring, act now" product. Area-based.
#   FL.W — Flood Warning. Longer-fuse river flooding, and the product
#          usually tied to a specific river gauge via H-VTEC, which makes
#          it the closer conceptual analog to what this model outputs.
PHENOMENA = {"FF": "Flash Flood Warning", "FL": "Flood Warning"}

# ─── Events ───────────────────────────────────────────────────────────────────
#
# station_id / window / peak_utc / model_first_alert_utc are taken from
# scripts/18_backtest_historical_events.py and its v4 run (logs/18_backtest.log)
# so the two documents describe the same runs. All timestamps are UTC —
# script 10 stores USGS data as `pd.to_datetime(dt, utc=True).tz_localize(None)`,
# i.e. converted to UTC and then made naive, so script 18's outputs are UTC
# despite carrying no tzinfo.
#
# !! If the model is retrained, script 18's lead times change and
# !! MODEL_RESULTS below goes stale. Re-run script 18 and update these
# !! three entries, or this comparison silently describes an old model.
# !! (Noted as a retrain step in docs/model_maintenance_policy.md.)
#
# Coordinates are from the USGS site service, not the project's own
# flood_stages.csv, so this script runs without the external drive mounted.
MODEL_VERSION = "v7 (trained 2026-09-28, logs/post_retrain_18.log)"

EVENTS = [
    {
        "name":       "Memorial Day Flood 2015 (Blanco River at Wimberley)",
        "station_id": "08171000",
        "station_name": "Blanco Rv at Wimberley, TX",
        "lat":        29.99438343,
        "lon":        -98.088925,
        "wfo":        "EWX",          # NWS Austin/San Antonio
        "county":     "Hays County, TX",
        "window":     ("2015-05-22", "2015-05-26"),
        "peak_utc":               "2015-05-24 06:00",
        "model_first_alert_utc":  "2015-05-24 04:00",
    },
    {
        "name":       "Hurricane Harvey 2017 (Buffalo Bayou at Houston)",
        "station_id": "08074000",
        "station_name": "Buffalo Bayou at Houston, TX",
        "lat":        29.76022829,
        "lon":        -95.4085505,
        "wfo":        "HGX",          # NWS Houston/Galveston
        "county":     "Harris County, TX",
        "window":     ("2017-08-24", "2017-09-01"),
        "peak_utc":               "2017-08-28 06:00",
        "model_first_alert_utc":  "2017-08-27 17:00",   # v5: 08-28 06:00 (0 h)
    },
    {
        "name":       "Halloween Flood 2013 (Onion Creek nr Driftwood)",
        "station_id": "08158700",
        "station_name": "Onion Ck nr Driftwood, TX",
        "lat":        30.08298924,
        "lon":        -98.0077859,
        "wfo":        "EWX",
        "county":     "Hays County, TX",
        "window":     ("2013-10-29", "2013-11-03"),
        "peak_utc":               "2013-10-31 09:00",
        "model_first_alert_utc":  "2013-10-31 05:00",
    },
]


# ─── IEM fetch ────────────────────────────────────────────────────────────────

def fetch_warnings(wfo: str, start: str, end: str, phenomenon: str, cache_dir: Path):
    """
    Download one NWS forecast office's warnings of a single phenomenon over
    a time window, as a shapefile, and return it as a GeoDataFrame.

    One request per phenomenon deliberately: IEM's `phenomena` parameter
    does NOT accept repeated values as a union (passing FF and FL together
    silently returns FF only, which would have quietly dropped every Flood
    Warning from this comparison without any error).
    """
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    params = {
        "year1": s.year, "month1": s.month, "day1": s.day, "hour1": 0, "minute1": 0,
        "year2": e.year, "month2": e.month, "day2": e.day, "hour2": 0, "minute2": 0,
        "location_group": "wfo",
        "wfo[]": wfo,
        "limitps": "yes",
        "phenomena": phenomenon,
        "significance": "W",
        "accept": "shapefile",
    }

    dest = cache_dir / f"{wfo}_{phenomenon}_{s:%Y%m%d}_{e:%Y%m%d}.zip"
    if not dest.exists():
        r = requests.get(IEM_ENDPOINT, params=params, timeout=TIMEOUT_S)
        r.raise_for_status()
        dest.write_bytes(r.content)

    try:
        gdf = gpd.read_file(f"zip://{dest}")
    except Exception as exc:
        print(f"    ! could not read {phenomenon} shapefile ({exc})")
        return None

    if len(gdf) == 0:
        return gdf

    # Shapefile column names are truncated to 10 chars by the format itself:
    # ETN (not EVENTID), EMERGENC (not IS_EMERGENCY), HV_NWSLI, etc.
    for col in ("ISSUED", "EXPIRED"):
        gdf[col] = pd.to_datetime(gdf[col], format="%Y%m%d%H%M", errors="coerce")
    return gdf


# ─── Analysis ─────────────────────────────────────────────────────────────────

def first_warning_covering(gdf, lon: float, lat: float, before: pd.Timestamp):
    """
    Earliest issuance among warnings whose geometry actually contains the
    gauge and which were issued at or before the observed peak.

    Every row is tested independently rather than deduping to each event's
    initial issuance, because a warning's polygon can be redrawn by follow-up
    statements: an event whose FIRST polygon missed this gauge but whose
    later polygon covered it did not warn this location at initial issuance,
    and crediting it with that earlier time would overstate NWS's lead.
    """
    if gdf is None or len(gdf) == 0:
        return None

    pt = Point(lon, lat)
    hit = gdf[gdf.geometry.notna() & gdf.contains(pt)].copy()
    # When THIS geometry took effect. A storm-based polygon row carries
    # POLY_BEG — the issuance of that particular polygon, which for a
    # follow-up statement's redraw is later than the event's ISSUED. Timing a
    # redraw by ISSUED credits NWS with warning a spot before any polygon
    # covered it (exactly what the docstring above rules out). County/zone
    # rows have no POLY_BEG and keep ISSUED.
    hit["EFFECTIVE"] = hit["ISSUED"]
    if "POLY_BEG" in hit.columns:
        pb = pd.to_datetime(hit["POLY_BEG"], format="%Y%m%d%H%M", errors="coerce")
        hit["EFFECTIVE"] = pb.where(pb.notna(), hit["ISSUED"])
    hit = hit[hit["EFFECTIVE"].notna() & (hit["EFFECTIVE"] <= before)]
    if len(hit) == 0:
        return None

    out = {}
    for gtype, label in (("P", "polygon"), ("C", "county/zone")):
        sub = hit[hit["GTYPE"] == gtype]
        if len(sub) == 0:
            continue
        row = sub.loc[sub["EFFECTIVE"].idxmin()]
        out[label] = {
            "issued_utc": row["EFFECTIVE"].strftime("%Y-%m-%d %H:%M"),
            "etn":        int(row["ETN"]) if pd.notna(row.get("ETN")) else None,
            "n_covering": int(len(sub)),
        }

    # Flash Flood Emergency — the rare, most severe escalation. Worth
    # surfacing separately because it, not a routine FF.W, is the signal
    # that actually moves an emergency manager. Only a polygon row dates it:
    # a county/zone row's EMERGENC is the event's FINAL state stamped with
    # its ORIGINAL issuance, so an FF.W upgraded to an emergency hours later
    # read as an emergency from the first minute (Kerr County 2025: issued
    # 06:14 UTC without emergency wording, upgraded later). When only a
    # county row says so, report that an emergency was declared and that
    # the archive does not say when.
    if "EMERGENC" in hit.columns:
        em = hit[hit["EMERGENC"].astype(str).str.lower().isin(["true", "t", "1"])]
        em_p = em[em["GTYPE"] == "P"]
        if len(em_p) > 0:
            out["emergency"] = {"issued_utc": em_p["EFFECTIVE"].min().strftime("%Y-%m-%d %H:%M")}
        elif len(em) > 0:
            out["emergency"] = {"issued_utc": None,
                                "note": "declared; time not resolvable from the polygon archive"}
    return out


def hours_before(peak: pd.Timestamp, issued: str) -> float:
    return round((peak - pd.Timestamp(issued)).total_seconds() / 3600.0, 2)


def run():
    print("=" * 70)
    print("NWS BASELINE COMPARISON — model lead time vs. actual NWS warnings")
    print("=" * 70)
    print(f"Model: {MODEL_VERSION}")
    print("Source: Iowa Environmental Mesonet NWS VTEC warning archive")
    print("All times UTC.\n")

    results = []
    cache_dir = Path(tempfile.mkdtemp(prefix="nws_baseline_"))

    for ev in EVENTS:
        peak = pd.Timestamp(ev["peak_utc"])
        model_alert = pd.Timestamp(ev["model_first_alert_utc"])
        model_lead = round((peak - model_alert).total_seconds() / 3600.0, 2)

        print("─" * 70)
        print(f"{ev['name']}")
        print(f"  station {ev['station_id']} — {ev['station_name']}")
        print(f"  {ev['county']} | NWS office {ev['wfo']} | "
              f"gauge at {ev['lat']:.4f}, {ev['lon']:.4f}")
        print("─" * 70)
        print(f"  Observed peak:            {peak:%Y-%m-%d %H:%M}")
        print(f"  Model first HIGH/CRITICAL:{model_alert:%Y-%m-%d %H:%M}"
              f"   -> {model_lead:.1f}h lead")
        print()

        ev_result = {
            "event": ev["name"],
            "station_id": ev["station_id"],
            "peak_utc": ev["peak_utc"],
            "model_first_alert_utc": ev["model_first_alert_utc"],
            "model_lead_hours": model_lead,
            "nws": {},
        }

        for code, label in PHENOMENA.items():
            gdf = fetch_warnings(ev["wfo"], *ev["window"], code, cache_dir)
            found = first_warning_covering(gdf, ev["lon"], ev["lat"], peak)

            if not found:
                print(f"  NWS {label} ({code}.W): none covering this gauge "
                      f"at/before peak")
                ev_result["nws"][code] = None
                continue

            entry = {}
            for key in ("polygon", "county/zone"):
                if key in found:
                    lead = hours_before(peak, found[key]["issued_utc"])
                    entry[key] = {**found[key], "lead_hours": lead}
                    print(f"  NWS {label} ({code}.W) [{key:>11}]: "
                          f"{found[key]['issued_utc']}  -> {lead:.1f}h lead "
                          f"({found[key]['n_covering']} covering this gauge)")
            if "emergency" in found and found["emergency"]["issued_utc"]:
                lead = hours_before(peak, found["emergency"]["issued_utc"])
                entry["emergency"] = {**found["emergency"], "lead_hours": lead}
                print(f"  NWS Flash Flood EMERGENCY: "
                      f"{found['emergency']['issued_utc']}  -> {lead:.1f}h lead")
            elif "emergency" in found:
                entry["emergency"] = found["emergency"]
                print(f"  NWS Flash Flood EMERGENCY: {found['emergency']['note']}")
            ev_result["nws"][code] = entry

        # Headline verdict uses the FF.W polygon — the precise warned area,
        # and the product an emergency manager actually acts on.
        ff = (ev_result["nws"].get("FF") or {}).get("polygon")
        print()
        if ff:
            delta = round(model_lead - ff["lead_hours"], 2)
            ev_result["model_minus_nws_ff_hours"] = delta
            if delta > 0:
                print(f"  => Model was EARLIER than the NWS Flash Flood Warning "
                      f"by {delta:.1f}h")
            else:
                print(f"  => NWS Flash Flood Warning was EARLIER than the model "
                      f"by {abs(delta):.1f}h")
        else:
            ev_result["model_minus_nws_ff_hours"] = None
            print("  => No comparable NWS Flash Flood Warning found for this gauge")
        print()

        results.append(ev_result)

    print("=" * 70)
    print("SUMMARY")
    print("=" * 70)
    print(f"{'Event':<46}{'model':>8}{'NWS FF.W':>10}{'delta':>9}")
    for r in results:
        ff = (r["nws"].get("FF") or {}).get("polygon")
        nws_s = f"{ff['lead_hours']:.1f}h" if ff else "none"
        d = r.get("model_minus_nws_ff_hours")
        d_s = f"{d:+.1f}h" if d is not None else "-"
        print(f"{r['event'][:44]:<46}{r['model_lead_hours']:>7.1f}h{nws_s:>10}{d_s:>9}")

    print("\nLead time = hours between issuance and the gauge's observed peak.")
    print("A negative delta means NWS warned first.")
    print("\nSee docs/nws_baseline_comparison.md for what this does and does not")
    print("support — FF.W is an area product and this model is a point forecast,")
    print("and false-alarm rates are compared separately, by scripts/44.")

    try:
        OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
        OUT_FILE.write_text(json.dumps(
            {"model_version": MODEL_VERSION, "events": results}, indent=2))
        print(f"\n✓ Saved {OUT_FILE}")
    except OSError as e:
        # data/ is a symlink to the external drive; not having it mounted
        # shouldn't cost you the run you just waited for.
        print(f"\n⚠  Could not write {OUT_FILE} ({e}) — printed above instead.")


if __name__ == "__main__":
    run()
