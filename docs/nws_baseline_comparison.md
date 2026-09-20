# NWS Baseline Comparison

`docs/historical_event_validation.md` established that the model produces
2–4 hours of advance warning on real historical Texas floods. It also flagged
the obvious unanswered question: **so what?** Emergency managers already
receive NWS warnings for free. The number that matters is not our lead time
in isolation — it's our lead time next to theirs.

This is that comparison. Run: 2026-08-07, re-run 2026-09-20 against model v5.
The lead times are identical — all three gauges have official NWS flood stages,
so the September 2026 threshold recalibration left their labels untouched.

**The headline result is that the model does not beat the National Weather
Service on raw warning lead time. NWS was earlier on all three events.**
The useful finding is narrower and more specific, and it's in §3.

---

## 1. Summary

Lead time = hours between issuance and the gauge's own observed peak. All
times UTC. Negative delta means NWS warned first.

| Event | Model | NWS Flash Flood Warning | Delta |
|---|---|---|---|
| Memorial Day 2015 — Blanco R. at Wimberley | 2.0 h | **4.6 h** | −2.6 h |
| Halloween 2013 — Onion Ck nr Driftwood | 4.0 h | **6.6 h** | −2.6 h |
| Hurricane Harvey 2017 — Buffalo Bayou at Houston | 0.0 h | **43.3 h** | −43.3 h |

Against the Flash Flood Warning — the product an emergency manager actually
acts on — this model is late every time. That should be stated plainly in any
pitch rather than discovered by the person being pitched.

---

## 2. Method

Source: the Iowa Environmental Mesonet NWS VTEC warning archive (the same IEM
this project already uses for ASOS precipitation). IEM archives every NWS
warning with its issuance timestamp and the actual warned geometry.

For each event, every Flash Flood Warning (FF.W) and Flood Warning (FL.W)
issued by the responsible forecast office during the event window was
downloaded, then tested by **point-in-polygon against the gauge's real
coordinates** — not "was it somewhere in the county," but whether the warned
shape actually contained the gauge. The earliest such issuance is when NWS
first told someone standing at that gauge they were in trouble.

Both geometry types IEM archives were checked independently as a cross-check:
the storm-based warning polygon and the county/zone (UGC) the warning was
filed against. They agreed on first-issuance time for all three events.

Peak timestamps are exactly the ones `scripts/18_backtest_historical_events.py`
uses, so both sides are measured against the same reference point. Timezones
reconcile: script 10 stores USGS data as UTC, and IEM issuance times are UTC.

Reproduce with `python3 scripts/25_nws_baseline_comparison.py` (needs network;
does not need the external drive). Raw output: `logs/25_nws_baseline.log`.

---

## 3. The actual finding: it depends entirely on which NWS product you compare against

FF.W is not the only thing NWS issues, and it is not the product this model
most resembles. Comparing against all three tells a different story:

| Event | Model | FF.W (area) | Flash Flood **Emergency** | FL.W (river gauge) |
|---|---|---|---|---|
| Memorial Day 2015 | **2.0 h** | 4.6 h | 1.6 h | 1.1 h (polygon) / 1.6 h (county) |
| Halloween 2013 | **4.0 h** | 6.6 h | 3.8 h | 2.5 h (county) |
| Harvey 2017 | 0.0 h | 43.3 h | 27.6 h | 18.0 h / 42.2 h |

On the two events where the gauge was actually reporting:

- **The model beat the river Flood Warning (FL.W) both times** — by ~0.4–0.9 h
  in 2015 and ~1.5 h in 2013. FL.W is the closest analog to what this system
  does: gauge-specific river flooding rather than "flooding somewhere in this
  polygon."
- **The model's alert preceded the Flash Flood Emergency escalation both
  times** — by 24 minutes in 2015 (04:00 vs 04:24) and 10 minutes in 2013
  (05:00 vs 05:10). The Emergency is the rare escalation that actually
  triggers evacuation, not routine warning traffic.

So the honest characterization is: **NWS detects that a flash flood is coming
to a region well before this model does. This model reaches a
gauge-specific severity call at roughly the moment NWS escalates to its most
severe language, and somewhat before NWS's own river-gauge product.**

That is a real but much narrower claim than "6 hours of warning before NWS,"
and it is the only version supported by this data.

---

## 4. Per-event detail

### Memorial Day Flood 2015 — Blanco River at Wimberley (08171000)
Peak 2015-05-24 06:00 UTC.

- FF.W covering the gauge first issued **01:23** (4.6 h lead), 3 covering warnings.
- Flash Flood Emergency **04:24** (1.6 h).
- FL.W **04:22** county / **04:54** polygon (1.6 h / 1.1 h).
- Model first HIGH/CRITICAL **04:00** (2.0 h).

NWS had a flash flood warning up more than three hours before the model said
anything. The model did, however, call it before both the Emergency and the
river Flood Warning.

### Halloween Flood 2013 — Onion Creek nr Driftwood (08158700)
Peak 2013-10-31 09:00 UTC.

- FF.W covering the gauge first issued **02:26** (6.6 h lead).
- Flash Flood Emergency **05:10** (3.8 h).
- FL.W **06:29** county (2.5 h). No FL.W polygon covered the gauge.
- Model first HIGH/CRITICAL **05:00** (4.0 h).

The model's strongest event, and the pattern is the same: behind FF.W, ahead
of both the Emergency and FL.W.

### Hurricane Harvey 2017 — Buffalo Bayou at Houston (08074000)
Peak 2017-08-28 06:00 UTC.

- FF.W covering the gauge first issued **2017-08-26 10:43** (43.3 h lead).
- Flash Flood Emergency **2017-08-27 02:27** (27.6 h).
- FL.W **2017-08-26 11:48** county (42.2 h) / **08-27 12:00** polygon (18.0 h).
- Model first HIGH/CRITICAL **2017-08-28 06:00** (0.0 h).

NWS was ahead by nearly two days on every product. The model was blind here
for a documented reason — a 13-hour gap in the gauge's own reporting right
before the peak (see `historical_event_validation.md`) — but the comparison
makes the consequence concrete rather than theoretical: **when the sensor
fails, this system has nothing, while NWS still had radar, satellite, spotter
reports, and human forecasters and warned continuously throughout.** That is
the single most important limitation of a gauge-only architecture and this
event demonstrates it exactly.

The 43.3 h figure should also be read carefully: during a multi-day event NWS
had warnings up nearly continuously, so "lead time to peak" saturates and
overstates how much it resembles a targeted forecast.

---

## 5. What this does NOT support

Read this section before using any number above in a pitch.

1. **The model trained on these events.** Script 13 splits chronologically at
   **2023-11-17 15:00** (v5; it was 2023-11-18 13:00 for v4), holding out only
   the most recent 20% of rows. All
   three events (2013, 2015, 2017) fall inside the training period. The
   features carry no future leakage within each row, so the backtest is
   faithful in that sense — but the model has seen these exact floods. These
   lead times are **in-sample and optimistic**, which makes losing to NWS on
   FF.W more significant, not less.
2. **n = 3.** Three events is an anecdote, not an evaluation. Nothing here is
   statistically meaningful.
3. **False alarm rates are not *compared*.** A model that predicted CRITICAL
   constantly would post infinite lead time and be worthless, so lead time
   alone proves nothing. This model's own false alarm rate is known (§5a:
   ~15% HIGH, ~11% CRITICAL on official-stage gauges) — what does not exist
   is NWS's, measured on the same basis, so no *comparative* claim about
   over-warning is supportable yet.
4. **The products differ in kind.** FF.W means "flash flooding is imminent
   somewhere in this polygon." This model outputs a specific gauge's predicted
   height, severity class, and confidence interval. Neither is a superset of
   the other, and lead-time-to-peak flatters whichever product fires on the
   broadest trigger.
5. **NWS was operating live; this is retrospective.** Forecasters were making
   calls under uncertainty with lives at stake. This model was run afterward
   against a known outcome.

---

## 5a. The model's own false alarm rate

"How often will this thing cry wolf?" is the first question any emergency
manager asks, and the answer was already in the comprehensive backtest — just
never stated in the language they use. False alarm rate is `1 − precision`:
of all the times the model said HIGH (or CRITICAL), how often was it wrong.

From `scripts/20`'s v5 run — 31.0M rows across 735 stations, on rows excluded
from training, so these are genuinely unseen (`logs/20_backtest_v5.log`).
**Quote the official-stage column.** The all-gauge column mixes in gauges
whose "flood stage" is an estimate from their own history (see
`docs/fallback_threshold_calibration.md`); the official column is the 366
gauges where NWS designates the stage, which is what an emergency manager
means by a flood:

| Horizon | HIGH FAR (official gauges) | CRITICAL FAR (official gauges) | HIGH FAR (all gauges) | CRITICAL FAR (all gauges) |
|---|---|---|---|---|
| T+1h | 15.2% | 10.6% | 15.6% | 9.7% |
| T+2h | 14.9% | 11.6% | 15.9% | 10.9% |
| T+3h | 15.5% | 10.9% | 16.4% | 10.5% |
| T+4h | 16.8% | 10.2% | 18.1% | 11.0% |
| T+5h | 16.4% | 11.5% | 17.2% | 11.5% |
| T+6h | 17.1% | 11.8% | 18.8% | 13.0% |

Roughly: about 1 in 7 HIGH calls is a false alarm and about 1 in 9 CRITICAL
calls is, near-flat across all six horizons. Recall at the same time is 88.5%
(HIGH) and 81.2% (CRITICAL) at T+1h, 81.9% / 76.9% at T+6h.

**An earlier version of this section published 5.2% CRITICAL FAR at T+1h,
and that number was wrong in a flattering direction.** It was dominated by
the ~400 gauges whose thresholds were then set at percentiles of their own
record, where "CRITICAL" only meant "higher than this gauge's 95th
percentile" — an easy call. Measured on official flood stages alone, v4's
CRITICAL false alarm rate was **37.4%**, not 5.2%. The September 2026
threshold recalibration and retrain brought the real figure down to 10.6% at
slightly better recall (81.2% vs 79.5%). The lesson is worth keeping: a
false-alarm rate is only as meaningful as the definition of the alarm.

**Two honest qualifications:**

- **This is row-level, not episode-level.** Precision here is per
  station-hour. An operator experiences *alert episodes*, not rows, and a
  model that flickers HIGH→NONE→HIGH generates one messy episode out of many
  rows. Episode-level false alarm rate — the one that actually predicts alert
  fatigue — has not been measured and would likely differ.
- **Ground truth is the gauge's own threshold exceedance**, so this measures
  "did the river do what we said," not "was an alert operationally
  warranted." At the 434 gauges without an NWS-designated stage the threshold
  itself is an estimate that is right only loosely (HIGH+ F1 ≈ 0.39 against
  real stages), so their alerts carry far less evidence than an official
  gauge's. The `is_official` flag exists for exactly this reason.

---

## 6. What this means for the pitch

The "we warn earlier than NWS" framing is dead. This data does not support it,
and an emergency manager would find that out immediately.

The defensible framing is **specificity, not speed**:

- NWS tells Dallas County that flash flooding is occurring somewhere inside a
  polygon. It does not tell them *this gauge will reach 13.1 ft in three hours,
  with an 80% confidence interval of 11.4–15.2 ft, and here are the features
  driving that call.* This system does.
- Per-gauge, per-horizon, confidence-scored severity is a genuinely different
  product that complements NWS warnings rather than replacing them — and the
  county-level rollup and the 6-hour forecast timeline are things an EM
  currently has to assemble by hand from AHPS.
- The honest summary: **this system reaches a gauge-specific severity call at
  about the moment NWS escalates to its most severe language, and it says
  something more actionable when it does.**

Leading with that, and disclosing §5 unprompted, is far stronger than a lead
time claim that collapses under one question.

---

## 7. Next steps this opens up

1. **Measure NWS's false alarm rate on the same basis** (§5a covers the
   model's own). This is the blocker for any comparative over-warning claim.
   IEM has the full warning archive and the model has full history, so a
   region-year comparison is tractable with what's already downloaded — the
   hard part is defining a ground truth that doesn't unfairly penalise FF.W
   for warning about road and creek flooding that no river gauge records.
2. **Measure episode-level false alarm rate.** §5a is per station-hour;
   alert fatigue is driven by episodes. Collapsing consecutive HIGH rows into
   episodes and re-measuring is cheap and gives a number that better predicts
   how the system actually feels to operate.
3. **Re-run these three events against a model that never saw them.** Train a
   variant with a cutoff before 2013 and re-measure, to get out-of-sample lead
   times. Expensive but it removes caveat §5.1 entirely.
4. **Expand beyond n=3.** Any gauge-year with an NWS FL.W and a real crest is
   a candidate event; this could be automated into dozens or hundreds of
   comparisons instead of three.
5. ~~**Treat gauge outage as a first-class failure mode.**~~ **Detection done
   2026-08-11.** Live forecasts now carry a `data_quality` status, cap
   confidence on stale gauges, and raise `gauge_dark_while_rising` for the
   Harvey signature — surfaced inside the emergency-services payload. Still
   *detection, not mitigation*: the forecast remains blind when the sensor
   dies, it just says so now. Actually filling the gap (leaning harder on
   upstream gauges when a station goes dark) remains open.

---

## Reproducing

```bash
python3 scripts/25_nws_baseline_comparison.py
```

Output: `data/nws_baseline_comparison.json`, log at `logs/25_nws_baseline.log`.

The model-side timings in `scripts/25`'s `MODEL_RESULTS` are copied from
script 18's v5 run (`logs/18_backtest_v5.log`). **They go stale on retrain** — re-run script 18 and update
them, or this comparison will silently describe an old model.
