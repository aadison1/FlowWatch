#!/usr/bin/env python3
"""
County-level alert load — what one emergency manager actually receives.

`scripts/28` measures false alarms per gauge. No emergency manager watches a
gauge; they watch a county. Dallas County has 18 USGS gauges (5 with official
NWS flood stages), Harris County has 55. If every gauge pages independently,
a county EM's notification volume is the *sum* of its gauges' alert streams,
which is the number that decides whether this system gets switched off.

The interesting question is whether those alerts cluster. One storm crossing
a basin can push five gauges over stage within the same few hours. If that
arrives as five pages it is five interruptions; if the system collapses it
into one county-level alert it is one. And if *false* alarms cluster the same
way, the county-level false alarm load is far smaller than summing gauges
suggests. Either answer is worth knowing before pitching a county.

So this reports, per county:

  raw alerts/yr        summed gauge alert episodes -- one page per gauge
  county alerts/yr     the same episodes unioned across gauges in the county,
                       so one storm lighting five gauges is one alert
  clustering factor    raw / county. 1.0 means alerts arrive independently;
                       higher means they arrive in bunches
  county FAR / POD     on the unioned episodes: was the county told something
                       was happening when nothing was, and was it told at all

Episodes are built exactly as in `scripts/28` (same merge gap, same match
tolerance, same HIGH+ alert threshold), with one necessary difference: hours
are indexed from a single global epoch rather than each station's own first
reading, because intervals from different gauges have to be comparable before
they can be unioned. Within a station that changes nothing -- a gap in
reporting is still a gap.

Evaluated only on rows after the training cutoff, so every episode is unseen.

Usage:
  python3 scripts/29_county_alert_load.py [--horizons 1,3,6] [--limit N]
Output:
  data/county_alert_load.json      county metrics
  data/episode_intervals.json      per-station episode intervals (cache, so a
                                   future rollup need not re-run the model)
"""

import argparse
import json
import sys
import warnings
from collections import defaultdict
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")

MODELS_DIR  = Path("models")
DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE    = Path("data/county_alert_load.json")
CACHE_FILE  = Path("data/episode_intervals.json")

# Every station's hours are measured from here, so intervals from different
# gauges can be unioned. Any fixed instant before the test period works.
EPOCH = pd.Timestamp("2000-01-01")
HOURS_PER_YEAR = 8766.0

DALLAS_FIPS = "48113"


def union(intervals: list, gap: int) -> list:
    """
    Merge overlapping intervals, and intervals separated by <= `gap`, into the
    fewest covering intervals. This is what turns five gauges alerting during
    one storm into one county alert.
    """
    if not intervals:
        return []
    out = []
    for lo, hi in sorted(intervals):
        if out and lo - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return [tuple(x) for x in out]


class CountyTally:
    """Raw (per-gauge) and unioned (per-county) accounting side by side."""

    def __init__(self):
        self.alerts = defaultdict(list)   # station -> [(lo, hi)]
        self.events = defaultdict(list)
        self.raw_alerts = 0
        self.raw_hits = 0
        # Exposure is when the county's gauges were *reporting*, not when they
        # were alerting. Deriving it from alert intervals gives a county whose
        # only alert lasted an hour a one-hour year, and an alert rate of 8766.
        self.obs_lo = None
        self.obs_hi = None
        self.gauge_hours = 0.0

    def add(self, sid, alerts, events, hits, obs_lo, obs_hi):
        self.alerts[sid] += alerts
        self.events[sid] += events
        self.raw_alerts += len(alerts)
        self.raw_hits += hits
        self.gauge_hours += obs_hi - obs_lo + 1
        self.obs_lo = obs_lo if self.obs_lo is None else min(self.obs_lo, obs_lo)
        self.obs_hi = obs_hi if self.obs_hi is None else max(self.obs_hi, obs_hi)

    def summary(self, years, gap, tol):
        flat_a = [i for v in self.alerts.values() for i in v]
        flat_e = [i for v in self.events.values() for i in v]
        ca = union(flat_a, gap)
        ce = union(flat_e, gap)
        hits, caught = ep.match(ca, ce)
        far = 1 - hits / len(ca) if ca else None
        pod = caught / len(ce) if ce else None
        raw_far = 1 - self.raw_hits / self.raw_alerts if self.raw_alerts else None
        return {
            "gauges": len(self.alerts),
            "years": round(years, 1),
            "gauge_years": round(self.gauge_hours / HOURS_PER_YEAR, 1),
            "raw_alert_episodes": self.raw_alerts,
            "county_alert_episodes": len(ca),
            "county_event_episodes": len(ce),
            "raw_alerts_per_year": round(self.raw_alerts / years, 2) if years else None,
            "county_alerts_per_year": round(len(ca) / years, 2) if years else None,
            "county_false_alerts_per_year":
                round(len(ca) * far / years, 2) if (far is not None and years) else None,
            "clustering_factor":
                round(self.raw_alerts / len(ca), 2) if ca else None,
            "raw_far": round(raw_far, 4) if raw_far is not None else None,
            "county_far": round(far, 4) if far is not None else None,
            "county_pod": round(pod, 4) if pod is not None else None,
        }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--horizons", default="1,3,6")
    ap.add_argument("--limit", type=int, default=None, help="stations, for a smoke run")
    ap.add_argument("--merge-gap", type=int, default=ep.MERGE_GAP_H)
    ap.add_argument("--match-tolerance", type=int, default=ep.MATCH_TOLERANCE_H)
    ap.add_argument("--out", default=str(OUT_FILE))
    ap.add_argument("--cache", default=str(CACHE_FILE))
    args = ap.parse_args()

    # scripts/28's matcher reads its tolerance off the module, so set it there.
    ep.MERGE_GAP_H = gap = args.merge_gap
    ep.MATCH_TOLERANCE_H = tol = args.match_tolerance
    horizons = [int(h) for h in args.horizons.split(",")]

    print("=" * 70)
    print("COUNTY-LEVEL ALERT LOAD")
    print("=" * 70)

    print("\nTrain/test cutoff...")
    cutoff = ep.train_test_cutoff()
    print(f"  cutoff: {cutoff}  (evaluating only rows after it)")
    print(f"  merge gap {gap}h, match tolerance {tol}h, alert = HIGH or CRITICAL")

    bundle = joblib.load(MODELS_DIR / "forecast_model_xgb.pkl")
    scaler, feature_cols = bundle["scaler"], bundle["feature_cols"]

    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str, "county_code": str})
    sdf["station_id"] = sdf["station_id"].str.strip()
    sdf["county_code"] = sdf["county_code"].fillna("").str.strip()
    stages = {r["station_id"]: [r[c] for c in ep.STAGE_COLS] for _, r in sdf.iterrows()}
    sources = dict(zip(sdf["station_id"], sdf["source"]))
    counties = dict(zip(sdf["station_id"], sdf["county_code"]))
    cnames = {r["county_code"]: r["county_name"] for _, r in sdf.iterrows()}

    # [rule][horizon][scope][fips] -> CountyTally
    tallies = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: defaultdict(CountyTally))))
    cache = defaultdict(dict)

    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    if args.limit:
        files = files[:args.limit]
    print(f"\nProcessing {len(files)} stations...\n")

    for i, f in enumerate(files):
        sid = f.stem.lstrip("0") or f.stem
        fips = counties.get(sid, "")
        if not fips:
            continue
        official = sources.get(sid) in ("nws", "nws_spatial")
        st = stages.get(sid)
        if st is None or any(pd.isna(v) for v in st):
            continue
        try:
            df = pd.read_parquet(f)
        except Exception as e:
            print(f"  ⚠  {f.name}: {e}")
            continue

        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff]
        if len(df) < 24:
            continue
        df = df.sort_values("datetime")

        # Global epoch, so these intervals can be unioned with other gauges'.
        hours = ((df["datetime"] - EPOCH).dt.total_seconds() // 3600).to_numpy()
        X = scaler.transform(df[feature_cols].fillna(0).to_numpy(dtype=np.float32))

        for h in horizons:
            true_col = f"target_severity_{h}h"
            if true_col not in df.columns:
                continue
            y_true = df[true_col].to_numpy()
            valid = np.isfinite(y_true)
            if valid.sum() < 24:
                continue

            pred_cls = bundle["horizon_models_cls"][h].predict(X)
            pred_h   = ep.train_mod.predict_height(bundle, "reg", h, X, df["current_height"].to_numpy(),
                                                   extra=ep.train_mod.height_extra(bundle, df, sid))
            pred_thr = ep.height_to_severity(pred_h, st)
            rules = {
                "classifier": pred_cls,
                "shipped":    np.maximum(pred_cls, pred_thr),
            }

            events = ep.episodes((y_true[valid] >= ep.HIGH), hours[valid])
            for rule, pred in rules.items():
                alerts = ep.episodes((pred[valid] >= ep.HIGH), hours[valid])
                hits, _ = ep.match(alerts, events)
                obs_lo, obs_hi = float(hours[valid][0]), float(hours[valid][-1])
                for scope in ("all",) + (("official",) if official else ()):
                    tallies[rule][h][scope][fips].add(
                        sid, alerts, events, hits, obs_lo, obs_hi)
                cache[f"{rule}|{h}"][sid] = {"alerts": alerts, "events": events}

        if (i + 1) % 100 == 0:
            n = len(tallies["shipped"][horizons[0]]["all"])
            print(f"  [{i+1:4d}/{len(files)}] {n} counties with alerts so far")

    # ── report ──────────────────────────────────────────────────
    def county_years(t):
        """Wall-clock years the county had at least one gauge reporting."""
        if t.obs_lo is None:
            return 0.0
        return (t.obs_hi - t.obs_lo + 1) / HOURS_PER_YEAR

    result = {
        "cutoff_utc": str(cutoff),
        "merge_gap_hours": gap,
        "match_tolerance_hours": tol,
        "alert_threshold": "HIGH or CRITICAL",
        "note": "raw = one page per gauge; county = unioned across the county's gauges",
        "results": {},
    }

    for rule in ("classifier", "shipped"):
        result["results"][rule] = {}
        for h in horizons:
            result["results"][rule][str(h)] = {}
            for scope in ("all", "official"):
                per = {}
                for fips, t in tallies[rule][h][scope].items():
                    yrs = county_years(t)
                    if yrs <= 0:
                        continue
                    s = t.summary(yrs, gap, tol)
                    s["county_name"] = cnames.get(fips, "")
                    per[fips] = s
                result["results"][rule][str(h)][scope] = per

    Path(args.out).write_text(json.dumps(result, indent=2))
    Path(args.cache).write_text(json.dumps(
        {k: {s: {"alerts": v["alerts"], "events": v["events"]} for s, v in d.items()}
         for k, d in cache.items()}, indent=2))

    print("\n" + "=" * 70)
    print("AGGREGATE — median county, shipped rule")
    print("=" * 70)
    for h in horizons:
        for scope in ("all", "official"):
            per = result["results"]["shipped"][str(h)][scope]
            if not per:
                continue
            cf = [v["clustering_factor"] for v in per.values() if v["clustering_factor"]]
            raw = [v["raw_alerts_per_year"] for v in per.values()]
            cy  = [v["county_alerts_per_year"] for v in per.values()]
            fa  = [v["county_false_alerts_per_year"] for v in per.values()
                   if v["county_false_alerts_per_year"] is not None]
            far = [v["county_far"] for v in per.values() if v["county_far"] is not None]
            pod = [v["county_pod"] for v in per.values() if v["county_pod"] is not None]
            print(f"\nT+{h}h  {scope}  ({len(per)} counties)")
            print(f"  raw alerts/county-yr    median {np.median(raw):6.2f}   mean {np.mean(raw):6.2f}")
            print(f"  county alerts/county-yr median {np.median(cy):6.2f}   mean {np.mean(cy):6.2f}")
            print(f"  clustering factor       median {np.median(cf):6.2f}   mean {np.mean(cf):6.2f}")
            print(f"  county false alerts/yr  median {np.median(fa):6.2f}   mean {np.mean(fa):6.2f}")
            print(f"  county FAR              median {np.median(far):6.3f}")
            print(f"  county POD              median {np.median(pod):6.3f}")

    print("\n" + "=" * 70)
    print("DALLAS COUNTY (48113) — the pitch target")
    print("=" * 70)
    for rule in ("classifier", "shipped"):
        for h in horizons:
            for scope in ("all", "official"):
                d = result["results"][rule][str(h)][scope].get(DALLAS_FIPS)
                if not d:
                    continue
                print(f"\n{rule:10s} T+{h}h  {scope:8s} "
                      f"{d['gauges']} gauges over {d['years']} yr")
                print(f"  raw {d['raw_alerts_per_year']:.2f} alerts/yr  ->  "
                      f"county {d['county_alerts_per_year']:.2f}/yr "
                      f"(x{d['clustering_factor']} clustering), "
                      f"{d['county_false_alerts_per_year']:.2f} false/yr")
                print(f"  county FAR {d['county_far']:.3f}  POD {d['county_pod']:.3f}"
                      if d["county_pod"] is not None else
                      f"  county FAR {d['county_far']:.3f}")

    print("\n" + "=" * 70)
    print("BUSIEST COUNTIES — shipped, T+1h, all gauges, by raw alerts/yr")
    print("=" * 70)
    per = result["results"]["shipped"][str(horizons[0])]["all"]
    top = sorted(per.items(), key=lambda kv: -kv[1]["raw_alerts_per_year"])[:12]
    print(f"\n  {'county':22s} {'gauges':>6s} {'raw/yr':>7s} {'cty/yr':>7s} "
          f"{'x':>5s} {'false/yr':>9s} {'FAR':>6s}")
    for fips, d in top:
        print(f"  {d['county_name'][:22]:22s} {d['gauges']:6d} "
              f"{d['raw_alerts_per_year']:7.2f} {d['county_alerts_per_year']:7.2f} "
              f"{d['clustering_factor']:5.2f} {d['county_false_alerts_per_year']:9.2f} "
              f"{d['county_far']:6.3f}")

    print(f"\n✓ Saved {args.out}")
    print(f"✓ Saved {args.cache}")


if __name__ == "__main__":
    main()
