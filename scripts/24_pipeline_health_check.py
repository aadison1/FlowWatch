#!/usr/bin/env python3
"""
Lightweight external-dependency health check — pings every real service
this project's live pipeline depends on (USGS NWIS, IEM ASOS, NWS NWPS)
plus the local API if it's running, and reports pass/fail for each.

This is deliberately NOT an alerting system — no email/SMS, no paging.
That's a real, separate piece of infrastructure to build once hosting is
decided (see docs/model_maintenance_policy.md and CLAUDE.md's roadmap).
This script exists so that gap doesn't stay completely invisible in the
meantime: run it by hand, or on a local cron, and read the output.

Exit code is 0 if everything checked is healthy, 1 otherwise — so it's
already usable as a cron job that only emails you (via `mail` or similar,
external to this script) when something's actually wrong, once you want
that.

Usage:
  python3 scripts/24_pipeline_health_check.py
"""

import sys
import time

import requests

TIMEOUT_S = 15

CHECKS = []


def check(name):
    def decorator(fn):
        CHECKS.append((name, fn))
        return fn
    return decorator


@check("USGS NWIS Instantaneous Values API")
def check_usgs():
    r = requests.get(
        "https://waterservices.usgs.gov/nwis/iv/",
        params={"sites": "08158000", "parameterCd": "00065", "period": "PT1H", "format": "json"},
        timeout=TIMEOUT_S,
    )
    r.raise_for_status()
    data = r.json()
    series = data.get("value", {}).get("timeSeries", [])
    if not series:
        return False, "reachable but returned no time series for a known-good station (08158000)"
    return True, f"OK — {len(series)} series returned"


@check("IEM ASOS precipitation API")
def check_iem():
    r = requests.get(
        "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py",
        params={
            "station": "AUS", "data": "p01i", "year1": 2026, "month1": 1, "day1": 1,
            "year2": 2026, "month2": 1, "day2": 1, "tz": "UTC", "format": "comma",
            "latlon": "no", "direct": "no", "report_type": "1",
        },
        timeout=TIMEOUT_S,
    )
    r.raise_for_status()
    lines = [l for l in r.text.strip().splitlines() if not l.startswith("#")]
    if len(lines) < 1:
        return False, "reachable but returned no data at all"
    return True, "OK"


@check("NWS NWPS gauges API")
def check_nws():
    # No per-lid guess here on purpose — scripts/11's own docstring records
    # that GET /gauges ignores any state filter and always returns the full
    # ~12.7k-gauge national list, needing a much longer timeout than the
    # other checks. Confirming that list loads and looks like gauge data is
    # a reliable "is NWS up" signal without needing to know a specific real
    # lid (an earlier version of this check guessed several plausible-
    # looking Texas lids and got a 404 "could not find gauge ID" on every
    # one — the per-gauge endpoint needs an exact match, not a guess).
    r = requests.get("https://api.water.noaa.gov/nwps/v1/gauges", timeout=120)
    r.raise_for_status()
    gauges = r.json().get("gauges", [])
    if not gauges:
        return False, "reachable but returned an empty gauge list"
    return True, f"OK — {len(gauges)} gauges nationwide"


@check("Local FlowWatch API (if running)")
def check_local_api():
    try:
        r = requests.get("http://localhost:8001/health", timeout=5)
    except requests.exceptions.ConnectionError:
        return None, "not running locally — skipped, not a failure"
    r.raise_for_status()
    body = r.json()
    if not body.get("model_loaded"):
        return False, "API is up but model_loaded=false"
    return True, f"OK — model {body.get('model_type')}, F1 {body.get('mean_severity_f1')}"


def run():
    print("=" * 70)
    print("PIPELINE HEALTH CHECK")
    print("=" * 70)

    any_failed = False
    for name, fn in CHECKS:
        t0 = time.time()
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        elapsed = time.time() - t0

        if ok is None:
            symbol = "—"
        elif ok:
            symbol = "✓"
        else:
            symbol = "✗"
            any_failed = True

        print(f"  [{symbol}] {name:40s} ({elapsed:.1f}s)  {detail}")

    print("=" * 70)
    if any_failed:
        print("RESULT: one or more checks FAILED.")
        sys.exit(1)
    else:
        print("RESULT: all checks passed.")
        sys.exit(0)


if __name__ == "__main__":
    run()
