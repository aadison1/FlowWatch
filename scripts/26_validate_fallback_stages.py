#!/usr/bin/env python3
"""
How well do estimated (non-NWS) flood thresholds stand in for real ones?

412 of 800 stations have no official NWS flood stages, so script 11 estimates
them. There's no ground truth at those stations — but there is at the 351
direct-matched NWS gauges, so this pretends each of them has no official
stages, estimates them the way script 11 would (calibrated on every OTHER NWS
gauge: leave-one-out), and scores the resulting severity labels hour by hour
against the labels its real stages give.

Two parts, on disjoint time windows:

  1. tuning   fit on readings before TUNE_START, score TUNE_START → cutoff,
              across a sweep of RANGE_SCALE values. This is where script 11's
              RANGE_SCALE comes from, and it never touches the test period.
  2. held-out fit on readings before THRESHOLD_FIT_END with script 11's
              actual RANGE_SCALE, score hours after it — hours neither the
              thresholds nor the tuning ever saw. These are the numbers to
              quote.

Each part is run two ways: `full` fits on the gauge's whole available
record, `short` on only its last SHORT_YEARS, which is closer to what many
fallback stations actually have. The retired 60/75/88/95th-percentile rule
is scored alongside in part 2 for reference.

Usage:
  python3 scripts/26_validate_fallback_stages.py
Output:
  data/fallback_stage_validation.json
"""

import json
import sys
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
stages_mod = import_module("11_compute_flood_stages")

STAGES_FILE = Path("data/raw/flood_stages.csv")
IV_DIR      = Path("data/raw/usgs_iv")
OUT_FILE    = Path("data/fallback_stage_validation.json")
STAGE_COLS  = stages_mod.STAGE_COLS
FIT_END     = stages_mod.THRESHOLD_FIT_END
TUNE_START  = pd.Timestamp("2019-01-01", tz="UTC")
SHORT_YEARS = 5
SCALES      = [0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
LEVELS      = {"LOW+": 1, "HIGH+": 3, "CRITICAL": 4}


def load(sid):
    for p in (IV_DIR / f"{sid}.parquet", IV_DIR / f"{sid.zfill(8)}.parquet"):
        if p.exists():
            df = pd.read_parquet(p, columns=["datetime", "gage_height_ft"]).dropna()
            df = df[df["gage_height_ft"] > 0]
            df["datetime"] = pd.to_datetime(df["datetime"], utc=True)
            return df
    return None


def severity(heights, stages):
    # 0..4 = NONE..CRITICAL, same ">= stage" rule as scripts 11/12/14
    return np.searchsorted(np.maximum.accumulate(stages), heights, side="right")


def range_stages(fit_heights, positions):
    p50, hmax = np.median(fit_heights), fit_heights.max()
    return p50 + positions * (hmax - p50)


def build_gauges(official_df, fit_end, eval_start, eval_end, min_eval_hours):
    """Per NWS gauge: official stages, its calibration position, fit/eval heights."""
    gauges = {}
    for _, r in official_df.iterrows():
        df = load(r["station_id"])
        if df is None:
            continue
        fit = df[df["datetime"] < fit_end]
        ev = df[(df["datetime"] >= eval_start) & (df["datetime"] < eval_end)]
        if len(fit) < stages_mod.MIN_FIT_HOURS or len(ev) < min_eval_hours:
            continue
        official = r[STAGE_COLS].to_numpy(float)
        h = fit["gage_height_ft"].to_numpy()
        p50, hmax = np.median(h), h.max()
        if hmax <= p50:
            continue
        gauges[r["station_id"]] = {
            "official": official,
            "position": (official - p50) / (hmax - p50),
            "fit": {"full": h, "short": h[-SHORT_YEARS * 8766:]},
            "eval": ev["gage_height_ft"].to_numpy(),
        }
    return gauges


def score(gauges, estimate):
    """Pooled hour-level P/R/F1 per level; estimate(i, gauge) -> 4 stages."""
    tp = {k: 0 for k in LEVELS}; fp = dict(tp); fn = dict(tp)
    false_high_per_yr = []
    for i, g in enumerate(gauges.values()):
        yt, yp = severity(g["eval"], g["official"]), severity(g["eval"], estimate(i, g))
        for name, k in LEVELS.items():
            tp[name] += int(((yt >= k) & (yp >= k)).sum())
            fp[name] += int(((yt < k) & (yp >= k)).sum())
            fn[name] += int(((yt >= k) & (yp < k)).sum())
        false_high_per_yr.append(((yt < 3) & (yp >= 3)).sum() / (len(yt) / 8766))
    out = {}
    for name in LEVELS:
        p = tp[name] / max(1, tp[name] + fp[name])
        r_ = tp[name] / max(1, tp[name] + fn[name])
        out[name] = {"precision": round(p, 3), "recall": round(r_, 3),
                     "f1": round(2 * p * r_ / max(1e-9, p + r_), 3),
                     "official_hours": tp[name] + fn[name]}
    fh = np.array(false_high_per_yr)
    out["false_high_hours_per_gauge_year"] = {
        "median": round(float(np.median(fh)), 1),
        "p90": round(float(np.percentile(fh, 90)), 1),
        "max": round(float(fh.max()), 1),
    }
    return out


def loo_calibrated(gauges, window, scale):
    positions = np.vstack([g["position"] for g in gauges.values()])

    def estimate(i, g):
        pos = np.median(np.delete(positions, i, axis=0), axis=0)
        return range_stages(g["fit"][window], scale * pos)
    return estimate


def retired_percentile(window):
    return lambda i, g: np.percentile(g["fit"][window], [60, 75, 88, 95])


def show(key, row):
    fh = row["false_high_hours_per_gauge_year"]
    print(f"  {key:30s} " + "  ".join(
        f"{n} P={row[n]['precision']:.3f} R={row[n]['recall']:.3f} F1={row[n]['f1']:.3f}"
        for n in ("LOW+", "HIGH+", "CRITICAL"))
        + f"  | false HIGH+ h/gauge-yr med {fh['median']} p90 {fh['p90']}")


def main():
    fs = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    official = fs[fs["source"] == "nws"].dropna(subset=STAGE_COLS)
    official = official[(np.diff(official[STAGE_COLS].to_numpy(float), axis=1) >= 0).all(axis=1)]

    print(f"[1/2] Tuning: fit < {TUNE_START.date()}, score {TUNE_START.date()} → {FIT_END.date()}")
    tune = build_gauges(official, TUNE_START, TUNE_START, FIT_END, 24 * 90)
    print(f"  {len(tune)} gauges")
    tuning = {}
    for window in ("full", "short"):
        for s in SCALES:
            key = f"scale={s:.1f}/{window}"
            tuning[key] = score(tune, loo_calibrated(tune, window, s))
            show(key, tuning[key])

    scale = stages_mod.RANGE_SCALE
    print(f"\n[2/2] Held out: fit < {FIT_END.date()}, score after it "
          f"(RANGE_SCALE={scale})")
    held = build_gauges(official, FIT_END, FIT_END, pd.Timestamp.max.tz_localize("UTC"), 24 * 30)
    print(f"  {len(held)} gauges")
    held_out = {}
    for window in ("full", "short"):
        for key, est in ((f"calibrated/{window}", loo_calibrated(held, window, scale)),
                         (f"retired_percentile/{window}", retired_percentile(window))):
            held_out[key] = score(held, est)
            show(key, held_out[key])

    positions = np.vstack([g["position"] for g in held.values()])
    OUT_FILE.write_text(json.dumps({
        "range_scale": scale,
        "fit_end": str(FIT_END),
        "tune_start": str(TUNE_START),
        "short_years": SHORT_YEARS,
        "n_gauges_tuning": len(tune),
        "n_gauges_held_out": len(held),
        "positions_median": dict(zip(STAGE_COLS, np.median(positions, axis=0).round(4).tolist())),
        "tuning": tuning,
        "held_out": held_out,
    }, indent=2))
    print(f"\nSaved {OUT_FILE}")


if __name__ == "__main__":
    main()
