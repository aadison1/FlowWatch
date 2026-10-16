# Historical Flood Event Validation

> **All three floods are in-sample.** They predate the 2023-11-17 15:00
> training cutoff, so the model was trained on these exact events. There is
> no future leakage within a row, but every lead time here is optimistic and
> none is out-of-sample performance. Unseen-time numbers: `scripts/45`/`57`
> (severity) and `scripts/47 --combined` (what the dispatcher sends).

## The unseen flood: Kerr County, 4 July 2025 — read this first

The deadliest Texas flood in decades happened after the training cutoff, so
it is the one genuinely out-of-sample test of this system against a
catastrophic flash flood. Replayed through the real dispatcher (v8, page at
a 20% chance; `scripts/34 --events unseen --nws`,
`data/alert_replay_kerr2025_v8.json`), with NWS's warnings that contained
each gauge on the same clock. Times UTC; the river reached moderate
flooding ("onset") at Hunt 08:00, Kerrville 11:00, Comfort 15:00.

| Gauge (official stages) | Rose | First page | NWS Flash Flood Warning | NWS river Flood Warning |
|---|---|---|---|---|
| Guadalupe at Hunt | 7.6 → 37.5 ft | at onset (0 h) | 1.8 h before onset | 0.3 h after |
| Guadalupe at Kerrville | 0.2 → 31.6 ft | at onset (0 h), CRITICAL | 0.4 h before (with emergency wording) | 2.0 h before |
| Guadalupe at Comfort | 2.9 → 34.4 ft | at onset (0 h), CRITICAL | 2.6 h before (with emergency wording) | 3.9 h before |

**The system gave no warning at any of the three gauges, and NWS warned
first at all three.** The alerting itself behaved (six messages across 1,032
polls; Hunt's gauge then went dark for 33 hours after its crest), but the
forecast did not see the flood coming.

**Why — and it is a fixable defect, not physics.** At Hunt it is physics:
the river went from normal to major flooding inside two hours, on rain the
model cannot see (its rainfall input reads zero throughout; §5g). But the
crest then took about three hours to reach Kerrville and four more to reach
Comfort, and the model had the upstream gauge in front of it the whole time:

- At Kerrville at 10:00, Hunt was at 25.9 ft and rising 17.9 ft in three
  hours, upstream-surge flag on. The model forecast Kerrville at **5.4 ft**
  three hours out. It reached 31.6 ft two hours later.
- At Comfort at 12:00–13:00, Kerrville was at 21.6–25.3 ft and rising
  20 ft in three hours. The model forecast Comfort at **3.8 ft** three
  hours out and **7.5 ft** six hours out. It reached 34 ft at 15:00.

(Hour-by-hour forecasts and upstream readings: `scripts/62_kerr_forecast_trace.py`
→ `logs/62_kerr_forecast_trace.log`. Times UTC.)

The model reads upstream gauges as raw heights next to 80-odd other
inputs, an upstream surge of this size is rare in training, and a model of
the change in height shrinks rare large rises toward zero (the same
shrinkage §5o noted). A downstream gauge three to four hours below a gauge
in record flood is exactly where a gauge network should give warning, and
this one did not. §5q of `nws_baseline_comparison.md` tested two remedies
on unseen time: a model retrained to read upstream gauges against their own
flood stages (v9) still paged Kerrville and Comfort at onset and was not
deployed; a dispatcher rule that pages when an official gauge upstream is
flooding and rising fast reaches Kerrville 2 h and Comfort 3 h before onset,
for 11 extra false pages statewide over 2.6 years. **That rule has been live
since 2026-10-10.** Replayed through the live code itself with the flood's
real 5-minute readings (`scripts/76`, §5w), and with today's data delays,
it pages Kerrville about 1¼ h and Comfort about 2¾ h before onset (1–1½ h
and 2½–3 h over a 30–60 min delay); Hunt's page comes ½–1 h after onset. Kerr County is the event that motivated it and sits in
the same test period, so its success there is not independent confirmation.

## Current model (v8, 2026-10-07) — in-sample events

Two measurements exist and they answer different questions:

| Event | `scripts/18`: classifier's first HIGH+ call, hours **before the peak** | `scripts/34`: real dispatcher, first page, hours **before onset** |
|---|---|---|
| Memorial Day 2015, Blanco R. at Wimberley | 2.0 h | **0 h** |
| Halloween 2013, Onion Ck nr Driftwood | 4.0 h | **0 h** |
| Harvey 2017, Buffalo Bayou at Houston | 13.0 h | **16 h** |

**Quote the right-hand column.** It is what an emergency manager would have
received (v8, page at a 20% chance of moderate flooding, `data/alert_replay_v8_prob20.json`),
measured from when the river actually reached moderate flooding. The
left-hand column is the severity classifier alone (it no longer sets
displayed severity) measured to the crest, which flatters it: at Onion Creek
its "4 hours" came at the hour the flood began.

Harvey moved from v5's 0 h to 13 h because v7's class-weighted classifier
calls HIGH earlier, before the gauge's 13-hour outage, not because the
outage stopped mattering. The sections below are the **v5** run of
2026-09-20 (`logs/18_backtest_v5.log`), kept for the diagnosis.

## Summary (v5, in-sample)

| Event | Peak height | Lead time before peak | Result |
|---|---|---|---|
| Memorial Day Flood 2015 (Blanco River, Wimberley) | 40.2ft (from ~5.0ft baseline) | **2.0 hours** | Advance warning given |
| Halloween Flood 2013 (Onion Creek nr Driftwood) | 21.0ft (from ~2.3ft baseline) | **4.0 hours** | Advance warning given |
| Hurricane Harvey 2017 (Harris County) | 41.9ft (from ~1.9ft baseline) | **0.0 hours** | Warning coincided with peak, not before it |

Two of three named events produced genuine multi-hour advance warning. The
third (Harvey) has a specific, identifiable cause, detailed below — not a
silent failure.

## Detail per event

### Memorial Day Flood, May 23–24 2015 — Blanco River at Wimberley (08171000)
One of the fastest, most extreme river rises in Texas history — this is a
deliberately hard case, not a favorable one.

- Model first predicted HIGH/CRITICAL at **2015-05-24 04:00**; actual peak at
  **2015-05-24 06:00** → **2.0 hours lead time**.
- Height MAE grows from 1.22ft (T+1h) to ~2.6ft (T+5h/T+6h) during the event
  window. Given the river rose from 5ft to 40ft in hours, some longer-horizon
  error during the most extreme, least-precedented part of the rise is
  expected — the model is extrapolating far outside its typical training
  distribution here.

### Halloween Flood, Oct 30–Nov 1 2013 — Onion Creek near Driftwood (08158700)
Note: this uses the Driftwood gauge rather than the more commonly cited
US-183/Austin gauge (08159000), because 08159000's own downloaded historical
archive only reaches back to mid-2023. 08158700 is on the same creek, has
full history back to 2007, and clearly captures the same event.

- Model first predicted HIGH/CRITICAL at **2013-10-31 05:00**; actual peak at
  **2013-10-31 09:00** → **4.0 hours lead time**.
- Height MAE stays low even at longer horizons: 0.21ft (T+1h) up to 1.07ft
  (T+6h), against a 21ft peak.
- The strongest result of the three — a genuinely useful multi-hour warning
  window with tight height accuracy throughout.

### Hurricane Harvey, Aug 25–31 2017 — Harris County (08074000)
This is the one that needs honest framing in any pitch, not a footnote.

- Model first predicted HIGH/CRITICAL at **2017-08-28 06:00** — the *exact
  same hour* as the actual peak. Zero effective lead time.
- **Root cause: the physical USGS gauge itself has a 13-hour gap in its own
  reporting immediately before the peak** — almost certainly sensor failure
  during the most extreme flow, a known, documented failure mode for
  gauges during catastrophic floods. The model had no reading at all to act
  on during the exact window it would have needed one.
- This is a data-availability failure, not a model-logic failure — but it's
  a real and important limitation to disclose: **a forecasting model is only
  as good as the sensor feeding it, and the single-gauge-per-station design
  has no fallback when that gauge goes dark at the worst possible moment.**
  Upstream-gauge signals (already a model feature) partially mitigate this in
  principle, but did not fully compensate here.
- **Partially addressed 2026-08-11.** The API can't invent data a dead gauge
  never sent, but it no longer pretends the data is fine. Every live forecast
  now carries a `data_quality` block (`OK` / `DEGRADED` / `STALE` / `OUTAGE`)
  based on the age of the last valid reading and any gaps in the 48h window,
  caps forecast confidence when the gauge is stale, and raises an explicit
  `gauge_dark_while_rising` flag for the exact Harvey signature — a gauge
  that stops reporting while the water is rising. That flag rides inside the
  emergency-services payload, so it reaches a CAD/EOC consumer rather than
  sitting in a field nobody ingests. Detection, not mitigation: the forecast
  is still blind, but an operator is now told so instead of being shown a
  confident number computed from a 13-hour-old reading.
- Height MAE elsewhere in the event window is otherwise strong: 0.49ft (T+1h)
  to 1.68ft (T+6h) against a 41.9ft peak.

## What this means for an operational pitch

- **Honest headline (v8, in-sample):** through the real alerting pipeline,
  Harvey was paged 16 hours before the river reached moderate flooding;
  Wimberley and Onion Creek were paged at the hour they began, with no
  warning. The v5 "2–4 hours ahead of the peak" figure measured the classifier
  to the crest and should not be quoted.
- **Honest caveat:** the model's warning is only as good as the live gauge
  feeding it. During Harvey, the single most extreme event tested, the
  physical sensor itself failed 13 hours before peak — and no model can
  warn on data it never received. This should be disclosed proactively in
  any pitch, framed as a case for gauge redundancy / upstream-network
  investment, not hidden as a weakness to avoid mentioning.
- **Now done — and it changes the pitch.** These lead times have been
  compared against what NWS actually issued for these three events; see
  [`nws_baseline_comparison.md`](nws_baseline_comparison.md). Short version:
  **NWS's Flash Flood Warning was earlier on all three events**, so the
  "we warn before NWS" framing is not supportable. The model did reach its
  gauge-specific call ahead of NWS's *river* Flood Warning and ahead of the
  Flash Flood Emergency escalation on both events where the gauge was
  reporting. Read that document before quoting any lead time from this one.

## Important caveat: these events are in-sample

`scripts/13_train_forecast_model.py` splits chronologically at
**2023-11-17 15:00** (v5–v8; v4 used 2023-11-18 13:00), holding out only the most recent 20% of rows as test
data. All three events here (2013, 2015, 2017) fall inside the *training*
period — the model has seen these exact floods.

The backtest is still faithful in the sense that matters most: each row's
features reflect only data available as of that timestamp, so there is no
future leakage within a prediction. But these lead times are **optimistic**
and should not be presented as out-of-sample performance. For genuinely
unseen-data numbers, use `scripts/45`/`57` (severity on post-cutoff time) and
`scripts/47 --combined` (the dispatcher's pages, with lead time), or
`scripts/23_evaluate_weak_sources.py` for the weak-threshold stations.
(`scripts/20` excludes training rows but its test rows sit an hour from
training rows at the same gauge and read ~0.1 F1 high — §5k.)

## Reproducing this

```bash
python3 scripts/18_backtest_historical_events.py
```

Full raw output: `logs/18_backtest.log`.
