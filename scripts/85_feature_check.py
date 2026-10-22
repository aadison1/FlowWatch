#!/usr/bin/env python3
"""
Every user-facing feature, exercised end to end against real processes.

scripts/49 checks that a running system is healthy; this checks that each
feature *does its job*, with fake receivers standing in for the outside world:

  sinks       the dispatcher's test page through every delivery path — webhook
              as JSON (CAD/EOC), as chat text (Slack / Google Chat), as a Teams
              Adaptive Card, and email over SMTP — each received and parsed;
              a dead webhook must fail (exit 4), a bad setting must refuse (5)
  supervisor  a second, isolated FlowWatch (its own port, bundle copy, state
              and logs) with every timer shortened: the heartbeat must ping,
              the weekly test page must arrive, the hourly ops check must
              report — all to local receivers
  api         every endpoint on the running system (default :8001): shapes,
              the EM payload against its published schema, the rate limit,
              unknown stations, the dashboard

Light on the network (one extra cold-start sweep for the supervisor part)
and on memory (a second API, ~600 MB, for a few minutes).

Usage:
  python3 scripts/85_feature_check.py [--parts sinks,supervisor,api] [--base http://127.0.0.1:8001]
Output:
  logs/85_feature_check.json, and a PASS/FAIL table on stdout (exit 1 on any FAIL)
"""

import argparse
import json
import os
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
RESULTS = []


def record(part, name, ok, detail=""):
    RESULTS.append({"part": part, "check": name, "ok": bool(ok), "detail": str(detail)[:300]})
    print(f"  {'✓ PASS' if ok else '✗ FAIL'}  [{part}] {name}" + (f" — {detail}" if detail else ""), flush=True)


# ── fake outside world ────────────────────────────────────────

class Receiver:
    """HTTP: every POST/GET kept as (path, body)."""

    def __init__(self):
        self.got = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def _take(self):
                n = int(self.headers.get("Content-Length") or 0)
                outer.got.append((self.path, self.rfile.read(n) if n else b"", time.time()))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"OK")
            do_POST = do_GET = _take

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def bodies(self, prefix):
        return [b for p, b, _ in self.got if p.startswith(prefix)]


class SMTPSink:
    """A minimal SMTP server: enough of the protocol for smtplib, messages kept."""

    def __init__(self):
        self.messages = []
        outer = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                rcpt, data = [], None
                self.wfile.write(b"220 flowwatch-test ESMTP\r\n")
                while True:
                    line = self.rfile.readline()
                    if not line:
                        return
                    cmd = line.decode(errors="replace").strip()
                    up = cmd.upper()
                    if up.startswith(("EHLO", "HELO")):
                        self.wfile.write(b"250-flowwatch-test\r\n250 OK\r\n")
                    elif up.startswith("RCPT TO"):
                        rcpt.append(cmd.split(":", 1)[1].strip(" <>"))
                        self.wfile.write(b"250 OK\r\n")
                    elif up == "DATA":
                        self.wfile.write(b"354 go\r\n")
                        buf = []
                        while True:
                            l2 = self.rfile.readline()
                            if l2 in (b".\r\n", b".\n", b""):
                                break
                            buf.append(l2)
                        data = b"".join(buf).decode(errors="replace")
                        outer.messages.append({"rcpt": list(rcpt), "data": data})
                        self.wfile.write(b"250 queued\r\n")
                    elif up.startswith("QUIT"):
                        self.wfile.write(b"221 bye\r\n")
                        return
                    else:
                        self.wfile.write(b"250 OK\r\n")
        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


def clean_env(extra=None):
    """The dispatcher reads its sinks from the environment: start from none."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FLOODWATCH_", "PORT"))}
    env.update(extra or {})
    return env


def run33(args, env, tmp):
    r = subprocess.run([sys.executable, str(SCRIPTS / "33_alert_dispatcher.py"), "--test-page",
                        "--audit-log", str(Path(tmp) / "audit.jsonl")] + args,
                       env=env, capture_output=True, text=True, timeout=120, cwd=REPO)
    return r.returncode, (r.stdout + r.stderr)[-400:]


# ── parts ─────────────────────────────────────────────────────

def part_sinks():
    rx, smtp = Receiver(), SMTPSink()
    tmp = tempfile.mkdtemp(prefix="fw85_")
    for fmt in ("json", "text", "teams"):
        rc, out = run33(["--webhook", rx.url(f"/hook-{fmt}"), "--webhook-format", fmt], clean_env(), tmp)
        bodies = rx.bodies(f"/hook-{fmt}")
        ok, why = rc == 0 and len(bodies) == 1, f"exit {rc}"
        if ok:
            b = json.loads(bodies[0])
            if fmt == "json":
                ok = b.get("kind") == "TEST" and "not a flood alert" in b.get("message", "")
                why = f"kind {b.get('kind')}"
            elif fmt == "text":
                ok = "[TEST]" in b.get("text", "") and "not a flood alert" in b.get("text", "")
                why = b.get("text", "")[:60]
            else:
                att = (b.get("attachments") or [{}])[0]
                ok = (b.get("type") == "message" and att.get("contentType") == "application/vnd.microsoft.card.adaptive"
                      and att.get("content", {}).get("type") == "AdaptiveCard")
                why = "Adaptive Card message" if ok else json.dumps(b)[:120]
        record("sinks", f"webhook ({fmt})", ok, why)
    env = clean_env({"FLOODWATCH_SMTP_HOST": "127.0.0.1", "FLOODWATCH_SMTP_PORT": str(smtp.port),
                     "FLOODWATCH_SMTP_TLS": "none", "FLOODWATCH_SMTP_FROM": "flowwatch@test.example"})
    rc, out = run33(["--email", "duty@test.example, oem@test.example"], env, tmp)
    m = smtp.messages[-1] if smtp.messages else {}
    ok = (rc == 0 and len(smtp.messages) == 1
          and set(m.get("rcpt", [])) == {"duty@test.example", "oem@test.example"}
          and "Subject: [TEST]" in m.get("data", "") and "not a flood alert" in m.get("data", ""))
    record("sinks", "email over SMTP to two recipients", ok,
           f"exit {rc}, {len(smtp.messages)} message(s), rcpt {m.get('rcpt')}")
    rc, out = run33(["--webhook", "http://127.0.0.1:9/dead"], clean_env(), tmp)
    record("sinks", "a dead webhook fails loudly (exit 4)", rc == 4, f"exit {rc}")
    rc, out = run33(["--webhook", rx.url("/x")], clean_env({"FLOODWATCH_WEBHOOK_FORMAT": "text  # chat"}), tmp)
    record("sinks", "a bad setting refuses to run (exit 5)", rc == 5, f"exit {rc}")
    rc, out = run33([], clean_env(), tmp)
    record("sinks", "nothing configured says so (exit 5)", rc == 5, f"exit {rc}")
    audit = (Path(tmp) / "audit.jsonl").read_text().splitlines() if (Path(tmp) / "audit.jsonl").exists() else []
    record("sinks", "every test page is in the audit log", len(audit) >= 4, f"{len(audit)} lines")


def part_supervisor(bundle: Path, port: int, wait_s: int):
    rx = Receiver()
    work = Path(tempfile.mkdtemp(prefix="fw85_sup_"))
    b2 = work / "bundle"
    shutil.copytree(bundle, b2, ignore=shutil.ignore_patterns("var", "cache", "live_verification"))
    (work / "logs").mkdir()
    env = clean_env({
        "FLOODWATCH_HEARTBEAT_URL": rx.url("/hb"), "FLOODWATCH_OPS_HEARTBEAT_URL": rx.url("/ops"),
        "FLOODWATCH_TEST_PAGE_DAYS": "0.001", "FLOODWATCH_OPS_EVERY_S": "90",
        "FLOODWATCH_WEBHOOK": rx.url("/hook"), "FLOODWATCH_WEBHOOK_FORMAT": "json",
        "FLOODWATCH_LOGS_DIR": str(work / "logs"),
    })
    p = subprocess.Popen([sys.executable, "-u", str(SCRIPTS / "48_serve.py"), "--bundle", str(b2),
                          "--port", str(port), "--dispatch-every", "1", "--state-dir", str(work / "var"),
                          "--allow-sleep"], env=env, cwd=REPO,
                         stdout=open(work / "logs" / "serve.log", "w"), stderr=subprocess.STDOUT)
    t0 = time.time()
    try:
        while time.time() - t0 < wait_s:
            hb_ok = [b for pth, b, _ in rx.got if pth == "/hb"]
            test = [json.loads(b) for b in rx.bodies("/hook") if b]
            ops = [pth for pth, _, _ in rx.got if pth.startswith("/ops")]
            if hb_ok and any(t.get("kind") == "TEST" for t in test) and ops:
                break
            time.sleep(10)
        hb = [pth for pth, _, _ in rx.got if pth.startswith("/hb")]
        record("supervisor", "heartbeat pings the monitor", "/hb" in hb,
               f"{hb.count('/hb')} ok, {hb.count('/hb/fail')} fail (fails are normal until the first sweep lands)")
        test = [json.loads(b) for b in rx.bodies("/hook") if b]
        record("supervisor", "scheduled test page arrives", any(t.get("kind") == "TEST" for t in test),
               f"{len(test)} message(s) at the webhook")
        ops = [pth for pth, _, _ in rx.got if pth.startswith("/ops")]
        record("supervisor", "ops check reports to its monitor", bool(ops), f"{ops[:3]}")
        try:
            h = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=15))
            d = h.get("dispatcher") or {}
            record("supervisor", "/health reports the dispatcher", bool(d.get("last_run_utc")),
                   f"exit {d.get('exit_code')}, restarts {d.get('api_restarts_24h')}, API {d.get('api_rss_mb')} MB")
            record("supervisor", "/health reports the ops check", h.get("ops") is not None, f"{h.get('ops')}")
        except Exception as e:
            record("supervisor", "/health on the test instance", False, e)
    finally:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(timeout=60)
            record("supervisor", "stops cleanly on SIGTERM", True, f"exit {p.returncode}")
        except subprocess.TimeoutExpired:
            p.kill()
            record("supervisor", "stops cleanly on SIGTERM", False, "had to kill")
        shutil.rmtree(work, ignore_errors=True)


def get(base, path, headers=None, data=None):
    req = urllib.request.Request(base + path, headers=headers or {}, data=data,
                                 method="POST" if data is not None else "GET")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def part_api(base):
    src = (REPO / "tests/test_api_endpoints.py").read_text()
    ns = {}
    exec(src[src.index("def _validate"):src.index("def test_em_payload_conforms")], ns)
    schema = json.loads((REPO / "docs/tx_floodforecast_1.0.schema.json").read_text())
    c, b = get(base, "/health")
    h = json.loads(b) if c == 200 else {}
    record("api", "/health", c == 200 and h.get("model_loaded") and h.get("status") in ("ok", "degraded"),
           f"status {h.get('status')}, live FAR {((h.get('alert_validation') or {}).get('live_operation') or {}).get('false_alarm_rate')}")
    for key in ("statewide", "dispatcher", "live_skill", "usgs_source", "nws_stage_audit"):
        record("api", f"/health carries {key}", key in h, "")
    c, b = get(base, "/stations")
    st = json.loads(b).get("stations", []) if c == 200 else []
    record("api", "/stations", c == 200 and len(st) >= 700, f"{len(st)} stations")
    c, b = get(base, "/example")
    ex = json.loads(b).get("payload") if c == 200 else None
    c, b = get(base, "/forecast", data=json.dumps(ex).encode())
    fc = json.loads(b) if c == 200 else {}
    record("api", "POST /forecast — six hours", c == 200 and len(fc.get("hourly_forecast", [])) == 6, f"HTTP {c}")
    c, b = get(base, "/forecast/batch", data=json.dumps({"readings": [ex, ex]}).encode())
    record("api", "POST /forecast/batch", c == 200, f"HTTP {c}")
    for sid, name in (("08057000", "Trinity Rv at Dallas"), ("08057200", "White Rk Ck"), ("08165500", "Guadalupe at Hunt")):
        c, b = get(base, f"/live/{sid}?include_shap=false")
        if c != 200:
            record("api", f"/live {name}", False, f"HTTP {c}")
            continue
        d = json.loads(b)
        errs = ns["_validate"](d.get("emergency_services_payload"), schema)
        record("api", f"/live {name}: forecast + EM payload valid", not errs and len(d.get("hourly_forecast", [])) == 6,
               errs[:2] if errs else f"{d['current_height_ft']} ft, {d['data_quality']['status']}")
        for k in ("nws_river_forecast", "reading_check", "upstream_wave", "data_quality", "max_reliable_horizon_h"):
            if k not in d:
                record("api", f"/live {name} carries {k}", False, "missing")
    c, b = get(base, "/live/08057000?include_shap=true")
    record("api", "/live with SHAP explanation", c == 200 and len(json.loads(b).get("shap_top_features") or []) > 0, f"HTTP {c}")
    c, b = get(base, "/live/99999999")
    record("api", "unknown station: 404, no USGS call", c == 404, f"HTTP {c}")
    c, b = get(base, "/severity/current")
    record("api", "/severity/current", c == 200 and json.loads(b).get("reporting_count", 0) > 600,
           f"{json.loads(b).get('reporting_count') if c == 200 else c} reporting")
    c, b = get(base, "/forecast/statewide")
    sw = json.loads(b) if c == 200 else {}
    one = next(iter((sw.get("stations") or {}).values()), {})
    record("api", "/forecast/statewide (schema 7)", c == 200 and sw.get("snapshot_schema") == 7 and "reading_utc" in one,
           f"{sw.get('forecast_count')} forecast, {sw.get('age_seconds')} s old")
    c, b = get(base, "/counties")
    record("api", "/counties", c == 200, f"HTTP {c}")
    c, b = get(base, "/counties/48113/forecast")
    cf = json.loads(b) if c == 200 else {}
    record("api", "/counties/48113/forecast (Dallas)", c == 200 and cf.get("gauge_count") == 18 and "not_forecast" in cf,
           f"{cf.get('gauges_reporting')} of {cf.get('gauge_count')} reporting")
    c, b = get(base, "/counties/48485/forecast")
    ids = [s["station_id"] for s in json.loads(b).get("stations", [])] if c == 200 else []
    record("api", "border gauge in its county (Red Rv nr Burkburnett)", "07308500" in ids, f"Wichita County: {len(ids)} gauges")
    c, b = get(base, "/alerts/dallas")
    record("api", "/alerts/dallas", c == 200, f"HTTP {c}")
    c, b = get(base, "/app/")
    record("api", "dashboard served at /app/", c == 200 and b"<div id=\"root\">" in b, f"HTTP {c}")
    codes = [get(base, "/live/99999999", headers={"X-Forwarded-For": "198.51.100.85"})[0] for _ in range(22)]
    record("api", "outside address rate-limited after 20 heavy requests", codes.count(429) >= 1 and codes[0] == 404,
           f"{codes.count(404)} x 404 then {codes.count(429)} x 429")
    codes = [get(base, "/live/99999999")[0] for _ in range(22)]
    record("api", "this machine is never rate-limited", 429 not in codes, f"{codes.count(404)} x 404")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--parts", default="sinks,api,supervisor")
    ap.add_argument("--base", default="http://127.0.0.1:8001")
    ap.add_argument("--bundle", default=str(Path.home() / "flowwatch-runtime"))
    ap.add_argument("--port", type=int, default=8011, help="the isolated test instance's port")
    ap.add_argument("--wait", type=int, default=720, help="seconds to wait for the test instance's timers")
    args = ap.parse_args()
    parts = [p.strip() for p in args.parts.split(",") if p.strip()]
    t0 = time.time()
    if "sinks" in parts:
        print("\n— delivery paths —")
        part_sinks()
    if "api" in parts:
        print("\n— API on the running system —")
        part_api(args.base)
    if "supervisor" in parts:
        print("\n— supervisor: an isolated instance with short timers —")
        part_supervisor(Path(args.bundle).expanduser(), args.port, args.wait)
    fails = [r for r in RESULTS if not r["ok"]]
    out = REPO / "logs" / "85_feature_check.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"run_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                               "seconds": round(time.time() - t0), "passed": len(RESULTS) - len(fails),
                               "failed": len(fails), "results": RESULTS}, indent=1))
    print(f"\n{len(RESULTS) - len(fails)} pass, {len(fails)} fail — {out}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
