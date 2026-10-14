#!/usr/bin/env python3
"""
How old is the newest USGS reading when the live system decides?

Every lead time this project publishes comes from rows built after the fact,
where a forecast "issued" at hour t has every reading through t. Live, the
newest reading at a gauge reaches USGS's service roughly an hour after it was
taken (satellite transmission and processing), so a page computed now is
computed on data that old. NWS's lead times, which they are compared with,
are measured from real issuance. This samples, every 15 minutes, the age of
each official gauge's newest reading — the delay to subtract from backtest
lead times to get the warning an emergency manager would actually receive.

  sample   poll USGS for every gauge in the live snapshot, every 15 min
  report   time-averaged age distribution, and what it does to the shipped
           stream's lead times (data/combined_stream_live.json events_detail)

Usage:
  python3 scripts/73_usgs_latency.py sample --hours 3
  python3 scripts/73_usgs_latency.py report
Output:
  data/usgs_latency_samples.jsonl, data/usgs_latency.json
"""

import argparse
import json
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

API = "http://127.0.0.1:8001"
SAMPLES = Path("data/usgs_latency_samples.jsonl")
OUT = Path("data/usgs_latency.json")
STREAM = Path("data/combined_stream_events.json")
SHIPPED = "live_prob20rhupf6_floor25"


def sample_once():
    snap = json.load(urllib.request.urlopen(f"{API}/forecast/statewide", timeout=120))
    official = sorted(k for k, v in snap["stations"].items() if v.get("threshold_confidence") == "official")
    now = datetime.now(timezone.utc)
    ages = {}
    for i in range(0, len(official), 80):
        url = ("https://waterservices.usgs.gov/nwis/iv/?format=json&period=PT6H&parameterCd=00065&sites="
               + ",".join(official[i:i + 80]))
        try:
            d = json.load(urllib.request.urlopen(url, timeout=90))
        except Exception:
            continue
        for t in d["value"]["timeSeries"]:
            v = [x for x in t["values"][0]["value"] if x["value"] != "-999999"]
            if v:
                ages[t["sourceInfo"]["siteCode"][0]["value"]] = round(
                    (now - datetime.fromisoformat(v[-1]["dateTime"])).total_seconds() / 60, 1)
    return {"utc": now.isoformat(), "n": len(ages), "ages_min": ages}


def cmd_sample(args):
    end = time.time() + args.hours * 3600
    while time.time() < end:
        try:
            s = sample_once()
            with SAMPLES.open("a") as f:
                f.write(json.dumps(s) + "\n")
            a = np.array(list(s["ages_min"].values()))
            print(f"{s['utc'][11:16]} {s['n']} official gauges, median age {np.median(a):.0f} min", flush=True)
        except Exception as e:
            print(f"sample failed: {type(e).__name__}", flush=True)
        time.sleep(900)


def cmd_report(args):
    rows = [json.loads(l) for l in SAMPLES.read_text().splitlines() if l.strip()]
    allages = np.array([a for r in rows for a in r["ages_min"].values()])
    pct = {p: float(np.percentile(allages, p)) for p in (10, 25, 50, 75, 90)}
    print(f"{len(rows)} samples, {len(allages):,} gauge-readings; age of the newest reading (min): "
          + "  ".join(f"p{p} {v:.0f}" for p, v in pct.items()))
    stream = json.loads(STREAM.read_text())
    d = np.array([x for x in _events(stream)], dtype=float)
    lead = np.where(np.isnan(d[:, 2]), -99, d[:, 2])
    out = {"samples": len(rows), "gauge_readings": int(len(allages)),
           "age_min_percentiles": pct, "stream_key": SHIPPED, "floods": int(len(lead)), "operational": {}}
    print(f"\n{SHIPPED}: {len(lead)} floods; backtest lead is in whole hours")
    for delay_h in (0.0, 1.0, round(pct[50] / 60, 2), round(pct[75] / 60, 2), 2.0):
        real = lead - delay_h
        r = {"warned_1h_before": float(np.mean(real >= 1)), "warned_before_onset": float(np.mean(real > 0)),
             "warned_3h_before": float(np.mean(real >= 3)), "median_lead_h": float(np.median(real))}
        out["operational"][f"delay_{delay_h:g}h"] = r
        print(f"  data {delay_h:4.2f} h old: ≥1 h {r['warned_1h_before']:.1%}  before onset "
              f"{r['warned_before_onset']:.1%}  ≥3 h {r['warned_3h_before']:.1%}  median {r['median_lead_h']:.1f} h")
    # The delay to subtract, as a range rather than a point (docs §5u):
    #   + USGS latency: a reading reaches the service 55+ min after it is taken
    #     (this sample's p10), and the reading that tips a forecast can be the
    #     oldest of an hourly batch (up to ~1.7 h)
    #   + alignment: a training row is the MEAN of its hour, labelled by the
    #     hour's start; the same river state is a live reading ~0.5 h later
    # -> 1.25 h to 2.0 h. Lead times are whole hours, so the results are flat
    # across most of that range.
    lo, hi = 1.25, 2.0
    def at(D):
        real = lead - D
        return float(np.mean(real >= 1)), float(np.mean(real > 0)), float(np.median(real))
    a_lo, a_hi = at(lo), at(hi)
    out["live_operation"] = {
        "delay_h": [lo, hi],
        "warned_1h_before": [min(a_lo[0], a_hi[0]), max(a_lo[0], a_hi[0])],
        "warned_before_onset": [min(a_lo[1], a_hi[1]), max(a_lo[1], a_hi[1])],
        "median_lead_h": [min(a_lo[2], a_hi[2]), max(a_lo[2], a_hi[2])],
        "method": "backtest lead (scripts/47, shipped rule) minus 1.25-2.0 h: USGS data latency "
                  "(scripts/73 samples) plus hourly-mean alignment",
    }
    print(f"\nlive operation (delay {lo}-{hi} h): warned >= 1 h {out['live_operation']['warned_1h_before']}, "
          f"before onset {out['live_operation']['warned_before_onset']}, median {out['live_operation']['median_lead_h']} h")
    OUT.write_text(json.dumps(out, indent=1))
    print(f"✓ {OUT}")


def _events(stream):
    """(peak, rise, lead) per flood for the shipped rule, as scripts/47 recorded them."""
    det = stream.get("events_detail", {}).get(SHIPPED)
    det = None if det is None else [[p, float("nan") if r is None else r, float("nan") if l is None else l]
                                    for p, r, l in det]
    if det is None:
        raise SystemExit(f"{STREAM} has no events_detail for {SHIPPED}; re-run scripts/47 (it now saves them)")
    return det


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--hours", type=float, default=3.0)
    sub.add_parser("report")
    args = ap.parse_args()
    {"sample": cmd_sample, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
