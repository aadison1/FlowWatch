#!/usr/bin/env python3
"""
Check a running FlowWatch end to end, against the project's non-negotiables.

The unit tests prove functions are right on synthetic fixtures. This proves
the deployed thing is right on today's real data: every endpoint answers, and
every forecast it serves carries what CLAUDE.md §2 says every forecast must —
five-class severity, depth in feet, a confidence score with an interval, all
six horizons, the TX-FloodForecast-1.0 payload — plus the operational facts
that have bitten this project before: a statewide sweep that silently covers
a fraction of the gauges, a cache too old to alert from, a dashboard build
pointing at the wrong server.

Run it against a live server (scripts/48), any time:
  python3 scripts/49_system_check.py                      # http://localhost:8001
  python3 scripts/49_system_check.py --base https://...   # a hosted copy
  python3 scripts/49_system_check.py --skip-slow          # no per-county recompute

Exit 0 when nothing FAILs. WARN is for things worth a look that are not wrong
(e.g. the first statewide sweep has not landed yet). --json writes the report.
"""

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SEVERITIES = ["NONE", "LOW", "MODERATE", "HIGH", "CRITICAL"]
HORIZONS = [1, 2, 3, 4, 5, 6]
ALERT_LEVELS = {"NORMAL", "WATCH", "WARNING", "EMERGENCY"}
# Gauges the pitch and the docs lean on. Missing data at one is a WARN (USGS
# outages happen), a malformed answer is a FAIL.
SENTINELS = {
    "08057000": "Trinity Rv at Dallas",
    "08074000": "Buffalo Bayou at Houston",
    "08171000": "Blanco Rv at Wimberley",
    "08158000": "Colorado Rv at Austin",
}
DALLAS_FIPS = "48113"

results = []


def record(status, name, detail=""):
    results.append({"status": status, "check": name, "detail": detail})
    mark = {"PASS": "✓", "WARN": "!", "FAIL": "✗"}[status]
    print(f"  {mark} {status:4s} {name}" + (f" — {detail}" if detail else ""))


def get(base, path, timeout=60, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    t = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        ctype = r.headers.get("Content-Type", "")
    took = time.time() - t
    return (json.loads(raw) if "json" in ctype else raw.decode(errors="replace")), took


def check_forecast(fc: dict, where: str, live: bool) -> list:
    """Every invariant one forecast must satisfy. Returns problems, [] if none."""
    p = []
    hourly = fc.get("hourly_forecast") or []
    if [h.get("horizon_hours") for h in hourly] != HORIZONS:
        p.append(f"horizons {[h.get('horizon_hours') for h in hourly]} != 1..6")
    last_valid = None
    for h in hourly:
        tag = f"T+{h.get('horizon_hours')}h"
        if h.get("severity") not in SEVERITIES:
            p.append(f"{tag} severity {h.get('severity')!r}")
        elif SEVERITIES.index(h["severity"]) != h.get("severity_code"):
            p.append(f"{tag} severity/code mismatch {h.get('severity')}/{h.get('severity_code')}")
        for k in ("predicted_height_ft", "depth_above_action_ft", "confidence_pct"):
            if not isinstance(h.get(k), (int, float)):
                p.append(f"{tag} {k} missing")
        c = h.get("confidence_pct")
        if isinstance(c, (int, float)) and not 0 <= c <= 100:
            p.append(f"{tag} confidence {c} outside 0-100")
        ci = h.get("confidence_interval_ft") or {}
        lo, hi, pred = ci.get("low"), ci.get("high"), h.get("predicted_height_ft")
        if not all(isinstance(v, (int, float)) for v in (lo, hi, pred)):
            p.append(f"{tag} confidence interval missing")
        elif not lo - 0.01 <= pred <= hi + 0.01:
            p.append(f"{tag} interval [{lo}, {hi}] excludes prediction {pred}")
        fp = h.get("flood_probability")
        if fp is None and fc.get("model_name") != "heuristic":
            p.append(f"{tag} flood_probability missing (the dispatcher pages on it)")
        elif fp:
            vals = [v for v in fp.values() if v is not None]
            if any(not 0 <= v <= 1 for v in vals):
                p.append(f"{tag} flood_probability out of [0,1]: {fp}")
            if None not in (fp.get("moderate"), fp.get("major")) and fp["major"] > fp["moderate"] + 1e-6:
                p.append(f"{tag} P(major) exceeds P(moderate): {fp}")
        src = h.get("severity_source")
        if src not in ("height-forecast", "classifier-escalated", "classifier",
                       "threshold-escalated", None):
            p.append(f"{tag} severity_source {src!r}")
        # under the default rule, severity IS the flood class of the forecast
        # height; check that against the stages the response itself carries
        if src == "height-forecast" and isinstance(pred, (int, float)):
            stages = [fc.get(f"{k}_stage_ft") for k in ("action", "minor", "moderate", "major")]
            run, code = -1e18, 0
            for i, v in enumerate(stages):
                if v is None:
                    continue
                run = max(run, v)
                if pred >= run + 0.01:          # displayed height is rounded to 0.01
                    code = i + 1
            if h.get("severity_code") is not None and abs(h["severity_code"] - code) > 1:
                p.append(f"{tag} severity {h.get('severity')} disagrees with forecast height {pred}")
        vt = h.get("valid_time")
        if last_valid and vt and vt <= last_valid:
            p.append(f"{tag} valid_time not increasing")
        last_valid = vt
    if fc.get("peak_severity") not in SEVERITIES:
        p.append(f"peak_severity {fc.get('peak_severity')!r}")
    elif hourly and fc["peak_severity"] != max((h["severity"] for h in hourly
                                                if h.get("severity") in SEVERITIES),
                                               key=SEVERITIES.index, default="NONE"):
        # peak is the worst forecast hour, or the current reading if worse
        if SEVERITIES.index(fc["peak_severity"]) < SEVERITIES.index(fc.get("current_severity", "NONE")):
            p.append("peak_severity milder than current severity")
    if fc.get("alert_level") not in ALERT_LEVELS:
        p.append(f"alert_level {fc.get('alert_level')!r}")
    if fc.get("threshold_confidence") not in ("official", "estimated"):
        p.append(f"threshold_confidence {fc.get('threshold_confidence')!r}")
    em = fc.get("emergency_services_payload") or {}
    if em.get("schema_version") != "TX-FloodForecast-1.0":
        p.append(f"EM payload schema {em.get('schema_version')!r}")
    for k in ("gauge_id", "alert", "data_quality", "horizon_reliability", "coordinates"):
        if k not in em:
            p.append(f"EM payload missing {k}")
    dq = fc.get("data_quality") or {}
    if live and dq.get("status") not in ("OK", "DEGRADED", "STALE", "OUTAGE"):
        p.append(f"live data_quality status {dq.get('status')!r}")
    return p


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default="http://localhost:8001")
    ap.add_argument("--min-stations", type=int, default=700,
                    help="stations the API should know about (800 in the real bundle)")
    ap.add_argument("--min-coverage", type=float, default=0.85,
                    help="fraction of stations a statewide sweep must forecast")
    ap.add_argument("--max-sweep-age-s", type=int, default=1800)
    ap.add_argument("--skip-slow", action="store_true", help="skip the per-county recompute")
    ap.add_argument("--json", default=None, help="write the report here")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    print("=" * 66)
    print(f"FLOWWATCH SYSTEM CHECK  {base}  {datetime.now(timezone.utc):%Y-%m-%d %H:%M}Z")
    print("=" * 66)

    # ── health ────────────────────────────────────────────────────
    try:
        h, took = get(base, "/health", timeout=15)
    except (urllib.error.URLError, OSError) as e:
        record("FAIL", "API reachable", str(e))
        return finish(args)
    record("PASS" if h.get("model_loaded") else "FAIL", "model loaded",
           f"{h.get('model_type')}, {took*1000:.0f} ms")
    n = h.get("stations_with_stages") or 0
    record("PASS" if n >= args.min_stations else "FAIL", "stations with flood stages",
           f"{n} (need >= {args.min_stations})")
    free = h.get("disk_free_mb")
    if free is not None:
        # Below ~200 MB the snapshot write and the dispatcher's state write
        # start failing (2026-10-07: ENOSPC mid-cycle during a training run).
        record("FAIL" if free < 200 else "WARN" if free < 2048 else "PASS",
               "disk free (where the API writes)", f"{free:,} MB")
    v = h.get("official_validation") or {}
    if not v:
        record("WARN", "published F1", "none served — badge shows the model family only")
    else:
        record("PASS" if "holdout" in (v.get("method") or "") else "WARN", "published F1 measurement",
               f"HIGH {v.get('high_f1')} / CRITICAL {v.get('critical_f1')} — {v.get('method')}")

    # The alerting loop itself (scripts/48 writes it after every dispatch).
    # Absent = no supervisor beside this API (fine for a bare API run).
    dsp = h.get("dispatcher")
    if dsp is None:
        record("WARN", "dispatcher running", "no dispatch status — API running without scripts/48?")
    else:
        bad = dsp.get("stale") or not dsp.get("ok")
        record("FAIL" if bad else "PASS", "dispatcher running",
               f"last run {dsp.get('age_minutes')} min ago, exit {dsp.get('exit_code')}, "
               f"{dsp.get('consecutive_failures')} failures in a row")

    # Rolling live verification (scripts/48 + 72). A live forecast that loses
    # to "the river stays put" on rivers that actually moved means the live
    # pipeline is feeding the model something it was not trained on — the
    # 2026-10-05 failure, which no backtest could see.
    sk = (h.get("live_skill") or {}).get("results", {}).get("T+1h")
    if not sk:
        record("WARN", "live verification", "no rolling score yet (needs a few hours of snapshots)")
    elif (sk.get("moving_forecasts") or 0) >= 200 and sk["mae_moving_ft"] > sk["persistence_mae_moving_ft"]:
        record("WARN", "live verification",
               f"T+1h live MAE {sk['mae_moving_ft']} ft > persistence {sk['persistence_mae_moving_ft']} "
               f"on {sk['moving_forecasts']} moving-river forecasts — check train/serve parity (scripts/53)")
    else:
        record("PASS", "live verification",
               f"T+1h live MAE {sk['mae_ft']} vs persistence {sk['persistence_mae_ft']} ft "
               f"({sk['forecasts']:,} forecasts; moving rivers {sk['mae_moving_ft']} vs {sk['persistence_mae_moving_ft']})")

    # NWS flood stages (scripts/71, weekly via scripts/48): a revised stage
    # means severities and pages judged against an old line — re-run
    # scripts/11 for those gauges and re-export the bundle.
    au = h.get("nws_stage_audit")
    if au is None:
        record("PASS", "NWS stage audit", "not run yet on this server (weekly, first ~2 h after start)")
    else:
        msg = (f"{au.get('same', 0)} official stages match NWS, {au.get('revised', 0)} revised, "
               f"{au.get('dropped', 0)} dropped, {au.get('new_official', 0)} new; as of {au.get('fetched_utc')}")
        try:
            age_d = (datetime.now(timezone.utc) - datetime.strptime(au.get("fetched_utc", ""), "%Y-%m-%dT%H:%M:%SZ")
                     .replace(tzinfo=timezone.utc)).total_seconds() / 86400
        except (TypeError, ValueError):
            age_d = None
        if age_d is None or age_d > 8:
            msg += " — the weekly audit is overdue or unreadable"
        if au.get("nwps_errors"):
            msg += f" — {au['nwps_errors']} NWS lookups failed"
        bad = (au.get("revised") or au.get("dropped") or au.get("nwps_errors")
               or age_d is None or age_d > 8 or (au.get("same") or 0) < 300)
        record("WARN" if bad else "PASS", "NWS stage audit",
               msg + (f" — revised: {', '.join(map(str, au.get('revised_gauges') or []))}"
                      if au.get("revised") else ""))

    ops = h.get("ops")
    if ops is not None:
        pr = ops.get("problems") or []
        record("WARN" if pr else "PASS", "ops checks (hourly)",
               "; ".join(pr) if pr else f"no problems at {ops.get('checked_utc')}")

    # USGS source (scripts/14 §5v). The legacy feed is retired in Q1 2027;
    # until then a demoted source or an old series map is worth a look, not
    # a failure — the other source is answering.
    us = h.get("usgs_source") or {}
    if not us:
        record("WARN", "USGS source", "not reported — API predates the dual-source fetch")
    else:
        demoted = [k for k, v in us.get("sources", {}).items() if v.get("demoted_for_s")]
        age, n = us.get("series_map_age_days"), us.get("series_map_gauges") or 0
        msg = (f"preferred {us.get('preferred_now')} (configured {us.get('configured_primary')}); "
               f"series map {n} gauges, {age} days old")
        if n == 0:
            record("WARN", "USGS source", msg + " — no series map: a failover reads USGS's "
                   "'Primary' sensor, the wrong one at ~17 gauges (run scripts/75)")
        elif demoted:
            record("WARN", "USGS source", msg + f" — demoted after repeated failures: {', '.join(demoted)}")
        elif age is not None and age > 45:
            record("WARN", "USGS source", msg + " — refresh with scripts/75 while the legacy feed answers")
        else:
            record("PASS", "USGS source", msg)

    # ── stations ──────────────────────────────────────────────────
    st, _ = get(base, "/stations")
    stations = st.get("stations", st) if isinstance(st, dict) else st
    record("PASS" if len(stations) >= args.min_stations else "FAIL", "/stations", f"{len(stations)} stations")

    # ── POST /forecast: the arbitrary-reading path ────────────────
    ex, _ = get(base, "/example")
    try:
        fc, took = get(base, "/forecast", method="POST", body=ex["payload"])
        probs = check_forecast(fc, "POST /forecast", live=False)
        record("FAIL" if probs else "PASS", "POST /forecast contract",
               "; ".join(probs[:4]) or f"{took:.1f}s, peak {fc.get('peak_severity')}")
        if fc.get("data_quality", {}).get("status") != "NOT_ASSESSED":
            record("FAIL", "caller-supplied reading is NOT_ASSESSED",
                   f"got {fc.get('data_quality', {}).get('status')}")
    except urllib.error.HTTPError as e:
        record("FAIL", "POST /forecast", f"HTTP {e.code}")

    # ── live forecasts at the gauges the pitch leans on ──────────
    for sid, name in SENTINELS.items():
        try:
            fc, took = get(base, f"/live/{sid}", timeout=90)
        except urllib.error.HTTPError as e:
            record("WARN" if e.code in (404, 503, 502) else "FAIL", f"/live {name}", f"HTTP {e.code}")
            continue
        except (urllib.error.URLError, OSError) as e:
            record("FAIL", f"/live {name}", str(e))
            continue
        probs = check_forecast(fc, name, live=True)
        dq = (fc.get("data_quality") or {}).get("status")
        detail = (f"{fc.get('current_height_ft')} ft now, peak {fc.get('peak_severity')} "
                  f"(T+{fc.get('peak_hour')}h), data {dq}, {took:.1f}s")
        record("FAIL" if probs else ("WARN" if dq not in ("OK",) else "PASS"),
               f"/live {name}", "; ".join(probs[:4]) or detail)

    # ── statewide sweep: coverage and freshness ──────────────────
    try:
        sw, _ = get(base, "/forecast/statewide", timeout=30)
        total, got = sw.get("station_count") or 0, sw.get("forecast_count") or 0
        cov = got / total if total else 0
        age = sw.get("age_seconds")
        record("PASS" if cov >= args.min_coverage else "FAIL", "statewide coverage",
               f"{got}/{total} stations forecast ({cov:.0%}; need {args.min_coverage:.0%})")
        running = sw.get("refresh_running_s")
        fresh = age is not None and age <= args.max_sweep_age_s
        # An old snapshot right after a restart is the disk cache from before
        # the restart, with the first sweep (~20 min) still running: expected,
        # so WARN. An old snapshot with no sweep running, or a sweep that has
        # run far past its usual length, means the refresh loop is broken.
        warming = (not fresh and running is not None
                   and running <= 2 * args.max_sweep_age_s
                   and (h.get("uptime_s") or 0) <= running + 120)
        record("PASS" if fresh else "WARN" if warming else "FAIL", "statewide freshness",
               f"{age}s old (dispatcher refuses > {args.max_sweep_age_s}s)"
               + (f"; first sweep since start running {running}s" if warming else
                  f"; a sweep has been running {running}s" if running is not None else
                  "; no sweep running" if not fresh else ""))
        bad = [sid for sid, s in (sw.get("stations") or {}).items()
               if [x.get("h") for x in s.get("hourly", [])] != HORIZONS
               or any(x.get("severity") not in SEVERITIES for x in s.get("hourly", []))]
        record("FAIL" if bad else "PASS", "statewide per-station shape",
               f"{len(bad)} malformed, e.g. {bad[:3]}" if bad else "all 6 horizons, valid severities")
        roster = sw.get("county_roster") or {}
        record("PASS" if roster.get(DALLAS_FIPS) else "FAIL", "county roster",
               f"Dallas County has {roster.get(DALLAS_FIPS)} gauges on record")
    except urllib.error.HTTPError as e:
        record("WARN" if e.code == 503 else "FAIL", "statewide sweep",
               "first sweep not landed yet (~20 min after start)" if e.code == 503 else f"HTTP {e.code}")

    # ── other endpoints ───────────────────────────────────────────
    try:
        sc, _ = get(base, "/severity/current", timeout=120)
        items = sc.get("stations", sc) if isinstance(sc, dict) else sc
        record("PASS" if len(items) >= args.min_coverage * args.min_stations else "WARN",
               "/severity/current", f"{len(items)} stations")
    except urllib.error.HTTPError as e:
        record("FAIL", "/severity/current", f"HTTP {e.code}")
    co, _ = get(base, "/counties", timeout=60)
    feats = (co.get("features") or co.get("geojson", {}).get("features") or []) if isinstance(co, dict) else []
    # one feature per county that HAS a gauge (196 of Texas's 254); geometry
    # is null by design — consumers join on fips
    n_gauges = sum((f.get("properties") or {}).get("gauge_count", 0) for f in feats)
    record("PASS" if len(feats) >= 190 and n_gauges >= args.min_stations else "FAIL", "/counties",
           f"{len(feats)} gauged counties, {n_gauges} gauges")
    al, _ = get(base, "/alerts/dallas", timeout=120)
    # The response is counts plus official/estimated lists. This used to
    # print len() of the response dict — its 9 keys — as "9 at WARNING+"
    # on a day with no alerts at all.
    if isinstance(al, dict) and "alert_count" in al:
        record("PASS", "/alerts/dallas",
               f"{al['alert_count']} at WARNING+ ({al.get('official_alert_count', '?')} official) "
               f"of {al.get('gauges_checked', '?')} gauges checked")
    else:
        record("FAIL", "/alerts/dallas", "response has no alert_count")
    if not args.skip_slow:
        try:
            cf, took = get(base, f"/counties/{DALLAS_FIPS}/forecast", timeout=240)
            record("PASS", "Dallas county forecast", f"{took:.0f}s")
        except (urllib.error.URLError, OSError) as e:
            record("FAIL", "Dallas county forecast", str(e))

    # ── dashboard ─────────────────────────────────────────────────
    try:
        html, _ = get(base, "/app/", timeout=15)
        js = [s for s in html.split('"') if s.startswith("/app/static/js/main")]
        if not js:
            record("FAIL", "dashboard build", "index.html has no /app/ script — wrong PUBLIC_URL?")
        else:
            bundle_js, _ = get(base, js[0], timeout=15)
            # same-origin build compiles to `null!==""?"":"http://localhost:8001"`
            ok = 'null!==""?""' in bundle_js or "localhost:8001" not in bundle_js
            record("PASS" if ok else "FAIL", "dashboard build", "same-origin API" if ok
                   else "compiled against localhost:8001 — rebuild (scripts/48 --rebuild-web)")
    except urllib.error.HTTPError as e:
        record("WARN", "dashboard", f"/app/ HTTP {e.code} — API is serving no dashboard build")

    # ── dispatcher against this server, sending nothing ───────────
    r = subprocess.run([sys.executable, str(Path(__file__).parent / "33_alert_dispatcher.py"),
                        "--dry-run", "--state", "/dev/null"],
                       env={"FLOODWATCH_API": base, "PATH": "/usr/bin:/bin"},
                       capture_output=True, text=True, timeout=600)
    last = (r.stdout.strip().splitlines() or [""])[-2:]
    if r.returncode == 0:
        record("PASS", "dispatcher dry run", " ".join(x.strip() for x in last))
    elif r.returncode == 3:
        record("WARN", "dispatcher dry run", "refused: statewide sweep too old to alert from")
    else:
        record("FAIL", "dispatcher dry run", f"exit {r.returncode}: {(r.stderr or r.stdout)[-300:]}")

    return finish(args)


def finish(args) -> int:
    fails = sum(r["status"] == "FAIL" for r in results)
    warns = sum(r["status"] == "WARN" for r in results)
    print(f"\n  {len(results) - fails - warns} pass, {warns} warn, {fails} fail")
    if args.json:
        Path(args.json).write_text(json.dumps({"checked_utc": datetime.now(timezone.utc).isoformat(),
                                               "base": args.base, "results": results}, indent=2))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
