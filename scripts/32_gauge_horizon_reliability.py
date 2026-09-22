#!/usr/bin/env python3
"""
Per-gauge forecast horizon reliability — how far ahead THIS gauge can be seen.

§5d established that detection collapses with horizon at gauges whose rivers
rise fast, and that this is physics rather than a model defect: if a creek goes
from quiet to HIGH in two hours, nothing in a 48-hour gauge-height lookback can
see it six hours out. Statewide, gauges with a median rise under 6h fall from
0.988 detection at T+1h to 0.520 at T+6h; slower gauges fall 1.000 to 0.947.

The dashboard does not know this. It renders a severity badge and a confidence
percentage at T+6h for White Rk Ck at Greenville Ave exactly as it does for a
slow Brazos gauge, and at White Rock 100% of historical HIGH onsets arrived
within six hours of the creek being below action stage. Presenting that as a
confident six-hour forecast to an emergency manager is the most misleading
thing this system currently does.

So this derives, per gauge, the fraction of its historical floods that gave at
least h hours of gauge-visible warning:

  lead_frac_{h}  of this gauge's past HIGH onsets, the share that were still
                 below action stage h hours earlier -- i.e. the share a
                 T+{h}h forecast had any chance of anticipating
  max_reliable_horizon   the largest h where lead_frac_{h} >= 0.5

**Computed on pre-cutoff data only** (the model's training period), for two
reasons: a gauge characteristic fitted on the test period would make every
downstream evaluation circular, and this project's cardinal sin is temporal
leakage. That also makes the validation below a genuine out-of-sample test --
does a profile built from 2007-2023 predict which gauges lost detection in
2023-2026?

Usage:
  python3 scripts/32_gauge_horizon_reliability.py [--validate]
Output:
  data/raw/gauge_horizon_reliability.csv   (ships in the runtime bundle)
"""

import argparse
import json
import sys
import warnings
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")
rt = import_module("31_rise_time_feasibility")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
CACHE_FILE  = Path("data/episode_intervals.json")
OUT_FILE    = Path("data/raw/gauge_horizon_reliability.csv")

HORIZONS = (1, 2, 3, 4, 5, 6)
MIN_ONSETS = 3          # below this the profile is noise, so say "unknown"
RELIABLE_AT = 0.5       # half the gauge's floods must give h hours of notice


def profile(heights: np.ndarray, times: np.ndarray,
            action: float, high: float) -> dict | None:
    """lead_frac per horizon from this gauge's own pre-cutoff HIGH onsets."""
    rises = rt.rise_times(heights, times, action, high)
    if not rises:
        return None
    r = np.asarray(rises)
    out = {"n_onsets": len(r), "median_rise_h": float(np.median(r))}
    for h in HORIZONS:
        out[f"lead_frac_{h}h"] = float(np.mean(r >= h))
    return out


def max_reliable_horizon(row: dict) -> int | None:
    """Largest horizon at least half this gauge's floods gave notice for."""
    if row["n_onsets"] < MIN_ONSETS:
        return None
    best = 0
    for h in HORIZONS:
        if row[f"lead_frac_{h}h"] >= RELIABLE_AT:
            best = h
    return best


def borrow_from_neighbours(rows: list, sdf: pd.DataFrame,
                           max_km: float = 120.0, k: int = 5) -> int:
    """
    Fill in gauges that have flooded too rarely to profile, using nearby ones
    that have.

    §5e found the sharp edge of the own-record approach: the Blanco River at
    Wimberley has 2 HIGH onsets before the cutoff, below MIN_ONSETS, so it
    reports UNKNOWN and nothing is capped — and it is the fastest-rising, most
    lethal gauge in this project. Rarity correlates with catastrophe, which is
    exactly the wrong way round for a feature that goes quiet on rare gauges.

    How fast a river rises is largely a basin property (drainage area, slope,
    soil, urbanisation), and neighbouring gauges share most of it, so the
    median of the nearest well-sampled gauges is a defensible prior. It is
    marked `neighbours` in the output and validated separately from `own` —
    a borrowed profile that did not predict anything would be worse than
    admitting ignorance.
    """
    known = [r for r in rows if r["n_onsets"] >= MIN_ONSETS]
    if not known:
        return 0
    coords = {}
    for _, m in sdf.iterrows():
        coords[str(m["station_id"]).strip()] = (m["latitude"], m["longitude"])

    def latlon(sid):
        s = str(sid).strip()
        return coords.get(s) or coords.get(s.lstrip("0") or s)

    filled = 0
    for r in rows:
        if r["n_onsets"] >= MIN_ONSETS:
            r["profile_source"] = "own"
            continue
        r["profile_source"] = "unknown"
        here = latlon(r["station_id"])
        if here is None or any(pd.isna(v) for v in here):
            continue
        near = []
        for o in known:
            there = latlon(o["station_id"])
            if there is None or any(pd.isna(v) for v in there):
                continue
            # equirectangular is plenty at these distances
            dlat = (there[0] - here[0]) * 111.0
            dlon = (there[1] - here[1]) * 111.0 * np.cos(np.radians(here[0]))
            d = float(np.hypot(dlat, dlon))
            if d <= max_km:
                near.append((d, o))
        if len(near) < 3:
            continue
        near.sort(key=lambda x: x[0])
        picked = [o for _, o in near[:k]]
        for h in HORIZONS:
            r[f"lead_frac_{h}h"] = float(np.median([o[f"lead_frac_{h}h"] for o in picked]))
        r["median_rise_h"] = float(np.median([o["median_rise_h"] for o in picked]))
        r["neighbours_used"] = len(picked)
        r["profile_source"] = "neighbours"
        # max_reliable_horizon uses the borrowed curve; n_onsets stays as-is so
        # the record still shows this gauge's own (thin) evidence.
        best = 0
        for h in HORIZONS:
            if r[f"lead_frac_{h}h"] >= RELIABLE_AT:
                best = h
        r["max_reliable_horizon"] = best
        filled += 1
    return filled


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--validate", action="store_true",
                    help="test the pre-cutoff profile against post-cutoff detection")
    ap.add_argument("--no-neighbours", action="store_true",
                    help="skip the spatial fallback for under-sampled gauges")
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()

    print("=" * 70)
    print("PER-GAUGE HORIZON RELIABILITY")
    print("=" * 70)

    cutoff = ep.train_test_cutoff()
    print(f"  profiling on data BEFORE {cutoff} only\n")

    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str, "county_code": str})
    sdf["station_id"] = sdf.station_id.str.strip()

    rows = []
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    for i, f in enumerate(files):
        sid = f.stem.lstrip("0") or f.stem
        m = sdf[sdf.station_id.isin({sid, f.stem})]
        if not len(m):
            continue
        m = m.iloc[0]
        if pd.isna(m["action_stage"]) or pd.isna(m["moderate_stage"]):
            continue
        try:
            df = pd.read_parquet(f, columns=["datetime", "current_height"])
        except Exception as e:
            print(f"  ⚠  {f.name}: {e}")
            continue
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df.datetime <= cutoff].sort_values("datetime")   # TRAIN ONLY
        df = df.dropna(subset=["current_height"])
        if len(df) < 48:
            continue

        p = profile(df.current_height.to_numpy(), df.datetime.to_numpy(),
                    float(m["action_stage"]), float(m["moderate_stage"]))
        rec = {"station_id": f.stem, "source": m["source"],
               "official": m["source"] in ("nws", "nws_spatial")}
        if p is None:
            rec.update({"n_onsets": 0, "median_rise_h": None,
                        **{f"lead_frac_{h}h": None for h in HORIZONS},
                        "max_reliable_horizon": None})
        else:
            rec.update(p)
            rec["max_reliable_horizon"] = max_reliable_horizon(p)
        rows.append(rec)

        if (i + 1) % 200 == 0:
            print(f"  [{i+1:4d}/{len(files)}]")

    filled = borrow_from_neighbours(rows, sdf) if not args.no_neighbours else 0
    d = pd.DataFrame(rows)
    d.to_csv(args.out, index=False)
    if filled:
        print(f"\n  {filled} under-sampled gauge(s) profiled from neighbours")

    print("\n" + "=" * 70)
    print("COVERAGE")
    print("=" * 70)
    known = d[d.n_onsets >= MIN_ONSETS]
    print(f"  gauges profiled            {len(d):4d}")
    print(f"  with >= {MIN_ONSETS} pre-cutoff onsets {len(known):4d}  "
          f"({len(known)/max(len(d),1):.0%})  -- the rest report 'unknown'")
    print(f"  of those, official         {int(known.official.sum()):4d}")

    if len(known):
        print(f"\n  {'max reliable horizon':>22s} {'gauges':>7s}")
        vc = known.max_reliable_horizon.value_counts().sort_index()
        for h, n in vc.items():
            lab = "under 1h (flashy)" if h == 0 else f"T+{int(h)}h"
            print(f"  {lab:>22s} {n:7d}")
        capped = int((known.max_reliable_horizon < 6).sum())
        print(f"\n  {capped} of {len(known)} profiled gauges ({capped/len(known):.0%}) "
              f"cannot honestly support a 6-hour forecast.")

    # ── out-of-sample validation ────────────────────────────────
    if args.validate and CACHE_FILE.exists():
        print("\n" + "=" * 70)
        print("VALIDATION — does the pre-cutoff profile predict post-cutoff detection?")
        print("=" * 70)
        cache = json.loads(CACHE_FILE.read_text())
        recs = []
        judged = d[d.max_reliable_horizon.notna()]
        for _, r in judged.iterrows():
            sid = r.station_id.lstrip("0") or r.station_id
            row = {"station_id": r.station_id, "mrh": r.max_reliable_horizon,
                   "official": r.official,
                   "src": getattr(r, "profile_source", "own")}
            for h in (1, 6):
                e = cache.get(f"shipped|{h}", {}).get(sid)
                if not e or not e["events"]:
                    continue
                ev = [tuple(x) for x in e["events"]]
                _, caught = ep.match([tuple(x) for x in e["alerts"]], ev)
                row[f"pod_{h}"] = caught / len(ev)
                row[f"n_{h}"] = len(ev)
            if "pod_1" in row and "pod_6" in row:
                recs.append(row)
        v = pd.DataFrame(recs)
        if len(v) >= 8:
            v["drop"] = v.pod_1 - v.pod_6
            print(f"\n  gauges with post-cutoff events at both horizons: {len(v)}\n")
            print(f"  {'pre-cutoff profile':>26s} {'gauges':>7s} {'POD T+1h':>9s} "
                  f"{'POD T+6h':>9s} {'drop':>7s}")
            for lab, m in [("says 6h is fine (mrh=6)", v.mrh >= 6),
                           ("says 6h is NOT (mrh<6)", v.mrh < 6),
                           ("  of those, own record", (v.mrh < 6) & (v.src == "own")),
                           ("  of those, neighbours", (v.mrh < 6) & (v.src == "neighbours"))]:
                s = v[m]
                if not len(s):
                    continue
                print(f"  {lab:>26s} {len(s):7d} {s.pod_1.mean():9.3f} "
                      f"{s.pod_6.mean():9.3f} {s['drop'].mean():7.3f}")
            a = v[v.mrh >= 6]["drop"].mean()
            b = v[v.mrh < 6]["drop"].mean()
            if len(v[v.mrh >= 6]) and len(v[v.mrh < 6]):
                print(f"\n  The gauges the profile flags lose {b - a:+.3f} more "
                      f"detection at T+6h.")
                print("  Positive means the flag is predictive OUT OF SAMPLE — the "
                      "profile\n  never saw a single post-cutoff flood.")
        else:
            print("  too few gauges with post-cutoff events at both horizons")

    print(f"\n✓ Saved {args.out}")


if __name__ == "__main__":
    main()
