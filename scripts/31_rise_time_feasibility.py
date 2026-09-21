#!/usr/bin/env python3
"""
Which forecast horizons are physically possible at which gauge.

Dallas County is the pitch target and its official gauges catch 9 of 9 real
HIGH+ episodes at T+1h and 1 of 9 at T+6h (§5c). That reads like a model
defect. It is not. Dallas's official gauges go from below action stage to HIGH
in a median of 2 hours, against 10 hours statewide. Six hours before those
episodes the river was quiet, so there was nothing in the gauge record to see.

The model's inputs are the last 48 hours of gauge height, upstream gauges, and
*observed* precipitation. None of that can anticipate a rise that has not
begun. So for a gauge whose floods arrive in two hours, a six-hour forecast is
not a harder problem, it is a different one, and it needs forecast rainfall
(QPF) rather than a better regressor.

This measures the constraint directly. For every upcrossing of HIGH at an
official-stage gauge, it walks back to the last hour the river was below action
stage; that gap is the rise time. A gauge whose rise times are mostly under N
hours cannot support an honest T+Nh severity forecast from gauge data alone.

It then tests the explanation rather than asserting it, by splitting gauges on
rise time and comparing how their detection actually decays from T+1h to T+6h
in `scripts/29`'s cached episodes. If the story is right, fast gauges should
lose far more detection with horizon than slow ones.

Usage:
  python3 scripts/31_rise_time_feasibility.py
Output:
  data/rise_time_feasibility.json
"""

import json
import sys
import warnings
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
CACHE_FILE  = Path("data/episode_intervals.json")
OUT_FILE    = Path("data/rise_time_feasibility.json")

DALLAS_FIPS = "48113"
MAX_RISE_H  = 24 * 14      # beyond a fortnight the "rise" is a different event
HORIZONS    = (1, 3, 6)


def rise_times(h: np.ndarray, t: np.ndarray, action: float, high: float) -> list:
    """Hours from last below-action reading to each upcrossing of HIGH."""
    above = h >= high
    if len(above) < 2:
        return []
    onsets = np.flatnonzero(above & ~np.r_[False, above[:-1]])
    out = []
    for s in onsets:
        below = np.flatnonzero(h[:s] < action)
        if not len(below):
            continue
        gap = (t[s] - t[below[-1]]) / np.timedelta64(1, "h")
        if 0 < gap <= MAX_RISE_H:
            out.append(float(gap))
    return out


def main():
    print("=" * 70)
    print("RISE TIME vs FORECAST HORIZON — official-stage gauges")
    print("=" * 70)

    cutoff = ep.train_test_cutoff()
    print(f"  cutoff {cutoff}\n")

    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str, "county_code": str})
    sdf["station_id"] = sdf.station_id.str.strip()
    sdf["county_code"] = sdf.county_code.fillna("").str.strip()

    cache = json.loads(CACHE_FILE.read_text()) if CACHE_FILE.exists() else {}

    per_station = {}
    for f in sorted(DATASET_DIR.glob("*.parquet")):
        if f.name.startswith("."):
            continue
        sid = f.stem.lstrip("0") or f.stem
        r = sdf[sdf.station_id.isin({sid, f.stem})]
        if not len(r):
            continue
        r = r.iloc[0]
        if r["source"] not in ("nws", "nws_spatial"):
            continue
        if pd.isna(r["action_stage"]) or pd.isna(r["moderate_stage"]):
            continue

        df = pd.read_parquet(f, columns=["datetime", "target_height_1h"])
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df.datetime > cutoff].sort_values("datetime")
        if len(df) < 48:
            continue

        rt = rise_times(df.target_height_1h.to_numpy(), df.datetime.to_numpy(),
                        float(r["action_stage"]), float(r["moderate_stage"]))
        if not rt:
            continue

        rec = {
            "name": str(r["station_name"])[:40],
            "county": r["county_code"],
            "dallas": r["county_code"] == DALLAS_FIPS,
            "n_onsets": len(rt),
            "median_rise_h": float(np.median(rt)),
            **{f"frac_under_{h}h": float(np.mean(np.array(rt) < h)) for h in HORIZONS},
        }
        # detection actually achieved, per horizon, from scripts/29's cache
        for h in HORIZONS:
            e = cache.get(f"shipped|{h}", {}).get(sid)
            if not e:
                continue
            ev = [tuple(x) for x in e["events"]]
            al = [tuple(x) for x in e["alerts"]]
            if ev:
                _, caught = ep.match(al, ev)
                rec[f"pod_{h}h"] = caught / len(ev)
                rec[f"events_{h}h"] = len(ev)
        per_station[f.stem] = rec

    d = pd.DataFrame(per_station).T
    for c in d.columns:
        if c not in ("name", "county"):
            d[c] = pd.to_numeric(d[c], errors="coerce")

    all_rt = [(s, v["median_rise_h"], v["n_onsets"]) for s, v in per_station.items()]
    tot = int(sum(n for _, _, n in all_rt))
    print(f"gauges with a measurable HIGH onset: {len(d)}   onsets: {tot}\n")

    print(f"  {'group':22s} {'gauges':>6s} {'onsets':>7s} {'median rise':>12s} "
          f"{'<6h':>7s} {'<3h':>7s}")
    for lab, m in [("all official", d.index == d.index),
                   ("Dallas County", d.dallas == 1),
                   ("rest of state", d.dallas != 1)]:
        s = d[m]
        if not len(s):
            continue
        n = int(s.n_onsets.sum())
        # onset-weighted, so a gauge with 30 floods counts more than one with 1
        w = lambda col: float((s[col] * s.n_onsets).sum() / n)
        print(f"  {lab:22s} {len(s):6d} {n:7d} "
              f"{np.median(np.repeat(s.median_rise_h, s.n_onsets.astype(int))):11.1f}h "
              f"{w('frac_under_6h'):6.1%} {w('frac_under_3h'):6.1%}")

    # ── does rise time actually explain the decay? ──────────────
    print("\n" + "=" * 70)
    print("TESTING THE EXPLANATION — detection decay by gauge speed")
    print("=" * 70)
    ok = d.dropna(subset=["pod_1h", "pod_6h"])
    ok = ok[ok.get("events_1h", 0) >= 2]
    if len(ok) >= 6:
        fast = ok[ok.median_rise_h <= 6]
        slow = ok[ok.median_rise_h > 6]
        print(f"\n  {'group':28s} {'gauges':>6s} {'POD T+1h':>9s} {'POD T+6h':>9s} {'drop':>7s}")
        for lab, s in [("fast (median rise <= 6h)", fast), ("slow (median rise > 6h)", slow)]:
            if not len(s):
                continue
            p1, p6 = s.pod_1h.mean(), s.pod_6h.mean()
            print(f"  {lab:28s} {len(s):6d} {p1:9.3f} {p6:9.3f} {p1-p6:7.3f}")
        if len(fast) >= 3 and len(slow) >= 3:
            c = ok[["median_rise_h"]].assign(drop=ok.pod_1h - ok.pod_6h).corr().iloc[0, 1]
            print(f"\n  correlation(median rise time, POD drop T+1h->T+6h) = {c:+.3f}")
            print("  negative = slower rivers lose less detection, which is the"
                  "\n  direction the explanation predicts")
    else:
        print("  too few gauges with repeat events to test")

    print("\n" + "=" * 70)
    print("GAUGES WHERE A 6-HOUR FORECAST IS STRUCTURALLY UNSUPPORTED")
    print("=" * 70)
    bad = d[(d.frac_under_6h >= 0.75) & (d.n_onsets >= 3)].sort_values("median_rise_h")
    print(f"  (>=75% of HIGH onsets arrive within 6h of the river being quiet)\n")
    print(f"  {'station':11s} {'name':36s} {'onsets':>6s} {'median':>7s} {'<6h':>6s}")
    for sid, r in bad.head(20).iterrows():
        print(f"  {sid:11s} {str(r['name'])[:36]:36s} {int(r.n_onsets):6d} "
              f"{r.median_rise_h:6.1f}h {r.frac_under_6h:5.0%}")
    print(f"\n  {len(bad)} of {len(d)} official gauges with >=3 onsets qualify.")

    OUT_FILE.write_text(json.dumps({
        "cutoff_utc": str(cutoff),
        "definition": "rise = hours from last below-action reading to HIGH upcrossing",
        "per_station": per_station,
    }, indent=2))
    print(f"\n✓ Saved {OUT_FILE}")


if __name__ == "__main__":
    main()
