#!/usr/bin/env python3
"""
Texas Flood Forecast REST API — Production v1.0

Serves real-time 6-hour flood severity forecasts from USGS gauge data.
Designed for:
  - Web dashboard integration (interactive TX map)
  - Dallas County Emergency Management system ingest
  - Programmatic use by third-party apps

Core endpoints:

  GET  /health                   — Service health + model metadata
  GET  /stations                 — List all TX gauges with current status
  POST /forecast                 — 6-hour forecast for a specific gauge
  POST /forecast/batch           — Multi-gauge forecast (up to 50)
  GET  /counties                 — GeoJSON county-level risk aggregation (for map)
  GET  /counties/{fips}/forecast — County-specific forecast detail
  GET  /live/{station_id}        — Fetch live USGS data + immediate forecast
  GET  /example                  — Example payload and response

Response formats:
  Standard JSON: all /forecast endpoints
  GeoJSON:       /counties and /counties/{fips}/forecast (for Leaflet maps)

Dallas County EM compatible output:
  /forecast returns `emergency_services_payload` field meeting NIEM-2.0 spec
  See /docs for full schema documentation.

Usage:
  python3 scripts/14_forecast_api.py
  Then open: http://localhost:8001/docs
"""

import bisect
import json
import math
import re
import os
import shutil
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Dict, Any

import numpy as np

# ─── Load Models ──────────────────────────────────────────────────────────────

# Env-var overrides (default to the normal "data"/"models" symlinks) exist
# solely so the test suite (tests/) can point this module at small synthetic
# fixtures instead of the real, gitignored, external-drive-backed dataset —
# a CI runner has neither the drive nor the ~170MB trained model. Runtime
# behavior is unchanged when these aren't set.
def _utcnow() -> datetime:
    """
    Naive UTC 'now'. Matches how timestamps are stored everywhere else in this
    project (script 10 writes `to_datetime(utc=True).tz_localize(None)`), and
    replaces datetime.utcnow(), which is deprecated and slated for removal.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


MODELS_DIR      = Path(os.environ.get("FLOODWATCH_MODELS_DIR", "models"))
DATA_DIR        = Path(os.environ.get("FLOODWATCH_DATA_DIR", "data"))
STAGES_FILE     = DATA_DIR / "raw/flood_stages.csv"
HORIZON_FILE    = DATA_DIR / "raw/gauge_horizon_reliability.csv"
ASOS_MAP_FILE   = DATA_DIR / "raw/precipitation/asos/_usgs_to_asos_map.csv"
UPSTREAM_FILE   = DATA_DIR / "raw/nhd/upstream_pairs.json"

SEVERITY_NAMES = {
    0: "NONE",
    1: "LOW",
    2: "MODERATE",
    3: "HIGH",
    4: "CRITICAL",
}
SEVERITY_NAMES_REVERSE = {v: k for k, v in SEVERITY_NAMES.items()}
SEVERITY_COLORS = {
    "NONE":     "#2E7D32",   # Dark green
    "LOW":      "#F9A825",   # Amber
    "MODERATE": "#EF6C00",   # Orange
    "HIGH":     "#D32F2F",   # Red
    "CRITICAL": "#4A148C",   # Deep purple
}
SEVERITY_RISK_PCT = {
    "NONE":     5,
    "LOW":      25,
    "MODERATE": 55,
    "HIGH":     80,
    "CRITICAL": 95,
}


def load_forecast_model():
    """Load XGBoost forecast model bundle."""
    pkl_path = MODELS_DIR / "forecast_model_xgb.pkl"
    if not pkl_path.exists():
        print(f"⚠️  No forecast model at {pkl_path}. Run script 13 first.")
        return None

    import joblib
    return joblib.load(pkl_path)


def load_lstm_model():
    """
    Load the trained LSTM bundle (script 13's hybrid-ensemble model) and
    reconstruct the module to load its state_dict into. Non-fatal if
    missing or if the checkpoint's shape doesn't match the current
    architecture — the API runs fine on XGBoost alone (which validates
    stronger anyway: F1 0.87 vs LSTM's ~0.58-0.60).

    Only loaded when the training summary says an LSTM was trained with the
    current model: the drive still holds a July 2026 .pt from before the
    stage recalibration and the train/serve parity fixes, and serving it
    under ?model=lstm would answer with a model nothing has validated.
    """
    pt_path = MODELS_DIR / "forecast_model_lstm.pt"
    if not pt_path.exists():
        return None
    try:
        lstm_trained = json.loads((MODELS_DIR / "forecast_training_summary.json").read_text()).get("lstm_trained")
    except (OSError, ValueError):
        lstm_trained = None
    if not lstm_trained:
        print("ℹ️  forecast_model_lstm.pt present but the training summary has lstm_trained false — not loaded.")
        return None
    try:
        import torch
        ckpt = torch.load(pt_path, map_location="cpu", weights_only=False)

        class FloodLSTM(torch.nn.Module):
            """Must match scripts/13_train_forecast_model.py's build_lstm_model exactly."""
            def __init__(self, n_features, n_horizons=6, n_classes=5, hidden_size=64, n_layers=2, dropout=0.25):
                super().__init__()
                self.n_horizons, self.n_classes = n_horizons, n_classes
                self.lstm = torch.nn.LSTM(
                    input_size=n_features, hidden_size=hidden_size, num_layers=n_layers,
                    batch_first=True, dropout=dropout if n_layers > 1 else 0, bidirectional=True,
                )
                self.norm = torch.nn.LayerNorm(hidden_size * 2)
                self.drop = torch.nn.Dropout(dropout)
                self.reg_head = torch.nn.Sequential(
                    torch.nn.Linear(hidden_size * 2, 128), torch.nn.ReLU(),
                    torch.nn.Dropout(dropout), torch.nn.Linear(128, n_horizons),
                )
                self.cls_head = torch.nn.Sequential(
                    torch.nn.Linear(hidden_size * 2, 128), torch.nn.ReLU(),
                    torch.nn.Dropout(dropout), torch.nn.Linear(128, n_horizons * n_classes),
                )

            def forward(self, x):
                lstm_out, _ = self.lstm(x)
                context = self.drop(self.norm(lstm_out[:, -1, :]))
                height_pred = self.reg_head(context)
                severity_logits = self.cls_head(context).view(-1, self.n_horizons, self.n_classes)
                return height_pred, severity_logits

        model = FloodLSTM(n_features=ckpt["n_features"])
        model.load_state_dict(ckpt["model_state"])
        model.eval()

        return {
            "model":        model,
            "scaler_mean":  np.array(ckpt["scaler_mean"], dtype=np.float32),
            "scaler_scale": np.array(ckpt["scaler_scale"], dtype=np.float32),
            "seq_cols":     ckpt["seq_cols"],
            "static_cols":  ckpt["static_cols"],
            "forecast_horizons": ckpt["forecast_horizons"],
        }
    except Exception as e:
        print(f"⚠️  Could not load LSTM model ({e}) — continuing with XGBoost only.")
        return None


def load_stages():
    """Load flood stage thresholds per station."""
    if not STAGES_FILE.exists():
        return {}
    import pandas as pd
    df = pd.read_csv(STAGES_FILE)
    # station_id was read without dtype=str, so pandas int-inferred the column
    # and dropped the leading zero (e.g. "08057000" -> "8057000"). Real USGS
    # site numbers — and the live NWIS API this service queries — need the
    # full zero-padded form, so restore it here rather than propagate the
    # bare digits to every downstream lookup and to the /stations response.
    #
    # zfill(8) alone is not enough, and the gap was live until 2026-09-21.
    # USGS site numbers are 8 OR 10 digits; a 10-digit one arrives here as 9
    # characters and zfill(8) leaves it untouched, so five gauges carried an
    # id that does not exist at USGS and returned no data forever — dark on
    # the map with nothing to explain it, including Bear Ck at Grand Prairie
    # in Dallas County, which reads 33.6 ft. This is CLAUDE.md gotcha #13:
    # scripts/11 grew iv_path() for exactly this and the API never did.
    df["station_id"] = df["station_id"].astype(str).str.strip().apply(
        lambda s: s.zfill(8) if len(s) <= 8 else s.zfill(10)
    )
    # A few stations have no county match, so the column has blank cells —
    # pandas parses those as NaN, which forces the *whole* column to float64
    # (so "48205" becomes 48205.0). NaN is also truthy in Python, so a plain
    # `if not county_code` guard elsewhere wouldn't catch it either. Route
    # through int() before str() to avoid a stringified "48205.0".
    if "county_code" in df.columns:
        df["county_code"] = df["county_code"].apply(
            lambda v: str(int(v)).zfill(5) if pd.notna(v) else ""
        )
    if "county_name" in df.columns:
        df["county_name"] = df["county_name"].fillna("").astype(str).replace("nan", "")
    return df.set_index("station_id").to_dict(orient="index")


def _usgs_site(sid) -> str:
    """
    A USGS site number as USGS expects it: 8 digits, or 10 for the longer
    sites. Upstream gauge ids arrive with their leading zero stripped
    (upstream_pairs.json), and a bare zfill(8) left "810464660" — really
    0810464660 — as a 9-digit id USGS does not recognise. Found in the live
    sweep log on 2026-10-05: three upstream gauges requested every sweep and
    never answered, so every station downstream of them was missing its
    upstream features. Gotcha #13 again, in the one place its fix missed.
    """
    s = str(sid).strip()
    return s.zfill(8) if len(s) <= 8 else s.zfill(10)


def _norm_sid(sid: str) -> str:
    """
    Leading-zero-insensitive station key.

    STAGES is keyed by zfill(8), but zfill only normalises 8-digit sites: a
    10-digit site number like 0810464660 survives in one file and not the
    other (CLAUDE.md gotcha #13, which cost five gauges two years of bogus
    thresholds). Stripping leading zeros is the one form both agree on.
    """
    s = str(sid).strip()
    return s.lstrip("0") or s


def load_horizon_reliability() -> Dict[str, dict]:
    """
    Per-gauge forecast-horizon reliability from scripts/32.

    How far ahead a gauge can be seen is a property of its watershed, not of
    the model: a creek that goes from below action stage to HIGH in two hours
    cannot be forecast six hours out from its own level history, however good
    the regressor. Profiled on pre-cutoff data only and validated out of
    sample — the flagged gauges lost 0.444 more detection at T+6h in the test
    period than unflagged ones. See docs/nws_baseline_comparison.md 5d.

    Absent file means every gauge reports UNKNOWN and nothing is capped, which
    is the pre-2026-09 behaviour.
    """
    if not HORIZON_FILE.exists():
        return {}
    import pandas as pd
    try:
        df = pd.read_csv(HORIZON_FILE, dtype={"station_id": str})
    except Exception as e:
        print(f"[horizon] could not read {HORIZON_FILE}: {e}")
        return {}
    out: Dict[str, dict] = {}
    for rec in df.to_dict(orient="records"):
        key = _norm_sid(rec.get("station_id", ""))
        if key:
            out[key] = rec
    return out


BUNDLE      = load_forecast_model()
LSTM_BUNDLE = load_lstm_model()
STAGES = load_stages()


def load_static_features() -> Dict[str, dict]:
    """
    Per-gauge constants exactly as the model was trained on them
    (scripts/50 reads them off the training dataset): the long-term height
    percentiles, mean and spread, drainage area, elevation.

    Without this file the API made them up, and the model was served inputs
    it never saw in training: hist_* from the last 48 h instead of the
    gauge's record (Piney Ck: hist_std 0.015 ft live vs 3.35 trained) and a
    drainage area of 0. On that gauge the same model forecast 161.6 ft from a
    training row and 180.5 ft live — a 20 ft rise in an hour on a quiet day.
    Missing file -> the old fallbacks, loudly.
    """
    import pandas as pd
    path = DATA_DIR / "raw" / "station_static_features.csv"
    try:
        df = pd.read_csv(path, dtype={"station_id": str})
    except (OSError, ValueError):
        print(f"[static] {path} missing — serving 48 h stand-ins for long-term station "
              f"statistics, which the model was NOT trained on (run scripts/50)")
        return {}
    out = {}
    for rec in df.to_dict("records"):
        sid = _norm_sid(rec.pop("station_id"))
        out[sid] = {k: float(v) for k, v in rec.items() if pd.notna(v)}
    return out


STATIC_FEATURES = load_static_features()


def load_datum_offsets() -> Dict[str, float]:
    """
    {station: D ft} for the gauges that report water-surface ELEVATION
    (scripts/65). The model has never seen a reading above 200 ft, so for
    these the whole input vector is re-referenced — every height-valued
    input less D, which makes the gauge read like ordinary stage — while the
    reading, the stages and every output stay in the gauge's own datum.
    v8 forecasts the change in height, so nothing downstream of the model
    needs to know. Measured before serving: on unseen time the re-referenced
    gauges forecast to 0.019 ft at T+1h (persistence 0.030) and beat
    persistence at 42 of 45. Missing file -> those gauges are refused, as
    before.
    """
    import pandas as pd
    path = DATA_DIR / "raw" / "datum_offsets.csv"
    try:
        df = pd.read_csv(path, dtype={"station_id": str})
    except (OSError, ValueError):
        print(f"[datum] {path} missing — elevation-datum gauges will be refused (run scripts/65)")
        return {}
    df = df[df["serve_shifted"].astype(bool)]
    return {_norm_sid(r.station_id): float(r.offset_ft) for r in df.itertuples()}


DATUM_OFFSETS = load_datum_offsets()

# Every model input measured in feet of water level at THIS gauge. Anything
# else — rates, ranges, depth above a stage, percentile ranks, other gauges'
# levels — is a difference or a ratio, unchanged by a constant shift.
_DATUM_HEIGHT_INPUTS = (
    ["current_height", "max_12h", "max_24h", "max_48h", "min_12h", "min_24h",
     "hist_p10", "hist_p25", "hist_p50", "hist_p75", "hist_p90", "hist_mean",
     "action_stage", "minor_stage", "moderate_stage", "major_stage"]
    + [f"height_lag_{lag}h" for lag in (1, 2, 3, 6, 12, 24, 36, 48)]
)


def datum_offset(station_id: str) -> float:
    return DATUM_OFFSETS.get(_norm_sid(station_id), 0.0)


def to_model_datum(feats: dict, station_id: str) -> dict:
    """
    The input vector as the model was trained to read this gauge: unchanged
    for ordinary gauges; for an elevation-datum gauge, every height-valued
    input less its offset, exactly as scripts/65 built its rows. An upstream
    slot holding the gauge's OWN height (scripts/12's fallback, which is what
    the training rows hold there) is shifted too; a real upstream gauge's
    reading is that gauge's own quantity and is not. A stage NWS never set
    is 0.0 as a feature (training's fillna) and stays 0.0.
    """
    D = datum_offset(station_id)
    if not D:
        return feats
    out = dict(feats)
    cur = feats.get("current_height")
    for k in _DATUM_HEIGHT_INPUTS:
        v = out.get(k)
        if v is None or (k.endswith("_stage") and v == 0.0):
            continue
        out[k] = float(v) - D
    out["log_height"] = math.log1p(max(0.0, out["current_height"]))
    for k in (1, 2, 3):
        hk = f"up{k}_height"
        if cur is not None and out.get(hk) == cur:            # own-height fallback slot
            for c in (hk, f"up{k}_max_6h", f"up{k}_max_24h"):
                if out.get(c) is not None:
                    out[c] = float(out[c]) - D
    return out


def _stages_in_domain(station_id: str, meta: dict) -> bool:
    """
    Whether /stations should list a gauge as servable, judged from its stages
    (no reading is at hand there). The lowest stage NWS actually set is
    used; a gauge with none set says nothing about its datum and is listed
    as servable. A missing action stage used to read as "reports
    water-surface elevation" — Neches Rv at Beaumont and Williamson Ck in
    Austin were labelled unsupported while being forecast every sweep.
    """
    vals = []
    for k in ("action_stage", "minor_stage", "moderate_stage", "major_stage"):
        v = meta.get(k)
        try:
            if v is not None and not math.isnan(float(v)):
                vals.append(float(v))
        except (TypeError, ValueError):
            continue
    return in_model_domain(station_id, min(vals)) if vals else True


# The narrowest action-to-major ladder NWS defines at any Texas gauge is
# 1.5 ft (data/raw/flood_stages.csv, official rows). An ESTIMATED ladder
# tighter than that is not a flood ladder at all: 21 gauges, mostly canals,
# resacas and spring-fed lakes (Resaca del Rancho Viejo spans 0.26 ft over a
# level that wanders 0.2 ft a day), where a few hundredths of a foot repainted
# the map orange or red. They keep their forecasts; they get no flood rating.
MIN_CREDIBLE_LADDER_FT = 1.5


def threshold_confidence_for(station_id: str, stages: dict) -> str:
    """"official", "estimated", or "unrated" for an estimated ladder too narrow to mean anything."""
    if stages.get("source", "default") in ("nws", "nws_spatial"):
        return "official"
    try:
        span = float(stages.get("major_stage")) - float(stages.get("action_stage"))
    except (TypeError, ValueError):
        return "estimated"
    if math.isnan(span) or span < MIN_CREDIBLE_LADDER_FT:
        return "unrated"
    return "estimated"


def in_model_domain(station_id: str, height_ft) -> bool:
    """is_within_model_domain() for this gauge, after any datum re-referencing."""
    try:
        return is_within_model_domain(float(height_ft) - datum_offset(station_id))
    except (TypeError, ValueError):
        return False


def load_upstream_layout() -> Optional[Dict[str, list]]:
    """scripts/51's record of the upstream slots training used; None (and a
    loud warning) when absent, in which case slots follow pair order."""
    import pandas as pd
    path = DATA_DIR / "raw" / "upstream_training_layout.csv"
    try:
        df = pd.read_csv(path, dtype={"station_id": str, "upstream_id": str})
    except (OSError, ValueError):
        print(f"[upstream] {path} missing — upstream slots follow pair order, which "
              f"is NOT how the model was trained at every gauge (run scripts/51)")
        return None
    out: Dict[str, list] = {}
    for rec in df.sort_values(["station_id", "slot"]).to_dict("records"):
        out.setdefault(_norm_sid(rec["station_id"]), []).append({
            "upstream_id": _usgs_site(rec["upstream_id"]),
            "travel_h": float(rec["travel_h"]),
            # learned mostly from scripts/12's own-height fallback: serve that
            "fallback": float(rec["frac_fallback"]) > 0.5,
        })
    return out


UPSTREAM_LAYOUT = load_upstream_layout()


# A flood wave upstream (docs §5q, Kerr County 2025): an official gauge in this
# gauge's upstream slots at or above ITS moderate stage and rising at least
# this much over 3 h. Measured on unseen time with scripts/47 --rules
# prob20upf6: +2 CRITICAL and +2 fast-rising floods warned an hour ahead for
# 11 extra false pages statewide; without the rise requirement, slow lowland
# rivers doubled false pages. Reported on every forecast; it pages only when
# the dispatcher is run with --upstream-wave.
UPSTREAM_WAVE_RISE_FT = 6.0
# Since 2026-10-16 the rule reads the upstream gauge's own latest level when
# the live fetch has it, not the model's 3-hour mean of it: replaying Kerr
# County 2025 through the live code (scripts/76), the mean put Hunt across
# its moderate stage an hour after the river did, an hour of Kerrville's
# warning. On unseen time (scripts/77, NWS's 336 gauges) the raw rule at a
# 10 ft rise pages exactly as often as the shipped one (577 pages, 273 false,
# 92.4% of floods >= 1 h; >= 3 h 65.1% -> 65.5%); at 6 ft it adds 6 false
# pages, hence 10. "Latest level" is the lower of the two newest readings, so
# one spiking reading cannot page. The 3-hour-mean rule remains the fallback
# when no raw upstream reading is at hand.
UPSTREAM_WAVE_RAW_RISE_FT = 10.0


def upstream_wave(station_id: str, feats: dict) -> Optional[Dict[str, Any]]:
    """
    The upstream gauge flooding hardest above this one, read from the same
    up{k}_* inputs the model gets (training's slot layout), or None. A slot
    served from this gauge's own height (layout fallback) is not an upstream
    reading and is skipped.
    """
    if not feats:
        return None
    best = None
    for k, slot in enumerate(_upstream_slots(station_id, _norm_sid(station_id).lstrip("0")), start=1):
        if slot.get("fallback") or not feats.get(f"up{k}_has_data"):
            continue
        uid = slot["upstream_id"]
        st = STAGES.get(uid) or {}
        mod = st.get("moderate_stage")
        if st.get("source") not in ("nws", "nws_spatial") or mod is None or pd_isna(mod):
            continue
        age = feats.get(f"_up{k}_age_min")
        # A dark upstream gauge says nothing about a wave now. Cut at the
        # "degraded" boundary (3 h), not "fresh" (90 min): readings normally
        # arrive up to ~an hour late, and a real wave must not be dropped for
        # one late report — a gauge frozen at its crest for a day is the case.
        if age is not None and age > _DEGRADED_MAX_MIN:
            continue
        raw_h, raw_rise = feats.get(f"_up{k}_raw_height"), feats.get(f"_up{k}_raw_rise_3h")
        if raw_h is not None and raw_rise is not None:
            h, rise, need, basis = raw_h, raw_rise, UPSTREAM_WAVE_RAW_RISE_FT, "latest readings"
        else:
            h, rise = feats.get(f"up{k}_height"), feats.get(f"up{k}_rate_3h")
            need, basis = UPSTREAM_WAVE_RISE_FT, "3-hour means"
        if h is None or rise is None or h < mod or rise < need:
            continue
        if best is None or rise > best["rise_3h_ft"]:
            best = {"upstream_id": uid, "upstream_name": st.get("station_name", ""),
                    "height_ft": round(float(h), 2), "moderate_stage_ft": float(mod),
                    "rise_3h_ft": round(float(rise), 2),
                    "basis": basis,
                    "est_travel_h": slot.get("travel_h")}
    return best


def pd_isna(v) -> bool:
    try:
        return v != v
    except Exception:
        return False


def _upstream_slots(station_id: str, lookup_id: str) -> list:
    if UPSTREAM_LAYOUT is not None:
        return UPSTREAM_LAYOUT.get(_norm_sid(station_id), [])
    return [{"upstream_id": _usgs_site(uw["upstream_id"]),
             "travel_h": float(uw.get("travel_time_h", 6)), "fallback": False}
            for uw in (UPSTREAM_PAIRS.get(lookup_id) or [])[:3]]
HORIZON_RELIABILITY = load_horizon_reliability()


def load_asos_map() -> Dict[str, str]:
    """station_id (unpadded, matching STAGES/meta convention) -> nearest ASOS ICAO."""
    if not ASOS_MAP_FILE.exists():
        return {}
    import pandas as pd
    df = pd.read_csv(ASOS_MAP_FILE, dtype={"station_id": str, "icao": str})
    df["station_id"] = df["station_id"].str.strip()
    return dict(zip(df["station_id"], df["icao"]))


def load_upstream_pairs() -> Dict[str, list]:
    """
    station_id -> list of upstream gauges. Built by script 16 from
    _station_index.csv, so keys are unpadded (e.g. "7227420") — same
    convention as flood_stages.csv before script 14's zero-padding fix, so
    callers here must normalize the zero-padded station_id first.
    """
    if not UPSTREAM_FILE.exists():
        return {}
    return json.loads(UPSTREAM_FILE.read_text())


ASOS_MAP       = load_asos_map()
UPSTREAM_PAIRS = load_upstream_pairs()


def load_shap_explainer():
    """
    Build a SHAP TreeExplainer once at startup for the T+1h severity
    classifier — the model that drives the immediate alert level.
    Building the explainer (~0.5s) is a one-time cost; explaining a
    single live reading afterward takes ~15ms, so it's cheap enough to
    run on every /live and /forecast request rather than pre-computing
    a static, request-independent importance table.
    """
    if BUNDLE is None:
        return None
    cls_model = BUNDLE.get("horizon_models_cls", {}).get(1)
    if cls_model is None:
        return None
    import shap
    return shap.TreeExplainer(cls_model)


SHAP_EXPLAINER = load_shap_explainer()


def load_height_shap_explainer():
    """
    The SHAP explainer for the T+1h HEIGHT model: under the default severity
    rule (SEVERITY_RULE == "height") the height forecast is what sets the
    severity, so it is what an explanation must be about. Its values are in
    feet of the forecast change.
    """
    if BUNDLE is None:
        return None
    reg = BUNDLE.get("horizon_models_reg", {}).get(1)
    if reg is None:
        return None
    import shap
    return shap.TreeExplainer(reg)


SHAP_HEIGHT_EXPLAINER = load_height_shap_explainer()


def _explainer_width(explainer) -> Optional[int]:
    """Input columns the explained model was trained on, or None if unknown."""
    try:
        return int(explainer.model.original_model.num_features())
    except Exception:
        try:
            return int(explainer.model.original_model.n_features_in_)
        except Exception:
            return None

TRAINING_SUMMARY = {}
summary_path = MODELS_DIR / "forecast_training_summary.json"
if summary_path.exists():
    with open(summary_path) as f:
        TRAINING_SUMMARY = json.load(f)


def _load_official_validation() -> dict:
    """
    HIGH/CRITICAL F1 at T+1h on gauges with real NWS flood stages, from the
    chronological holdout (scripts/45 --publish).

    `mean_severity_f1` averages every gauge together, including the ~434
    whose flood stages this project estimates — it is not the number to put
    in front of anyone (see docs/fallback_threshold_calibration.md §7), and
    the dashboard badge was showing exactly that. Served here so the UI can
    state a real-flood number with the population it applies to, and so it
    stays empty rather than stale if the backtest hasn't been re-run.
    """
    # Prefer the chronological holdout. scripts/20's "unseen" rows sit an
    # hour from training rows at the same gauge and read ~0.1 F1 higher than
    # forecasting truly unseen time does (v7, official CRITICAL at T+1h: 0.906
    # there, 0.809 on the holdout — docs/nws_baseline_comparison.md §5k).
    holdout = DATA_DIR / "holdout_validation.json"
    if holdout.exists():
        try:
            v = json.loads(holdout.read_text())
            h1 = v["by_horizon"]["T+1h"]
            return {
                "population": f"{v['population']}, on time after the training cutoff",
                "method":     v["method"],
                "horizon_h":  1,
                "high_f1":     h1["HIGH"]["f1"],
                "critical_f1": h1["CRITICAL"]["f1"],
                "rows":        h1["HIGH"].get("support"),
            }
        except (json.JSONDecodeError, KeyError, TypeError, OSError):
            pass

    # No scripts/20 fallback: its figures read ~0.1 F1 high (§5k), and an
    # optimistic number under a "validation" label is worse than none.
    return {}


# The dispatcher's default stream (page at a 20% chance of moderate flooding,
# official gauges, scripts/33 defaults), as scripts/47 --combined measured it
# on unseen time. This — not a classifier F1 — is what the system delivers
# to an emergency manager, so it is what the dashboard badge states.
# Since 2026-10-10 the dispatcher also pages on an upstream flood wave (§5q),
# so the shipped stream is prob20upf6. An older record without it falls back
# to the forecast-only stream, and says which one it is quoting.
ALERT_STREAM_KEYS = (
    # since 2026-10-14 the dispatcher also never pages from an hour beyond the
    # gauge's reliable horizon (§5t)
    ("live_prob20rhupf6_floor25",
     "page at a 20% chance of moderate flooding within the gauge's reliable "
     "horizon, or on a flood wave at an official gauge upstream (official-stage gauges)"),
    ("live_prob20upf6_floor25",
     "page at a 20% chance of moderate flooding, or on a flood wave at an official "
     "gauge upstream (official-stage gauges)"),
    ("live_prob20_floor25",
     "page at a 20% chance of moderate flooding (official-stage gauges)"),
)


def _load_live_operation() -> dict:
    """
    The paging stream's live figures. Measured (scripts/78: every unseen
    flood's archived readings through the live code, 2026-10-16) when that
    file is present; otherwise scripts/73's estimate (backtest lead minus
    the data delay), which undercounted: it took 1.2 h off whole-hour leads.
    """
    for name, getter in (("live_path_operation.json", lambda d: d),
                         ("usgs_latency.json", lambda d: d["live_operation"])):
        try:
            lo = getter(json.loads((DATA_DIR / name).read_text()))
            out = {k: lo[k] for k in ("delay_h", "central", "range", "method")}
            for k in ("data_age_min", "false_alarm_rate", "false_alarm_rate_estimate"):
                if k in lo:
                    out[k] = lo[k]
            return out
        except (FileNotFoundError, json.JSONDecodeError, KeyError, TypeError, OSError):
            continue
    return {}


def _load_alert_validation() -> dict:
    path = DATA_DIR / "combined_stream_live.json"
    try:
        d = json.loads(path.read_text())
        key, rule = next((k, t) for k, t in ALERT_STREAM_KEYS if k in d["combined"])
        r = d["combined"][key]
        return {
            "rule":              rule,
            "method":            "scripts/47 --combined, on time after the training cutoff",
            "floods":            r["floods"],
            "warned_1h_before":  round(r["warned_1h_before"], 3),
            "median_lead_h":     r["median_lead_h"],
            "false_alarm_rate":  round(r["far"], 3),
            "alerts_per_gauge_year": round(r["alerts_per_gauge_year"], 2),
            # The same stream as an EM would receive it live, with the newest
            # USGS reading as old as it is today (scripts/78, docs §5x; before
            # that the scripts/73 estimate, §5u). Absent file -> no live
            # figures, not zeros.
            **({"live_operation": _load_live_operation()} if _load_live_operation() else {}),
        }
    except (FileNotFoundError, json.JSONDecodeError, KeyError, TypeError, OSError,
            StopIteration):
        return {}


OFFICIAL_VALIDATION = _load_official_validation()
ALERT_VALIDATION = _load_alert_validation()


# ─── FastAPI Setup ────────────────────────────────────────────────────────────

try:
    from contextlib import asynccontextmanager
    from fastapi import FastAPI, HTTPException, Query
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, Field
    import uvicorn
except ImportError:
    import subprocess
    subprocess.run([sys.executable, "-m", "pip", "install",
                    "fastapi", "uvicorn[standard]", "-q", "--break-system-packages"])
    from contextlib import asynccontextmanager
    from fastapi import FastAPI, HTTPException, Query
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, Field
    import uvicorn


@asynccontextmanager
async def _lifespan(app: "FastAPI"):
    # Deferred to a module-global function defined later in this file (near
    # the statewide cache section) — Python resolves names inside a function
    # body at CALL time, not def time, so this works fine even though
    # _run_startup_tasks doesn't exist yet at this point in the file.
    _run_startup_tasks()
    yield


app = FastAPI(
    title="Texas Flood Forecast API",
    description=(
        "Real-time 6-hour flood severity forecasts for Texas stream gauges.\n\n"
        "Built on USGS instantaneous gauge data and trained on 5 years of "
        "historical readings. Outputs 5-class severity (NONE → CRITICAL), "
        "predicted depth (feet), and model confidence per hour.\n\n"
        "**Data source**: USGS National Water Information System (NWIS)\n"
        "**Coverage**: Active Texas stream gauges\n"
        "**Forecast window**: T+1h through T+6h\n\n"
        "For Dallas County Emergency Management API integration, "
        "see the `emergency_services_payload` field in /forecast responses."
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=_lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Per-client rate limit ───────────────────────────────────────────────────
# The API has no login (a public dashboard is the point), and some endpoints
# recompute live: /live fetches USGS, /counties/{fips}/forecast forecasts a
# whole county, /forecast/batch runs 50 forecasts with SHAP. On a 1 GB server
# a loop against those starves the statewide sweep and the dispatcher — the
# paging — and can get the server's address throttled by USGS (deploy
# review, 2026-10-18). Requests from this machine (the dispatcher, scripts/49)
# are never limited; behind Caddy the client is X-Forwarded-For's first hop.
RATE_LIMIT_PER_MIN = int(os.environ.get("FLOODWATCH_RATE_LIMIT_PER_MIN", "120"))
RATE_LIMIT_HEAVY_PER_MIN = int(os.environ.get("FLOODWATCH_RATE_LIMIT_HEAVY_PER_MIN", "20"))
_RATE: Dict[tuple, list] = {}
_RATE_LOCK = threading.Lock()
_LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}


def _client_key(request) -> Optional[str]:
    peer = request.client.host if request.client else ""
    xff = request.headers.get("x-forwarded-for", "")
    if peer in _LOOPBACK:
        key = xff.split(",")[0].strip()
        if not key:
            return None                                # local, unproxied: exempt
    else:
        key = peer
    if ":" in key:
        # IPv6: one subscriber holds a /64, so key on it — per address, they
        # could rotate past the limit or flood the table (regression review)
        try:
            import ipaddress
            key = str(ipaddress.ip_network(f"{key}/64", strict=False))
        except ValueError:
            pass
    return key


def _is_heavy(path: str, method: str) -> bool:
    return (path.startswith("/live/") or method == "POST"
            or (path.startswith("/counties/") and path.endswith("/forecast")))


def _rate_ok(key: str, heavy: bool, now: float) -> bool:
    with _RATE_LOCK:
        if len(_RATE) > 20000:
            _RATE.clear()                              # bounded; a reset only loosens limits
        ok = True
        for bucket, limit in ((("all", key), RATE_LIMIT_PER_MIN),) + (
                ((("heavy", key), RATE_LIMIT_HEAVY_PER_MIN),) if heavy else ()):
            hits = [t for t in _RATE.get(bucket, []) if now - t < 60]
            if len(hits) >= limit:
                ok = False
            if hits:
                _RATE[bucket] = hits
            else:
                _RATE.pop(bucket, None)
        if ok:
            _RATE.setdefault(("all", key), []).append(now)
            if heavy:
                _RATE.setdefault(("heavy", key), []).append(now)
        return ok


@app.middleware("http")
async def _rate_limit(request, call_next):
    key = _client_key(request)
    path = request.url.path
    if path.startswith("/app") or path in ("/favicon.ico", "/robots.txt"):
        key = None             # the dashboard's own files: cheap, and an office shares one address
    if key and RATE_LIMIT_PER_MIN > 0 and not _rate_ok(
            key, _is_heavy(request.url.path, request.method), time.time()):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "rate limit: too many requests from this address, "
                                       "retry in a minute"}, status_code=429,
                            headers={"Retry-After": "60"})
    response = await call_next(request)
    if path.startswith("/app"):
        # Without this a browser caches index.html by heuristic and, after an
        # update, keeps loading the old dashboard (22 Oct 2026: Chrome served
        # a bundle from before that morning's fix). The page is revalidated
        # every time; the hashed bundles it names never change.
        response.headers["Cache-Control"] = ("public, max-age=31536000, immutable"
                                             if path.startswith("/app/static/") and response.status_code == 200
                                             else "no-cache")
    return response

# The dashboard, served from this same process when its production build is
# present (scripts/48 builds it). One origin, one port, one thing to host:
# an EM opening /app/ gets the map without a second server or any CORS. In
# development the dashboard still runs separately on :3000, and without a
# build this mounts nothing.
WEB_BUILD_DIR = Path(os.environ.get("FLOODWATCH_WEB_DIR", "web/build"))
if (WEB_BUILD_DIR / "index.html").exists():
    from fastapi.staticfiles import StaticFiles
    app.mount("/app", StaticFiles(directory=str(WEB_BUILD_DIR), html=True), name="dashboard")


# ─── Request / Response Schemas ───────────────────────────────────────────────

class GaugeReading(BaseModel):
    """Current gauge reading at a single USGS station."""
    station_id:          str   = Field(..., description="USGS station ID (8 digits, e.g. '08158000')")
    # Ceiling was 600, which 500s on every gauge reporting water-surface
    # ELEVATION rather than stage above a local datum. Texas has 41 of those
    # (Guadalupe Rv abv Kerrville sits at 1621 ft, Cowhouse Ck at 835), and
    # the API publishes flood stages for all of them, so it was advertising
    # gauges it could not serve. 2000 ft clears every Texas gauge while still
    # rejecting the garbage this bound exists to reject.
    current_height_ft:   float = Field(..., ge=-5.0, le=2000.0,
                                       description="Current gage height (feet above datum)")
    rate_1h:             Optional[float] = Field(None, description="Height change in last 1h (ft/hr)")
    rate_3h:             Optional[float] = Field(None, description="Height change in last 3h (ft)")
    rate_6h:             Optional[float] = Field(None, description="Height change in last 6h (ft)")
    rate_24h:            Optional[float] = Field(None, description="Height change in last 24h (ft)")
    max_height_24h:      Optional[float] = Field(None, description="Max gage height in last 24h (ft)")
    frac_above_action_48h: Optional[float] = Field(None, ge=0.0, le=1.0,
                                                    description="Fraction of last 48h spent above action stage")
    latitude:            Optional[float] = Field(None, ge=25.0, le=37.0)
    longitude:           Optional[float] = Field(None, ge=-107.0, le=-93.0)
    timestamp:           Optional[str]   = Field(None, description="ISO8601 timestamp of reading (UTC)")

    model_config = {
        "json_schema_extra": {
            "example": {
                "station_id":        "08158000",
                "current_height_ft": 18.5,
                "rate_1h":           2.3,
                "rate_3h":           5.8,
                "rate_6h":           9.1,
                "rate_24h":          12.0,
                "max_height_24h":    19.2,
                "frac_above_action_48h": 0.35,
                "latitude":          30.29,
                "longitude":         -97.73,
                "timestamp":         "2024-09-01T06:00:00Z",
            }
        }
    }


class HourlyForecast(BaseModel):
    """Forecast for one specific hour ahead."""
    horizon_hours:     int
    valid_time:        str         # ISO8601 UTC time this forecast is valid for
    severity:          str         # NONE / LOW / MODERATE / HIGH / CRITICAL
    severity_code:     int         # 0–4
    severity_color:    str         # Hex color for UI
    predicted_height_ft: float
    depth_above_action_ft: float   # Negative = below action stage (no flood)
    risk_pct:          float       # 0–100: chance of reaching the moderate flood
                                    # stage this hour (= flood_probability.moderate);
                                    # a fixed per-severity value only where risk_basis
                                    # says so (no moderate stage, or the heuristic)
    risk_basis:        str = "severity_class"   # "flood_probability" | "severity_class"
    confidence_pct:    float       # 0–100 model confidence
    confidence_interval_ft: dict   # {"low": x, "high": y, "adjusted": bool} 80% CI for height
    flood_probability: Optional[Dict[str, Optional[float]]] = None  # P(height >= the
                                    # moderate / major stage) this hour, from the calibrated
                                    # height forecast; null where NWS defines no such stage.
                                    # The dispatcher pages on these (scripts/33).
    classifier_severity: Optional[str] = None  # the severity classifier's own call — a
                                    # second opinion, shown even when it does not set severity
    severity_source:   str         # "height-forecast" (the flood class of the forecast height)
                                    # | "classifier-escalated" (hybrid rule: the classifier called
                                    # HIGH+ above it) | "classifier" | "threshold-escalated" (the
                                    # pre-v8 max() rule). The latter means
                                    # the classifier called it milder than the station's own
                                    # flood stages say the predicted height is, and the more
                                    # severe reading won — see run_forecast().
    interpretation:    str         # Human-readable explanation
    horizon_reliability: Dict[str, Any] = {}  # can this gauge be seen this far ahead?
                                    # status OK / LIMITED / UNKNOWN + lead_frac, from
                                    # scripts/32. LIMITED caps confidence_pct above —
                                    # see horizon_reliability() and docs 5d.


class ForecastResponse(BaseModel):
    """Complete 6-hour forecast for one gauge station."""
    station_id:          str
    station_name:        Optional[str]
    latitude:            Optional[float]
    longitude:           Optional[float]
    forecast_issued_utc: str
    current_height_ft:   float
    current_severity:    str
    alert_level:         str         # NORMAL / WATCH / WARNING / EMERGENCY, or NOT_RATED
                                     # (threshold_confidence "unrated")
    action_stage_ft:     Optional[float]
    minor_stage_ft:      Optional[float]
    moderate_stage_ft:   Optional[float]
    major_stage_ft:      Optional[float]
    hourly_forecast:     List[HourlyForecast]
    peak_severity:       str         # Worst severity in the 6h window
    peak_hour:           int         # Hour at which peak occurs
    peak_height_ft:      float
    model_name:          str
    shap_top_features:   Optional[List[Dict[str, Any]]]
    threshold_source:    str   # nws / nws_spatial / calibrated / calibrated_recent / default /
                                # default_degenerate_quantile — see scripts/11
    threshold_confidence: str  # "official" (real NWS AHPS stage), "unrated" (an estimated
                                # ladder narrower than any NWS ladder in Texas — see
                                # threshold_confidence_for) or "estimated" (no official
                                # threshold exists for this gauge; estimated from its own reading
                                # history, calibrated against NWS gauges). Tested against real
                                # stages at NWS gauges (scripts/26), estimates catch ~6 in 10
                                # real HIGH+ hours and ~1 in 4 of their HIGH+ calls is right —
                                # wrong in both directions, so surfaced explicitly and never
                                # to be mistaken for an NWS-grade alert.
    data_quality:        Dict[str, Any]  # gauge freshness/outage — see assess_data_quality().
                                          # status is NOT_ASSESSED for caller-supplied readings
                                          # (POST /forecast), which are not required to be live.
    max_reliable_horizon_h: Optional[int] = None  # furthest horizon at least half this
                                    # gauge's past floods gave notice for; None = unknown.
                                    # 0 means even T+1h is not supported by its history.
    upstream_wave: Optional[Dict[str, Any]] = None  # an official gauge upstream in
                                    # moderate flooding and rising fast (§5q); see
                                    # upstream_wave(). Informational unless the
                                    # dispatcher runs with --upstream-wave.
    emergency_services_payload: Dict[str, Any]  # Dallas County EM compatible


class BatchForecastRequest(BaseModel):
    # Deliberately NOT List[GaugeReading]: with a strict typed list, FastAPI/
    # pydantic rejects the ENTIRE request with a 422 the moment any single
    # reading fails GaugeReading's field constraints (e.g. one out-of-range
    # height) — before the handler, and its per-reading try/except meant to
    # protect "one bad station," ever runs. Readings are validated into
    # GaugeReading individually inside forecast_batch() instead, so one
    # malformed reading is skipped (and reported in `errors`) rather than
    # taking down an otherwise-valid 49-station batch.
    readings: List[Dict[str, Any]]
    max_stations: int = Field(50, ge=1, le=50)


class BatchForecastResponse(BaseModel):
    forecasts: List[ForecastResponse]
    count: int
    alert_summary: Dict[str, int]   # {NONE: n, LOW: n, ...}
    errors: List[Dict[str, str]] = []  # [{"station_id": ..., "error": ...}] for skipped readings


# ─── Feature Engineering ──────────────────────────────────────────────────────

def _feat(stage: Optional[float]) -> float:
    """A stage as a model input. Training (scripts/12 -> 13) left a stage NWS
    never defined as NaN and then fillna(0)'d every feature, so a missing
    stage must reach the model as 0.0 — not the generic 15/20 ft this API
    used to substitute, which also made it a live CRITICAL (see below)."""
    return 0.0 if stage is None else float(stage)


def _get_stage(station_id: str, key: str, fallback: float = None) -> Optional[float]:
    """
    A station's flood stage, or None where none is defined.

    No generic fallback. Five official NWS gauges define only action and
    minor stages (Cedar Bayou nr Crosby, Clear Ck at Mykawa, Luce Bayou,
    Village Ck at Everman, Middle Wichita nr Guthrie). This used to fill the
    gaps with 15/20 ft, giving Cedar Bayou a ladder of action 50.4, minor
    53.4, moderate 15, major 20 — so an ordinary 36.8 ft read CRITICAL, and
    the dispatcher paged three of them as CRITICAL floods every six hours
    through the first overnight soak. A category NWS has not defined cannot
    be reached; height_to_severity_code already skips None.
    """
    """Get a flood stage value for a station."""
    stages = STAGES.get(station_id, {})
    val = stages.get(key)
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return fallback
    return float(val)


def _assign_region_flags(lat: float, lon: float) -> dict:
    return {
        "region_south":   int(lat < 29.5),
        "region_west":    int(lon < -100),
        "region_north":   int(lat > 33),
        "region_east":    int(lon > -97 and lat < 31),
        "region_central": int(29.5 <= lat <= 33 and -100 <= lon <= -97),
        "coastal_flag":   int(lat < 29.5),
        "hill_country_flag": int(29.5 <= lat <= 31.5 and -100 <= lon <= -98),
    }


def build_forecast_features(reading: GaugeReading) -> dict:
    """
    Build the full feature vector for inference.
    Mirrors scripts/12_build_forecast_dataset.py — keep in sync.
    """
    sid  = reading.station_id
    h    = reading.current_height_ft
    lat  = reading.latitude  or 30.0
    lon  = reading.longitude or -97.0
    ts   = _utcnow()

    if reading.timestamp:
        try:
            ts = datetime.fromisoformat(reading.timestamp.replace("Z", "+00:00"))
        except ValueError:
            pass

    doy   = ts.timetuple().tm_yday
    month = ts.month
    hour  = ts.hour

    rate_1h  = reading.rate_1h  or 0.0
    rate_3h  = reading.rate_3h  or 0.0
    rate_6h  = reading.rate_6h  or 0.0
    rate_24h = reading.rate_24h or 0.0
    max_24h  = reading.max_height_24h or h
    frac_above = reading.frac_above_action_48h or 0.0

    # Stage thresholds
    action   = _get_stage(sid, "action_stage")
    minor    = _get_stage(sid, "minor_stage")
    moderate = _get_stage(sid, "moderate_stage")
    major    = _get_stage(sid, "major_stage")

    depth_above_action = h - action if action is not None else 0.0
    pct_rank = (h - (action * 0.6)) / max((major - action * 0.6), 0.001) if major and action else 0.5
    pct_rank = float(np.clip(pct_rank, 0.0, 1.0))

    # Static station info: the training constants (scripts/50) over the
    # stages file
    stage_meta = {**STAGES.get(sid, {}), **STATIC_FEATURES.get(_norm_sid(sid), {})}
    drain_area = float(stage_meta.get("drainage_area_sq_mi") or 0)

    feats = {
        # Current state
        "current_height":    h,
        "log_height":        math.log1p(max(0, h)),
        "depth_above_action": depth_above_action,
        "pct_rank":          pct_rank,

        # Rates of change
        "rate_1h":   rate_1h,
        "rate_3h":   rate_3h,
        "rate_6h":   rate_6h,
        "rate_12h":  rate_6h * 2,   # Approximation when not provided
        "rate_24h":  rate_24h,
        "accel_1h":  rate_1h - (rate_3h / 3 if rate_3h else 0),

        # Recent extremes
        "max_12h":   max_24h,
        "max_24h":   max_24h,
        "max_48h":   max_24h,
        "min_12h":   h - abs(rate_12h if (rate_12h := rate_6h * 2) else 0),
        "min_24h":   h - abs(rate_24h or 0),
        "range_24h": abs(rate_24h or 0),

        # Antecedent
        "frac_above_action_48h": frac_above,
        "rising": float((rate_3h or 0) > 0),

        # Temporal
        "hour":          hour,
        "month":         month,
        "year":          ts.year,
        "doy":           doy,
        "month_sin":     math.sin(2 * math.pi * month / 12),
        "month_cos":     math.cos(2 * math.pi * month / 12),
        "hour_sin":      math.sin(2 * math.pi * hour / 24),
        "hour_cos":      math.cos(2 * math.pi * hour / 24),
        "doy_sin":       math.sin(2 * math.pi * doy / 366),
        "doy_cos":       math.cos(2 * math.pi * doy / 366),
        "hurricane_season":    int(month in [6, 7, 8, 9, 10]),
        "spring_flood_season": int(month in [3, 4, 5]),

        # Station static
        "latitude":           lat,
        "longitude":          lon,
        "drainage_area_sq_mi": drain_area,
        "log_drain_area":     math.log1p(drain_area),
        "elevation_ft":       stage_meta.get("elevation_ft", 500.0) or 500.0,
        **_assign_region_flags(lat, lon),

        # Stage thresholds
        "action_stage":   _feat(action),
        "minor_stage":    _feat(minor),
        "moderate_stage": _feat(moderate),
        "major_stage":    _feat(major),

        # Historical baseline (from stages file or defaults)
        "hist_p10":   stage_meta.get("hist_p10",  h * 0.5),
        "hist_p25":   stage_meta.get("hist_p25",  h * 0.7),
        "hist_p50":   stage_meta.get("hist_p50",  h * 0.9),
        "hist_p75":   stage_meta.get("hist_p75",  h * 1.1),
        "hist_p90":   stage_meta.get("hist_p90",  h * 1.3),
        "hist_mean":  stage_meta.get("hist_mean", h),
        "hist_std":   stage_meta.get("hist_std",  h * 0.3),

        # Lagged heights (approximate from rates when not provided)
        "height_lag_1h":  h - (rate_1h or 0),
        "height_lag_2h":  h - (rate_1h or 0) * 2,
        "height_lag_3h":  h - (rate_3h or 0),
        "height_lag_6h":  h - (rate_6h or 0),
        "height_lag_12h": h - (rate_6h or 0) * 2,
        "height_lag_24h": h - (rate_24h or 0),
        "height_lag_36h": h - (rate_24h or 0) * 1.5,
        "height_lag_48h": h - (rate_24h or 0) * 2,
    }

    feats.update(_live_precip_and_upstream_features(
        sid, h, rate_3h, max_24h, max_24h, action,
    ))

    return feats


# How severity and confidence are produced (2026-10-07, docs §5p).
#   hybrid  (default) severity = the flood class of the forecast height,
#           which the severity classifier may raise when IT calls HIGH or
#           worse; confidence = the height forecast's probability of the
#           class, or the classifier's when the classifier set the call.
#   height  the height class alone, with its class probability — less than
#           half the false alarms (20.4% vs 46.8%), less lead than hybrid.
#   max     the pre-v8 rule: max(classifier, height class), classifier
#           confidence.
# Through the dispatcher on unseen time (scripts/47 --combined, NWS's 336
# gauges): hybrid warns 90.8% of floods >= 1 h ahead (max: 79.6%), 85% of
# CRITICAL floods (72%) and 55% of fast-rising ones (30%), at 49.7% false
# alarms (46.8%). Choosing hybrid over height is a policy trade of alert
# fatigue for lead time, left to the operator.
# Default "height" once paging moved to flood probability (scripts/33
# --alert-on probability): the map and panel show the most likely outcome,
# and each hour's flood_probability says how likely worse is — the page is
# driven by that probability, not by the displayed class.
SEVERITY_RULE = os.environ.get("FLOODWATCH_SEVERITY_RULE", "height").strip().lower()
_Z90 = 1.2815515655446004


def choose_severity(rule: str, cls_code, thr_code: int):
    """
    (reported severity code, escalated?) under a severity rule.

      height  the forecast height's class; never escalated
      hybrid  the height's class, unless the classifier calls HIGH+ above
              it — then the classifier's call, marked escalated
      max     max(classifier, height class); escalated when the height
              class is the higher of the two (the pre-v8 meaning)
    """
    if rule in ("height", "hybrid"):
        if rule == "hybrid" and cls_code is not None and cls_code >= 3 and cls_code > thr_code:
            return cls_code, True
        return thr_code, False
    if cls_code is None:
        return thr_code, False
    code = max(cls_code, thr_code)
    return code, code > cls_code


def _height_class_probability(pred: float, lo: float, hi: float, stages: list, code: int) -> float:
    """scripts/13 class_probability() for one forecast: P(height in class
    `code`'s stage band) under a normal fitted to the forecast and its
    q10/q90. A stage NWS never defined is unreachable."""
    edges = [-math.inf]
    run = -math.inf
    for v in stages:
        v = math.inf if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)
        run = max(run, v)
        edges.append(run)
    edges.append(math.inf)
    sigma = max(abs(hi - lo) / (2 * _Z90), 0.01)

    def cdf(x):
        if x == math.inf:
            return 1.0
        if x == -math.inf:
            return 0.0
        return 0.5 * (1 + math.erf((x - pred) / (sigma * math.sqrt(2))))
    return max(0.0, cdf(edges[code + 1]) - cdf(edges[code]))


def _exceedance(pred: float, lo: float, hi: float, stage) -> Optional[float]:
    """P(height >= stage) under the same normal as _height_class_probability;
    None for a stage NWS never defined (there is nothing to exceed)."""
    if stage is None or (isinstance(stage, float) and math.isnan(stage)):
        return None
    sigma = max(abs(hi - lo) / (2 * _Z90), 0.01)
    return 0.5 * (1 - math.erf((float(stage) - pred) / (sigma * math.sqrt(2))))


def _height_inputs(X_sc: np.ndarray, feats: dict, station_id: str) -> np.ndarray:
    """
    What the height models read: the scaled features, plus — for a bundle
    trained with them (v9+, scripts/61) — upstream gauges read against their
    own flood stages, built exactly as scripts/13 upstream_relative_inputs()
    builds them offline. A bundle without them gets X_sc unchanged.
    """
    if not (BUNDLE or {}).get("height_extra_inputs"):
        return X_sc
    train_mod = _train_module()
    extra = train_mod.height_extra(BUNDLE, dict(feats), station_id)
    return np.hstack([X_sc.astype(np.float32), extra])


_TRAIN_MODULE = None


def _train_module():
    """scripts/13, imported once and only when a bundle needs it."""
    global _TRAIN_MODULE
    if _TRAIN_MODULE is None:
        from importlib import import_module
        sys.path.insert(0, str(Path(__file__).parent))
        _TRAIN_MODULE = import_module("13_train_forecast_model")
    return _TRAIN_MODULE


def _bundle_height(model, X_sc, current: float, datum_offset_ft: float = 0.0) -> float:
    """A height model's output as an absolute height in feet — the API's
    copy of scripts/13 predict_height(), which every offline script uses.

    `current` is the reading in the gauge's own datum. A delta bundle adds
    the forecast change to it, so a re-referenced gauge (to_model_datum)
    needs nothing more; an absolute bundle forecasts in the re-referenced
    frame, so the offset goes back on."""
    pred = float(model.predict(X_sc)[0])
    if (BUNDLE or {}).get("height_target", "absolute") == "delta":
        pred += float(current)
    else:
        pred += float(datum_offset_ft)
    return pred


def reported_probability(probs: np.ndarray, horizon: int, code: int) -> float:
    """
    The probability to state for severity `code` — something an emergency
    manager can read as a probability.

    From v7 the severity classifier is trained with inverse-frequency class
    weights, which is what buys its HIGH/CRITICAL recall and which also
    inflates the probabilities confidence_pct is read from: measured on
    unseen time, v7 stated 0.82 on HIGH+ calls that were right 0.73 of the
    time at T+1h, and LOW/MODERATE calls at T+6h stated 0.81 for 0.58.
    scripts/46 fits a partial prior-shift correction (p ∝ q · m^alpha) per
    horizon, with separate exponents for HIGH+ and lower calls because the
    two are distorted differently, and stores it in the bundle. Only the
    stated number changes: the call itself stays cls.predict(), the weighted
    model's decision.

    A bundle without the key (v6 and earlier, unweighted) is read raw.
    """
    if code >= len(probs):
        return float("nan")
    corr = (BUNDLE or {}).get("class_prior_correction")
    if not corr:
        return float(probs[code])
    m = corr["multiplier"].get(horizon)
    alpha = corr["alpha"].get(horizon)
    if m is None or alpha is None:
        return float(probs[code])
    a = alpha["high"] if code >= 3 else alpha["low"]
    p = probs * np.power(np.maximum(np.asarray(m, dtype=float)[: len(probs)], 1e-12), a)
    s = p.sum()
    return float(p[code] / s) if s > 0 else float(probs[code])


def height_to_severity_code(height: float, stages: dict) -> int:
    major    = stages.get("major_stage")
    moderate = stages.get("moderate_stage")
    minor    = stages.get("minor_stage")
    action   = stages.get("action_stage")

    # `is not None`, not truthiness. A stage of exactly 0.0 is a real stage
    # (a gauge whose datum sits at zero), and `if major` would skip it —
    # silently disagreeing with web/src/utils/interpolateSeverity.js, which
    # checks `!= null`. No station has a 0.0 stage today, so this changes no
    # current output; it removes a latent split between the two
    # implementations that tests/test_severity_parity.py now guards.
    if major    is not None and height >= major:    return 4
    if moderate is not None and height >= moderate: return 3
    if minor    is not None and height >= minor:    return 2
    if action   is not None and height >= action:   return 1
    return 0


def alert_level(peak_severity: str) -> str:
    mapping = {
        "NONE":     "NORMAL",
        "LOW":      "WATCH",
        "MODERATE": "WARNING",
        "HIGH":     "WARNING",
        "CRITICAL": "EMERGENCY",
    }
    return mapping.get(peak_severity, "NORMAL")


def predict_lstm(feats: dict) -> Optional[Dict[int, Dict[str, float]]]:
    """
    Run the LSTM bundle for one reading. Returns {horizon: {height, sev_code}}
    or None if the LSTM isn't loaded. Mirrors scripts/13_train_forecast_model.py's
    prepare_sequences exactly: seq_cols + static_cols (in that order) hstacked
    into one flat vector, standardized with the LSTM's own saved scaler (a
    different fit than the XGBoost bundle's), then fed in as a length-1
    "sequence" — despite the name, this LSTM sees one timestep of the full
    concatenated feature vector, not a genuine 48-step time series.
    """
    if LSTM_BUNDLE is None:
        return None
    try:
        import torch
        seq_cols    = LSTM_BUNDLE["seq_cols"]
        static_cols = LSTM_BUNDLE["static_cols"]
        x = np.array([[feats.get(c, 0.0) or 0.0 for c in seq_cols + static_cols]], dtype=np.float32)
        x = (x - LSTM_BUNDLE["scaler_mean"]) / LSTM_BUNDLE["scaler_scale"]
        x_t = torch.FloatTensor(x).unsqueeze(1)  # (batch=1, seq_len=1, features)

        with torch.no_grad():
            height_pred, severity_logits = LSTM_BUNDLE["model"](x_t)

        heights   = height_pred.numpy()[0]                       # (n_horizons,)
        sev_codes = severity_logits.argmax(dim=-1).numpy()[0]     # (n_horizons,)

        return {
            h: {"height": float(heights[i]), "sev_code": int(sev_codes[i])}
            for i, h in enumerate(LSTM_BUNDLE["forecast_horizons"])
        }
    except Exception:
        return None


# ─── Prediction ───────────────────────────────────────────────────────────────

def _describe_model_used(bundle, model_choice: str, lstm_preds) -> str:
    if bundle is None:
        return "heuristic"
    if model_choice not in ("lstm", "ensemble"):
        return bundle["model_type"]
    if lstm_preds is None:
        return f"{bundle['model_type']} (LSTM unavailable, requested {model_choice})"
    return "LSTM" if model_choice == "lstm" else f"{bundle['model_type']} + LSTM ensemble"


# Below this share of a gauge's historical floods giving h hours of notice,
# a T+{h}h forecast there is not something to report at full confidence.
HORIZON_RELIABLE_AT = 0.5


# scripts/12 nulls any reading whose absolute value exceeds 200 ft, on the
# grounds that a gauge reporting water-surface ELEVATION rather than stage
# above a local datum is a different quantity. Whatever the merits, the
# consequence is that the model has never seen a height above this, and
# XGBoost does not extrapolate — asked about a gauge sitting at 762 ft it
# predicts 199 ft, at 93% confidence, and calls it NONE. A confidently wrong
# "no flooding" is the worst output this system can produce, so inputs outside
# the trained domain are refused rather than answered.
MODEL_MAX_TRAINED_HEIGHT_FT = 200.0


def is_within_model_domain(height_ft: float) -> bool:
    """Whether the model was trained on gauges that read like this one."""
    try:
        return abs(float(height_ft)) <= MODEL_MAX_TRAINED_HEIGHT_FT
    except (TypeError, ValueError):
        return False


def horizon_reliability(station_id: str, horizon_h: int) -> Dict[str, Any]:
    """
    Whether this gauge can support a forecast this far ahead, and how hard to
    cap confidence if not.

    `lead_frac` is the share of the gauge's historical HIGH onsets that were
    still below action stage `horizon_h` hours earlier — i.e. the share a
    forecast at this horizon had any chance of anticipating. At White Rk Ck in
    Dallas it is 0.00 at 6h: every past flood there arrived inside six hours,
    so a confident 6-hour severity call is a claim the watershed cannot back.

    UNKNOWN (too few past floods to profile) caps nothing. Saying "we don't
    know" by quietly degrading confidence would be its own kind of dishonesty.
    """
    rec = HORIZON_RELIABILITY.get(_norm_sid(station_id))
    unknown = {
        "status": "UNKNOWN",
        "lead_frac": None,
        "profile_source": None,
        "confidence_ceiling_pct": None,
        "note": "Not enough past floods at this gauge to judge how far ahead "
                "it can be forecast.",
    }
    if not rec:
        return unknown
    try:
        n_onsets = float(rec.get("n_onsets") or 0)
        frac = rec.get(f"lead_frac_{horizon_h}h")
        frac = None if frac is None or frac != frac else float(frac)   # NaN-safe
    except (TypeError, ValueError):
        return unknown

    # Whether the profile is trustworthy, not whether THIS gauge flooded often.
    # scripts/32 fills under-sampled gauges from nearby well-sampled ones,
    # because how fast a river rises is largely a basin property. Gating on
    # n_onsets alone rejected exactly those: the Blanco at Wimberley has 2 own
    # onsets and is the fastest, most lethal gauge in this project (docs 5e),
    # so the borrowed profile is the whole point. `profile_source` is absent
    # from pre-2026-09-22 files, hence the n_onsets fallback.
    source = str(rec.get("profile_source") or "").strip().lower()
    trustworthy = (source in ("own", "neighbours")) if source else (n_onsets >= 3)
    if frac is None or not trustworthy:
        return unknown

    borrowed = source == "neighbours"
    provenance = (" Estimated from nearby gauges — this one has flooded too "
                  "rarely to profile on its own." if borrowed else "")

    if frac >= HORIZON_RELIABLE_AT:
        return {
            "status": "OK",
            "lead_frac": round(frac, 3),
            "profile_source": source or "own",
            "confidence_ceiling_pct": None,
            "note": f"{frac:.0%} of past floods here gave at least "
                    f"{horizon_h}h of warning.{provenance}",
        }
    # Scale the ceiling with how little warning the gauge actually gives:
    # lead_frac 0.00 -> 30%, 0.49 -> ~69%.
    ceiling = round(30.0 + 80.0 * frac, 1)
    return {
        "status": "LIMITED",
        "lead_frac": round(frac, 3),
        "profile_source": source or "own",
        "confidence_ceiling_pct": ceiling,
        "note": f"Only {frac:.0%} of past floods here gave {horizon_h}h of "
                f"warning; this river typically rises faster than that, so a "
                f"{horizon_h}-hour forecast can miss it entirely.{provenance}",
    }


def _max_reliable_horizon(station_id: str) -> Optional[int]:
    """Furthest horizon at least half this gauge's past floods gave notice for."""
    rec = HORIZON_RELIABILITY.get(_norm_sid(station_id))
    if not rec:
        return None
    v = rec.get("max_reliable_horizon")
    try:
        if v is None or v != v:      # NaN
            return None
        return int(v)
    except (TypeError, ValueError):
        return None


def run_forecast(
    reading: GaugeReading,
    prebuilt_feats: Optional[dict] = None,
    model_choice: str = "xgboost",
    include_shap: bool = True,
    data_quality: Optional[Dict[str, Any]] = None,
) -> ForecastResponse:
    """
    Execute a 6-hour forecast for one gauge reading.

    `data_quality` comes from assess_data_quality() and is passed only by the
    endpoints that fetched the reading live themselves. When present and
    degraded, it caps per-hour confidence — a forecast built on a stale or
    dead gauge must not report the same confidence as one built on a gauge
    reporting normally.
    """
    now = _utcnow()
    if not in_model_domain(reading.station_id, reading.current_height_ft):
        # 41 Texas gauges report elevation (Guadalupe Rv abv Kerrville reads
        # ~1621 ft). They are excluded from the training set by scripts/12, so
        # the model has no basis for them at all.
        raise HTTPException(
            status_code=422,
            detail=(
                f"Gauge reads {reading.current_height_ft:.1f} ft, outside the "
                f"model's trained range (|height| <= "
                f"{MODEL_MAX_TRAINED_HEIGHT_FT:.0f} ft). This gauge reports "
                f"water-surface elevation rather than stage above a local "
                f"datum, and is excluded from the training set, so no forecast "
                f"is produced. Serving one would mean extrapolating far outside "
                f"the model's domain and reporting it confidently."
            ),
        )
    if data_quality is None:
        data_quality = {
            "status": "NOT_ASSESSED",
            "summary": "Reading was supplied by the caller, not fetched live; "
                       "gauge freshness not evaluated.",
            "gauge_dark_while_rising": False,
            "confidence_ceiling_pct": None,
        }
    conf_ceiling = data_quality.get("confidence_ceiling_pct")

    # Stage thresholds for this station
    sid    = reading.station_id
    stages = STAGES.get(sid, {})
    action   = _get_stage(sid, "action_stage")
    minor    = _get_stage(sid, "minor_stage")
    moderate = _get_stage(sid, "moderate_stage")
    major    = _get_stage(sid, "major_stage")

    # Current severity
    cur_sev_code = height_to_severity_code(reading.current_height_ft, {
        "action_stage": action, "minor_stage": minor,
        "moderate_stage": moderate, "major_stage": major,
    })
    cur_sev = SEVERITY_NAMES[cur_sev_code]

    # T+h means h hours after the newest READING, which is what the model was
    # trained to forecast — not h hours after now. Live, USGS readings arrive
    # about an hour after they are taken (scripts/73: median age 71 min at a
    # sweep), so stamping valid times from the clock put every forecast hour
    # an hour or more later than the time it actually describes.
    anchor = _parse_usgs_dt(reading.timestamp) if reading.timestamp else None
    if anchor is None or anchor > now:
        anchor = now

    # Use pre-built features (from live series) if available, else approximate from summary
    feats = prebuilt_feats if prebuilt_feats is not None else build_forecast_features(reading)

    hourly = []
    peak_sev_code = cur_sev_code
    peak_hour_val = 0
    peak_height   = reading.current_height_ft
    t1_sev_code   = None   # captured for SHAP explanation below
    t1_sev_name   = None
    X_sc          = None
    X_h           = None   # what the height models read (X_sc, plus any extras)

    # LSTM predictions, only computed when actually requested (adds a torch
    # forward pass per call — cheap, but no reason to pay it for the default
    # xgboost-only path). XGBoost validates far stronger (F1 0.87 vs ~0.58-0.60),
    # so "ensemble" mostly defers to it rather than averaging 50/50.
    XGB_ENSEMBLE_WEIGHT = 0.85
    lstm_preds = predict_lstm(feats) if model_choice in ("lstm", "ensemble") else None

    if BUNDLE is not None:
        feat_cols = BUNDLE["feature_cols"]
        scaler    = BUNDLE["scaler"]
        model_feats = to_model_datum(feats, reading.station_id)
        X = np.array([[model_feats.get(c, 0.0) or 0.0 for c in feat_cols]], dtype=np.float32)
        X_sc = scaler.transform(X)
        X_h = _height_inputs(X_sc, model_feats, reading.station_id)

        for h in BUNDLE["forecast_horizons"]:
            valid_time = (anchor + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")

            # Regression: predicted height. From v8 the height models predict
            # the CHANGE (scripts/56), so the current reading is added back;
            # older bundles predict absolute height. _bundle_height() is the
            # one place that knows which.
            reg_model = BUNDLE["horizon_models_reg"].get(h)
            pred_h    = (_bundle_height(reg_model, X_h, reading.current_height_ft, datum_offset(reading.station_id))
                         if reg_model else reading.current_height_ft)

            # Quantile: confidence interval. Ordering/containment is enforced
            # below, once pred_h is final (the LSTM blend can still change it).
            q10_model = BUNDLE["horizon_models_q10"].get(h)
            q90_model = BUNDLE["horizon_models_q90"].get(h)
            ci_low    = (_bundle_height(q10_model, X_h, reading.current_height_ft, datum_offset(reading.station_id))
                         if q10_model else pred_h * 0.9)
            ci_high   = (_bundle_height(q90_model, X_h, reading.current_height_ft, datum_offset(reading.station_id))
                         if q90_model else pred_h * 1.1)

            # Classification: severity. Kept separate from the reconciliation
            # below so the LSTM blend can finish deciding pred_h first.
            cls_model = BUNDLE["horizon_models_cls"].get(h)
            probs = None
            sev_code_cls = None
            if cls_model:
                sev_code_cls = int(cls_model.predict(X_sc)[0])
                probs = cls_model.predict_proba(X_sc)[0]

            # Swap in / blend with the LSTM per model_choice.
            lstm_h = lstm_preds.get(h, {}).get("height") if lstm_preds else None
            if lstm_h is not None:
                if model_choice == "lstm":
                    pred_h = lstm_h
                elif model_choice == "ensemble":
                    pred_h = XGB_ENSEMBLE_WEIGHT * pred_h + (1 - XGB_ENSEMBLE_WEIGHT) * lstm_h
            elif model_choice in ("lstm", "ensemble"):
                # LSTM unavailable — fall back to xgboost silently rather than error
                pass

            # ── Reconcile severity with the height being reported ────────
            # The regressor and the classifier are separate models and they
            # disagree. Observed live on Wichita Rv nr Mabelle: 4.34 ft
            # predicted against a 3.75 ft major stage — CRITICAL by the
            # station's own thresholds — while the classifier said MODERATE,
            # on 5 of 6 horizons. Reporting both as-is means the response
            # contradicts itself, and an emergency manager checking the
            # arithmetic against the stage table catches it immediately.
            #
            # Resolved by failing toward the more severe of the two. For a
            # flood warning system, over-warning is recoverable and
            # under-warning is not, and it guarantees severity is never
            # milder than the published thresholds say the reported height
            # is. Note this makes severity depend on threshold quality, so
            # it bites hardest on the stations with estimated thresholds —
            # which is exactly why threshold_confidence is in the response.
            #
            # An older comment here claimed height and severity "never
            # disagree" because severity was re-derived from height. That
            # re-derivation only ever ran inside the LSTM branch, and no
            # LSTM is trained in v4, so the guarantee was never in force on
            # the production path.
            sev_code_thr = height_to_severity_code(pred_h, {
                "action_stage": action, "minor_stage": minor,
                "moderate_stage": moderate, "major_stage": major,
            })
            height_rule = SEVERITY_RULE in ("height", "hybrid") and lstm_h is None
            sev_code, severity_escalated = choose_severity(
                SEVERITY_RULE if lstm_h is None else "max", sev_code_cls, sev_code_thr)

            # Confidence is the classifier's probability for the severity
            # actually REPORTED, not for the class it picked. When a call is
            # escalated by thresholds the classifier disagreed with, that
            # probability is low — which is the honest signal that this is a
            # threshold-driven call rather than a confident model one.
            if probs is not None and sev_code < len(probs):
                conf = reported_probability(probs, h, sev_code) * 100
            else:
                conf = 70.0
            if lstm_h is not None and model_choice == "lstm":
                conf = max(10.0, conf - 20.0)  # LSTM classifier is materially weaker

            sev_name  = SEVERITY_NAMES[sev_code]

            if h == 1:
                t1_sev_code = sev_code
                t1_sev_name = sev_name
            depth     = pred_h - (action or 0.0)
            # Placeholder until flood_probability is known below. A fixed
            # per-class number (NONE = 5%) beside a calibrated probability
            # (0.0) made the EM payload contradict itself -- found 2026-10-09.
            risk      = float(SEVERITY_RISK_PCT[sev_name])

            # ── Repair the confidence interval ───────────────────────────
            # q10 and q90 are trained as independent models with nothing
            # tying them together, so nothing forces q10 <= q90. That's
            # "quantile crossing", a known property of separately-fit
            # quantile regressors, and it happens on roughly 1% of
            # predictions here (measured across 236k rows / 40 stations).
            # It is not rare enough to ignore: it hit Trinity Rv at Dallas
            # — the single most important gauge for this project's actual
            # pitch — on the first live request anyone looked at, emitting
            # {"low": 32.27, "high": 15.55} for a predicted 11.58 ft.
            #
            # Two separate defects to repair, both purely at inference:
            #   1. Crossed bounds. Sorting is the standard remedy.
            #   2. An interval that doesn't contain the height shown next
            #      to it. A crossed pair is usually also a badly wrong
            #      pair, and "11.6 ft (range 15.6-32.3 ft)" is nonsense to
            #      an emergency manager regardless of which bound is which.
            # Widening rather than narrowing keeps this fail-safe: a broken
            # quantile pair yields a wide interval, and the ci_penalty just
            # below then correctly collapses the confidence score.
            crossing    = max(0.0, ci_low - ci_high)
            ci_low, ci_high = min(ci_low, ci_high), max(ci_low, ci_high)
            spread_lo, spread_hi = ci_low, ci_high          # before widening
            outside     = max(0.0, ci_low - pred_h, pred_h - ci_high)
            ci_low, ci_high = min(ci_low, pred_h), max(ci_high, pred_h)
            # The repair always happens; it is only REPORTED when it is
            # material. On a quiet river the band is ~0.02 ft wide and the
            # point forecast lands a few thousandths outside it at ~1 hour in
            # 5 (measured live 2026-10-12) — below the 0.01 ft the dashboard
            # prints, so flagging it "range unreliable" was noise. A real
            # crossing (Trinity at Dallas, 32.27 vs 15.55 ft) still flags.
            ci_tol      = max(0.01, 0.1 * (spread_hi - spread_lo))
            ci_crossed  = crossing > ci_tol
            ci_excluded = outside > ci_tol

            if height_rule and not severity_escalated:
                # The forecast's own probability of the class it reports —
                # the interval's width is already in it, so no penalty.
                conf = 100.0 * _height_class_probability(
                    pred_h, spread_lo, spread_hi, [action, minor, moderate, major], sev_code)
                conf = max(1.0, min(99.9, conf))
            else:
                ci_width  = ci_high - ci_low
                # Shrink confidence if CI is wide relative to current height
                # scaled by the stage, not by an elevation-datum reading
                # (256 ft of elevation would make any width look negligible)
                stage_now  = reading.current_height_ft - datum_offset(reading.station_id)
                ci_penalty = min(30.0, ci_width / max(0.1, stage_now) * 30.0)
                conf = max(10.0, min(99.0, conf - ci_penalty))
            # Stale/dead gauge ceiling, applied last so it can't be undone by
            # anything above. The floor stays 10.0 rather than 0 — the forecast
            # is still the best available estimate, it just isn't trustworthy.
            if conf_ceiling is not None:
                conf = max(10.0, min(conf, conf_ceiling))
            # Horizon reliability: a gauge whose floods arrive faster than this
            # horizon cannot support a confident call at it, no matter how
            # healthy the sensor or how tight the interval. Applied after the
            # data-quality ceiling because they are independent limits and the
            # tighter one should win.
            hz = horizon_reliability(sid, h)
            if hz["confidence_ceiling_pct"] is not None:
                conf = max(10.0, min(conf, hz["confidence_ceiling_pct"]))

            interpretation = _interpret(sev_name, pred_h, depth, action, minor, moderate, major, h)
            p_mod = _exceedance(pred_h, spread_lo, spread_hi, moderate)
            p_maj = _exceedance(pred_h, spread_lo, spread_hi, major)
            flood_probability = {
                "moderate": round(p_mod, 4) if p_mod is not None else None,
                "major":    round(p_maj, 4) if p_maj is not None else None,
            }
            risk_basis = "severity_class"
            if p_mod is not None:
                risk, risk_basis = round(100 * p_mod, 1), "flood_probability"

            hourly.append(HourlyForecast(
                horizon_hours=h,
                valid_time=valid_time,
                severity=sev_name,
                severity_code=sev_code,
                severity_color=SEVERITY_COLORS[sev_name],
                predicted_height_ft=round(pred_h, 2),
                depth_above_action_ft=round(depth, 2),
                risk_pct=risk,
                risk_basis=risk_basis,
                confidence_pct=round(conf, 1),
                confidence_interval_ft={
                    "low":  round(ci_low,  2),
                    "high": round(ci_high, 2),
                    # Surfaced rather than silently repaired: a repaired
                    # interval means the quantile models disagreed with
                    # themselves for this input, which is worth being able
                    # to see in the response and audit later.
                    "adjusted": bool(ci_crossed or ci_excluded),
                },
                severity_source=(("classifier-escalated" if severity_escalated else "height-forecast")
                                 if height_rule else
                                 "threshold-escalated" if severity_escalated else "classifier"),
                classifier_severity=(SEVERITY_NAMES[sev_code_cls] if sev_code_cls is not None else None),
                flood_probability=flood_probability,
                horizon_reliability=hz,
                interpretation=interpretation,
            ))

            if sev_code > peak_sev_code:
                peak_sev_code = sev_code
                peak_hour_val = h
                peak_height   = pred_h
            elif sev_code == peak_sev_code and pred_h > peak_height:
                peak_height = pred_h
                peak_hour_val = h

    else:
        # No model loaded — heuristic forecast (rising water extrapolation)
        rate = reading.rate_1h or 0.0
        for h in range(1, 7):
            pred_h    = reading.current_height_ft + rate * h * 0.8   # Damped extrapolation
            depth     = pred_h - (action or 0.0)
            sev_code  = height_to_severity_code(pred_h, {
                "action_stage": action, "minor_stage": minor,
                "moderate_stage": moderate, "major_stage": major,
            })
            sev_name = SEVERITY_NAMES[sev_code]
            valid_time = (anchor + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")

            hourly.append(HourlyForecast(
                horizon_hours=h,
                valid_time=valid_time,
                severity=sev_name,
                severity_code=sev_code,
                severity_color=SEVERITY_COLORS[sev_name],
                predicted_height_ft=round(pred_h, 2),
                depth_above_action_ft=round(depth, 2),
                risk_pct=float(SEVERITY_RISK_PCT[sev_name]),
                # Low confidence for heuristic, lowered further if the gauge
                # feeding the extrapolation is itself stale or dead.
                confidence_pct=(40.0 if conf_ceiling is None
                                else max(10.0, min(40.0, conf_ceiling))),
                confidence_interval_ft={
                    "low":  round(pred_h * 0.9, 2),
                    "high": round(pred_h * 1.1, 2),
                    "adjusted": False,
                },
                # No classifier in this path at all — severity here is
                # thresholds applied to an extrapolated height, nothing else.
                severity_source="threshold",
                interpretation=f"Heuristic extrapolation (no model). Run script 13 to train.",
            ))
            if sev_code > peak_sev_code:
                peak_sev_code = sev_code
                peak_hour_val = h
                peak_height = pred_h

    peak_sev = SEVERITY_NAMES[peak_sev_code]

    # SHAP feature attribution for the T+1h severity call (top 5 by |SHAP value|).
    # Skippable via include_shap=False — a statewide sweep over ~800 stations
    # has no per-viewer UI to show it to, so computing a TreeExplainer pass
    # for every station on every refresh cycle would be pure wasted work.
    shap_features = (
        _get_shap_features(X_sc, feats, t1_sev_code, t1_sev_name, X_height=X_h)
        if include_shap and X_sc is not None and t1_sev_code is not None
        else None
    )

    threshold_source = stages.get("source", "default")
    threshold_confidence = threshold_confidence_for(sid, stages)
    # An unrated gauge (estimated ladder narrower than any NWS one) is
    # forecast but never called a flood — not here, not in the EM payload.
    level = "NOT_RATED" if threshold_confidence == "unrated" else alert_level(peak_sev)

    # Dallas County EM compatible payload (NIEM-2.0 inspired)
    em_payload = _build_em_payload(reading, hourly, peak_sev, peak_hour_val, now,
                                   data_quality, level=level)

    return ForecastResponse(
        station_id=sid,
        station_name=stages.get("station_name"),
        latitude=reading.latitude,
        longitude=reading.longitude,
        forecast_issued_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        current_height_ft=reading.current_height_ft,
        current_severity=cur_sev,
        alert_level=level,
        action_stage_ft=action,
        minor_stage_ft=minor,
        moderate_stage_ft=moderate,
        major_stage_ft=major,
        hourly_forecast=hourly,
        peak_severity=peak_sev,
        peak_hour=peak_hour_val,
        peak_height_ft=round(peak_height, 2),
        model_name=_describe_model_used(BUNDLE, model_choice, lstm_preds),
        shap_top_features=shap_features,
        threshold_source=threshold_source,
        threshold_confidence=threshold_confidence,
        data_quality=data_quality,
        max_reliable_horizon_h=_max_reliable_horizon(sid),
        upstream_wave=upstream_wave(sid, feats),
        emergency_services_payload=em_payload,
    )


def _interpret(sev: str, height: float, depth: float, action, minor, moderate, major, h: int) -> str:
    t = f"T+{h}h"
    if sev == "NONE":
        return f"{t}: Normal conditions. Height {height:.1f}ft — below action stage."
    elif sev == "LOW":
        return (f"{t}: Elevated — {height:.1f}ft ({depth:+.1f}ft above action stage). "
                f"Monitor conditions. No flooding expected.")
    elif sev == "MODERATE":
        return (f"{t}: Minor flooding likely — {height:.1f}ft. "
                f"Low-lying areas may flood. Move vehicles to higher ground.")
    elif sev == "HIGH":
        return (f"{t}: Significant flooding — {height:.1f}ft. "
                f"Evacuate flood-prone areas. Road closures expected.")
    else:  # CRITICAL
        return (f"{t}: MAJOR FLOOD — {height:.1f}ft. "
                f"Life-threatening conditions. Emergency response activated.")


def _get_shap_features(X_sc: np.ndarray, feats: dict, sev_code: int, sev_name: str,
                       X_height: Optional[np.ndarray] = None) -> Optional[List[Dict]]:
    """
    Explain *this specific* T+1h severity prediction with real SHAP values,
    rather than a static global feature-importance table — an emergency
    manager needs to know why this gauge is flagged right now, not which
    features matter on average across all of Texas.

    Returns the top 5 features by |SHAP value| for the predicted class.
    Note the SHAP sign is relative to the *predicted* class, not to flood
    risk in general — e.g. when the prediction is NONE, a positive value
    means the feature supports "no flooding", not that it raises risk. The
    "supports_prediction" field spells that out explicitly so it isn't
    misread by whoever's reading it during an actual event.
    """
    if SEVERITY_RULE in ("height", "hybrid") and SHAP_HEIGHT_EXPLAINER is not None:
        return _height_shap_features(X_sc if X_height is None else X_height, feats, sev_name)
    if SHAP_EXPLAINER is None:
        return None

    try:
        explanation = SHAP_EXPLAINER(X_sc)
        # shape (1, n_features, n_classes) for this multi-class classifier
        row = explanation.values[0, :, sev_code]
        feat_cols = BUNDLE["feature_cols"]

        ranked = sorted(
            zip(feat_cols, row),
            key=lambda pair: abs(pair[1]),
            reverse=True,
        )[:5]

        result = []
        for fname, shap_val in ranked:
            val = feats.get(fname)
            supports = bool(shap_val > 0)
            result.append({
                "feature":            fname,
                "value":              round(val, 3) if val is not None else None,
                "shap_value":         round(float(shap_val), 4),
                "supports_prediction": supports,
                "interpretation": (
                    f"Supports the {sev_name} classification"
                    if supports else
                    f"Argues against the {sev_name} classification"
                ),
                "description": _feature_description(fname),
            })
        return result
    except Exception:
        return None


def _height_shap_features(X_sc: np.ndarray, feats: dict, sev_name: str) -> Optional[List[Dict]]:
    """
    Top 5 drivers of the T+1h height forecast, in feet. Positive pushes the
    forecast up — toward flooding — which, unlike the classifier's
    per-class SHAP, means the same thing whatever the severity is.
    """
    # XGBoost ABORTS the process (not an exception) when SHAP hands it the
    # wrong number of columns, so check before calling: a missing
    # explanation is recoverable, a dead API is not.
    if _explainer_width(SHAP_HEIGHT_EXPLAINER) != X_sc.shape[1]:
        return None
    try:
        vals = SHAP_HEIGHT_EXPLAINER(X_sc).values[0]
        names = list(BUNDLE["feature_cols"]) + list(BUNDLE.get("height_extra_inputs") or [])
        ranked = sorted(zip(names, vals), key=lambda p: abs(p[1]), reverse=True)[:5]
        out = []
        for fname, v in ranked:
            val = feats.get(fname)
            out.append({
                "feature":             fname,
                "value":               round(val, 3) if val is not None else None,
                "shap_value":          round(float(v), 4),
                "units":               "ft of forecast height at T+1h",
                "supports_prediction": bool(v > 0) if sev_name != "NONE" else bool(v < 0),
                "interpretation": (f"Raises the 1-hour height forecast by {abs(float(v)):.2f} ft"
                                   if v > 0 else
                                   f"Lowers the 1-hour height forecast by {abs(float(v)):.2f} ft"),
                "description":         _feature_description(fname),
            })
        return out
    except Exception:
        return None


def _feature_description(fname: str) -> str:
    descriptions = {
        "current_height":   "Current gage height (primary flood signal)",
        "rate_1h":          "Water rising/falling speed in last 1 hour",
        "rate_6h":          "Rate of change over last 6 hours",
        "pct_rank":         "Current height vs. historical percentile at this station",
        "frac_above_action_48h": "Hours spent above action stage in last 48h",
        "rising":           "Is water level currently rising?",
        "month_sin":        "Seasonal flooding risk (cyclical month encoding)",
        "hist_p90":         "Historical 90th-percentile height at this station",
        "action_stage":     "Official NWS action stage threshold for this gauge",
        "drainage_area_sq_mi": "Watershed drainage area (larger = faster response)",
        "depth_above_action": "Current height minus the action-stage threshold, in feet",
        "accel_1h":         "Change in rate of rise over the last hour (is the rise speeding up?)",
        "major_stage":      "Official NWS major flood stage threshold for this gauge",
        "moderate_stage":   "Official NWS moderate flood stage threshold for this gauge",
        "minor_stage":      "Official NWS minor flood stage threshold for this gauge",
        "hist_std":         "Typical variability of this station's historical readings",
        "hist_mean":        "Average historical gage height at this station",
        "max_24h":          "Highest gage height recorded in the last 24 hours",
        "rate_3h":          "Rate of change over the last 3 hours",
        "rate_24h":         "Rate of change over the last 24 hours",
    }
    return descriptions.get(fname, fname.replace("_", " ").title())


def _build_em_payload(
    reading: GaugeReading,
    hourly: List[HourlyForecast],
    peak_sev: str,
    peak_hour: int,
    issued_at: datetime,
    data_quality: Optional[Dict[str, Any]] = None,
    level: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Build Dallas County Emergency Management compatible payload.
    Structured for automated ingest into CAD/EOC systems.

    data_quality rides along inside the payload rather than beside it, because
    a consuming CAD/EOC system ingests this object and nothing else — a gauge
    outage warning that lives outside it would never reach the dispatcher
    actually looking at the alert.
    """
    dq = data_quality or {"status": "NOT_ASSESSED"}
    _st = STAGES.get(reading.station_id) or {}
    _has_action = _st.get("action_stage") is not None and _st.get("action_stage") == _st.get("action_stage")
    max_reliable_h = _max_reliable_horizon(reading.station_id)
    limited_horizons = [f.horizon_hours for f in hourly
                        if (f.horizon_reliability or {}).get("status") == "LIMITED"]
    # schema_version stays 1.0: horizon_reliability is purely additive, and a
    # consumer pinned to "TX-FloodForecast-1.0" should keep working. Bump it
    # only if a field is ever removed or given a new meaning.
    return {
        "schema_version":   "TX-FloodForecast-1.0",
        "issued_utc":       issued_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_utc":      (issued_at + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_system":    "TX-FloodForecast/USGS-IV",
        "gauge_id":         reading.station_id,
        # Additive (schema stays 1.0): who the gauge is, and whether its flood
        # stages are NWS's or estimated — a CAD that ingests only this object
        # must not treat an estimated-stage call as an NWS-grade one.
        "gauge_name":       _st.get("station_name") or None,
        "county_fips":      _st.get("county_code") or None,
        "county_name":      _st.get("county_name") or None,
        "threshold_confidence": threshold_confidence_for(reading.station_id, _st) if _st else None,
        "flood_stages_ft": {k: (None if _st.get(f"{k}_stage") is None or _st.get(f"{k}_stage") != _st.get(f"{k}_stage")
                                else float(_st.get(f"{k}_stage")))
                            for k in ("action", "minor", "moderate", "major")},
        "coordinates": {
            "latitude":  reading.latitude,
            "longitude": reading.longitude,
        },
        "current_status": {
            "gage_height_ft": reading.current_height_ft,
            "rate_ft_per_hr": reading.rate_1h or 0.0,
        },
        "alert": {
            "level":        level or alert_level(peak_sev),
            "peak_severity": peak_sev,
            "peak_hour_ahead": peak_hour,
            "action_recommended": ("No flood rating: this gauge's estimated flood stages are too "
                                   "narrow to be meaningful. Use the height forecast only."
                                   if level == "NOT_RATED" else _action_recommendation(peak_sev)),
            # Additive (schema stays 1.0): the chance of reaching each flood
            # stage, hour by hour — what a page from this system is based on.
            "flood_probability_by_hour": [
                {"hours_ahead": f.horizon_hours, **(f.flood_probability or {})} for f in hourly
            ],
        },
        "data_quality": {
            "status":                  dq.get("status"),
            "gauge_dark_while_rising": dq.get("gauge_dark_while_rising", False),
            "reading_age_minutes":     dq.get("reading_age_minutes"),
            "last_reading_utc":        dq.get("last_reading_utc"),
            "summary":                 dq.get("summary"),
            # Spelled out so an operator reading the raw payload during an
            # event doesn't have to know what "STALE" implies.
            "forecast_trustworthy":    dq.get("status") in ("OK", "NOT_ASSESSED"),
        },
        # Duplicated inside the payload for the same reason data_quality is: a
        # CAD/EOC system ingests this object and nothing around it. A dispatcher
        # acting on a 6-hour call at a gauge whose floods arrive in two hours
        # needs that on the same screen as the call.
        "horizon_reliability": {
            "max_reliable_horizon_h": max_reliable_h,
            "limited_horizons": limited_horizons,
            "summary": (
                "This gauge's own flood history supports forecasts out to "
                f"T+{max_reliable_h}h; longer horizons are reported at reduced "
                "confidence because its floods typically arrive faster than that."
                if max_reliable_h is not None and limited_horizons else
                "No horizon limit identified for this gauge."
            ),
        },
        "forecast_summary": [
            {
                "hour_ahead":    f.horizon_hours,
                "valid_time":    f.valid_time,
                "severity":      f.severity,
                "height_ft":     f.predicted_height_ft,
                # the 80% range (additive): a height without one overstates certainty
                "height_range_ft": {"low": (f.confidence_interval_ft or {}).get("low"),
                                    "high": (f.confidence_interval_ft or {}).get("high")},
                # null where the gauge has no action stage: the hourly figure is
                # then the height itself, not a depth
                "depth_above_action_ft": f.depth_above_action_ft if _has_action else None,
                "risk_pct":      f.risk_pct,
                "risk_basis":    f.risk_basis,
                "confidence_pct": f.confidence_pct,
            }
            for f in hourly
        ],
    }


def _action_recommendation(sev: str) -> str:
    """
    What the forecast means, for the person reading it — never an order.
    Until 2026-10-21 this said "Issue emergency declaration. Mandatory
    evacuation. Activate EOC." for a CRITICAL forecast: an unofficial,
    gauge-level forecast must not issue directives into a CAD/EOC system, and
    the decision is the emergency manager's under their own procedures, with
    NWS products taking precedence (launch review).
    """
    recs = {
        "NONE":     "No flooding forecast at this gauge. Routine monitoring.",
        "LOW":      "Forecast at or above action stage (NWS: near flood stage). Monitor this gauge and those upstream.",
        "MODERATE": "Forecast: minor flooding at this gauge (NWS minor stage). Review with NWS products and local procedures.",
        "HIGH":     "Forecast: moderate flooding at this gauge (NWS moderate stage). Review with NWS products and act under local procedures.",
        "CRITICAL": "Forecast: major flooding at this gauge (NWS major stage). Check NWS warnings now and act under local procedures.",
    }
    return recs.get(sev, "Monitor conditions.") + " FlowWatch forecast; NWS products take precedence."


# ─── Gauge Data Quality ───────────────────────────────────────────────────────
#
# Hurricane Harvey exposed the gap this section closes. The Buffalo Bayou gauge
# stopped reporting for 13 hours immediately before the peak — a documented,
# common failure mode for gauges during catastrophic flow — and nothing in this
# API noticed. It would have gone on forecasting from the last pre-failure
# reading, at full confidence, while the river climbed 40 feet.
# See docs/historical_event_validation.md and docs/nws_baseline_comparison.md.
#
# A forecast is only as good as the sensor feeding it, so the API now says out
# loud when that sensor has gone quiet instead of quietly implying everything
# is fine.

# USGS IV gauges typically transmit every 15 minutes and essentially all of them
# at least hourly, so these are generous bounds on "normal reporting jitter."
_FRESH_MAX_MIN    = 90
_DEGRADED_MAX_MIN = 180
_STALE_MAX_MIN    = 360   # past 6h the 48h feature window is largely fiction

# Confidence ceilings by status. A model confidence of 85% derived from a
# 13-hour-old reading is not 85% confident about anything that matters, and an
# emergency manager cannot tell that from the number alone.
_CONFIDENCE_CEILING = {
    "OK":       None,
    "DEGRADED": 75.0,
    "STALE":    50.0,
    "OUTAGE":   30.0,
}

# A gauge that goes quiet *while the water is rising* is the Harvey signature
# and the most dangerous state this system can be in: the forecast freezes at
# the last pre-failure reading while the river keeps climbing. "Rising" is
# judged from the last known rate — the trend the gauge had when it went dark.
_RISING_FT_PER_HR = 0.1


def assess_data_quality(
    timestamp: Optional[str],
    rate_1h: Optional[float] = None,
    largest_gap_minutes: Optional[float] = None,
    history_hours: Optional[float] = None,
    n_readings: Optional[int] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Judge whether a live gauge reading is actually current enough to forecast
    from, and how much to trust the result if it isn't.

    Only called for readings this API fetched itself from USGS. Readings
    supplied by a caller to POST /forecast are deliberately NOT assessed —
    that endpoint exists to forecast from an arbitrary supplied reading
    (including historical ones), so penalising an old timestamp there would
    be wrong.
    """
    now = now or _utcnow()
    reasons: List[str] = []

    reading_at = _parse_usgs_dt(timestamp) if timestamp else None
    if reading_at is None:
        return {
            "status": "UNKNOWN",
            "reading_age_minutes": None,
            "last_reading_utc": None,
            "largest_gap_minutes": largest_gap_minutes,
            "history_hours": history_hours,
            "n_readings": n_readings,
            "gauge_dark_while_rising": False,
            "confidence_ceiling_pct": None,
            "reasons": ["no usable timestamp on the gauge reading"],
            "summary": "Gauge reading age could not be determined.",
        }

    age_min = round((now - reading_at).total_seconds() / 60.0, 1)
    # Clock skew / a gauge reporting slightly ahead is not a data problem.
    age_min = max(0.0, age_min)

    if age_min <= _FRESH_MAX_MIN:
        status = "OK"
    elif age_min <= _DEGRADED_MAX_MIN:
        status = "DEGRADED"
        reasons.append(f"last reading is {age_min:.0f} min old")
    elif age_min <= _STALE_MAX_MIN:
        status = "STALE"
        reasons.append(f"last reading is {age_min / 60:.1f} h old")
    else:
        status = "OUTAGE"
        reasons.append(
            f"no reading for {age_min / 60:.1f} h — gauge appears to be offline")

    # A large mid-window dropout degrades a gauge that is currently reporting
    # again, because the 48h history the features are built from has a hole in
    # it. Never upgrades a status, only downgrades.
    if largest_gap_minutes and largest_gap_minutes > _DEGRADED_MAX_MIN:
        reasons.append(
            f"{largest_gap_minutes / 60:.1f} h gap in the last 48 h of readings")
        if status == "OK":
            status = "DEGRADED"

    if history_hours is not None and history_hours < 24:
        reasons.append(
            f"only {history_hours:.1f} h of history available (48 h expected)")
        if status == "OK":
            status = "DEGRADED"

    rising = (rate_1h or 0.0) >= _RISING_FT_PER_HR
    dark_while_rising = rising and status in ("STALE", "OUTAGE")
    if dark_while_rising:
        reasons.append(
            f"gauge went quiet while rising at {rate_1h:.2f} ft/hr — "
            f"the forecast below is frozen at the last reading before it stopped")

    if status == "OK":
        summary = "Gauge reporting normally."
    elif dark_while_rising:
        summary = ("GAUGE OUTAGE DURING RISING WATER — treat this forecast as "
                   "unreliable and seek independent confirmation.")
    else:
        summary = "Degraded gauge data — forecast confidence reduced. " + \
                  "; ".join(reasons) + "."

    return {
        "status": status,
        "reading_age_minutes": age_min,
        "last_reading_utc": reading_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "largest_gap_minutes": largest_gap_minutes,
        "history_hours": history_hours,
        "n_readings": n_readings,
        "gauge_dark_while_rising": dark_while_rising,
        "confidence_ceiling_pct": _CONFIDENCE_CEILING.get(status),
        "reasons": reasons,
        "summary": summary,
    }


def assess_live_reading(live: dict) -> Dict[str, Any]:
    """assess_data_quality() for a dict straight out of _parse_usgs_timeseries()."""
    return assess_data_quality(
        timestamp=live.get("timestamp"),
        rate_1h=live.get("rate_1h"),
        largest_gap_minutes=live.get("largest_gap_minutes"),
        history_hours=live.get("history_hours"),
        n_readings=live.get("n_readings"),
    )


# ─── USGS Live Data Fetch ─────────────────────────────────────────────────────

# A reading stamped later than now + this is a logger clock error, not data.
# Kept, it became the gauge's "current" reading: age 0, status OK, and every
# real reading after it hidden — the gauge frozen while the river rose
# (review 2026-10-18). Dropped wherever readings enter.
FUTURE_READING_TOLERANCE = timedelta(minutes=15)


def _is_future(t: Optional[datetime], now: Optional[datetime] = None) -> bool:
    return t is not None and t > (now or _utcnow()) + FUTURE_READING_TOLERANCE


def _parse_usgs_dt(s: Optional[str]) -> Optional[datetime]:
    """
    Parse a USGS NWIS dateTime ("2026-08-11T16:45:00.000-05:00") to naive UTC,
    matching how script 10 stores training timestamps
    (`pd.to_datetime(dt, utc=True).tz_localize(None)`) so live and historical
    times are directly comparable.
    """
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _parse_usgs_timeseries(ts: dict) -> Optional[dict]:
    """Turn one USGS NWIS IV timeSeries entry into our internal reading dict."""
    try:
        readings = ts["values"][0]["value"]
        if not readings:
            return None

        # Timestamps are kept alongside heights, not discarded, so gauge
        # staleness and mid-window dropouts can actually be measured — see
        # assess_data_quality(). Harvey 2017 is the motivating case: the gauge
        # stopped reporting for 13 hours right before the peak and this API
        # would have kept forecasting off the last pre-failure reading as
        # though it were current.
        heights_15min = []
        times_15min = []
        now_ = _utcnow()
        for v in readings:
            try:
                val = float(v["value"])
                t_ = _parse_usgs_dt(v.get("dateTime"))
                if val > -999 and not _is_future(t_, now_):
                    heights_15min.append(val)
                    times_15min.append(t_)
            except (ValueError, KeyError):
                continue
        if not heights_15min:
            return None

        # Hourly series by TIME: heights_1h[-1] = current, heights_1h[-1-k] =
        # the reading at or just before k hours earlier (the oldest reading
        # when the record is shorter). This used to take every 4th reading
        # from the end, which is "hourly" only at 15-min gauges with no gaps.
        # 194 of ~757 Texas gauges report every 5 minutes — 77 official ones,
        # among them Hunt, Kerrville, Comfort, Wimberley and Onion Creek — and
        # there every "hourly" lag was 20 min apart: the model saw 16 h of
        # history labelled 48 h, its 6 h rise was a 2 h rise, and the
        # upstream-wave rule's "6 ft in 3 h" was 6 ft in 1 h (2026-10-15).
        # At a regular 15-min gauge the result is identical to before.
        arr = heights_15min
        n = len(arr)
        if all(t is not None for t in times_15min):
            order = sorted(range(n), key=lambda i: times_15min[i])
            arr = [heights_15min[i] for i in order]
            times_sorted = [times_15min[i] for i in order]

            def at_or_before(target: datetime) -> Optional[int]:
                j = bisect.bisect_right(times_sorted, target) - 1
                return j if j >= 0 else None

            t_last = times_sorted[-1]
            heights_1h = []
            for k in range(47, -1, -1):
                j = at_or_before(t_last - timedelta(hours=k))
                heights_1h.append(arr[j if j is not None else 0])
            j1, j6 = at_or_before(t_last - timedelta(hours=1)), at_or_before(t_last - timedelta(hours=6))
            rate_1h = arr[-1] - arr[j1] if j1 is not None else 0.0
            rate_6h = arr[-1] - arr[j6] if j6 is not None else 0.0
            max_24h = max(h for h, t in zip(arr, times_sorted) if t > t_last - timedelta(hours=24))
        else:                                            # no usable times: the old index rule
            indices = [max(0, n - 1 - i * 4) for i in range(48)]
            indices.reverse()
            heights_1h = [arr[i] for i in indices]
            rate_1h = (arr[-1] - arr[-5]) if n >= 5 else 0.0
            rate_6h = (arr[-1] - arr[-25]) if n >= 25 else 0.0
            max_24h = max(arr[-96:]) if n >= 96 else max(arr)

        current = arr[-1]
        geo = ts.get("sourceInfo", {}).get("geoLocation", {}).get("geogLocation", {})
        lat = float(geo.get("latitude",  30.0))
        lon = float(geo.get("longitude", -97.0))

        # Timestamp of the last VALID reading, not of readings[-1]. A failing
        # sensor commonly emits -999 sentinels, which are filtered out above —
        # taking the raw last element's time would report a dead gauge as
        # freshly reporting, which is precisely backwards.
        valid_times = [t for t in times_15min if t is not None]
        last_valid  = valid_times[-1] if valid_times else None
        ts_str = last_valid.strftime("%Y-%m-%dT%H:%M:%SZ") if last_valid else ""

        # Largest gap between consecutive good readings inside the window —
        # catches a sensor that dropped out mid-window and came back, which
        # staleness alone (which only looks at the newest reading) misses.
        largest_gap_min = None
        if len(valid_times) >= 2:
            largest_gap_min = round(max(
                (valid_times[i + 1] - valid_times[i]).total_seconds() / 60.0
                for i in range(len(valid_times) - 1)
            ), 1)

        history_hours = None
        if len(valid_times) >= 2:
            history_hours = round(
                (valid_times[-1] - valid_times[0]).total_seconds() / 3600.0, 1)

        rate_24h = (arr[-1] - arr[0])   if n >= 2  else 0.0

        return {
            "current_height_ft": current,
            "rate_1h":           rate_1h,
            "rate_6h":           rate_6h,
            "rate_24h":          rate_24h,
            "max_height_24h":    max_24h,
            "latitude":          lat,
            "longitude":         lon,
            "timestamp":         ts_str,
            "heights_1h":        heights_1h,   # 48-point hourly series, newest last
            "recent_heights":    arr[-2:],     # the two newest readings (upstream_wave)
            # Data-quality inputs; consumed by assess_data_quality().
            "n_readings":        len(heights_15min),
            "largest_gap_minutes": largest_gap_min,
            "history_hours":     history_hours,
        }
    except Exception:
        return None


# Raw USGS timeseries per site, kept between sweeps so each sweep only asks
# for what is new. A statewide sweep used to re-download 48 h of 15-min
# readings for all 800 gauges every 15 minutes — ~47 of those 48 hours
# unchanged — and under that load USGS answered most of one sweep with 503s:
# 390 of 800 gauges went dark (2026-10-05). Now a site with a recent cache
# asks for the last USGS_INCREMENTAL_PERIOD and merges it in; only new or
# long-silent sites pay for the full window.
_RAW_IV: Dict[str, dict] = {}            # site -> raw NWIS timeSeries (merged)
_RAW_IV_LOCK = threading.Lock()
USGS_INCREMENTAL_PERIOD = "PT4H"
USGS_INCREMENTAL_MAX_AGE_H = 3.0          # newer cache than this -> incremental
USGS_FULL_REFRESH_H = 6.0                 # ...but a full window at least this often
_LAST_FULL: Dict[str, float] = {}         # site -> when its full window last arrived
USGS_WINDOW_H = 48


def _raw_iv_path() -> Path:
    return DATA_DIR / "cache" / "usgs_raw_iv.json"


def save_raw_iv() -> None:
    """Persist the per-site series so a restart is warm. Best effort: a
    failure costs one cold sweep, never a crash."""
    try:
        with _RAW_IV_LOCK:
            snapshot = dict(_RAW_IV)
        path = _raw_iv_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot))
        tmp.replace(path)
    except OSError as e:
        print(f"[usgs] raw cache not persisted ({e})")


def load_raw_iv() -> int:
    """
    Reload the series a previous run saved. A restarted server used to start
    cold: its first sweep asked USGS for 48 h at all 800 gauges at once —
    exactly the load USGS answers with 503s — and 414 gauges stayed dark
    until a later sweep. Entries too old to extend incrementally are simply
    refetched in full, so a stale file is harmless.
    """
    try:
        data = json.loads(_raw_iv_path().read_text())
    except (OSError, json.JSONDecodeError):
        return 0
    with _RAW_IV_LOCK:
        for sid, ts in data.items():
            _RAW_IV.setdefault(sid, ts)
    return len(data)


def _ts_points(ts: dict) -> List[dict]:
    try:
        return list(ts["values"][0]["value"])
    except (KeyError, IndexError, TypeError):
        return []


def _newest_reading(ts: dict) -> Optional[datetime]:
    times = [_parse_usgs_dt(v.get("dateTime")) for v in _ts_points(ts)]
    times = [t for t in times if t is not None and not _is_future(t)]
    return max(times) if times else None


def _merge_timeseries(old: Optional[dict], new: dict, now: datetime) -> dict:
    """
    `new`'s readings merged over `old`'s by timestamp (new wins: USGS revises
    provisional values), trimmed to the last USGS_WINDOW_H hours, oldest
    first — the same shape a single PT48H response has, so
    _parse_usgs_timeseries() cannot tell the difference.
    """
    by_time: Dict[datetime, dict] = {}
    future = 0
    new_times = [t for t in (_parse_usgs_dt(v.get("dateTime")) for v in _ts_points(new))
                 if t is not None and not _is_future(t, now)]
    span = (min(new_times), max(new_times)) if new_times else None
    for src in (old, new):
        for v in _ts_points(src or {}):
            t = _parse_usgs_dt(v.get("dateTime"))
            if _is_future(t, now):
                future += 1
            elif t is not None:
                # Inside the span the new answer covers it is authoritative:
                # a provisional spike USGS has since deleted must not live on
                # in the 12-48 h maxima (review 2026-10-18). Only inside the
                # span, so a truncated answer cannot erase older readings.
                if src is old and span and span[0] <= t <= span[1]:
                    continue
                by_time[t] = v
    if future:
        site = ((new.get("sourceInfo") or {}).get("siteCode") or [{}])[0].get("value", "?")
        print(f"[usgs] {site}: dropped {future} reading(s) stamped in the future (logger clock?)")
    cutoff = now - timedelta(hours=USGS_WINDOW_H)
    merged = [by_time[t] for t in sorted(by_time) if t >= cutoff]
    base = dict(new)
    values = [dict(new["values"][0])] if new.get("values") else [{}]
    values[0]["value"] = merged
    base["values"] = values
    return base


# ─── Two USGS sources ─────────────────────────────────────────────────────────
# The legacy WaterServices IV endpoint (waterservices.usgs.gov/nwis/iv) is what
# every number here was validated on, and USGS is retiring it: the Water Data
# APIs page gives Q1 2027 and the WaterServices test tool 22 Feb 2027 — inside
# a first pilot season. Its replacement is the OGC "continuous" collection at
# api.waterdata.usgs.gov. Both are wired in: a chunk the primary source fails
# is asked of the other at once, and a source that fails USGS_SOURCE_TRIP
# chunks in a row is demoted for USGS_SOURCE_COOLDOWN_S. When the legacy
# endpoint goes, the system keeps serving with nothing changed; until then the
# new API also covers legacy 503s. FLOODWATCH_USGS_SOURCE=waterdata makes it
# primary.
#
# The new API returns every gage-height series at a site, and ~60 Texas gauges
# have a secondary sensor besides the primary one. Legacy serves the primary
# only; mixing the two would put two sensors' readings into one series. So
# each site's primary continuous series is looked up in the time-series
# metadata (cached a day) and only its readings are kept. Its coordinates
# come from the same lookup: latitude/longitude are model inputs (coastal and
# Hill Country flags), and the legacy parser's 30.0/-97.0 default must never
# stand in for them.
USGS_NWIS_IV_URL = "https://waterservices.usgs.gov/nwis/iv/"
USGS_WATERDATA_URL = "https://api.waterdata.usgs.gov/ogcapi/v1/collections"
USGS_SOURCE = os.environ.get("FLOODWATCH_USGS_SOURCE", "nwis").strip().lower()
if USGS_SOURCE not in ("nwis", "waterdata"):
    USGS_SOURCE = "nwis"
USGS_SOURCE_TRIP = 3
USGS_SOURCE_COOLDOWN_S = 1800
_SOURCE_STATE = {"nwis": {"fails": 0, "down_until": 0.0, "ok": 0, "failed": 0},
                 "waterdata": {"fails": 0, "down_until": 0.0, "ok": 0, "failed": 0}}
_SOURCE_LOCK = threading.Lock()
_WD_PRIMARY: Dict[str, tuple] = {}       # site -> (looked_up_at, tsid or None, lat, lon)
_WD_PRIMARY_TTL_S = 86400
_HTTP_HEADERS = {"User-Agent": "TX-FloodForecast-API/1.0"}


def _source_order() -> List[str]:
    """Preferred source first; one demoted by repeated failure goes last (still tried)."""
    pref = [USGS_SOURCE] + [s for s in ("nwis", "waterdata") if s != USGS_SOURCE]
    now = time.time()
    with _SOURCE_LOCK:
        up = [s for s in pref if _SOURCE_STATE[s]["down_until"] <= now]
        return up + [s for s in pref if s not in up]


def _source_result(src: str, ok: bool) -> None:
    with _SOURCE_LOCK:
        st = _SOURCE_STATE[src]
        st["ok" if ok else "failed"] += 1
        if ok:
            st["fails"] = 0
            st["down_until"] = 0.0
            return
        st["fails"] += 1
        if st["fails"] >= USGS_SOURCE_TRIP:
            st["fails"] = 0
            st["down_until"] = time.time() + USGS_SOURCE_COOLDOWN_S
            print(f"[usgs] {src} failed {USGS_SOURCE_TRIP} requests in a row — "
                  f"preferring the other source for {USGS_SOURCE_COOLDOWN_S // 60} min")


def usgs_source_status() -> dict:
    """For /health: which source is preferred now, and each one's record."""
    now, preferred = time.time(), _source_order()[0]       # takes the lock itself
    with _SOURCE_LOCK:
        return {"configured_primary": USGS_SOURCE,
                "preferred_now": preferred,
                "sources": {s: {"requests_ok": v["ok"], "requests_failed": v["failed"],
                                "demoted_for_s": max(0, round(v["down_until"] - now))}
                            for s, v in _SOURCE_STATE.items()}}


def _waterdata_headers() -> dict:
    h = dict(_HTTP_HEADERS)
    key = os.environ.get("FLOODWATCH_USGS_API_KEY", "").strip()
    if key:
        h["X-Api-Key"] = key
    return h


def _waterdata_items(collection: str, params: dict) -> List[dict]:
    """Every feature of an OGC items query, following `next` pages."""
    import requests
    url, q, out = f"{USGS_WATERDATA_URL}/{collection}/items", dict(params, f="json"), []
    for _ in range(20):
        r = requests.get(url, params=q, timeout=60, headers=_waterdata_headers())
        r.raise_for_status()
        d = r.json()
        out.extend(d.get("features", []))
        nxt = next((l.get("href") for l in d.get("links", []) if l.get("rel") == "next"), None)
        if not nxt:
            return out
        url, q = nxt, None
    raise RuntimeError(f"{collection}: more than 20 pages")


def load_series_map() -> Dict[str, tuple]:
    """
    scripts/75's map: site -> (new-API series id, lat, lon) for every gauge
    whose legacy readings a new-API series reproduces exactly. A gauge that
    is in the map but has no matched series maps to None — it is never
    guessed from the Primary flag, which was the wrong sensor at ~20 gauges.
    """
    path = DATA_DIR / "raw/usgs_series_map.csv"
    if not path.exists():
        return {}
    import csv
    out: Dict[str, tuple] = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            sid = str(r["station_id"]).strip()
            sid = sid.zfill(8) if len(sid) <= 8 else sid.zfill(10)
            try:
                lat, lon = float(r["latitude"]), float(r["longitude"])
            except (TypeError, ValueError):
                lat = lon = None
            if r["status"] == "matched":
                out[sid] = (r["time_series_id"], lat, lon)
            elif r["status"] == "no_match":
                out[sid] = (None, lat, lon)
    return out


USGS_SERIES_MAP = load_series_map()
_SERIES_MAP_MTIME = None


def _refresh_series_map() -> None:
    """Pick up a re-run of scripts/75 without a restart."""
    global USGS_SERIES_MAP, _SERIES_MAP_MTIME
    try:
        m = (DATA_DIR / "raw/usgs_series_map.csv").stat().st_mtime
    except OSError:
        return
    if _SERIES_MAP_MTIME is None:
        _SERIES_MAP_MTIME = m
    elif m != _SERIES_MAP_MTIME:
        USGS_SERIES_MAP, _SERIES_MAP_MTIME = load_series_map(), m
        print(f"[usgs] series map reloaded: {len(USGS_SERIES_MAP)} gauges")


def _series_map_age_days() -> Optional[float]:
    try:
        return round((time.time() - (DATA_DIR / "raw/usgs_series_map.csv").stat().st_mtime) / 86400, 1)
    except OSError:
        return None


def _waterdata_primary(sites: List[str]) -> Dict[str, tuple]:
    """
    site -> (the series to read or None, lat, lon). scripts/75's map first;
    for gauges not in it, the series USGS flags Primary (looked up, cached a day).
    """
    _refresh_series_map()
    mapped = {s: USGS_SERIES_MAP[s] for s in sites if s in USGS_SERIES_MAP}
    sites = [s for s in sites if s not in mapped]
    if not sites:
        return mapped
    now = time.time()
    with _SOURCE_LOCK:
        missing = [s for s in sites
                   if s not in _WD_PRIMARY or now - _WD_PRIMARY[s][0] > _WD_PRIMARY_TTL_S]
    if missing:
        found: Dict[str, tuple] = {}
        for f in _waterdata_items("time-series-metadata", {
                "monitoring_location_id": ",".join(f"USGS-{s}" for s in missing),
                "parameter_code": "00065", "statistic_id": "00011", "primary": "Primary",
                "properties": "monitoring_location_id,end", "limit": 10000}):
            sid = str(f.get("properties", {}).get("monitoring_location_id", ""))[5:]
            end = f["properties"].get("end") or ""
            coords = (f.get("geometry") or {}).get("coordinates") or [None, None]
            if sid and (sid not in found or end > found[sid][3]):
                found[sid] = (f.get("id"), coords[1], coords[0], end)
        with _SOURCE_LOCK:
            for s in missing:
                tsid, lat, lon, _ = found.get(s, (None, None, None, ""))
                _WD_PRIMARY[s] = (now, tsid, lat, lon)
    with _SOURCE_LOCK:
        return {**mapped, **{s: _WD_PRIMARY[s][1:] for s in sites}}


def _request_waterdata(chunk: List[str], period: str) -> List[dict]:
    """
    One chunk from the OGC continuous collection, reshaped into legacy NWIS
    timeSeries entries so the merge, cache and parser cannot tell the sources
    apart. A site with no primary-series record keeps its readings only if it
    has exactly one series (otherwise there is no telling which sensor is
    the one legacy served).
    """
    primary = _waterdata_primary(chunk)
    by_site: Dict[str, Dict[str, list]] = {}
    for f in _waterdata_items("continuous", {
            "monitoring_location_id": ",".join(f"USGS-{s}" for s in chunk),
            "parameter_code": "00065", "time": period, "skipGeometry": "true",
            "properties": "monitoring_location_id,time_series_id,time,value", "limit": 50000}):
        p = f.get("properties", {})
        sid = str(p.get("monitoring_location_id", ""))[5:]
        by_site.setdefault(sid, {}).setdefault(p.get("time_series_id"), []).append(p)
    out = []
    for sid, series in by_site.items():
        tsid, lat, lon = primary.get(sid, (None, None, None))
        if tsid is not None:
            pts = series.get(tsid)
        elif sid in USGS_SERIES_MAP:                 # mapped, but no series matched legacy
            pts = None
        elif len(series) == 1:
            pts = next(iter(series.values()))
        else:
            pts = None
        if not pts:
            continue
        if lat is None or lon is None:
            st = STAGES.get(sid, {})
            lat, lon = st.get("latitude"), st.get("longitude")
        if lat is None or lon is None:
            continue
        values = [{"value": p["value"], "dateTime": p["time"]}
                  for p in sorted(pts, key=lambda p: p.get("time") or "")
                  if p.get("value") is not None and p.get("time")]
        out.append({"sourceInfo": {"siteCode": [{"value": sid}],
                                   "geoLocation": {"geogLocation": {"latitude": lat, "longitude": lon}}},
                    "values": [{"value": values}], "source": "waterdata"})
    return out


def _request_nwis(chunk: List[str], period: str) -> List[dict]:
    import requests
    r = requests.get(USGS_NWIS_IV_URL, params={
        "sites":       ",".join(chunk),
        "parameterCd": "00065",
        "period":      period,
        "format":      "json",
    }, timeout=60, headers=_HTTP_HEADERS)
    r.raise_for_status()
    return r.json().get("value", {}).get("timeSeries", [])


_USGS_REQUEST = {"nwis": _request_nwis, "waterdata": _request_waterdata}


def fetch_live_usgs_batch(station_ids: List[str], allow_cached: bool = True) -> Dict[str, dict]:
    """
    Fetch 48h of 15-min gauge readings for MANY stations in as few USGS
    requests as possible — USGS's `sites` param accepts a comma-separated
    list, so N stations costs one request per ~90 sites instead of N
    requests. Used for upstream-gauge context on a single forecast and for
    the /counties bulk endpoints, where doing this one station at a time
    would be both slow and liable to get rate-limited.

    Incremental: see _RAW_IV. With allow_cached (the default, used by the
    statewide sweep and bulk endpoints), a site USGS fails to answer this
    time is still returned from its cached series — its reading timestamp is
    the last one actually received, so assess_data_quality() reports it
    STALE/OUTAGE and caps confidence, rather than the gauge vanishing from
    the map. allow_cached=False (a single /live request) returns only what
    USGS answered just now.
    """
    results: Dict[str, dict] = {}
    if not station_ids:
        return results

    CHUNK = 90
    RETRY_BACKOFF_S = 3.0
    unique_ids = list(dict.fromkeys(station_ids))  # de-dupe, preserve order
    now = _utcnow().replace(tzinfo=None)

    with _RAW_IV_LOCK:
        cached = {sid: _RAW_IV.get(sid) for sid in unique_ids}
    incremental, full = [], []
    for sid in unique_ids:
        newest = _newest_reading(cached[sid]) if cached[sid] else None
        # a full window every few hours: USGS flags bad readings after the
        # fact (-999999, "equipment malfunction"), and an incremental answer
        # only covers its own span — the Rio Grande at Rio Grande Village kept
        # two days of a failed sensor's readings that USGS had withdrawn
        stale_full = time.time() - _LAST_FULL.get(sid, 0) > USGS_FULL_REFRESH_H * 3600
        if (newest is not None and not stale_full
                and (now - newest).total_seconds() / 3600 < USGS_INCREMENTAL_MAX_AGE_H):
            incremental.append(sid)
        else:
            full.append(sid)
    answered: set = set()

    def fetch_chunk(chunk: List[str], period: str) -> bool:
        """True if either source answered; results are merged in place."""
        series, used, tried = None, None, []
        for src in _source_order():
            tried.append(src)
            try:
                series = _USGS_REQUEST[src](chunk, period)
            except Exception as e:
                _source_result(src, False)
                print(f"[usgs] {src}: chunk of {len(chunk)} ({period}) failed: "
                      f"{type(e).__name__}: {str(e)[:120]}")
                continue
            _source_result(src, True)
            used = src
            break
        if series is None:
            return False

        def take(series_, full_window=(period != USGS_INCREMENTAL_PERIOD)):
            for ts in series_:
                try:
                    site_id = ts["sourceInfo"]["siteCode"][0]["value"]
                except (KeyError, IndexError):
                    continue
                with _RAW_IV_LOCK:
                    merged = _merge_timeseries(_RAW_IV.get(site_id), ts, now)
                    _RAW_IV[site_id] = merged
                answered.add(site_id)
                if full_window:
                    _LAST_FULL[site_id] = time.time()
                parsed = _parse_usgs_timeseries(merged)
                if parsed is not None:
                    results[site_id] = parsed
        take(series)
        # A source can answer and still leave sites out. Failover used to
        # happen only when the whole request raised, so a gauge the legacy
        # feed dropped (its wind-down to Feb 2027) aged into OUTAGE while
        # /health called the source healthy (review 2026-10-18). Ask the
        # other source for sites missing and not heard from in 90 min.
        stale_cut = now - timedelta(minutes=90)
        missing = [sid for sid in chunk if sid not in answered
                   and ((_newest_reading(cached[sid]) if cached.get(sid) else None) or datetime.min) < stale_cut]
        others = [x for x in _source_order() if x not in tried]   # one that just failed: not again
        with _SOURCE_LOCK:
            # a source in its cooldown is not asked: a hanging one would add a
            # timeout to every chunk of every sweep (regression review)
            others = [x for x in others if _SOURCE_STATE[x]["down_until"] <= time.time()]
        if missing and others:
            try:
                extra = _USGS_REQUEST[others[0]](missing, f"PT{USGS_WINDOW_H}H")
                _source_result(others[0], True)
            except Exception as e:
                _source_result(others[0], False)
                print(f"[usgs] {others[0]}: {len(missing)} site(s) {used} left out also failed: "
                      f"{type(e).__name__}: {str(e)[:120]}")
                extra = []
            before = len(answered)
            take(extra, full_window=True)
            if len(answered) > before:
                print(f"[usgs] {others[0]} answered {len(answered) - before} of {len(missing)} "
                      f"site(s) {used} left out")
        # A successful incremental request omits sites with no readings in
        # the period. That is USGS saying "nothing new", not a failure: keep
        # the cached series (its timestamp ages it honestly) rather than let
        # a quiet gauge vanish from the map.
        for sid in chunk:
            if sid not in answered and cached.get(sid):
                answered.add(sid)
                parsed = _parse_usgs_timeseries(cached[sid])
                if parsed is not None:
                    results[sid] = parsed
        return True

    # A failed chunk used to be swallowed whole and silently: 90 gauges would
    # simply not exist in the response, and on the statewide sweep that meant
    # ~150 of 800 vanishing from the map with no error anywhere. A gauge that
    # disappears without a word is the worst failure this system can have —
    # an empty space on the map reads as "no gauge here", not "we could not
    # reach it". So: log it, then retry the failed sites in smaller pieces,
    # since a chunk that times out at 90 often succeeds at 30.
    failed: List[tuple] = []
    for ids, period in ((incremental, USGS_INCREMENTAL_PERIOD), (full, f"PT{USGS_WINDOW_H}H")):
        for i in range(0, len(ids), CHUNK):
            chunk = ids[i:i + CHUNK]
            if not fetch_chunk(chunk, period):
                failed.extend((sid, period) for sid in chunk)

    if failed:
        # Back off before retrying. Nearly every observed failure is a USGS
        # 503, which means we are being rate-limited, and an immediate retry
        # of the same sites is simply a second helping of the same answer —
        # measured: 17 503s in one sweep and 6 gauges still lost after a
        # zero-delay retry.
        time.sleep(RETRY_BACKOFF_S)
        print(f"[usgs] retrying {len(failed)} site(s) in smaller chunks "
              f"after {RETRY_BACKOFF_S}s")
        RETRY_CHUNK = 30
        for period in {p for _, p in failed}:
            ids = [sid for sid, p in failed if p == period]
            for i in range(0, len(ids), RETRY_CHUNK):
                fetch_chunk(ids[i:i + RETRY_CHUNK], period)

    still_failed = [sid for sid, _ in failed if sid not in answered]
    from_cache = 0
    if allow_cached:
        for sid in still_failed:
            if cached.get(sid):
                parsed = _parse_usgs_timeseries(cached[sid])
                if parsed is not None:
                    results[sid] = parsed
                    from_cache += 1
    if still_failed:
        # Named, not just counted. "3 gauges unreachable" is a number;
        # knowing WHICH ones is what lets someone check whether the one
        # that matters today is among them.
        print(f"[usgs] {len(still_failed)} site(s) unreachable after retry "
              f"({from_cache} served from their last good series, marked stale "
              f"by age): {','.join(sorted(still_failed)[:20])}"
              f"{' …' if len(still_failed) > 20 else ''}")
    if incremental or full:
        print(f"[usgs] {len(incremental)} incremental ({USGS_INCREMENTAL_PERIOD}), "
              f"{len(full)} full (PT{USGS_WINDOW_H}H), {len(answered)} answered")
    return results


def fetch_live_usgs(station_id: str) -> Optional[dict]:
    """Fetch 48h of 15-min gauge readings for a single station from USGS NWIS."""
    # allow_cached=False: a single-gauge /live request is the "live USGS on
    # every forecast request" non-negotiable, so it gets what USGS answers
    # now or nothing — never the sweep's fallback.
    batch = fetch_live_usgs_batch([station_id], allow_cached=False)
    result = batch.get(station_id)
    if result is None:
        return None
    return {"station_id": station_id, **result}


# Upstream-gauge live reads, cached briefly: unlike the main station reading
# (always fetched fresh per the real-time non-negotiable), upstream context
# is a supporting signal, and USGS gauge height itself only updates every
# ~15-60min — repeated identical fetches within a short window are pure
# waste. Discovered via fuzz-testing /forecast/batch: 50 identical readings
# timed out at 30s because each one refetched the same ~3 upstream gauges
# from scratch with zero caching (unlike precip, which already had a TTL).
_UPSTREAM_CACHE: Dict[str, tuple] = {}   # station_id -> (fetched_at, live_dict_or_None)
_UPSTREAM_CACHE_TTL_S = 300               # 5 min


def fetch_live_usgs_batch_cached(station_ids: List[str]) -> Dict[str, dict]:
    now = time.time()
    result: Dict[str, dict] = {}
    to_fetch = []
    for sid in station_ids:
        cached = _UPSTREAM_CACHE.get(sid)
        if cached is not None and (now - cached[0]) < _UPSTREAM_CACHE_TTL_S:
            if cached[1] is not None:
                result[sid] = cached[1]
        else:
            to_fetch.append(sid)

    if to_fetch:
        fresh = fetch_live_usgs_batch(to_fetch)
        for sid in to_fetch:
            live = fresh.get(sid)
            _UPSTREAM_CACHE[sid] = (now, live)
            if live is not None:
                result[sid] = live

    return result


# ─── Live Precipitation (ASOS via Iowa Environmental Mesonet) ────────────────

_PRECIP_CACHE: Dict[str, tuple] = {}   # icao -> (fetched_at, hourly_precip_in list)
_PRECIP_CACHE_TTL_S = 900              # 15 min — IEM rate-limits aggressively,
                                        # and ASOS itself only reports ~hourly,
                                        # so refetching more often adds nothing.


# "No data" is cached too, briefly. Profiled 2026-10-05: 81% of a sweep's
# forecast phase was IEM requests made one at a time inside the per-gauge
# loop, because an ASOS station with no reports returned None, None was never
# cached, and every gauge mapped to that station asked again — every sweep.
# A shorter TTL than for real data, so a transient failure is retried soon.
_PRECIP_NEG_TTL_S = 600


def _precip_cache_fresh(icao: str, now: float) -> bool:
    cached = _PRECIP_CACHE.get(icao)
    if cached is None:
        return False
    ttl = _PRECIP_CACHE_TTL_S if cached[1] is not None else _PRECIP_NEG_TTL_S
    return (now - cached[0]) < ttl


def fetch_live_precip(icao: str) -> Optional[dict]:
    """
    Fetch the last 48h of hourly precipitation (inches) for one ASOS station
    and roll it up into the same precip_* features script 12 computes from
    the historical archive. Cached per-ICAO (see _PRECIP_CACHE_TTL_S) since
    many USGS gauges share the same nearest ASOS station and IEM's live
    endpoint starts returning "Too many requests" within seconds of rapid
    repeated calls.
    """
    now = time.time()
    if _precip_cache_fresh(icao, now):
        hourly = _PRECIP_CACHE[icao][1]
        if hourly is None:
            return None
    else:
        hourly = _fetch_live_precip_uncached(icao)
        _PRECIP_CACHE[icao] = (now, hourly)
        if hourly is None:
            return None

    arr = np.array(hourly, dtype=float)
    n = len(arr)

    def _sum_last(hrs):
        return float(np.nansum(arr[-hrs:])) if n > 0 else 0.0

    def _max_hourly_last(hrs):
        return float(np.nanmax(arr[-hrs:])) if n > 0 else 0.0

    return {
        "precip_1h":  _sum_last(1),
        "precip_3h":  _sum_last(3),
        "precip_6h":  _sum_last(6),
        "precip_12h": _sum_last(12),
        "precip_24h": _sum_last(24),
        "precip_48h": _sum_last(48),
        "max_hourly_precip_6h":  _max_hourly_last(6),
        "max_hourly_precip_24h": _max_hourly_last(24),
        "has_precip_data": 1.0,
    }


IEM_ASOS_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
PRECIP_BATCH_SIZE = 50


def _hourly_precip_from_rows(rows: List[tuple], end: datetime) -> Optional[list]:
    """
    48 hourly precip totals (oldest first) from one station's (timestamp,
    value) report strings, or None if there were no reports at all.

    ASOS reports p01i every ~5min; script 12's historical pipeline does
    `.resample("1h").sum()` over all sub-hourly reports in each clock hour, so
    live has to sum here too — not just keep the latest reading — or these
    features won't mean what the model was trained to expect (verified
    against data/raw/precipitation/asos/*.parquet, which shows hourly maxes up
    to 18in from exactly this summing). Shared by the single-station and the
    batched fetch so the two cannot drift apart.
    """
    hourly = {}
    for ts_str, val_str in rows:
        try:
            ts = datetime.strptime(ts_str.strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        try:
            val = 0.0 if val_str.strip() in ("M", "T", "") else float(val_str)
        except ValueError:
            continue
        hour_bucket = ts.replace(minute=0, second=0)
        hourly[hour_bucket] = hourly.get(hour_bucket, 0.0) + val
    if not hourly:
        return None
    # Contiguous 48-point series ending at the current hour, zero-filling any
    # hour with no report (dry hours just aren't logged).
    end_hour = end.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    return [hourly.get(end_hour - timedelta(hours=i), 0.0) for i in range(47, -1, -1)]


def _parse_asos_csv(text: str) -> Dict[str, List[tuple]]:
    """IEM ASOS CSV ("AUS,2026-07-13 20:45,0.02") -> {station: [(ts, value), ...]}."""
    out: Dict[str, List[tuple]] = {}
    lines = [l for l in text.strip().splitlines() if l and not l.startswith("#")]
    for line in lines[1:]:                      # first line is the header
        parts = line.split(",")
        if len(parts) < 3:
            continue
        out.setdefault(parts[0].strip(), []).append((parts[1], parts[2]))
    return out


def _asos_request(stations: List[str], end: datetime, timeout: int):
    import requests
    start = end - timedelta(hours=48)
    params = [("station", st) for st in stations] + list({
        "data": "p01i",
        "year1": start.year, "month1": start.month, "day1": start.day,
        "year2": end.year, "month2": end.month, "day2": end.day,
        "tz": "UTC", "format": "comma", "latlon": "no",
        "direct": "no", "report_type": "1",
    }.items())
    r = requests.get(IEM_ASOS_URL, params=params, timeout=timeout)
    r.raise_for_status()
    return r.text


def _fetch_live_precip_uncached(icao: str) -> Optional[list]:
    """Hit IEM's ASOS endpoint for the last 48h, return an hourly precip-inches
    list (oldest first, zero-filled for any missing hour) or None on failure."""
    try:
        end = _utcnow()
        rows = _parse_asos_csv(_asos_request([icao], end, timeout=20)).get(icao)
        return _hourly_precip_from_rows(rows, end) if rows else None
    except Exception:
        return None


def _fetch_live_precip_batch(icaos: List[str]) -> Dict[str, list]:
    """
    The same series for many ASOS stations in a few requests.

    A statewide sweep needs ~150 ASOS stations, and fetching them one request
    at a time with a politeness delay was the slowest part of a sweep that
    ran ~20 min against a 15-min interval. IEM's endpoint takes repeated
    `station=` parameters and returns one CSV keyed by station. Stations that
    a batch does not return are simply absent here; the caller falls back to
    the single-station fetch for them.
    """
    out: Dict[str, list] = {}
    end = _utcnow()
    for i in range(0, len(icaos), PRECIP_BATCH_SIZE):
        chunk = icaos[i:i + PRECIP_BATCH_SIZE]
        try:
            by_station = _parse_asos_csv(_asos_request(chunk, end, timeout=90))
        except Exception as e:
            print(f"[precip] batch of {len(chunk)} failed ({e}); falling back per station")
            continue
        for icao in chunk:
            series = _hourly_precip_from_rows(by_station.get(icao) or [], end)
            if series is not None:
                out[icao] = series
        time.sleep(1.0)
    return out


def _prefetch_precip_for_stations(station_ids: List[str], delay_s: float = 0.15) -> None:
    """
    Populate _PRECIP_CACHE for every unique ASOS station these station_ids
    need, BEFORE the main per-station feature-building loop runs — a
    statewide sweep over ~800 USGS gauges maps down to only ~150 distinct
    ASOS stations (many gauges share the nearest one), but on a cold cache
    that's still ~150 real IEM requests. Doing them here with a small delay
    between each avoids IEM's aggressive rate limiting; every station's own
    per-request precip fetch inside _live_precip_and_upstream_features then
    just hits this now-warm cache instead of calling out to IEM itself.
    """
    now = time.time()
    icaos = set()
    for sid in station_ids:
        lookup_id = sid.lstrip("0") or sid
        icao = ASOS_MAP.get(lookup_id)
        if icao:
            icaos.add(icao)

    stale = [icao for icao in sorted(icaos) if not _precip_cache_fresh(icao, time.time())]
    for icao, hourly in _fetch_live_precip_batch(stale).items():
        _PRECIP_CACHE[icao] = (time.time(), hourly)

    # Whatever the batch did not return, the old way — so a batch failure
    # costs speed, never coverage.
    for icao in stale:
        if _precip_cache_fresh(icao, time.time()):
            continue
        _PRECIP_CACHE[icao] = (time.time(), _fetch_live_precip_uncached(icao))
        time.sleep(delay_s)


def _prefetch_upstream_live_for_stations(station_ids: List[str]) -> None:
    """
    One deduped fetch_live_usgs_batch() call across the union of every
    station's upstream gauge IDs, instead of each station's forecast fetching
    its own <=3 upstream gauges piecemeal (fetch_live_usgs_batch_cached is
    still per-individual-station-id cached, so this just front-loads all of
    them into that same cache in one or two batched USGS requests rather
    than ~800 tiny ones during a statewide sweep).
    """
    now = time.time()
    all_upstream_ids = set()
    for sid in station_ids:
        lookup_id = sid.lstrip("0") or sid
        for slot in _upstream_slots(sid, lookup_id):
            if not slot["fallback"]:
                all_upstream_ids.add(slot["upstream_id"])

    to_fetch = [
        uid for uid in all_upstream_ids
        if uid not in _UPSTREAM_CACHE or (now - _UPSTREAM_CACHE[uid][0]) >= _UPSTREAM_CACHE_TTL_S
    ]
    if not to_fetch:
        return
    fresh = fetch_live_usgs_batch(to_fetch)
    for uid in to_fetch:
        _UPSTREAM_CACHE[uid] = (now, fresh.get(uid))


def _live_precip_and_upstream_features(
    station_id: str,
    current: float,
    rate_3h: float,
    max_12h: float,
    max_24h: float,
    action_stage: float,
) -> dict:
    """
    Real live values for the ~1/3 of the model's feature space (precip +
    upstream-gauge features) that build_features_from_live_series/
    build_forecast_features previously hardcoded to zero. Falls back to
    the same zero-filled defaults (with the *_has_data flags off) for
    anything that can't be fetched — station not in the ASOS/upstream
    maps, live fetch failure, etc. — rather than raising, since a partial
    forecast is much more useful than none.
    """
    lookup_id = station_id.lstrip("0") or station_id
    feats: Dict[str, float] = {}

    # Precipitation
    icao = ASOS_MAP.get(lookup_id)
    precip = fetch_live_precip(icao) if icao else None
    if precip is not None:
        feats.update(precip)
    else:
        for col in ["precip_1h", "precip_3h", "precip_6h", "precip_12h",
                    "precip_24h", "precip_48h", "max_hourly_precip_6h", "max_hourly_precip_24h"]:
            feats[col] = 0.0
        feats["has_precip_data"] = 0.0

    # Upstream gauges, slot by slot exactly as scripts/12 filled them for
    # training (UPSTREAM_LAYOUT, from scripts/51) — which gauge sits in each
    # slot, and whether the model learned that slot from real readings or
    # from scripts/12's own-height fallback.
    layout = _upstream_slots(station_id, lookup_id)
    upstream_ids = [slot["upstream_id"] for slot in layout if not slot["fallback"]]
    upstream_live = fetch_live_usgs_batch_cached(upstream_ids) if upstream_ids else {}

    surge_flag = 0.0
    for i in range(1, 4):
        prefix = f"up{i}"
        slot = layout[i - 1] if i <= len(layout) else None
        if slot is None:
            # no upstream series in training: own rate and maxima, has_data 0
            feats[f"{prefix}_height"]   = current
            feats[f"{prefix}_rate_3h"]  = rate_3h
            feats[f"{prefix}_max_6h"]   = max_12h
            feats[f"{prefix}_max_24h"]  = max_24h
            feats[f"{prefix}_travel_h"] = 0.0
            feats[f"{prefix}_has_data"] = 0.0
            continue
        up_live = None if slot["fallback"] else upstream_live.get(slot["upstream_id"])
        if up_live and up_live.get("heights_1h"):
            up_h = np.array(up_live["heights_1h"], dtype=float)
            up_curr  = float(np.nanmean(up_h[-3:]))
            up_prev3 = float(np.nanmean(up_h[-6:-3])) if len(up_h) >= 6 else up_curr
            feats[f"{prefix}_height"]   = up_curr
            feats[f"{prefix}_rate_3h"]  = up_curr - up_prev3
            feats[f"{prefix}_max_6h"]   = float(np.nanmax(up_h[-6:]))
            feats[f"{prefix}_max_24h"]  = float(np.nanmax(up_h[-24:])) if len(up_h) >= 24 else float(np.nanmax(up_h))
            # For upstream_wave() only — underscore keys are never model inputs
            # (X is built from feature_cols by name).
            # how old the upstream reading is: a gauge that went dark at its
            # crest freezes there, and must not keep raising a wave (scripts/83)
            up_t = _parse_usgs_dt((up_live.get("timestamp") or "").replace("Z", "+00:00"))
            if up_t is not None:
                feats[f"_{prefix}_age_min"] = (_utcnow().replace(tzinfo=None) - up_t).total_seconds() / 60
            recent = up_live.get("recent_heights") or []
            if len(recent) >= 2 and len(up_h) >= 4:
                feats[f"_{prefix}_raw_height"]  = float(min(recent[-2:]))
                feats[f"_{prefix}_raw_rise_3h"] = float(min(recent[-2:]) - up_h[-4])
            # surge is judged against the UPSTREAM gauge's own action stage,
            # as scripts/12 does, falling back to this station's
            up_action = _get_stage(slot["upstream_id"], "action_stage")
            if up_action is None:
                up_action = action_stage
            if up_action is not None and up_curr >= up_action:
                surge_flag = 1.0
        else:
            # scripts/12's in-slot fallback: a loaded upstream with no reading
            # in the window reads as this station's height, rate 0 (NaN, then
            # fillna), maxima = current — and has_data stays 1
            feats[f"{prefix}_height"]   = current
            feats[f"{prefix}_rate_3h"]  = 0.0
            feats[f"{prefix}_max_6h"]   = current
            feats[f"{prefix}_max_24h"]  = current
        feats[f"{prefix}_travel_h"] = slot["travel_h"]
        feats[f"{prefix}_has_data"] = 1.0

    feats["upstream_surge_flag"] = surge_flag
    return feats


def build_features_from_live_series(
    heights_1h: list,
    station_id: str,
    lat: float,
    lon: float,
    ts_str: str,
) -> dict:
    """
    Build exact same feature vector as script 12's build_sample_features().
    Uses the raw 48-hr hourly series so all lags/rolling stats are accurate.
    """
    h = np.array(heights_1h, dtype=float)
    current  = float(h[-1])
    prev_1h  = float(h[-2])  if len(h) >= 2  else current
    prev_3h  = float(h[-4])  if len(h) >= 4  else current
    prev_6h  = float(h[-7])  if len(h) >= 7  else current
    prev_12h = float(h[-13]) if len(h) >= 13 else current
    prev_24h = float(h[-25]) if len(h) >= 25 else current

    rate_1h  = current - prev_1h
    rate_3h  = current - prev_3h
    rate_6h  = current - prev_6h
    rate_12h = current - prev_12h
    rate_24h = current - prev_24h

    max_12h = float(np.nanmax(h[-12:])) if len(h) >= 12 else current
    max_24h = float(np.nanmax(h[-24:])) if len(h) >= 24 else current
    max_48h = float(np.nanmax(h))
    min_12h = float(np.nanmin(h[-12:])) if len(h) >= 12 else current
    min_24h = float(np.nanmin(h[-24:])) if len(h) >= 24 else current

    # Long-term station statistics, as trained (scripts/50). The 48 h window
    # is only a last resort for a gauge with no training record: it is NOT
    # what the model learned these features as (load_static_features()).
    static = STATIC_FEATURES.get(_norm_sid(station_id), {})
    hist_p10  = static.get("hist_p10",  float(np.percentile(h, 10)))
    hist_p25  = static.get("hist_p25",  float(np.percentile(h, 25)))
    hist_p50  = static.get("hist_p50",  float(np.percentile(h, 50)))
    hist_p75  = static.get("hist_p75",  float(np.percentile(h, 75)))
    hist_p90  = static.get("hist_p90",  float(np.percentile(h, 90)))
    hist_mean = static.get("hist_mean", float(np.nanmean(h)))
    hist_std  = static.get("hist_std",  float(np.nanstd(h)))

    stages = STAGES.get(station_id, {})
    action   = _get_stage(station_id, "action_stage")
    minor    = _get_stage(station_id, "minor_stage")
    moderate = _get_stage(station_id, "moderate_stage")
    major    = _get_stage(station_id, "major_stage")

    # scripts/12 measures these against the action stage, or, where NWS set
    # none, against the gauge's long-term 75th percentile (else 10 ft)
    action_ref = action if action is not None else (hist_p75 if static else 10.0)
    depth_above_action = current - action_ref
    n_above_action = float(np.sum(h >= action_ref)) / len(h)
    pct_rank = float(np.clip((current - hist_p10) / max(hist_p90 - hist_p10, 0.001), 0.0, 1.0))
    accel = rate_1h - (prev_1h - prev_3h)

    try:
        ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        ts = _utcnow()

    doy   = ts.timetuple().tm_yday
    month = ts.month
    hour  = ts.hour
    year  = ts.year

    stage_meta = {**STAGES.get(station_id, {}), **static}
    drain_area = float(stage_meta.get("drainage_area_sq_mi") or 0)

    feats = {
        "current_height":    current,
        "log_height":        math.log1p(max(0, current)),
        "depth_above_action": depth_above_action,
        "pct_rank":          pct_rank,
        "rate_1h":   rate_1h,
        "rate_3h":   rate_3h,
        "rate_6h":   rate_6h,
        "rate_12h":  rate_12h,
        "rate_24h":  rate_24h,
        "accel_1h":  accel,
        "max_12h":   max_12h,
        "max_24h":   max_24h,
        "max_48h":   max_48h,
        "min_12h":   min_12h,
        "min_24h":   min_24h,
        "range_24h": max_24h - min_24h,
        "frac_above_action_48h": n_above_action,
        "rising":    float(rate_3h > 0),
        "hour":      hour,
        "month":     month,
        "year":      year,
        "doy":       doy,
        "month_sin":      math.sin(2 * math.pi * month / 12),
        "month_cos":      math.cos(2 * math.pi * month / 12),
        "hour_sin":       math.sin(2 * math.pi * hour / 24),
        "hour_cos":       math.cos(2 * math.pi * hour / 24),
        "doy_sin":        math.sin(2 * math.pi * doy / 366),
        "doy_cos":        math.cos(2 * math.pi * doy / 366),
        "hurricane_season":    int(month in [6, 7, 8, 9, 10]),
        "spring_flood_season": int(month in [3, 4, 5]),
        "latitude":           lat,
        "longitude":          lon,
        "drainage_area_sq_mi": drain_area,
        "log_drain_area":     math.log1p(drain_area),
        "elevation_ft":       stage_meta.get("elevation_ft", 500.0) or 500.0,
        "coastal_flag":       int(lat < 29.5),
        "hill_country_flag":  int(29.5 <= lat <= 31.5 and -100 <= lon <= -98),
        "action_stage":   _feat(action),
        "minor_stage":    _feat(minor),
        "moderate_stage": _feat(moderate),
        "major_stage":    _feat(major),
        "hist_p10":  hist_p10,
        "hist_p25":  hist_p25,
        "hist_p50":  hist_p50,
        "hist_p75":  hist_p75,
        "hist_p90":  hist_p90,
        "hist_mean": hist_mean,
        "hist_std":  hist_std,
    }

    # Lagged heights — exact same indexing as script 12
    for lag in [1, 2, 3, 6, 12, 24, 36, 48]:
        idx = len(h) - lag
        feats[f"height_lag_{lag}h"] = float(h[max(0, idx)]) if idx >= 0 else float(h[0])

    feats.update(_live_precip_and_upstream_features(
        station_id, current, rate_3h, max_12h, max_24h, action,
    ))

    return feats


# ─── Endpoints ────────────────────────────────────────────────────────────────

def _dispatcher_status() -> Optional[dict]:
    """
    The alert dispatcher's last run, as scripts/48 records it — so a monitor
    watching /health sees alerting itself, not just the forecast API. `stale`
    once nothing has run for 35 min (the dispatcher runs every 15).
    """
    state_dir = Path(os.environ.get("FLOODWATCH_STATE_DIR") or (DATA_DIR.parent / "var"))
    try:
        st = json.loads((state_dir / "dispatch_status.json").read_text())
        last = datetime.strptime(st["last_run_utc"], "%Y-%m-%dT%H:%M:%SZ")
        st["age_minutes"] = round((_utcnow() - last).total_seconds() / 60, 1)
        st["stale"] = st["age_minutes"] > 35
        return st
    except (FileNotFoundError, json.JSONDecodeError, KeyError, ValueError, OSError):
        return None


def _live_skill() -> Optional[dict]:
    state_dir = Path(os.environ.get("FLOODWATCH_STATE_DIR") or (DATA_DIR.parent / "var"))
    try:
        return json.loads((state_dir / "live_skill.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def _ops_status() -> Optional[dict]:
    state_dir = Path(os.environ.get("FLOODWATCH_STATE_DIR") or (DATA_DIR.parent / "var"))
    try:
        return json.loads((state_dir / "ops_status.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def _stage_audit() -> Optional[dict]:
    """The weekly NWS flood-stage audit (scripts/71 via scripts/48), summarised."""
    state_dir = Path(os.environ.get("FLOODWATCH_STATE_DIR") or (DATA_DIR.parent / "var"))
    try:
        a = json.loads((state_dir / "nws_stage_audit.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    c = a.get("counts") or {}
    return {"fetched_utc": a.get("fetched_utc"), "same": c.get("same", 0),
            "revised": c.get("revised", 0), "dropped": c.get("dropped", 0),
            "new_official": c.get("new", 0), "nwps_errors": a.get("nwps_errors", 0),
            "revised_gauges": [r.get("station_id") for r in a.get("revised") or []][:20]}


def _statewide_health() -> dict:
    """
    The statewide sweep's own health. /health used to say "ok" whatever the
    sweep did, and in --counties mode the dispatcher never reads it, so a
    sweep failing every cycle was invisible to the heartbeat while the map
    and live verification went stale (review 2026-10-18).
    """
    with _STATEWIDE_CACHE_LOCK:
        cache = _STATEWIDE_CACHE
    age_s = None
    if cache is not None:
        try:
            age_s = int((_utcnow() - datetime.strptime(cache["generated_utc"], "%Y-%m-%dT%H:%M:%SZ"))
                        .total_seconds())
        except (KeyError, ValueError, TypeError):
            age_s = None
    stale = age_s is None or age_s > STATEWIDE_REFRESH_INTERVAL_S * 2.5
    return {
        "running": _STATEWIDE_LOOP_STARTED,
        "age_s": age_s, "stale": stale,
        "refresh_running_s": (None if _STATEWIDE_REFRESH_STARTED is None
                              else int(time.time() - _STATEWIDE_REFRESH_STARTED)),
        "forecast_count": (cache or {}).get("forecast_count"),
        "station_count": (cache or {}).get("station_count"),
        "not_forecast": len((cache or {}).get("not_forecast") or []),
        "without_live_data": (cache or {}).get("without_live_data"),
        "last_error": _STATEWIDE_LAST_ERROR,
    }


def _health_status(sw: dict) -> str:
    """"degraded" once the sweep has had time to land (40 min) and is stale or missing."""
    if not sw.get("running") or time.time() - API_STARTED_AT < 2400:
        return "ok"
    return "degraded" if sw.get("stale") else "ok"


@app.get("/health")
async def health():
    # async: answered on the event loop, not from the 40-thread pool that
    # /live and county forecasts fill on a busy day — scripts/48 restarts an
    # API that stops answering this, and must not kill a healthy busy one
    # (regression review 2026-10-18). Reads memory and small files only.
    sw = _statewide_health()
    return {
        "status":       _health_status(sw),
        "statewide":    sw,
        "model_loaded": BUNDLE is not None,
        "model_type":   BUNDLE["model_type"] if BUNDLE else "none",
        "stations_with_stages": len(STAGES),
        "mean_height_mae_ft":   TRAINING_SUMMARY.get("mean_height_mae_ft", "N/A"),
        # All-gauge classifier F1. Averages real NWS flood stages together
        # with estimated ones — use official_validation below for anything
        # user-facing.
        "mean_severity_f1":     TRAINING_SUMMARY.get("mean_severity_f1",   "N/A"),
        "official_validation":  OFFICIAL_VALIDATION,
        "alert_validation":     ALERT_VALIDATION,
        "disk_free_mb":         _disk_free_mb(),
        "uptime_s":             int(time.time() - API_STARTED_AT),
        # null when no dispatcher runs beside this API (tests, POST-only use)
        "dispatcher":           _dispatcher_status(),
        # rolling 7-day live verification (scripts/48 + scripts/72): each live
        # forecast scored against the reading h hours later, vs persistence
        "live_skill":           _live_skill(),
        # weekly: are our official flood stages still NWS's? (scripts/71)
        "nws_stage_audit":      _stage_audit(),
        # hourly slow-degradation check by scripts/48 (ops_problems)
        "ops":                  _ops_status(),
        # legacy WaterServices (retiring Q1 2027) vs the new Water Data API:
        # which one is answering, and whether one has been demoted
        "usgs_source":          {**usgs_source_status(), "series_map_gauges": len(USGS_SERIES_MAP),
                                 "series_map_age_days": _series_map_age_days()},
        "version": "1.0.0",
    }


def _disk_free_mb() -> Optional[int]:
    """
    Free space where the system writes (snapshot cache, alert state, audit
    log). 2026-10-07 the disk filled during a training run and the
    dispatcher died writing its state; nothing reported it but a traceback
    in a log. scripts/49 warns on this.
    """
    try:
        return int(shutil.disk_usage(DATA_DIR.resolve()).free // 2**20)
    except OSError:
        return None


def _nan_to_none(val):
    """A handful of stations have missing lat/lon/stage values that pandas
    stores as float NaN — Python's json encoder can't serialize that, so an
    unfiltered /stations call 500s the instant it hits one."""
    if isinstance(val, float) and math.isnan(val):
        return None
    return val


@app.get("/stations")
def list_stations(
    active_only: bool = Query(True, description="Only return stations with stage thresholds"),
    county:      Optional[str] = Query(None, description="Filter by county FIPS code"),
):
    """List Texas gauge stations with their current flood stage thresholds."""
    stations = []
    for sid, meta in STAGES.items():
        station = {
            "station_id":   sid,
            "station_name": meta.get("station_name", ""),
            "latitude":     _nan_to_none(meta.get("latitude")),
            "longitude":    _nan_to_none(meta.get("longitude")),
            "action_stage":   _nan_to_none(meta.get("action_stage")),
            "minor_stage":    _nan_to_none(meta.get("minor_stage")),
            "moderate_stage": _nan_to_none(meta.get("moderate_stage")),
            "major_stage":    _nan_to_none(meta.get("major_stage")),
            "source":       meta.get("source", "unknown"),
            # A gauge whose flood stages sit above the model's trained range
            # reports water-surface elevation, not stage above a local datum,
            # and scripts/12 excludes it from training. The API refuses a
            # forecast for it (422) rather than extrapolating, so say so here
            # instead of listing it as though it were serviceable.
            "live":         _stages_in_domain(sid, meta),
            "unsupported_reason": (
                None if _stages_in_domain(sid, meta)
                else "reports water-surface elevation; outside the model's "
                     "trained range, so no forecast is produced"
            ),
        }
        if county and meta.get("county_code", "")[:5] != county[:5]:
            continue
        stations.append(station)

    return {"count": len(stations), "stations": stations}


@app.post("/forecast", response_model=ForecastResponse)
def forecast(
    reading: GaugeReading,
    model: str = Query("xgboost", pattern="^(xgboost|lstm|ensemble)$",
                        description="xgboost (default — the shipped model). lstm / ensemble use an LSTM only "
                                     "if one was trained with the current model; none is, so they fall back "
                                     "to xgboost and say so in model_name"),
):
    """
    Generate a 6-hour flood severity forecast for one gauge station.

    Provide the current gauge reading plus optional historical context
    (rates of change, max heights). The more context you provide, the
    more accurate the forecast.
    """
    try:
        return run_forecast(reading, model_choice=model)
    except HTTPException:
        # A deliberate status (e.g. the 422 for a gauge outside the model's
        # trained range) must not be relabelled as an internal error by the
        # catch-all below — that turns a precise, actionable refusal into
        # "something broke".
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/forecast/batch", response_model=BatchForecastResponse)
def forecast_batch(req: BatchForecastRequest):
    """
    Generate forecasts for up to 50 gauge stations simultaneously.
    Ideal for county-level overview or regional dashboards.
    """
    if len(req.readings) > 50:
        raise HTTPException(status_code=400, detail="Maximum 50 stations per batch request")

    results   = []
    errors    = []
    alert_cnt = {k: 0 for k in ["NORMAL", "WATCH", "WARNING", "EMERGENCY"]}

    for raw in req.readings[:req.max_stations]:
        station_id = raw.get("station_id", "unknown")
        try:
            reading = GaugeReading(**raw)  # per-reading validation — see BatchForecastRequest
            fc = run_forecast(reading)
            results.append(fc)
            alert_cnt[fc.alert_level] = alert_cnt.get(fc.alert_level, 0) + 1
        except Exception as e:
            # Don't fail the whole batch for one bad station
            errors.append({"station_id": str(station_id), "error": str(e)})

    return BatchForecastResponse(
        forecasts=results,
        count=len(results),
        alert_summary=alert_cnt,
        errors=errors,
    )


# Short-lived response caches for the two endpoints that do real work per
# request: /live fetches from USGS every time, and a county forecast recomputes
# every gauge in it (Harris: over a minute). Exposed publicly, a client looping
# on either would exhaust the CPU or get this server's IP throttled by USGS.
# New gauge readings arrive at most every 15 min and the dispatcher polls every
# 15, so a minute (or five, for a county) changes no answer that matters.
# Errors are never cached. 0 disables (the test suite does).
LIVE_CACHE_S   = float(os.environ.get("FLOODWATCH_LIVE_CACHE_S", "60"))
COUNTY_CACHE_S = float(os.environ.get("FLOODWATCH_COUNTY_CACHE_S", "300"))
_RESPONSE_CACHE: Dict[tuple, tuple] = {}
_RESPONSE_CACHE_LOCK = threading.Lock()


_INFLIGHT: Dict[tuple, threading.Lock] = {}


def _cached(key: tuple, ttl: float, compute):
    if ttl > 0:
        # one computation per key at a time: identical requests arriving
        # together wait for the first instead of each recomputing it
        with _RESPONSE_CACHE_LOCK:
            lock = _INFLIGHT.setdefault(key, threading.Lock())
            if len(_INFLIGHT) > 4000:
                _INFLIGHT.clear()
                _INFLIGHT[key] = lock
        with lock:
            return _cached_compute(key, ttl, compute)
    return compute()


def _cached_compute(key: tuple, ttl: float, compute):
    now = time.time()
    if ttl > 0:
        with _RESPONSE_CACHE_LOCK:
            hit = _RESPONSE_CACHE.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = compute()
    if ttl > 0:
        with _RESPONSE_CACHE_LOCK:
            if len(_RESPONSE_CACHE) > 2000:      # bounded: drop the oldest half
                for k, _ in sorted(_RESPONSE_CACHE.items(), key=lambda kv: kv[1][0])[:1000]:
                    _RESPONSE_CACHE.pop(k, None)
            _RESPONSE_CACHE[key] = (now, value)
    return value


@app.get("/live/{station_id}")
def live_forecast(
    station_id: str,
    model: str = Query("xgboost", pattern="^(xgboost|lstm|ensemble)$",
                        description="xgboost (default — the shipped model). lstm / ensemble use an LSTM only "
                                     "if one was trained with the current model; none is, so they fall back "
                                     "to xgboost and say so in model_name"),
):
    """
    Fetch live USGS gauge data and immediately run a forecast.
    Pulls the last 48 hours of readings from USGS NWIS and builds
    exact same features as the training pipeline (script 12).
    Cached for LIVE_CACHE_S (60 s) per gauge and model.
    """
    if _norm_sid(station_id) not in _KNOWN_SIDS():
        # an id this system does not forecast never costs a USGS request
        raise HTTPException(status_code=404, detail=f"Unknown station {station_id}: "
                                                    f"not one of the {len(STAGES)} Texas gauges served")
    return _cached(("live", station_id, model), LIVE_CACHE_S,
                   lambda: _live_forecast_uncached(station_id, model))


def _KNOWN_SIDS() -> set:
    return {_norm_sid(s) for s in STAGES}


# ─── NWS river forecast beside ours ───────────────────────────────────────────
# FlowWatch sits beside NWS. At the 347 gauges that are also NWS forecast
# points (scripts/81: 306 official), /live carries NWS's current river
# forecast (api.water.noaa.gov/nwps) so an EM sees both. 16 Oct 2026, Pease
# River near Vernon: NWS forecast a 17.0 ft crest (its moderate stage); this
# model, with no upstream gauge there, forecast a flat 14.7 ft. Optional
# throughout: no map, a slow or failing NWPS, or no current forecast all mean
# None, never an error or a delay beyond NWS_TIMEOUT_S.
NWPS_URL = "https://api.water.noaa.gov/nwps/v1"
NWS_TIMEOUT_S = 6
NWS_CACHE_S = 600
NWS_FORECAST_MAX_AGE_H = 36
NWS_STEADY_FT = 0.25     # NWS forecast range under this = a steady river, no crest
_NWS_CACHE: Dict[str, tuple] = {}
# every point of the latest NWS forecast per lid, for reading_check()
_NWS_SERIES: Dict[str, list] = {}


def load_nws_points() -> Dict[str, dict]:
    path = DATA_DIR / "raw/nws_forecast_points.csv"
    if not path.exists():
        return {}
    import csv
    out = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            if str(r.get("forecast_point")).lower() == "true":
                sid = str(r["station_id"]).strip()
                out[sid.zfill(8) if len(sid) <= 8 else sid.zfill(10)] = {"lid": r["lid"], "name": r["nws_name"]}
    return out


NWS_POINTS = load_nws_points()


def _nws_category(sid: str, ft: float) -> Optional[str]:
    st = STAGES.get(sid) or {}
    for name, key in (("major", "major_stage"), ("moderate", "moderate_stage"),
                      ("minor", "minor_stage"), ("action", "action_stage")):
        v = st.get(key)
        if v is not None and not pd_isna(v) and ft >= float(v):
            return name
    return "below action"


def nws_river_forecast(station_id: str) -> Optional[Dict[str, Any]]:
    pt = NWS_POINTS.get(station_id)
    if not pt:
        return None
    now = time.time()
    hit = _NWS_CACHE.get(pt["lid"])
    if hit and now - hit[0] < NWS_CACHE_S:
        return hit[1]
    result = None
    try:
        import requests
        r = requests.get(f"{NWPS_URL}/gauges/{pt['lid']}/stageflow/forecast", timeout=NWS_TIMEOUT_S,
                         headers={"User-Agent": "TX-FloodForecast-API/1.0"})
        r.raise_for_status()
        d = r.json()
        issued = _parse_usgs_dt(d.get("issuedTime"))
        pts = [(_parse_usgs_dt(x.get("validTime")), x.get("primary")) for x in d.get("data") or []]
        pts = [(t, float(v)) for t, v in pts if t is not None and v is not None and float(v) > -900]
        _NWS_SERIES[pt["lid"]] = pts if issued else []
        clock = _utcnow().replace(tzinfo=None)
        age_h = (clock - issued).total_seconds() / 3600 if issued else None
        # issued in the future relative to the clock = not a forecast for now
        # (a replay of a past flood, or a clock fault): never shown
        if issued and pts and -1 <= age_h <= NWS_FORECAST_MAX_AGE_H and pts[-1][0] >= clock:
            ahead = [(t, v) for t, v in pts if t >= clock - timedelta(hours=6)]
            t_c, v_c = max(ahead, key=lambda p: p[1])
            # A flat series has no crest worth a time (max() would name its
            # first point, hours ago); a crest already behind the clock is a
            # falling river, and the dashboard says so.
            vals = [v for _, v in ahead]
            shape = ("steady" if max(vals) - min(vals) < NWS_STEADY_FT
                     else "falling" if t_c < clock else "rising")
            result = {"lid": pt["lid"], "name": pt["name"],
                      "issued_utc": issued.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "crest_ft": round(v_c, 2), "crest_utc": t_c.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "shape": shape, "until_utc": ahead[-1][0].strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "crest_category": _nws_category(station_id, v_c),
                      "series": [[t.strftime("%Y-%m-%dT%H:%M:%SZ"), round(v, 2)] for t, v in ahead[:12]],
                      "url": f"https://water.noaa.gov/gauges/{pt['lid']}"}
        _NWS_CACHE[pt["lid"]] = (now, result)
    except Exception:
        _NWS_CACHE[pt["lid"]] = (now - NWS_CACHE_S + 120, None)     # retry in 2 min
    return result


READING_CHECK_MIN_FT = 2.0
READING_CHECK_WINDOW_H = 3.0


def reading_check(station_id: str, reading_ft, reading_utc) -> Optional[Dict[str, Any]]:
    """
    Does the gauge's reading agree with NWS's own river forecast for the same
    time? At a forecast point, NWS's forecasters start each forecast from the
    river as they know it. Measured 19 Oct 2026 at the 50 points where one
    fell within 3 h of the latest reading: median gap 0.03 ft, 99th percentile
    0.62 ft — and the Rio Grande at Rio Grande Village 9.6 ft: its sensor had
    jumped from 2.5 to 12 ft overnight in a dry week, USGS later flagged the
    whole stretch as bad, NWS forecast 2.8 ft, and FlowWatch paged on it. A
    gap over max(2 ft, a quarter of the action-to-major band) is reported
    beside the forecast and in pages. Not a veto: a flood NWS has not caught
    up with is a real disagreement too, and must still page.
    """
    pt = NWS_POINTS.get(station_id)
    if not pt or reading_ft is None or not reading_utc:
        return None
    series = _NWS_SERIES.get(pt["lid"]) or []
    t = _parse_usgs_dt(reading_utc if isinstance(reading_utc, str) else str(reading_utc))
    if t is None or not series:
        return None
    near_t, near_v = min(series, key=lambda p: abs((p[0] - t).total_seconds()))
    if abs((near_t - t).total_seconds()) > READING_CHECK_WINDOW_H * 3600:
        return None
    st = STAGES.get(station_id) or {}
    try:
        band = float(st.get("major_stage")) - float(st.get("action_stage"))
    except (TypeError, ValueError):
        band = 0.0
    limit = max(READING_CHECK_MIN_FT, 0.25 * band if band == band else 0.0)
    gap = float(reading_ft) - near_v
    if abs(gap) < limit:
        return {"status": "AGREES", "nws_ft": round(near_v, 2), "reading_ft": round(float(reading_ft), 2)}
    return {"status": "DISAGREES_WITH_NWS", "nws_ft": round(near_v, 2),
            "reading_ft": round(float(reading_ft), 2), "gap_ft": round(gap, 2),
            "nws_valid_utc": near_t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "summary": (f"CHECK THE GAUGE: NWS's river forecast puts this river at {near_v:.1f} ft "
                        f"at that time; the gauge reads {float(reading_ft):.1f} ft. A gap this size "
                        f"usually means a faulty sensor. NWS forecasts take precedence.")}


def _live_forecast_uncached(station_id: str, model: str):
    live = fetch_live_usgs(station_id)
    if live is None:
        # 503, not 404: the station exists (unknown ids 404 before any fetch)
        # and the data may be back in minutes — a CAD system reading 404 as
        # "no such gauge" would stop asking (22 Oct 2026, network down)
        raise HTTPException(
            status_code=503, headers={"Retry-After": "300"},
            detail=f"No recent USGS readings for station {station_id}: USGS did not answer "
                   f"or the gauge is not reporting. Try again in a few minutes."
        )

    # Build features from the full 48hr series (mirrors script 12 exactly)
    if live.get("heights_1h"):
        prebuilt_feats = build_features_from_live_series(
            live["heights_1h"],
            station_id,
            live["latitude"],
            live["longitude"],
            live["timestamp"],
        )
    else:
        prebuilt_feats = None

    # Build a GaugeReading for the parts of run_forecast that need it
    reading_data = {k: v for k, v in live.items() if k != "heights_1h"}
    reading = GaugeReading(**reading_data)

    try:
        fc = run_forecast(reading, prebuilt_feats=prebuilt_feats, model_choice=model,
                          data_quality=assess_live_reading(live))
        out = {
            "data_source": "USGS NWIS Live",
            "fetched_utc": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
            **fc.model_dump(),
            # NWS's own river forecast where this gauge is an NWS forecast
            # point and one is current; None otherwise (scripts/81)
            "nws_river_forecast": nws_river_forecast(station_id),
        }
        out["reading_check"] = reading_check(
            station_id, live.get("current_height_ft"),
            (out.get("data_quality") or {}).get("last_reading_utc") or live.get("timestamp"))
        # and inside the EM payload, which is all a CAD/EOC system ingests —
        # only here, on /live, so a statewide sweep never calls NWPS 347 times
        if isinstance(out.get("emergency_services_payload"), dict):
            out["emergency_services_payload"]["nws_river_forecast"] = out["nws_river_forecast"]
            out["emergency_services_payload"]["reading_check"] = out["reading_check"]
        return out
    except HTTPException:
        # A deliberate status (e.g. the 422 for a gauge outside the model's
        # trained range) must not be relabelled as an internal error by the
        # catch-all below — that turns a precise, actionable refusal into
        # "something broke".
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _fetch_current_severity_bulk(station_ids: List[str]) -> Dict[str, dict]:
    """
    Current (not forecast) severity for many stations at once — just live
    height vs. real stage thresholds, no model inference. Running the full
    6-hour model per station for an 800-station bulk endpoint would be too
    slow for one synchronous request; this stays lightweight enough for
    /counties to cover all of Texas on every call.

    Returns {station_id: {"severity_code": int, "is_official": bool,
    "current_height_ft": float}} — is_official distinguishes a real
    NWS-designated threshold from an estimate, which is right about which
    level a flood reaches far less often than an official stage (see
    scripts/26 for how much less). current_height_ft is exposed so
    the map's time slider can interpolate smoothly between "now" and the
    first modeled hour, rather than jump-cutting.
    """
    return _current_severity_from_batch(station_ids, fetch_live_usgs_batch(station_ids))


# /severity/current is what the dashboard loads first, and computing it means
# a 48 h USGS fetch for all 800 gauges — over two minutes measured live, long
# enough that the map's "now" layer sat blank, and run concurrently with the
# statewide sweep's own 800-gauge fetch it drew connection resets from USGS.
# So it is cached briefly, one fetch at a time, and the statewide sweep
# refreshes it from the batch it has already pulled.
CURRENT_SEVERITY_TTL_S = 300
_CURRENT_SEVERITY_CACHE: Dict[str, Any] = {"at": 0.0, "data": None}
_CURRENT_SEVERITY_LOCK = threading.Lock()


def _current_severity_cached(station_ids: List[str]) -> Dict[str, dict]:
    """Every station is fetched whatever the caller asked for: a cache filled
    by /counties' county-mapped subset would otherwise show the remaining
    gauges as not reporting on the map for five minutes."""
    with _CURRENT_SEVERITY_LOCK:
        c = _CURRENT_SEVERITY_CACHE
        if c["data"] is None or time.time() - c["at"] > CURRENT_SEVERITY_TTL_S:
            c["data"] = _fetch_current_severity_bulk(list(STAGES.keys()))
            c["at"] = time.time()
        data = c["data"]
    return {sid: data[sid] for sid in station_ids if sid in data}


def _current_severity_from_batch(station_ids: List[str], live_batch: Dict[str, dict]) -> Dict[str, dict]:
    result = {}
    for sid in station_ids:
        live = live_batch.get(sid)
        if live is None:
            continue
        stages = STAGES.get(sid, {})
        dq = assess_live_reading(live)
        result[sid] = {
            "severity_code": height_to_severity_code(live["current_height_ft"], stages),
            "is_official": stages.get("source") in ("nws", "nws_spatial"),
            "current_height_ft": live["current_height_ft"],
            # "Current" severity from a gauge that stopped reporting hours ago
            # is not current at all. Cheap to carry, and the map needs it to
            # avoid painting a dead station as calm.
            "data_status": dq.get("status"),
            "reading_age_minutes": dq.get("reading_age_minutes"),
            "gauge_dark_while_rising": dq.get("gauge_dark_while_rising", False),
        }
    return result


def _not_forecast_entry(sid: str, live: dict, err: Exception) -> dict:
    """
    A gauge with live data that could not be forecast. Reported, never
    dropped: review 2026-10-18 found these vanished from the county response
    with no log, so a flood at that gauge would page nobody. The dispatcher
    sends a one-time notice when one is at/above action stage (scripts/33).
    """
    stages = STAGES.get(sid) or {}
    h = live.get("current_height_ft")
    try:
        sev = SEVERITY_NAMES[height_to_severity_code(h, stages)] if h is not None else None
    except Exception:
        sev = None
    return {"station_id": sid, "station_name": stages.get("station_name", ""),
            "county_code": stages.get("county_code", ""),
            "threshold_confidence": threshold_confidence_for(sid, stages) if stages else None,
            "current_height_ft": h, "current_severity": sev,
            "reason": re.sub(r"\s+", " ", f"{type(err).__name__}: {getattr(err, 'detail', err)}")[:200]}


def _run_forecast_for_stations(
    station_ids: List[str],
    model_choice: str = "xgboost",
    not_forecast: Optional[List[dict]] = None,
) -> List[ForecastResponse]:
    """
    Full 6-hour model forecast for a (typically small, single-county) set
    of stations, batch-fetching their live USGS data in as few requests as
    possible. Skips stations with no current live data rather than erroring
    the whole set.
    """
    live_batch = fetch_live_usgs_batch(station_ids)
    forecasts = []
    for sid in station_ids:
        live = live_batch.get(sid)
        if live is None or not live.get("heights_1h"):
            continue
        try:
            feats = build_features_from_live_series(
                live["heights_1h"], sid, live["latitude"], live["longitude"], live["timestamp"],
            )
            reading = GaugeReading(
                station_id=sid,
                current_height_ft=live["current_height_ft"],
                rate_1h=live["rate_1h"], rate_6h=live["rate_6h"], rate_24h=live["rate_24h"],
                max_height_24h=live["max_height_24h"],
                latitude=live["latitude"], longitude=live["longitude"],
                timestamp=live["timestamp"],
            )
            forecasts.append(run_forecast(
                reading, prebuilt_feats=feats, model_choice=model_choice,
                data_quality=assess_live_reading(live),
            ))
        except Exception as e:
            entry = _not_forecast_entry(sid, live, e)
            print(f"[county] {sid} not forecast: {entry['reason']}", file=sys.stderr)
            if not_forecast is not None:
                not_forecast.append(entry)
            continue
    return forecasts


@app.get("/severity/current")
def severity_current():
    """
    Current (not forecast) severity for every station statewide in one
    call — the lightweight, no-model-inference pattern /counties already
    uses at 800-station scale. Powers the map's flood-landscape coloring:
    the frontend has each FEMA zone/stream segment pre-tagged with its
    governing station_id (see scripts/19_prepare_map_geometry.py), and just
    looks up that station's entry here rather than doing any spatial math
    or per-station requests client-side.
    """
    station_ids = list(STAGES.keys())
    severities = _current_severity_cached(station_ids)

    stations_out = {}
    for sid in station_ids:
        report = severities.get(sid)
        meta = STAGES.get(sid, {})
        if report is None:
            stations_out[sid] = {"severity": None, "reporting": False}
            continue
        sev_code = report["severity_code"]
        stations_out[sid] = {
            "severity": SEVERITY_NAMES[sev_code],
            "severity_code": sev_code,
            "color": SEVERITY_COLORS[SEVERITY_NAMES[sev_code]],
            "is_official": report["is_official"],
            "station_name": meta.get("station_name"),
            "current_height_ft": report["current_height_ft"],
            "reporting": True,
            # Forwarded from _fetch_current_severity_bulk, which computes
            # these but had no way to surface them: this handler rebuilt its
            # output dict field by field, so the gauge-outage detection was
            # dead on arrival for every consumer of this endpoint — i.e. the
            # whole map. A station whose sensor died hours ago was painted in
            # exactly the same confident colour as a healthy one.
            "data_status": report.get("data_status"),
            "reading_age_minutes": report.get("reading_age_minutes"),
            "gauge_dark_while_rising": report.get("gauge_dark_while_rising", False),
        }

    return {
        "generated_utc": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "station_count": len(station_ids),
        "reporting_count": sum(1 for v in stations_out.values() if v["reporting"]),
        "stations": stations_out,
    }


# ─── Statewide 6-Hour Forecast Cache (map time slider) ───────────────────────
#
# /severity/current above is deliberately lightweight (no model inference) —
# it's the "what's flooding right now" layer. The time slider needs the full
# 6-hour MODEL forecast for every station at once, which is heavy enough
# (per-station feature building + 4 model predictions x 6 horizons) that
# computing it synchronously on every map load would be far too slow and
# would hammer USGS/IEM on every single page view. Instead this refreshes
# on a fixed interval in a background thread, is persisted to disk so a
# restart doesn't serve a blank map, and /forecast/statewide always just
# reads whatever the last successful cycle produced.
#
# /live/{station_id} is intentionally untouched by any of this — clicking
# a station still always fetches fresh live data (the real-time
# non-negotiable), while the map's overview layer is a periodically
# refreshed snapshot, same as how weather radar apps work (periodic
# regional refresh, not per-viewer recompute of the whole state).

STATEWIDE_CACHE_FILE = DATA_DIR / "cache" / "statewide_snapshot.json"
# 15 min — but a full sweep over 800 live gauges was measured at 1226s
# (~20 min) on 2026-09-21, so this is a floor on the cycle, not the cycle. The
# loop sleeps only the remainder, so in practice refreshes run back to back and
# the snapshot averages ~20 min old. /forecast/statewide's `stale` flag fires
# at 2.5x this (37.5 min), which still leaves real headroom above 20.
STATEWIDE_REFRESH_INTERVAL_S = 900

# Bump whenever a field is added to or changed in a per-station snapshot entry.
# The cache is persisted to disk and reloaded at startup, so without this an
# API that has learned to emit a new field happily serves a snapshot written
# by an older build that lacks it — which is not a crash, it is a feature
# silently missing. That is exactly what happened when county_code was added:
# the county panel rendered "0 counties" against a day-old cache and looked
# like a frontend bug.
#   2 — added county_code, county_name, station_name, max_reliable_horizon_h
#   3 — added county_roster (gauges a county HAS, vs those in this snapshot)
#   4 — added horizon_profile_source (own vs borrowed from neighbours)
#   5 — added per-hour p_mod / p_maj (flood probability; the dispatcher pages on it)
#   6 — added upstream_wave (an official upstream gauge flooding and rising, §5q)
#   7 — added reading_utc (the reading each gauge's forecast hours count from)
STATEWIDE_SNAPSHOT_SCHEMA = 7

_STATEWIDE_CACHE: Optional[dict] = None
_STATEWIDE_CACHE_LOCK = threading.Lock()
# Lets a checker tell "just restarted, first sweep still running" (expected
# for ~20 min after a cold start, since the disk cache may be hours old) from
# "the refresh loop is dead" (a real failure). Both look like an old snapshot.
_STATEWIDE_REFRESH_STARTED: Optional[float] = None
_STATEWIDE_LOOP_STARTED = False
_STATEWIDE_LAST_ERROR: Optional[str] = None
API_STARTED_AT = time.time()


def run_statewide_forecast_refresh() -> None:
    """One full refresh cycle: prefetch precip/upstream once for every
    station (throttled/batched — see the two _prefetch_* helpers above),
    then build a slim forecast snapshot per station with SHAP and the EM
    payload both skipped (include_shap=False; the EM payload isn't read
    from this path either) since nothing downstream of this cache reads
    them. Failures for individual stations are skipped, not fatal to the
    whole cycle — a partial statewide update beats none."""
    global _STATEWIDE_CACHE

    station_ids = list(STAGES.keys())
    # Per-phase timing. A full sweep was measured at ~20 min against a 15-min
    # interval, and which phase owns that time decides what to optimise —
    # IEM's rate limit, USGS batching, or 800 x 24 single-row predicts.
    phase, t = {}, time.time()
    _prefetch_upstream_live_for_stations(station_ids)
    phase["upstream"], t = time.time() - t, time.time()
    _prefetch_precip_for_stations(station_ids)
    phase["precip"], t = time.time() - t, time.time()
    live_batch = fetch_live_usgs_batch(station_ids)
    phase["usgs"], t = time.time() - t, time.time()
    # the map's "now" layer, refreshed for free from the same fetch
    with _CURRENT_SEVERITY_LOCK:
        _CURRENT_SEVERITY_CACHE["data"] = _current_severity_from_batch(station_ids, live_batch)
        _CURRENT_SEVERITY_CACHE["at"] = time.time()

    snapshot: Dict[str, dict] = {}
    no_data, failed, refused = 0, {}, 0
    not_forecast: List[dict] = []
    for sid in station_ids:
        live = live_batch.get(sid)
        if live is None or not live.get("heights_1h"):
            no_data += 1
            continue
        try:
            feats = build_features_from_live_series(
                live["heights_1h"], sid, live["latitude"], live["longitude"], live["timestamp"],
            )
            reading = GaugeReading(
                station_id=sid,
                current_height_ft=live["current_height_ft"],
                rate_1h=live["rate_1h"], rate_6h=live["rate_6h"], rate_24h=live["rate_24h"],
                max_height_24h=live["max_height_24h"],
                latitude=live["latitude"], longitude=live["longitude"],
                timestamp=live["timestamp"],
            )
            dq = assess_live_reading(live)
            fc = run_forecast(reading, prebuilt_feats=feats, include_shap=False,
                              data_quality=dq)
            snapshot[sid] = {
                "station_id": sid,
                "latitude": fc.latitude,
                "longitude": fc.longitude,
                "current_severity": fc.current_severity,
                "current_height_ft": fc.current_height_ft,
                "peak_severity": fc.peak_severity,
                "peak_hour": fc.peak_hour,
                "threshold_confidence": fc.threshold_confidence,
                # Carried so consumers can filter by county without a second
                # lookup. scripts/33 alerts per county, and without this its
                # --counties filter matches nothing at all — which presents as
                # silence during a flood, not as an error.
                "county_code": (STAGES.get(sid) or {}).get("county_code", ""),
                "county_name": (STAGES.get(sid) or {}).get("county_name", ""),
                "station_name": (STAGES.get(sid) or {}).get("station_name", ""),
                "max_reliable_horizon_h": fc.max_reliable_horizon_h,
                # own / neighbours / None. Surfaced for the same reason
                # threshold_confidence is: a borrowed profile is real evidence
                # but it is not this gauge's own record, and the UI should not
                # let an operator mistake one for the other.
                "horizon_profile_source": (
                    HORIZON_RELIABILITY.get(_norm_sid(sid), {}) or {}
                ).get("profile_source"),
                # Slim enough for an 800-station payload, but enough for the
                # map to mark a station as reporting on a dead gauge rather
                # than drawing it in confident green.
                "data_status": dq.get("status"),
                "gauge_dark_while_rising": dq.get("gauge_dark_while_rising", False),
                # the reading the forecast hours count from (schema 7): the map
                # can then say "by 9:15 PM", not only "T+2h" (dashboard review)
                "reading_utc": dq.get("last_reading_utc"),
                "upstream_wave": fc.upstream_wave,
                "hourly": [
                    {
                        "h": hf.horizon_hours,
                        "severity": hf.severity,
                        "severity_code": hf.severity_code,
                        "color": hf.severity_color,
                        "height_ft": hf.predicted_height_ft,
                        # what the dispatcher pages on (scripts/33 --alert-on probability)
                        "p_mod": (hf.flood_probability or {}).get("moderate"),
                        "p_maj": (hf.flood_probability or {}).get("major"),
                    }
                    for hf in fc.hourly_forecast
                ],
            }
        except Exception as e:
            if isinstance(e, HTTPException) and e.status_code == 422:
                # Elevation-datum gauges (stages > 200 ft) are refused by
                # design, not broken: counting them as "failed" made every
                # healthy sweep read "35 failed".
                refused += 1
                continue
            # Skipped, not fatal — a partial map beats none — but counted and
            # named. A bare `continue` here meant a code fault that broke
            # every station would present as an empty map with no reason.
            # grouped with numbers masked, so 36 elevation gauges refused at
            # 36 different heights read as one cause, not 36
            key = re.sub(r"\d+(\.\d+)?", "#", f"{type(e).__name__}: {e}")[:160]
            failed.setdefault(key, []).append(sid)
            not_forecast.append(_not_forecast_entry(sid, live, e))
            continue

    phase["inference"] = time.time() - t
    print("[statewide] phases: " + ", ".join(f"{k} {v:.0f}s" for k, v in phase.items())
          + f" — {len(snapshot)}/{len(station_ids)} stations forecast, "
          f"{no_data} without live data, {refused} refused by design "
          f"(elevation datum), {sum(map(len, failed.values()))} failed")
    for err, sids in sorted(failed.items(), key=lambda kv: -len(kv[1]))[:5]:
        print(f"[statewide]   {len(sids)} x {err}  (e.g. {', '.join(sids[:3])})")

    # How many gauges each county HAS, not how many made it into this
    # snapshot. A station with no live data is omitted above, so without this
    # the county panel would report Dallas as a 7-gauge county when it has 18
    # — understating the network and hiding the fact that gauges are missing.
    roster: Dict[str, int] = {}
    for sid in station_ids:
        fips = (STAGES.get(sid) or {}).get("county_code", "")
        if fips:
            roster[fips] = roster.get(fips, 0) + 1

    result = {
        "snapshot_schema": STATEWIDE_SNAPSHOT_SCHEMA,
        "generated_utc": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "county_roster": roster,
        "station_count": len(station_ids),
        "forecast_count": len(snapshot),
        # gauges USGS returned nothing for: ~50 on a normal day; a jump is a
        # feed problem (the Feb 2027 cutover is the one to watch)
        "without_live_data": no_data,
        "not_forecast": not_forecast,
        "stations": snapshot,
    }

    with _STATEWIDE_CACHE_LOCK:
        _STATEWIDE_CACHE = result
    save_raw_iv()

    # Persisting the cache is a nice-to-have (it survives a restart); the
    # in-memory copy above is what actually serves /forecast/statewide. This
    # used to be unguarded, so when the external drive holding data/ went
    # away mid-session the whole refresh cycle aborted — and did it with
    # "[Errno 17] File exists: 'data'", because mkdir on a *dangling
    # symlink* raises FileExistsError about a path that doesn't exist. The
    # map went stale on an error that named neither the drive nor the cache.
    try:
        STATEWIDE_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        # tmp + rename: a disk that fills mid-write (it did, 2026-10-07)
        # leaves the previous snapshot intact rather than a truncated one.
        tmp = STATEWIDE_CACHE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(result))
        tmp.replace(STATEWIDE_CACHE_FILE)
    except OSError as e:
        detail = "" if DATA_DIR.exists() else f" — {DATA_DIR} is not readable (drive unmounted?)"
        print(f"[statewide] cache not persisted ({e}){detail}; "
              f"serving {len(snapshot)} stations from memory")


def _statewide_refresh_loop() -> None:
    while True:
        global _STATEWIDE_REFRESH_STARTED
        started = _STATEWIDE_REFRESH_STARTED = time.time()
        global _STATEWIDE_LAST_ERROR
        try:
            run_statewide_forecast_refresh()
            _STATEWIDE_LAST_ERROR = None
        except Exception as e:
            _STATEWIDE_LAST_ERROR = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} " \
                                    f"{type(e).__name__}: {str(e)[:200]}"
            print(f"[statewide refresh] cycle failed: {e}")
        finally:
            _STATEWIDE_REFRESH_STARTED = None
        elapsed = time.time() - started
        # Sleep the REMAINDER of the interval, not a fresh interval on top of
        # however long the refresh took. A full sweep over 800 live gauges runs
        # on the order of the interval itself (IEM rate-limits the
        # precipitation prefetch), so the old `sleep(INTERVAL)` made the real
        # cycle time refresh+15min and the cache averaged far older than the
        # 15 minutes the constant advertises — old enough to trip the endpoint's
        # own `stale` flag on a perfectly healthy server.
        print(f"[statewide] refresh took {elapsed:.0f}s")
        _sleep_until(started + STATEWIDE_REFRESH_INTERVAL_S)


def _sleep_until(deadline: float, step: float = 30.0) -> None:
    """Wait for a wall-clock time in short steps. One long time.sleep() does
    not count time a Mac spends asleep: on 22 Oct 2026 the laptop slept for
    2 h, woke, and the map stayed stale 8 more minutes finishing a 13-minute
    sleep that had started before the lid closed."""
    while (left := deadline - time.time()) > 0:
        time.sleep(min(step, left))


def _run_startup_tasks() -> None:
    """Called once from the `_lifespan` context manager defined near the top
    of this file, at actual server startup (not at module-import time)."""
    global _STATEWIDE_CACHE
    n = load_raw_iv()
    if n:
        print(f"[usgs] warm start: {n} gauges' recent readings reloaded")
    if STATEWIDE_CACHE_FILE.exists():
        try:
            cached = json.loads(STATEWIDE_CACHE_FILE.read_text())
            if cached.get("snapshot_schema") != STATEWIDE_SNAPSHOT_SCHEMA:
                # Serve it anyway, but say so. Discarding was the first
                # instinct and it is worse: a full refresh across 800 live
                # gauges takes on the order of the refresh interval itself
                # (IEM rate-limits the precipitation prefetch), so refusing
                # the cache costs the user the entire forecast layer for
                # minutes after every restart in order to avoid one panel
                # being empty. Consumers of the newer fields already degrade
                # gracefully — the county panel says "no county data yet"
                # rather than inventing one.
                print(f"[statewide] cache was written for schema "
                      f"{cached.get('snapshot_schema')}, this build expects "
                      f"{STATEWIDE_SNAPSHOT_SCHEMA}; serving it as "
                      f"schema_outdated until the next refresh")
                cached["schema_outdated"] = True
            _STATEWIDE_CACHE = cached
        except Exception:
            _STATEWIDE_CACHE = None
    global _STATEWIDE_LOOP_STARTED
    _STATEWIDE_LOOP_STARTED = True
    threading.Thread(target=_statewide_refresh_loop, daemon=True).start()


@app.get("/forecast/statewide")
def forecast_statewide():
    """
    Full 6-hour forecast for every station statewide, from the
    periodically-refreshed background cache — powers the map's time
    slider. See the module comment above this section for why this is a
    cache rather than computed per-request, and why /live/{station_id}
    deliberately does NOT use this path.
    """
    with _STATEWIDE_CACHE_LOCK:
        cache = _STATEWIDE_CACHE
    if cache is None:
        raise HTTPException(
            status_code=503,
            detail="Statewide forecast cache not yet populated — first refresh cycle still running.",
        )
    generated = datetime.strptime(cache["generated_utc"], "%Y-%m-%dT%H:%M:%SZ")
    age_s = (_utcnow() - generated).total_seconds()
    return {
        **cache,
        "age_seconds": int(age_s),
        # True when this snapshot predates a field the current build emits.
        # Consumers that need a newer field should degrade, not guess.
        "schema_outdated": bool(cache.get("schema_outdated", False)),
        # Past ~2.5x the refresh interval, something's wrong with the
        # background loop (or it's mid-cycle on a slow run) — keep serving
        # the last-good snapshot rather than blanking the map, but flag it.
        "stale": age_s > STATEWIDE_REFRESH_INTERVAL_S * 2.5,
        "refresh_running_s": (None if _STATEWIDE_REFRESH_STARTED is None
                              else int(time.time() - _STATEWIDE_REFRESH_STARTED)),
    }


@app.get("/counties")
def counties_geojson():
    """
    GeoJSON FeatureCollection, one feature per Texas county that has at
    least one gauge (196 of 254) — a county with no gauge has no reading to
    report, and is absent rather than shown as safe. `geometry` is null by
    design: consumers join on `fips` to their own boundary file (the bundle
    does not carry the 460 MB of boundaries). The dashboard does not use this
    endpoint; it rolls counties up from /forecast/statewide.

    Each feature includes both an overall worst-case severity across every
    gauge in the county AND an "official-only" worst-case computed from just
    the NWS-designated-threshold gauges. Estimated thresholds are much
    less reliable than official ones (scripts/26), so official_severity is
    the more trustworthy signal where it's available (see /alerts/dallas
    for the same distinction applied to a full forecast, not just current
    height).
    """
    county_stations: Dict[str, list] = {}
    for sid, meta in STAGES.items():
        county = meta.get("county_code", "")
        if not county:
            continue
        county_stations.setdefault(county, []).append(sid)

    all_station_ids = [sid for ids in county_stations.values() for sid in ids]
    severities = _current_severity_cached(all_station_ids)

    features = []
    for fips, station_ids in county_stations.items():
        reports = [severities[sid] for sid in station_ids if sid in severities]
        sev_code = max((r["severity_code"] for r in reports), default=0)
        official_reports = [r for r in reports if r["is_official"]]
        official_sev_code = max((r["severity_code"] for r in official_reports), default=0)
        sev_name = SEVERITY_NAMES[sev_code]
        features.append({
            "type": "Feature",
            "properties": {
                "fips":       fips,
                "severity":   sev_name,
                "severity_code": sev_code,
                "color":      SEVERITY_COLORS[sev_name],
                "official_severity": SEVERITY_NAMES[official_sev_code],
                "official_severity_code": official_sev_code,
                "official_gauge_count": len(official_reports),
                "gauge_count": len(station_ids),
                "gauges_reporting": len(reports),
                "station_ids": station_ids[:5],
            },
            "geometry": None,  # Geometry provided by frontend from GeoJSON file
        })

    return JSONResponse({
        "type": "FeatureCollection",
        "features": features,
        "generated_utc": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_counties": len(features),
    })


@app.get("/counties/{fips}/forecast")
def county_forecast(
    fips: str,
    model: str = Query("xgboost", pattern="^(xgboost|lstm|ensemble)$"),
):
    """
    Full 6-hour forecast detail for every gauge station in one county,
    identified by 5-digit FIPS code (e.g. Dallas County = 48113).
    Cached for COUNTY_CACHE_S (5 min) per county and model.
    """
    return _cached(("county", fips, model), COUNTY_CACHE_S, lambda: _county_forecast_uncached(fips, model))


def _county_forecast_uncached(fips: str, model: str):
    station_ids = [sid for sid, meta in STAGES.items() if meta.get("county_code") == fips]
    if not station_ids:
        raise HTTPException(status_code=404, detail=f"No stations found for county FIPS {fips}")

    not_forecast: List[dict] = []
    forecasts = _run_forecast_for_stations(station_ids, model_choice=model, not_forecast=not_forecast)
    county_name = STAGES.get(station_ids[0], {}).get("county_name", "")
    peak_sev_code = max((SEVERITY_NAMES_REVERSE[fc.peak_severity] for fc in forecasts
                         if fc.threshold_confidence != "unrated"), default=0)

    return {
        "fips": fips,
        "county_name": county_name,
        "gauge_count": len(station_ids),
        "gauges_reporting": len(forecasts),
        "peak_severity": SEVERITY_NAMES[peak_sev_code],
        "alert_level": alert_level(SEVERITY_NAMES[peak_sev_code]),
        "generated_utc": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stations": [fc.model_dump() for fc in forecasts],
        # live data in hand, but no forecast could be made (see _not_forecast_entry)
        "not_forecast": not_forecast,
    }


DALLAS_COUNTY_FIPS = "48113"


@app.get("/alerts/dallas")
def dallas_alerts(
    model: str = Query("xgboost", pattern="^(xgboost|lstm|ensemble)$"),
):
    """
    All Dallas County gauge stations currently at WARNING or above (i.e.
    peak forecast severity is MODERATE, HIGH, or CRITICAL somewhere in the
    next 6 hours) — the first-customer pitch target from day one.

    Alerts are split by threshold_confidence. "official" alerts are backed
    by a real NWS-designated flood stage; "estimated" ones come from
    thresholds script 11 estimates from the gauge's own history (no official
    threshold exists for it). Those are wrong in both directions far more
    often than an official stage (scripts/26), so an "estimated" WARNING
    shouldn't be read as equivalent severity of evidence.
    """
    return _cached(("dallas_alerts", model), COUNTY_CACHE_S, lambda: _dallas_alerts_uncached(model))


def _dallas_alerts_uncached(model: str):
    station_ids = [sid for sid, meta in STAGES.items()
                   if meta.get("county_code") == DALLAS_COUNTY_FIPS]
    forecasts = _run_forecast_for_stations(station_ids, model_choice=model)
    alerts = [fc for fc in forecasts if fc.alert_level in ("WARNING", "EMERGENCY")]
    official_alerts = [fc for fc in alerts if fc.threshold_confidence == "official"]
    estimated_alerts = [fc for fc in alerts if fc.threshold_confidence == "estimated"]

    return {
        "county_name": "Dallas County",
        "fips": DALLAS_COUNTY_FIPS,
        "gauges_checked": len(forecasts),
        "alert_count": len(alerts),
        "official_alert_count": len(official_alerts),
        "estimated_alert_count": len(estimated_alerts),
        "generated_utc": _utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "official_alerts": [fc.model_dump() for fc in official_alerts],
        "estimated_alerts": [fc.model_dump() for fc in estimated_alerts],
    }


@app.get("/example")
def example():
    """Example request payload and expected response structure."""
    return {
        "description":  "Hurricane Harvey-scale event at Austin gauge",
        "station":      "08158000 (Colorado River at Austin, TX)",
        "endpoint":     "POST /forecast",
        "payload": {
            "station_id":        "08158000",
            "current_height_ft": 28.5,
            "rate_1h":           3.2,
            "rate_3h":           8.5,
            "rate_6h":           14.0,
            "rate_24h":          20.0,
            "max_height_24h":    28.8,
            "frac_above_action_48h": 0.60,
            "latitude":          30.29,
            "longitude":         -97.73,
            "timestamp":         "2024-09-01T06:00:00Z",
        },
        "live_data_example": f"GET /live/08158000",
        "curl": (
            "curl -X POST http://localhost:8001/forecast "
            "-H 'Content-Type: application/json' "
            "-d '{\"station_id\": \"08158000\", \"current_height_ft\": 28.5, "
            "\"rate_1h\": 3.2, \"latitude\": 30.29, \"longitude\": -97.73}'"
        ),
    }


@app.get("/")
def root():
    return {
        "service":   "Texas Flood Forecast API v1.0",
        "docs":      "/docs",
        "dashboard": "/app/" if (WEB_BUILD_DIR / "index.html").exists() else None,
        "model":     BUNDLE["model_type"] if BUNDLE else "not loaded",
        "endpoints": [
            "/health", "/stations", "/forecast", "/forecast/batch",
            "/live/{station_id}", "/counties", "/example",
        ],
    }


# ─── Main ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 70)
    print("TEXAS FLOOD FORECAST API  v1.0")
    print("=" * 70)
    print(f"\nModel:    {BUNDLE['model_type'] if BUNDLE else 'not loaded — run script 13'}")
    print(f"Stages:   {len(STAGES)} stations")
    # 8001 is the default the dashboard expects. PORT is what nearly every
    # host (Render, Railway, Fly, Heroku) injects, so honour it rather than
    # needing a patch at deploy time; FLOODWATCH_PORT wins if both are set.
    port = int(os.environ.get("FLOODWATCH_PORT") or os.environ.get("PORT") or 8001)

    print(f"\nServer:   http://localhost:{port}")
    print(f"Docs:     http://localhost:{port}/docs")
    print(f"Example:  http://localhost:{port}/example")
    print(f"Live:     http://localhost:{port}/live/08158000")
    print("\n" + "=" * 70)

    # FLOODWATCH_HOST=127.0.0.1 behind a reverse proxy (deploy/server_setup.sh
    # sets it with a domain) so the plain-HTTP port is not on the internet
    uvicorn.run(app, host=os.environ.get("FLOODWATCH_HOST", "0.0.0.0"), port=port, log_level="info")
