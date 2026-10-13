#!/usr/bin/env python3
"""
Which upstream gauge sat in each up1/up2/up3 slot during training, and how
often its value was real — so the API can fill the slots the same way.

Found 2026-10-05 chasing a live forecast that moved 27 ft in an hour
(08111070, Navasota Rv): its "up3_height" read 0.8 ft live and 151–193 ft in
every training row — the station's own height. scripts/12 differs from the
API in three ways, and the model learned scripts/12's:

  1. Slots are filled from the upstream pairs whose history file EXISTS, in
     order. A pair with no file is skipped and the rest shift up; the API
     used pair positions as-is, so the wrong gauge could sit in a slot.
  2. When a loaded upstream has no reading in a window — commonly because its
     record does not overlap the station's at all — the slot gets the
     station's own height (rate 0, max = current) with has_data still 1.
     Across 775 slots, 25% of all "upstream" training values are this
     fallback; 57 slots are over 90% fallback.
  3. A slot with no loaded upstream gets the station's own rate and maxima
     and has_data 0.

This writes the layout training actually used plus each slot's fallback
fraction. The API serves a slot the model learned as mostly-fallback with the
same fallback, and uses real upstream readings only where training did.

Usage:
  python3 scripts/51_upstream_layout.py        # needs the drive
Output:
  data/raw/upstream_training_layout.csv  (shipped in the runtime bundle)
"""

import json
from pathlib import Path

import pandas as pd

DATASET_DIR = Path("data/processed/forecast_dataset")
IV_DIR = Path("data/raw/usgs_iv")
UPSTREAM_FILE = Path("data/raw/nhd/upstream_pairs.json")
OUT_FILE = Path("data/raw/upstream_training_layout.csv")
DATUM_DIR = Path("data/processed/forecast_dataset_datum")
DATUM_FILE = Path("data/raw/datum_offsets.csv")
MAX_UPSTREAM = 3


def series_exists(up_id: str) -> bool:
    """scripts/12's load_iv_series path logic, exactly — including its
    zfill(8)-only padding, which is what training actually did."""
    return (IV_DIR / f"{up_id}.parquet").exists() or (IV_DIR / f"{up_id.zfill(8)}.parquet").exists()


def main() -> int:
    pairs_all = json.loads(UPSTREAM_FILE.read_text())
    rows = []
    files = {f.stem.lstrip("0"): f for f in sorted(DATASET_DIR.glob("*.parquet")) if not f.name.startswith(".")}
    # Elevation-datum gauges served re-referenced (scripts/65): their slots
    # are read off the rows they are served like, replacing any main-dataset file
    if DATUM_FILE.exists():
        offs = pd.read_csv(DATUM_FILE, dtype={"station_id": str})
        for r in offs[offs["serve_shifted"].astype(bool)].itertuples():
            sid_ = r.station_id.zfill(8) if len(r.station_id) <= 8 else r.station_id.zfill(10)
            files[r.station_id] = DATUM_DIR / f"{sid_}.parquet"
    for f in sorted(files.values()):
        sid = f.stem
        stripped = sid.lstrip("0") or sid
        pairs = pairs_all.get(stripped, pairs_all.get(sid, []))[:MAX_UPSTREAM]
        used = [p for p in pairs if series_exists(str(p.get("upstream_id", "")))]
        cols = ["current_height"] + [f"up{k}_{x}" for k in (1, 2, 3)
                                     for x in ("has_data", "height", "travel_h")]
        d = pd.read_parquet(f, columns=cols)
        for k, p in enumerate(used, start=1):
            has = d[f"up{k}_has_data"] == 1
            frac = float((d.loc[has, f"up{k}_height"] == d.loc[has, "current_height"]).mean()) if has.any() else 1.0
            trained_travel = float(d[f"up{k}_travel_h"].iloc[0])
            rows.append({"station_id": sid, "slot": k,
                         "upstream_id": str(p["upstream_id"]),
                         "travel_h": trained_travel,
                         "frac_fallback": round(frac, 4),
                         "layout_check": float(p.get("travel_time_h", 6)) == trained_travel})
    out = pd.DataFrame(rows)
    OUT_FILE.write_text(out.to_csv(index=False))
    bad = (~out["layout_check"]).sum()
    print(f"✓ {len(out)} trained upstream slots at {out.station_id.nunique()} stations -> {OUT_FILE}")
    print(f"  slots >50% fallback (served as fallback): {(out.frac_fallback > 0.5).sum()}")
    print(f"  layout check (travel time matches training's): {len(out) - bad}/{len(out)}")
    shifted = 0
    for sid, g in out.groupby("station_id"):
        pairs = pairs_all.get(sid.lstrip("0") or sid, [])[:MAX_UPSTREAM]
        if [str(p["upstream_id"]) for p in pairs[:len(g)]] != list(g.sort_values("slot").upstream_id):
            shifted += 1
    print(f"  stations whose slots shifted vs pair order (API was misaligned): {shifted}")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
