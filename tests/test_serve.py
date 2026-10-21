"""
scripts/48 — the one-command launcher.

Pinned: a stale dashboard build is never served. The launcher's first test
run found an August build still in web/build with http://localhost:8001
compiled in; served from the API at /app/ it would load and then talk to
nothing.
"""

import json
import os
import time
from importlib import import_module

serve = import_module("48_serve")


def _web(tmp_path, stamp=True, env=None):
    web = tmp_path / "web"
    (web / "src").mkdir(parents=True)
    (web / "public").mkdir()
    (web / "src" / "App.js").write_text("x")
    (web / "package.json").write_text("{}")
    build = web / "build"
    build.mkdir()
    old = time.time() - 100
    for p in (web / "src" / "App.js", web / "package.json"):
        os.utime(p, (old, old))
    (build / "index.html").write_text("<html>")
    if stamp:
        (build / serve.STAMP).write_text(json.dumps(env or serve.BUILD_ENV))
    return web, build


def test_current_build_is_reused(tmp_path, monkeypatch):
    web, build = _web(tmp_path)
    monkeypatch.setattr(serve, "WEB", web)
    assert serve.build_is_current(build)


def test_unstamped_build_is_rebuilt(tmp_path, monkeypatch):
    """An old dev build has no stamp and may carry localhost:8001."""
    web, build = _web(tmp_path, stamp=False)
    monkeypatch.setattr(serve, "WEB", web)
    assert not serve.build_is_current(build)


def test_build_with_other_settings_is_rebuilt(tmp_path, monkeypatch):
    web, build = _web(tmp_path, env={"REACT_APP_API_URL": "http://localhost:8001",
                                     "PUBLIC_URL": ""})
    monkeypatch.setattr(serve, "WEB", web)
    assert not serve.build_is_current(build)


def test_source_edited_after_build_is_rebuilt(tmp_path, monkeypatch):
    web, build = _web(tmp_path)
    monkeypatch.setattr(serve, "WEB", web)
    future = time.time() + 100
    os.utime(web / "src" / "App.js", (future, future))
    assert not serve.build_is_current(build)


def test_logs_rotate_by_copy_and_truncate(tmp_path):
    import importlib
    serve = importlib.import_module("48_serve")
    big = tmp_path / "serve_api.log"
    big.write_bytes(b"x" * 300)
    fh = open(big, "a")                       # the API's append-mode handle
    (tmp_path / "alerts.jsonl").write_bytes(b"y" * 300)
    assert serve.rotate_logs(tmp_path, max_bytes=100) == ["serve_api.log"]
    assert big.stat().st_size == 0 and (tmp_path / "serve_api.log.1").stat().st_size == 300
    fh.write("after"); fh.flush()              # writes keep landing, at the new end
    assert big.read_text() == "after"
    assert (tmp_path / "alerts.jsonl").stat().st_size == 300   # the audit log is never rotated


def test_dispatch_status_reaches_health(api_module, client, tmp_path, monkeypatch):
    import importlib, json
    serve = importlib.import_module("48_serve")
    monkeypatch.setenv("FLOODWATCH_STATE_DIR", str(tmp_path))
    assert client.get("/health").json()["dispatcher"] is None
    serve.write_dispatch_status(tmp_path, {"last_run_utc": "2026-10-15T03:00:00Z", "exit_code": 0,
                                           "ok": True, "consecutive_failures": 0, "summary": "0 events"})
    d = client.get("/health").json()["dispatcher"]
    assert d["ok"] is True and "age_minutes" in d and "stale" in d


def _snap(directory, when, cur, fc1):
    import gzip, json
    directory.mkdir(parents=True, exist_ok=True)
    d = {"generated_utc": when, "stations": {"1": {"cur": cur, "data": "OK", "official": True, "sev": "NONE",
                                                    "h": {"1": [fc1, "NONE", 0.0]}}}}
    name = "snap_" + when.replace(":", "").replace("-", "") + ".json.gz"
    with gzip.open(directory / name, "wt") as f:
        json.dump(d, f)


def test_live_skill_is_scored_and_served(client, tmp_path, monkeypatch):
    import importlib, threading
    serve = importlib.import_module("48_serve")
    from datetime import datetime, timedelta, timezone
    t0 = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None) - timedelta(hours=2)
    lv = tmp_path / "live_verification"
    _snap(lv, t0.strftime("%Y-%m-%dT%H:%M:%SZ"), 10.0, 10.4)           # forecast +0.4 ft in 1 h
    _snap(lv, (t0 + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), 10.5, 10.5)
    serve.live_skill_worker("http://unused", tmp_path, threading.Lock())
    monkeypatch.setenv("FLOODWATCH_STATE_DIR", str(tmp_path))
    skill = client.get("/health").json()["live_skill"]
    r = skill["results"]["T+1h"]
    assert skill["snapshots"] == 2
    assert r["mae_ft"] == 0.1 and r["persistence_mae_ft"] == 0.5     # model beat "stays put"


def test_old_live_snapshots_are_pruned(tmp_path):
    import importlib
    lv = importlib.import_module("72_live_verification")
    _snap(tmp_path, "2020-01-01T00:00:00Z", 1.0, 1.0)
    assert lv.prune(tmp_path, days=7) == 1 and not list(tmp_path.glob("snap_*"))


def test_live_skill_pairs_each_forecast_with_the_snapshot_h_hours_later(tmp_path):
    """Streaming scorer: right partner per horizon, corrupt files skipped, nothing held past use."""
    import importlib
    lv = importlib.import_module("72_live_verification")
    _snap(tmp_path, "2026-10-15T00:00:00Z", 10.0, 10.2)
    _snap(tmp_path, "2026-10-15T01:05:00Z", 10.5, 10.5)               # 5 min off: still matches T+1h
    _snap(tmp_path, "2026-10-15T02:30:00Z", 11.0, 11.0)               # 25 min off 01:05+1h: no match
    (tmp_path / "snap_20261015T003000Z.json.gz").write_bytes(b"not gzip")
    res = lv.score_dir(tmp_path)
    assert res["snapshots"] == 3
    r = res["results"]["T+1h"]
    assert r["snapshot_pairs"] == 1 and r["forecasts"] == 1
    assert r["mae_ft"] == 0.3 and r["persistence_mae_ft"] == 0.5
    assert "T+2h" not in res["results"]                                # 00:00+2h has no snapshot within 10 min


def test_live_skill_can_be_split_by_gauge_group(tmp_path):
    import importlib
    lv = importlib.import_module("72_live_verification")
    _snap(tmp_path, "2026-10-15T00:00:00Z", 10.0, 10.2)
    _snap(tmp_path, "2026-10-15T01:00:00Z", 10.5, 10.5)
    res = lv.score_dir(tmp_path, group_of=lambda sid: "5min")
    assert res["by_group"]["5min"]["T+1h"]["mae_ft"] == res["results"]["T+1h"]["mae_ft"] == 0.3


def test_live_path_harness_lets_a_held_call_mature(monkeypatch):
    """scripts/78's replay once reset a held call every poll, so no held call ever paged."""
    import importlib, types
    from datetime import datetime, timedelta
    lpf = importlib.import_module("78_live_path_flood_replay")
    disp = importlib.import_module("33_alert_dispatcher")
    lp = lpf.LivePath.__new__(lpf.LivePath)
    calls = {"n": 0}
    lp.view = {}
    lp.disp = disp
    lp.pargs = types.SimpleNamespace(alert_on="probability", reliable_horizon_gate=False, max_horizon=6,
                                     upstream_wave=False)
    lp.rep = types.SimpleNamespace(truncated=lambda ts, cut, window_h=48: ts)
    fc = {"current_severity": "NONE", "hourly_forecast": [
        {"horizon_hours": 5, "severity_code": 3, "flood_probability": {"moderate": 0.5, "major": 0.0}}]}

    def live(sid, model):
        calls["n"] += 1
        return fc
    lp.api = types.SimpleNamespace(_parse_usgs_timeseries=lambda ts: {"x": 1}, _live_forecast_uncached=live,
                                   _parse_usgs_dt=lambda v: None)
    monkeypatch.setattr(disp, "ALERT_TAU", 0.20)
    raw = {"S": {"values": [{"value": [{"value": "1"}]}]}}
    t0 = datetime(2026, 1, 1)
    eps = lp.episodes(raw, "S", t0, t0 + timedelta(hours=2), 0)
    # a T+5h call is held 60 min, then pages
    assert eps and eps[0]["start"] == t0 + timedelta(minutes=60)


def test_ops_problems_name_slow_degradation():
    """Operations review 2026-10-21: things that page nobody by themselves."""
    import importlib, time
    serve = importlib.import_module("48_serve")
    fresh = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    quiet = {"nws_stage_audit": {"fetched_utc": fresh, "same": 350, "revised": 0, "dropped": 0, "nwps_errors": 0},
             "disk_free_mb": 9000, "usgs_source": {"series_map_age_days": 5},
             "statewide": {"without_live_data": 50}}
    assert serve.ops_problems(quiet, 0, 0) == []
    bad = {**quiet, "nws_stage_audit": {**quiet["nws_stage_audit"], "revised": 2, "revised_gauges": ["8155300"]},
           "disk_free_mb": 900, "statewide": {"without_live_data": 300}}
    pr = " | ".join(serve.ops_problems(bad, 5, 6))
    for s in ("flood stages changed", "disk free 900", "restarted 5 times", "worse than persistence",
              "300 gauges without live data"):
        assert s in pr, s
    old = {**quiet, "nws_stage_audit": {**quiet["nws_stage_audit"], "fetched_utc": "2026-01-01T00:00:00Z"}}
    assert any("days old" in p for p in serve.ops_problems(old, 0, 0))


def test_skill_is_bad_needs_enough_moving_rivers():
    import importlib
    serve = importlib.import_module("48_serve")
    h = {"live_skill": {"results": {"T+1h": {"mae_moving_ft": 0.6, "persistence_mae_moving_ft": 0.5,
                                             "moving_forecasts": 500}}}}
    assert serve.skill_is_bad(h)
    h["live_skill"]["results"]["T+1h"]["moving_forecasts"] = 50
    assert not serve.skill_is_bad(h)
    assert not serve.skill_is_bad({})
