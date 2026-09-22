#!/usr/bin/env python3
"""
A rainfall watch layer, for the floods the gauge cannot see coming.

§5e is the reason this exists. Replayed through the real alerting pipeline,
the Memorial Day 2015 Blanco River flood produced **one alert, at the hour the
river reached HIGH — zero hours of warning**. That river rises from baseline to
major flooding in about ninety minutes, and no amount of model improvement
fixes it: six hours before the flood, the gauge was quiet, so there was nothing
in its level history to see. §5d's conclusion was blunt — the only route to real
lead time on flashy gauges is *forecast rainfall*, which is a data-source
problem rather than a modelling one.

The obvious move, adding QPF as a model feature, is blocked: the model would
have to be retrained against a historical QPF archive, and api.weather.gov
serves only current forecasts. HRRR's archive exists on S3 but covers 2014+
and means GRIB2 decoding for 800 points across a decade.

So this is deliberately NOT a model feature. It is an independent, physically
motivated layer: **how much rain has historically been enough to flood this
gauge, and is that much rain forecast?** It can fire hours before the river
moves, because rain precedes runoff, which is the entire point.

Per gauge, on PRE-CUTOFF data only, it fits a single threshold on antecedent
rainfall that best separates "reaches HIGH within the next K hours" from "does
not", by Youden's J. Then it measures that threshold on post-cutoff data:
detection, false alarms, and — the number that matters — **how many hours of
warning it would have bought**.

**VERDICT (2026-09-22): this does not work well enough to ship, and is not
wired into the API.** The signal is real — at official-stage gauges it catches
79% of flood onsets with 12 hours of median lead — but 94% of watches are
false and, decisively, the fitted alert budget does not survive the split:
67% of gauges exceeded their 6-per-year budget on the test period, by a median
of 1.88x and up to 8x. Only 3 of 735 gauges clear a usable bar. It also fails
entirely on the Blanco at Wimberley, the gauge it was written for. Kept as the
evidence for why gridded basin rainfall (MRMS QPE, HRRR QPF) is needed rather
than point observations from an airport a median of 17 km away. Full write-up
in §5f of docs/nws_baseline_comparison.md.

**The validation uses OBSERVED rainfall, so it is an upper bound.** It answers
"is the rainfall-to-flood relationship strong enough to alert on at all",
assuming a perfect forecast. Real QPF is not perfect, so operational skill will
be lower. Reported that way, never as expected live performance.

Usage:
  python3 scripts/35_rainfall_watch.py [--window-h 12] [--limit N]
Output:
  data/rainfall_watch_thresholds.csv   (analysis only — NOT wired into the
                                       API; see §5f for why)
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

DATASET_DIR = Path("data/processed/forecast_dataset")
AORC_DIR    = Path("data/raw/precipitation/aorc")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE    = Path("data/rainfall_watch_thresholds.csv")

HIGH = 3
STAGE_COLS = ["action_stage", "minor_stage", "moderate_stage", "major_stage"]
MIN_ONSETS = 3          # below this a per-gauge threshold is noise
CANDIDATE_COLS = ["precip_6h", "precip_24h"]


def load_aorc() -> pd.DataFrame:
    """
    Every gauge's hourly rainfall from the AORC reanalysis, indexed by time.

    §5g found the ASOS channel is empty before 2016 and mislabelled as
    observed; AORC covers 1979-present at 1 km and samples the gauge's own
    location. Running the same threshold fit against both is the only way to
    tell whether §5f's negative result was the method or the data.
    """
    files = sorted(f for f in AORC_DIR.glob("*.parquet") if not f.name.startswith("._"))
    if not files:
        raise FileNotFoundError(
            f"no AORC parquets in {AORC_DIR} — run scripts/37 first")
    parts = []
    for f in files:
        d = pd.read_parquet(f)
        d["datetime"] = pd.to_datetime(d["datetime"])
        parts.append(d)
    out = pd.concat(parts, ignore_index=True).sort_values("datetime")
    return out.set_index("datetime")


def aorc_features(aorc: pd.DataFrame, station_id: str,
                  index: pd.Series) -> pd.DataFrame | None:
    """6h and 24h rainfall totals for one station, aligned to its gauge rows."""
    col = next((c for c in (station_id, station_id.lstrip("0"),
                            station_id.zfill(8), station_id.zfill(10))
                if c in aorc.columns), None)
    if col is None:
        return None
    s = aorc[col].astype("float32")
    # tz-naive both sides; AORC is UTC and so is the gauge record
    idx = pd.to_datetime(index)
    if getattr(idx.dt, "tz", None) is not None:
        idx = idx.dt.tz_convert(None)
    out = pd.DataFrame({
        "precip_6h": s.rolling(6, min_periods=1).sum(),
        "precip_24h": s.rolling(24, min_periods=1).sum(),
    })
    return out.reindex(idx.values)


def severity(height, stages):
    st = np.maximum.accumulate(np.asarray(stages, dtype=float))
    return np.searchsorted(st, height, side="right")


def future_high(is_high: np.ndarray, hours: np.ndarray, window_h: int) -> np.ndarray:
    """
    For each row, does the gauge reach HIGH within the next `window_h` hours?

    Walks a right-edge pointer over the hour index rather than assuming a
    contiguous hourly series — gauges drop readings, and treating a gap as
    adjacency would silently shorten the lookahead.
    """
    n = len(hours)
    out = np.zeros(n, dtype=bool)
    j = 0
    # running count of HIGH rows inside the window
    count = 0
    for i in range(n):
        if j < i:
            j = i
            count = 0
        while j < n and hours[j] <= hours[i] + window_h:
            count += int(is_high[j])
            j += 1
        out[i] = count > 0
        # drop row i as the window's left edge moves on
        count -= int(is_high[i])
    return out


def watch_episodes(pred: np.ndarray, hours: np.ndarray) -> list:
    """Runs of 'watch on', merged across short gaps — scripts/28's rule."""
    return ep.episodes(pred, hours)


MAX_DUTY_CYCLE = 0.10      # a watch on more than a tenth of the time is wallpaper


def fit_threshold(x: np.ndarray, y: np.ndarray, hours: np.ndarray,
                  budget_per_year: float,
                  max_duty: float = MAX_DUTY_CYCLE) -> tuple:
    """
    Lowest rainfall cutoff whose watch rate stays inside an alert budget.

    The first version of this maximised Youden's J and produced a watch that
    was on essentially whenever it rained: POD 1.00 at FAR 0.993. Two lessons
    already paid for elsewhere in this project apply here.

    Per-row rates are the wrong unit (§5b): at a ~1-in-500 positive rate even
    a 5% false-positive rate yields ~96% row-level FAR, so the number carries
    no information. And J trades TPR against FPR one-for-one, which on this
    imbalance happily buys a little detection with an enormous amount of
    noise.

    What an operator can actually specify is a budget: how many times a year
    they are willing to be told "watch this gauge". So take the lowest
    threshold — i.e. the most sensitive — whose *episode* rate on the training
    period stays within that budget. Detection is then whatever that buys,
    honestly reported, rather than something optimised into meaninglessness.
    """
    pos = x[y]
    if len(pos) < MIN_ONSETS or not (~y).any():
        return None, None
    years = max((hours[-1] - hours[0] + 1) / 8766.0, 1e-6)
    cands = np.unique(np.quantile(pos, np.linspace(0.02, 0.98, 33)))
    cands = np.array([c for c in cands if c > 0])
    if not len(cands):
        return None, None
    for c in sorted(cands):                      # lowest (most sensitive) first
        pred = x >= c
        rate = len(watch_episodes(pred, hours)) / years
        duty = float(pred.mean())
        # Episode COUNT alone does not constrain an always-on watch: a watch
        # that never switches off for a year is one episode, passes any
        # count budget, and is useless. Cap the duty cycle as well.
        if rate <= budget_per_year and duty <= max_duty:
            return float(c), float(rate)
    # No cutoff this gauge can offer stays inside both limits. Returning the
    # strictest one anyway is how White Rk Ck ended up with a "budget" of 6
    # and a measured 48.9 watches a year — a silent 8x overspend. Say the
    # gauge cannot support a watch instead.
    return None, None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--window-h", type=int, default=12,
                    help="a watch claims HIGH within this many hours")
    ap.add_argument("--budget-per-year", type=float, default=6.0,
                    help="watch episodes per gauge-year the threshold may spend")
    ap.add_argument("--precip-source", choices=["dataset", "aorc"], default="dataset",
                    help="`dataset` uses the ASOS-derived precip features the "
                         "model trains on; `aorc` uses the gridded reanalysis "
                         "from scripts/37 (see §5g)")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()

    print("=" * 70)
    print("RAINFALL WATCH — thresholds fit pre-cutoff, measured post-cutoff")
    print("=" * 70)
    cutoff = ep.train_test_cutoff()
    print(f"  cutoff {cutoff} | window {args.window_h}h\n")

    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str, "county_code": str})
    sdf["station_id"] = sdf.station_id.str.strip()

    aorc = None
    if args.precip_source == "aorc":
        print("  loading AORC gridded rainfall...")
        aorc = load_aorc()
        print(f"  AORC: {len(aorc):,} hours x {aorc.shape[1]} stations, "
              f"{aorc.index.min()} -> {aorc.index.max()}\n")

    rows = []
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))
    if args.limit:
        files = files[:args.limit]

    for i, f in enumerate(files):
        sid = f.stem.lstrip("0") or f.stem
        m = sdf[sdf.station_id.isin({sid, f.stem})]
        if not len(m):
            continue
        m = m.iloc[0]
        stages = [m[c] for c in STAGE_COLS]
        if any(pd.isna(v) for v in stages):
            continue
        cols = (["datetime", "current_height"] if aorc is not None else
                ["datetime", "current_height", "has_precip_data"] + CANDIDATE_COLS)
        try:
            df = pd.read_parquet(f, columns=cols)
        except Exception:
            continue
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df.sort_values("datetime").reset_index(drop=True)
        if aorc is not None:
            feats = aorc_features(aorc, f.stem, df["datetime"])
            if feats is None:
                continue
            for c in CANDIDATE_COLS:
                df[c] = feats[c].to_numpy()
            # Rows outside AORC's coverage reindex to NaN. Filling them with 0
            # would repeat exactly the mistake §5g is about — missing rain
            # encoded as no rain — and AORC stops at 2025 while the gauge
            # record runs into 2026, so this is a real slice of the test
            # period, not a corner case. Drop them instead.
            covered = df[CANDIDATE_COLS].notna().all(axis=1).to_numpy()
            if covered.sum() < 500:
                continue
            df = df[covered].reset_index(drop=True)
        elif df.get("has_precip_data") is not None and not df["has_precip_data"].any():
            continue
        if len(df) < 500:
            continue

        hours = ((df.datetime - df.datetime.iloc[0]).dt.total_seconds() // 3600).to_numpy()
        obs = severity(df.current_height.to_numpy(), stages)
        is_high = obs >= HIGH
        y = future_high(is_high, hours, args.window_h)
        train = (df.datetime <= cutoff).to_numpy()
        test = ~train

        rec = {"station_id": f.stem, "source": m["source"],
               "official": m["source"] in ("nws", "nws_spatial"),
               "county_code": m.get("county_code", ""),
               "window_h": args.window_h}
        # Pick the feature that catches the most training onsets inside the
        # same budget, rather than the one with the best separation score.
        best_col, best, best_pod = None, None, -1.0
        for col in CANDIDATE_COLS:
            x = df[col].fillna(0).to_numpy()
            thr, rate = fit_threshold(x[train], y[train], hours[train],
                                      args.budget_per_year)
            if thr is None:
                continue
            _ = rate
            pod = float((x[train] >= thr)[y[train]].mean()) if y[train].any() else 0.0
            if pod > best_pod:
                best, best_col, best_pod = (thr, rate), col, pod
        if best is None:
            # No feature could stay inside the budget here. Recorded rather
            # than dropped, so the coverage gap is visible in the output.
            rec["feature"] = None
            rec["budget_infeasible"] = True
            rows.append(rec)
            continue
        thr, train_rate = best
        rec.update({"feature": best_col, "threshold_in": round(thr, 3),
                    "train_watches_per_year": round(train_rate, 2),
                    "train_onsets": int(y[train].sum())})

        # measure on the unseen tail
        xt = df[best_col].fillna(0).to_numpy()[test]
        th, hi = hours[test], is_high[test]
        if test.sum() > 24 and hi.any():
            pred = xt >= thr
            years = max((th[-1] - th[0] + 1) / 8766.0, 1e-6)
            watches = watch_episodes(pred, th)
            onsets = np.flatnonzero(hi & ~np.r_[False, hi[:-1]])

            # Episode-level: of the real flood onsets, how many had a watch
            # running in the window before them, and how early did it start?
            leads, caught = [], 0
            for o in onsets:
                idx = np.flatnonzero(pred & (th >= th[o] - args.window_h) & (th <= th[o]))
                if len(idx):
                    caught += 1
                    leads.append(float(th[o] - th[idx[0]]))
            rec["test_onsets"] = int(len(onsets))
            rec["test_onsets_caught"] = caught
            rec["test_pod"] = round(caught / len(onsets), 3) if len(onsets) else None
            rec["test_watches_per_year"] = round(len(watches) / years, 2)
            # A watch is wasted if no HIGH onset follows within the window.
            wasted = sum(
                1 for w0, w1 in watches
                if not any(th[o] >= w0 and th[o] <= w1 + args.window_h for o in onsets)
            )
            rec["test_watch_far"] = round(wasted / len(watches), 3) if watches else None
            if leads:
                rec["test_median_lead_h"] = float(np.median(leads))
        rows.append(rec)

        if (i + 1) % 150 == 0:
            print(f"  [{i+1:4d}/{len(files)}] {len(rows)} gauges with a threshold")

    d = pd.DataFrame(rows)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    d.to_csv(args.out, index=False)

    print("\n" + "=" * 70)
    print("RESULT — observed rainfall, i.e. a PERFECT forecast (upper bound)")
    print("=" * 70)
    scored = d[d.get("test_pod").notna()] if "test_pod" in d else pd.DataFrame()
    print(f"  gauges with a fitted threshold : {len(d)}")
    print(f"  of those, scorable post-cutoff : {len(scored)}")
    if len(scored):
        for lab, s in [("all", scored), ("official stages", scored[scored.official])]:
            if not len(s):
                continue
            print(f"\n  {lab}  (n={len(s)})")
            print(f"    median POD (onsets)   {s.test_pod.median():.3f}")
            print(f"    median watch FAR      {s.test_watch_far.median():.3f}")
            print(f"    median watches/yr     {s.test_watches_per_year.median():.2f}")
            if "test_median_lead_h" in s and s.test_median_lead_h.notna().any():
                led = s.test_median_lead_h.dropna()
                print(f"    median lead time      {led.median():.1f} h  "
                      f"(n={len(led)} gauges with a caught onset)")
        # the gauges this was built for
        fast = scored[scored.station_id.isin(["08171000", "08158700", "08057200"])]
        if len(fast):
            print("\n  The gauges that motivated this:")
            for _, r in fast.iterrows():
                lead = r.get("test_median_lead_h")
                far = r.get("test_watch_far")
                print(f"    {r.station_id}  {r.feature:11s} >= {r.threshold_in:.2f} in  "
                      f"POD {r.test_pod:.2f} "
                      f"FAR {('%.2f' % far) if pd.notna(far) else '—'}  "
                      f"{r.test_watches_per_year:.1f}/yr  "
                      f"lead {('%.1f h' % lead) if pd.notna(lead) else '—'}")
    print(f"\n✓ Saved {args.out}")
    print("  Upper bound only: real QPF is not a perfect forecast.")


if __name__ == "__main__":
    main()
