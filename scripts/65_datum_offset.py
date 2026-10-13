#!/usr/bin/env python3
"""
Can the 45 elevation-datum gauges be forecast by re-referencing them to stage?

scripts/12 discards every reading above 200 ft, because a gauge reporting
water-surface ELEVATION (NGVD/NAVD) is not reporting stage above a local
datum. 45 gauges lose all or most of their record that way and the API
refuses them — 7 with official NWS stages (Brazos Valley creeks: Mathis,
Carters, Grassy, New Year, Caney, Hurricane Bayou; Little Bernard Ck at
Sealy), which are therefore never paged for.

Their NWS stages are in the same elevation datum as the readings, so the
pair can be shifted together: subtract one constant per gauge (D, put just
below the gauge's lowest common reading, so the series reads like ordinary
stage: a foot or two at low flow) from every reading and every stage. All
of v8's dynamics inputs — rates, lags, ranges, distance to each stage — are
unchanged by a constant shift, and v8 forecasts the CHANGE in height, so
whether this works is a question about the handful of absolute-level inputs.
That is measured here rather than assumed:

  1. rebuild each gauge's rows with scripts/12's own process_station(), the
     reading and stages shifted by D, into a SEPARATE directory (nothing
     reads it unless pointed at it — the main dataset is untouched)
  2. score v8 on the post-cutoff rows: height MAE against persistence per
     horizon, and the flood-probability page stream at the official gauges

Usage:
  python3 scripts/65_datum_offset.py build      # ~15 min, drive
  python3 scripts/65_datum_offset.py score
Output:
  data/raw/datum_offsets.csv                    station_id, offset_ft, ...
  data/processed/forecast_dataset_datum/*.parquet
  data/datum_offset_eval.json
"""

import argparse
import json
import math
import sys
from collections import defaultdict
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
b12 = import_module("12_build_forecast_dataset")
ep = import_module("28_episode_false_alarms")
gs = import_module("47_gated_alert_stream")

STAGE_COLS  = ["action_stage", "minor_stage", "moderate_stage", "major_stage"]
OUT_DIR     = Path("data/processed/forecast_dataset_datum")
OFFSETS     = Path("data/raw/datum_offsets.csv")
EVAL_FILE   = Path("data/datum_offset_eval.json")
LIMIT_FT    = 200.0
OFFICIAL    = ("nws", "nws_spatial")


def raw_hourly(sid: str):
    """The gauge's hourly series WITHOUT scripts/12's 200 ft filter (sentinels still dropped)."""
    p = b12.IV_DIR / f"{sid}.parquet"
    if not p.exists():
        p = b12.IV_DIR / f"{sid.zfill(8)}.parquet"
    if not p.exists():
        p = b12.IV_DIR / f"{sid.zfill(10)}.parquet"
    if not p.exists():
        return None
    df = pd.read_parquet(p, columns=["datetime", "gage_height_ft"])
    df["datetime"] = pd.to_datetime(df["datetime"])
    if df["datetime"].dt.tz is not None:
        df["datetime"] = df["datetime"].dt.tz_localize(None)
    h = df.set_index("datetime").sort_index()["gage_height_ft"]
    h = h.where(h > -900000)
    return h.resample("1h").mean()


def datum_offset(series: pd.Series) -> float:
    """
    D: a whole foot just below the gauge's 0.5th-percentile reading, so the
    shifted series bottoms out around 1-2 ft like a stage record does. A
    0.5th percentile rather than the minimum, so a single bad low reading
    cannot set the datum.
    """
    lo = float(np.nanpercentile(series.dropna().to_numpy(), 0.5))
    return float(math.floor(lo) - 1)


def serve_shifted(offs: pd.DataFrame) -> pd.Series:
    """
    Which gauges the API should re-reference: those whose readings actually
    exceed the 200 ft limit. A gauge that only has a STAGE above it (Little
    Bernard Ck, major 201 ft, readings to 187 ft) was trained on as it is and
    is served as it is — shifting it would be a train/serve mismatch.
    """
    return (offs["status"] == "ok") & ((offs["offset_ft"] + offs["shifted_max_ft"]) > LIMIT_FT)


def targets() -> pd.DataFrame:
    st = pd.read_csv(b12.STAGES_FILE, dtype={"station_id": str})
    st["station_id"] = st["station_id"].str.strip()
    hi = (st[STAGE_COLS] > LIMIT_FT).any(axis=1)
    return st[hi]


def cmd_build(args):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    st = targets()
    stages_df = pd.read_csv(b12.STAGES_FILE)
    stages_df["station_id"] = stages_df["station_id"].astype(str).str.strip()
    stages_lookup = stages_df.set_index("station_id").to_dict(orient="index")
    meta_df = pd.read_csv(b12.IV_DIR / "_station_index.csv")
    meta_df["station_id"] = meta_df["station_id"].astype(str).str.strip()
    meta_lookup = meta_df.set_index("station_id").to_dict(orient="index")
    precip_map = pd.read_csv(b12.PRECIP_MAP) if b12.PRECIP_MAP.exists() else None
    upstream_pairs = json.loads(b12.UPSTREAM_FILE.read_text())

    rows, original = [], b12.load_iv_series
    for _, r in st.iterrows():
        sid = r["station_id"].lstrip("0")
        s = raw_hourly(sid)
        if s is None or s.notna().sum() < 24 * 30:
            rows.append({"station_id": sid, "offset_ft": None, "status": "no usable record"})
            continue
        D = datum_offset(s)
        shifted_max = float(np.nanmax(s.to_numpy())) - D
        stg = {c: (float(r[c]) - D if pd.notna(r[c]) else np.nan) for c in STAGE_COLS}
        if shifted_max > LIMIT_FT or any(v > LIMIT_FT for v in stg.values() if pd.notna(v)):
            rows.append({"station_id": sid, "offset_ft": D, "status": "range too wide after shift"})
            continue
        # Only THIS gauge's reading is shifted. Elevation gauges that sit
        # upstream of it keep scripts/12's treatment (nulled -> fallback slot),
        # exactly as every training row saw them.
        def shifted_loader(station_id, _sid=sid, _D=D):
            if (str(station_id).lstrip("0") or str(station_id)) == _sid:
                out = raw_hourly(_sid) - _D
                return out.where(out.abs() <= LIMIT_FT)
            return original(station_id)
        b12.load_iv_series = shifted_loader
        try:
            meta = dict(meta_lookup.get(sid, {}))
            padded = sid.zfill(8) if len(sid) <= 8 else sid.zfill(10)   # USGS: 8 or 10 digits
            meta["station_id"] = padded
            stages = dict(stages_lookup.get(sid, {}))
            stages.update(stg)
            chunk = b12.process_station(padded, meta, stages, precip_map_df=precip_map,
                                        upstream_pairs=upstream_pairs, stages_lookup=stages_lookup)
        finally:
            b12.load_iv_series = original
        if chunk is None or not len(chunk):
            rows.append({"station_id": sid, "offset_ft": D, "status": "no rows"})
            continue
        chunk.to_parquet(OUT_DIR / f"{padded}.parquet", index=False)
        rows.append({"station_id": sid, "offset_ft": D, "status": "ok", "rows": len(chunk),
                     "source": r["source"], "shifted_max_ft": round(shifted_max, 2),
                     **{f"shifted_{c}": stg[c] for c in STAGE_COLS}})
        print(f"  {sid:>10s} D={D:7.1f}  rows {len(chunk):7,d}  max {shifted_max:6.1f}  "
              f"stages {[round(v, 1) if pd.notna(v) else None for v in stg.values()]}  {r['source']}")
    out = pd.DataFrame(rows)
    out["serve_shifted"] = serve_shifted(out)
    out.to_csv(OFFSETS, index=False)
    print(f"✓ {OFFSETS}: {int((out.status == 'ok').sum())} of {len(out)} gauges rebuilt")


def cmd_score(args):
    bundle = joblib.load("models/forecast_model_xgb.pkl")
    cutoff = ep.train_test_cutoff()
    offs = pd.read_csv(OFFSETS, dtype={"station_id": str})
    offs = offs[offs.status == "ok"]
    feature_cols = bundle["feature_cols"]
    per_h = {h: {"model": [], "persist": [], "n": 0} for h in gs.ALL_HORIZONS}
    per_gauge, acc = [], defaultdict(lambda: {"alerts": 0, "false": 0, "events": 0, "leads": [], "years": 0.0})
    for _, r in offs.iterrows():
        sid = r["station_id"]
        f = OUT_DIR / f"{sid.zfill(8) if len(sid) <= 8 else sid.zfill(10)}.parquet"
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff].sort_values("datetime")
        if len(df) < 48:
            per_gauge.append({"station_id": sid, "test_rows": int(len(df))})
            continue
        X = bundle["scaler"].transform(df[feature_cols].fillna(0).to_numpy(dtype=np.float32))
        cur = df["current_height"].to_numpy()
        xe = ep.train_mod.height_extra(bundle, df, sid)
        g = {"station_id": sid, "source": r["source"], "test_rows": int(len(df))}
        hp = {}
        for h in gs.ALL_HORIZONS:
            y = df[f"target_height_{h}h"].to_numpy()
            ok = np.isfinite(y)
            pr = ep.train_mod.predict_height(bundle, "reg", h, X, cur, extra=xe)
            q10 = ep.train_mod.predict_height(bundle, "q10", h, X, cur, extra=xe)
            q90 = ep.train_mod.predict_height(bundle, "q90", h, X, cur, extra=xe)
            hp[h] = (pr, q10, q90)
            em, epp = np.abs(pr[ok] - y[ok]), np.abs(cur[ok] - y[ok])
            per_h[h]["model"].append(em.sum()); per_h[h]["persist"].append(epp.sum()); per_h[h]["n"] += int(ok.sum())
            lo, hi = np.minimum(q10, q90)[ok], np.maximum(q10, q90)[ok]
            g[f"T+{h}h"] = {"mae": float(em.mean()), "persistence_mae": float(epp.mean()),
                            "interval_coverage": float(((y[ok] >= lo) & (y[ok] <= hi)).mean())}
        per_gauge.append(g)
        if r["source"] in OFFICIAL:
            st = [r[f"shifted_{c}"] for c in STAGE_COLS]
            hours = ((df["datetime"] - df["datetime"].iloc[0]).dt.total_seconds() // 3600).to_numpy()
            years = (hours[-1] - hours[0] + 1) / 8766.0
            obs = ep.height_to_severity(cur, st)
            events = ep.episodes(obs >= gs.HIGH, hours)
            fire = obs >= gs.HIGH
            q0 = np.zeros((len(df), 5))
            for h in gs.ALL_HORIZONS:
                sev, _ = gs.rule_severity_and_confidence("prob20", q0, *hp[h], cur, st, None)
                fire |= gs.persisted(sev >= gs.HIGH, hours, 2 if h >= 4 else 1)
            gs.tally_stream(acc["prob20"], fire, obs, events, st, cur, hours, years, sid)
    summary = {f"T+{h}h": {"mae": float(sum(v["model"]) / v["n"]) if v["n"] else None,
                           "persistence_mae": float(sum(v["persist"]) / v["n"]) if v["n"] else None,
                           "rows": v["n"]} for h, v in per_h.items()}
    a = acc["prob20"]
    stream = {"alerts": a["alerts"], "false": a["false"], "floods": a["events"],
              "leads": a["leads"], "years": a["years"]}
    beats = sum(1 for g in per_gauge if "T+1h" in g and g["T+1h"]["mae"] < g["T+1h"]["persistence_mae"])
    scored = sum(1 for g in per_gauge if "T+1h" in g)
    print(f"{'horizon':8s} {'MAE':>7s} {'persist':>8s} {'rows':>8s}")
    for k, v in summary.items():
        print(f"{k:8s} {v['mae']:7.3f} {v['persistence_mae']:8.3f} {v['rows']:8,d}")
    print(f"gauges beating persistence at T+1h: {beats} of {scored}")
    print(f"official-gauge page stream (prob20): {stream['alerts']} pages, {stream['false']} false, "
          f"{stream['floods']} floods, leads {sorted(stream['leads'])}")
    EVAL_FILE.write_text(json.dumps({"cutoff": str(cutoff), "summary": summary, "stream_prob20": stream,
                                     "gauges_beating_persistence_t1": [beats, scored],
                                     "per_gauge": per_gauge}, indent=1))
    print(f"✓ {EVAL_FILE}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    sub.add_parser("score")
    args = ap.parse_args()
    {"build": cmd_build, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    main()
