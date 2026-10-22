# Alerting

`scripts/33_alert_dispatcher.py` is the piece that tells somebody. Until
2026-09-21 this project computed forecasts and notified no one: `scripts/24`
pings dependencies and exits, and the dashboard requires a human to already be
looking at it. A flood warning nobody receives is not a warning.

## The design decision that matters

**The unit of alerting is an episode, not a reading.**

`docs/nws_baseline_comparison.md` §5b measured what an operator actually
experiences: a gauge goes HIGH, stays a while, and comes back down, and that is
*one* alert whether it lasted two hours or fourteen. A dispatcher that pages on
every poll turns a 14-hour flood into 56 pages, and a system that does that
once gets muted — permanently, and usually before the flood that mattered.

So the dispatcher keeps per-station state and sends only transitions:

| Event | When |
|---|---|
| `NEW` | a quiet station reaches the alert threshold |
| `ESCALATION` | an open episode worsens (HIGH → CRITICAL) |
| `REMINDER` | an open episode is still open after `--renotify-hours` (default 6) |
| `ALL_CLEAR` | below threshold for `--clear-polls` consecutive polls (default 8, i.e. 2 h) |
| `GAUGE_DARK` | an official gauge stops reporting (STALE / OUTAGE) while its last reading was at or above action stage and no episode is open there. Once per outage; forgotten silently when the gauge reports again. An operational notice, not a flood call — not counted in any false alarm rate. `--no-dark-gauge-notice` disables |

Everything else is silence. Polled every 15 minutes through a 14-hour HIGH
episode, that is **1 page and 2 reminders, not 56** — pinned by a test.

`--clear-polls` is hysteresis. A river hovering at the threshold would
otherwise emit an `ALL_CLEAR`/`NEW` pair every poll, which is worse than never
clearing.

## Expected volume — measured, not guessed

From `scripts/47 --combined` (§5p, §5q) — the stream this dispatcher sends
with its defaults (page at a 20% chance of moderate flooding at an hour within
the gauge's reliable horizon; CRITICAL at 20% of major; the upstream-wave
watch on; official gauges only; one-hour
confirmation from 4 h out), at NWS's 336 official-stage gauges over unseen
time (`data/combined_stream_live.json`, key `live_prob20rhupf6_floor25`):

- **0.68 alert episodes per gauge per year**, of which **0.32 are false**
  (false alarm rate 47.3%)
- **92% of moderate-or-worse floods paged at least an hour before onset**,
  65% at least three hours; median lead 4 h (88% of major floods, 98% of
  slow-rising and 64% of fast-rising ones at least an hour ahead)
- `--min-probability 0.30`: 37.9% false, 90% an hour ahead, median lead 3 h;
  `0.50`: 22.4% false, 86% an hour ahead, median lead 2 h
- of the 273 false pages, 4% come on a quiet river (almost all upstream-wave
  pages, which fire before the local river moves; 1% from the forecast alone)
  and 86% with the river in minor flooding, a median 0.81 ft short of the
  moderate stage — near-misses, not fabrications
- `--no-reliable-horizon-gate` (§5t: every hour may page): 47.9% false,
  279 false pages, otherwise the same; adding `--no-upstream-wave` too
  (forecast only, the 10-07 defaults): 46.9% false, 91.8% an hour ahead
- for comparison, NWS's moderate+ river warnings at the same gauges: 0.32
  per gauge-year, 26.7% false, 67% of floods warned before onset, median
  lead 11.8 h

**Those lead times assume instant data.** Live, the newest USGS reading is
a median 42 min old when the dispatcher decides (§5u, `scripts/73`).
Replaying every unseen flood's archived readings through the live code with
that delay and the one-poll hold below (§5x–§5y, `scripts/78`/`80`): 87% of
floods paged before onset, 79% at least an hour ahead, median 3 h, an
46.9% of pages false (measured, §5z; re-validated 21 Oct). Pages
therefore name the time a forecast hour refers to ("by 6:15 PM CDT (23:15 UTC, 3 h after the latest reading)"), counted
from the reading, not from when the page is sent.

If the dispatcher is producing dramatically more than this, something is
wrong. `--stats` shows open episodes and the audit-log histogram.

## Gating defaults come from the measurements

| Default | Why |
|---|---|
| `--official-only` **on** | §5c: estimated-threshold gauges produce the overwhelming majority of unsupported alerts. One gauge with estimated stages (Alligator Ck, Conroe) generated 75% of every alert the model raised on a river that never left its banks. `--include-estimated` opts back in. |
| `--min-severity HIGH` | below that is not a callout |
| `--alert-on probability`, `--min-probability 0.20` | §5p: page when the forecast gives a 20% chance of reaching the moderate flood stage (CRITICAL: the major stage). More floods warned, earlier, than paging on reported severity at the same false alarm rate; the probability is calibrated, and the page quotes it: *"34% chance of moderate flooding in 3h at …"*. Raise it to trade warning for fewer false alarms (0.30 → 37% false at a 3 h median lead, 0.50 → 20% at 2 h). |
| `--confirm-minutes 60` | a NEW call 4 h or more out must hold for an hour before it pages; long-horizon calls flicker. Never delays CRITICAL or a call under 4 h away |
| `--short-hold-minutes 10` (since 2026-10-16) | a NEW forecast call under 4 h must still be there at the next 15-minute poll. Replaying real readings through the live code (§5y), single-poll blips at gauges near a stage were paging: estimated live false alarm rate 57–69% without the hold, 46–53% with it, for 2 points of floods paged before onset and ~5 min of median lead. Never delays an upstream wave, a CRITICAL or a river already flooding. `0` restores page-on-first-sight |
| `--wave-clear-hold-hours 6` (since 2026-10-18) | an episode an upstream wave opened or kept open is not cleared until 6 h after the wave was last seen. The wave rule stops firing when the upstream gauge stops *rising* — at its crest — while the water is still travelling: in the Kerr County dress rehearsal (`scripts/83`) Comfort got an ALL_CLEAR at 14:30 and flooded at 14:45. Can only delay an all-clear, never add a page. Also since then, an upstream gauge whose latest reading is over 3 h old cannot raise a wave (Hunt went dark at its crest and kept "paging" Kerrville for 30 h) |
| no all-clear from a dark gauge (since 2026-10-18) | an episode whose gauge is STALE or OUTAGE is held open: a gauge that is not reporting cannot certify the river went down. Since the same day a gauge that goes dark at or above action stage with no episode open sends one `GAUGE_DARK` notice instead of nothing (Harvey rehearsal, §5z′) |
| all-clear only below minor stage (since 2026-10-18) | an episode is not cleared while the gauge still reads at or above its minor flood stage, even if the forecast has dropped below the paging threshold. Dress rehearsal, Dallas May 2024: White Rock Ck got an ALL_CLEAR at 87.9 ft (moderate stage 88) and a NEW page 15 minutes later. Can only delay an all-clear or fold a re-page into the open episode. Also fixed that day: with `--counties` the reliable-horizon gate (§5t) was silently not applied — the recommended Dallas configuration paged as if it were off |
| quieter long floods (since 2026-10-18) | escalation only past the episode's peak so far (a river flipping HIGH ↔ CRITICAL escalated on every flip); reminders every `--renotify-hours` (6) for the first day, then daily; `--clear-polls 8` (2 h of quiet, was 30 min). Lower Trinity, May 2024 dress rehearsal: **232 pages in 24 days on three gauges → 68**, with Kerr County's and Dallas's first pages, escalations and leads unchanged. The 2 h clear was measured on unseen time (§5y): no change to warning or false alarm rate |
| independent review (2026-10-18) | a code review of the dispatcher, with probes, found and these fixes close: **(1)** an open flood could be all-cleared during a USGS outage — the API leaves gauges with no live data out of its response, so a gauge that vanished counted as quiet, and after 2 h got an ALL_CLEAR built from no data, exit 0. Now an all-clear needs the gauge in this cycle's forecasts *and* a fresh `/live` forecast that no longer trips; an empty county response is a failed poll (exit 6) and an empty statewide sweep is refused (exit 3). **(2)** a NEW page that failed to deliver restarted its confirmation hold (up to 75 min late); it is now retried at the next poll. **(3)** episodes opened in statewide mode never cleared after switching to `--counties` (they carried no county). **(4)** `GAUGE_DARK` repeated when a gauge flapped between DEGRADED and STALE; an outage now ends only when the gauge reads OK, and the notice carries `severity: NONE` (`gauge_severity` holds the last class) so a CAD keying on severity cannot read it as a flood call. **(5)** network oddities (`IncompleteRead`, a webhook URL without `http://`) crashed a cycle mid-way; they are now a failed fetch or a failed delivery, and a malformed webhook URL is refused at start (exit 5). Also: unrated gauges never page even with `--include-estimated`, and a snapshot-fallback page says "3 h after the latest reading" rather than "in 3h". By design, not changed: a second rise at the *same* class inside an episode that was never cleared sends nothing until the next reminder — the emergency manager still holds that alert, a higher class escalates at once, and re-paging it would bring back the flapping the rehearsals removed |
| second review, the API side (2026-10-18) | a gauge with live data that the API could not forecast (a validation error, a code fault) was dropped from `/counties/{fips}/forecast` with no log, so a flood there could page nobody. The API now lists it under `not_forecast` (county and statewide responses, with the reason and its current reading), logs it, and the dispatcher sends the same one-time `GAUGE_DARK` notice — worded *"FORECAST UNAVAILABLE: … could not forecast it (…), so no flood page can come from this gauge"* — when it is an official gauge at or above action stage. Also: readings stamped more than 15 min in the future (a logger clock) are dropped, not taken as the current reading; a site the legacy USGS feed leaves out of an otherwise good answer is asked of the new API; `/health` carries `statewide` (age, stale, last error) and reads `degraded` when the sweep is stale, which fails the heartbeat; the supervisor restarts an API that stops answering and times out a hung dispatcher run; and within the span a new USGS answer covers, it replaces the cached readings, so a provisional spike USGS deleted no longer lives on in the 12–48 h maxima |
| regression review of the day's fixes (2026-10-18) | **an episode whose gauge leaves the feed** sends one `GAUGE_DARK` ("has dropped out of the live feed while a flood alert is open there") and is closed — without an all-clear — after 48 h, so if the gauge returns in flood it pages `NEW`, not "episode ongoing"; **a dark gauge with an open episode** that no longer trips gets the notice too (its reminders only come while it trips); **one empty county among answering ones** is a dead gauge, not an outage (all counties empty still exits 6); **`--deadline-s`** (scripts/48 sets it 90 s inside its kill timeout): past it the cycle stops fetching and still saves its state, instead of being killed every cycle with nothing saved. Deploy: files arriving 0700 from the Mac's drive are made readable to the service (root-owned 0700 was a model it could not load) |
| `--min-confidence 25` | severity mode only (`--alert-on severity`, the pre-2026-10-07 behaviour): interacts with the horizon-reliability caps (§5d) |
| `--upstream-wave` **on** (since 2026-10-10; `--no-upstream-wave` to disable) | §5q (Kerr County 2025): also page a gauge when an official gauge upstream of it is in moderate flooding and rising fast, even if its own forecast has not tripped. Since 2026-10-16 "rising fast" is read from the upstream gauge's latest level — ≥ 10 ft in 3 h, the lower of its two newest readings so one spike cannot page — and from 3-hour means (≥ 6 ft) only when no raw reading is at hand (§5w: identical statewide and Dallas counts, Kerrville and Comfort 15 min earlier live). Measured on unseen time: +2 CRITICAL and +2 fast-rising floods warned an hour ahead for 11 extra false pages statewide over 2.6 years; reaches Kerrville 2 h and Comfort 3 h before onset where the forecast gave none. On since 2026-10-10: it is the only measured remedy for the one unseen catastrophic flood, and it changes nothing in Dallas County (7 of 9 floods paged ≥ 1 h ahead, 17 false pages, either way). Kerr County motivated the rule and sits in the same test period, so that result is not independent confirmation. The page says what was seen upstream, not a probability: *"FLOOD WAVE UPSTREAM of … : Guadalupe Rv at Hunt is in moderate flooding (25.9 ft …) and rose 17.9 ft in 3 h"*. Every forecast carries `upstream_wave` either way. |
| `--reliable-horizon-gate` **on** (since 2026-10-14; `--no-reliable-horizon-gate` to disable) | §5t: in probability mode, never page from an hour beyond the gauge's own reliable horizon (`max_reliable_horizon_h`, scripts/32). On the 304 unseen floods: 6 fewer false pages statewide, 3 fewer in Dallas County, no flood warned less than an hour ahead |
| `--max-horizon 6` | alert on the earliest qualifying horizon, because lead time is the product |

### Two asymmetries, deliberately

1. **A CRITICAL is never held back.** In the default probability mode there
   is no confidence floor at all — the probability *is* the confidence, and a
   20% chance of reaching the major stage pages as CRITICAL. The one-hour
   confirmation hold never applies to CRITICAL. In severity mode
   (`--alert-on severity`), a CRITICAL is exempt from the 25% confidence
   floor: low confidence there means a wide prediction interval — uncertainty
   about *magnitude*, not *direction* — so it pages, marked `low_confidence`.
   Over-warning is recoverable.
2. **A stale sweep stops dispatch loudly.** The statewide cache survives
   restarts on disk and a full refresh takes minutes across 800 live stations,
   so a freshly started API genuinely serves an old snapshot for a while.
   Alerting from it would report *yesterday's quiet rivers during a live
   flood*, and silence is indistinguishable from all-clear. The dispatcher
   exits **3** rather than dispatching (`--max-sweep-age-s`, default 1800).

Similarly, a `--counties` filter matching no station exits **4**. An operator
who configured Dallas-only alerting and receives nothing needs to know it is a
misconfiguration, not a calm night.

3. **A county that could not be polled is not a quiet county.** Found live:
   Harris County is 55 gauges and timed out against the original 30-second
   limit, whereupon the dispatcher cheerfully reported "0 stations at/above
   HIGH" and exited 0. Two of those in a row would have declared an active
   CRITICAL episode over *because the network was slow*. Now a failed poll
   holds its episodes open and exits **6**, and `--timeout-s` defaults to 180.
4. **A page that reached nobody is not a page.** Found live 2026-10-07: a
   training run filled the disk and the dispatcher died writing its state
   file. The audit log used to be written *before* the webhook, so a full
   disk would have stopped the page going out at all, and the exception
   dropped every later page that cycle. Now pages go out first; a failed
   audit write or state save is reported and does not stop delivery; and an
   episode is marked notified only if some sink accepted it, so a dead
   webhook means a retry in 15 minutes, not silence until the next reminder.
   Any of these exits **7**.
5. **A page quotes the numbers that fired it.** Found live 2026-10-09. A
   gauge tripped on the statewide snapshot is re-decided on its fresh
   forecast (up to ~15 min newer) before it pages, so a page can no longer
   say "0% chance". A CRITICAL page quotes P(major) at the hour *it* crossed
   the threshold, not the earlier hour P(moderate) did. And if the fresh
   fetch fails, the gauge is paged from the snapshot rather than silently
   skipped, which is what the code used to do.

## Polling mode

| Mode | When | Freshness |
|---|---|---|
| direct (`--counties`) | default whenever counties are given | computed on demand, always fresh |
| statewide (`--statewide`) | no county filter | cached sweep, subject to the staleness guard |

Direct mode is preferred for any real deployment. `/forecast/statewide` is a
cache whose full refresh across 800 live stations was **measured at 1226 s
(~20 min) on 2026-09-21, against its own 15-minute interval** — IEM rate-limits
the precipitation prefetch and USGS returns 503s under the load. So for a
county-scoped deployment it is both staler and less complete than simply asking
for the county. Dallas (18 gauges) returns in ~12 s; Harris (55) needs well over
a minute.

Since then the sweep has got much faster: on 2026-10-08 four consecutive
sweeps took 77–272 s (precipitation prefetch ~50–70 s is the largest phase;
USGS took 114 s in the one slow sweep), so the snapshot is normally under
15 minutes old. The loop still sleeps only the remainder of the interval in
case a slow sweep returns. Direct mode remains the right choice for a county
deployment: it is fresh by construction rather than by luck.

## Sinks

Opt-in except the audit log, so a first run cannot page anyone by accident.

| Sink | Flag | Notes |
|---|---|---|
| audit log | always on | `logs/alerts.jsonl`, one JSON object per line. An alerting system with no record of what it sent is unauditable. |
| stdout | `--stdout` | |
| webhook | `--webhook URL` | POSTs the event JSON |
| email | `--email addr` | SMTP config from env only (`FLOODWATCH_SMTP_HOST/PORT/USER/PASS/FROM`), never flags, so credentials stay out of shell history and cron tables |

Every event carries the full `TX-FloodForecast-1.0`
`emergency_services_payload`, including `data_quality` and
`horizon_reliability` — a CAD/EOC ingests that object and nothing around it.

## Running it

```bash
python3 scripts/33_alert_dispatcher.py --dry-run --stdout   # decide, send nothing
python3 scripts/33_alert_dispatcher.py --counties 48113     # Dallas only
python3 scripts/33_alert_dispatcher.py --stats              # open episodes + history
```

Needs the API reachable at `FLOODWATCH_API` (default `http://localhost:8001`).

### Every 15 minutes with launchd (macOS)

`~/Library/LaunchAgents/com.flowwatch.alerts.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.flowwatch.alerts</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string>
    <string>/Users/aadisoni/Downloads/Flashflood Spread (CNN)/scripts/33_alert_dispatcher.py</string>
    <string>--counties</string><string>48113</string>
  </array>
  <key>WorkingDirectory</key>
  <string>/Users/aadisoni/Downloads/Flashflood Spread (CNN)</string>
  <key>StartInterval</key><integer>900</integer>
  <key>StandardErrorPath</key><string>/tmp/flowwatch-alerts.err</string>
</dict></plist>
```

`launchctl load ~/Library/LaunchAgents/com.flowwatch.alerts.plist`

Watch `/tmp/flowwatch-alerts.err`: exits 2 (API unreachable), 3 (stale sweep),
4 (county filter matches nothing), 6 (a county could not be polled) and 7 (a
page reached nobody, or the audit log/state could not be written) all land
there, and all of them mean **alerts may not be being delivered**.

## What this still is not

- **No hosting.** It runs where the API runs. A laptop that sleeps does not
  warn anyone, and nothing here changes that.
- **No escalation policy** — no on-call rotation, no acknowledgement, no retry
  on a failed webhook beyond logging it. A dropped page is currently a line in
  a log file.
- **No SMS.** Email and webhook only. SMS means a paid gateway and a phone
  number, which is a decision about money rather than code.
- **Never tested against a *live* flood.** `scripts/34` now replays three real
  events through this exact pipeline (§5e of the NWS baseline doc), which is
  the closest available substitute and validates the behaviour that matters:
  **12 messages across 1,380 polls** (v8, probability paging), with Harvey's
  multi-day catastrophe producing eight rather than 668. All three events
  are in the training period, so the replay tests the alerting logic, not
  forecast skill on unseen floods. But a replay is not an operational test — no
  network flakiness, no API restarts mid-event, no USGS 503s at the worst
  moment. Until it has run through a live Texas flood, the failure modes that
  matter are the ones nobody has thought of.
- **It cannot warn for the fastest rivers, and should say so.** The same replay
  found the Memorial Day 2015 Blanco River flood produced exactly one alert, at
  the hour the river reached moderate flooding — zero hours of lead, even
  in-sample. That river rises in
  about ninety minutes. This is a property of the watershed, not of the
  dispatcher, but anyone deploying this in the Hill Country needs to know it
  before an event, not after.
