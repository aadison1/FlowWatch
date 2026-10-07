#!/usr/bin/env python3
"""
Episode-level false alarm rate — the number that predicts alert fatigue.

`scripts/20` measures precision per station-hour. Nobody experiences station
hours. An emergency manager experiences *alert episodes*: the gauge goes
HIGH, stays there a while, and comes back down, and that is one alert
whether it lasted two hours or fourteen. A model that flickers
HIGH->NONE->HIGH across one real flood posts good hourly precision while
generating a stream of separate alerts, and one that over-warns on a single
long event looks far worse hourly than it feels in an EOC.

So this counts episodes:

  alert episode  a run of consecutive hours predicted >= HIGH, runs separated
                 by <= MERGE_GAP_H treated as one (an operator does not
                 experience a one-hour dropout as two alerts)
  event episode  the same construction on the observed severity
  hit            an alert episode overlapping an event episode, allowing
                 MATCH_TOLERANCE_H of slack on either side
  episode FAR    unmatched alert episodes / all alert episodes
  episode POD    event episodes with at least one overlapping alert / all events

Two severity rules are measured, because they differ in what they ship:

  classifier   the severity classifier's output alone — what scripts/20 and
               every published F1 in this project measure
  shipped      max(classifier, severity implied by predicted height against
               the station's flood stages), which is what the API actually
               returns (see docs/model_maintenance_policy.md). It had never
               been measured end-to-end.

Evaluated only on rows after the training cutoff, so every episode is
genuinely unseen AND contiguous in time — script 20's row-level exclusion
punches 8% of rows out at random, which would shred episodes into fragments.

Usage:
  python3 scripts/28_episode_false_alarms.py [--horizons 1,6] [--limit N]
Output:
  data/episode_false_alarms.json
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
train_mod = import_module("13_train_forecast_model")

MODELS_DIR  = Path("models")
DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE    = Path("data/episode_false_alarms.json")

HIGH = 3                 # HIGH and CRITICAL are the alerting classes
MERGE_GAP_H      = 2     # runs separated by <= this many hours are one alert
MATCH_TOLERANCE_H = 1    # slack when matching an alert to an event
STAGE_COLS = ["action_stage", "minor_stage", "moderate_stage", "major_stage"]


def train_test_cutoff() -> pd.Timestamp:
    """
    The datetime scripts/13 split train from test at.

    Taken from the training summary when it's recorded there. Older bundles
    (v5 and earlier) predate that, so fall back to reproducing
    load_dataset()'s per-station sampling — reading only the datetime
    column, since DataFrame.sample() picks row positions from the row count
    and the seed alone, so the same frac and random_state select the same
    rows whether or not the other 100 columns are loaded. That turns
    scripts/23's ~10-minute, 3.8GB full reload into about a minute.
    """
    summary_path = MODELS_DIR / "forecast_training_summary.json"
    if summary_path.exists():
        recorded = json.loads(summary_path.read_text()).get("train_test_cutoff")
        if recorded:
            print(f"  (from {summary_path.name})")
            return pd.Timestamp(recorded)

    source_map = train_mod._load_station_source_map()
    parts = []
    for f in sorted(DATASET_DIR.glob("*.parquet")):
        if f.name.startswith("."):
            continue
        chunk = pd.read_parquet(f, columns=["datetime"])
        source = source_map.get(f.stem.lstrip("0") or f.stem, "unknown")
        frac = 1.0 if source in train_mod.WEAK_THRESHOLD_SOURCES else train_mod.SAMPLE_FRACTION
        if frac < 1.0:
            chunk = chunk.sample(frac=frac, random_state=42)
        parts.append(chunk)
    dts = pd.concat(parts, ignore_index=True)
    dts["datetime"] = pd.to_datetime(dts["datetime"])
    dts = dts.sort_values("datetime").reset_index(drop=True)
    return dts.iloc[int(len(dts) * (1 - train_mod.TEST_FRACTION))]["datetime"]


def height_to_severity(height: np.ndarray, stages) -> np.ndarray:
    """Same ladder as scripts/11/12/14: >= major is CRITICAL, and so on down."""
    st = np.maximum.accumulate(np.asarray(stages, dtype=float))
    return np.searchsorted(st, height, side="right")


def episodes(flag: np.ndarray, hours: np.ndarray) -> list:
    """
    [(start_hour, end_hour), ...] for runs of True in `flag`, where `hours`
    holds each row's hour-index so a break in the data isn't read as a break
    in the episode. Runs separated by <= MERGE_GAP_H are merged.
    """
    idx = np.flatnonzero(flag)
    if len(idx) == 0:
        return []
    runs, start, prev = [], hours[idx[0]], hours[idx[0]]
    for h in hours[idx[1:]]:
        if h - prev > MERGE_GAP_H:
            runs.append((start, prev))
            start = h
        prev = h
    runs.append((start, prev))
    return runs


def overlaps(alert: tuple, event: tuple) -> bool:
    """
    Whether an alert episode covers an event episode, allowing
    MATCH_TOLERANCE_H of slack on either side. Factored out because scripts/30
    needs the same predicate per-alert, and this project has already been
    bitten once by logic that was hand-copied between scripts and then drifted
    (SAMPLE_FRACTION, 2026-08-11).
    """
    a0, a1 = alert
    e0, e1 = event
    return a0 <= e1 + MATCH_TOLERANCE_H and e0 <= a1 + MATCH_TOLERANCE_H


def match(alerts: list, events: list) -> tuple:
    """(hit alerts, matched events) by interval overlap with slack."""
    hits = 0
    matched = set()
    for a in alerts:
        found = False
        for i, e in enumerate(events):
            if overlaps(a, e):
                matched.add(i)
                found = True
        hits += int(found)
    return hits, len(matched)


class Tally:
    def __init__(self):
        self.alerts = self.hits = self.events = self.events_caught = 0
        self.alert_hours = 0
        self.station_years = 0.0
        self.durations = []

    def add(self, alerts, events, hits, caught, years):
        self.alerts += len(alerts)
        self.events += len(events)
        self.hits += hits
        self.events_caught += caught
        self.station_years += years
        self.durations += [a1 - a0 + 1 for a0, a1 in alerts]
        self.alert_hours += sum(a1 - a0 + 1 for a0, a1 in alerts)

    def summary(self):
        far = 1 - (self.hits / self.alerts) if self.alerts else None
        pod = self.events_caught / self.events if self.events else None
        return {
            "alert_episodes": self.alerts,
            "event_episodes": self.events,
            "episode_false_alarm_rate": round(far, 4) if far is not None else None,
            "episode_pod": round(pod, 4) if pod is not None else None,
            "alerts_per_station_year": round(self.alerts / self.station_years, 3)
            if self.station_years else None,
            "false_alerts_per_station_year": round((self.alerts - self.hits) / self.station_years, 3)
            if self.station_years else None,
            "median_alert_duration_h": float(np.median(self.durations)) if self.durations else None,
            "station_years": round(self.station_years, 1),
        }


def main():
    # Episode counts depend on the two definition constants, so they are
    # swept rather than asserted — see the sensitivity table in
    # docs/nws_baseline_comparison.md 5b.
    global MERGE_GAP_H, MATCH_TOLERANCE_H, OUT_FILE

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--horizons", default="1,3,6")
    ap.add_argument("--limit", type=int, default=None, help="stations, for a smoke run")
    ap.add_argument("--merge-gap", type=int, default=MERGE_GAP_H,
                    help="hours; runs separated by <= this are one alert")
    ap.add_argument("--match-tolerance", type=int, default=MATCH_TOLERANCE_H,
                    help="hours of slack when matching an alert to an event")
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()

    MERGE_GAP_H, MATCH_TOLERANCE_H = args.merge_gap, args.match_tolerance
    OUT_FILE = Path(args.out)
    horizons = [int(h) for h in args.horizons.split(",")]

    print("=" * 70)
    print("EPISODE-LEVEL FALSE ALARM RATE")
    print("=" * 70)

    print("\nFinding scripts/13's train/test cutoff...")
    cutoff = train_test_cutoff()
    print(f"  cutoff: {cutoff}  (evaluating only rows after it)")

    bundle = joblib.load(MODELS_DIR / "forecast_model_xgb.pkl")
    scaler, feature_cols = bundle["scaler"], bundle["feature_cols"]

    stages_df = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    stages_df["station_id"] = stages_df["station_id"].str.strip()
    stages = {r["station_id"]: [r[c] for c in STAGE_COLS] for _, r in stages_df.iterrows()}
    sources = dict(zip(stages_df["station_id"], stages_df["source"]))

    # [rule][horizon][scope] -> Tally
    tallies = defaultdict(lambda: defaultdict(lambda: defaultdict(Tally)))

    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    if args.limit:
        files = files[:args.limit]
    print(f"\nProcessing {len(files)} stations...\n")

    for i, f in enumerate(files):
        sid = f.stem.lstrip("0") or f.stem
        source = sources.get(sid, "unknown")
        official = source in ("nws", "nws_spatial")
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

        # hour index relative to this station's first post-cutoff reading, so
        # a gap in reporting stays a gap rather than collapsing two episodes
        hours = ((df["datetime"] - df["datetime"].iloc[0]).dt.total_seconds() // 3600).to_numpy()
        years = (hours[-1] - hours[0] + 1) / 8766.0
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
            pred_h   = train_mod.predict_height(bundle, "reg", h, X, df["current_height"].to_numpy(),
                                                extra=train_mod.height_extra(bundle, df, sid))
            pred_thr = height_to_severity(pred_h, st)
            rules = {
                "classifier": pred_cls,
                "shipped":    np.maximum(pred_cls, pred_thr),
            }

            ev = episodes((y_true[valid] >= HIGH), hours[valid])
            for rule, pred in rules.items():
                al = episodes((pred[valid] >= HIGH), hours[valid])
                hits, caught = match(al, ev)
                for scope in ("all", "official" if official else "estimated"):
                    tallies[rule][h][scope].add(al, ev, hits, caught, years)

        if (i + 1) % 100 == 0:
            t = tallies["shipped"][horizons[0]]["all"]
            print(f"  [{i+1:4d}/{len(files)}] {t.alerts:,} alert episodes, "
                  f"{t.events:,} event episodes so far")

    result = {
        "cutoff_utc": str(cutoff),
        "merge_gap_hours": MERGE_GAP_H,
        "match_tolerance_hours": MATCH_TOLERANCE_H,
        "alert_threshold": "HIGH or CRITICAL",
        "results": {rule: {str(h): {scope: t.summary() for scope, t in scopes.items()}
                           for h, scopes in hs.items()}
                    for rule, hs in tallies.items()},
    }
    OUT_FILE.write_text(json.dumps(result, indent=2))

    print("\n" + "=" * 70)
    print("EPISODE METRICS")
    print("=" * 70)
    for rule in ("classifier", "shipped"):
        for h in horizons:
            print(f"\n{rule}, T+{h}h")
            for scope in ("all", "official", "estimated"):
                s = tallies[rule][h].get(scope)
                if not s or not s.alerts:
                    continue
                m = s.summary()
                print(f"  {scope:9s} FAR={m['episode_false_alarm_rate']:.3f} "
                      f"POD={m['episode_pod']:.3f}  "
                      f"{m['alerts_per_station_year']:.2f} alerts/station-yr "
                      f"({m['false_alerts_per_station_year']:.2f} false)  "
                      f"median {m['median_alert_duration_h']:.0f}h  "
                      f"n={m['alert_episodes']:,}")
    print(f"\n✓ Saved {OUT_FILE}")


if __name__ == "__main__":
    main()
