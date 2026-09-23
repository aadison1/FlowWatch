#!/usr/bin/env python3
"""
Can estimated flood stages be made better than they are?

434 of 800 gauges have no NWS-designated flood stage, and `scripts/11`
estimates one. Those estimates reach HIGH+ F1 ≈ 0.39 against real stages —
much the weakest part of this system, and it covers over half the network
(`docs/model_scorecard.md`).

The current rule places each stage at a fixed position within the gauge's own
record:

    stage = median + RANGE_SCALE * position * (max - median)

with `position` the median across 307 NWS gauges. Two things about that are
worth questioning rather than assuming:

  1. **`max` is a single reading.** One freak spike — a sensor glitch, a
     hurricane, a debris jam — sets the scale for every threshold at that
     gauge, forever. A high percentile is the same quantity with the tail
     trimmed.
  2. **One global position vector for all of Texas.** A flashy Hill Country
     creek and a wide coastal river have different relationships between their
     record statistics and their flood stages. Borrowing from spatial
     neighbours worked for horizon reliability (§5d); it may work here.

This runs those variants through `scripts/26`'s leave-one-out harness — each
NWS gauge is estimated as if it had no official stages, using only the *other*
gauges, then scored hour by hour against the labels its real stages give.

Every variant gets its own scale swept on a tuning window that ends before the
held-out window starts, so no variant is scored at a scale chosen on the same
hours. Reporting the best of a sweep measured on its own tuning data is how a
bake-off talks itself into a result.

Usage:
  python3 scripts/40_stage_estimator_bakeoff.py
Output:
  data/stage_estimator_bakeoff.json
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
val = import_module("26_validate_fallback_stages")
stages_mod = import_module("11_compute_flood_stages")

STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE    = Path("data/stage_estimator_bakeoff.json")
STAGE_COLS  = stages_mod.STAGE_COLS
FIT_END     = stages_mod.THRESHOLD_FIT_END
TUNE_START  = pd.Timestamp("2019-01-01", tz="UTC")
SCALES      = [0.7, 0.8, 0.9, 1.0, 1.1, 1.2]
NEIGHBOURS  = 12
MAX_KM      = 300.0


def anchors(h: np.ndarray, kind: str) -> tuple:
    """(low, high) reference points the positions are measured between."""
    p50 = float(np.median(h))
    if kind == "max":
        return p50, float(h.max())
    if kind == "p999":
        return p50, float(np.percentile(h, 99.9))
    if kind == "p995":
        return p50, float(np.percentile(h, 99.5))
    if kind == "p99":
        return p50, float(np.percentile(h, 99))
    raise ValueError(kind)


def positions_for(gauges: dict, kind: str) -> np.ndarray:
    """Each NWS gauge's real stages expressed in its own record's units."""
    out = []
    for g in gauges.values():
        lo, hi = anchors(g["fit"]["full"], kind)
        out.append((g["official"] - lo) / max(hi - lo, 1e-6))
    return np.vstack(out)


def make_estimator(gauges, kind, scale, regional, coords, ids,
                   k=NEIGHBOURS, max_km=MAX_KM, cap_moderate=False):
    pos = positions_for(gauges, kind)
    if regional:
        xy = np.array([coords.get(s, (np.nan, np.nan)) for s in ids], dtype=float)

    def estimate(i, g):
        if regional:
            here = xy[i]
            if np.isfinite(here).all():
                d = np.hypot((xy[:, 0] - here[0]) * 111.0,
                             (xy[:, 1] - here[1]) * 111.0 * np.cos(np.radians(here[0])))
                d[i] = np.inf                      # leave-one-out
                near = np.argsort(d)[:k]
                near = near[np.isfinite(d[near]) & (d[near] <= max_km)]
                p = np.median(pos[near], axis=0) if len(near) >= 5 else \
                    np.median(np.delete(pos, i, axis=0), axis=0)
            else:
                p = np.median(np.delete(pos, i, axis=0), axis=0)
        else:
            p = np.median(np.delete(pos, i, axis=0), axis=0)
        lo, hi = anchors(g["fit"]["full"], kind)
        vals = lo + scale * p * (hi - lo)
        if cap_moderate:
            # Regional positions are wider than the global ones, and on quiet
            # records that pushed MODERATE above the highest reading ever seen
            # — 26 gauges that could no longer produce a single HIGH+ training
            # example. Ceiling moderate at the record max and carry the ladder
            # down with it, keeping spacing.
            hmax = float(g["fit"]["full"].max())
            if vals[2] > hmax:
                vals = vals - (vals[2] - hmax)
        return vals
    return estimate


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--test-cap", action="store_true",
                    help="compare regional against regional-with-moderate-capped")
    ap.add_argument("--sweep-neighbours", action="store_true",
                    help="vary k and radius instead of the anchor, to check the "
                         "regional gain is not a lucky setting")
    args = ap.parse_args()

    print("=" * 74)
    print("FLOOD-STAGE ESTIMATOR BAKE-OFF  (leave-one-out against real NWS stages)")
    print("=" * 74)

    df = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    df["station_id"] = df.station_id.str.strip()
    official_df = df[df.source.isin(["nws"])].dropna(subset=STAGE_COLS)
    coords = {r.station_id: (r.latitude, r.longitude)
              for r in df.itertuples() if pd.notna(r.latitude)}
    print(f"  {len(official_df)} NWS gauges available as ground truth\n")

    print("  building tuning window (pre-2019 fit, 2019 -> cutoff eval)...")
    tune = val.build_gauges(official_df, TUNE_START, TUNE_START, FIT_END, 2000)
    print(f"    {len(tune)} gauges usable")
    print("  building held-out window (pre-cutoff fit, post-cutoff eval)...")
    held = val.build_gauges(official_df, FIT_END, FIT_END,
                            pd.Timestamp("2030-01-01", tz="UTC"), 2000)
    print(f"    {len(held)} gauges usable\n")
    if len(tune) < 30 or len(held) < 30:
        print("  too few gauges to run a bake-off")
        return 1

    tune_ids, held_ids = list(tune.keys()), list(held.keys())

    variants = [
        ("current (max anchor, global)",      "max",  False),
        ("p99.9 anchor, global",              "p999", False),
        ("p99.5 anchor, global",              "p995", False),
        ("p99 anchor, global",                "p99",  False),
        ("max anchor, regional",              "max",  True),
        ("p99.5 anchor, regional",            "p995", True),
        ("p99 anchor, regional",              "p99",  True),
    ]
    if args.sweep_neighbours:
        # A single (k, radius) that happens to win is not a finding. If the
        # regional idea is real it should hold across a range of them.
        variants = [("current (max anchor, global)", "max", False)] + [
            (f"regional k={k} r={r}km", "max", True)
            for k, r in [(6, 200), (8, 250), (12, 300), (16, 400), (24, 500)]
        ]
    if args.test_cap:
        variants = [
            ("current (max anchor, global)", "max", False),
            ("regional k=16 r=400km", "max", True),
            ("regional k=16 r=400km CAPPED", "max", True),
        ]

    results = {}
    print(f"  {'variant':32s} {'scale':>6s} {'tune HIGH+ f1':>14s}")
    def kr(label):
        if "k=" not in label:
            return NEIGHBOURS, MAX_KM
        k = int(label.split("k=")[1].split()[0])
        r = float(label.split("r=")[1].split("km")[0])
        return k, r

    for label, kind, regional in variants:
        k, r = kr(label)
        best, best_f1 = None, -1.0
        for s in SCALES:
            est = make_estimator(tune, kind, s, regional, coords, tune_ids, k, r,
                                 cap_moderate="CAPPED" in label)
            sc = val.score(tune, est)
            f1 = sc["HIGH+"]["f1"] if "HIGH+" in sc else sc[list(sc)[0]]["f1"]
            if f1 > best_f1:
                best, best_f1 = s, f1
        print(f"  {label:32s} {best:6.1f} {best_f1:14.3f}")
        results[label] = {"kind": kind, "regional": regional,
                          "tuned_scale": best, "tune_high_f1": round(best_f1, 4)}

    print("\n" + "=" * 74)
    print("HELD OUT — fit before cutoff, scored on hours after it")
    print("=" * 74)
    print(f"  {'variant':32s} {'scale':>5s} {'HIGH+ f1':>9s} {'prec':>6s} {'rec':>6s}"
          f" {'false HIGH+ h/gauge-yr':>22s}")
    for label, kind, regional in variants:
        s = results[label]["tuned_scale"]
        k, r = kr(label)
        est = make_estimator(held, kind, s, regional, coords, held_ids, k, r,
                             cap_moderate="CAPPED" in label)
        sc = val.score(held, est)
        key = "HIGH+" if "HIGH+" in sc else list(sc)[0]
        row = sc[key]
        fh = sc["false_high_hours_per_gauge_year"]["median"]
        results[label]["held_out"] = {k: sc[k] for k in sc}
        print(f"  {label:32s} {s:5.1f} {row['f1']:9.3f} {row['precision']:6.3f} "
              f"{row['recall']:6.3f} {fh:22.1f}")

    base = results["current (max anchor, global)"]["held_out"]
    bkey = "HIGH+" if "HIGH+" in base else list(base)[0]
    base_f1 = base[bkey]["f1"]
    best_label = max(
        (l for l, _, _ in variants),
        key=lambda l: results[l]["held_out"][bkey]["f1"])
    best_f1 = results[best_label]["held_out"][bkey]["f1"]

    print("\n" + "=" * 74)
    print(f"  current:  {base_f1:.3f}")
    print(f"  best:     {best_f1:.3f}  ({best_label})")
    print(f"  delta:    {best_f1 - base_f1:+.3f}")
    if best_f1 - base_f1 < 0.01:
        print("\n  Not a meaningful improvement. The current rule is near the")
        print("  ceiling of what a gauge's own level record can support.")
    Path(OUT_FILE).write_text(json.dumps(
        {"n_tune": len(tune), "n_held": len(held), "results": results}, indent=2))
    print(f"\n✓ Saved {OUT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
