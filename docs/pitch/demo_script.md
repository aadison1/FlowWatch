# Live demo script (5 minutes)

For Aadi, presenting. It follows slide 7 of the deck
(https://claude.ai/artifact/8c6Wm2TxxtmDNe37rCMYBH) and takes about 4½
minutes, plus the optional gauges. It assumes a quiet day: almost every gauge
will read NONE. That is fine and worth saying ("this is what a normal day
looks like"). The flood examples come from the replay at the end.

## The night before

```bash
python3 scripts/48_serve.py                      # leave it running; it keeps the Mac awake
python3 scripts/49_system_check.py               # expect 19/19 pass
python3 scripts/34_replay_alerts.py --rule prob20 --events all \
    --out data/alert_replay_demo.json > logs/demo_replay.log   # ~5 min, needs the drive
```

- Plug the laptop in. The Mac stays awake only on power.
- Open `http://localhost:8001/app/` in a clean browser window, full screen.
- Open a second tab on `http://localhost:8001/live/08057000?include_shap=false`
  (the raw payload) and a third on `logs/demo_replay.log`.
- **If there's no Wi-Fi at the venue:** the map still loads the last sweep,
  and every gauge will say its data is stale. Say so; that *is* the feature.
  Fall back to the replay log for anything live.

## 1. The map (45 s)

- "Every dot is a USGS river gauge, about 800 in Texas, refreshed every 15
  minutes. The colour is the forecast severity."
- Point at the header badge: "That's the system's measured record, 92% of
  floods paged at least an hour ahead with 48% false alarms, measured on
  floods the model never saw. It's read from the server, not typed in."
- Point at "Map updated N min ago": "It always tells you how old the data is."

## 2. Time slider (30 s)

- Drag from **Now** to **T+6h**. "Now is the live reading; T+1 to T+6 are
  forecasts. Between hours it interpolates height and never invents a
  severity the model didn't call."

## 3. Trinity River at Dallas (60 s)

**Find a gauge**, type "Trinity Rv at Dallas", then Enter.

- Staff gauge: "This is the gauge as a staff plate: current level, flood
  stages, forecast." Read the "N ft above now" figure off the action-stage
  bar (it was about 16 ft on 10-09).
- Next six hours: "For every hour, the height, the depth versus action
  stage, the severity and our confidence."
- Point at **◔** on +5h/+6h: "Confidence drops here because this gauge's
  past floods arrived faster than five hours. The system knows its own
  limit, and it's **Reliable to +4h** at this gauge."
- Scroll to **Why the model says this**: "Explainability: which readings
  moved the forecast."

## 4. White Rock Creek at Greenville Ave (45 s)

**Find a gauge**, type "White Rk Ck Greenville".

- "Dallas's flashiest gauge. It goes from quiet to flood in about two
  hours. **Reliable to +4h.** Ten of Dallas's 17 false pages came from this
  one gauge, all near-misses. If you remember one gauge, remember this one."

## 5. Counties panel: the EM view (45 s)

**Counties**, type "Dallas", then click Dallas County.

- "**18 of 18 gauges in this sweep, 5 on official NWS stages.** Worst gauge
  first. Each line says whether its stages are estimated and how far ahead
  it's reliable."
- "If a gauge drops out of a sweep, it says so. Missing doesn't mean all-clear."

## 6. Two more gauges, if asked (30 s each)

- **Buffalo Bayou at Houston:** "Slower river, reliable to +5h. In Harvey
  (in-sample) this pipeline paged it 16 hours before moderate flooding, with
  8 messages over six days."
- **Blanco River at Wimberley:** "Reliable to only +2h. In 2015 we would
  have paged at the moment it flooded, with zero warning. The forecast
  says its own limit up front."

## 7. A page and the payload (45 s)

- Switch to the replay log and scroll to the Harvey `PAGER TRAFFIC` block:
  "This is what you would have received: one NEW, escalations, reminders
  every six hours, then quiet." **Use Harvey, not Kerrville:** the replay
  scores the forecast alone, so its Kerr blocks still show paging at onset.
  The upstream-wave rule that now gives Kerrville 2 h was measured separately
  (deck slide 3).
- Switch to the raw `/live/08057000` tab and point at
  `emergency_services_payload`:
  `schema_version: TX-FloodForecast-1.0`, `flood_probability_by_hour`,
  `data_quality.gauge_dark_while_rising`, `horizon_reliability`, and
  `risk_pct`, which is the same chance of moderate flooding. "A CAD or EOC
  system can ingest exactly this."
- Example page wording, from the dispatcher: *"34% chance of moderate
  flooding in 3h at White Rk Ck at Greenville Ave, Dallas, TX."* (The number
  is illustrative; the format is real.)

## Know before you demo

- **Alligator Ck at TX 105, Conroe (08067656).** It runs on estimated
  stages from a short record, packed into a narrow band (action 167.1 ft,
  major 168.7 ft). Under the old rule it
  produced 83 of the 110 statewide alerts raised on rivers that never left
  their banks. It never pages by default, but it can colour the map. If
  someone clicks it: "estimated stages; that's exactly why only
  official-stage gauges page."
- **Brownsville** (Resaca del Rancho Viejo, North Main Drain) has recently
  read CRITICAL/LOW off estimated stages with sub-foot bands. Same answer.
- **Elevation-datum gauges** (44, incl. 7 official Brazos Valley creeks)
  read in feet of elevation (e.g. Carters Ck ~240 ft). "They report
  elevation, not stage; the model reads them re-referenced, measured to beat
  persistence at 42 of 45 — but none of the official ones has flooded to
  moderate since the training cutoff, so their paging is untested."
- If asked "do you warn before NWS?": **No.** NWS warns earlier when it
  warns (median 11.8 h vs our 4 h). We warn more floods, at a stated
  probability, per gauge.
- If asked about false alarms: Dallas 65%, and give the decomposition
  straight after: 0 on a quiet river, 82% in minor flooding, a median
  1.1 ft short.
- If asked about Kerr County: lead with it, don't wait to be asked
  (deck slide 3).
