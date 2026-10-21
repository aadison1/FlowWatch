# FlowWatch shadow pilot — setup for an emergency management office

For whoever at the office will receive FlowWatch pages during a one-season
shadow pilot. Nothing about how the office responds to floods changes: pages
go to a test inbox or channel, and NWS warnings remain the authority.

## What you will receive

One message per flood episode at a river gauge in your county that has
official NWS flood stages — not one per forecast run. An episode can produce:

| kind | when |
|---|---|
| `NEW` | a gauge's forecast reaches a 20% chance of moderate flooding (major: CRITICAL), or an official gauge upstream is in moderate flooding and rising fast |
| `ESCALATION` | the same episode gets worse than it has been so far (HIGH → CRITICAL) |
| `REMINDER` | still ongoing: every 6 hours for the first day, then once a day |
| `ALL_CLEAR` | the forecast has been below threshold for 2 hours **and** the river reads below its minor flood stage — and, if an upstream flood wave triggered the page, at least 6 h after the wave was last seen |
| `GAUGE_DARK` | an official gauge stopped reporting while the river was at or above action stage, with no flood alert open there: "GAUGE NOT REPORTING … FlowWatch cannot see this river until it reports again." Once per outage. Also sent, worded "FORECAST UNAVAILABLE …", when the gauge reports but FlowWatch could not forecast it. Not a flood forecast — check NWS and local observers |
| `TEST` | once a week, and whenever someone sends one by hand (below): proof that pages still get through. No action needed — but if they stop arriving, tell whoever runs FlowWatch |

A real page reads:

> [NEW] HIGH (moderate flood) — White Rk Ck at Greenville Ave, Dallas, TX (08057200)
> 34% chance of moderate flooding by 6:15 PM CDT (23:15 UTC, 3 h after the latest reading) at White Rk Ck at Greenville Ave, Dallas, TX.
> Chance of flooding at the stage named: 34%

Times count from the gauge's latest reading, which reaches USGS about 40
minutes after it is taken — so the clock time in the page is the one to act
on, not "in 3 h".

Where the gauge is also an NWS river forecast point with a current forecast,
the page adds NWS's own forecast crest and a link to it — the two can
disagree, in either direction, and NWS's forecast takes precedence.

## How much, and how good

Dallas County's five official-stage gauges, replayed over Nov 2023 – Jul 2026
(time the model never saw) through the live system, at the default setting:
about **9 pages a year across the county, about 5 of them not followed by
moderate flooding** (13 false pages in 2.6 years) —
almost always with the river already in minor flooding, a median 0.8 ft
short. Of 9 moderate floods, **2 were paged before onset live**, both an
hour or more ahead, and 5 more within 15 minutes of it: the county's urban creeks rise about as fast as gauge
data arrives. Treat pages as situational awareness — which gauge, how high,
how likely — not as advance warning on White Rock Creek.

A stricter setting (page at 50% instead of 20%), replayed live, gave 6 false
pages instead of 13 over the 2.6 years and paged 1 of the 9 floods ahead
instead of 2. Where to set it is the office's call.

## Receiving pages

Pick one or more; nothing is sent until one is configured.

- **Microsoft Teams**: in the channel, add the Workflows template "Post to a
  channel when a webhook request is received", copy its URL, and set
  `FLOODWATCH_WEBHOOK=<url> FLOODWATCH_WEBHOOK_FORMAT=teams` (pages arrive as
  Adaptive Cards; Microsoft retired the older "Incoming Webhook" connectors).
- **Slack or Google Chat**: create an incoming webhook in the channel, then
  set `FLOODWATCH_WEBHOOK=<url> FLOODWATCH_WEBHOOK_FORMAT=text`.
- **A CAD / EOC system**: the same webhook with the default JSON format; each
  page carries the `TX-FloodForecast-1.0` payload (forecast by hour, flood
  chance, data quality, "gauge went dark while rising").
- **Email**: `FLOODWATCH_ALERT_EMAIL=<address>[, <address>…]` plus the office's
  SMTP relay in `FLOODWATCH_SMTP_HOST` / `_PORT` / `_USER` / `_PASS` / `_FROM`;
  `FLOODWATCH_SMTP_TLS=ssl` for port 465, `none` for an internal relay on 25.
- **County scope**: `--dispatch-args "--counties 48113"` pages Dallas County
  gauges only.

## Before relying on it: send a test page

```bash
flowwatch-test-page                                           # on a server set up by deploy/
python3 scripts/33_alert_dispatcher.py --test-page            # on the Mac; uses the settings above
```

It sends one message labelled TEST, records it, and exits 0 delivered,
4 a sink failed, 5 nothing configured (or a setting it cannot use, such as
a comment left on the same line as a value). Do this once at setup and again
after any change to the channel or the mail relay.

## Knowing it is still running

- `GET /health` reports the last dispatch (`dispatcher`) and the rolling live
  accuracy (`live_skill`).
- Set `FLOODWATCH_HEARTBEAT_URL` to a monitoring check (e.g. healthchecks.io,
  15-minute period): if FlowWatch, its host or its network stops, the pings
  stop and that service alerts you. FlowWatch cannot report its own death.

## Turning it off

Stop the service, or remove the webhook / email setting. No personal data is
collected; the only stored record is the alert audit log on the server.

## What it is not

- Not an NWS product, and not faster than NWS: NWS's river warnings come a
  median 11.8 h before moderate flooding when they come; FlowWatch's a
  median 3 h.
- No forecast rainfall: creeks that flood within an hour of the rain get
  little or no warning from any gauge-based system. NWS Flash Flood Warnings
  cover those.
- 13 of Dallas County's 18 gauges have no NWS flood stage; they are shown on
  the map, marked "estimated", and never page.

Sources for every number: `docs/pitch/dallas_em_pitch.md` (sources table)
and `docs/nws_baseline_comparison.md` §5t–§5x.
