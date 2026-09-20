# Historical Flood Event Validation

Backtest of the trained model (v5, `models/forecast_model_xgb.pkl`) against three
real, well-documented Texas flash floods, using only data the model would
actually have had available at each point in time (no future leakage — see
`scripts/18_backtest_historical_events.py`).

Run: 2026-09-20 (`logs/18_backtest_v5.log`). Lead times are unchanged from the
v4 run of 2026-07-29: all three gauges carry official NWS flood stages, so the
September 2026 threshold recalibration did not touch their labels.

## Summary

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

- **Honest headline:** in 2 of 3 named historical disasters, the model would
  have given Dallas-County-EM-relevant advance warning (2–4 hours) ahead of
  the actual flood peak, with generally tight height accuracy throughout.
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
**2023-11-18 13:00**, holding out only the most recent 20% of rows as test
data. All three events here (2013, 2015, 2017) fall inside the *training*
period — the model has seen these exact floods.

The backtest is still faithful in the sense that matters most: each row's
features reflect only data available as of that timestamp, so there is no
future leakage within a prediction. But these lead times are **optimistic**
and should not be presented as out-of-sample performance. For genuinely
unseen-data numbers, use `scripts/20_comprehensive_backtest.py` (which
excludes training rows) or `scripts/23_evaluate_weak_sources.py` (which
evaluates strictly post-cutoff).

## Reproducing this

```bash
python3 scripts/18_backtest_historical_events.py
```

Full raw output: `logs/18_backtest.log`.
