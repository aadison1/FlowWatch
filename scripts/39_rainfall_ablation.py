#!/usr/bin/env python3
"""
Does gridded rainfall actually make the forecast better?

§5g established that the model effectively has no rainfall input: the ASOS
archive starts 2016 against a 2007 gauge record, and missing hours were encoded
as zero rain. `scripts/37` fixed the data. Rebuilding the dataset and retraining
on it costs about fifteen hours, so this answers the question first, on a
subset, in about twenty minutes.

It is a controlled ablation. Same stations, same rows, same chronological split,
same hyperparameters — the only difference is whether the eight precipitation
features carry AORC gridded rainfall or the ASOS values the model trains on
today. Anything that improves is attributable to the rainfall data and nothing
else.

Reported per horizon: severity F1 for HIGH and CRITICAL, and detection (recall)
on those classes, which is what actually matters for a warning system. Split is
chronological at the v5 cutoff, so the comparison is on unseen rows.

Two honest constraints:
  - A subset of stations is not the full 7.6M-row training set, so absolute
    numbers here are not comparable to the published backtests. Only the
    difference between the two arms is meaningful.
  - AORC is a reanalysis. Serving would use MRMS (scripts/38), which is a
    different instrument; `scripts/38 --validate` measures that gap separately.

Usage:
  python3 scripts/39_rainfall_ablation.py [--stations 40] [--horizons 1,6]
Output:
  data/rainfall_ablation.json
"""

import argparse
import gc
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
AORC_BY_ST  = Path("data/raw/precipitation/aorc/by_station")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE    = Path("data/rainfall_ablation.json")

PRECIP_COLS = ["precip_1h", "precip_3h", "precip_6h", "precip_12h",
               "precip_24h", "precip_48h",
               "max_hourly_precip_6h", "max_hourly_precip_24h", "has_precip_data"]
HIGH = 3


def aorc_block(sid: str, index: pd.Series) -> pd.DataFrame | None:
    """The same eight precipitation features, rebuilt from AORC."""
    path = None
    for cand in (sid, sid.zfill(8), sid.zfill(10), sid.lstrip("0") or sid):
        p = AORC_BY_ST / f"{cand}.parquet"
        if p.exists():
            path = p
            break
    if path is None:
        return None
    d = pd.read_parquet(path)
    d["datetime"] = pd.to_datetime(d["datetime"])
    s = d.set_index("datetime")["precip_in"].astype("float32")
    r = {
        "precip_1h": s,
        "precip_3h": s.rolling(3, min_periods=1).sum(),
        "precip_6h": s.rolling(6, min_periods=1).sum(),
        "precip_12h": s.rolling(12, min_periods=1).sum(),
        "precip_24h": s.rolling(24, min_periods=1).sum(),
        "precip_48h": s.rolling(48, min_periods=1).sum(),
        "max_hourly_precip_6h": s.rolling(6, min_periods=1).max(),
        "max_hourly_precip_24h": s.rolling(24, min_periods=1).max(),
    }
    out = pd.DataFrame(r).reindex(pd.to_datetime(index).values)
    # Coverage, honestly: 1 where AORC has a value, 0 where it does not. Never
    # a silent zero — that conflation is the whole subject of §5g.
    out["has_precip_data"] = out["precip_1h"].notna().astype("float32")
    return out


def f1_recall(y_true, y_pred, cls):
    tp = int(((y_pred == cls) & (y_true == cls)).sum())
    fp = int(((y_pred == cls) & (y_true != cls)).sum())
    fn = int(((y_pred != cls) & (y_true == cls)).sum())
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return f1, rec, tp + fn


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stations", type=int, default=40)
    ap.add_argument("--horizons", default="1,6")
    ap.add_argument("--flashy-only", action="store_true",
                    help="restrict to fast-rising gauges, where rainfall should "
                         "lead the river (see §5d)")
    ap.add_argument("--max-rise-h", type=float, default=6.0)
    ap.add_argument("--seeds", default="42,7,1234",
                    help="run each arm under these seeds to measure the noise floor")
    ap.add_argument("--max-rows", type=int, default=700_000,
                    help="cap on total training rows; this machine has 8 GB")
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]

    import xgboost as xgb
    from sklearn.preprocessing import StandardScaler

    print("=" * 70)
    print("RAINFALL ABLATION — ASOS (what the model has) vs AORC (gridded)")
    print("=" * 70)
    cutoff = ep.train_test_cutoff()
    print(f"  chronological split at {cutoff}\n")

    sdf = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    sdf["station_id"] = sdf.station_id.str.strip()
    official = set(sdf[sdf.source.isin(["nws", "nws_spatial"])].station_id)

    # Prefer official-stage gauges: estimated thresholds would put label noise
    # on top of the effect being measured.
    files = sorted(f for f in DATASET_DIR.glob("*.parquet") if not f.name.startswith("."))

    flashy = None
    if args.flashy_only:
        # Rain leads runoff, so rainfall should buy the most where the river
        # itself gives the least warning. The first run of this ablation used
        # an official-gauge-preferring sample, which skews to large slow rivers
        # where upstream gauge LEVELS already integrate the rainfall — there,
        # raw rain is redundant. This restricts to gauges whose floods arrive
        # fast (scripts/32's rise-time profile), which is where §5d measured
        # the model running out of signal.
        hp = Path("data/raw/gauge_horizon_reliability.csv")
        if not hp.exists():
            print("  --flashy-only needs scripts/32 output")
            return 1
        h = pd.read_csv(hp, dtype={"station_id": str})
        h = h[h.median_rise_h.notna() & (h.median_rise_h <= args.max_rise_h)]
        flashy = set(h.station_id.astype(str))
        files = [f for f in files if f.stem in flashy
                 or (f.stem.lstrip("0") or f.stem) in flashy]
        print(f"  restricted to {len(files)} gauges with median rise "
              f"<= {args.max_rise_h}h\n")

    ranked = sorted(files, key=lambda f: 0 if (f.stem.lstrip("0") in official
                                               or f.stem in official) else 1)

    frames = []
    used = []
    rng = np.random.default_rng(42)
    # Budget per station so the concatenated frame lands near --max-rows
    # without ever having held more than that.
    per_station_cap = max(args.max_rows // max(args.stations, 1), 2000)
    for f in ranked:
        if len(used) >= args.stations:
            break
        sid = f.stem
        try:
            df = pd.read_parquet(f)
        except Exception:
            continue
        if not len(df):
            continue
        df["datetime"] = pd.to_datetime(df["datetime"])
        blk = aorc_block(sid, df["datetime"])
        if blk is None:
            continue
        covered = blk["precip_1h"].notna().to_numpy()
        if covered.sum() < 5000:
            continue
        df = df[covered].reset_index(drop=True)
        blk = blk[covered].reset_index(drop=True)
        # Need real HIGH+ events on both sides of the split to measure anything
        tgt = f"target_severity_{max(horizons)}h"
        if tgt not in df.columns or (df[tgt] >= HIGH).sum() < 30:
            continue
        for c in PRECIP_COLS:
            df[f"aorc__{c}"] = blk[c].to_numpy()

        # Subsample HERE, not after concatenating everything. Applying
        # --max-rows to the concatenated frame meant briefly holding ~16M rows
        # x 100+ columns, which the kernel SIGKILLed on this 8 GB machine with
        # no traceback (CLAUDE.md gotcha #2). Keep every HIGH+ row — they are
        # rare and are the entire point — and thin the quiet rows.
        keep = per_station_cap
        if len(df) > keep:
            events = (df[tgt] >= HIGH).to_numpy()
            idx_ev = np.flatnonzero(events)
            n_quiet = max(keep - len(idx_ev), 0)
            quiet = np.flatnonzero(~events)
            if len(quiet) > n_quiet:
                quiet = rng.choice(quiet, size=n_quiet, replace=False)
            df = df.iloc[np.sort(np.concatenate([idx_ev, quiet]))].reset_index(drop=True)

        frames.append(df)
        used.append(sid)
        print(f"  + {sid} ({len(df):,} rows kept, "
              f"{int((df[tgt]>=HIGH).sum())} HIGH+)")
        del blk
        gc.collect()

    if not frames:
        print("no usable stations — has scripts/37 --by-station been run?")
        return 1

    data = pd.concat(frames, ignore_index=True)
    frames.clear()
    del frames
    gc.collect()
    if len(data) > args.max_rows:
        data = data.sample(n=args.max_rows, random_state=42)
    data = data.sort_values("datetime").reset_index(drop=True)
    # Float64 columns double the footprint of every copy made below for no
    # benefit; XGBoost casts to float32 anyway.
    for c in data.columns:
        if data[c].dtype == np.float64:
            data[c] = data[c].astype(np.float32)
    gc.collect()
    print(f"\n  {len(used)} stations, {len(data):,} rows")
    try:
        import resource
        peak_gb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e9
        print(f"  peak RSS so far {peak_gb:.2f} GB")
    except Exception:
        pass

    feat_cols = [c for c in data.columns
                 if c not in ("datetime", "station_id") and not c.startswith("target_")
                 and not c.startswith("aorc__") and data[c].dtype.kind in "fiub"]
    train = (data.datetime <= cutoff).to_numpy()
    test = ~train
    print(f"  train {train.sum():,} | test {test.sum():,}")
    if test.sum() < 1000:
        print("  too few test rows")
        return 1

    # Run each arm under several seeds. The first version of this reported a
    # -0.062 CRITICAL delta on 79 test cases and I nearly read it as a
    # negative result; at that support it is indistinguishable from noise. A
    # delta is only worth believing if it clears the spread between seeds of
    # the SAME arm, so that spread is measured rather than assumed.
    results = {}
    seeds = [int(s) for s in args.seeds.split(",")]
    for arm in ("asos", "aorc"):
        cols = list(feat_cols)
        X = data[cols].copy()
        if arm == "aorc":
            for c in PRECIP_COLS:
                if c in X.columns:
                    X[c] = data[f"aorc__{c}"].to_numpy()
        X = X.fillna(0).to_numpy(dtype=np.float32)
        sc = StandardScaler().fit(X[train])
        Xtr, Xte = sc.transform(X[train]), sc.transform(X[test])
        del X
        gc.collect()

        results[arm] = {}
        for h in horizons:
            col = f"target_severity_{h}h"
            ytr_all, yte_all = data[col].to_numpy(), data[col].to_numpy()
            mtr = train & np.isfinite(ytr_all)
            mte = test & np.isfinite(yte_all)
            ytr = ytr_all[mtr].astype(int)
            yte = yte_all[mte].astype(int)
            if len(np.unique(ytr)) < 2 or (yte >= HIGH).sum() < 10:
                continue
            per_seed = {"HIGH": [], "CRITICAL": []}
            support = {}
            for seed in seeds:
                clf = xgb.XGBClassifier(
                    n_estimators=220, max_depth=7, learning_rate=0.08,
                    subsample=0.85, colsample_bytree=0.85, n_jobs=4,
                    tree_method="hist", eval_metric="mlogloss", random_state=seed,
                    num_class=5, objective="multi:softmax",
                )
                clf.fit(Xtr[np.isfinite(ytr_all[train])], ytr, verbose=False)
                pred = clf.predict(Xte[np.isfinite(yte_all[test])])
                for cls, name in ((3, "HIGH"), (4, "CRITICAL")):
                    f1, rec, n = f1_recall(yte, pred, cls)
                    per_seed[name].append((f1, rec))
                    support[name] = n
                del clf
                gc.collect()
            r = {}
            for name in ("HIGH", "CRITICAL"):
                f1s = np.array([x[0] for x in per_seed[name]])
                recs = np.array([x[1] for x in per_seed[name]])
                r[name] = {"f1": round(float(f1s.mean()), 4),
                           "f1_spread": round(float(f1s.max() - f1s.min()), 4),
                           "recall": round(float(recs.mean()), 4),
                           "recall_spread": round(float(recs.max() - recs.min()), 4),
                           "support": support[name]}
            results[arm][str(h)] = r
            print(f"  {arm:5s} T+{h}h  "
                  f"HIGH f1 {r['HIGH']['f1']:.3f}±{r['HIGH']['f1_spread']/2:.3f} | "
                  f"CRIT f1 {r['CRITICAL']['f1']:.3f}±{r['CRITICAL']['f1_spread']/2:.3f} "
                  f"(n={r['CRITICAL']['support']})")
        del Xtr, Xte
        gc.collect()

    print("\n" + "=" * 70)
    print("EFFECT OF GRIDDED RAINFALL")
    print("=" * 70)
    print(f"  {'horizon':8s} {'class':9s} {'n':>5s} {'ASOS f1':>8s} {'AORC f1':>8s} "
          f"{'delta':>8s} {'noise':>7s}  verdict")
    for h in horizons:
        k = str(h)
        if k not in results.get("asos", {}) or k not in results.get("aorc", {}):
            continue
        for name in ("HIGH", "CRITICAL"):
            a, b = results["asos"][k][name], results["aorc"][k][name]
            delta = b["f1"] - a["f1"]
            # the larger of the two arms' own seed spreads is the noise floor
            noise = max(a["f1_spread"], b["f1_spread"])
            verdict = ("improves" if delta > noise else
                       "hurts" if delta < -noise else
                       "within noise")
            print(f"  T+{h}h{'':4s} {name:9s} {a['support']:5d} {a['f1']:8.3f} "
                  f"{b['f1']:8.3f} {delta:+8.3f} {noise:7.3f}  {verdict}")
    print("\n  'within noise' means the difference is smaller than the same arm's")
    print("  own seed-to-seed variation, so it is not evidence of anything.")

    Path(args.out).write_text(json.dumps(
        {"cutoff": str(cutoff), "stations": used, "rows": int(len(data)),
         "results": results}, indent=2))
    print(f"\n✓ Saved {args.out}")
    print("  Subset only — compare the two arms to each other, not to the")
    print("  published backtests.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
