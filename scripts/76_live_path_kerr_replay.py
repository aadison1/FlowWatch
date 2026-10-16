#!/usr/bin/env python3
"""
The Kerr County flood of 4 July 2025, replayed through the LIVE code path.

Every Kerr lead time published so far (scripts/34, 62, 68; docs §5q, §5u)
was measured on dataset rows — hourly means built by scripts/12, the model's
training inputs. The live system builds its inputs from raw USGS readings
instead, and on 2026-10-15 that was found to differ at 5-minute gauges, which
Hunt, Kerrville and Comfort all are (§5v). This replays the real readings of
that morning through the code that actually runs:

  raw USGS readings (5-min, from USGS's archive)
    → scripts/14's parser, feature build, model, upstream-wave flag,
      reliable horizon (the /live response, clock pinned to each moment)
    → scripts/33's paging rule (20% chance of moderate flooding at an hour
      the gauge supports, or an upstream wave; CRITICAL/short calls page at
      once, others hold 60 min to confirm)

every 15 minutes, as the dispatcher polls. Data delay is swept: at decision
time t the system sees readings up to t − D, D ∈ {0, 30, 60} min (live, the
newest reading is a median 42 min old, §5u). Both input rules are run: the
shipped time rule and the pre-2026-10-15 index rule.

Rainfall is withheld (no archive of the live feed; §5h/§5r measured its
value as small). Onset = first raw reading at or above the official moderate
stage. NWS Flash Flood Warning issue times are those of §5q / scripts/68.

Usage (bundle via FLOODWATCH_DATA_DIR / FLOODWATCH_MODELS_DIR; needs network):
  python3 scripts/76_live_path_kerr_replay.py
Output:
  data/kerr2025_live_path_replay.json
"""

import argparse
import copy
import csv
import importlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
api = importlib.import_module("14_forecast_api")
disp = importlib.import_module("33_alert_dispatcher")
rep = importlib.import_module("74_sampling_interval_replay")

OUT = Path("data/kerr2025_live_path_replay.json")
TARGETS = {"08165500": "Guadalupe Rv at Hunt",
           "08166200": "Guadalupe Rv at Kerrville",
           "08167000": "Guadalupe Rv at Comfort"}
# NWS Flash Flood Warning issue times containing each gauge (scripts/68,
# data/kerr2025_upstream_wave.json: onset − lead, onset on hourly rows)
NWS_FFW_UTC = {"08165500": datetime(2025, 7, 4, 8) - timedelta(hours=1.77),
               "08166200": datetime(2025, 7, 4, 11) - timedelta(hours=0.43),
               "08167000": datetime(2025, 7, 4, 15) - timedelta(hours=2.6)}
FETCH = ("2025-07-01T00:00Z", "2025-07-06T00:00Z")
ISSUE = (datetime(2025, 7, 4, 0, 0), datetime(2025, 7, 4, 18, 0))
STEP = timedelta(minutes=15)
DELAYS_MIN = (0, 30, 60)


def fetch_archive(sites):
    import requests
    out = {}
    for i in range(0, len(sites), 50):
        r = requests.get("https://nwis.waterservices.usgs.gov/nwis/iv/", params={
            "sites": ",".join(sites[i:i + 50]), "parameterCd": "00065",
            "startDT": FETCH[0], "endDT": FETCH[1], "format": "json"},
            timeout=120, headers={"User-Agent": "TX-FloodForecast-API/1.0"})
        r.raise_for_status()
        for ts in r.json()["value"]["timeSeries"]:
            sid = ts["sourceInfo"]["siteCode"][0]["value"]
            if ts["values"][0]["value"] and len(ts["values"][0]["value"]) > len(
                    (out.get(sid) or {"values": [{"value": []}]})["values"][0]["value"]):
                out[sid] = ts
        time.sleep(1)
    return out


def readings(ts):
    pts = []
    for v in ts["values"][0]["value"]:
        t = api._parse_usgs_dt(v.get("dateTime"))
        try:
            val = float(v["value"])
        except (TypeError, ValueError):
            continue
        if t is not None and val > -999:
            pts.append((t, val))
    return sorted(pts)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.parse_args()
    layout = Path(api.DATA_DIR) / "raw/upstream_training_layout.csv"
    upstream = set()
    with open(layout, newline="") as f:
        for r in csv.DictReader(f):
            sid = str(r["station_id"]).zfill(8)
            if sid in TARGETS and r.get("upstream_id"):
                u = str(r["upstream_id"]).strip()
                upstream.add(u.zfill(8) if len(u) <= 8 else u.zfill(10))
    sites = sorted(set(TARGETS) | upstream)
    raw = fetch_archive(sites)
    print(f"archive: {len(raw)} of {len(sites)} gauges have readings "
          f"(targets + upstream: {', '.join(sites)})", flush=True)

    onset, peaks, gaps = {}, {}, {}
    for sid in TARGETS:
        pts = readings(raw[sid])
        mod = api.STAGES[sid]["moderate_stage"]
        onset[sid] = next((t for t, v in pts if v >= mod), None)
        peaks[sid] = max(pts, key=lambda p: p[1])
        win = [t for t, _ in pts if ISSUE[0] <= t <= ISSUE[1]]
        gaps[sid] = max(((win[i + 1] - win[i]).total_seconds() / 60 for i in range(len(win) - 1)), default=None)
        print(f"{TARGETS[sid]}: moderate {mod} ft, onset {onset[sid]}, peak {peaks[sid][1]} ft at "
              f"{peaks[sid][0]}, largest reporting gap {gaps[sid]} min", flush=True)

    api.fetch_live_precip = lambda icao: None
    view: dict = {}
    # stub USGS itself; the real fetch_live_usgs wrapper and everything above it run unchanged
    api.fetch_live_usgs_batch = lambda sids, allow_cached=True: {s: view[s] for s in sids if s in view}
    api.fetch_live_usgs_batch_cached = lambda uids: {u: view[u] for u in uids if u in view}
    disp.ALERT_TAU = 0.20
    args = SimpleNamespace(alert_on="probability", reliable_horizon_gate=True, max_horizon=6,
                           upstream_wave=True)
    HIGH = disp.SEV_CODE["HIGH"]

    results = {}
    for rule in ("time", "index"):
        for d in DELAYS_MIN:
            pending, paged, trace = {}, {}, {sid: [] for sid in TARGETS}
            t = ISSUE[0]
            while t <= ISSUE[1]:
                cutoff = t - timedelta(minutes=d)
                api._utcnow = (lambda now=t: now)                  # naive UTC, as the real one
                view.clear()
                for sid, ts in raw.items():
                    cut = rep.truncated(ts, cutoff)
                    if not cut["values"][0]["value"]:
                        continue
                    p = api._parse_usgs_timeseries(cut)
                    if p is not None:
                        view[sid] = rep.index_rule(p, cut) if rule == "index" else p
                for sid in TARGETS:
                    if sid in paged or sid not in view:
                        continue
                    try:
                        fc = api._live_forecast_uncached(sid, "xgboost")
                    except Exception as e:                          # a 404 = no data yet
                        trace[sid].append({"t": str(t), "error": str(e)[:80]})
                        continue
                    h, peak = disp.triggering_horizon(fc, HIGH, disp.paging_horizon(fc, args))
                    h, peak, wave = disp.upstream_trigger(fc, args, h, peak)
                    pmod = [round((x.get("flood_probability") or {}).get("moderate") or 0, 2)
                            for x in fc["hourly_forecast"]]
                    trace[sid].append({"t": str(t), "reading": view[sid]["timestamp"],
                                       "height": fc["current_height_ft"],
                                       "peak_fc_ft": max(x["predicted_height_ft"] for x in fc["hourly_forecast"]),
                                       "p_mod": pmod, "wave": fc.get("upstream_wave") or None,
                                       "trip_h": h})
                    if h is None:
                        pending.pop(sid, None)
                        continue
                    now = t.replace(tzinfo=timezone.utc)
                    if sid not in pending:
                        pending[sid] = {"first_seen_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
                    if disp.confirmed(pending[sid], peak, h, now, 60.0, 4):
                        paged[sid] = {"page_utc": str(t), "horizon_h": h,
                                      "severity": {v: k for k, v in disp.SEV_CODE.items()}[peak],
                                      "by": "upstream wave" if wave else "forecast",
                                      "reading_used_utc": view[sid]["timestamp"]}
                t += STEP
            key = f"{rule}/delay{d}"
            results[key] = {}
            for sid, name in TARGETS.items():
                pg = paged.get(sid)
                lead = (round((onset[sid] - datetime.fromisoformat(pg["page_utc"])).total_seconds() / 3600, 2)
                        if pg and onset[sid] else None)
                results[key][sid] = {"gauge": name, "page": pg, "lead_h": lead, "trace": trace[sid]}
                print(f"{key:14s} {name:28s} page {pg['page_utc'] if pg else '—':20s} "
                      f"{'(' + pg['by'] + ')' if pg else '':16s} lead {lead} h", flush=True)

    out = {"onset_utc": {s: str(v) for s, v in onset.items()},
           "peak": {s: [str(p[0]), p[1]] for s, p in peaks.items()},
           "largest_gap_min_in_window": gaps,
           "nws_ffw_utc": {s: str(v) for s, v in NWS_FFW_UTC.items()},
           "nws_ffw_lead_h": {s: round((onset[s] - NWS_FFW_UTC[s]).total_seconds() / 3600, 2)
                              if onset[s] else None for s in TARGETS},
           "upstream_sites": sorted(upstream), "archive_sites": sorted(raw), "results": results}
    OUT.write_text(json.dumps(out, indent=1, default=str))
    print("NWS FF.W lead vs raw-reading onset:", out["nws_ffw_lead_h"])
    print(f"✓ {OUT}")


if __name__ == "__main__":
    main()
