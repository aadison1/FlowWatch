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
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
WEB = REPO / "web"


LOG_MAX_BYTES = 25 * 1024 * 1024
LOG_KEEP = 2


def rotate_logs(logs_dir: Path, max_bytes: int = LOG_MAX_BYTES, keep: int = LOG_KEEP) -> list:
    """
    Copy-and-truncate rotation for the service's own logs. The API writes its
    log through an append-mode handle that this process cannot reopen, but
    O_APPEND writes simply continue at the new end after a truncate, so no
    restart is needed. Never touches the alert audit log (that lives in the
    state dir, and an audit trail is not something to discard). Returns the
    files rotated.
    """
    rotated = []
    for f in sorted(logs_dir.glob("serve*.log")):
        try:
            if f.stat().st_size <= max_bytes:
                continue
            for i in range(keep, 1, -1):
                older = f.with_name(f"{f.name}.{i - 1}")
                if older.exists():
                    older.replace(f.with_name(f"{f.name}.{i}"))
            shutil.copyfile(f, f.with_name(f"{f.name}.1"))
            with open(f, "r+") as fh:
                fh.truncate(0)
            rotated.append(f.name)
        except OSError:
            continue
    return rotated


def heartbeat(url: str, ok: bool) -> None:
    """
    Dead man's switch (healthchecks.io-style): ping after every dispatch, or
    <url>/fail when it failed. If the host, this process or the dispatcher
    dies, the pings stop and the monitor raises the alarm — the one failure
    this system cannot report about itself. Opt-in via FLOODWATCH_HEARTBEAT_URL.
    """
    if not url:
        return
    try:
        urllib.request.urlopen(url.rstrip("/") + ("" if ok else "/fail"), timeout=10).read()
    except Exception as e:                       # a monitor outage must not stop alerting
        log(f"heartbeat: could not reach monitor ({type(e).__name__})")


def write_dispatch_status(state_dir: Path, status: dict) -> None:
    """What /health reports as `dispatcher`: the last run, its result, and how
    many have failed in a row. Written atomically."""
    try:
        tmp = state_dir / "dispatch_status.json.tmp"
        tmp.write_text(json.dumps(status))
        tmp.replace(state_dir / "dispatch_status.json")
    except OSError:
        pass


def live_skill_worker(api: str, state_dir: Path, lock: threading.Lock) -> None:
    """
    Continuous live verification (scripts/72): prune snapshots to 7 days,
    score them against what the rivers then did, write live_skill.json for
    /health. Runs in a thread so a slow score can never delay a dispatch;
    any failure is logged and the next hour tries again.
    """
    if not lock.acquire(blocking=False):
        return
    try:
        from importlib import import_module
        lv = import_module("72_live_verification")
        d = state_dir / "live_verification"
        lv.prune(d, days=7)
        res = lv.score_dir(d)
        res["scored_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        tmp = state_dir / "live_skill.json.tmp"
        tmp.write_text(json.dumps(res))
        tmp.replace(state_dir / "live_skill.json")
    except Exception as e:
        log(f"live verification: scoring failed ({type(e).__name__}: {e})")
    finally:
        lock.release()


def stage_audit_worker(state_dir: Path, env: dict, lock: threading.Lock) -> None:
    """
    Weekly: are this system's flood stages still NWS's (scripts/71)? NWS
    revises stages and adds them to gauges; a revised stage means pages judged
    against an old line. Read-only — it never edits flood_stages.csv; /health
    reports it as nws_stage_audit and scripts/49 warns on a revision.
    """
    if not lock.acquire(blocking=False):
        return
    try:
        r = subprocess.run([sys.executable, str(SCRIPTS / "71_nws_stage_audit.py")],
                           env={**env, "FLOODWATCH_STATE_DIR": str(state_dir)},
                           capture_output=True, text=True, timeout=1800, cwd=REPO)
        if r.returncode != 0:
            log(f"NWS stage audit failed (exit {r.returncode}): {(r.stderr or r.stdout)[-300:]}")
        else:
            log("NWS stage audit: " + " ".join(l.strip() for l in r.stdout.splitlines()
                                                if l.strip().startswith(("same", "revised", "new", "dropped"))))
    except Exception as e:
        log(f"NWS stage audit failed ({type(e).__name__}: {e})")
    finally:
        lock.release()


def ops_problems(h: dict, restarts_24h: int, skill_bad_hours: int) -> list:
    """
    Slow degradation that pages nobody by itself (operations review
    2026-10-21): checked hourly, reported to FLOODWATCH_OPS_HEARTBEAT_URL and
    /health ("ops"). Each is a reason for someone to look, not a flood call.
    """
    out = []
    au = h.get("nws_stage_audit")
    if au:
        if au.get("revised") or au.get("dropped"):
            out.append(f"NWS flood stages changed at {au.get('revised', 0) + au.get('dropped', 0)} "
                       f"official gauge(s): {', '.join(map(str, au.get('revised_gauges') or []))}")
        if au.get("nwps_errors"):
            out.append(f"NWS stage audit: {au['nwps_errors']} gauge lookup(s) failed")
        try:
            age_d = (time.time() - time.mktime(time.strptime(au.get("fetched_utc", ""), "%Y-%m-%dT%H:%M:%SZ"))
                     + time.timezone) / 86400
            if age_d > 8:
                out.append(f"NWS stage audit is {age_d:.0f} days old (weekly)")
        except (TypeError, ValueError):
            out.append("NWS stage audit has no readable date")
        if (au.get("same") or 0) < 300:
            out.append(f"NWS stage audit matched only {au.get('same')} official stages (expect ~350)")
    if skill_bad_hours >= 6:
        out.append(f"live forecast worse than persistence on moving rivers for {skill_bad_hours} h in a row")
    disk = h.get("disk_free_mb")
    if isinstance(disk, (int, float)) and disk < 2048:
        out.append(f"disk free {disk} MB")
    if restarts_24h > 3:
        out.append(f"API restarted {restarts_24h} times in 24 h")
    us = h.get("usgs_source") or {}
    if isinstance(us.get("series_map_age_days"), (int, float)) and us["series_map_age_days"] > 45:
        out.append(f"USGS series map {us['series_map_age_days']:.0f} days old (scripts/75, monthly until Feb 2027)")
    nd = (h.get("statewide") or {}).get("without_live_data")
    if isinstance(nd, int) and nd > 100:
        out.append(f"{nd} gauges without live data in the last sweep (normal ~50) — a USGS feed problem?")
    return out


def skill_is_bad(h: dict) -> bool:
    r = ((h.get("live_skill") or {}).get("results") or {}).get("T+1h") or {}
    m, p = r.get("mae_moving_ft"), r.get("persistence_mae_moving_ft")
    return (isinstance(m, (int, float)) and isinstance(p, (int, float))
            and (r.get("moving_forecasts") or 0) >= 200 and m > p)


def api_rss_mb(pid: int):
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
        return round(int(out.stdout.strip()) / 1024)
    except Exception:
        return None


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
    if on_battery():
        # caffeinate -s holds only on AC power: on 22 Oct 2026 the laptop,
        # unplugged, slept 2 h with the service "running"
        log("WARNING: on battery — the Mac can still sleep (lid closed, low battery) "
            "and forecasts stop while it does. Plug it in.")


def on_battery() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        return "Battery Power" in subprocess.run(["pmset", "-g", "batt"], capture_output=True,
                                                 text=True, timeout=5).stdout
    except Exception:
        return False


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
    ap.add_argument("--dispatch-args", default=os.environ.get("FLOODWATCH_DISPATCH_ARGS", ""),
                    help="extra flags for scripts/33 (default: $FLOODWATCH_DISPATCH_ARGS, so a "
                         "server's environment file can set e.g. --counties 48113)")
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
    logs = Path(os.environ.get("FLOODWATCH_LOGS_DIR") or (REPO / "logs"))
    logs.mkdir(exist_ok=True)

    log(f"FlowWatch — bundle {bundle}, port {args.port}")
    keep_awake(args.allow_sleep)
    if not check_bundle(bundle):
        log("FATAL: export one with `python3 scripts/27_export_runtime_bundle.py "
            f"{bundle}` (needs the external drive once).")
        return 2

    env = {**os.environ,
           "FLOODWATCH_DATA_DIR": str(bundle / "data"),
           "FLOODWATCH_MODELS_DIR": str(bundle / "models"),
           # where dispatch_status.json lands, so /health can report it
           "FLOODWATCH_STATE_DIR": str(state_dir)}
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
    hb_url = os.environ.get("FLOODWATCH_HEARTBEAT_URL", "").strip()
    if not hb_url:
        log("WARNING: FLOODWATCH_HEARTBEAT_URL is unset — if this host or process dies, nothing "
            "will say so (docs/go_live.md step 5)")
    # An API that is alive but not answering (exit-only restart missed it,
    # review 2026-10-18): probe /health every minute, restart after 5 misses.
    next_probe, probe_misses = time.time() + 60, 0
    dispatch_timeout = max(120, args.dispatch_every * 60 - 60)
    # the dispatcher stops fetching and saves its state before it is killed
    dispatch_cmd += ["--deadline-s", str(max(60, dispatch_timeout - 90))]
    sys.path.insert(0, str(SCRIPTS))
    skill_lock, next_skill = threading.Lock(), time.time() + 1800
    audit_lock, next_audit = threading.Lock(), time.time() + 2 * 3600       # then weekly
    # A weekly labelled TEST page through the configured sinks: a rotated SMTP
    # password or a retired webhook otherwise surfaces at the first real
    # flood (operations review 2026-10-21). Failing, it fails the heartbeat
    # until a test gets through (retried hourly). 0 days disables.
    test_days = float(os.environ.get("FLOODWATCH_TEST_PAGE_DAYS", "7") or 0)
    # the first one a day after start (sooner when tests are that frequent)
    next_test = time.time() + min(86400, test_days * 86400) if test_days > 0 else float("inf")
    sink_broken = False
    ops_url = os.environ.get("FLOODWATCH_OPS_HEARTBEAT_URL", "").strip()
    # hourly; shorter only for scripts/85 (skill_bad_hours counts checks, so
    # "6 h running" holds only at the default)
    ops_every = float(os.environ.get("FLOODWATCH_OPS_EVERY_S", "3600") or 3600)
    next_ops, skill_bad_hours, restart_times = time.time() + ops_every, 0, []
    fails_in_row = 0
    next_rotate = time.time()

    last_tick = time.time()
    while not stopping["flag"]:
        gap = time.time() - last_tick
        last_tick = time.time()
        if gap > 120:
            # the loop ticks every 2 s, so a gap means the machine was asleep
            # (a laptop) or frozen: say so — nothing was forecast meanwhile
            log(f"the machine was asleep or frozen for {gap / 60:.0f} min — no forecasts or pages "
                f"in that time{'; on battery' if on_battery() else ''}")
        if time.time() >= next_rotate:
            for name in rotate_logs(logs):
                log(f"log rotated: {name} (> {LOG_MAX_BYTES // (1024 * 1024)} MB)")
            next_rotate = time.time() + 600
        if api.poll() is not None:
            restarts += 1
            restart_times.append(time.time())
            log(f"API exited with code {api.returncode} — restart #{restarts} in {backoff}s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 300)
            api = start_api(env, args.port, api_log)
            if wait_ready(api, args.port, args.ready_timeout):
                log("API back up")
                backoff = 5
            continue

        if time.time() >= next_probe:
            next_probe = time.time() + 60
            probe_misses = 0 if health(args.port, timeout=15) else probe_misses + 1
            if probe_misses >= 5:
                log(f"API not answering /health for {probe_misses} min — killing it for a restart")
                probe_misses = 0
                api.kill()
                try:
                    api.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    pass
                continue

        if not args.no_dispatch and time.time() >= next_dispatch:
            try:
                r = subprocess.run(dispatch_cmd, env=dispatch_env, capture_output=True, text=True,
                                   cwd=REPO, timeout=dispatch_timeout)
            except subprocess.TimeoutExpired as e:
                # A hung dispatcher used to hold this loop (no API checks, no
                # heartbeat) for as long as it hung.
                out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
                r = subprocess.CompletedProcess(dispatch_cmd, 124, out,
                                                f"dispatcher timed out after {dispatch_timeout}s")
            tail = (r.stdout.strip().splitlines() or [""])[-1]
            if r.returncode == 0:
                log(f"dispatch: {tail}")
            elif r.returncode == 3:
                # the statewide sweep is older than the dispatcher will trust —
                # normal for the first ~20 min after start, a problem after that
                log("dispatch: statewide sweep not fresh yet — skipped (exit 3)")
            else:
                log(f"dispatch: FAILED exit {r.returncode}\n{r.stdout[-1500:]}{r.stderr[-1500:]}")
            # exit 3 is healthy only while the first sweep is landing; after
            # three in a row (45 min) it counts as a failure like any other
            fails_in_row = 0 if r.returncode == 0 else fails_in_row + 1
            ok = r.returncode == 0 or (r.returncode == 3 and fails_in_row < 3)
            restart_times[:] = [t for t in restart_times if time.time() - t < 86400]
            write_dispatch_status(state_dir, {
                "last_run_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "exit_code": r.returncode, "ok": ok, "consecutive_failures": fails_in_row,
                "summary": tail[-200:], "api_restarts_24h": len(restart_times),
                "api_rss_mb": api_rss_mb(api.pid), "sink_test_failing": sink_broken})
            # /health "degraded" = the statewide sweep is stale or dead; in
            # --counties mode the dispatcher never notices, so the heartbeat must
            hstat = (health(args.port, timeout=15) or {}).get("status")
            if hstat == "degraded":
                log("health: degraded — statewide sweep stale (see /health statewide)")
            heartbeat(hb_url, ok and hstat != "degraded" and not sink_broken)
            next_dispatch = time.time() + args.dispatch_every * 60
            # live verification: keep this cycle's forecast to score later
            try:
                from importlib import import_module
                import_module("72_live_verification").record_once(
                    f"http://127.0.0.1:{args.port}", state_dir / "live_verification")
            except Exception as e:
                log(f"live verification: snapshot not saved ({type(e).__name__})")
        if time.time() >= next_skill:
            threading.Thread(target=live_skill_worker,
                             args=(f"http://127.0.0.1:{args.port}", state_dir, skill_lock),
                             daemon=True).start()
            next_skill = time.time() + 3600
        if time.time() >= next_test:
            t = subprocess.run([sys.executable, str(SCRIPTS / "33_alert_dispatcher.py"), "--test-page",
                                "--audit-log", str(state_dir / "alerts.jsonl")] + shlex.split(args.dispatch_args),
                               env=dispatch_env, capture_output=True, text=True, cwd=REPO, timeout=300)
            if t.returncode == 0:
                if sink_broken:
                    log("test page: delivered again — paging path restored")
                sink_broken, next_test = False, time.time() + test_days * 86400
                log("test page: delivered")
            elif t.returncode == 5:
                next_test = time.time() + test_days * 86400      # nothing configured: nothing to test
            else:
                sink_broken, next_test = True, time.time() + 3600
                log(f"TEST PAGE FAILED (exit {t.returncode}) — pages are not reaching anyone; "
                    f"heartbeat reports failure until it works\n{(t.stderr or t.stdout)[-600:]}")
        if time.time() >= next_ops:
            next_ops = time.time() + ops_every
            h = health(args.port, timeout=15) or {}
            skill_bad_hours = skill_bad_hours + 1 if skill_is_bad(h) else 0
            restart_times[:] = [t for t in restart_times if time.time() - t < 86400]
            problems = ops_problems(h, len(restart_times), skill_bad_hours)
            if sink_broken:
                problems.append("weekly test page failed: pages are not being delivered")
            try:
                tmp = state_dir / "ops_status.json.tmp"
                tmp.write_text(json.dumps({"checked_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                           "problems": problems}))
                tmp.replace(state_dir / "ops_status.json")
            except OSError:
                pass
            for pr in problems:
                log(f"ops: {pr}")
            if ops_url:
                try:
                    req = urllib.request.Request(ops_url.rstrip("/") + ("/fail" if problems else ""),
                                                 data="\n".join(problems).encode() or b"ok", method="POST")
                    urllib.request.urlopen(req, timeout=10).read()
                except Exception as e:
                    log(f"ops heartbeat: could not reach monitor ({type(e).__name__})")
        if time.time() >= next_audit:
            threading.Thread(target=stage_audit_worker, args=(state_dir, env, audit_lock),
                             daemon=True).start()
            next_audit = time.time() + 7 * 86400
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
