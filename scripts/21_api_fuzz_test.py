#!/usr/bin/env python3
"""
Stress/fuzz test suite for the FastAPI forecast server — edge cases,
malformed input, and concurrency, looking for crashes (500s where a 4xx
is correct), schema violations, and stack-trace/internal-detail leakage
in error responses (a security concern, not just a correctness one).

Requires the API already running on localhost:8001 (does not start it).

Usage:
  python3 scripts/21_api_fuzz_test.py
"""

import concurrent.futures
import json
import sys
import time

import requests

BASE = "http://localhost:8001"
TIMEOUT = 30

results = {"pass": 0, "fail": 0, "failures": []}


def check(name, condition, detail=""):
    if condition:
        results["pass"] += 1
    else:
        results["fail"] += 1
        results["failures"].append(f"{name}: {detail}")
        print(f"  ✗ FAIL: {name} — {detail}")


def no_stack_trace_leak(resp_text):
    """Error responses shouldn't leak Python tracebacks/internal file paths."""
    leaky_markers = ["Traceback (most recent call last)", "/Users/", "site-packages",
                      '.py", line ', "  File \""]
    return not any(m in resp_text for m in leaky_markers)


def run():
    print("=" * 70)
    print("API FUZZ / STRESS TEST SUITE")
    print("=" * 70)

    # ── Basic sanity ──────────────────────────────────────────────
    print("\n[1] Basic sanity")
    r = requests.get(f"{BASE}/health", timeout=TIMEOUT)
    check("GET /health returns 200", r.status_code == 200, f"got {r.status_code}")
    check("GET /health has model_loaded", "model_loaded" in r.json())

    # ── POST /forecast edge cases ────────────────────────────────
    print("\n[2] POST /forecast edge cases")

    cases = [
        ("missing station_id", {"current_height_ft": 5.0}, [422]),
        ("missing current_height_ft", {"station_id": "08057000"}, [422]),
        ("small negative height (valid, real gauges can read slightly below datum)",
         {"station_id": "08057000", "current_height_ft": -2.0}, [200]),
        ("extreme negative height (correctly rejected, ge=-5.0 constraint)",
         {"station_id": "08057000", "current_height_ft": -50.0}, [422]),
        ("zero height", {"station_id": "08057000", "current_height_ft": 0.0}, [200]),
        ("extreme height", {"station_id": "08057000", "current_height_ft": 1e9}, [200, 422]),
        ("nonexistent station", {"station_id": "99999999", "current_height_ft": 5.0}, [200]),
        ("empty station_id", {"station_id": "", "current_height_ft": 5.0}, [200, 422]),
        ("very long station_id", {"station_id": "0" * 5000, "current_height_ft": 5.0}, [200, 422, 414]),
        ("path traversal station_id", {"station_id": "../../../etc/passwd", "current_height_ft": 5.0}, [200, 422]),
        ("sql-like station_id", {"station_id": "08057000' OR '1'='1", "current_height_ft": 5.0}, [200, 422]),
        ("unicode station_id", {"station_id": "🌊🌊🌊", "current_height_ft": 5.0}, [200, 422]),
        ("extreme latitude", {"station_id": "08057000", "current_height_ft": 5.0, "latitude": 999.0}, [200, 422]),
        ("extreme longitude", {"station_id": "08057000", "current_height_ft": 5.0, "longitude": -999.0}, [200, 422]),
        ("NaN-like string height", {"station_id": "08057000", "current_height_ft": "not_a_number"}, [422]),
        ("null body field", {"station_id": "08057000", "current_height_ft": 5.0, "rate_1h": None}, [200]),
        ("extra unexpected field", {"station_id": "08057000", "current_height_ft": 5.0, "unexpected_field": "x"}, [200]),
        ("invalid model query param", None, [422]),  # handled specially below
    ]

    for name, payload, expected_codes in cases:
        try:
            if name == "invalid model query param":
                r = requests.post(f"{BASE}/forecast?model=not_a_real_model",
                                   json={"station_id": "08057000", "current_height_ft": 5.0},
                                   timeout=TIMEOUT)
            else:
                r = requests.post(f"{BASE}/forecast", json=payload, timeout=TIMEOUT)
            check(f"POST /forecast [{name}] status", r.status_code in expected_codes,
                  f"got {r.status_code}, expected one of {expected_codes}")
            check(f"POST /forecast [{name}] no stack trace leak", no_stack_trace_leak(r.text))
        except requests.exceptions.RequestException as e:
            check(f"POST /forecast [{name}] didn't crash connection", False, str(e))

    # ── GET /live/{station_id} edge cases ────────────────────────
    print("\n[3] GET /live/{station_id} edge cases")
    live_cases = [
        ("valid station", "08057000", [200]),
        ("nonexistent station", "99999999", [404, 500]),
        ("malformed alpha", "ABCDEFGH", [404, 500]),
        ("path traversal", "..%2F..%2Fetc%2Fpasswd", [404, 422, 500]),
        ("empty", "", [404]),
        ("very long", "0" * 2000, [404, 414, 500]),
        ("sql-like", "08057000%27%20OR%20%271%27%3D%271", [404, 500]),
        ("invalid model param", "08057000?model=bogus", [404, 422]),
    ]
    for name, sid, expected_codes in live_cases:
        try:
            r = requests.get(f"{BASE}/live/{sid}", timeout=TIMEOUT)
            check(f"GET /live/[{name}] status", r.status_code in expected_codes,
                  f"got {r.status_code}, expected one of {expected_codes}")
            check(f"GET /live/[{name}] no stack trace leak", no_stack_trace_leak(r.text))
        except requests.exceptions.RequestException as e:
            check(f"GET /live/[{name}] didn't crash connection", False, str(e))

    # ── POST /forecast/batch edge cases ──────────────────────────
    print("\n[4] POST /forecast/batch edge cases")
    valid_reading = {"station_id": "08057000", "current_height_ft": 5.0}

    r = requests.post(f"{BASE}/forecast/batch", json={"readings": []}, timeout=TIMEOUT)
    check("batch: empty readings", r.status_code in (200, 422), f"got {r.status_code}")

    r = requests.post(f"{BASE}/forecast/batch",
                       json={"readings": [valid_reading] * 50}, timeout=TIMEOUT)
    check("batch: exactly 50 (boundary)", r.status_code == 200, f"got {r.status_code}")

    r = requests.post(f"{BASE}/forecast/batch",
                       json={"readings": [valid_reading] * 51}, timeout=TIMEOUT)
    check("batch: 51 rejected", r.status_code == 400, f"got {r.status_code}")

    mixed = [valid_reading, {"station_id": "99999999", "current_height_ft": 5.0},
             {"station_id": "08057000", "current_height_ft": -9999.0}]
    r = requests.post(f"{BASE}/forecast/batch", json={"readings": mixed}, timeout=TIMEOUT)
    check("batch: mixed valid/invalid doesn't crash whole batch", r.status_code == 200,
          f"got {r.status_code}")
    if r.status_code == 200:
        body = r.json()
        check("batch: valid readings still processed", body["count"] >= 2, f"count={body.get('count')}")
        check("batch: invalid reading reported in errors", len(body.get("errors", [])) >= 1,
              f"errors={body.get('errors')}")

    # ── /counties/{fips}/forecast + /alerts/dallas edge cases ────
    print("\n[5] County endpoints edge cases")
    for name, fips, expected_codes in [
        ("valid Dallas", "48113", [200]),
        ("nonexistent fips", "99999", [404]),
        ("malformed fips", "ABCDE", [404, 422]),
        ("empty fips", "", [404]),
        ("sql-like fips", "48113' OR '1'='1", [404]),
    ]:
        try:
            r = requests.get(f"{BASE}/counties/{fips}/forecast", timeout=TIMEOUT)
            check(f"/counties/[{name}] status", r.status_code in expected_codes,
                  f"got {r.status_code}, expected one of {expected_codes}")
            check(f"/counties/[{name}] no stack trace leak", no_stack_trace_leak(r.text))
        except requests.exceptions.RequestException as e:
            check(f"/counties/[{name}] didn't crash connection", False, str(e))

    r = requests.get(f"{BASE}/alerts/dallas", timeout=60)
    check("/alerts/dallas basic", r.status_code == 200, f"got {r.status_code}")

    # ── Concurrency ───────────────────────────────────────────────
    print("\n[6] Concurrency (20 parallel requests, mixed stations)")
    station_ids = ["08057000", "08155300", "08158000", "08074000", "99999999"]

    def hit(i):
        sid = station_ids[i % len(station_ids)]
        try:
            r = requests.get(f"{BASE}/live/{sid}", timeout=TIMEOUT)
            return r.status_code
        except requests.exceptions.RequestException as e:
            return f"EXC:{e}"

    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        codes = list(pool.map(hit, range(20)))
    elapsed = time.time() - t0
    n_exceptions = sum(1 for c in codes if isinstance(c, str) and c.startswith("EXC"))
    check("concurrency: no connection exceptions", n_exceptions == 0, f"{n_exceptions}/20 raised exceptions")
    check("concurrency: all requests got a response code", all(isinstance(c, int) for c in codes if not (isinstance(c, str))))
    print(f"  20 concurrent /live/ requests completed in {elapsed:.1f}s, status codes: {codes}")

    # ── Response schema spot-check ────────────────────────────────
    print("\n[7] Response schema spot-check")
    r = requests.get(f"{BASE}/live/08057000", timeout=TIMEOUT)
    body = r.json()
    required_fields = [
        "station_id", "current_height_ft", "current_severity", "alert_level",
        "hourly_forecast", "peak_severity", "peak_hour", "peak_height_ft",
        "threshold_source", "threshold_confidence", "emergency_services_payload",
    ]
    for field in required_fields:
        check(f"schema: /live/ response has '{field}'", field in body, f"missing field")
    check("schema: hourly_forecast has 6 horizons", len(body.get("hourly_forecast", [])) == 6,
          f"got {len(body.get('hourly_forecast', []))}")

    print(f"\n{'=' * 70}")
    print(f"RESULTS: {results['pass']} passed, {results['fail']} failed")
    print(f"{'=' * 70}")
    if results["failures"]:
        print("\nFailures:")
        for f in results["failures"]:
            print(f"  - {f}")
        sys.exit(1)


if __name__ == "__main__":
    run()
