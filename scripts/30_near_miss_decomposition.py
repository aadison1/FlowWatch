#!/usr/bin/env python3
"""
What a "false alarm" was actually wrong by.

`scripts/28` and `scripts/29` score an alert false whenever the observed
severity never reached HIGH. That is the right definition, but it flattens two
very different mistakes into one number:

  Trinity Rv at Dallas peaked at 37.05 ft in the test period against a 38.0 ft
  HIGH threshold. It never crossed, so all nine of the model's HIGH alerts
  there score as false alarms -- a 100% false alarm rate on the single most
  important gauge in the Dallas pitch. The river was 0.95 ft short on a gauge
  that ranges 11-37 ft.

An emergency manager who was told "major flooding" while the Trinity sat one
foot under its moderate stage was not sent to a dry riverbed. Calling that
identical to an alert raised while the river is at its median level is not
honest in either direction: it overstates the failure here, and it would
understate it somewhere a gauge really was at baseline.

So this reclassifies every false alert episode by how close the river actually
came, using the observed severity during the episode window:

  near_miss    observed reached MODERATE -- one class below the alert
  low          observed reached LOW
  quiet        observed never left NONE -- the alert has no support at all

`quiet` is the number that should worry anyone. `near_miss` is a calibration
problem, not a credibility problem.

It then evaluates candidate screens for suppressing the gauges that produce
unsupported alerts, scored on what they would cost: the useful axis is not how
many bad alerts a screen removes but how many real flood episodes it removes
along with them. Screening on stage-band width fails that test badly; screening
on "headroom" -- how far the action stage sits above anything the river
actually does -- does not.

Reads the episode intervals `scripts/29` cached, so it does not re-run the
model and needs no GPU-scale time -- a couple of minutes over the parquets.

Usage:
  python3 scripts/30_near_miss_decomposition.py [--horizons 1,3,6]
Output:
  data/false_alarm_decomposition.json
"""

import argparse
import json
import sys
import warnings
from collections import defaultdict
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")
cl = import_module("29_county_alert_load")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
CACHE_FILE  = Path("data/episode_intervals.json")
OUT_FILE    = Path("data/false_alarm_decomposition.json")

LABELS = {0: "quiet", 1: "low", 2: "near_miss"}


def classify(max_sev: int) -> str:
    """An alert episode's worst observed severity -> what it was wrong by."""
    return LABELS.get(int(max_sev), "hit")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--horizons", default="1,3,6")
    ap.add_argument("--rule", default="shipped", choices=["shipped", "classifier"])
    ap.add_argument("--cache", default=str(CACHE_FILE))
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]

    print("=" * 70)
    print(f"FALSE ALARM DECOMPOSITION  (rule: {args.rule})")
    print("=" * 70)

    cache = json.loads(Path(args.cache).read_text())
    cutoff = ep.train_test_cutoff()
    print(f"  cutoff {cutoff}, tolerance {ep.MATCH_TOLERANCE_H}h\n")

    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str, "county_code": str})
    sdf["station_id"] = sdf["station_id"].str.strip()
    sdf["county_code"] = sdf["county_code"].fillna("").str.strip()
    sources = dict(zip(sdf["station_id"], sdf["source"]))
    counties = dict(zip(sdf["station_id"], sdf["county_code"]))
    names = dict(zip(sdf["station_id"], sdf["station_name"]))

    # [scope][horizon][label] -> count
    counts = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    per_station = {}            # sid -> counts + the stats screens are built on

    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    for i, f in enumerate(files):
        sid = f.stem.lstrip("0") or f.stem
        needed = any(sid in cache.get(f"{args.rule}|{h}", {}) for h in horizons)
        if not needed:
            continue
        official = sources.get(sid) in ("nws", "nws_spatial")
        cols = (["datetime", "target_height_1h"]
                + [f"target_severity_{h}h" for h in horizons])
        try:
            df = pd.read_parquet(f, columns=cols)
        except Exception as e:
            print(f"  ⚠  {f.name}: {e}")
            continue
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff].sort_values("datetime")
        if len(df) < 24:
            continue
        hours_all = ((df["datetime"] - cl.EPOCH).dt.total_seconds() // 3600).to_numpy()

        # Screen statistics, all from the gauge's own post-cutoff record.
        obs = df["target_height_1h"].dropna()
        row = sdf.loc[sdf.station_id.isin({sid, f.stem})]
        stat = None
        if len(obs) and len(row):
            r = row.iloc[0]
            spread = max(obs.quantile(.99) - obs.quantile(.01), 1e-6)
            stat = {
                "official": bool(official),
                "source": r["source"],
                "span_ft": float(r["major_stage"] - r["action_stage"]),
                # how far the action stage sits above normal, in river-widths
                "headroom": float((r["action_stage"] - obs.median()) / spread),
                "frac_above_action": float((obs >= r["action_stage"]).mean()),
                "alerts": 0, "events": 0, "quiet": 0, "near_miss": 0, "low": 0,
            }

        for h in horizons:
            entry = cache.get(f"{args.rule}|{h}", {}).get(sid)
            if not entry:
                continue
            y = df[f"target_severity_{h}h"].to_numpy()
            valid = np.isfinite(y)
            hours, sev = hours_all[valid], y[valid]
            events = [tuple(e) for e in entry["events"]]
            if stat is not None and h == horizons[0]:
                stat["alerts"] = len(entry["alerts"])
                stat["events"] = len(events)

            tol = ep.MATCH_TOLERANCE_H
            for a0, a1 in entry["alerts"]:
                # False = matches no event, by scripts/28's own predicate, so
                # the two scripts cannot drift apart on what counts as a hit.
                if any(ep.overlaps((a0, a1), e) for e in events):
                    continue
                win = (hours >= a0 - tol) & (hours <= a1 + tol)
                label = classify(sev[win].max() if win.any() else 0)
                counts["all"][h][label] += 1
                if official:
                    counts["official"][h][label] += 1
                if counties.get(sid) == cl.DALLAS_FIPS:
                    counts["dallas"][h][label] += 1
                if stat is not None and h == horizons[0]:
                    stat[label] += 1

        if stat is not None:
            stat["name"] = str(names.get(sid, ""))[:40]
            per_station[sid] = stat

        if (i + 1) % 200 == 0:
            print(f"  [{i+1:4d}/{len(files)}]")

    result = {
        "rule": args.rule,
        "cutoff_utc": str(cutoff),
        "definition": {k: v for k, v in LABELS.items()},
        "counts": {s: {str(h): dict(d) for h, d in hs.items()} for s, hs in counts.items()},
        "per_station": per_station,
    }
    Path(args.out).write_text(json.dumps(result, indent=2))

    print("\n" + "=" * 70)
    print("WHAT THE FALSE ALARMS WERE WRONG BY")
    print("=" * 70)
    for scope in ("official", "all", "dallas"):
        if scope not in counts:
            continue
        print(f"\n{scope}")
        for h in horizons:
            d = counts[scope][h]
            tot = sum(d.values())
            if not tot:
                continue
            nm, lo, q = d.get("near_miss", 0), d.get("low", 0), d.get("quiet", 0)
            print(f"  T+{h}h  n={tot:5d}   "
                  f"near-miss {nm:5d} ({nm/tot:5.1%})   "
                  f"low {lo:5d} ({lo/tot:5.1%})   "
                  f"quiet {q:5d} ({q/tot:5.1%})")

    ps = pd.DataFrame(per_station).T
    if len(ps):
        for c in ("quiet", "alerts", "events", "span_ft", "headroom",
                  "frac_above_action"):
            ps[c] = pd.to_numeric(ps[c])

        print("\n" + "=" * 70)
        print(f"GAUGES WITH THE MOST UNSUPPORTED (quiet) ALERTS — T+{horizons[0]}h")
        print("=" * 70)
        top = ps.nlargest(10, "quiet")
        print(f"  {'station':11s} {'name':34s} {'source':18s} "
              f"{'span':>6s} {'headrm':>7s} {'alerts':>6s} {'events':>6s} {'quiet':>5s}")
        for sid, r in top.iterrows():
            print(f"  {sid:11s} {str(r['name'])[:34]:34s} {str(r['source']):18s} "
                  f"{r.span_ft:6.2f} {r.headroom:7.2f} {int(r.alerts):6d} "
                  f"{int(r.events):6d} {int(r.quiet):5d}")

        print("\n" + "=" * 70)
        print("CANDIDATE SCREENS — what each would cost")
        print("=" * 70)
        print("  A screen is only worth it if it removes unsupported alerts")
        print("  much faster than it removes real floods.\n")
        tq, te, ta = ps.quiet.sum(), ps.events.sum(), ps.alerts.sum()
        print(f"  {'screen':>44s} {'n':>4s} {'quiet cut':>10s} "
              f"{'EVENTS LOST':>12s} {'alerts cut':>11s}")
        est = ~ps.official.astype(bool)
        for lab, m in [
            ("stage-band span < 3 ft",              ps.span_ft < 3),
            ("stage-band span < 1 ft",              ps.span_ft < 1),
            ("headroom > 1 river-width",            ps.headroom > 1),
            ("headroom > 2 river-widths",           ps.headroom > 2),
            ("headroom > 3 river-widths",           ps.headroom > 3),
            ("headroom > 3, estimated only",        (ps.headroom > 3) & est),
            ("<0.1% of record above action, est.",  (ps.frac_above_action < 0.001) & est),
        ]:
            s = ps[m]
            print(f"  {lab:>44s} {len(s):4d} {100*s.quiet.sum()/tq:9.1f}% "
                  f"{100*s.events.sum()/te:11.1f}% {100*s.alerts.sum()/ta:10.1f}%")

        worst_sid = ps.quiet.idxmax()
        w = ps.loc[worst_sid]
        print(f"\n  For comparison, suppressing the single worst gauge "
              f"({worst_sid}, {str(w['name'])[:26]}):")
        print(f"  {'':>44s} {1:4d} {100*w.quiet/tq:9.1f}% "
              f"{100*w.events/te:11.1f}% {100*w.alerts/ta:10.1f}%")

    print(f"\n✓ Saved {args.out}")


if __name__ == "__main__":
    main()
