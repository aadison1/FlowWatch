#!/usr/bin/env python3
"""
A model trained on the question the pager actually asks.

The dispatcher pages when P(height >= moderate stage) >= 20% at any of
T+1..T+6h (§5p). That probability is read off the v8 height forecast: a
normal distribution centred on the point forecast with a spread from the
independent q10/q90 models, horizon by horizon. Nothing was ever trained on
"will this gauge reach its moderate stage in the next six hours?" itself.
279 of the shipped stream's 583 pages are false, and 86% of those came with
the river in minor flooding, a median 0.84 ft short — i.e. the decision is
made right at the moderate line, which is exactly where a model fit to the
line should beat one fit to feet.

This trains that model (gradient boosted trees, binary) on official-stage
gauges, on rows where the river is still below moderate stage — the rows
where a page can still be a warning — with the gauge's own stages turned
into inputs: distance to each stage in feet and in stage-band units, hours
to moderate at the current rise rate, and each upstream gauge's level
against ITS own stages.

Time is split three ways, never randomly:
  train   rows up to 2022-11-17 (6 h margin, so no target reaches the next span)
  tune    2022-11-17 -> the v8 cutoff: early stopping, and the paging
          threshold is chosen HERE by a criterion fixed before looking at test
  test    after the v8 cutoff: the 304 unseen floods every published rate
          uses, scored by scripts/47's own tally_stream()

Usage:
  python3 scripts/63_exceedance_model.py extract   # ~20 min, drive
  python3 scripts/63_exceedance_model.py train     # ~20-40 min
  python3 scripts/63_exceedance_model.py stream    # ~40 min, tune + test streams
"""

import argparse
import gc
import json
import sys
from collections import defaultdict
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")
gs = import_module("47_gated_alert_stream")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
LAYOUT_FILE = Path("data/raw/upstream_training_layout.csv")
ROWS_FILE   = Path("data/processed/exceedance_rows.parquet")
MODEL_FILE  = Path("models/exceedance_model.pkl")
STREAM_FILE = Path("data/exceedance_stream.json")
NWS_GAUGES  = Path("data/nws_false_alarm_rate.json")

OFFICIAL    = ("nws", "nws_spatial")
TUNE_START  = pd.Timestamp("2022-11-17 15:00")
MARGIN      = pd.Timedelta(hours=6)       # longest target; keeps spans disjoint
QUIET_KEEP  = 0.04                        # share of quiet rows kept, reweighted
HIGH, CRITICAL = 3, 4
DROP_BASE   = ("year",)                   # a trend input extrapolates past the cutoff
SEED        = 63


# ── inputs ────────────────────────────────────────────────────────────────────

def load_official_stages() -> dict:
    """{stripped station id: [action, minor, moderate, major]} for official gauges."""
    df = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    df["station_id"] = df["station_id"].str.strip()
    df = df[df["source"].isin(OFFICIAL)]
    return {r["station_id"].lstrip("0"): [r[c] for c in ep.STAGE_COLS] for _, r in df.iterrows()}


def load_layout() -> dict:
    lay = pd.read_csv(LAYOUT_FILE, dtype={"station_id": str, "upstream_id": str})
    return {(r.station_id.lstrip("0"), int(r.slot)): r.upstream_id.lstrip("0")
            for r in lay.itertuples()}


def _band(st) -> float:
    """A gauge's action-to-moderate distance: its own unit of 'how far'."""
    return max(float(st[2]) - float(st[0]), 0.25)


EXTRA_COLS = (["d_action", "d_minor", "d_moderate", "d_major",
               "n_minor", "n_moderate", "n_major",
               "n_max_24h", "n_max_48h", "n_rate_1h", "n_rate_3h", "n_rate_6h",
               "eta_moderate_1h", "eta_moderate_3h", "n_moderate_over_p90"]
              + [f"up{k}_{s}" for k in (1, 2, 3) for s in ("n_moderate", "n_rate_3h", "n_max_6h")])


def exceedance_features(df: pd.DataFrame, st, up_stages: list) -> pd.DataFrame:
    """
    The gauge-relative inputs, from columns every forecast row already has
    (scripts/12's features) plus the gauge's own stages and its upstream
    gauges' stages. `up_stages[k-1]` is slot k's official [action, ..., major]
    or None. Shared with the API so a live row is built the same way.
    """
    cur = df["current_height"].to_numpy(dtype=np.float64)
    band = _band(st)
    out = {}
    for name, s in zip(("action", "minor", "moderate", "major"), st):
        out[f"d_{name}"] = cur - float(s)
    for name, s in zip(("minor", "moderate", "major"), st[1:]):
        out[f"n_{name}"] = (cur - float(s)) / band
    out["n_max_24h"] = (df["max_24h"].to_numpy() - float(st[2])) / band
    out["n_max_48h"] = (df["max_48h"].to_numpy() - float(st[2])) / band
    for r in ("1h", "3h", "6h"):
        out[f"n_rate_{r}"] = df[f"rate_{r}"].to_numpy() / band
    gap = np.maximum(float(st[2]) - cur, 0.0)
    for r, hrs in (("1h", 1.0), ("3h", 3.0)):
        per_h = df[f"rate_{r}"].to_numpy() / hrs
        out[f"eta_moderate_{r}"] = np.where(per_h > 0.005, np.minimum(gap / np.maximum(per_h, 1e-6), 200.0), 200.0)
    out["n_moderate_over_p90"] = (float(st[2]) - df["hist_p90"].to_numpy()) / band
    for k in (1, 2, 3):
        su = up_stages[k - 1] if len(up_stages) >= k else None
        has = df[f"up{k}_has_data"].to_numpy() > 0 if f"up{k}_has_data" in df else np.zeros(len(df), bool)
        if su is None or any(pd.isna(v) for v in su):
            for s in ("n_moderate", "n_rate_3h", "n_max_6h"):
                out[f"up{k}_{s}"] = np.full(len(df), np.nan)
            continue
        ub = _band(su)
        out[f"up{k}_n_moderate"] = np.where(has, (df[f"up{k}_height"].to_numpy() - float(su[2])) / ub, np.nan)
        out[f"up{k}_n_rate_3h"]  = np.where(has, df[f"up{k}_rate_3h"].to_numpy() / ub, np.nan)
        out[f"up{k}_n_max_6h"]   = np.where(has, (df[f"up{k}_max_6h"].to_numpy() - float(su[2])) / ub, np.nan)
    return pd.DataFrame(out, index=df.index)[EXTRA_COLS]


AORC_BY_ST = Path("data/raw/precipitation/aorc/by_station")
RAIN_PAST   = ["r_1h", "r_3h", "r_6h", "r_24h", "up_r_6h", "up_r_24h"]
RAIN_FUTURE = ["f_1h", "f_3h", "f_6h", "up_f_6h"]
BASIN_DIR   = Path("data/raw/precipitation/aorc_basin")
BASIN_PAST   = ["b_1h", "b_3h", "b_6h", "b_24h", "l_3h", "l_6h", "l_24h"]
BASIN_FUTURE = ["bf_1h", "bf_3h", "bf_6h", "lf_1h", "lf_3h", "lf_6h"]
_basin_cache = {}


def _basin(sid):
    """(basin-mean, local-mean) hourly series for one gauge from scripts/64, or None."""
    if not _basin_cache:
        frames = [pd.read_parquet(f) for f in sorted(BASIN_DIR.glob("[0-9]*.parquet"))]
        if frames:
            d = pd.concat(frames, ignore_index=True)
            d = d.set_index(pd.to_datetime(d["datetime"])).drop(columns="datetime")
            _basin_cache["_all"] = d[~d.index.duplicated()].asfreq("h").astype("float32")
        else:
            _basin_cache["_all"] = None
    d = _basin_cache["_all"]
    if d is None or f"{sid}_basin" not in d:
        return None
    return d[f"{sid}_basin"].astype("float64"), d[f"{sid}_local"].astype("float64")
_aorc_cache = {}


def _aorc(sid):
    if sid not in _aorc_cache:
        s = None
        for cand in (sid, sid.zfill(8), sid.zfill(10)):
            p = AORC_BY_ST / f"{cand}.parquet"
            if p.exists():
                d = pd.read_parquet(p)
                s = d.set_index(pd.to_datetime(d["datetime"]))["precip_in"].astype("float64")
                s = s[~s.index.duplicated()].asfreq("h")
                break
        if len(_aorc_cache) > 64:
            _aorc_cache.clear()
        _aorc_cache[sid] = s
    return _aorc_cache[sid]


def _past(s, k):
    return s.rolling(k, min_periods=1).sum()


def _future(s, k):
    # rain in (t, t+k]: what a perfect k-hour forecast issued at t would say
    return s[::-1].rolling(k, min_periods=1).sum()[::-1].shift(-1)


def rain_block(sid, up_ids, times, arm) -> pd.DataFrame:
    """
    AORC rainfall at the gauge and its upstream gauges. arm "past" is what an
    observed-rainfall feed could supply; "oracle" adds the rain that actually
    FELL in the next 1/3/6 h — a perfect forecast, so an upper bound on what
    HRRR could add. Never a serving path: it reads the future by design.
    """
    idx = pd.to_datetime(pd.Series(times)).values
    if arm in ("basin", "basinpast"):
        cols = BASIN_PAST + (BASIN_FUTURE if arm == "basin" else [])
        out = pd.DataFrame(np.nan, index=range(len(idx)), columns=cols)
        bl = _basin(sid)
        if bl is None:                       # no NLDI basin: the gauge's own cell stands in
            s = _aorc(sid)
            bl = (s, s) if s is not None else None
        if bl is not None:
            b, l = bl
            for k in (1, 3, 6, 24):
                out[f"b_{k}h"] = _past(b, k).reindex(idx).to_numpy()
            for k in (3, 6, 24):
                out[f"l_{k}h"] = _past(l, k).reindex(idx).to_numpy()
            if arm == "basin":
                for k in (1, 3, 6):
                    out[f"bf_{k}h"] = _future(b, k).reindex(idx).to_numpy()
                    out[f"lf_{k}h"] = _future(l, k).reindex(idx).to_numpy()
        return out
    cols = RAIN_PAST + (RAIN_FUTURE if arm == "oracle" else [])
    out = pd.DataFrame(np.nan, index=range(len(idx)), columns=cols)
    s = _aorc(sid)
    if s is not None:
        for k in (1, 3, 6, 24):
            out[f"r_{k}h"] = _past(s, k).reindex(idx).to_numpy()
        if arm == "oracle":
            for k in (1, 3, 6):
                out[f"f_{k}h"] = _future(s, k).reindex(idx).to_numpy()
    ups = [_aorc(u) for u in up_ids if u]
    ups = [u for u in ups if u is not None]
    if ups:
        out["up_r_6h"] = np.nanmax(np.vstack([_past(u, 6).reindex(idx).to_numpy() for u in ups]), 0)
        out["up_r_24h"] = np.nanmax(np.vstack([_past(u, 24).reindex(idx).to_numpy() for u in ups]), 0)
        if arm == "oracle":
            out["up_f_6h"] = np.nanmax(np.vstack([_future(u, 6).reindex(idx).to_numpy() for u in ups]), 0)
    return out


def model_inputs(df, feature_cols, st, up_stages, rain=None) -> np.ndarray:
    # fillna(0) as the forecast model's inputs are (scripts/13; §15b), so a live
    # row and a training row present a missing input identically
    base = df[[c for c in feature_cols if c not in DROP_BASE]].fillna(0).to_numpy(dtype=np.float32)
    extra = exceedance_features(df, st, up_stages).to_numpy(dtype=np.float32)
    if rain is not None:
        return np.hstack([base, extra, rain.to_numpy(dtype=np.float32)])
    return np.hstack([base, extra])


def upstream_stages_for(sid, layout, stages) -> list:
    return [stages.get(layout.get((sid, k))) if layout.get((sid, k)) else None for k in (1, 2, 3)]


def label(df, st) -> np.ndarray:
    """1 if the river reaches its moderate stage at any of the next six hours."""
    tgt = df[[f"target_height_{h}h" for h in range(1, 7)]].to_numpy(dtype=np.float64)
    with np.errstate(invalid="ignore"):
        return (np.nanmax(tgt, axis=1) >= float(st[2])).astype(np.int8)


# ── extract ───────────────────────────────────────────────────────────────────

def rows_path(arm):
    return ROWS_FILE if arm == "none" else ROWS_FILE.with_name(f"exceedance_rows_{arm}.parquet")


def model_path(arm):
    return MODEL_FILE if arm == "none" else MODEL_FILE.with_name(f"exceedance_model_{arm}.pkl")


def cmd_extract(args):
    import pyarrow.parquet as pq
    bundle = joblib.load("models/forecast_model_xgb.pkl")
    feature_cols = bundle["feature_cols"]
    stages, layout = load_official_stages(), load_layout()
    cutoff = ep.train_test_cutoff()
    cols = list(dict.fromkeys(feature_cols + ["datetime"] + [f"target_height_{h}h" for h in range(1, 7)]))
    files = sorted(f for f in DATASET_DIR.glob("*.parquet")
                   if not f.name.startswith(".") and f.stem.lstrip("0") in stages)
    print(f"cutoff {cutoff}; tune from {TUNE_START}; {len(files)} official gauge files")
    rng = np.random.default_rng(SEED)
    parts, n_rows, n_pos = [], 0, 0
    for i, f in enumerate(files):
        sid = f.stem.lstrip("0")
        st = stages[sid]
        if any(pd.isna(v) for v in st):
            continue
        df = pd.read_parquet(f, columns=[c for c in cols if c in pq.read_schema(f).names])
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] <= cutoff - MARGIN]
        df = df[df["current_height"] < float(st[2])]            # below moderate: a page can still warn
        if len(df) < 48:
            continue
        y = label(df, st)
        ok = np.isfinite(df[[f"target_height_{h}h" for h in range(1, 7)]].to_numpy(dtype=float)).any(1)
        span = np.where(df["datetime"] < TUNE_START - MARGIN, 0,
                        np.where(df["datetime"] >= TUNE_START, 1, -1))   # -1: the margin, dropped
        # Quiet rows — nowhere near action stage, not rising, nothing upstream
        # flooding — are most of the record and say little; keep a seeded 4%
        # and weight them back up so the probabilities stay probabilities.
        up_hot = np.zeros(len(df), bool)
        for k in (1, 2, 3):
            if f"up{k}_rate_3h" in df:
                up_hot |= df[f"up{k}_rate_3h"].fillna(0).to_numpy() > 1.0
        busy = ((y == 1) | (df["max_48h"].to_numpy() >= float(st[0]))
                | (df["rate_3h"].fillna(0).to_numpy() > 0.3) | up_hot)
        keep_q = rng.random(len(df)) < QUIET_KEEP
        keep = ok & (span >= 0) & (busy | keep_q)
        w = np.where(busy, 1.0, 1.0 / QUIET_KEEP)
        rain = (rain_block(sid, [layout.get((sid, k)) for k in (1, 2, 3)], df["datetime"], args.rain)
                if args.rain != "none" else None)
        X = model_inputs(df, feature_cols, st, upstream_stages_for(sid, layout, stages), rain)
        part = pd.DataFrame(X[keep], columns=[c for c in feature_cols if c not in DROP_BASE] + EXTRA_COLS
                            + (list(rain.columns) if rain is not None else []))
        part["y"] = y[keep]
        part["w"] = w[keep].astype(np.float32)
        part["span"] = span[keep].astype(np.int8)
        part["sid"] = sid
        part["datetime"] = df["datetime"].to_numpy()[keep]
        parts.append(part)
        n_rows += int(keep.sum()); n_pos += int(y[keep].sum())
        del df, X
        if (i + 1) % 50 == 0:
            print(f"  {i+1}/{len(files)}  rows {n_rows:,}  positive {n_pos:,}")
            gc.collect()
    out = pd.concat(parts, ignore_index=True)
    out["sid"] = out["sid"].astype("category")
    rows_file = rows_path(args.rain)
    tmp = rows_file.with_suffix(".tmp.parquet")
    out.to_parquet(tmp, index=False)
    tmp.replace(rows_file)
    print(f"✓ {rows_file}: {len(out):,} rows, {int(out.y.sum()):,} positive "
          f"(train {int((out.span == 0).sum()):,} / tune {int((out.span == 1).sum()):,})")


# ── train ─────────────────────────────────────────────────────────────────────

def cmd_train(args):
    import xgboost as xgb
    df = pd.read_parquet(rows_path(args.rain))
    feats = [c for c in df.columns if c not in ("y", "w", "span", "sid", "datetime")]
    tr, tu = df["span"].to_numpy() == 0, df["span"].to_numpy() == 1
    X = df[feats].to_numpy(dtype=np.float32)
    y, w = df["y"].to_numpy(), df["w"].to_numpy()
    del df; gc.collect()
    dtr = xgb.QuantileDMatrix(X[tr], y[tr], weight=w[tr], feature_names=feats)
    dtu = xgb.DMatrix(X[tu], y[tu], weight=w[tu], feature_names=feats)
    del X; gc.collect()
    params = {"objective": "binary:logistic", "eval_metric": ["logloss", "aucpr"],
              "tree_method": "hist", "max_depth": args.depth, "eta": args.eta,
              "min_child_weight": 5, "subsample": 0.8, "colsample_bytree": 0.8,
              "lambda": 2.0, "nthread": 6, "seed": SEED}
    print(f"train {int(tr.sum()):,} rows ({int(y[tr].sum()):,} pos)  tune {int(tu.sum()):,} "
          f"({int(y[tu].sum()):,} pos); {len(feats)} inputs")
    model = xgb.train(params, dtr, num_boost_round=args.rounds, evals=[(dtr, "train"), (dtu, "tune")],
                      early_stopping_rounds=100, verbose_eval=100)
    print(f"best iteration {model.best_iteration}, tune logloss {model.best_score:.5f}")
    imp = model.get_score(importance_type="gain")
    top = sorted(imp.items(), key=lambda kv: -kv[1])[:20]
    print("top inputs by gain:", ", ".join(f"{k} {v:.0f}" for k, v in top))
    out_file = model_path(args.rain)
    tmp = out_file.with_suffix(".tmp")
    joblib.dump({"booster": model, "feature_names": feats, "best_iteration": model.best_iteration,
                 "drop_base": list(DROP_BASE), "rain": args.rain, "tune_start": str(TUNE_START),
                 "train_end": str(TUNE_START - MARGIN), "params": params,
                 "target": "max(height T+1..T+6h) >= moderate stage, rows below moderate, official gauges"},
                tmp)
    tmp.replace(out_file)
    print(f"✓ {out_file}")


def predict_exceedance(m: dict, X: np.ndarray) -> np.ndarray:
    import xgboost as xgb
    d = xgb.DMatrix(X, feature_names=m["feature_names"])
    return m["booster"].predict(d, iteration_range=(0, m["best_iteration"] + 1))


# ── stream ────────────────────────────────────────────────────────────────────

PROB_TAUS = (10, 15, 20, 25, 30, 40, 50, 60)
VETOS     = (0.5, 1, 2, 3, 5, 8)
EXC_TAUS  = (5, 8, 10, 12, 15, 20, 25, 30, 35, 40, 50, 60, 70)


def new_acc():
    return defaultdict(lambda: {"alerts": 0, "false": 0, "events": 0, "leads": [], "years": 0.0})


def summarise(a) -> dict:
    ld = np.array(a["leads"]) if a["leads"] else np.array([np.nan])
    d = np.array(a.get("events_detail", []), dtype=float)
    def kind(mask):
        if not len(d) or not mask.any():
            return None
        l = np.where(np.isnan(d[mask, 2]), -99, d[mask, 2])
        return float(np.mean(l >= 1))
    fd = a.get("false_detail", [])
    return {"far": a["false"] / a["alerts"] if a["alerts"] else float("nan"),
            "alerts": a["alerts"], "false": a["false"], "floods": a["events"],
            "alerts_per_gauge_year": a["alerts"] / a["years"] if a["years"] else float("nan"),
            "false_per_gauge_year": a["false"] / a["years"] if a["years"] else float("nan"),
            "median_lead_h": float(np.nanmedian(ld)),
            "warned_1h_before": float((ld >= 1).mean()),
            "warned_3h_before": float((ld >= 3).mean()),
            "critical_warned_1h": kind(d[:, 0] == 4) if len(d) else None,
            "fast_warned_1h": kind(d[:, 1] <= 3) if len(d) else None,
            "false_quiet": int(sum(1 for x in fd if x[0] == 0)),
            "false_minor": int(sum(1 for x in fd if x[0] == 2))}


def stream_for_span(bundle, exc, stages, layout, sids, lo, hi, label_):
    """Score every rule over [lo, hi) at the given gauges; returns {rule: summary}."""
    feature_cols = bundle["feature_cols"]
    acc = new_acc()
    files = sorted(f for f in DATASET_DIR.glob("*.parquet")
                   if not f.name.startswith(".") and f.stem.lstrip("0") in sids)
    for i, f in enumerate(files):
        sid = f.stem.lstrip("0")
        st = stages[sid]
        if any(pd.isna(v) for v in st):
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[(df["datetime"] > lo) & (df["datetime"] <= hi)].sort_values("datetime")
        if len(df) < 24:
            continue
        hours = ((df["datetime"] - df["datetime"].iloc[0]).dt.total_seconds() // 3600).to_numpy()
        years = (hours[-1] - hours[0] + 1) / 8766.0
        current = df["current_height"].to_numpy()
        obs = ep.height_to_severity(current, st)
        events = ep.episodes(obs >= HIGH, hours)
        upf = gs.upstream_flood(df, sid, layout, stages, 6.0)

        # the shipped family: P(>= moderate) from the v8 height forecast
        Xb = bundle["scaler"].transform(df[feature_cols].fillna(0).to_numpy(dtype=np.float32))
        q0 = np.zeros((len(df), 5))
        xe = ep.train_mod.height_extra(bundle, df, sid)
        hp = {h: (ep.train_mod.predict_height(bundle, "reg", h, Xb, current, extra=xe),
                  ep.train_mod.predict_height(bundle, "q10", h, Xb, current, extra=xe),
                  ep.train_mod.predict_height(bundle, "q90", h, Xb, current, extra=xe))
              for h in gs.ALL_HORIZONS}
        prob_fire = {}
        for tau in PROB_TAUS:
            fire = np.zeros(len(df), bool)
            for h in gs.ALL_HORIZONS:
                sev, _ = gs.rule_severity_and_confidence(f"prob{tau}", q0, *hp[h], current, st, None)
                fire |= gs.persisted(sev >= HIGH, hours, 2 if h >= 4 else 1)
            prob_fire[tau] = fire
            fire = fire | (obs >= HIGH)
            gs.tally_stream(acc[f"prob{tau}"], fire, obs, events, st, current, hours, years, sid)
            gs.tally_stream(acc[f"prob{tau}upf6"], fire | upf, obs, events, st, current, hours, years, sid)

        # the exceedance model: one probability per hourly run
        arm = exc.get("rain", "none")
        rain = (rain_block(sid, [layout.get((sid, k)) for k in (1, 2, 3)], df["datetime"], arm)
                if arm != "none" else None)
        X = model_inputs(df, feature_cols, st, upstream_stages_for(sid, layout, stages), rain)
        p = predict_exceedance(exc, X)
        p = np.where(current >= float(st[2]), 1.0, p)               # already in flood: "now" fires
        for tau in EXC_TAUS:
            fire = (obs >= HIGH) | (p >= tau / 100)
            gs.tally_stream(acc[f"exc{tau}"], fire, obs, events, st, current, hours, years, sid)
            gs.tally_stream(acc[f"exc{tau}upf6"], fire | upf, obs, events, st, current, hours, years, sid)
            fire2 = (obs >= HIGH) | gs.persisted(p >= tau / 100, hours, 2)
            gs.tally_stream(acc[f"exc{tau}p2upf6"], fire2 | upf, obs, events, st, current, hours, years, sid)
        # the exceedance model as a veto on the shipped rule's forecast pages
        # (never on a river already in flood, nor on the upstream wave)
        for tau in (15, 20, 25):
            for v in VETOS:
                fire = (obs >= HIGH) | (prob_fire[tau] & (p >= v / 100)) | upf
                gs.tally_stream(acc[f"prob{tau}upf6veto{v}"], fire, obs, events, st, current, hours, years, sid)
        del df, Xb, X
        if (i + 1) % 50 == 0:
            print(f"  [{label_}] {i+1}/{len(files)}")
            gc.collect()
    return {k: summarise(v) for k, v in acc.items()}


def pick_tau(tune: dict) -> str:
    """
    Fixed before test was looked at: on the tune year, the exc*upf6 rule
    maximising warned_1h_before * (1 - FAR) — a page that is both early and
    true — among rules warning at least 85% of floods >= 1 h ahead.
    """
    cands = {k: v for k, v in tune.items() if k.startswith("exc") and k.endswith("upf6")
             and "p2" not in k and v["warned_1h_before"] >= 0.85}
    if not cands:
        cands = {k: v for k, v in tune.items() if k.startswith("exc") and k.endswith("upf6") and "p2" not in k}
    return max(cands, key=lambda k: cands[k]["warned_1h_before"] * (1 - cands[k]["far"]))


def print_table(title, res):
    print(f"\n{title}")
    print(f"{'rule':14s} {'FAR':>6s} {'alerts':>6s} {'false':>5s} {'floods':>6s} {'>=1h':>6s} {'>=3h':>6s} "
          f"{'lead':>5s} {'CRIT':>5s} {'fast':>5s} {'quiet':>5s}")
    for k in sorted(res, key=lambda k: (k.rstrip("0123456789upfp").rstrip("0123456789"), res[k]["far"])):
        r = res[k]
        print(f"{k:14s} {r['far']:6.3f} {r['alerts']:6d} {r['false']:5d} {r['floods']:6d} "
              f"{r['warned_1h_before']:6.1%} {r['warned_3h_before']:6.1%} {r['median_lead_h']:5.1f} "
              f"{(r['critical_warned_1h'] or 0):5.0%} {(r['fast_warned_1h'] or 0):5.0%} {r['false_quiet']:5d}")


def cmd_stream(args):
    bundle = joblib.load("models/forecast_model_xgb.pkl")
    exc = joblib.load(model_path(args.rain))
    stages, layout = load_official_stages(), load_layout()
    cutoff = ep.train_test_cutoff()
    nws = set(json.loads(NWS_GAUGES.read_text())["gauge_ids"])
    out = {"cutoff": str(cutoff), "tune": [str(TUNE_START), str(cutoff)]}
    if not args.test_only:
        tune = stream_for_span(bundle, exc, stages, layout, nws, TUNE_START, cutoff, "tune")
        out["tune_results"] = tune
        print_table("TUNE YEAR (v8 is in-sample here; used only to pick the exceedance threshold)", tune)
        out["chosen"] = pick_tau(tune)
        print(f"\nchosen on tune: {out['chosen']}")
    end = pd.Timestamp(args.end) if args.end else pd.Timestamp.max
    out["test_end"] = str(end) if args.end else None
    test = stream_for_span(bundle, exc, stages, layout, nws, cutoff, end, "test")
    out["test_results"] = test
    print_table("TEST (unseen, 336 NWS gauges — the published stream's population)", test)
    out_file = STREAM_FILE if args.rain == "none" else STREAM_FILE.with_name(f"exceedance_stream_{args.rain}.json")
    if args.end:
        out_file = out_file.with_name(out_file.stem + "_to" + end.strftime("%Y%m%d") + ".json")
    out_file.write_text(json.dumps(out, indent=1))
    print(f"\n✓ {out_file}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    x = sub.add_parser("extract")
    t = sub.add_parser("train")
    t.add_argument("--depth", type=int, default=7)
    t.add_argument("--eta", type=float, default=0.05)
    t.add_argument("--rounds", type=int, default=3000)
    s = sub.add_parser("stream")
    s.add_argument("--test-only", action="store_true")
    s.add_argument("--end", default=None, help="clip the test span (AORC ends 2025-12-31)")
    for p_ in (x, t, s):
        p_.add_argument("--rain", choices=("none", "past", "oracle", "basinpast", "basin"), default="none",
                        help="AORC rainfall inputs: past (observed) or oracle (+ the next 6 h "
                             "that actually fell — an upper bound for a rainfall forecast); "
                             "basinpast / basin: the same over the gauge's basin (scripts/64)")
    args = ap.parse_args()
    {"extract": cmd_extract, "train": cmd_train, "stream": cmd_stream}[args.cmd](args)


if __name__ == "__main__":
    main()
