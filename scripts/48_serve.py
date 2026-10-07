#!/usr/bin/env python3
"""
Run the whole system — forecasts, dashboard and alerting — with one command.

Until now "running FlowWatch" meant three terminals and a checklist: the API
(scripts/14) pointed at the right data, the dashboard dev server, and the
alert dispatcher (scripts/33) on a cron nobody had set up. Nothing restarted
anything, and the API read from an external drive that disconnects. The
honest description was "it works when Aadi is sitting at it."

This is the always-on shape of it:

  1. checks the runtime bundle is complete (scripts/27 --check) — the API
     runs from the bundle, never from the external drive
  2. builds the dashboard once if there is no build, served by the API at
     /app/ on the same port (no second server, no CORS)
  3. starts the API and waits until /health reports the model loaded
  4. runs the dispatcher every --dispatch-every minutes against it
  5. restarts the API if it dies, with backoff, and says so in the log

Alert state and the audit log live in --state-dir, which defaults to inside
the bundle so a hosted container keeps them on its one persistent volume.
Nothing is paged anywhere unless a webhook or email is configured — the
dispatcher's own rule (docs/alerting.md).

Usage:
  python3 scripts/48_serve.py                         # ~/flowwatch-runtime, port 8001
  python3 scripts/48_serve.py --bundle DIR --port 8080
  python3 scripts/48_serve.py --dispatch-args "--webhook https://..."
  python3 scripts/48_serve.py --no-dispatch           # forecasts + dashboard only

Then open http://localhost:8001/app/
"""

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
WEB = REPO / "web"


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def keep_awake(allowed_to_sleep: bool) -> None:
    """
    Hold the Mac awake for exactly as long as this process lives.

    The second overnight soak ran without caffeinate (restarted by hand with
    plain nohup), the Mac idle-slept, and one statewide sweep took 6.3 hours
    instead of ~2 minutes — a warning system that sleeps warns nobody. It is
    the launcher's job, not whoever happens to start it: `caffeinate -w PID`
    releases the assertion the moment this process exits, so nothing lingers.
    """
    if allowed_to_sleep or sys.platform != "darwin":
        return
    import shutil
    if shutil.which("caffeinate"):
        subprocess.Popen(["caffeinate", "-ims", "-w", str(os.getpid())],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log("holding the Mac awake while running (caffeinate; --allow-sleep to disable)")


def health(port: int, timeout: float = 5.0):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def check_bundle(bundle: Path) -> bool:
    r = subprocess.run([sys.executable, str(SCRIPTS / "27_export_runtime_bundle.py"),
                        str(bundle), "--check"], capture_output=True, text=True)
    if r.returncode != 0:
        log(f"runtime bundle at {bundle} is incomplete:\n{r.stdout}{r.stderr}")
        return False
    return True


BUILD_ENV = {"REACT_APP_API_URL": "", "PUBLIC_URL": "/app"}
STAMP = ".flowwatch_build.json"


def build_is_current(build: Path) -> bool:
    """
    A build is reusable only if it was made by this launcher, with this
    configuration, after the last source change. The first test of this
    launcher found an August build still in web/build with
    http://localhost:8001 compiled into it — served at /app/, that dashboard
    would have loaded and then talked to nothing on any other port.
    """
    index, stamp = build / "index.html", build / STAMP
    if not (index.exists() and stamp.exists()):
        return False
    try:
        if json.loads(stamp.read_text()) != BUILD_ENV:
            return False
    except (json.JSONDecodeError, OSError):
        return False
    built = index.stat().st_mtime
    sources = [p for d in ("src", "public") for p in (WEB / d).rglob("*") if p.is_file()]
    sources += [WEB / "package.json", WEB / "package-lock.json"]
    return all(p.stat().st_mtime <= built for p in sources if p.exists())


def build_web(force: bool) -> Path | None:
    """The dashboard's production build, built with a same-origin API."""
    build = WEB / "build"
    if not force and build_is_current(build):
        return build
    if not (WEB / "node_modules").exists():
        log("dashboard: web/node_modules missing — run `cd web && npm ci` once; "
            "serving forecasts without the dashboard")
        return None
    log("dashboard: building (one-off, ~1 min)...")
    env = {**os.environ, **BUILD_ENV, "GENERATE_SOURCEMAP": "false", "CI": "false"}
    r = subprocess.run(["npm", "run", "build"], cwd=WEB, env=env,
                       capture_output=True, text=True)
    if r.returncode != 0 or not (build / "index.html").exists():
        log(f"dashboard: build failed — serving forecasts without it\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
        return None
    (build / STAMP).write_text(json.dumps(BUILD_ENV))
    log("dashboard: built")
    return build


def start_api(env: dict, port: int, log_path: Path) -> subprocess.Popen:
    fh = open(log_path, "a")
    return subprocess.Popen([sys.executable, "-u", str(SCRIPTS / "14_forecast_api.py")],
                            env={**env, "FLOODWATCH_PORT": str(port)},
                            stdout=fh, stderr=subprocess.STDOUT, cwd=REPO)


def wait_ready(proc: subprocess.Popen, port: int, limit_s: int) -> bool:
    t0 = time.time()
    while time.time() - t0 < limit_s:
        if proc.poll() is not None:
            return False
        h = health(port)
        if h and h.get("model_loaded"):
            return True
        time.sleep(2)
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bundle", default="~/flowwatch-runtime")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8001)))
    ap.add_argument("--dispatch-every", type=float, default=15.0, help="minutes")
    ap.add_argument("--dispatch-args", default="", help="extra flags for scripts/33")
    ap.add_argument("--no-dispatch", action="store_true")
    ap.add_argument("--rebuild-web", action="store_true")
    ap.add_argument("--state-dir", default=None,
                    help="alert state + audit log (default: <bundle>/var)")
    ap.add_argument("--ready-timeout", type=int, default=300)
    ap.add_argument("--allow-sleep", action="store_true",
                    help="do not hold the Mac awake (by default this process "
                         "keeps it from idle-sleeping for as long as it runs)")
    args = ap.parse_args()

    bundle = Path(args.bundle).expanduser().resolve()
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else bundle / "var"
    state_dir.mkdir(parents=True, exist_ok=True)
    logs = REPO / "logs"
    logs.mkdir(exist_ok=True)

    log(f"FlowWatch — bundle {bundle}, port {args.port}")
    keep_awake(args.allow_sleep)
    if not check_bundle(bundle):
        log("FATAL: export one with `python3 scripts/27_export_runtime_bundle.py "
            f"{bundle}` (needs the external drive once).")
        return 2

    env = {**os.environ,
           "FLOODWATCH_DATA_DIR": str(bundle / "data"),
           "FLOODWATCH_MODELS_DIR": str(bundle / "models")}
    web = build_web(args.rebuild_web)
    if web:
        env["FLOODWATCH_WEB_DIR"] = str(web)

    stopping = {"flag": False}

    def stop(*_):
        stopping["flag"] = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    api_log = logs / "serve_api.log"
    api = start_api(env, args.port, api_log)
    log(f"API starting (pid {api.pid}, log {api_log})...")
    if not wait_ready(api, args.port, args.ready_timeout):
        log(f"FATAL: API did not report model_loaded within {args.ready_timeout}s — see {api_log}")
        api.terminate()
        return 3
    h = health(args.port) or {}
    log(f"API ready: {h.get('model_type')} · {h.get('stations_with_stages')} stations"
        + (f" · dashboard http://localhost:{args.port}/app/" if web else ""))

    dispatch_cmd = [sys.executable, "-u", str(SCRIPTS / "33_alert_dispatcher.py"),
                    "--state", str(state_dir / "alert_state.json"),
                    "--audit-log", str(state_dir / "alerts.jsonl")] + shlex.split(args.dispatch_args)
    dispatch_env = {**os.environ, "FLOODWATCH_API": f"http://127.0.0.1:{args.port}"}
    next_dispatch = time.time() + 60          # give the first statewide sweep a head start
    restarts, backoff = 0, 5

    while not stopping["flag"]:
        if api.poll() is not None:
            restarts += 1
            log(f"API exited with code {api.returncode} — restart #{restarts} in {backoff}s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 300)
            api = start_api(env, args.port, api_log)
            if wait_ready(api, args.port, args.ready_timeout):
                log("API back up")
                backoff = 5
            continue

        if not args.no_dispatch and time.time() >= next_dispatch:
            r = subprocess.run(dispatch_cmd, env=dispatch_env, capture_output=True, text=True,
                               cwd=REPO)
            tail = (r.stdout.strip().splitlines() or [""])[-1]
            if r.returncode == 0:
                log(f"dispatch: {tail}")
            elif r.returncode == 3:
                # the statewide sweep is older than the dispatcher will trust —
                # normal for the first ~20 min after start, a problem after that
                log("dispatch: statewide sweep not fresh yet — skipped (exit 3)")
            else:
                log(f"dispatch: FAILED exit {r.returncode}\n{r.stdout[-1500:]}{r.stderr[-1500:]}")
            next_dispatch = time.time() + args.dispatch_every * 60
        time.sleep(2)

    log("stopping...")
    api.terminate()
    try:
        api.wait(timeout=20)
    except subprocess.TimeoutExpired:
        api.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
