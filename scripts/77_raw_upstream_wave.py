#!/usr/bin/env python3
"""
Should the upstream-wave page read the upstream gauge's latest level, not
the model's 3-hour mean of it?

The upstream-wave rule (§5q, live since 2026-10-10) pages a gauge when an
official gauge upstream is at or above its moderate stage and rising >= 6 ft
in 3 h. It reads the same up{k}_* inputs the model gets — a 3-hour MEAN of
the upstream level and the change in that mean — because that is what the
backtest had. Replaying Kerr County 2025 through the live code (scripts/76)
showed what that smoothing costs on a flash flood: Hunt crossed moderate at
08:15 UTC and was rising 6 ft in 3 h by ~08:20 on its raw readings, but its
3-hour mean did not cross until ~09:15 — an hour of Kerrville's warning.

The rule is a paging rule, not a model input, so it is free to read the
upstream gauge directly. This scores that, on unseen time, with the rest of
the shipped stream unchanged (prob20 + reliable-horizon gate), scored by
scripts/47's tally_stream() on NWS's 336 gauges:

  smoothed6   the shipped rule (3-h means, >= 6 ft)
  rawN        upstream gauge's own hourly level >= its moderate stage and
              up >= N ft on 3 h before (N = 6, 8, 10)

The upstream level here is the upstream gauge's own dataset row for the same
hour (an hourly mean, as everything in the backtest is); live, it would be
its latest reading.

Usage:
  python3 scripts/77_raw_upstream_wave.py [--dallas]
Output:
  data/raw_upstream_wave.json  (or _dallas.json)
"""

import argparse
import json
import sys
from collections import defaultdict
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")
gs = import_module("47_gated_alert_stream")
exc = import_module("63_exceedance_model")

DATASET_DIR = Path("data/processed/forecast_dataset")
RELIAB = Path("data/raw/gauge_horizon_reliability.csv")
NWS_GAUGES = Path("data/nws_false_alarm_rate.json")
DALLAS = Path("data/dallas_official_gauges.json")
HIGH = 3
RAW_FLOORS = (6.0, 8.0, 10.0)


def upstream_level(uid, files, cutoff, cache):
    """An upstream gauge's own hourly level after the cutoff, indexed by hour."""
    if uid not in cache:
        f = files.get(uid)
        s = None
        if f is not None:
            d = pd.read_parquet(f, columns=["datetime", "current_height"])
            d["datetime"] = pd.to_datetime(d["datetime"])
            d = d[d["datetime"] > cutoff - pd.Timedelta(hours=6)]
            s = d.drop_duplicates("datetime").set_index("datetime")["current_height"].sort_index()
        cache[uid] = s
    return cache[uid]


def raw_wave(df, sid, layout, stages, files, cutoff, cache, floor):
    out = np.zeros(len(df), dtype=bool)
    t = df["datetime"]
    for k in range(1, 4):
        uid = layout.get((sid, k))
        st_up = stages.get(uid) if uid else None
        if st_up is None or pd.isna(st_up[2]):
            continue
        lev = upstream_level(uid, files, cutoff, cache)
        if lev is None or lev.empty:
            continue
        now = lev.reindex(t).to_numpy()
        before = lev.reindex(t - pd.Timedelta(hours=3)).to_numpy()
        with np.errstate(invalid="ignore"):
            out |= (now >= st_up[2]) & ((now - before) >= floor)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dallas", action="store_true", help="Dallas County's 5 official gauges")
    args = ap.parse_args()
    bundle = joblib.load("models/forecast_model_xgb.pkl")
    stages, layout = exc.load_official_stages(), exc.load_layout()
    cutoff = ep.train_test_cutoff()
    rel = pd.read_csv(RELIAB, dtype={"station_id": str})
    max_h = {r.station_id.lstrip("0"): (int(r.max_reliable_horizon) if pd.notna(r.max_reliable_horizon) else None)
             for r in rel.itertuples()}
    src = DALLAS if args.dallas else NWS_GAUGES
    gauges = {str(g).lstrip("0") for g in json.loads(src.read_text())["gauge_ids"]}
    all_files = {f.stem.lstrip("0"): f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith(".")}
    fc = bundle["feature_cols"]
    acc = defaultdict(lambda: {"alerts": 0, "false": 0, "events": 0, "leads": [], "years": 0.0})
    files = sorted(f for s, f in all_files.items() if s in gauges)
    cache: dict = {}
    for i, f in enumerate(files):
        sid = f.stem.lstrip("0")
        st = stages.get(sid)
        if st is None or any(pd.isna(v) for v in st):
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff].sort_values("datetime").reset_index(drop=True)
        if len(df) < 24:
            continue
        hours = ((df["datetime"] - df["datetime"].iloc[0]).dt.total_seconds() // 3600).to_numpy()
        years = (hours[-1] - hours[0] + 1) / 8766.0
        cur = df["current_height"].to_numpy()
        obs = ep.height_to_severity(cur, st)
        events = ep.episodes(obs >= HIGH, hours)
        X = bundle["scaler"].transform(df[fc].fillna(0).to_numpy(np.float32))
        xe = ep.train_mod.height_extra(bundle, df, sid)
        q0 = np.zeros((len(df), 5))
        mh = max_h.get(sid)
        gate = obs >= HIGH
        for h in gs.ALL_HORIZONS:
            if mh is not None and h > mh:
                continue
            hp = tuple(ep.train_mod.predict_height(bundle, k, h, X, cur, extra=xe) for k in ("reg", "q10", "q90"))
            f20 = gs.rule_severity_and_confidence("prob20", q0, *hp, cur, st, None)[0] >= HIGH
            gate |= gs.persisted(f20, hours, 2 if h >= 4 else 1)
        waves = {"smoothed6": gs.upstream_flood(df, sid, layout, stages, 6.0)}
        for fl in RAW_FLOORS:
            waves[f"raw{fl:g}"] = raw_wave(df, sid, layout, stages, all_files, cutoff, cache, fl)
        waves["none"] = np.zeros(len(df), dtype=bool)
        for name, w in waves.items():
            gs.tally_stream(acc[name], gate | w, obs, events, st, cur, hours, years, sid)
        if (i + 1) % 50 == 0:
            print(f"  {i+1}/{len(files)}", flush=True)
    out = {}
    print(f"\n{len(files)} gauges — shipped stream (prob20, reliable-horizon gate) + upstream wave variant")
    print(f"{'wave':10s} {'FAR':>6s} {'alerts':>6s} {'false':>5s} {'floods':>6s} {'>=1h':>6s} {'>=3h':>6s} "
          f"{'lead':>5s} {'CRIT':>5s} {'fast':>5s}")
    for name, a in acc.items():
        r = exc.summarise(a)
        out[name] = r
        print(f"{name:10s} {r['far']:6.3f} {r['alerts']:6d} {r['false']:5d} {r['floods']:6d} "
              f"{r['warned_1h_before']:6.1%} {r['warned_3h_before']:6.1%} {r['median_lead_h']:5.1f} "
              f"{(r['critical_warned_1h'] or 0):5.0%} {(r['fast_warned_1h'] or 0):5.0%}")
    p = Path("data/raw_upstream_wave" + ("_dallas" if args.dallas else "") + ".json")
    p.write_text(json.dumps({"cutoff": str(cutoff), "gauges": len(files), "results": out}, indent=1, default=float))
    print(f"✓ {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
