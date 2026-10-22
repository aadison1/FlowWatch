#!/usr/bin/env python3
"""
Alert dispatcher — the part that actually tells somebody.

Until now this system computed forecasts and told nobody. `scripts/24` pings
dependencies and exits; the dashboard requires a human to already be looking at
it. An emergency-management tool that needs a browser tab open is not an
alerting system, and a flood warning nobody receives is not a warning.

**The unit of alerting here is an episode, not a reading.** That choice comes
straight out of docs/nws_baseline_comparison.md 5b: an operator experiences a
gauge going HIGH, staying a while, and coming back down as ONE alert, and a
system that re-pages every poll for the same flood is how alerting gets turned
off. So state is tracked per station and only transitions are dispatched:

  NEW         a station that was quiet reaches the alert threshold
  ESCALATION  an open episode gets worse (HIGH -> CRITICAL)
  REMINDER    an open episode is still open after --renotify-hours
  ALL_CLEAR   it has been below threshold for --clear-polls consecutive polls

Everything else is silence, which is the point.

Gating defaults are set from this project's own measurements rather than taste:

  --alert-on        probability. An hour pages when the forecast gives at
  --min-probability least a 20% chance of reaching the moderate flood stage
                    (CRITICAL: the major stage). §5p: more floods warned,
                    earlier, than paging on reported severity, at the same
                    false alarm rate. --alert-on severity restores that.

  --official-only   ON. 5c found estimated-threshold gauges produce the
                    overwhelming majority of unsupported alerts -- one gauge
                    with estimated stages generated 75% of every alert the
                    model raised on a river that never left its banks.
  --min-severity    HIGH. Below that is not a callout.
  --min-confidence  25%, severity mode only (--alert-on severity). Interacts
                    with the horizon-reliability caps added 2026-09-21: a T+6h
                    call at a creek that floods in two hours is served at ~30%
                    confidence and will not page. Probability mode has no
                    confidence floor: the probability is the confidence.
  --confirm-minutes 60, at horizons >= 4 h. v7's class-weighted classifier
                    flickers into HIGH six hours out; a new long-horizon HIGH
                    must hold for an hour before it pages. Never delays
                    CRITICAL or a call under 4 h away.

Expected volume, measured not guessed (§5p, scripts/47 --combined: this
dispatcher's stream with these defaults, v8): about 0.68 alert episodes per
official gauge per year, 0.32 of them false; 92% of floods paged at least
an hour ahead, median lead 4 h. NWS's moderate+ river warnings run
0.32/gauge-yr at the same gauges (26.7% false, median lead 11.8 h). If this dispatcher is producing
dramatically more than that, something is wrong -- check --stats.

Sinks are opt-in except the audit log. Nothing leaves this machine unless a
webhook or SMTP target is explicitly configured, so a first run cannot
accidentally page anyone.

Usage:
  python3 scripts/33_alert_dispatcher.py --dry-run          # see what would fire
  python3 scripts/33_alert_dispatcher.py                    # file audit log only
  python3 scripts/33_alert_dispatcher.py --webhook URL
  python3 scripts/33_alert_dispatcher.py --counties 48113   # Dallas only
  python3 scripts/33_alert_dispatcher.py --stats            # episode history

Intended to run on a short interval (cron / launchd, every 15 min).
"""

import argparse
import json
import os
import smtplib
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

API_BASE     = os.environ.get("FLOODWATCH_API", "http://localhost:8001")
STATE_FILE   = Path(os.environ.get("FLOODWATCH_ALERT_STATE", ".alert_state.json"))
AUDIT_LOG    = Path(os.environ.get("FLOODWATCH_ALERT_LOG", "logs/alerts.jsonl"))

SEVERITY_ORDER = ["NONE", "LOW", "MODERATE", "HIGH", "CRITICAL"]
SEV_CODE = {s: i for i, s in enumerate(SEVERITY_ORDER)}

TIMEOUT_S = 30


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ── transport ─────────────────────────────────────────────────────

def get_json(path: str, timeout: int = TIMEOUT_S) -> dict:
    url = f"{API_BASE}{path}"
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode())


# ── state ─────────────────────────────────────────────────────────

def load_state(path: Path) -> dict:
    if not path.exists():
        return {"episodes": {}, "version": 1}
    try:
        s = json.loads(path.read_text())
        s.setdefault("episodes", {})
        return s
    except (json.JSONDecodeError, OSError) as e:
        # Losing state means re-alerting every open episode once. That is
        # noisy but safe; refusing to run because a state file is corrupt
        # would mean not warning at all, which is not.
        print(f"  ! state file unreadable ({e}); starting fresh", file=sys.stderr)
        return {"episodes": {}, "version": 1}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(path)          # atomic, so a kill mid-write can't corrupt it


# ── detection ─────────────────────────────────────────────────────

# Probability alerting (default, 2026-10-07): an hour counts as HIGH when the
# forecast gives at least ALERT_TAU chance of reaching the moderate stage, and
# CRITICAL at that chance of the major stage. None = page on reported
# severity (the pre-2026-10-07 behaviour, --alert-on severity). On unseen
# time at NWS's 336 gauges (scripts/47 --combined, docs §5p), tau = 0.20
# warns 91.8% of floods >= 1 h ahead with a 4 h median lead at 46.9% false
# alarms — more warning at the same false alarm rate as paging on severity
# (79.6% warned >= 1 h ahead, 2 h median, 46.8% false).
ALERT_TAU = None


def _code_for_hour(code, p_mod, p_maj):
    if ALERT_TAU is None or (p_mod is None and p_maj is None):
        return code                       # no probabilities: fall back, never go quiet
    if p_maj is not None and p_maj >= ALERT_TAU:
        return SEV_CODE["CRITICAL"]
    if p_mod is not None and p_mod >= ALERT_TAU:
        return SEV_CODE["HIGH"]
    return min(code, SEV_CODE["MODERATE"])


def hourly_codes(station: dict):
    """
    (horizon, alerting code) pairs, from either shape the API serves.

    /forecast/statewide is a slim snapshot using "hourly"/"h"; /live/{id} and
    /counties/{fips}/forecast return full ForecastResponses using
    "hourly_forecast"/"horizon_hours". Both feed this dispatcher. In
    probability mode the code comes from the hour's flood probability.
    """
    for hr in station.get("hourly", []) or []:
        if hr.get("h") is not None:
            yield hr["h"], _code_for_hour(hr.get("severity_code", 0), hr.get("p_mod"), hr.get("p_maj"))
    for hr in station.get("hourly_forecast", []) or []:
        if hr.get("horizon_hours") is not None:
            fp = hr.get("flood_probability") or {}
            yield hr["horizon_hours"], _code_for_hour(hr.get("severity_code", 0),
                                                      fp.get("moderate"), fp.get("major"))


def triggering_horizon(station: dict, min_code: int, max_horizon: int):
    """
    Earliest horizon at or above the alert threshold, and the peak severity
    across the alerting window. Earliest, because lead time is the product.
    """
    best = None
    peak = SEV_CODE[station.get("current_severity", "NONE")]
    if peak >= min_code:
        best = 0
    for h, code in hourly_codes(station):
        if h > max_horizon:
            continue
        peak = max(peak, code)
        if code >= min_code and (best is None or h < best):
            best = h
    return best, peak


def paging_horizon(station: dict, args) -> int:
    """
    The furthest hour that may page this gauge. In probability mode, with the
    reliable-horizon gate on (the default since 2026-10-14), a page never comes
    from an hour beyond the gauge's own reliable horizon (scripts/32: profiled
    on pre-cutoff data, validated out of sample). Measured on the 304 unseen
    floods (scripts/70, docs §5t): 6 fewer false pages statewide, 3 fewer in
    Dallas County (White Rock Ck is reliable to +4 h), no flood warned later
    than an hour. A gauge with no profile keeps the full window.
    """
    cap = station.get("max_reliable_horizon_h")
    if (getattr(args, "reliable_horizon_gate", False) and args.alert_on == "probability"
            and isinstance(cap, int) and cap >= 1):
        return min(args.max_horizon, cap)
    return args.max_horizon


def upstream_trigger(st: dict, args, h, peak):
    """
    With --upstream-wave, a gauge whose own forecast does not trip is still
    paged (HIGH, as a 1 h call) when the API reports an official gauge above it
    in moderate flooding and rising fast (docs §5q, Kerr County 2025: the model
    read Hunt in record flood and forecast Kerrville three hours downstream to
    rise five feet). Returns (horizon, peak_code, wave-or-None).
    """
    wave = st.get("upstream_wave") if getattr(args, "upstream_wave", False) else None
    if h is None and wave:
        return 1, max(peak, SEV_CODE["HIGH"]), wave
    return h, peak, None


def candidates(sweep: dict, args, min_code: int) -> list:
    """Cheap statewide triage — full detail is fetched only for what trips."""
    out = []
    for sid, st in (sweep.get("stations") or {}).items():
        if args.official_only and st.get("threshold_confidence") != "official":
            continue
        if args.counties and (st.get("county_code") or "") not in args.counties:
            continue
        if st.get("threshold_confidence") == "unrated":
            continue                 # a stage ladder too narrow to mean anything never pages
        h, peak = triggering_horizon(st, min_code, paging_horizon(st, args))
        h, peak, wave = upstream_trigger(st, args, h, peak)
        if h is None:
            continue
        # The county goes into the episode, so a deployment later switched to
        # --counties can still tell its episodes were polled (review 2026-10-18).
        out.append({"station_id": sid, "horizon": h, "peak_code": peak, "summary": st,
                    "upstream_wave": wave, "county": st.get("county_code") or ""})
    return out


# A cycle that runs past the supervisor's limit is killed before it saves its
# state: held calls never mature, imminent ones re-page as NEW each cycle and
# nothing clears (regression review 2026-10-18). Past this deadline the cycle
# stops fetching — counties count as not polled, pages use the snapshot — and
# still saves. Set by --deadline-s (scripts/48 passes its timeout minus margin).
DEADLINE = None
ABSENT_CLOSE_H = 48


def out_of_time() -> bool:
    return DEADLINE is not None and time.monotonic() > DEADLINE


def not_forecast_entries(resp: dict) -> list:
    """
    Gauges the API had live data for but could not forecast (scripts/14
    `not_forecast`). Treated like a dark gauge: a one-time notice when one is
    at/above action stage, since no forecast means no page could come from it.
    """
    out = []
    for e in resp.get("not_forecast") or []:
        if e.get("station_id"):
            print(f"  ! {e['station_id']} not forecast this cycle: {e.get('reason')}", file=sys.stderr)
            out.append({**e, "data_status": "NOT_FORECAST", "not_forecast_reason": e.get("reason")})
    return out


def collect_direct(args, min_code: int, everything: list | None = None) -> list:
    """
    Per-county live forecasts, computed on demand.

    Preferred whenever --counties is given, because it is always fresh.
    /forecast/statewide is a cache whose full refresh over 800 live stations
    takes longer than its own 15-minute interval (IEM rate-limits the
    precipitation prefetch hard), so for a county-scoped deployment it is both
    staler and less complete than just asking for the county. Dallas is 18
    gauges and comes back in about 12 seconds, with confidence, horizon
    reliability and the EM payload already attached -- no second fetch.
    """
    out, polled, failed, empty = [], set(), set(), set()
    for fips in sorted(args.counties):
        if out_of_time():
            print(f"  ! county {fips}: not polled, cycle deadline reached", file=sys.stderr)
            failed.add(fips)
            continue
        try:
            resp = get_json(f"/counties/{fips}/forecast", timeout=args.timeout_s)
            if not (resp.get("stations") or []) and not (resp.get("not_forecast") or []):
                # The API leaves out every gauge with no live data, so a USGS
                # outage comes back as empty counties, not an error. One empty
                # county among answering ones is a dead gauge or two; every
                # county empty is an outage (decided after the loop).
                empty.add(fips)
                continue
        except Exception as e:      # IncompleteRead, BadStatusLine... are not OSError
            # A county we could not poll is NOT a quiet county. Recorded so the
            # caller can refuse to clear its episodes and can exit non-zero.
            print(f"  ! county {fips}: {e}", file=sys.stderr)
            failed.add(fips)
            continue
        polled.add(fips)
        if everything is not None:
            everything.extend(not_forecast_entries(resp))
        for st in resp.get("stations", []) or []:
            sid = st.get("station_id")
            if not sid:
                continue
            if everything is not None:
                everything.append({**st, "county_code": st.get("county_code") or fips})
            if args.official_only and st.get("threshold_confidence") != "official":
                continue
            if st.get("threshold_confidence") == "unrated":
                continue
            # paging_horizon, as the statewide path uses: until 2026-10-18 this
            # passed args.max_horizon, so the reliable-horizon gate (§5t) was
            # silently off in county mode — the recommended pilot setup
            h, peak = triggering_horizon(st, min_code, paging_horizon(st, args))
            h, peak, wave = upstream_trigger(st, args, h, peak)
            if h is None:
                continue
            out.append({"station_id": sid, "horizon": h, "peak_code": peak,
                        "detail": st, "county": fips, "upstream_wave": wave})
    if empty and not polled:
        print(f"  ! no gauges reporting in {sorted(empty)} (USGS outage?)", file=sys.stderr)
        failed |= empty
    else:
        # polled, with nobody reporting: its open episodes are held by the
        # absent-gauge rule, and one retired gauge does not fail every cycle
        polled |= empty
    return out, polled, failed


def enrich(sid: str) -> dict | None:
    """Full forecast for a tripped station: confidence, reliability, EM payload."""
    if out_of_time():
        return None             # past the deadline: page from the snapshot, hold clears
    try:
        return get_json(f"/live/{sid}?include_shap=false")
    except Exception as e:          # any failure is "no detail", never a crash mid-cycle
        print(f"  ! {sid}: could not fetch detail ({e})", file=sys.stderr)
        return None


def _hour_probs(station: dict):
    """(horizon, p_moderate, p_major) from either API shape (see hourly_codes)."""
    for hr in station.get("hourly", []) or []:
        if hr.get("h") is not None:
            yield hr["h"], hr.get("p_mod"), hr.get("p_maj")
    for hr in station.get("hourly_forecast", []) or []:
        if hr.get("horizon_hours") is not None:
            fp = hr.get("flood_probability") or {}
            yield hr["horizon_hours"], fp.get("moderate"), fp.get("major")


def alert_probability(detail: dict, horizon: int, severity: str, max_horizon: int = 6):
    """
    (percent, hour) behind a probability-mode page: the chance of the stage
    the page names, at the first hour that chance reached the threshold.

    Found live 2026-10-09: a CRITICAL page quoted P(major) at the earliest
    hour anything tripped -- the hour P(moderate) crossed -- and read "0%
    chance of major flooding in 3h" for a gauge paged because P(major)
    crossed at 4h. The hour quoted must be the hour that set the severity.
    Falls back to the window's highest chance if none reaches the threshold.
    """
    i = 2 if severity == "CRITICAL" else 1
    hours = sorted(r for r in _hour_probs(detail or {})
                   if max(horizon, 1) <= r[0] <= max_horizon and r[i] is not None)
    if not hours:
        return None, horizon
    tau = ALERT_TAU if ALERT_TAU is not None else 0.0
    hit = next((r for r in hours if r[i] >= tau), None) or max(hours, key=lambda r: r[i])
    return round(100 * hit[i], 1), hit[0]


def alert_confidence(detail: dict, horizon: int):
    """Confidence and horizon-reliability of the triggering hour."""
    if horizon == 0:
        hrs = detail.get("hourly_forecast") or []
        first = hrs[0] if hrs else {}
        return first.get("confidence_pct"), (first.get("horizon_reliability") or {})
    for f in detail.get("hourly_forecast") or []:
        if f.get("horizon_hours") == horizon:
            return f.get("confidence_pct"), (f.get("horizon_reliability") or {})
    return None, {}


# ── sinks ─────────────────────────────────────────────────────────

def sink_audit(event: dict, path: Path) -> None:
    """Always on. An alerting system with no record of what it sent is unauditable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(event) + "\n")


def dark_title(event: dict) -> str:
    return "FORECAST UNAVAILABLE" if event.get("not_forecast_reason") else "GAUGE NOT REPORTING"


def human_text(event: dict) -> str:
    """
    The page as a person reads it — for email bodies and chat webhooks.
    A dashboard link is added when FLOODWATCH_PUBLIC_URL (the hosted base URL)
    is set; nothing points at localhost.
    """
    test = event.get("kind") == "TEST"
    word = {"HIGH": " (moderate flood)", "CRITICAL": " (major flood)"}.get(event.get("severity"), "")
    lines = [f"[TEST] {event['station_name']}" if test else
             f"[{dark_title(event)}] {event['station_name']} ({event['station_id']})"
             if event.get("kind") == "GAUGE_DARK" else
             f"[{event['kind']}] {event['severity']}{word} — {event['station_name']} ({event['station_id']})",
             event["message"]]
    if event.get("flood_probability_pct") is not None:
        lines.append(f"Chance of flooding at the stage named: {event['flood_probability_pct']:.0f}%")
    rel = (event.get("horizon_reliability") or {}).get("summary")
    if rel:
        lines.append(rel)
    nws = event.get("nws_river_forecast")
    if nws and not test:
        when = local_time(nws.get("crest_utc", "")) or nws.get("crest_utc", "")
        shape = nws.get("shape")
        what = (f"steady near {nws['crest_ft']:.1f} ft" if shape == "steady"
                else f"crested {nws['crest_ft']:.1f} ft at {when}, falling" if shape == "falling"
                else f"crest {nws['crest_ft']:.1f} ft at {when}")
        lines.append(f"NWS river forecast: {what}"
                     f"{' (' + nws['crest_category'] + ')' if nws.get('crest_category') else ''}"
                     f" — NWS forecasts take precedence. {nws.get('url', '')}".rstrip())
    base = os.environ.get("FLOODWATCH_PUBLIC_URL", "").rstrip("/")
    if base:
        lines.append(f"Dashboard: {base}/app/" if test else
                     f"Dashboard: {base}/app/   ·   Forecast JSON: {base}/live/{event['station_id']}")
    lines.append(f"Issued {event['issued_utc']} by FlowWatch (gauge-based forecast; NWS warnings take precedence).")
    return "\n".join(lines)


def webhook_body(event: dict, fmt: str) -> bytes:
    """
    json: the full event, for a CAD/EOC or anything that parses it.
    text: {"text": ...} — what Slack, Mattermost, Google Chat (and legacy
    Teams connector) incoming webhooks display.
    teams: an Adaptive Card message, for a Teams Workflows webhook.
    """
    if fmt == "text":
        return json.dumps({"text": human_text(event)}).encode()
    if fmt == "teams":
        # Microsoft Teams Workflows ("Post to a channel when a webhook request
        # is received" — what replaced Office 365 incoming-webhook connectors):
        # its default template posts an Adaptive Card, so the body is a message
        # envelope with one card attachment. A bare {"text": ...} is rejected.
        lines = human_text(event).splitlines()
        body = [{"type": "TextBlock", "text": lines[0], "weight": "Bolder", "size": "Medium", "wrap": True}]
        body += [{"type": "TextBlock", "text": l, "wrap": True, "spacing": "Small"} for l in lines[1:] if l.strip()]
        return json.dumps({"type": "message", "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
            "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                        "type": "AdaptiveCard", "version": "1.4", "body": body}}]}).encode()
    return json.dumps(event).encode()


def sink_webhook(event: dict, url: str, fmt: str = "json") -> bool:
    try:
        body = webhook_body(event, fmt)
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return 200 <= r.status < 300
    except Exception as e:          # IncompleteRead, a bad URL...: a failed page, not a crashed cycle
        print(f"  ! webhook failed: {e}", file=sys.stderr)
        return False


def sink_email(event: dict, to_addr: str) -> bool:
    """
    SMTP settings come from the environment, never from flags, so credentials
    do not end up in shell history or a cron table.
    """
    host = os.environ.get("FLOODWATCH_SMTP_HOST")
    if not host:
        print("  ! --email given but FLOODWATCH_SMTP_HOST is unset", file=sys.stderr)
        return False
    port = int(os.environ.get("FLOODWATCH_SMTP_PORT", "587"))
    user = os.environ.get("FLOODWATCH_SMTP_USER")
    pw   = os.environ.get("FLOODWATCH_SMTP_PASS")
    sender = os.environ.get("FLOODWATCH_SMTP_FROM", user or "flowwatch@localhost")

    m = EmailMessage()
    m["Subject"] = (f"[{dark_title(event)}] {event['station_name']}" if event["kind"] == "GAUGE_DARK"
                    else f"[{event['kind']}] {event['severity']} — {event['station_name']}")
    m["From"], m["To"] = sender, to_addr
    m.set_content(human_text(event) + "\n\n--- machine-readable payload (TX-FloodForecast-1.0) ---\n"
                  + json.dumps(event["payload"], indent=2))
    # Office relays differ: STARTTLS on 587 (default), implicit TLS on 465
    # (FLOODWATCH_SMTP_TLS=ssl), or a plain internal relay on 25 (=none).
    tls = os.environ.get("FLOODWATCH_SMTP_TLS", "starttls").strip().lower()
    try:
        smtp_cls = smtplib.SMTP_SSL if tls == "ssl" else smtplib.SMTP
        with smtp_cls(host, port, timeout=TIMEOUT_S) as s:
            if tls == "starttls":
                s.starttls()
            if user and pw:
                s.login(user, pw)
            s.send_message(m)
        return True
    except Exception as e:
        print(f"  ! email failed: {e}", file=sys.stderr)
        return False


def dispatch(event: dict, args) -> tuple[bool, bool]:
    """
    Returns (delivered, recorded). Delivered means someone was told: any
    configured sink succeeded, or -- with no sink configured -- the audit log
    took it. The caller marks an episode notified only when delivered, so a
    page that reached nobody is retried next cycle rather than waiting hours
    for a reminder.

    Pages go out BEFORE the audit write. Found live 2026-10-07: the disk
    filled during a training run and the state write raised ENOSPC. Had the
    audit write raised first, as it then did, the webhook would never have
    fired and the exception would have dropped every later page that cycle --
    a full disk turning flood pages off.
    """
    if args.stdout or args.dry_run:
        print(f"    -> {event['kind']:10s} {event['station_id']} "
              f"{event['severity']:8s} {event['message']}")
    sent = []
    if not args.dry_run:
        if args.webhook:
            fmt = getattr(args, "webhook_format", "json")
            sent.append(sink_webhook(event, args.webhook) if fmt == "json"
                        else sink_webhook(event, args.webhook, fmt))
        if args.email:
            sent.append(sink_email(event, args.email))
    try:
        sink_audit(event, Path(args.audit_log))
        recorded = True
    except OSError as e:
        print(f"  ! audit log write failed ({e}); event was "
              f"{'sent' if any(sent) else 'NOT sent'}", file=sys.stderr)
        recorded = False
    if args.dry_run:
        return True, recorded
    return (any(sent) if sent else recorded), recorded


def send_test_page(args) -> int:
    """
    One labelled TEST message through every configured sink — the first thing
    anyone setting up a pilot needs: proof the page reaches their phone, inbox
    or CAD before a flood does. Recorded in the audit log as kind TEST; never
    touches alert state.
    """
    sinks = [n for n, on in (("webhook", args.webhook), ("email", args.email)) if on]
    event = {
        "kind": "TEST", "issued_utc": iso(utcnow()), "station_id": "TEST",
        "station_name": "FlowWatch test page", "severity": "NONE", "horizon_hours": 0,
        "confidence_pct": None, "flood_probability_pct": None, "trigger": "test",
        "upstream_wave": None, "horizon_reliability": {}, "low_confidence": False,
        "message": ("TEST — FlowWatch alert delivery check. This is not a flood alert; no action "
                    "needed. FlowWatch sends one of these regularly to prove pages still get through — "
                    "if they stop arriving, tell whoever runs FlowWatch."),
        "payload": {"schema_version": "TX-FloodForecast-1.0", "test": True},
    }
    print(f"test page -> {', '.join(sinks) or 'no sink configured (audit log only)'}")
    delivered, recorded = dispatch(event, args)
    if not sinks:
        print("no --webhook / --email (or FLOODWATCH_WEBHOOK / FLOODWATCH_ALERT_EMAIL) set: "
              "nothing was sent anywhere")
        return 5
    print("delivered" if delivered else "NOT delivered — check the sink settings above")
    return 0 if delivered else 4


# ── the episode state machine ─────────────────────────────────────
#
# Extracted from main() so it can be tested without an API, a network or a
# clock. This is the logic that decides whether an EOC's phone rings, and
# "does it re-page every 15 minutes during a 14-hour flood" is not a question
# to answer by reading code.

def decide(episode: dict | None, sev_code: int, now: datetime,
           renotify_hours: float) -> str:
    """
    What to do about a station that is currently at/above threshold.

    Returns NEW, ESCALATION, REMINDER or SILENT. SILENT is the common case
    and the reason this dispatcher is usable: an open episode that has not
    worsened and is not yet due a reminder produces nothing.
    """
    if episode is None:
        return "NEW"
    # Escalate past the episode's PEAK, not its latest level: a slow river
    # hovering at the major stage flips HIGH <-> CRITICAL, and comparing with
    # the latest level paged a fresh ESCALATION on every flip (lower Trinity,
    # May 2024 dress rehearsal: 8 a gauge).
    peak = max(SEV_CODE.get(episode.get("peak_severity") or "NONE", 0),
               SEV_CODE.get(episode.get("severity") or "NONE", 0))
    if sev_code > peak:
        return "ESCALATION"
    try:
        last = datetime.strptime(
            episode["last_notified_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError, TypeError):
        return "REMINDER"     # unparseable timestamp: remind rather than go quiet
    if now - last >= timedelta(hours=reminder_interval_h(episode, now, renotify_hours)):
        return "REMINDER"
    return "SILENT"


def reminder_interval_h(episode: dict, now: datetime, renotify_hours: float) -> float:
    """
    Every renotify_hours for an episode's first day, then daily. A weeks-long
    lowland flood reminded every 6 h is noise: 95 reminders for one gauge in
    the lower Trinity May 2024 dress rehearsal (scripts/83).
    """
    try:
        started = datetime.strptime(
            episode["started_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError, TypeError):
        return renotify_hours
    return renotify_hours if now - started < timedelta(hours=24) else max(renotify_hours, 24.0)


def confirmed(pending: dict | None, sev_code: int, horizon: int, now: datetime,
              confirm_minutes: float, confirm_min_horizon: int) -> bool:
    """
    Whether a NEW call has held long enough to page.

    v7's class-weighted classifier flickers into HIGH at long horizons: at
    T+6h, 31% of its false alarms at official gauges were raised on a river
    that never left its banks (v5: 4.5%) — short episodes a real flood does
    not produce. A flicker does not persist, so a long-horizon call must hold
    for `confirm_minutes` before it pages.

    Measured in time, not polls: the dispatcher polls every 15 min but a
    statewide sweep takes ~20, so two consecutive polls can read the same
    sweep and "two polls" would confirm nothing.

    Never delayed: CRITICAL (consistent with the confidence floor, which
    never suppresses it), and any call at a horizon shorter than
    `confirm_min_horizon` — a T+1h call is imminent, and waiting an hour
    spends its entire lead.
    """
    if confirm_minutes <= 0 or sev_code >= SEV_CODE["CRITICAL"] or horizon < confirm_min_horizon:
        return True
    if not pending:
        return False
    try:
        first = datetime.strptime(pending["first_seen_utc"],
                                  "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError, TypeError):
        return True           # unreadable: page rather than go quiet
    return now - first >= timedelta(minutes=confirm_minutes)


def held_long_enough(pending: dict | None, c: dict, horizon: int, now: datetime, args) -> bool:
    """
    confirmed() for a NEW call, plus the optional short hold: with
    --short-hold-minutes, a forecast call under --confirm-min-horizon must
    also still be there that long after it was first seen. Measured on the
    live code (scripts/80, docs §5y): at a gauge sitting near its stage the
    chance of moderate flooding can cross 20% for a single 15-min poll —
    a page the hourly backtest never sees. Upstream waves, CRITICAL and a
    river already flooding (horizon 0) are never held.
    """
    if not confirmed(pending, c["peak_code"], horizon, now, args.confirm_minutes, args.confirm_min_horizon):
        return False
    short = getattr(args, "short_hold_minutes", 0) or 0
    if short <= 0 or c.get("upstream_wave") or horizon < 1 or horizon >= args.confirm_min_horizon:
        return True
    return confirmed(pending, c["peak_code"], horizon, now, short, 1)


def still_out_of_banks(detail: dict) -> bool:
    """
    True while the gauge's current reading is at or above its minor flood
    stage (current severity MODERATE or worse in this system's classes).
    An all-clear is held until then: it can only delay an all-clear or fold a
    re-page into the open episode, never add a page. Unknown state (no
    detail) does not hold.
    """
    return SEV_CODE.get((detail or {}).get("current_severity") or "NONE", 0) >= SEV_CODE["MODERATE"]


def wave_still_travelling(episode: dict, now: datetime, hold_hours: float) -> bool:
    """
    An episode opened or kept open by an upstream flood wave is not cleared
    until hold_hours after the wave was last seen. The wave rule stops firing
    when the upstream gauge stops RISING — at its crest — while the water is
    still on its way: replaying Kerr County 2025 through the dispatcher
    (scripts/83), Comfort got an ALL_CLEAR at 14:30 and flooded at 14:45.
    Holding can only delay an all-clear, never add a page.
    """
    seen = episode.get("wave_seen_utc")
    if not seen or hold_hours <= 0:
        return False
    try:
        t = datetime.strptime(seen, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return now - t < timedelta(hours=hold_hours)


def was_checked(episode: dict, polled_counties: set | None) -> bool:
    """
    Whether this episode's gauge was actually looked at this cycle.

    A county that timed out is not a quiet county. Without this, one slow poll
    starts counting an active flood toward ALL_CLEAR and two in a row declare
    it over -- a flood called off by a network timeout. Harris County (55
    gauges) really did time out at the original 30s limit, so this is a
    observed failure, not a hypothetical one.

    None means statewide mode, where every station was in the sweep.
    """
    if polled_counties is None:
        return True
    return episode.get("county") in polled_counties


def decide_clear(episode: dict, clear_polls: int) -> bool:
    """
    Whether a station that has dropped below threshold should be closed out.

    Hysteresis: a single quiet poll is not a clear. A river hovering at the
    threshold would otherwise produce an ALL_CLEAR / NEW pair every poll,
    which is worse than never clearing at all.
    """
    return episode.get("quiet_polls", 0) >= clear_polls


# ── event construction ────────────────────────────────────────────

def local_time(utc_iso: str) -> str:
    """
    '2026-10-14T23:15:00Z' -> '6:15 PM CDT'. Texas EOCs run on
    Central time; a page in UTC makes the reader do arithmetic at the worst
    moment. Daylight saving comes from the tz database, not a fixed offset.
    """
    try:
        from zoneinfo import ZoneInfo
        t = datetime.strptime(utc_iso[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
        loc = t.astimezone(ZoneInfo(os.environ.get("FLOODWATCH_TZ", "America/Chicago")))
        return f"{loc.strftime('%I:%M %p').lstrip('0')} {loc.tzname()}"
    except Exception:                         # no tz database: UTC alone, never a crash
        return None


def build_event(kind, sid, detail, horizon, severity, conf, reliability, extra="",
                low_confidence=False, probability=None, upstream=None):
    name = (detail or {}).get("station_name") or sid
    lead = "now" if horizon == 0 else f"{horizon} h after the latest reading"
    cat = "major" if severity == "CRITICAL" else "moderate"          # NWS's words for HIGH / CRITICAL
    now_ft = (detail or {}).get("current_height_ft")
    stage_ft = (detail or {}).get("major_stage_ft" if cat == "major" else "moderate_stage_ft")
    # T+h counts from the newest reading, which reaches USGS about an hour
    # after it is taken (scripts/73) — so say WHEN, not just "in 3h", or the
    # reader adds the delay twice. The forecast's own valid time carries it.
    vt = next((hr.get("valid_time") for hr in (detail or {}).get("hourly_forecast", []) or []
               if hr.get("horizon_hours") == horizon), None)
    if horizon > 0 and vt:
        loc = local_time(vt)
        lead = (f"by {loc} ({vt[11:16]} UTC, {horizon} h after the latest reading)" if loc
                else f"by {vt[11:16]} UTC ({horizon} h after the latest reading)")
    conf_txt = (("over 99%" if conf >= 99.5 else f"{conf:.0f}%") + " confidence") if conf is not None else "confidence unknown"
    if probability is not None and horizon > 0:
        stage = "major" if severity == "CRITICAL" else "moderate"
        conf_txt = f"{probability:.0f}% chance of reaching {stage} flood stage"
    caveat = ""
    if (reliability or {}).get("status") == "LIMITED":
        caveat = (" NOTE: this gauge's floods historically arrive faster than "
                  f"{horizon}h, so treat this as a watch signal.")
    # Gauge data quality. Paging on probability bypasses the confidence floor
    # that used to hold back calls from stale gauges (their confidence was
    # capped), and suppressing them would be wrong — a gauge going dark while
    # rising is the Harvey failure. So the page carries it instead.
    # The reading against NWS's own forecast for the same time (scripts/14
    # reading_check). Rio Grande at Rio Grande Village, 18-19 Oct 2026: a
    # failed sensor read 12.6 ft where NWS had 3 ft, and FlowWatch paged.
    # Said in the page, never used to hold it: a flood NWS has not caught up
    # with disagrees too.
    rc = (detail or {}).get("reading_check") or {}
    if rc.get("status") == "DISAGREES_WITH_NWS":
        caveat += " " + rc.get("summary", "CHECK THE GAUGE: its reading disagrees with NWS's forecast.")
    dq = (detail or {}).get("data_quality") or {}
    if dq.get("gauge_dark_while_rising"):
        caveat += (" WARNING: this gauge stopped reporting while the river was "
                   "rising — the forecast is built on its last readings.")
    elif dq.get("status") in ("STALE", "OUTAGE"):
        age = dq.get("reading_age_minutes")
        caveat += (f" NOTE: gauge data is {dq['status']}"
                   + (f" (last reading {age:.0f} min ago)" if isinstance(age, (int, float)) else "")
                   + " — the forecast may not reflect current conditions.")
    if low_confidence:
        caveat += (" NOTE: the model's height interval here is wide — the call "
                   "is uncertain in magnitude, not in direction.")
    if probability is not None and horizon > 0:
        # A probability page leads with the probability: "HIGH flooding
        # forecast ... (8% chance ...)" read as a near-certain flood with a
        # contradictory footnote. The chance IS the message.
        stage = "major" if severity == "CRITICAL" else "moderate"
        msgs = {
            "NEW":        f"{probability:.0f}% chance of {stage} flooding {lead} at {name}.{caveat}",
            "ESCALATION": f"Now {probability:.0f}% chance of {stage} flooding {lead} at {name}.{caveat}",
        }
    elif horizon == 0 and isinstance(now_ft, (int, float)) and stage_ft is not None and now_ft >= stage_ft:
        # Already flooding at the level named: say what the gauge reads against
        # the official stage, not "HIGH flooding forecast now (96% confidence)".
        msgs = {
            "NEW":        f"{name} is in {cat} flooding now: {now_ft:.1f} ft "
                          f"({cat} stage {stage_ft:.1f} ft).{caveat}",
            "ESCALATION": f"{name} is now in {cat} flooding: {now_ft:.1f} ft "
                          f"({cat} stage {stage_ft:.1f} ft).{caveat}",
        }
    elif horizon == 0 and isinstance(now_ft, (int, float)) and stage_ft is not None:
        # The river is flooding, but the level named comes from the forecast
        # (Hunt 2025: in moderate flooding at 18.4 ft, forecast to pass its
        # 22 ft major stage) — never say it is there already.
        now_cat = {"CRITICAL": "major", "HIGH": "moderate", "MODERATE": "minor"}.get(
            (detail or {}).get("current_severity") or "", "")
        where = f"in {now_cat} flooding at {now_ft:.1f} ft" if now_cat else f"at {now_ft:.1f} ft"
        chance = f": {probability:.0f}% chance" if probability is not None else ""
        msgs = {
            "NEW":        f"{name} is {where} and forecast to reach {cat} flooding "
                          f"({cat} stage {stage_ft:.1f} ft){chance}.{caveat}",
            "ESCALATION": f"{name} is {where} and now forecast to reach {cat} flooding "
                          f"({cat} stage {stage_ft:.1f} ft){chance}.{caveat}",
        }
    else:
        msgs = {
            "NEW":        f"{severity} flooding forecast {lead} at {name} ({conf_txt}).{caveat}",
            "ESCALATION": f"Escalated to {severity} {lead} at {name} ({conf_txt}).{caveat}",
        }
    if upstream:
        # Routed, not forecast: say what was seen upstream, not a probability
        # the model never gave. Travel time is not quoted — the network's
        # estimate said 7 h for a crest that took 3 (Hunt to Kerrville).
        up = (f"{upstream.get('upstream_name') or upstream.get('upstream_id')} is in moderate "
              f"flooding ({upstream['height_ft']:.1f} ft, moderate stage "
              f"{upstream['moderate_stage_ft']:.1f}) and rose {upstream['rise_3h_ft']:.1f} ft in 3 h")
        msgs = {
            "NEW":        f"FLOOD WAVE UPSTREAM of {name}: {up}. This gauge's own forecast "
                          f"has not caught it; expect rising water within hours.{caveat}",
            "ESCALATION": f"FLOOD WAVE UPSTREAM of {name}: {up}.{caveat}",
        }
    # a dark gauge does not "read" anything now: its last reading, and when
    # (Kerr rehearsal: Hunt "reads 37.5 ft" in reminders 18 h after it died)
    _dq = (detail or {}).get("data_quality") or {}
    _age = _dq.get("reading_age_minutes")
    verb = ("The gauge's last reading, "
            + (f"{_age / 60:.0f} h ago, was" if isinstance(_age, (int, float)) else "before it went dark, was")
            if _dq.get("status") in ("STALE", "OUTAGE") else "The gauge reads")
    reading = (f" {verb} {now_ft:.1f} ft"
               + (f" ({cat} stage {stage_ft:.1f} ft)." if stage_ft is not None else ".")
               if isinstance(now_ft, (int, float)) else "")
    minor_ft = (detail or {}).get("minor_stage_ft")
    back = (f" It reads {now_ft:.1f} ft, below its minor flood stage ({minor_ft:.1f} ft)."
            if isinstance(now_ft, (int, float)) and isinstance(minor_ft, (int, float)) else "")
    level = {"LOW": "at or above its action stage", "MODERATE": "in minor flooding",
             "HIGH": "in moderate flooding", "CRITICAL": "in major flooding"}.get(severity, "high")
    dq_age = ((detail or {}).get("data_quality") or {}).get("reading_age_minutes")
    rising = (" and rising" if ((detail or {}).get("data_quality") or {}).get("gauge_dark_while_rising")
              or (detail or {}).get("gauge_dark_while_rising") else "")
    nf = (detail or {}).get("not_forecast_reason")
    msgs["GAUGE_DARK"] = (
        f"GAUGE NOT REPORTING: {name} has dropped out of the live feed while a flood alert is open "
        "there. FlowWatch cannot see this river until it reports again — check NWS and local observers."
        if (detail or {}).get("absent_from_feed") else
        f"FORECAST UNAVAILABLE: {name} is {level}"
        + (f" at {now_ft:.1f} ft" if isinstance(now_ft, (int, float)) else "")
        + f", but FlowWatch could not forecast it ({nf}), so no flood page can come from this gauge"
          " until it can — check NWS and local observers." if nf else
        f"GAUGE NOT REPORTING: {name} went quiet {level}{rising}"
        + (f", last reading {now_ft:.1f} ft" if isinstance(now_ft, (int, float)) else "")
        + (f" {dq_age:.0f} min ago" if isinstance(dq_age, (int, float)) else "")
        + ". FlowWatch cannot see this river until it reports again — check NWS and local observers."
        + (" " + ((detail or {}).get("reading_check") or {}).get("summary", "")
           if ((detail or {}).get("reading_check") or {}).get("status") == "DISAGREES_WITH_NWS" else ""))
    msgs.update({
        "REMINDER":   f"Still a {cat}-flood alert at {name} — episode ongoing.{reading}{caveat}",
        "ALL_CLEAR":  f"All clear at {name}: the forecast has dropped below the alert threshold.{back}{extra}",
    })
    return {
        "kind": kind,
        "issued_utc": iso(utcnow()),
        "station_id": sid,
        "station_name": name,
        "severity": severity,
        "horizon_hours": horizon,
        "confidence_pct": conf,
        "flood_probability_pct": probability,
        "trigger": "upstream_wave" if upstream else "forecast",
        "upstream_wave": upstream,
        "horizon_reliability": reliability or {},
        "message": msgs[kind],
        "low_confidence": bool(low_confidence),
        # NWS's own river forecast for this gauge, when it is an NWS forecast
        # point with a current forecast (API nws_river_forecast, scripts/81)
        "nws_river_forecast": (detail or {}).get("nws_river_forecast"),
        "payload": (detail or {}).get("emergency_services_payload", {}),
    }


# ── main ──────────────────────────────────────────────────────────

def show_stats(state: dict, audit: Path) -> None:
    eps = state.get("episodes", {})
    print(f"open episodes: {len(eps)}")
    for sid, e in sorted(eps.items()):
        print(f"  {sid}  {e['severity']:8s} since {e['started_utc']}  "
              f"peak {e.get('peak_severity')}  notified {e.get('notify_count', 0)}x")
    if audit.exists():
        lines = audit.read_text().strip().splitlines()
        kinds = {}
        for ln in lines:
            try:
                kinds[json.loads(ln)["kind"]] = kinds.get(json.loads(ln)["kind"], 0) + 1
            except (json.JSONDecodeError, KeyError):
                continue
        print(f"\naudit log: {len(lines)} events  {kinds}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--min-severity", default="HIGH", choices=SEVERITY_ORDER[1:])
    ap.add_argument("--max-horizon", type=int, default=6)
    ap.add_argument("--alert-on", choices=["probability", "severity"], default="probability",
                    help="page on the forecast's flood probability (default) or on its "
                         "reported severity (the pre-2026-10-07 behaviour)")
    ap.add_argument("--min-probability", type=float, default=0.20,
                    help="probability mode: page when P(moderate stage) reaches this; "
                         "CRITICAL when P(major stage) does (docs §5p)")
    ap.add_argument("--min-confidence", type=float, default=25.0,
                    help="severity mode only: hold a non-CRITICAL page below this confidence")
    ap.add_argument("--official-only", dest="official_only", action="store_true", default=True)
    ap.add_argument("--include-estimated", dest="official_only", action="store_false",
                    help="also alert on estimated-threshold gauges (see docs 5c — "
                         "they produce most unsupported alerts)")
    ap.add_argument("--counties", default="", help="comma-separated FIPS, e.g. 48113")
    ap.add_argument("--renotify-hours", type=float, default=6.0)
    # On by default since 2026-10-10 (docs §5q). It is the only measured fix
    # for the one unseen catastrophic flood (Kerr County 2025: Kerrville 2 h
    # and Comfort 3 h ahead instead of 0), for +11 false pages statewide over
    # 2.6 years and no change at all in Dallas County.
    ap.add_argument("--upstream-wave", dest="upstream_wave", action="store_true", default=True,
                    help="also page a gauge when an official gauge upstream of it is in "
                         "moderate flooding and rising fast (>= 10 ft in 3 h on its latest "
                         "readings; docs §5w), even if its own "
                         "forecast has not tripped (docs §5q: +2 CRITICAL and +2 "
                         "fast-rising floods warned an hour ahead for 11 extra false "
                         "pages statewide over 2.6 years). On by default")
    ap.add_argument("--no-upstream-wave", dest="upstream_wave", action="store_false",
                    help="page on the forecast alone (the pre-2026-10-10 behaviour)")
    ap.add_argument("--reliable-horizon-gate", dest="reliable_horizon_gate", action="store_true",
                    default=True,
                    help="probability mode: never page from an hour beyond the gauge's "
                         "reliable horizon (docs §5t: -6 false pages statewide, -3 in "
                         "Dallas, no flood lost). On by default")
    ap.add_argument("--no-reliable-horizon-gate", dest="reliable_horizon_gate", action="store_false",
                    help="let every hour up to --max-horizon page (pre-2026-10-14)")
    ap.add_argument("--confirm-minutes", type=float, default=60.0,
                    help="a NEW long-horizon HIGH must hold this long before it "
                         "pages (0 = page on first sight). Never delays CRITICAL "
                         "or a call under --confirm-min-horizon. Part of the "
                         "default stream measured by scripts/47 --combined "
                         "(docs §5p)")
    ap.add_argument("--confirm-min-horizon", type=int, default=4,
                    help="calls at horizons below this are never delayed")
    # On since 2026-10-16 (docs §5y, scripts/80): live, polling every 15 min
    # on raw readings, a gauge near its stage can cross a 20% chance for one
    # poll and page; the hourly backtest never sees it. Holding forecast calls
    # under 4 h to the next poll cut the live false alarm rate from an
    # estimated 57-69% to 46-53% for 2 points of floods paged before onset.
    # 10 min = "still there at the next 15-min poll", robust to poll jitter.
    ap.add_argument("--short-hold-minutes", type=float, default=10.0,
                    help="hold forecast calls under --confirm-min-horizon this long "
                         "before they page — by default, to the next 15-min poll "
                         "(0 = page on first sight, the pre-2026-10-16 behaviour). "
                         "Never holds an upstream wave, a CRITICAL or a river "
                         "already flooding (docs §5y)")
    ap.add_argument("--wave-clear-hold-hours", type=float, default=6.0,
                    help="after an upstream wave was last seen, hold the gauge's all-clear "
                         "this long — the water is still travelling (docs §5z+, scripts/83)")
    # 8 polls = 2 h of quiet (was 2 = 30 min, to 2026-10-18). Measured on
    # unseen time (scripts/80 --clear-polls, §5y): no change to warning or
    # false alarm rate, fewer messages; the lower Trinity rehearsal showed what
    # the fewer messages were — NEW / ALL_CLEAR pairs every hour or two.
    ap.add_argument("--no-dark-gauge-notice", dest="dark_gauge_notice", action="store_false", default=True,
                    help="do not send GAUGE_DARK when an official gauge stops reporting at/above "
                         "action stage with no episode open (docs §5z')")
    ap.add_argument("--deadline-s", type=float, default=0,
                    help="stop fetching after this many seconds and save state (0 = no limit; "
                         "scripts/48 sets it below its own kill timeout)")
    ap.add_argument("--clear-polls", type=int, default=8,
                    help="consecutive quiet polls before ALL_CLEAR (hysteresis)")
    ap.add_argument("--webhook", default=os.environ.get("FLOODWATCH_WEBHOOK", ""))
    ap.add_argument("--webhook-format", choices=["json", "text", "teams"],
                    default=os.environ.get("FLOODWATCH_WEBHOOK_FORMAT", "json"),
                    help="json: the full event (CAD/EOC); text: {\"text\": ...} for Slack, "
                         "Google Chat or Mattermost; teams: an Adaptive Card for a Microsoft Teams "
                         "Workflows webhook")
    ap.add_argument("--email", default=os.environ.get("FLOODWATCH_ALERT_EMAIL", ""))
    ap.add_argument("--stdout", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="decide and print, send nothing")
    ap.add_argument("--state", default=str(STATE_FILE))
    ap.add_argument("--audit-log", default=str(AUDIT_LOG))
    ap.add_argument("--timeout-s", type=int, default=180,
                    help="per-county API timeout. Harris County is 55 gauges "
                         "and takes well over the 30s default urllib would use")
    ap.add_argument("--direct", dest="direct", action="store_true", default=None,
                    help="poll each county live instead of the statewide cache "
                         "(default when --counties is given)")
    ap.add_argument("--statewide", dest="direct", action="store_false",
                    help="force the cached statewide sweep")
    ap.add_argument("--max-sweep-age-s", type=int, default=1800,
                    help="refuse to dispatch if the statewide sweep is older "
                         "than this (default 1800 = 2x the API refresh interval)")
    ap.add_argument("--stats", action="store_true", help="show state and exit")
    ap.add_argument("--test-page", action="store_true",
                    help="send one clearly-labelled TEST page through the configured "
                         "sinks and exit: 0 delivered, 4 a sink failed, 5 no sink configured")
    args = ap.parse_args()
    args.counties = {c.strip() for c in args.counties.split(",") if c.strip()}
    global DEADLINE
    DEADLINE = time.monotonic() + args.deadline_s if args.deadline_s > 0 else None
    global ALERT_TAU
    ALERT_TAU = args.min_probability if args.alert_on == "probability" else None

    # argparse does not check choices against an env default, and systemd
    # keeps a trailing "# note" as part of a value: a bad setting must stop
    # here, not quietly post JSON to Slack or send a password without TLS
    if args.webhook_format not in ("json", "text", "teams"):
        print(f"FATAL: FLOODWATCH_WEBHOOK_FORMAT={args.webhook_format!r}: use json, text or teams "
              f"(no comment on the same line).", file=sys.stderr)
        return 5
    tls = os.environ.get("FLOODWATCH_SMTP_TLS", "starttls").strip().lower()
    if args.email and tls not in ("starttls", "ssl", "none"):
        print(f"FATAL: FLOODWATCH_SMTP_TLS={tls!r}: use starttls, ssl or none "
              f"(no comment on the same line).", file=sys.stderr)
        return 5
    if args.webhook and not args.webhook.lower().startswith(("http://", "https://")):
        print(f"FATAL: --webhook {args.webhook!r} is not an http(s) URL; no page could be "
              f"delivered to it.", file=sys.stderr)
        return 5
    if args.test_page:
        return send_test_page(args)

    state = load_state(Path(args.state))
    if args.stats:
        show_stats(state, Path(args.audit_log))
        return 0

    min_code = SEV_CODE[args.min_severity]
    now = utcnow()

    print("=" * 66)
    print(f"ALERT DISPATCHER  {iso(now)}{'  [DRY RUN]' if args.dry_run else ''}")
    print("=" * 66)

    # County-scoped deployments take the direct path: always fresh, complete in
    # one call per county, and it sidesteps the statewide cache entirely.
    direct = args.direct if args.direct is not None else bool(args.counties)
    if direct and not args.counties:
        print("FATAL: --direct needs --counties.", file=sys.stderr)
        return 5

    polled_counties, failed_counties = None, set()
    seen_stations: list = []                 # every gauge looked at this cycle (dark-gauge notices)
    if direct:
        cands, polled_counties, failed_counties = collect_direct(args, min_code, seen_stations)
        print(f"  {len(polled_counties)}/{len(args.counties)} county(ies) polled "
              f"live, {len(cands)} station(s) at/above {args.min_severity}\n")
    else:
        try:
            sweep = get_json("/forecast/statewide")
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            print(f"FATAL: cannot reach API at {API_BASE}: {e}", file=sys.stderr)
            return 2

        # A dispatcher that happily alerts from a day-old sweep produces
        # *silence* during a live flood -- it sees yesterday's quiet rivers and
        # dispatches nothing -- and silence is indistinguishable from "all
        # clear". The statewide cache survives restarts on disk and a full
        # refresh over 800 live stations takes longer than its own 15-minute
        # interval, so this is a real state, not a theoretical one. Exit
        # non-zero so cron surfaces it rather than letting it fail quietly.
        age = sweep.get("age_seconds")
        if age is not None and age > args.max_sweep_age_s:
            print(f"FATAL: statewide sweep is {age}s old (limit "
                  f"{args.max_sweep_age_s}s). Refusing to dispatch: alerting "
                  f"from a stale sweep would report quiet rivers during a live "
                  f"flood. Use --counties for an always-fresh county poll.",
                  file=sys.stderr)
            return 3
        if sweep.get("stale"):
            print(f"  ! statewide sweep is stale ({age}s old) but within the "
                  f"{args.max_sweep_age_s}s dispatch limit")

        # A county filter matching nothing looks exactly like a quiet night.
        if args.counties:
            present = {(s.get("county_code") or "")
                       for s in (sweep.get("stations") or {}).values()}
            if not (args.counties & present):
                print(f"FATAL: --counties {sorted(args.counties)} matches no "
                      f"station in the sweep. Refusing to run: this would be "
                      f"silent, not safe.", file=sys.stderr)
                return 4

        if not (sweep.get("stations") or {}):
            print("FATAL: the statewide sweep holds no gauges (a USGS outage publishes an "
                  "empty sweep). Refusing to run: this would be silent, not safe.", file=sys.stderr)
            return 3
        cands = candidates(sweep, args, min_code)
        seen_stations = [{"station_id": k, **v} for k, v in (sweep.get("stations") or {}).items()]
        seen_stations += not_forecast_entries(sweep)
        print(f"  {sweep.get('station_count', 0)} stations scanned, "
              f"{len(cands)} at/above {args.min_severity}\n")


    episodes = state["episodes"]
    pending = state.setdefault("pending", {})
    seen = set()
    present_ids = {st.get("station_id") for st in seen_stations}
    fired = undelivered = unrecorded = 0

    for c in cands:
        sid = c["station_id"]
        detail = c.get("detail")
        if detail is None:
            detail = enrich(sid)
            if detail is None:
                # Never drop a gauge that tripped because the follow-up fetch
                # failed: page from the snapshot that tripped it. (This used
                # to `continue` -- a silent miss, the one unacceptable failure.)
                detail = dict(c.get("summary") or {})
                detail.setdefault("station_name", sid)
                print(f"    .. {sid}: paging from the statewide snapshot "
                      f"(fresh forecast unavailable)")
            elif not c.get("upstream_wave"):
                # The fresh forecast is newer than the snapshot (up to ~15 min);
                # re-decide on it, so a page never quotes numbers below the
                # threshold that fired it.
                h2, peak2 = triggering_horizon(detail, min_code, paging_horizon(detail, args))
                if h2 is None:
                    print(f"    .. {sid}: tripped on the snapshot, not on the "
                          f"fresh forecast; not paging")
                    continue
                c = {**c, "horizon": h2, "peak_code": peak2}
        horizon = c["horizon"]
        severity = SEVERITY_ORDER[c["peak_code"]]
        msg_horizon = horizon
        probability = None
        if args.alert_on == "probability" and not c.get("upstream_wave"):
            probability, msg_horizon = alert_probability(detail, horizon, severity,
                                                         paging_horizon(detail, args))
            if horizon == 0:
                msg_horizon = 0
        conf, reliability = alert_confidence(detail, msg_horizon)

        # The confidence floor exists to stop marginal HIGH calls paging an
        # EOC at 3am. It must never silence a CRITICAL: low confidence there
        # means a wide prediction interval, not a quiet river, and this
        # project's whole stance is that over-warning is recoverable and
        # under-warning is not. Cedar Bayou nr Crosby reads CRITICAL at 10%
        # confidence on a healthy gauge — suppressing that would have been
        # exactly the wrong failure.
        if (args.alert_on == "severity" and conf is not None and conf < args.min_confidence
                and severity != "CRITICAL" and not c.get("upstream_wave")):
            print(f"    .. {sid} {severity} held: {conf:.0f}% confidence "
                  f"below floor ({args.min_confidence:.0f}%)")
            continue
        low_confidence = (args.alert_on == "severity" and conf is not None
                          and conf < args.min_confidence)

        seen.add(sid)
        ep = episodes.get(sid)
        if ep is None and not held_long_enough(pending.get(sid), c, horizon, now, args):
            pending.setdefault(sid, {"first_seen_utc": iso(now), "county": c.get("county", "")})
            print(f"    .. {sid} {severity} at T+{horizon}h held for confirmation "
                  f"(since {pending[sid]['first_seen_utc']}, needs "
                  f"{args.confirm_minutes:.0f} min)")
            continue
        if ep is not None:
            pending.pop(sid, None)
        kind = decide(ep, c["peak_code"], now, args.renotify_hours)

        if ep is not None:
            ep["last_seen_utc"] = iso(now)
            ep["quiet_polls"] = 0
            if c.get("upstream_wave"):
                ep["wave_seen_utc"] = iso(now)
        if kind == "SILENT":
            continue
        delivered, recorded = dispatch(
            build_event(kind, sid, detail, msg_horizon, severity, conf,
                        reliability, low_confidence=low_confidence,
                        probability=probability, upstream=c.get("upstream_wave")), args)
        undelivered += not delivered
        unrecorded += not recorded
        if not delivered:
            # Leave the episode as it was: a NEW stays new and an ESCALATION
            # stays pending, so next cycle tries again in 15 minutes.
            print(f"  ! {kind} for {sid} reached nobody; will retry next cycle",
                  file=sys.stderr)
            continue
        fired += 1
        # Only now: popped before delivery, a failed NEW restarted its
        # confirmation hold and paged up to 75 min late (review 2026-10-18).
        pending.pop(sid, None)
        if ep is None:
            episodes[sid] = {
                "county": c.get("county", ""),
                "station_name": (detail or {}).get("station_name") or sid,
                "severity": severity, "peak_severity": severity,
                "started_utc": iso(now), "last_seen_utc": iso(now),
                "last_notified_utc": iso(now), "notify_count": 1,
                "quiet_polls": 0,
                "wave_seen_utc": iso(now) if c.get("upstream_wave") else None,
            }
        else:
            ep["severity"] = severity
            ep["peak_severity"] = SEVERITY_ORDER[
                max(c["peak_code"], SEV_CODE.get(ep.get("peak_severity", "NONE"), 0))]
            ep["last_notified_utc"] = iso(now)
            ep["notify_count"] = ep.get("notify_count", 0) + 1

    # A held call that is no longer at threshold was a flicker: forget it —
    # but only if its gauge was actually looked at this cycle.
    for sid in list(pending):
        if sid not in seen and (was_checked(pending[sid], polled_counties) or sid in present_ids):
            del pending[sid]

    # ── a gauge gone dark while the river is up ───────────────
    # Harvey dress rehearsal (scripts/83): Buffalo Bayou at Houston went dark
    # with no episode open and rose from 27.7 to 41.9 ft unseen; the first
    # page came when it reported again. One notice per outage, only at an
    # official gauge whose last reading was at/above action stage and with no
    # flood episode open (an open one's reminders already carry the warning).
    # Not a flood claim — "we cannot see this river while it is high". Quiet
    # days, 3.9 days of live snapshots: 11 official outages, none at action.
    dark = state.setdefault("dark", {})
    if getattr(args, "dark_gauge_notice", True):
        for st in seen_stations:
            sid = st.get("station_id")
            if not sid or (args.official_only and st.get("threshold_confidence") != "official"):
                continue
            if args.counties and (st.get("county_code") or "") not in args.counties:
                continue
            status = st.get("data_status") or (st.get("data_quality") or {}).get("status")
            if status not in ("STALE", "OUTAGE", "NOT_FORECAST"):
                if status == "OK":
                    dark.pop(sid, None)              # reporting again: forget the outage
                continue                             # DEGRADED <-> STALE flapping is one outage
            # an open episode's reminders carry the warning only while the gauge
            # still trips; dark and no longer tripping, it would hear nothing
            if sid in dark or (sid in episodes and sid in seen):
                continue
            if SEV_CODE.get(st.get("current_severity") or "NONE", 0) < SEV_CODE["LOW"]:
                continue
            detail = (st if status == "NOT_FORECAST" else None) or enrich(sid) or st
            event = build_event("GAUGE_DARK", sid, detail, 0, st.get("current_severity") or "LOW",
                                None, {})
            # severity NONE: a CAD keying on severity must not read this as a
            # flood call; the gauge's last class rides alongside
            event["gauge_severity"], event["severity"] = event["severity"], "NONE"
            if st.get("not_forecast_reason"):
                event["not_forecast_reason"] = st["not_forecast_reason"]
            delivered, recorded = dispatch(event, args)
            undelivered += not delivered
            unrecorded += not recorded
            if delivered:
                dark[sid] = iso(now)
                fired += 1

    # ── clears ────────────────────────────────────────────────
    for sid in list(episodes):
        if sid in seen:
            continue
        ep = episodes[sid]
        # A station we did not actually look at this cycle has not gone quiet.
        # Without this, one slow county poll starts counting an active flood
        # toward ALL_CLEAR, and two in a row declare it over -- a flood called
        # off by a network timeout. Absence of evidence, etc.
        if not (was_checked(ep, polled_counties) or sid in present_ids):
            print(f"    .. {sid} not polled this cycle (county "
                  f"{ep.get('county') or '?'}); holding episode open")
            continue
        if sid not in present_ids:
            # The API leaves out a gauge with no live data. Absent is not
            # quiet: without this a USGS outage cleared open floods after
            # 2 h, exit 0 (review 2026-10-18). Held open — but said once, and
            # closed after ABSENT_CLOSE_H so that if the gauge comes back in
            # flood it pages NEW, not "episode ongoing" (regression review).
            since = ep.setdefault("absent_since_utc", iso(now))
            if not ep.get("absent_notified"):
                ev = build_event("GAUGE_DARK", sid,
                                 {"station_name": ep.get("station_name") or sid, "absent_from_feed": True},
                                 0, ep.get("severity") or "HIGH", None, {})
                ev["gauge_severity"], ev["severity"] = ep.get("severity"), "NONE"
                delivered, recorded = dispatch(ev, args)
                undelivered += not delivered
                unrecorded += not recorded
                if delivered:
                    ep["absent_notified"] = True
                    fired += 1
            try:
                gone_h = (now - datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ")
                          .replace(tzinfo=timezone.utc)).total_seconds() / 3600
            except (TypeError, ValueError):
                gone_h = 0.0
            if gone_h >= ABSENT_CLOSE_H:
                print(f"    .. {sid} missing for {gone_h:.0f} h; episode closed WITHOUT an all-clear")
                del episodes[sid]
            else:
                print(f"    .. {sid} missing from this cycle's forecasts; holding episode open")
            continue
        ep.pop("absent_since_utc", None)
        ep.pop("absent_notified", None)
        ep["quiet_polls"] = ep.get("quiet_polls", 0) + 1
        if not decide_clear(ep, args.clear_polls):
            continue
        if wave_still_travelling(ep, now, getattr(args, "wave_clear_hold_hours", 0)):
            print(f"    .. {sid} quiet, but its upstream wave was seen at {ep['wave_seen_utc']}; "
                  f"holding the all-clear while the water travels")
            continue
        detail = enrich(sid)
        if detail is None:
            print(f"    .. {sid} quiet, but its fresh forecast could not be fetched; "
                  f"no all-clear without one")
            continue
        if triggering_horizon(detail, min_code, paging_horizon(detail, args))[0] is not None:
            print(f"    .. {sid} quiet in the sweep, but its fresh forecast still trips; holding")
            continue
        dq_status = ((detail.get("data_quality") or {}).get("status") or "")
        if dq_status in ("STALE", "OUTAGE"):
            # A gauge that is not reporting cannot certify the river went down
            # — the Harvey failure was a dark gauge with the water rising.
            print(f"    .. {sid} quiet, but its gauge is {dq_status}; no all-clear from a dark gauge")
            continue
        if still_out_of_banks(detail):
            # Dress rehearsal, Dallas May 2024 (scripts/83): White Rock Ck got
            # an ALL_CLEAR at 87.9 ft, 0.1 ft under its moderate stage, then a
            # NEW page 15 minutes later. The forecast had dropped below the
            # paging threshold; the river had not left its banks.
            print(f"    .. {sid} quiet, but the river is still at "
                  f"{detail.get('current_height_ft')} ft ({detail.get('current_severity')}); "
                  f"holding the all-clear until it drops below minor flood stage")
            continue
        started = ep.get("started_utc", "?")
        extra = f" Episode ran from {started}, peak {ep.get('peak_severity')}."
        delivered, recorded = dispatch(
            build_event("ALL_CLEAR", sid, detail, 0,
                        ep.get("peak_severity", "NONE"), None, {}, extra), args)
        undelivered += not delivered
        unrecorded += not recorded
        if not delivered:
            continue           # keep the episode; the clear is retried next cycle
        fired += 1
        del episodes[sid]

    state_saved = True
    if not args.dry_run:
        try:
            save_state(Path(args.state), state)
        except OSError as e:
            # Pages already went out. Unsaved state means next cycle re-sends
            # them once -- noisy, and the safe direction.
            print(f"  ! alert state not saved ({e}); next cycle may repeat "
                  f"this cycle's pages", file=sys.stderr)
            state_saved = False

    print(f"\n  {fired} event(s) dispatched, {len(episodes)} episode(s) open")
    if args.dry_run:
        print("  (dry run — nothing sent, state not written)")
    delivery_trouble = undelivered or unrecorded or not state_saved
    if delivery_trouble:
        print(f"DELIVERY PROBLEM: {undelivered} event(s) reached nobody (retried "
              f"next cycle), {unrecorded} missing from the audit log, state "
              f"{'saved' if state_saved else 'NOT saved'}.", file=sys.stderr)
    if failed_counties:
        # Whatever we could poll has been dispatched, but exit non-zero: a
        # county that silently failed to be checked is the failure mode this
        # whole script exists to avoid.
        print(f"FATAL: {len(failed_counties)} county(ies) could not be polled "
              f"({sorted(failed_counties)}). Those gauges were NOT checked this "
              f"cycle — this is not an all-clear.", file=sys.stderr)
        return 6
    if delivery_trouble:
        return 7
    return 0


if __name__ == "__main__":
    sys.exit(main())
