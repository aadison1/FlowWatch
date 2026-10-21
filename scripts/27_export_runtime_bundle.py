#!/usr/bin/env python3
"""
Copy everything the API needs to serve forecasts into one self-contained
directory, so it can run without the external drive.

`data/` and `models/` are symlinks to NO NAME, but serving forecasts only
touches a handful of files — the model bundle, the flood stages, two small
lookup tables and the backtest summary. Roughly 137 MB, against ~7 GB of
training data on the drive. Everything else there (the forecast dataset,
raw gauge history, boundary geometry) exists for scripts 12/13/18/20/23/26
and is never read at request time.

The API resolves its paths through FLOODWATCH_DATA_DIR / FLOODWATCH_MODELS_DIR,
so pointing those at the exported bundle is all that's needed. This is also
the artifact to deploy when the system gets hosted: it is the whole runtime.

Usage:
  python3 scripts/27_export_runtime_bundle.py [DEST]     # default ./runtime_bundle
  python3 scripts/27_export_runtime_bundle.py --check DEST
"""

import argparse
import json
import shutil
import sys
from pathlib import Path

DATA_DIR   = Path("data")
MODELS_DIR = Path("models")

# (source, path inside the bundle, required?) — mirrors the DATA_DIR /
# MODELS_DIR constants at the top of scripts/14_forecast_api.py. If that
# file learns to read something new at request time, add it here too or the
# bundle silently serves a degraded API.
FILES = [
    (MODELS_DIR / "forecast_model_xgb.pkl",                    "models/forecast_model_xgb.pkl",                    True),
    (MODELS_DIR / "forecast_training_summary.json",            "models/forecast_training_summary.json",            True),
    (DATA_DIR / "raw/flood_stages.csv",                        "data/raw/flood_stages.csv",                        True),
    (DATA_DIR / "raw/nhd/upstream_pairs.json",                 "data/raw/nhd/upstream_pairs.json",                 False),
    (DATA_DIR / "raw/precipitation/asos/_usgs_to_asos_map.csv", "data/raw/precipitation/asos/_usgs_to_asos_map.csv", False),
    (DATA_DIR / "raw/gauge_horizon_reliability.csv",           "data/raw/gauge_horizon_reliability.csv",           False),
    # Required: without it the model is served long-term station statistics
    # it was never trained on (scripts/50 explains what that did).
    (DATA_DIR / "raw/station_static_features.csv",             "data/raw/station_static_features.csv",             True),
    # Required for the same reason: which upstream gauge fills each slot as
    # training filled it (scripts/51).
    (DATA_DIR / "raw/upstream_training_layout.csv",            "data/raw/upstream_training_layout.csv",            True),
    # Required: the per-gauge datum offsets that let the 44 elevation-datum
    # gauges be forecast at all (scripts/65); station_static_features.csv
    # holds their constants in their own datum and assumes this file.
    (DATA_DIR / "raw/datum_offsets.csv",                       "data/raw/datum_offsets.csv",                       True),
    # Which series in USGS's new Water Data API is the sensor legacy served
    # (scripts/75). Required: when the legacy endpoint fails — and it is
    # retired in Q1 2027 — the API reads the new one, and at ~20 gauges the
    # series USGS flags Primary is a different sensor (14 ft off at one).
    (DATA_DIR / "raw/usgs_series_map.csv",                     "data/raw/usgs_series_map.csv",                     True),
    (DATA_DIR / "backtest_results.json",                       "data/backtest_results.json",                       False),
    (DATA_DIR / "holdout_validation.json",                     "data/holdout_validation.json",                     False),
    (DATA_DIR / "combined_stream_live.json",                   "data/combined_stream_live.json",                   False),
    (DATA_DIR / "usgs_latency.json",                           "data/usgs_latency.json",                           False),
    (DATA_DIR / "live_path_operation.json",                    "data/live_path_operation.json",                    False),
    (DATA_DIR / "raw/nws_forecast_points.csv",                 "data/raw/nws_forecast_points.csv",                 False),
    (DATA_DIR / "raw/nws_lid_usgs_map.csv",                    "data/raw/nws_lid_usgs_map.csv",                    False),
    (DATA_DIR / "raw/nws_stage_ack.json",                      "data/raw/nws_stage_ack.json",                      False),
]

OPTIONAL_NOTE = {
    "data/raw/nhd/upstream_pairs.json":
        "upstream-gauge features fall back to null without it",
    "data/raw/precipitation/asos/_usgs_to_asos_map.csv":
        "live precipitation features fall back to null without it",
    "data/raw/gauge_horizon_reliability.csv":
        "every gauge reports horizon UNKNOWN without it, and a 6-hour forecast "
        "at a flash-prone creek is served at full confidence (scripts/32, docs 5d)",
    "data/backtest_results.json":
        "not read by the API; kept for reference",
    "data/holdout_validation.json":
        "/health carries no severity F1 without it (scripts/45 --publish)",
    "data/raw/nws_stage_ack.json":
        "every NWS stage revision already reviewed is re-flagged weekly by the audit",
    "data/raw/nws_lid_usgs_map.csv":
        "the weekly NWS stage audit (scripts/71) has no fallback when NWS's gauge list is down",
    "data/raw/nws_forecast_points.csv":
        "/live carries no NWS river forecast beside FlowWatch's (scripts/81)",
    "data/live_path_operation.json":
        "/health and the badge fall back to scripts/73's estimated live figures (scripts/78 publish)",
    "data/usgs_latency.json":
        "/health and the badge carry no live-operation (data-delay) figures without it (scripts/73)",
    "data/combined_stream_live.json":
        "the dashboard badge shows the model family alone, without the "
        "measured alert record (scripts/47 --combined)",
}


def human(n: int) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"


def check(dest: Path) -> int:
    """Verify a bundle is complete and parseable. Returns an exit code."""
    print(f"Checking {dest}...")
    missing, total = [], 0
    for _, rel, required in FILES:
        p = dest / rel
        if p.exists():
            total += p.stat().st_size
            print(f"  ✓ {rel}  ({human(p.stat().st_size)})")
        elif required:
            missing.append(rel)
            print(f"  ✗ {rel}  MISSING — required")
        else:
            print(f"  ·  {rel}  absent — {OPTIONAL_NOTE.get(rel, 'optional')}")

    stages = dest / "data/raw/flood_stages.csv"
    if stages.exists():
        n = sum(1 for _ in stages.open()) - 1
        print(f"  ✓ flood stages parse: {n} stations")
    backtest = dest / "data/backtest_results.json"
    if backtest.exists():
        try:
            srcs = json.loads(backtest.read_text()).get("by_threshold_source", {})
            print(f"  ✓ backtest parse: {', '.join(sorted(srcs)) or 'no sources'}")
        except json.JSONDecodeError as e:
            print(f"  ✗ backtest is not valid JSON ({e})")
            missing.append("data/backtest_results.json")

    print(f"\n  total {human(total)}")
    if missing:
        print(f"\n✗ incomplete: {len(missing)} required file(s) missing")
        return 1
    print("\n✓ bundle is complete")
    return 0


def export(dest: Path) -> int:
    if not DATA_DIR.exists() or not MODELS_DIR.exists():
        print("✗ data/ or models/ is not readable — is the NO NAME drive mounted?")
        return 1

    print(f"Exporting runtime bundle to {dest}...\n")
    total = 0
    for src, rel, required in FILES:
        out = dest / rel
        if not src.exists():
            if required:
                print(f"  ✗ {src} missing — required, aborting")
                return 1
            print(f"  ·  skipped {rel} — {OPTIONAL_NOTE.get(rel, 'optional')}")
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out)
        total += out.stat().st_size
        print(f"  ✓ {rel}  ({human(out.stat().st_size)})")

    # The API writes its statewide snapshot here; without it the first
    # refresh cycle logs a failed write on every run.
    (dest / "data/cache").mkdir(parents=True, exist_ok=True)

    print(f"\n✓ {human(total)} exported. Run the API against it with:\n")
    print(f'  FLOODWATCH_DATA_DIR="{(dest / "data").resolve()}" \\')
    print(f'  FLOODWATCH_MODELS_DIR="{(dest / "models").resolve()}" \\')
    print(f'  python3 scripts/14_forecast_api.py\n')
    print("Live forecasts still need network access (USGS NWIS, and IEM for")
    print("precipitation) — the bundle replaces the drive, not the internet.")
    print("Re-export after any retrain: a stale bundle serves the old model")
    print("with no warning.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("dest", nargs="?", default="runtime_bundle")
    ap.add_argument("--check", action="store_true",
                    help="verify an existing bundle instead of writing one")
    args = ap.parse_args()
    # expanduser: scripts/43 runs this as a subprocess with no shell, so a
    # "~/flowwatch-runtime" argument arrives unexpanded — and the first v7
    # export duly created a directory literally named "~" inside the repo
    # and put 169 MB in it, while the real ~/flowwatch-runtime stayed empty.
    dest = Path(args.dest).expanduser()
    return check(dest) if args.check else export(dest)


if __name__ == "__main__":
    sys.exit(main())
