#!/usr/bin/env python3
"""
Should a page be allowed to come from a horizon the gauge cannot support?

Every gauge carries a reliable horizon (scripts/32: profiled on pre-cutoff
data only, validated out of sample — gauges it flags lost 0.444 more
detection at T+6h). In severity mode it capped confidence; in probability
mode, which pages today, it does nothing: a 20% chance at T+6h pages even at
a creek whose floods arrive in two hours. White Rock Ck — reliable to +4 h —
is 10 of Dallas County's 17 false pages.

The gate is fixed by pre-cutoff data, not tuned here, so whatever it does on
the 304 unseen floods is a fair measurement. Rules, scored by scripts/47's
tally_stream() on NWS's 336 gauges (shipped = prob20 + upstream wave):

  shipped     every horizon may page
  gate        forecast pages only from horizons <= the gauge's reliable horizon
  gate50      beyond it, a page needs a 50% chance instead of 20%

Usage:
  python3 scripts/70_reliable_horizon_gate.py [--dallas]
Output:
  data/reliable_horizon_gate.json  (or _dallas.json)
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
    fc = bundle["feature_cols"]
    acc = defaultdict(lambda: {"alerts": 0, "false": 0, "events": 0, "leads": [], "years": 0.0})
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if f.stem.lstrip("0") in gauges)
    n_capped = 0
    for i, f in enumerate(files):
        sid = f.stem.lstrip("0")
        st = stages.get(sid)
        if st is None or any(pd.isna(v) for v in st):
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff].sort_values("datetime")
        if len(df) < 24:
            continue
        hours = ((df["datetime"] - df["datetime"].iloc[0]).dt.total_seconds() // 3600).to_numpy()
        years = (hours[-1] - hours[0] + 1) / 8766.0
        cur = df["current_height"].to_numpy()
        obs = ep.height_to_severity(cur, st)
        events = ep.episodes(obs >= HIGH, hours)
        upf = gs.upstream_flood(df, sid, layout, stages, 6.0)
        X = bundle["scaler"].transform(df[fc].fillna(0).to_numpy(np.float32))
        xe = ep.train_mod.height_extra(bundle, df, sid)
        q0 = np.zeros((len(df), 5))
        mh = max_h.get(sid)
        n_capped += mh is not None and mh < 6
        fires = {"shipped": obs >= HIGH, "gate": obs >= HIGH, "gate50": obs >= HIGH}
        for h in gs.ALL_HORIZONS:
            hp = tuple(ep.train_mod.predict_height(bundle, k, h, X, cur, extra=xe) for k in ("reg", "q10", "q90"))
            k = 2 if h >= 4 else 1
            f20 = gs.persisted(gs.rule_severity_and_confidence("prob20", q0, *hp, cur, st, None)[0] >= HIGH, hours, k)
            f50 = gs.persisted(gs.rule_severity_and_confidence("prob50", q0, *hp, cur, st, None)[0] >= HIGH, hours, k)
            beyond = mh is not None and h > mh
            fires["shipped"] |= f20
            fires["gate"] |= (np.zeros_like(f20) if beyond else f20)
            fires["gate50"] |= (f50 if beyond else f20)
        for name, fire in fires.items():
            gs.tally_stream(acc[name], fire | upf, obs, events, st, cur, hours, years, sid)
        if (i + 1) % 50 == 0:
            print(f"  {i+1}/{len(files)}")
    out = {}
    print(f"\n{len(files)} gauges ({n_capped} with a reliable horizon under 6 h)")
    print(f"{'rule':9s} {'FAR':>6s} {'alerts':>6s} {'false':>5s} {'floods':>6s} {'>=1h':>6s} {'>=3h':>6s} {'lead':>5s} {'CRIT':>5s} {'fast':>5s}")
    for name, a in acc.items():
        r = exc.summarise(a)
        out[name] = r
        print(f"{name:9s} {r['far']:6.3f} {r['alerts']:6d} {r['false']:5d} {r['floods']:6d} {r['warned_1h_before']:6.1%} "
              f"{r['warned_3h_before']:6.1%} {r['median_lead_h']:5.1f} {(r['critical_warned_1h'] or 0):5.0%} {(r['fast_warned_1h'] or 0):5.0%}")
    p = Path("data/reliable_horizon_gate" + ("_dallas" if args.dallas else "") + ".json")
    p.write_text(json.dumps({"cutoff": str(cutoff), "gauges": len(files), "results": out}, indent=1))
    print(f"✓ {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
