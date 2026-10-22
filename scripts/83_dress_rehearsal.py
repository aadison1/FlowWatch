#!/usr/bin/env python3
"""
Dress rehearsal: a real flood through the whole paging loop, start to end.

The live-path replays (scripts/76, 78–80) run the forecast and scripts/33's
paging rule, but not scripts/33 itself — its state file, its episodes
(NEW / ESCALATION / REMINDER / ALL_CLEAR), its fresh-forecast recheck, its
delivery and audit log. This runs the real dispatcher, unmodified, every 15
minutes of simulated time through the Kerr County flood of 4 July 2025:

  - each step builds, from USGS's archived readings as they stood 42 min
    earlier (the data age today), exactly what the API would have served —
    /forecast/statewide (the slim snapshot) and /live/{id} — via scripts/78's
    LivePath (the real parser, features, model, upstream wave, horizons);
  - scripts/33's main() runs with its clock pinned to that moment, its own
    state file and audit log, and its webhook pointed at a receiver here;
  - every page that arrives is kept, with what the river was doing.

Not simulated: the network to USGS (archive instead of live) and rainfall
(withheld, as in all replays). The dispatcher, its state machine, its
rendering and its HTTP delivery are the shipped code.

Usage (bundle + network):
  python3 scripts/83_dress_rehearsal.py                       # Kerr County, 4-5 July 2025
  python3 scripts/83_dress_rehearsal.py --name dallas2024 \
      --gauges 08057000,08057200,08055500,08061540,08057410 \
      --start 2024-05-27T00:00 --end 2024-06-01T00:00
Output:
  data/dress_rehearsal_<name>.json   (falls back to logs/ if data/ is absent)
"""

import argparse
import importlib
import json
import sys
import tempfile
import threading
import urllib.error
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
lpf = importlib.import_module("78_live_path_flood_replay")

TARGETS = ["08165500", "08166200", "08167000"]           # Hunt, Kerrville, Comfort
START, END = datetime(2025, 7, 4, 0, 0), datetime(2025, 7, 5, 18, 0)
DELAY_MIN = 42


def snapshot_entry(api, live: dict) -> dict:
    """/forecast/statewide's per-station shape, from a /live response."""
    sid = live["station_id"]
    st = api.STAGES.get(sid) or {}
    return {
        "station_id": sid, "current_severity": live["current_severity"],
        "current_height_ft": live["current_height_ft"], "peak_severity": live["peak_severity"],
        "threshold_confidence": live["threshold_confidence"],
        "county_code": st.get("county_code", ""), "county_name": st.get("county_name", ""),
        "station_name": st.get("station_name", ""),
        "max_reliable_horizon_h": live.get("max_reliable_horizon_h"),
        "data_status": (live.get("data_quality") or {}).get("status"),
        "gauge_dark_while_rising": (live.get("data_quality") or {}).get("gauge_dark_while_rising", False),
        "upstream_wave": live.get("upstream_wave"),
        "hourly": [{"h": h["horizon_hours"], "severity": h["severity"], "severity_code": h["severity_code"],
                    "height_ft": h["predicted_height_ft"],
                    "p_mod": (h.get("flood_probability") or {}).get("moderate"),
                    "p_maj": (h.get("flood_probability") or {}).get("major")}
                   for h in live["hourly_forecast"]],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--name", default="kerr2025")
    ap.add_argument("--gauges", default=",".join(TARGETS))
    ap.add_argument("--start", default=START.isoformat())
    ap.add_argument("--end", default=END.isoformat())
    ap.add_argument("--dispatch-args", default="", help="extra scripts/33 flags, e.g. --counties 48113")
    args = ap.parse_args()
    targets = [g.strip() for g in args.gauges.split(",") if g.strip()]
    start, end = datetime.fromisoformat(args.start), datetime.fromisoformat(args.end)
    lp = lpf.LivePath()
    api, disp = lp.api, lp.disp
    api.nws_river_forecast = lambda sid: None      # NWS's archive is not replayed; never today's forecast
    raw = {}
    for sid in targets:
        raw.update(lp.fetch(sid, start - timedelta(hours=50), end + timedelta(hours=1)))
    prepared = lp._prepare(raw)
    print(f"archive: {len(raw)} gauges ({', '.join(sorted(raw))})", flush=True)
    missing = [g for g in targets if g not in raw]
    if missing:
        # 22 Oct 2026: the Mac slept mid-run, every fetch failed, and 2,305
        # polls of "empty sweep, refusing" were written as if a result
        sys.exit(f"archive missing {', '.join(missing)} (network?) — not rehearsing on a partial archive")

    received = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            received.append(json.loads(body))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    hook = f"http://127.0.0.1:{srv.server_address[1]}/page"

    work = Path(tempfile.mkdtemp(prefix="flowwatch_rehearsal_"))
    served: dict = {"statewide": None, "live": {}}

    def fake_get_json(path, timeout=None):
        if path.startswith("/forecast/statewide"):
            return served["statewide"]
        if path.startswith("/counties/") and path.endswith("/forecast"):
            fips = path.split("/")[2]
            return {"stations": [v for s, v in served["live"].items()
                                 if (api.STAGES.get(s) or {}).get("county_code") == fips]}
        if path.startswith("/live/"):
            sid = path.split("/")[2].split("?")[0]
            if sid in served["live"]:
                return served["live"][sid]
        raise urllib.error.URLError(f"rehearsal: no {path}")
    disp.get_json = fake_get_json

    steps, t, river = [], start, {}
    while t <= end:
        cutoff = t - timedelta(minutes=DELAY_MIN)
        api._utcnow = (lambda now=t: now)
        lp.view.clear()
        for s, ts in raw.items():
            cut = lp._window(ts, prepared[s], cutoff)
            if cut["values"][0]["value"]:
                p = api._parse_usgs_timeseries(cut)
                if p is not None:
                    lp.view[s] = p
        served["live"] = {}
        for sid in targets:
            if sid in lp.view:
                try:
                    served["live"][sid] = api._live_forecast_uncached(sid, "xgboost")
                except Exception:
                    pass
        served["statewide"] = {"generated_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "age_seconds": 60,
                               "station_count": len(served["live"]),
                               "stations": {s: snapshot_entry(api, v) for s, v in served["live"].items()}}
        river = {s: (v["current_height_ft"], v["current_severity"]) for s, v in served["live"].items()}
        disp.utcnow = (lambda now=t: now.replace(tzinfo=timezone.utc))
        before = len(received)
        sys.argv = ["33", "--state", str(work / "state.json"), "--audit-log", str(work / "alerts.jsonl"),
                    "--webhook", hook, "--webhook-format", "json"] + args.dispatch_args.split()
        try:
            rc = disp.main()
        except SystemExit as e:
            rc = e.code
        for ev in received[before:]:
            ev["_sim_utc"] = str(t)
            ev["_river_now"] = river.get(ev.get("station_id"))
            print(f"{t:%m-%d %H:%M}  {ev['kind']:11s} {ev['severity']:9s} {ev['station_name'][:30]:30s} "
                  f"river {river.get(ev.get('station_id'))}", flush=True)
        steps.append({"t": str(t), "rc": rc, "river": river})
        t += timedelta(minutes=15)
    srv.shutdown()

    out_dir = Path("data") if Path("data").is_dir() else Path("logs")
    out = out_dir / f"dress_rehearsal_{args.name}.json"
    audit = [json.loads(l) for l in (work / "alerts.jsonl").read_text().splitlines() if l.strip()] \
        if (work / "alerts.jsonl").exists() else []
    out.write_text(json.dumps({"pages_received": received, "audit_log_lines": len(audit),
                               "dispatcher_exit_codes": sorted({s["rc"] for s in steps}, key=str),
                               "steps": len(steps)}, indent=1, default=str))
    print(f"{len(received)} pages delivered over {len(steps)} polls; audit log {len(audit)} lines; "
          f"dispatcher exit codes {sorted({s['rc'] for s in steps}, key=str)}")
    print(f"✓ {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
