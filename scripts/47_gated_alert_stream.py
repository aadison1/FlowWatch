#!/usr/bin/env python3
"""
Episode false alarms of what actually pages someone, not of raw model calls.

scripts/28 counts every hour the shipped severity rule says HIGH+. But the
dispatcher (scripts/33) does not page on every such hour: at official gauges
it drops a HIGH whose confidence_pct is under 25% (a CRITICAL always pages).
That floor was invisible to every episode metric so far, and it matters more
from v7 on, for a specific reason:

  v7's class-weighted classifier made T+6h episode FAR at official gauges
  worse than v5's — 52.3% -> 64.2%, +25% alerts, mostly short flickers — and
  also inflated the probabilities confidence_pct is read from (scripts/46).
  A flicker at inflated confidence clears the floor; the same flicker at an
  honest confidence may not. So whether v7's T+6h cost is real for an
  operator depends on the confidence being calibrated.

This reproduces the API's per-hour confidence exactly enough to gate on:
shipped severity = max(classifier, threshold-from-height), confidence =
100 * p[shipped class] minus the interval-width penalty, clipped to [10, 99]
— then applies the floor, and scores episodes as scripts/28 does. It omits
the data-quality and horizon-reliability ceilings, which only ever lower
confidence, so the gated counts here are an upper bound on what would page.

Usage:
  python3 scripts/47_gated_alert_stream.py \\
      --bundle v5=models/forecast_model_xgb_v5.pkl \\
      --bundle v7=models/forecast_model_xgb_v7.pkl \\
      [--calibration data/confidence_calibration.json] [--floors 0,25]
Output:
  data/gated_alert_stream.json
"""

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
ep = import_module("28_episode_false_alarms")
calib = import_module("46_confidence_calibration")

DATASET_DIR = Path("data/processed/forecast_dataset")
STAGES_FILE = Path("data/raw/flood_stages.csv")
OUT_FILE    = Path("data/gated_alert_stream.json")
HORIZONS    = (1, 3, 6)
HIGH, CRITICAL = 3, 4
OFFICIAL    = ("nws", "nws_spatial")


def api_confidence(p_reported, pred_h, q10, q90, current):
    """scripts/14's confidence_pct, less the ceilings (which only lower it)."""
    lo, hi = np.minimum(q10, q90), np.maximum(q10, q90)
    lo, hi = np.minimum(lo, pred_h), np.maximum(hi, pred_h)
    penalty = np.minimum(30.0, (hi - lo) / np.maximum(0.1, current) * 30.0)
    return np.clip(p_reported * 100 - penalty, 10.0, 99.0)


def event_leads(alerts: list, events: list, h: int) -> list:
    """
    Hours of warning for each flood an alert stream caught.

    Episodes are indexed by when the forecast was ISSUED; a row at hour t
    whose truth is ">= HIGH" means the river is >= HIGH at t + h. So an event
    starting at row e0 is a flood that began at real time e0 + h, and the
    first overlapping alert issued at a0 warned (e0 + h) - a0 hours ahead.
    Overlap-based detection alone cannot tell an early warning from a late
    one — persistence "detects" every flood, at the moment it is already
    happening — so a rule change is judged on this too.
    """
    out = []
    for e0, e1 in events:
        starts = [a0 for a0, a1 in alerts if ep.overlaps((a0, a1), (e0, e1))]
        if starts:
            out.append(float(e0 + h - min(starts)))
    return out


def persisted(flag: np.ndarray, hours: np.ndarray, k: int) -> np.ndarray:
    """
    True where `flag` has held for k consecutive hourly runs, ending now.

    v7's T+6h false alarms are short flickers — 31% raised on a river that
    never left its banks, against 4.5% for v5 — and a flicker by definition
    does not persist. Requiring the call in two consecutive sweeps costs at
    most an hour of lead on a real flood. A gap in the hour index breaks a
    run, so an outage cannot stitch two separate calls together.
    """
    if k <= 1:
        return flag
    run = np.zeros(len(flag), dtype=int)
    for i in range(len(flag)):
        if flag[i]:
            run[i] = run[i - 1] + 1 if i and flag[i - 1] and hours[i] - hours[i - 1] == 1 else 1
    return run >= k


ALL_HORIZONS = (1, 2, 3, 4, 5, 6)
LAYOUT_FILE = Path("data/raw/upstream_training_layout.csv")
RELIAB_FILE = Path("data/raw/gauge_horizon_reliability.csv")
LOOKAHEAD_H = 6        # an alert up to this long before onset is a warning for it


# Upstream-flood watch suffix: prob20up pages as prob20, plus whenever an
# official upstream gauge is at/above its moderate stage and rising;
# prob20upf3 also requires it to be rising >= 3 ft in 3 h (a flood wave, not
# a slow lowland river that stays high for weeks).
UP_RE = re.compile(r"up(?:f(\d+(?:\.\d+)?))?$")


def base_rule(rule: str) -> str:
    """The forecast rule under an optional upstream-watch suffix."""
    m = UP_RE.search(rule)
    return rule[:m.start()] if m and m.start() > 0 else rule


def up_rate_floor(rule: str):
    """None if the rule has no upstream watch, else the minimum 3 h rise (ft)."""
    m = UP_RE.search(rule)
    if not m or m.start() == 0:
        return None
    return float(m.group(1)) if m.group(1) else 0.0


def upstream_flood(df, sid, layout, official_stages, min_rate=0.0):
    """
    Hours when a gauge upstream of this one, with official NWS stages, is at
    or above ITS OWN moderate stage and rising — the signal a river
    forecaster routes downstream. Read from the same up{k}_* features the
    model gets (current upstream state, not lagged), slot by slot through
    the training layout (scripts/51). Kerr County 2025 is why: the model had
    Hunt in record flood, rising 18 ft in three hours, and forecast
    Kerrville, three hours downstream, to rise five feet.
    """
    out = np.zeros(len(df), dtype=bool)
    for k in range(1, 4):
        uid = layout.get((sid, k))
        st_up = official_stages.get(uid) if uid else None
        cols = (f"up{k}_height", f"up{k}_rate_3h", f"up{k}_has_data")
        if st_up is None or pd.isna(st_up[2]) or not all(c in df for c in cols):
            continue
        out |= ((df[cols[2]].to_numpy() > 0) & (df[cols[0]].to_numpy() >= st_up[2])
                & (df[cols[1]].to_numpy() > min_rate))
    return out


def rule_severity_and_confidence(rule, q, pred_h, q10, q90, current, st, corr_h):
    """
    Severity and confidence for one rule — the one place both the per-horizon
    and the combined scoring get them, so the two can never disagree about
    what a rule means.

      shipped      max(classifier, height class); classifier confidence
      height       height class; classifier confidence
      heightconf   height class; the height forecast's class probability
      hybridconf   height class, escalated by the classifier when IT calls
                   HIGH+ (fast, extreme rises the change model shrinks);
                   class probability for height calls, classifier's otherwise
      persistence  today's observed class; no forecast at all
    """
    if q.shape[1] < 5:
        q = np.pad(q, ((0, 0), (0, 5 - q.shape[1])))
    cls = q.argmax(1)
    from_height = ep.height_to_severity(pred_h, st)
    if rule == "shipped":
        sev = np.maximum(cls, from_height)
    elif rule in ("height", "heightconf"):
        sev = from_height
    elif rule == "hybridconf":
        sev = np.where(cls >= HIGH, np.maximum(cls, from_height), from_height)
    elif rule == "persistence":
        sev = ep.height_to_severity(current, st)
    elif rule.startswith("prob"):
        # probabilistic: page when P(height >= the moderate stage) >= tau,
        # CRITICAL when P(height >= major) >= tau — from the same calibrated
        # forecast. One interpretable knob: "a tau chance of a moderate flood".
        # "probhyb<tau>": the same, OR the classifier calling HIGH+.
        hybrid = rule.startswith("probhyb")
        tau = int(rule[7:] if hybrid else rule[4:]) / 100
        from scipy.special import ndtr
        stv = np.maximum.accumulate(np.array([np.inf if pd.isna(v) else float(v) for v in st]))
        sigma = np.maximum(np.abs(q90 - q10) / (2 * 1.2815515655446004), 0.01)
        with np.errstate(invalid="ignore"):
            p_high = 1 - ndtr((stv[2] - pred_h) / sigma)
            p_crit = 1 - ndtr((stv[3] - pred_h) / sigma)
        sev = np.minimum(from_height, HIGH - 1)
        sev = np.where(p_high >= tau, HIGH, sev)
        sev = np.where(p_crit >= tau, CRITICAL, sev)
        if hybrid:
            sev = np.where(cls >= HIGH, np.maximum(sev, cls), sev)
        return sev, np.full(len(sev), 100.0)      # tau IS the confidence gate
    else:
        raise ValueError(rule)
    m, alpha = corr_h if corr_h else (None, None)
    clf_conf = api_confidence(calib.stated_confidence(q, sev, m, alpha), pred_h, q10, q90, current)
    if rule in ("heightconf", "hybridconf"):
        h_conf = 100 * ep.train_mod.class_probability(pred_h, q10, q90, st, sev)
        conf = np.where(sev == from_height, h_conf, clf_conf) if rule == "hybridconf" else h_conf
    else:
        conf = clf_conf
    return sev, conf


def split_gate(rule: str):
    """'prob20rh' -> ('prob20', True): the rh suffix gates out hours beyond the
    gauge's reliable horizon (scripts/32; docs §5t, dispatcher default since
    2026-10-14)."""
    return (rule[:-2], True) if rule.endswith("rh") else (rule, False)


def score_combined(acc, preds, variants, floors, st, current, hours, years, sid="", up_flood=None,
                   max_h=None):
    """
    The stream scripts/33 actually sends, per gauge: in each hour an alert is
    live if the river is already >= HIGH (horizon 0) or ANY of T+1..T+6h
    passes the gates — severity >= HIGH, confidence floor (never on
    CRITICAL), and from 4 h out the call must have held for two consecutive
    hours. Floods are the observed river (current height >= the HIGH stage),
    in real time. An alert episode warns for a flood if it is live within
    LOOKAHEAD_H hours before onset or during it; lead = onset - first such
    alert, negative when the page came after the river was already HIGH.
    """
    obs = ep.height_to_severity(current, st)
    events = ep.episodes(obs >= HIGH, hours)
    for vname, (bname, corr, rule) in variants.items():
        for floor in floors:
            fire = obs >= HIGH                             # "now" triggers too
            brule, gated = split_gate(base_rule(rule))
            for h in ALL_HORIZONS:
                if gated and max_h is not None and h > max_h:
                    continue
                q, pred_h, q10, q90 = preds[bname][h]
                sev, conf = rule_severity_and_confidence(
                    brule, q, pred_h, q10, q90, current, st, corr[h] if corr else None)
                f = (sev >= HIGH) & ((conf >= floor) | (sev == CRITICAL))
                fire |= persisted(f, hours, 2 if h >= 4 else 1)
            floor_ft = up_rate_floor(rule)
            if floor_ft is not None and up_flood is not None:
                fire |= up_flood[floor_ft]
            tally_stream(acc[(vname, floor)], fire, obs, events, st, current, hours, years, sid)


def tally_stream(a, fire, obs, events, st, current, hours, years, sid=""):
    """
    Score one gauge's paging stream (`fire`, one bool per hourly run) into
    accumulator `a`. Split out of score_combined so a paging rule that is not
    a per-horizon severity rule (scripts/63's exceedance model) is scored by
    exactly this code and not a copy of it.
    """
    alerts = ep.episodes(fire, hours)
    a["alerts"] += len(alerts)
    a["events"] += len(events)
    a["years"] += years
    for a0, a1 in alerts:
        if not any(a0 <= e1 and a1 >= e0 - LOOKAHEAD_H for e0, e1 in events):
            a["false"] += 1
            # What the false page was wrong by: the highest class the
            # river actually reached while the page could still have
            # come true, and how far below the moderate stage it
            # crested. A near-miss (river one class below) is a
            # different conversation with an EM than a page on a
            # quiet river.
            win = (hours >= a0) & (hours <= a1 + LOOKAHEAD_H)
            if win.any():
                a.setdefault("false_detail", []).append(
                    (int(obs[win].max()), float(st[2] - np.nanmax(current[win])), sid))
    for e0, e1 in events:
        starts = [a0 for a0, a1 in alerts if a0 <= e1 and a1 >= e0 - LOOKAHEAD_H]
        in_ev = (hours >= e0) & (hours <= e1)
        peak = int(obs[in_ev].max()) if in_ev.any() else HIGH
        # rise: hours from the last reading below action stage to onset
        before = np.flatnonzero((hours < e0) & (obs < 1))
        rise = float(e0 - hours[before[-1]]) if len(before) else np.nan
        lead = float(e0 - min(starts)) if starts else np.nan
        a.setdefault("events_detail", []).append((peak, rise, lead))
        if starts:
            a["leads"].append(lead)


def lead_summary(leads: list) -> dict:
    if not leads:
        return {"median_lead_h": None, "warned_1h_before": None, "caught": 0}
    a = np.array(leads)
    return {"median_lead_h": float(np.median(a)), "warned_1h_before": float((a >= 1).mean()),
            "caught": int(len(a))}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bundle", action="append", required=True, help="label=path")
    ap.add_argument("--calibration", default=None,
                    help="optional scripts/46 JSON; adds a '<label>_cal' variant for the last bundle")
    ap.add_argument("--combined", action="store_true",
                    help="also score the stream the dispatcher really sends: the earliest "
                         "of T+0..T+6h that passes the gates, against observed floods, "
                         "with lead time")
    ap.add_argument("--rules", default="shipped",
                    help="severity rules to compare: shipped = max(classifier, "
                         "height), height = forecast height's flood category alone")
    ap.add_argument("--floors", default="0,25")
    ap.add_argument("--persist", default="1,2",
                    help="consecutive hourly runs a call must hold before it pages; "
                         "1 = page on first sight (the dispatcher today)")
    ap.add_argument("--stations-from", default=None, metavar="JSON",
                    help="restrict to a JSON file's gauge_ids, e.g. scripts/44's "
                         "output, so the model is scored on exactly NWS's gauges")
    ap.add_argument("--out", default=str(OUT_FILE))
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    floors = [float(x) for x in args.floors.split(",")]
    persists = [int(x) for x in args.persist.split(",")]
    gates = [(fl, k) for fl in floors for k in persists]

    bundles = dict(b.split("=", 1) for b in args.bundle)
    bundles = {k: joblib.load(v) for k, v in bundles.items()}
    last = list(bundles)[-1]

    # Each bundle is gated with the confidence correction it carries — what
    # the API serves (scripts/14 reported_probability). A bundle without one
    # is read raw. --calibration adds a "<last>_cal" variant from a
    # scripts/46 JSON, for testing a correction not yet written into a bundle.
    def own_correction(b):
        c = b.get("class_prior_correction")
        if not c:
            return None
        return {int(h): (np.array(c["multiplier"][h]),
                         a if isinstance(a, dict) else {"high": a, "low": a})
                for h, a in c["alpha"].items()}
    rules = args.rules.split(",")
    variants = {(k if rule == "shipped" else f"{k}_{rule}"): (k, own_correction(b), rule)
                for k, b in bundles.items() for rule in rules}
    cal_path = Path(args.calibration) if args.calibration else None
    if cal_path is not None and cal_path.is_file():
        c = json.loads(cal_path.read_text())
        # an early scripts/46 stored one exponent per horizon; it now stores
        # one for HIGH+ calls and one for the rest
        corr = {int(h): (np.array(c["multiplier"][h]),
                         a if isinstance(a, dict) else {"high": a, "low": a})
                for h, a in c["alpha"].items()}
        variants[f"{last}_cal"] = (last, corr, "shipped")
        print(f"calibration for {last}: alpha {c['alpha']}")

    cutoff = ep.train_test_cutoff()
    stages_df = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    stages_df["station_id"] = stages_df["station_id"].str.strip()
    stages_df = stages_df[stages_df["source"].isin(OFFICIAL)]
    stages = {r["station_id"]: [r[c] for c in ep.STAGE_COLS] for _, r in stages_df.iterrows()}
    official_all = {k.lstrip("0"): v for k, v in stages.items()}     # before any --stations-from
    rel = pd.read_csv(RELIAB_FILE, dtype={"station_id": str})
    max_reliable = {r.station_id.lstrip("0"): int(r.max_reliable_horizon)
                    for r in rel.itertuples() if pd.notna(r.max_reliable_horizon)}
    lay = pd.read_csv(LAYOUT_FILE, dtype={"station_id": str, "upstream_id": str})
    layout = {(r.station_id.lstrip("0"), int(r.slot)): r.upstream_id.lstrip("0")
              for r in lay.itertuples()}
    if args.stations_from:
        keep = set(json.loads(Path(args.stations_from).read_text())["gauge_ids"])
        stages = {k: v for k, v in stages.items() if k in keep}

    tallies = defaultdict(lambda: defaultdict(lambda: defaultdict(ep.Tally)))
    leads = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    combined = defaultdict(lambda: {"alerts": 0, "false": 0, "events": 0, "leads": [],
                                    "years": 0.0})
    suppressed = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))

    files = sorted(f for f in DATASET_DIR.glob("*.parquet")
                   if not f.name.startswith(".") and (f.stem.lstrip("0") or f.stem) in stages)
    if args.limit:
        files = files[:args.limit]
    print(f"cutoff {cutoff}; {len(files)} official gauges\n")

    for i, f in enumerate(files):
        sid = f.stem.lstrip("0") or f.stem
        st = stages[sid]
        if any(pd.isna(v) for v in st):
            continue
        df = pd.read_parquet(f)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df = df[df["datetime"] > cutoff].sort_values("datetime")
        if len(df) < 24:
            continue
        hours = ((df["datetime"] - df["datetime"].iloc[0]).dt.total_seconds() // 3600).to_numpy()
        years = (hours[-1] - hours[0] + 1) / 8766.0
        current = df["current_height"].to_numpy()

        preds = {}
        for name, b in bundles.items():
            X = b["scaler"].transform(df[b["feature_cols"]].fillna(0).to_numpy(dtype=np.float32))
            hs = ALL_HORIZONS if args.combined else HORIZONS
            xe = ep.train_mod.height_extra(b, df, sid)
            preds[name] = {h: (b["horizon_models_cls"][h].predict_proba(X),
                               ep.train_mod.predict_height(b, "reg", h, X, current, extra=xe),
                               ep.train_mod.predict_height(b, "q10", h, X, current, extra=xe),
                               ep.train_mod.predict_height(b, "q90", h, X, current, extra=xe))
                           for h in hs}

        if args.combined:
            upf = {fl: upstream_flood(df, sid, layout, official_all, fl)
                   for fl in {up_rate_floor(r) for *_, r in variants.values()} - {None}}
            score_combined(combined, preds, variants, floors, st, current, hours, years, sid, upf,
                           max_h=max_reliable.get(sid))

        for h in HORIZONS:
            y = df[f"target_severity_{h}h"].to_numpy()
            ok = np.isfinite(y)
            if ok.sum() < 24:
                continue
            ev = ep.episodes(y[ok] >= HIGH, hours[ok])
            for vname, (bname, corr, rule) in variants.items():
                q, pred_h, q10, q90 = preds[bname][h]
                shipped, conf = rule_severity_and_confidence(
                    split_gate(base_rule(rule))[0], q, pred_h, q10, q90, current, st, corr[h] if corr else None)
                for floor, k in gates:
                    fire = (shipped >= HIGH) & ((conf >= floor) | (shipped == CRITICAL))
                    fire = persisted(fire[ok], hours[ok], k)
                    al = ep.episodes(fire, hours[ok])
                    hits, caught = ep.match(al, ev)
                    tallies[vname][(floor, k)][h].add(al, ev, hits, caught, years)
                    leads[vname][(floor, k)][h].extend(event_leads(al, ev, h))
                    suppressed[vname][(floor, k)][h] += int(((shipped[ok] >= HIGH) & ~fire).sum())
        if (i + 1) % 50 == 0:
            print(f"  {i+1}/{len(files)}")

    result = {"cutoff": str(cutoff), "scope": "official gauges", "floors": floors,
              "note": "gated = what the dispatcher would page on, less the "
                      "data-quality / horizon-reliability ceilings (upper bound)",
              "results": {v: {f"floor{fl:g}_persist{k}": {
                                  f"T+{h}h": {**t.summary(), "suppressed_hours": suppressed[v][(fl, k)][h],
                                              **lead_summary(leads[v][(fl, k)][h])}
                                  for h, t in hs.items()}
                              for (fl, k), hs in fls.items()}
                          for v, fls in tallies.items()}}
    if args.combined:
        print(f"\nCOMBINED DISPATCHER STREAM (earliest of T+0..6h, gated; floods = observed)")
        print(f"{'variant':16s} {'floor':>5s} {'FAR':>6s} {'alerts/yr':>9s} {'false/yr':>8s} "
              f"{'floods':>6s} {'warned':>6s} {'median lead':>11s} {'>=1h':>6s} {'>=3h':>6s}")
        result["combined"] = {}
        for (v, fl), a in sorted(combined.items()):
            ld = np.array(a["leads"]) if a["leads"] else np.array([np.nan])
            row = {"far": a["false"] / a["alerts"] if a["alerts"] else float("nan"),
                   "alerts_per_gauge_year": a["alerts"] / a["years"],
                   "false_per_gauge_year": a["false"] / a["years"],
                   "floods": a["events"], "warned": len(a["leads"]),
                   "median_lead_h": float(np.nanmedian(ld)),
                   "warned_1h_before": float((ld >= 1).mean()),
                   "warned_3h_before": float((ld >= 3).mean())}
            result["combined"][f"{v}_floor{fl:g}"] = row
            print(f"{v:16s} {fl:5.0f} {row['far']:6.3f} {row['alerts_per_gauge_year']:9.2f} "
                  f"{row['false_per_gauge_year']:8.2f} {a['events']:6d} {len(a['leads']):6d} "
                  f"{row['median_lead_h']:11.1f} {row['warned_1h_before']:6.1%} "
                  f"{row['warned_3h_before']:6.1%}")
    if args.combined:
        print(f"\nLEAD BY KIND OF FLOOD (median h; share warned >= 1 h before onset)")
        print(f"{'variant':16s} {'floor':>5s} {'peak HIGH':>16s} {'peak CRITICAL':>16s} "
              f"{'rise <= 3 h':>16s} {'rise > 3 h':>16s}")
        for (v, fl), a in sorted(combined.items()):
            d = np.array(a.get("events_detail", []), dtype=float)
            if not len(d):
                continue
            cells = []
            for mask in (d[:, 0] == 3, d[:, 0] == 4, d[:, 1] <= 3, d[:, 1] > 3):
                ld = d[mask, 2]
                ld = np.where(np.isnan(ld), -99, ld)
                cells.append(f"{np.median(ld):5.1f} {np.mean(ld >= 1):5.0%} n{mask.sum():<3d}"
                             if mask.any() else " " * 16)
            print(f"{v:16s} {fl:5.0f} " + " ".join(f"{c:>16s}" for c in cells))
            # every flood's (peak class, rise h, lead h): what an operational
            # correction (scripts/73: USGS data latency) is applied to
            result.setdefault("events_detail", {})[f"{v}_floor{fl:g}"] = [
                [int(p), None if np.isnan(r) else float(r), None if np.isnan(l) else float(l)]
                for p, r, l in d]
            result.setdefault("combined_by_kind", {})[f"{v}_floor{fl:g}"] = {
                k: {"median_lead_h": float(np.median(np.where(np.isnan(d[m, 2]), -99, d[m, 2]))) if m.any() else None,
                    "warned_1h_before": float(np.mean(np.where(np.isnan(d[m, 2]), -99, d[m, 2]) >= 1)) if m.any() else None,
                    "n": int(m.sum())}
                for k, m in (("peak_high", d[:, 0] == 3), ("peak_critical", d[:, 0] == 4),
                             ("fast_rise", d[:, 1] <= 3), ("slow_rise", d[:, 1] > 3))}
    if args.combined:
        print(f"\nWHAT THE FALSE PAGES WERE WRONG BY (river's highest class while the page could come true)")
        print(f"{'variant':16s} {'floor':>5s} {'false':>5s} {'quiet':>7s} {'LOW':>7s} "
              f"{'MODERATE':>9s} {'median ft short':>15s}  top gauges")
        for (v, fl), a in sorted(combined.items()):
            fd = a.get("false_detail", [])
            if not fd:
                continue
            cls = np.array([x[0] for x in fd]); short = np.array([x[1] for x in fd])
            top = Counter(x[2] for x in fd).most_common(3)
            row = {"false_pages": len(fd),
                   "river_quiet": int((cls == 0).sum()),      # below action stage throughout
                   "river_low": int((cls == 1).sum()),        # action stage, not minor
                   "river_moderate": int((cls == 2).sum()),   # minor flooding: one class short
                   "median_ft_short_of_moderate": float(np.median(short)),
                   "top_gauges": [[g, n] for g, n in top]}
            result.setdefault("combined_false_detail", {})[f"{v}_floor{fl:g}"] = row
            print(f"{v:16s} {fl:5.0f} {len(fd):5d} {row['river_quiet'] / len(fd):7.0%} "
                  f"{row['river_low'] / len(fd):7.0%} {row['river_moderate'] / len(fd):9.0%} "
                  f"{row['median_ft_short_of_moderate']:15.2f}  "
                  + ", ".join(f"{g} ({n})" for g, n in top))
    Path(args.out).write_text(json.dumps(result, indent=2))

    print(f"\n{'variant':16s} {'floor':>5s} {'k':>2s} {'h':>4s} {'FAR':>6s} {'POD':>6s} "
          f"{'alerts/yr':>9s} {'false/yr':>8s} {'episodes':>8s} {'lead h':>7s} {'>=1h':>6s}")
    for v in variants:
        for fl, k in gates:
            for h in HORIZONS:
                m = tallies[v][(fl, k)][h].summary()
                if not m["alert_episodes"]:
                    continue
                ls = lead_summary(leads[v][(fl, k)][h])
                print(f"{v:16s} {fl:5.0f} {k:2d} T+{h}h {m['episode_false_alarm_rate']:6.3f} "
                      f"{m['episode_pod']:6.3f} {m['alerts_per_station_year']:9.2f} "
                      f"{m['false_alerts_per_station_year']:8.2f} {m['alert_episodes']:8,d} "
                      f"{ls['median_lead_h'] if ls['median_lead_h'] is not None else float('nan'):7.1f} "
                      f"{ls['warned_1h_before'] or 0:6.1%}")
    print(f"\n✓ Saved {args.out}")


if __name__ == "__main__":
    main()
