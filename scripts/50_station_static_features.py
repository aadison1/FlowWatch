#!/usr/bin/env python3
"""
The per-gauge constants the model was trained on, for the API to serve with.

Found 2026-10-05 by asking why a quiet gauge (Piney Ck nr Corrigan, 160.9 ft)
was forecast to rise 20 ft in an hour live, when the same model on the same
gauge's training rows forecast 161.6 against an actual 161.7. Live, the API
had never had the gauge's long-term statistics: scripts/12 computes hist_p10
… hist_p90, hist_mean and hist_std from the gauge's whole record, but the API
fell back to the last 48 hours — hist_std 0.015 ft instead of 3.35, so every
quiet gauge looked like one that never moves and any wiggle read as extreme —
and drainage area fell back to 0 (training: 249 sq mi). Every published
metric was measured with the right values; live forecasts were not made with
them.

These features are constant within each station's training rows (checked),
so they are read straight off the dataset rather than recomputed: the API
then serves exactly what training saw, by construction.

Usage:
  python3 scripts/50_station_static_features.py      # needs the drive
Output:
  data/raw/station_static_features.csv  (shipped in the runtime bundle)
"""

from pathlib import Path

import numpy as np
import pandas as pd

DATASET_DIR = Path("data/processed/forecast_dataset")
OUT_FILE    = Path("data/raw/station_static_features.csv")

# Constant per station in training, and not derivable live from the reading
# or from flood_stages.csv. (Stages, coordinates, region flags and the
# upstream travel times are already served from their own sources.)
STATIC = ["hist_p10", "hist_p25", "hist_p50", "hist_p75", "hist_p90",
          "hist_mean", "hist_std", "drainage_area_sq_mi", "log_drain_area",
          "elevation_ft"]


def main() -> int:
    rows, varying = [], {}
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    for f in files:
        d = pd.read_parquet(f, columns=STATIC)
        if d.empty:
            continue
        for c in STATIC:
            n = d[c].nunique(dropna=False)
            if n > 1:
                varying.setdefault(c, []).append(f.stem)
        rows.append({"station_id": f.stem, **{c: d[c].iloc[0] for c in STATIC}})
    out = pd.DataFrame(rows)
    OUT_FILE.write_text(out.to_csv(index=False))
    print(f"✓ {len(out)} stations -> {OUT_FILE}")
    for c, sids in varying.items():
        print(f"  ! {c} varies within {len(sids)} station(s), first value used: {sids[:5]}")
    print(out[STATIC].describe().T[["mean", "min", "max"]].round(2).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
