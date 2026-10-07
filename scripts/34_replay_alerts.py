#!/usr/bin/env python3
"""
What an emergency manager would actually have received, during a real flood.

`docs/alerting.md` ends by admitting the dispatcher "has never run through a
live Texas flood event, and until it has, the failure modes that matter are
the ones nobody has thought of." This is the closest available substitute:
replay three real floods through the *actual* pipeline — the same model, the
same shipped severity rule, the same episode state machine from `scripts/33` —
and print the pager traffic, hour by hour.

It answers two questions that unit tests cannot:

  1. **How many alerts?** The whole anti-fatigue design rests on episodes, and
     a 40-hour flood that pages 40 times would invalidate it. The measured
     expectation (docs 5b/5c) is one NEW plus a reminder every 6 h.
  2. **How far ahead of the flood?** Lead time measured from the first alert
     to the first hour the river actually reached HIGH — the moment the flood
     became real, which is what an operator cares about, rather than to the
     crest hours later.

Method is `scripts/18`'s: rebuild the exact feature vectors the model trained
on via `scripts/12`'s own `process_station()`, so every row reflects only data
available at its own timestamp. Predictions then run through
`triggering_horizon()` and `decide()` imported from `scripts/33` — not
reimplemented — so this cannot drift from what the dispatcher would really do.

**These three events are in-sample.** The v5 chronological cutoff is
2023-11-17, so 2013/2015/2017 sit inside the training period. There is no
future leakage within a row, but these lead times are optimistic and are not
out-of-sample performance. Quote them as an illustration of *alert behaviour*,
never as evidence of accuracy — `scripts/20` is for that.

**Except the Kerr County flood of 4 July 2025** (`--events unseen`): it is
after the cutoff, so the model never saw it — the one replay here that is
out-of-sample. Its gauges went dark at the worst moment; the replay walks only
the hours a gauge actually reported, and says how long each was dark.

Usage:
  python3 scripts/34_replay_alerts.py [--poll-minutes 15] [--events all|insample|unseen]
Output:
  data/alert_replay.json
"""

import argparse
import json
import sys
import warnings
from datetime import timedelta
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

sys.path.insert(0, str(Path(__file__).parent))
build_mod = import_module("12_build_forecast_dataset")
dispatch  = import_module("33_alert_dispatcher")
backtest  = import_module("18_backtest_historical_events")
gated     = import_module("47_gated_alert_stream")
calib     = import_module("46_confidence_calibration")

DATA_DIR   = Path("data")
MODELS_DIR = Path("models")
OUT_FILE   = Path("data/alert_replay.json")

HIGH = 3
STAGE_COLS = ["action_stage", "minor_stage", "moderate_stage", "major_stage"]


def severity_from_height(height, stages):
    st = np.maximum.accumulate(np.asarray(stages, dtype=float))
    return np.searchsorted(st, height, side="right")


# After the training cutoff (2023-11-17 15:00), so never seen in training.
# All three are official NWS-stage gauges on the Guadalupe main stem,
# upstream to downstream; the flood crest travelled Hunt -> Kerrville ->
# Comfort over about six hours on the morning of 4 July 2025.
UNSEEN_EVENTS = [
    {"name": "Kerr County Flood 2025 (Guadalupe Rv at Hunt)", "wfo": "EWX",
     "station_id": "08165500", "window": ("2025-07-03", "2025-07-07"), "in_sample": False},
    {"name": "Kerr County Flood 2025 (Guadalupe Rv at Kerrville)", "wfo": "EWX",
     "station_id": "08166200", "window": ("2025-07-03", "2025-07-07"), "in_sample": False},
    {"name": "Kerr County Flood 2025 (Guadalupe Rv at Comfort)", "wfo": "EWX",
     "station_id": "08167000", "window": ("2025-07-03", "2025-07-07"), "in_sample": False},
]


def replay(event, bundle, ctx, poll_minutes, min_conf=25.0, confirm_minutes=60.0,
           confirm_min_horizon=4, rule="height"):
    sid = event["station_id"]
    lookup_id = sid.lstrip("0") or sid
    stages_lookup, meta_lookup, precip_map_df, upstream_pairs = ctx

    stages = stages_lookup.get(lookup_id, {})
    meta = dict(meta_lookup.get(lookup_id, {}))
    meta["station_id"] = sid

    df = build_mod.process_station(
        sid, meta, stages, sample_fraction=1.0,
        precip_map_df=precip_map_df, upstream_pairs=upstream_pairs,
        stages_lookup=stages_lookup,
    )
    if df is None or not len(df):
        return None
    # scripts/33's decide() parses its stored timestamps as tz-aware UTC, and
    # the dataset's are naive — subtracting the two raises. Normalise here
    # rather than loosening the dispatcher, which is right to be explicit
    # about UTC. (CLAUDE.md gotcha #6, in a new costume.)
    df["datetime"] = pd.to_datetime(df["datetime"])
    if df["datetime"].dt.tz is None:
        df["datetime"] = df["datetime"].dt.tz_localize("UTC")
    else:
        df["datetime"] = df["datetime"].dt.tz_convert("UTC")
    start = pd.Timestamp(event["window"][0], tz="UTC")
    end = pd.Timestamp(event["window"][1], tz="UTC")
    w = df[(df.datetime >= start) & (df.datetime <= end)].reset_index(drop=True)
    if not len(w):
        return None

    stage_vals = [stages.get(c) for c in STAGE_COLS]
    if any(v is None or pd.isna(v) for v in stage_vals):
        return None

    X = bundle["scaler"].transform(w[bundle["feature_cols"]].fillna(0).to_numpy(np.float32))

    # Per-horizon shipped severity: max(classifier, height-thresholded), the
    # rule the API actually serves (docs 5a), not the classifier alone.
    horizons = sorted(bundle["forecast_horizons"])
    sev, conf = {}, {}
    corr = bundle.get("class_prior_correction") or {}
    for h in horizons:
        q = bundle["horizon_models_cls"][h].predict_proba(X)
        if q.shape[1] < 5:
            q = np.pad(q, ((0, 0), (0, 5 - q.shape[1])))
        cls = q.argmax(1)
        now_h = w["current_height"].to_numpy()
        xe = backtest.train_mod.height_extra(bundle, w, sid)
        hgt = backtest.train_mod.predict_height(bundle, "reg", h, X, now_h, extra=xe)
        lo = backtest.train_mod.predict_height(bundle, "q10", h, X, now_h, extra=xe)
        hi = backtest.train_mod.predict_height(bundle, "q90", h, X, now_h, extra=xe)
        from_height = severity_from_height(hgt, stage_vals)
        if rule.startswith("prob"):
            # page on P(height >= moderate / major stage) >= tau
            # ("probhyb": or on the classifier calling HIGH+)
            hyb = rule.startswith("probhyb")
            tau = int(rule[7:] if hyb else rule[4:]) / 100
            from scipy.special import ndtr
            stv = np.maximum.accumulate(np.array([np.inf if pd.isna(v) else float(v) for v in stage_vals]))
            sigma = np.maximum(np.abs(hi - lo) / (2 * 1.2815515655446004), 0.01)
            p_high = 1 - ndtr((stv[2] - hgt) / sigma)
            p_crit = 1 - ndtr((stv[3] - hgt) / sigma)
            sev[h] = np.where(p_crit >= tau, 4, np.where(p_high >= tau, 3, np.minimum(from_height, 2)))
            if hyb:
                sev[h] = np.where(cls >= HIGH, np.maximum(sev[h], cls), sev[h])
            conf[h] = np.full(len(hgt), 100.0)             # tau is the gate
            continue
        if rule == "height":
            sev[h] = from_height
        elif rule == "hybrid":      # height class; the classifier may escalate at HIGH+
            sev[h] = np.where(cls >= HIGH, np.maximum(cls, from_height), from_height)
        else:
            sev[h] = np.maximum(cls, from_height)
        # confidence exactly as the API states it (calibrated probability of
        # the reported class, less the interval-width penalty) — the floor
        # the dispatcher applies is on this number
        m = np.array(corr["multiplier"][h]) if corr else None
        a = corr["alpha"][h] if corr else None
        if rule in ("height", "hybrid"):   # the forecast's own class probability...
            h_conf = 100 * backtest.train_mod.class_probability(hgt, lo, hi, stage_vals, sev[h])
            c_conf = gated.api_confidence(calib.stated_confidence(q, sev[h], m, a), hgt, lo, hi, now_h)
            # ...except where the classifier set the call
            conf[h] = h_conf if rule == "height" else np.where(sev[h] == from_height, h_conf, c_conf)
        else:
            conf[h] = gated.api_confidence(calib.stated_confidence(q, sev[h], m, a),
                                           hgt, lo, hi, now_h)

    # When the flood actually became real: first hour observed >= HIGH.
    obs = severity_from_height(w["current_height"].to_numpy(), stage_vals)
    onset_idx = next((i for i, s in enumerate(obs) if s >= HIGH), None)
    onset_time = w.datetime.iloc[onset_idx] if onset_idx is not None else None
    peak_time = w.datetime.iloc[int(w["current_height"].idxmax())]

    # Walk the window as the dispatcher would, one poll at a time. Rows are
    # hourly; a finer poll interval just re-reads the same row, which is
    # exactly what the real dispatcher does between USGS updates and is the
    # point — it must stay silent.
    episode, events_out, pending = None, [], None
    held = {"confidence": 0, "confirmation": 0}
    polls = 0
    step = max(1, int(round(poll_minutes / 60))) if poll_minutes >= 60 else 1
    substeps = max(1, int(round(60 / poll_minutes))) if poll_minutes < 60 else 1

    for i in range(0, len(w), step):
        row_time = w.datetime.iloc[i]
        station = {
            "current_severity": dispatch.SEVERITY_ORDER[int(obs[i])],
            "hourly": [{"h": h, "severity_code": int(sev[h][i])} for h in horizons],
        }
        for sub in range(substeps):
            now = row_time + timedelta(minutes=poll_minutes * sub)
            polls += 1
            h_trig, peak_code = dispatch.triggering_horizon(station, HIGH, max(horizons))
            # scripts/33's gates, in its order: the confidence floor (never on
            # CRITICAL), then confirmation of a NEW long-horizon call
            # (a "now" trigger is judged on the T+1h confidence, as
            # scripts/33's alert_confidence() does for horizon 0)
            if h_trig is not None and peak_code < 4 \
                    and conf[max(h_trig, 1)][i] < min_conf:
                held["confidence"] += 1
                h_trig = None
            if h_trig is not None and episode is None:
                if not dispatch.confirmed(pending, peak_code, h_trig, now,
                                          confirm_minutes, confirm_min_horizon):
                    pending = pending or {"first_seen_utc": dispatch.iso(now)}
                    held["confirmation"] += 1
                    continue
            if h_trig is None:
                pending = None
                if episode is not None:
                    episode["quiet"] = episode.get("quiet", 0) + 1
                    if dispatch.decide_clear(episode, 2):
                        events_out.append({"kind": "ALL_CLEAR", "utc": str(now),
                                           "severity": episode["peak_severity"],
                                           "horizon_hours": None})
                        episode = None
                continue

            pending = None
            kind = dispatch.decide(episode, peak_code, now, 6.0)
            severity = dispatch.SEVERITY_ORDER[peak_code]
            if episode is None:
                episode = {"severity": severity, "peak_severity": severity,
                           "last_notified_utc": dispatch.iso(now), "quiet": 0}
            else:
                episode["quiet"] = 0
                if kind != "SILENT":
                    episode["severity"] = severity
                    episode["peak_severity"] = dispatch.SEVERITY_ORDER[max(
                        peak_code, dispatch.SEV_CODE[episode["peak_severity"]])]
                    episode["last_notified_utc"] = dispatch.iso(now)
            if kind != "SILENT":
                events_out.append({"kind": kind, "utc": str(now), "severity": severity,
                                   "horizon_hours": h_trig})

    first = next((e for e in events_out if e["kind"] == "NEW"), None)
    lead_h = None
    if first and onset_time is not None:
        first_utc = pd.Timestamp(first["utc"])
        if first_utc.tz is None:
            first_utc = first_utc.tz_localize("UTC")
        lead_h = (onset_time - first_utc).total_seconds() / 3600

    # Longest run of hours the gauge did not report, before the crest and in
    # the whole window. The replay can only poll hours that exist, so a dark
    # gauge is silent here exactly as it would be live (where the API would
    # also flag it STALE / gauge_dark_while_rising).
    gaps = w.datetime.diff().dt.total_seconds().div(3600).fillna(1)
    pk = int(w["current_height"].idxmax())
    gap_before_peak = float(gaps[:pk + 1].max() - 1) if pk >= 0 else 0.0

    return {
        "event": event["name"],
        "in_sample": event.get("in_sample", True),
        "station_id": sid,
        "longest_gap_h": float(gaps.max() - 1),
        "longest_gap_before_peak_h": gap_before_peak,
        "rows_in_window": int(len(w)),
        "lat": stages.get("latitude"),
        "lon": stages.get("longitude"),
        "window": list(event["window"]),
        "polls": polls,
        "alerts": events_out,
        "observed_onset_utc": str(onset_time) if onset_time is not None else None,
        "observed_peak_utc": str(peak_time),
        "peak_height_ft": float(w["current_height"].max()),
        "baseline_height_ft": float(w["current_height"].iloc[0]),
        "lead_hours_vs_onset": round(lead_h, 1) if lead_h is not None else None,
        "polls_held": held,
    }


def nws_on_same_clock(event, r):
    """
    When NWS first warned the spot this gauge stands on, in hours before the
    same onset the replay's lead is measured from (positive = before the
    river reached moderate flooding). scripts/25's fetch and point-in-polygon
    test, imported rather than copied; the warning must contain the gauge,
    not merely its county.
    """
    import tempfile
    nws = import_module("25_nws_baseline_comparison")
    wfo = event.get("wfo") or {"08074000": "HGX"}.get(event["station_id"], "EWX")
    def naive_utc(t):
        t = pd.Timestamp(t)
        return t.tz_convert("UTC").tz_localize(None) if t.tz is not None else t
    onset = naive_utc(r["observed_onset_utc"] or r["observed_peak_utc"])
    peak = naive_utc(r["observed_peak_utc"])
    cache = Path(tempfile.gettempdir()) / "nws_replay_cache"
    cache.mkdir(exist_ok=True)
    out = {"wfo": wfo}
    for code in ("FF", "FL"):
        gdf = nws.fetch_warnings(wfo, *event["window"], code, cache)
        found = nws.first_warning_covering(gdf, r["lon"], r["lat"], peak) if r["lat"] else None
        if not found or "polygon" not in found:
            out[code] = None
            continue
        issued = pd.Timestamp(found["polygon"]["issued_utc"])
        out[code] = {"issued_utc": str(issued),
                     "hours_before_onset": round((onset - issued).total_seconds() / 3600, 2)}
        if "emergency" in found and found["emergency"]["issued_utc"]:
            em = pd.Timestamp(found["emergency"]["issued_utc"])
            out[code]["emergency_utc"] = str(em)
            out[code]["emergency_hours_before_onset"] = round((onset - em).total_seconds() / 3600, 2)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--poll-minutes", type=int, default=15)
    ap.add_argument("--min-confidence", type=float, default=25.0,
                    help="scripts/33's floor; 0 reproduces the pre-v7 replay")
    ap.add_argument("--rule", default="prob20", choices=["height", "hybrid", "max", "prob10", "prob20", "prob30",
                             "probhyb20", "probhyb30"],
                    help="severity rule: the API's default (height) or the pre-v8 max()")
    ap.add_argument("--confirm-minutes", type=float, default=60.0,
                    help="scripts/33's long-horizon confirmation; 0 = off")
    ap.add_argument("--bundle", default=str(MODELS_DIR / "forecast_model_xgb.pkl"),
                    help="model bundle to replay (default: the live one)")
    ap.add_argument("--events", default="all", choices=["all", "insample", "unseen"],
                    help="the three in-sample named floods, the unseen 2025 Kerr County "
                         "flood, or both")
    ap.add_argument("--nws", action="store_true",
                    help="also fetch the NWS Flash Flood and Flood Warnings that covered "
                         "each gauge (IEM VTEC archive, scripts/25's point-in-polygon "
                         "test) and time them from the same onset; needs network and "
                         "requirements-geo.txt")
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()

    print("=" * 70)
    print("ALERT REPLAY — what an EM would have been sent")
    print("=" * 70)
    print("  The 2013/2015/2017 events are IN-SAMPLE (before the 2023-11-17 cutoff):\n"
          "  alert BEHAVIOUR is the finding there, not accuracy. The 2025 Kerr County\n"
          "  flood is after the cutoff — never seen in training.\n")

    bundle = joblib.load(args.bundle)
    print(f"  bundle: {args.bundle} — {(bundle.get('lineage') or '')[:70]}")
    ctx = backtest.load_context()

    results = []
    events = {"all": backtest.EVENTS + UNSEEN_EVENTS, "insample": backtest.EVENTS,
              "unseen": UNSEEN_EVENTS}[args.events]
    for event in events:
        tag = "in-sample" if event.get("in_sample", True) else "UNSEEN — after the training cutoff"
        print(f"\n{'─' * 70}\n{event['name']}  [{tag}]\n{'─' * 70}")
        r = replay(event, bundle, ctx, args.poll_minutes,
                   min_conf=args.min_confidence, confirm_minutes=args.confirm_minutes,
                   rule=args.rule)
        if r is None:
            print("  ✗ no usable data for this station/window")
            continue
        if args.nws:
            r["nws"] = nws_on_same_clock(event, r)
        results.append(r)

        print(f"  {r['baseline_height_ft']:.1f} ft baseline → "
              f"{r['peak_height_ft']:.1f} ft peak")
        print(f"  river first reached HIGH: {r['observed_onset_utc']}")
        print(f"  crest:                    {r['observed_peak_utc']}")
        print(f"  {r['polls']} polls over the window "
              f"(every {args.poll_minutes} min)")
        print(f"\n  PAGER TRAFFIC — {len(r['alerts'])} message(s):")
        for e in r["alerts"]:
            when = "now" if e["horizon_hours"] in (0, None) else f"T+{e['horizon_hours']}h"
            print(f"    {e['utc']}  {e['kind']:10s} {e['severity']:8s} ({when})")
        print(f"  gauge reported {r['rows_in_window']} hourly rows; longest dark spell "
              f"{r['longest_gap_h']:.0f} h ({r['longest_gap_before_peak_h']:.0f} h before the recorded crest)")
        print(f"  polls held by the confidence floor: {r['polls_held']['confidence']}, "
              f"awaiting confirmation: {r['polls_held']['confirmation']}")
        for code, label in (("FF", "NWS Flash Flood Warning"), ("FL", "NWS Flood Warning")):
            n = (r.get("nws") or {}).get(code)
            if n:
                print(f"  {label:24s} {n['issued_utc']}  ({n['hours_before_onset']:+.1f} h vs onset)"
                      + (f"; EMERGENCY {n['emergency_utc']} ({n['emergency_hours_before_onset']:+.1f} h)"
                         if "emergency_utc" in n else ""))
            elif "nws" in r:
                print(f"  {label:24s} none covering this gauge before the crest")
        if r["lead_hours_vs_onset"] is not None:
            print(f"\n  First alert led the flood by "
                  f"{r['lead_hours_vs_onset']:.1f} h")

    Path(args.out).write_text(json.dumps(results, indent=2))

    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)
    print(f"  {'event':42s} {'polls':>6s} {'alerts':>7s} {'lead h':>7s}")
    for r in results:
        lead = f"{r['lead_hours_vs_onset']:.1f}" if r["lead_hours_vs_onset"] is not None else "—"
        print(f"  {r['event'][:42]:42s} {r['polls']:6d} {len(r['alerts']):7d} {lead:>7s}")
    total_polls = sum(r["polls"] for r in results)
    total_alerts = sum(len(r["alerts"]) for r in results)
    if total_polls:
        print(f"\n  {total_alerts} messages across {total_polls} polls "
              f"({100 * total_alerts / total_polls:.1f}% of polls produced one).")
        print("  The rest is silence, which is the design.")
    print(f"\n✓ Saved {args.out}")


if __name__ == "__main__":
    main()
