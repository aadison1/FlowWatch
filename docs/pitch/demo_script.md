# Live demo script — about 5 minutes

For Aadi, presenting. It follows **slide 8** of the deck
(https://claude.ai/artifact/8c6Wm2TxxtmDNe37rCMYBH) and runs about 5
minutes; the spare gauges at the end are for questions only. It assumes a quiet day:
almost every gauge will read NONE. Say so — "this is what a normal day looks
like" — and use the Kerr County pages (Tab 3) for what a flood looks like.

Gauges, URLs and payload fields below were checked against the live system on
2026-10-22.

## The night before

```bash
python3 scripts/48_serve.py                      # leave it running; it keeps the Mac awake on power
python3 scripts/49_system_check.py               # expect 0 fail (about 25 checks)
```

Optional, only with the NO NAME drive plugged in (the demo doesn't need it):
`python3 scripts/34_replay_alerts.py --rule prob20 --events all --out data/alert_replay_demo.json`.

- Plug the laptop in; the Mac stays awake only on power.
- Tab 1: `http://localhost:8001/app/`, full screen.
- Tab 2: `http://localhost:8001/live/08057000?include_shap=false` (the raw payload).
- Tab 3: `docs/pitch/demo_pages_kerr2025.txt` — every page the office would have received in the Kerr County flood, replayed through the real paging system.
- **No Wi-Fi at the venue?** The map still loads the last sweep and every
  gauge says its data is stale. Say so — that *is* the feature — and use the
  replay log for anything live.

## 1. The map — 40 s

- "Every dot is a USGS river gauge, about 800 in Texas, refreshed every 15
  minutes. The colour is the forecast severity — the legend gives each one's
  NWS meaning. Grey means the gauge isn't reporting: we don't paint a dead
  gauge as calm. An amber ring means it would page right now."
- Point at the header badge: "That's the system's measured record on floods
  the model never saw — 79% paged at least an hour ahead in live operation,
  92% if the data arrived instantly, 46.9% of pages false. Gauge readings are
  already about 40 minutes old when they reach us; the badge counts that.
  It's read from the server, not typed in."
- Point at "Map updated N min ago": "It always tells you how old the data is."

## 2. Time slider — 20 s

- Drag from **Now** to **T+6h**. "Now is the live reading; T+1 to T+6 are
  forecasts, and the label says the clock time — the hours count from the
  latest readings, which are about 40 minutes old. Between hours it
  interpolates height and never invents a severity the model didn't call."

## 3. The county view — 40 s

**Counties** → type "Dallas" → click **Dallas County**.

- "**18 gauges, 5 on official NWS stages.** Worst gauge first. Each line says
  whether its stages are estimated and how far ahead it's reliable."
- "If a gauge drops out of a sweep, it says so. Missing doesn't mean all-clear."

## 4. Trinity River at Dallas — 60 s

**Find a gauge** → "Trinity Rv at Dallas" → Enter.

- Staff plate: "The gauge as a staff plate: current level, flood stages,
  forecast." Read the "ft above now" figure off the action-stage bar (17 ft on
  10-13: 12.0 ft against a 29 ft action stage — re-read it on the day).
- Next six hours: "Every hour: height, depth against action stage, severity,
  confidence."
- Point at +5h and +6h: "Confidence drops here — this gauge's past floods
  arrived faster than five hours, so it's **reliable to +4 h**. The system
  states its own limit."
- Scroll to **Why the model says this**: "Which readings moved the forecast."

## 5. White Rock Creek at Greenville Ave — 30 s

**Find a gauge** → "White Rk Ck Greenville".

- "Dallas's flashiest gauge: quiet to flood in about two hours, **reliable to
  +4 h**. Ten of Dallas's 14 false pages (instant data; 13 live, measured) came from this one gauge, all near
  misses. If you remember one gauge, remember this one."

## 6. A page and the payload — 50 s

- Tab 3, `demo_pages_kerr2025.txt`: "This is what your office would have
  received in Kerr County, replayed through the real paging system with the
  data as late as it arrives today. Hunt: 45 minutes after it reached moderate
  flooding — nothing upstream to see. Kerrville: an hour and a quarter before,
  from the flood wave at Hunt. Comfort: two and three-quarter hours before.
  Thirteen messages in two days: one page per gauge, escalations as the water
  arrived, all-clears as each river left flood." Point at Hunt's reminders:
  "It says when a gauge has gone dark — 'last reading, 5 h ago' — rather than
  pretending it can still see the river." This flood is after the training
  data, but the routing rule was designed after looking at it — say so.
- Tab 2, `emergency_services_payload`: `schema_version`
  (TX-FloodForecast-1.0), `alert.flood_probability_by_hour`,
  `data_quality.gauge_dark_while_rising`, `horizon_reliability`, and
  `risk_pct` in each `forecast_summary` hour — the same chance of moderate
  flooding. "A CAD or EOC system can ingest exactly this."
- Example page wording from the dispatcher: *"34% chance of moderate flooding
  by 6:15 PM CDT (23:15 UTC, 3 h after the latest reading) at White Rk Ck at
  Greenville Ave, Dallas, TX."* (The number is illustrative; the format is real.)

**Total: about 4 minutes of talking, about 5 with the clicks.**

## Spare — only if asked (30 s each)

- **Buffalo Bayou at Houston:** "A slower river: reliable to +5 h."
- **Blanco River at Wimberley:** "Reliable to only +2 h. In 2015 this would
  have paged at the moment it flooded — zero warning — and it says so up front."

## Know before you demo

- **NWS river forecast block.** At gauges that are NWS forecast points, the
  panel shows NWS's own current forecast when NWS has one. On a quiet day it
  usually reads "Steady near 3.5 ft … below action" (Wimberley, 22 Oct) or is
  absent; a rising river shows a crest and its time. If asked: "That's
  NWS's forecast, beside ours. They can disagree — on 16 October NWS forecast
  the Pease River near Vernon to reach moderate flooding and we didn't; the
  river reached minor. Where we have no upstream gauge, NWS will usually know
  more. Theirs takes precedence."

- **Alligator Ck at TX 105, Conroe (08067656)** runs on estimated stages packed
  into a 1.6 ft band (action 167.1, major 168.7 ft). Under the old severity rule
  it produced 83 of the 110 statewide alerts raised on rivers that never left
  their banks. It never pages, but it can colour the map. If clicked:
  "estimated stages — exactly why only official-stage gauges page."
- **Grey dots** (21 gauges, e.g. the Brownsville resacas) are "stages not
  rated": their estimated flood ladder is narrower than any NWS ladder in
  Texas (1.5 ft), so they get a height forecast and no flood colour. Resaca
  del Rancho Viejo used to show orange on a 0.07 ft wiggle.
- **Elevation-datum gauges** (44, including 7 official Brazos Valley creeks)
  read in feet of elevation — Carters Ck sits around 240 ft. "They report
  elevation, not stage; the model reads them re-referenced and beats
  persistence at 42 of the 45 evaluated at T+1h, but none of the official ones has flooded to
  moderate since the training cutoff, so their paging is untested."
- **"Do you warn before NWS?"** No. NWS warns earlier when it warns (median
  11.8 h against our 3 h live). Live we catch more floods before onset
  (87% vs NWS's 67%), later and with more false alarms, with a stated probability, per gauge.
- **"Why 'live' vs 'instant data'?"** USGS gauge readings are a median ~40
  minutes old by the time anyone can use them (hourly satellite relay), and
  our backtests averaged whole hours from the hour's start. So we replayed
  every unseen flood's real readings through the live system with that
  delay and quote what it would have done. NWS's numbers are timed from real
  issuance, so that is the fair comparison.
- **Dallas warning:** live, 2 of 9 floods were paged before onset, both an
  hour or more ahead, and 5 more within 15 minutes of it (7 of 9 an hour
  ahead with instant data).
  Its creeks rise about as fast as the data arrives — say so.
- **False alarms:** give Dallas's 61% (instant data; live, measured: 13 of 22, 59%) and the decomposition in the same
  breath — 0 on a quiet river, 79% with the river in minor flooding, a median
  0.8 ft short. And: it never pages from further ahead than a gauge can be
  trusted (Trinity at Dallas: no page from +5 or +6 h).
- **Kerr County:** don't wait to be asked; it's slide 2.
- **">99%" confidence** on a quiet river means the model is near-certain of
  the class (NONE, 17 ft below action). It never prints 100%: a forecast is
  never certain.
