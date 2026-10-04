#!/usr/bin/env python3
"""
NWS's own river Flood Warning false alarm rate, on the same basis as ours.

Every comparative claim about over-warning in this project has been blocked
on one missing number. `scripts/28` measures this model's episode-level false
alarm rate (36.7% at T+1h on official gauges); nobody had measured the
National Weather Service's on anything like the same footing, so "we
over-warn less / more than NWS" could not be said either way.

The comparable NWS product is the river Flood Warning (VTEC FL.W), not the
Flash Flood Warning. An FL.W is issued for a specific forecast point, and its
H-VTEC line names that point (NWSLI, e.g. DALT2) and the flood category NWS
expects it to reach (1 minor, 2 moderate, 3 major). That makes a like-for-
like test possible:

  this model   HIGH+ alert episode   "moderate stage or worse is coming"
  NWS          FL.W while its H-VTEC severity is 2 or 3   (the same claim)

and, one class down, any FL.W against observed minor flooding (the claim
the warning itself makes, and NWS's own verification criterion).

Why the product TEXT, not IEM's warning summary table: that table carries one
severity per event, and it is not the maximum. Fort Worth's event 112 of 2024
at CART2 was issued minor, upgraded to moderate four hours later, then eased
— the summary says minor. Scoring from it would silently drop every mid-event
upgrade from NWS's moderate-warning count. So every FLW/FLS product is
parsed, and each segment's P-VTEC (the event) is paired with its H-VTEC (the
point and the category it forecast at that moment).

Ground truth is the gauge record this project already trains on (hourly
means of 15-min USGS readings), checked against the same flood stages. That
is deliberately the SAME truth scripts/28 scores the model against. Because
an hourly mean clips short peaks — which would count some of NWS's correct
warnings as false — every NWS warning that fails on hourly data is re-checked
against USGS instantaneous (15-min) readings, and both rates are reported.

Scope and window:
  gauges   official NWS-stage gauges (`source == nws`) that NWS maps to a
           USGS site — the population our "official" FAR is quoted on
  window   the model's chronological test period: training cutoff → end of
           the gauge record, so neither side is scored on data the model saw

Usage:
  python3 scripts/44_nws_false_alarm_rate.py [--tolerances 1,6,24]
Output:
  data/nws_false_alarm_rate.json

Requires network the first time (IEM text archive, NWPS, USGS); everything
fetched is cached under data/raw/nws_products/ and data/raw/usgs_iv_instant/.
"""

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import requests

MODELS_DIR   = Path("models")
STAGES_FILE  = Path("data/raw/flood_stages.csv")
IV_DIR       = Path("data/raw/usgs_iv")
PRODUCT_DIR  = Path("data/raw/nws_products")
INSTANT_DIR  = Path("data/raw/usgs_iv_instant")
LID_MAP_FILE = Path("data/raw/nws_lid_usgs_map.csv")
OUT_FILE     = Path("data/nws_false_alarm_rate.json")

IEM_AFOS  = "https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py"
NWPS      = "https://api.water.noaa.gov/nwps/v1"
USGS_IV   = "https://waterservices.usgs.gov/nwis/iv/"
PILS      = ("FLW", "FLS")   # warning issuances, and the statements that
                             # continue / upgrade / cancel them
MERGE_GAP_H = 2              # same episode construction as scripts/28

P_H_VTEC = re.compile(
    r"/O\.(?P<act>[A-Z]{3})\.(?P<office>[A-Z]{4})\.FL\.W\.(?P<etn>\d{4})\."
    r"(?P<beg>\d{6}T\d{4}Z)-(?P<end>\d{6}T\d{4}Z)/\s*\n"
    r"/(?P<lid>[A-Z0-9]{5})\.(?P<sev>[N0-3U])\.(?P<cause>[A-Z]{2})\."
    r"(?P<hbeg>\d{6}T\d{4}Z)\.(?P<crest>\d{6}T\d{4}Z)\.(?P<hend>\d{6}T\d{4}Z)\."
    r"(?P<rec>[A-Z]{2})/"
)
WMO_HEADER = re.compile(r"^[A-Z]{4}\d{2} [A-Z]{4} (\d{2})(\d{2})(\d{2})", re.M)


def vtec_time(s: str):
    """VTEC yymmddThhmmZ -> UTC Timestamp; the all-zero 'until further notice' -> None."""
    if s.startswith("000000"):
        return None
    return pd.Timestamp(pd.to_datetime(s, format="%y%m%dT%H%MZ"), tz="UTC")


# ─── Fetching (cached) ───────────────────────────────────────────────────────

def fetch_lid_map(session) -> pd.DataFrame:
    """NWS forecast point (lid) -> USGS site for every Texas NWPS gauge."""
    if LID_MAP_FILE.exists():
        return pd.read_csv(LID_MAP_FILE, dtype={"usgs_id": str})
    print("  Fetching the NWPS gauge list (one request, ~13k gauges)...")
    gauges = session.get(f"{NWPS}/gauges", timeout=180).json()["gauges"]
    tx = [g for g in gauges if (g.get("state") or {}).get("abbreviation") == "TX"]
    rows = []
    for i, g in enumerate(tx):
        d = {}
        for _ in range(3):
            try:
                d = session.get(f"{NWPS}/gauges/{g['lid']}", timeout=30).json()
                break
            except Exception:
                time.sleep(3)
        rows.append({"lid": g["lid"], "usgs_id": str(d.get("usgsId") or ""),
                     "wfo": (g.get("wfo") or {}).get("abbreviation", "")})
        time.sleep(0.2)
        if (i + 1) % 100 == 0:
            print(f"    {i+1}/{len(tx)}")
    df = pd.DataFrame(rows)
    LID_MAP_FILE.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(LID_MAP_FILE, index=False)
    return df


def fetch_month(session, pil: str, wfo: str, month: pd.Timestamp) -> str:
    """One office's products of one type for one calendar month, raw text."""
    PRODUCT_DIR.mkdir(parents=True, exist_ok=True)
    dest = PRODUCT_DIR / f"{pil}{wfo}_{month:%Y%m}.txt"
    if dest.exists():
        return dest.read_text(encoding="latin1")
    end = month + pd.offsets.MonthBegin(1)
    params = {"pil": f"{pil}{wfo}", "fmt": "text", "limit": 9999,
              "sdate": f"{month:%Y-%m-%d}", "edate": f"{end:%Y-%m-%d}"}
    for attempt in range(4):
        try:
            r = session.get(IEM_AFOS, params=params, timeout=300)
            r.raise_for_status()
            break
        except requests.RequestException as e:
            if attempt == 3:
                raise
            print(f"    {pil}{wfo} {month:%Y-%m}: {e} — retrying")
            time.sleep(5 * (attempt + 1))
    # IEM answers an unknown pil / empty month with a short notice, not an
    # error; cache it too so a re-run does not re-ask
    dest.write_text(r.text, encoding="latin1")
    time.sleep(1.0)   # IEM rate-limits aggressively (see scripts/15)
    return r.text


# ─── Parsing ─────────────────────────────────────────────────────────────────

def product_time(text: str, month: pd.Timestamp):
    """
    Issuance time from the WMO header's DDHHMM. The request was for one
    calendar month, so year and month come from the request — the archive's
    edate is exclusive and its sdate is inclusive, so the day always belongs
    to that month.
    """
    m = WMO_HEADER.search(text)
    if not m:
        return None
    dd, hh, mm = map(int, m.groups())
    try:
        return pd.Timestamp(year=month.year, month=month.month, day=dd,
                            hour=hh, minute=mm, tz="UTC")
    except ValueError:
        return None


def parse_segments(raw: str, month: pd.Timestamp) -> list:
    """Every FL.W segment in a month of products, with its product's time."""
    out = []
    for prod in raw.split("\x01"):
        if "FL.W." not in prod:
            continue
        t = product_time(prod, month)
        if t is None:
            continue
        for m in P_H_VTEC.finditer(prod):
            out.append({
                "t": t, "act": m["act"], "office": m["office"], "etn": int(m["etn"]),
                "lid": m["lid"], "sev": m["sev"],
                "beg": vtec_time(m["beg"]), "end": vtec_time(m["end"]),
                "crest": vtec_time(m["crest"]),
            })
    return out


def build_events(segments: list, window_end: pd.Timestamp) -> list:
    """
    Collapse product segments into one record per warning event at one point.

    An event is (office, ETN, lid). ETNs restart every January, so a key seen
    again more than 30 days after its last product is a new event.

      issued        first product time — when anyone was first told
      valid_start   the NEW's P-VTEC begin, which can be in the future
      end           CAN → that product's time; EXP → the P-VTEC end;
                    otherwise the last P-VTEC end we saw (or the last
                    product's time if it was 'until further notice')
      mod_from      the first product time forecasting severity 2 or 3 —
                    when this became a moderate-flood warning
    """
    by_key = defaultdict(list)
    for s in sorted(segments, key=lambda s: s["t"]):
        by_key[(s["office"], s["etn"], s["lid"])].append(s)

    events = []
    for (office, etn, lid), segs in by_key.items():
        groups, cur = [], [segs[0]]
        for s in segs[1:]:
            if (s["t"] - cur[-1]["t"]) > pd.Timedelta(days=30):
                groups.append(cur)
                cur = []
            cur.append(s)
        groups.append(cur)

        for g in groups:
            issued = g[0]["t"]
            start = g[0]["beg"] or issued
            last = g[-1]
            if last["act"] == "CAN":
                end = last["t"]
            elif last["act"] == "EXP":
                end = last["end"] or last["t"]
            else:
                end = last["end"] or min(last["t"] + pd.Timedelta(hours=24), window_end)
            end = max(end, start)
            sevs = [int(s["sev"]) for s in g if s["sev"] in "0123"]
            mod = [s["t"] for s in g if s["sev"] in "23"]
            events.append({
                "office": office, "etn": etn, "lid": lid,
                "issued": issued, "start": start,
                "end": end,
                "max_severity": max(sevs) if sevs else None,
                "first_severity": int(g[0]["sev"]) if g[0]["sev"] in "0123" else None,
                "mod_from": min(mod) if mod else None,
                "n_products": len(g),
            })
    return events


# ─── Truth ───────────────────────────────────────────────────────────────────

def iv_path(station_id: str):
    """Same leading-zero recovery as scripts/11 (gotcha 13)."""
    for cand in (station_id, station_id.zfill(8), "0" + station_id):
        p = IV_DIR / f"{cand}.parquet"
        if p.exists():
            return p
    return None


def load_hourly(station_id: str, t0, t1):
    p = iv_path(station_id)
    if p is None:
        return None
    df = pd.read_parquet(p, columns=["datetime", "gage_height_ft"])
    dt = pd.to_datetime(df["datetime"], utc=True)
    s = pd.Series(df["gage_height_ft"].to_numpy(), index=dt)
    s = s[(s.index > t0) & (s.index <= t1)]
    s = s[(s > -100) & np.isfinite(s)]      # -999 sensor-failure sentinel
    return s.sort_index()


def instant_max(session, station_id: str, t0, t1):
    """
    Peak 15-min USGS gage height in [t0, t1], or None. Cached per request so
    re-runs are free. Used only to re-check warnings that fail on hourly
    means, which clip short crests.
    """
    INSTANT_DIR.mkdir(parents=True, exist_ok=True)
    site = station_id.zfill(8) if len(station_id) <= 8 else station_id.zfill(10)
    dest = INSTANT_DIR / f"{site}_{t0:%Y%m%d%H}_{t1:%Y%m%d%H}.json"
    if dest.exists():
        v = json.loads(dest.read_text())["max"]
        return v
    params = {"sites": site, "parameterCd": "00065", "format": "json",
              "startDT": f"{t0:%Y-%m-%dT%H:%MZ}", "endDT": f"{t1:%Y-%m-%dT%H:%MZ}"}
    vmax = None
    for attempt in range(3):
        try:
            r = session.get(USGS_IV, params=params, timeout=120)
            if r.status_code == 404:
                break
            r.raise_for_status()
            vals = []
            for ts in r.json()["value"]["timeSeries"]:
                for block in ts["values"]:
                    for v in block["value"]:
                        try:
                            x = float(v["value"])
                        except (TypeError, ValueError):
                            continue
                        if x > -100:
                            vals.append(x)
            vmax = max(vals) if vals else None
            break
        except (requests.RequestException, ValueError, KeyError) as e:
            if attempt == 2:
                print(f"    ! USGS IV {site}: {e}")
                return None       # unknown — do NOT cache a failure as 'no data'
            time.sleep(3 * (attempt + 1))
    dest.write_text(json.dumps({"max": vmax}))
    time.sleep(0.3)
    return vmax


def episodes(flag: np.ndarray, hours: np.ndarray) -> list:
    """scripts/28's construction, on real time: runs of True, merged over short gaps."""
    idx = np.flatnonzero(flag)
    if len(idx) == 0:
        return []
    runs, start, prev = [], hours[idx[0]], hours[idx[0]]
    for h in hours[idx[1:]]:
        if h - prev > MERGE_GAP_H:
            runs.append((start, prev))
            start = h
        prev = h
    runs.append((start, prev))
    return runs


# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tolerances", default="1,6,24",
                    help="hours of slack when matching a warning to observed flooding")
    ap.add_argument("--no-instant", action="store_true",
                    help="skip the 15-min re-check of warnings that fail on hourly data")
    ap.add_argument("--out", default=str(OUT_FILE))
    args = ap.parse_args()
    tolerances = [int(x) for x in args.tolerances.split(",")]

    print("=" * 70)
    print("NWS RIVER FLOOD WARNING — FALSE ALARM RATE ON THE MODEL'S BASIS")
    print("=" * 70)

    summary = json.loads((MODELS_DIR / "forecast_training_summary.json").read_text())
    cutoff = pd.Timestamp(summary["train_test_cutoff"], tz="UTC")

    session = requests.Session()
    session.headers["User-Agent"] = "FlowWatch research (Texas flood forecast)"

    stages = pd.read_csv(STAGES_FILE, dtype={"station_id": str})
    stages["station_id"] = stages["station_id"].str.strip()
    official = stages[stages["source"] == "nws"].set_index("station_id")

    lids = fetch_lid_map(session)
    lids = lids[lids["usgs_id"].fillna("").str.len() > 0].copy()
    lids["sid"] = lids["usgs_id"].str.lstrip("0")
    lids = lids[lids["sid"].isin(official.index)]
    lid_to_sid = dict(zip(lids["lid"], lids["sid"]))
    wfos = sorted(lids["wfo"].dropna().unique())
    print(f"\n  {len(lid_to_sid)} official gauges have an NWS forecast point; "
          f"offices: {', '.join(wfos)}")

    # the window ends where the gauge record ends, the same end the model's
    # test rows have
    series, window_end = {}, cutoff
    for sid in set(lid_to_sid.values()):
        s = load_hourly(sid, cutoff, pd.Timestamp("2100-01-01", tz="UTC"))
        if s is not None and len(s):
            series[sid] = s
            window_end = max(window_end, s.index[-1])
    print(f"  window: {cutoff} → {window_end}")

    print("\nFetching FLW/FLS products (cached after the first run)...")
    segments = []
    months = pd.date_range(cutoff.tz_localize(None).to_period("M").to_timestamp(),
                           window_end.tz_localize(None), freq="MS")
    for wfo in wfos:
        n0 = len(segments)
        for pil in PILS:
            for m in months:
                segments += parse_segments(fetch_month(session, pil, wfo, m), m)
        print(f"  {wfo}: {len(segments) - n0:,} FL.W segments")

    events = [e for e in build_events(segments, window_end)
              if e["lid"] in lid_to_sid and e["end"] > cutoff and e["issued"] <= window_end]
    print(f"\n  {len(events):,} FL.W events at official gauges in the window")

    # ── score every warning event ───────────────────────────────────────────
    records = []
    for e in events:
        sid = lid_to_sid[e["lid"]]
        st = official.loc[sid]
        s = series.get(sid)
        if s is None:
            continue
        rec = {**{k: (str(v) if isinstance(v, pd.Timestamp) else v) for k, v in e.items()},
               "station_id": sid,
               "minor_stage": float(st["minor_stage"]),
               "moderate_stage": float(st["moderate_stage"])}
        for tol in tolerances:
            pad = pd.Timedelta(hours=tol)
            for level, t_from, stage in (
                ("any",      e["start"],    st["minor_stage"]),
                ("moderate", e["mod_from"], st["moderate_stage"]),
            ):
                if t_from is None or pd.isna(stage):
                    continue
                w = s[(s.index >= t_from - pad) & (s.index <= e["end"] + pad)]
                rec[f"{level}_tol{tol}_observed_h"] = int(len(w))
                rec[f"{level}_tol{tol}_peak"] = float(w.max()) if len(w) else None
                rec[f"{level}_tol{tol}_hit"] = bool(len(w) and w.max() >= stage)
        records.append(rec)

    if not args.no_instant:
        tol = min(tolerances)
        misses = [r for r in records
                  for lvl in ("any", "moderate") if r.get(f"{lvl}_tol{tol}_hit") is False]
        print(f"\nRe-checking {len(misses)} hourly-data misses against 15-min USGS readings...")
        for i, r in enumerate(misses):
            for lvl, stage_key, from_key in (("any", "minor_stage", "start"),
                                             ("moderate", "moderate_stage", "mod_from")):
                if r.get(f"{lvl}_tol{tol}_hit") is not False or r.get(f"{lvl}_tol{tol}_instant") is not None:
                    continue
                pad = pd.Timedelta(hours=tol)
                t0 = pd.Timestamp(r[from_key]) - pad
                t1 = pd.Timestamp(r["end"]) + pad
                vmax = instant_max(session, r["station_id"], t0, t1)
                r[f"{lvl}_tol{tol}_instant_peak"] = vmax
                r[f"{lvl}_tol{tol}_instant"] = (None if vmax is None
                                                else bool(vmax >= r[stage_key]))
            if (i + 1) % 50 == 0:
                print(f"  {i+1}/{len(misses)}")

    # ── observed flood episodes, for detection ──────────────────────────────
    ev_by_sid = defaultdict(list)
    for e in events:
        ev_by_sid[lid_to_sid[e["lid"]]].append(e)

    detection = {"moderate": [], "any": []}
    gauge_years = 0.0
    for sid, s in series.items():
        st = official.loc[sid]
        hours = ((s.index - cutoff).total_seconds() // 3600).to_numpy()
        gauge_years += (hours[-1] - hours[0] + 1) / 8766.0
        for level, stage in (("moderate", st["moderate_stage"]), ("any", st["minor_stage"])):
            if pd.isna(stage):
                continue
            for h0, h1 in episodes(s.to_numpy() >= stage, hours):
                t0 = cutoff + pd.Timedelta(hours=float(h0))
                t1 = cutoff + pd.Timedelta(hours=float(h1))
                one = pd.Timedelta(hours=1)
                cover = [w for w in ev_by_sid.get(sid, [])
                         if w["start"] <= t1 + one and w["end"] >= t0 - one]
                lead = (max((t0 - w["issued"]).total_seconds() / 3600 for w in cover)
                        if cover else None)
                # For moderate flooding, also the stricter reading: was a
                # warning *calling for moderate* in effect, and how long
                # before onset did it say so. Crediting a minor-flood warning
                # with catching a moderate flood flatters NWS the same way
                # crediting a MODERATE forecast with a HIGH event would
                # flatter the model.
                mcover = [w for w in cover if w["mod_from"] is not None
                          and w["mod_from"] <= t1 + one]
                mlead = (max((t0 - w["mod_from"]).total_seconds() / 3600 for w in mcover)
                         if mcover else None)
                detection[level].append({"station_id": sid, "start": str(t0),
                                         "duration_h": int(h1 - h0 + 1),
                                         "warned": bool(cover), "lead_h": lead,
                                         "warned_at_level": bool(mcover) if level == "moderate" else bool(cover),
                                         "lead_at_level_h": mlead if level == "moderate" else lead})

    # ── summarise ────────────────────────────────────────────────────────────
    def far_block(level, tol, use_instant):
        key = f"{level}_tol{tol}_hit"
        rs = [r for r in records if key in r]
        if level == "moderate":
            rs = [r for r in rs if r.get("mod_from")]
        # A warning with no gauge reading anywhere in its window can't be
        # verified either way; counting it false would score a gauge outage
        # as an NWS error. The model is never scored on hours without data
        # either, so these leave the denominator and are reported.
        unverifiable = sum(1 for r in rs if not r.get(f"{level}_tol{tol}_observed_h"))
        rs = [r for r in rs if r.get(f"{level}_tol{tol}_observed_h")]
        n = len(rs)
        if not n:
            return None
        hits = 0
        for r in rs:
            h = r[key]
            if not h and use_instant and r.get(f"{level}_tol{tol}_instant"):
                h = True
            hits += int(h)
        return {"warnings": n, "verified": hits, "false": n - hits,
                "unverifiable_no_data": unverifiable,
                "far": round(1 - hits / n, 4),
                "warnings_per_gauge_year": round(n / gauge_years, 3),
                "false_per_gauge_year": round((n - hits) / gauge_years, 3)}

    def det_block(level):
        d = detection[level]
        if not d:
            return None
        out = {"events": len(d)}
        for tag, wk, lk in (("any_warning", "warned", "lead_h"),
                            ("warning_at_level", "warned_at_level", "lead_at_level_h")):
            warned = [x for x in d if x[wk]]
            leads = [x[lk] for x in warned]
            out[tag] = {
                "warned": len(warned), "pod": round(len(warned) / len(d), 4),
                "median_lead_h": round(float(np.median(leads)), 1) if leads else None,
                "warned_before_onset": round(float(np.mean([l > 0 for l in leads])), 4) if leads else None,
                # POD counting only warnings issued before the flood began
                "pod_before_onset": round(sum(l > 0 for l in leads) / len(d), 4),
            }
        return out

    def near_miss(level, tol):
        """What a false warning was wrong by — scripts/30's question, asked of NWS."""
        key, stage_key = f"{level}_tol{tol}_hit", ("moderate_stage" if level == "moderate" else "minor_stage")
        false = [r for r in records if r.get(key) is False
                 and not r.get(f"{level}_tol{tol}_instant")
                 and (level != "moderate" or r.get("mod_from"))]
        if not false:
            return None
        short = [r[stage_key] - r[f"{level}_tol{tol}_peak"] for r in false
                 if r.get(f"{level}_tol{tol}_peak") is not None]
        one_below = sum(1 for r in false if level == "moderate"
                        and r.get(f"{level}_tol{tol}_peak") is not None
                        and r[f"{level}_tol{tol}_peak"] >= r["minor_stage"])
        return {"false": len(false),
                "median_ft_short": round(float(np.median(short)), 2) if short else None,
                "within_1ft": sum(1 for s in short if s <= 1.0),
                "no_data_in_window": sum(1 for r in false if not r.get(f"{level}_tol{tol}_observed_h")),
                "reached_one_class_below": one_below if level == "moderate" else None}

    result = {
        "window_utc": [str(cutoff), str(window_end)],
        "gauges": len(series),
        "gauge_ids": sorted(series),   # scripts/47 --stations-from scores the model on exactly these
        "gauge_years": round(gauge_years, 1),
        "truth": "hourly-mean USGS gage height (the model's own label series); "
                 "'+instant' re-checks hourly misses against 15-min readings",
        "false_alarm_rate": {
            level: {f"tol{tol}h": {"hourly": far_block(level, tol, False),
                                   "hourly+instant": far_block(level, tol, True)
                                   if tol == min(tolerances) and not args.no_instant else None}
                    for tol in tolerances}
            for level in ("moderate", "any")},
        "detection": {level: det_block(level) for level in ("moderate", "any")},
        "false_warning_near_miss": {level: near_miss(level, min(tolerances))
                                    for level in ("moderate", "any")},
        "severity_upgrades": {
            "events": sum(1 for r in records if r.get("first_severity") is not None),
            "upgraded_to_moderate_plus": sum(
                1 for r in records if (r.get("first_severity") or 0) < 2
                and (r.get("max_severity") or 0) >= 2),
        },
        "records": records,
        "detection_episodes": detection,
    }
    Path(args.out).write_text(json.dumps(result, indent=2, default=str))

    print("\n" + "=" * 70)
    print(f"NWS FL.W at {len(series)} official gauges, {gauge_years:.0f} gauge-years")
    print("=" * 70)
    for level, label in (("moderate", "moderate+ warning vs observed moderate"),
                         ("any", "any FL.W vs observed minor flooding")):
        print(f"\n  {label}")
        for tol in tolerances:
            for truth in ("hourly", "hourly+instant"):
                b = result["false_alarm_rate"][level][f"tol{tol}h"].get(truth)
                if b:
                    print(f"    ±{tol:2d}h {truth:15s} FAR={b['far']:.3f}  "
                          f"{b['false']}/{b['warnings']} false  "
                          f"{b['warnings_per_gauge_year']:.2f}/gauge-yr "
                          f"({b['false_per_gauge_year']:.2f} false)  "
                          f"[{b['unverifiable_no_data']} unverifiable]")
        d = result["detection"][level]
        if d:
            for tag in ("any_warning", "warning_at_level"):
                x = d[tag]
                print(f"    detection ({tag}): {x['warned']}/{d['events']} observed episodes "
                      f"(POD {x['pod']:.3f}; {x['pod_before_onset']:.3f} before onset), "
                      f"median lead {x['median_lead_h']} h")
        nm = result["false_warning_near_miss"][level]
        if nm:
            print(f"    false warnings: median {nm['median_ft_short']} ft short of stage, "
                  f"{nm['within_1ft']}/{nm['false']} within 1 ft"
                  + (f", {nm['reached_one_class_below']} reached minor flooding"
                     if nm["reached_one_class_below"] is not None else ""))
    u = result["severity_upgrades"]
    print(f"\n  {u['upgraded_to_moderate_plus']} of {u['events']} events were upgraded to "
          f"moderate+ after issuance (the summary table would have missed these)")
    print(f"\n✓ Saved {args.out}")


if __name__ == "__main__":
    main()
