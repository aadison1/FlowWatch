#!/usr/bin/env python3
"""
When would the upstream-wave watch have paged Kerr County, 4 July 2025?

scripts/34 replays the forecast-driven pages (data/alert_replay_kerr2025_v8.json:
Hunt, Kerrville and Comfort all paged at onset). It does not implement the
upstream-wave watch (§5q, live since 2026-10-10): page a gauge when an
official gauge upstream of it is at or above ITS moderate stage and rising
>= 6 ft in 3 h. This applies that rule — scripts/47's own upstream_flood(),
on the same dataset rows the stream metrics use — to the three Kerr County
gauges and reports the first hour it would have fired against the observed
onset (river at moderate stage), next to the forecast-driven page and NWS.

Usage:
  python3 scripts/68_kerr_upstream_wave.py
Output:
  data/kerr2025_upstream_wave.json
"""

import json
import sys
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")
gs = import_module("47_gated_alert_stream")
exc = import_module("63_exceedance_model")

DATASET_DIR = Path("data/processed/forecast_dataset")
REPLAY = Path("data/alert_replay_kerr2025_v8.json")
OUT = Path("data/kerr2025_upstream_wave.json")
WINDOW = (pd.Timestamp("2025-07-03"), pd.Timestamp("2025-07-07"))
MIN_RISE_FT = 6.0


def main() -> int:
    stages = exc.load_official_stages()
    layout = exc.load_layout()
    replay = {r["station_id"].lstrip("0"): r for r in json.loads(REPLAY.read_text())}
    out = []
    for sid, r in replay.items():
        df = pd.read_parquet(DATASET_DIR / f"{sid.zfill(8)}.parquet")
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[(df["datetime"] >= WINDOW[0]) & (df["datetime"] < WINDOW[1])].sort_values("datetime")
        fire = gs.upstream_flood(df, sid, layout, stages, MIN_RISE_FT)
        onset = pd.Timestamp(r["observed_onset_utc"]).tz_localize(None)
        first = df["datetime"][fire].min() if fire.any() else None
        upstream = [layout.get((sid, k)) for k in (1, 2, 3) if layout.get((sid, k)) in stages]
        nws = r.get("nws") or {}
        row = {"event": r["event"], "station_id": sid, "observed_onset_utc": str(onset),
               "upstream_official_gauges": upstream,
               "upstream_wave_first_fire_utc": None if first is None else str(first),
               "upstream_wave_lead_h": None if first is None else float((onset - first).total_seconds() / 3600),
               "forecast_page_lead_h": r["lead_hours_vs_onset"],
               "nws_flash_flood_warning_lead_h": (nws.get("FF") or {}).get("hours_before_onset"),
               "nws_river_flood_warning_lead_h": (nws.get("FL") or {}).get("hours_before_onset")}
        out.append(row)
        print(f"{r['event'][28:]:34s} onset {onset}  wave first {row['upstream_wave_first_fire_utc']}  "
              f"lead {row['upstream_wave_lead_h']}  (forecast {row['forecast_page_lead_h']} h, "
              f"NWS FF.W {row['nws_flash_flood_warning_lead_h']} h, FL.W {row['nws_river_flood_warning_lead_h']} h)  "
              f"upstream {upstream}")
    OUT.write_text(json.dumps(out, indent=2))
    print(f"✓ {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
