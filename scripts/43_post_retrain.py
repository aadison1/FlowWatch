#!/usr/bin/env python3
"""
Everything that has to be re-run after a retrain, in order, resumably.

`docs/model_maintenance_policy.md` carries this as a nine-item checklist. A
checklist is the wrong shape for it: the steps have a required order, several
take tens of minutes, and a run that dies halfway — which on this machine
means a dropped external drive — leaves no record of how far it got. This
session retrained three times and re-derived the sequence by hand each time.

What it runs, and why each one goes stale:

  20  comprehensive backtest      every published severity number
  18  named historical events     the three-event lead times
  28  episode-level false alarms  §5b, and the only end-to-end measurement of
                                  the shipped max(classifier, threshold) rule
  29  county alert load           §5c, the Dallas numbers the pitch quotes
  30  false-alarm decomposition   §5c, reads 29's interval cache
  32  per-gauge horizon profile   the API loads this to cap live confidence
  58  calibration                 that confidence and the flood probability a
                                  page quotes mean what they say (§5p)
  47  dispatcher stream           what an EM would receive vs NWS, with lead
                                  time — the numbers the README and pitch quote
  45  holdout F1                  the honest headline: post-cutoff rows only;
                                  publishes what /health and the badge show
  50  station constants           the long-term statistics training used —
  51  upstream layout             and its upstream slots; both REQUIRED in the
                                  bundle, both stale after a dataset rebuild
  46  confidence calibration      fits the correction for the class-weighted
                                  classifier's inflated probabilities and
                                  writes it INTO the bundle (so before 27)
  27  runtime bundle export       a stale bundle serves the old model silently

Deliberately NOT run here:
  25  its model-side constants are hand-copied from script 18's output and
      have to be edited by a human who has read them (policy step 6)
  35/36/37/39/40/42  investigations, not pipeline

Each step records completion in .local_checkpoints/post_retrain.json, so a
re-run after a drive drop resumes instead of repeating forty minutes of
backtest. --force re-runs everything.

Usage:
  python3 scripts/43_post_retrain.py [--force] [--only 20,32] [--dry-run]
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

CHECKPOINT = Path(".local_checkpoints/post_retrain.json")
MODELS_DIR = Path("models")
DATASET    = Path("data/processed/forecast_dataset")

# (id, description, argv, ~minutes)
STEPS = [
    ("20", "comprehensive backtest",
     ["scripts/20_comprehensive_backtest.py"], 50),
    ("18", "named historical events",
     ["scripts/18_backtest_historical_events.py"], 5),
    ("32", "per-gauge horizon reliability (ships to the API)",
     ["scripts/32_gauge_horizon_reliability.py", "--validate"], 12),
    ("28", "episode-level false alarms",
     ["scripts/28_episode_false_alarms.py"], 20),
    ("29", "county alert load",
     ["scripts/29_county_alert_load.py", "--horizons", "1,3,6"], 20),
    ("30", "false-alarm decomposition",
     ["scripts/30_near_miss_decomposition.py"], 3),
    ("45", "holdout F1 on unseen time (publishes the dashboard's figure)",
     ["scripts/45_holdout_compare.py", "models/forecast_model_xgb.pkl",
      "--labels", "live", "--publish"], 25),
    ("46", "confidence calibration (writes the correction into the bundle)",
     ["scripts/46_confidence_calibration.py", "models/forecast_model_xgb.pkl",
      "--labels", "old", "live", "--write-bundle"], 25),
    ("58", "height-forecast confidence and flood-probability calibration",
     ["scripts/58_height_confidence_calibration.py"], 20),
    ("47", "dispatcher's real alert stream vs NWS (the headline numbers)",
     ["scripts/47_gated_alert_stream.py", "--bundle", "live=models/forecast_model_xgb.pkl",
      "--rules", "prob20rhupf6,prob30rhupf6,prob50rhupf6,prob20upf6,prob30upf6,prob50upf6,prob20,prob30,prob50,shipped", "--combined", "--floors", "25", "--persist", "1",
      "--stations-from", "data/nws_false_alarm_rate.json",
      "--out", "data/combined_stream_live.json"], 30),
    ("60", "result figures (docs/figures, from 47/58 and the bundle)",
     ["scripts/60_figures.py"], 1),
    ("50", "per-station training constants the API serves (train/serve parity)",
     ["scripts/50_station_static_features.py"], 3),
    ("51", "upstream slot layout the API fills like training (parity)",
     ["scripts/51_upstream_layout.py"], 3),
    ("27", "runtime bundle export",
     ["scripts/27_export_runtime_bundle.py", "~/flowwatch-runtime"], 2),
]


# Steps that modify models/forecast_model_xgb.pkl in place. They must run
# before 27, which exports the bundle, and they change its fingerprint.
BUNDLE_WRITERS = {"46"}


def storage_ok() -> bool:
    return DATASET.exists() and MODELS_DIR.exists()


def load_state() -> dict:
    if CHECKPOINT.exists():
        try:
            return json.loads(CHECKPOINT.read_text())
        except Exception:
            pass
    return {}


def save_state(state: dict) -> None:
    CHECKPOINT.parent.mkdir(parents=True, exist_ok=True)
    CHECKPOINT.write_text(json.dumps(state, indent=2))


def model_fingerprint() -> str:
    """Bundle mtime+size, so a new model invalidates the whole sequence."""
    p = MODELS_DIR / "forecast_model_xgb.pkl"
    if not p.exists():
        return "missing"
    st = p.stat()
    return f"{int(st.st_mtime)}:{st.st_size}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--force", action="store_true", help="re-run completed steps")
    ap.add_argument("--only", default="", help="comma-separated step ids")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",") if s.strip()}

    print("=" * 70)
    print("POST-RETRAIN SEQUENCE")
    print("=" * 70)

    if not storage_ok():
        print("\nFATAL: dataset or models unreachable — the external drive is "
              "not mounted.\n  diskutil list external; diskutil mount diskNsM",
              file=sys.stderr)
        return 2

    fp = model_fingerprint()
    state = load_state()
    if state.get("model") != fp:
        if state:
            print(f"  model changed since last run — starting the sequence over")
        state = {"model": fp, "done": {}}
    done = state.setdefault("done", {})

    todo = [s for s in STEPS if (not only or s[0] in only)
            and (args.force or s[0] not in done)]
    skipped = [s for s in STEPS if (not only or s[0] in only) and s not in todo]
    total = sum(s[3] for s in todo)
    print(f"  model {fp}")
    print(f"  {len(todo)} step(s) to run, ~{total} min; {len(skipped)} already done\n")
    if args.dry_run:
        for sid, desc, argv, mins in todo:
            print(f"    {sid:>3s}  {desc}  (~{mins} min)")
        return 0

    for sid, desc, argv, mins in todo:
        if not storage_ok():
            print(f"\nFATAL: storage vanished before step {sid} — remount and "
                  f"re-run; completed steps are recorded and will be skipped.",
                  file=sys.stderr)
            save_state(state)
            return 2
        print(f"\n{'─' * 70}\n  [{sid}] {desc}  (~{mins} min)\n{'─' * 70}")
        t0 = time.time()
        log = Path("logs") / f"post_retrain_{sid}.log"
        log.parent.mkdir(exist_ok=True)
        with log.open("w") as fh:
            r = subprocess.run([sys.executable, "-u"] + argv,
                               stdout=fh, stderr=subprocess.STDOUT)
        mins_taken = (time.time() - t0) / 60
        if r.returncode != 0:
            print(f"  ✗ step {sid} failed (exit {r.returncode}) after "
                  f"{mins_taken:.1f} min — see {log}", file=sys.stderr)
            save_state(state)
            return 1
        done[sid] = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                     "minutes": round(mins_taken, 1)}
        if sid in BUNDLE_WRITERS:
            # this step rewrote the bundle itself; that is not a new model,
            # so re-key the checkpoint rather than restart the sequence —
            # but anything AFTER it in the sequence consumed the old bundle
            # and is stale. On 2026-10-07 an export done by hand earlier was
            # carried over as "done", and the runtime bundle shipped
            # September's backtest results.
            state["model"] = model_fingerprint()
            order = [s[0] for s in STEPS]
            for later in order[order.index(sid) + 1:]:
                done.pop(later, None)
            todo.extend(s for s in STEPS
                        if s[0] in order[order.index(sid) + 1:] and s not in todo)
        save_state(state)
        print(f"  ✓ {sid} done in {mins_taken:.1f} min  ({log})")

    print("\n" + "=" * 70)
    print("SEQUENCE COMPLETE")
    print("=" * 70)
    for sid, desc, _, _ in STEPS:
        d = done.get(sid)
        print(f"  {sid:>3s}  {desc:<48s} {d['minutes'] if d else '—':>6} min")
    print("\n  Still needs a human:")
    print("    • scripts/25's EVENTS constants, from the new script 18 run")
    print("    • the numbers quoted in docs/ and CLAUDE.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
