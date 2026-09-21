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
  fatigue — was measured 2026-09-20 and **is roughly 2.4× worse than the table
  above**: 36.7% at T+1h on official gauges, against 15.2% here. See §5b,
  which is the figure to quote externally.
- **Ground truth is the gauge's own threshold exceedance**, so this measures
  "did the river do what we said," not "was an alert operationally
  warranted." At the 434 gauges without an NWS-designated stage the threshold
  itself is an estimate that is right only loosely (HIGH+ F1 ≈ 0.39 against
  real stages), so their alerts carry far less evidence than an official
  gauge's. The `is_official` flag exists for exactly this reason.

---

## 5b. Episode-level false alarm rate

§5a measures precision per station-hour. Nobody experiences station-hours. An
emergency manager experiences **alert episodes**: a gauge goes HIGH, stays
there a while, and comes back down, and that is *one* alert whether it lasted
two hours or fourteen. Alert fatigue is counted in episodes, so that is the
number that predicts it.

`scripts/28_episode_false_alarms.py` collapses consecutive HIGH-or-CRITICAL
hours into episodes and re-measures. Runs of predictions separated by ≤ 2 hours
are treated as one alert (an operator does not experience a one-hour dropout as
two separate alerts); an alert counts as a hit if it overlaps an observed HIGH+
episode with 1 hour of slack on either side. Evaluated only on rows **after**
the v5 training cutoff (2023-11-17 15:00), which is both genuinely unseen and
contiguous — script 20's row-level exclusion removes ~8% of rows at random,
which would shred episodes into fragments.

Both severity rules are measured, because they differ in what they ship:
`classifier` is the severity classifier alone, which is what every published F1
in this project and all of §5a measure; `shipped` is `max(classifier,
threshold-derived)`, which is what the API actually returns and **had never
been measured end to end**.

Official-stage gauges (869 station-years), the column to quote:

| Rule | Horizon | Episode FAR | Episode POD | Alerts/station-yr | False/station-yr | Median alert |
|---|---|---|---|---|---|---|
| classifier | T+1h | 32.7% | 89.6% | 0.60 | 0.19 | 11 h |
| classifier | T+3h | 38.2% | 84.2% | 0.64 | 0.24 | 7.5 h |
| classifier | T+6h | 40.2% | 76.9% | 0.67 | 0.27 | 6 h |
| **shipped** | **T+1h** | **36.7%** | **97.8%** | **0.59** | **0.22** | **13 h** |
| **shipped** | **T+3h** | **46.5%** | **92.7%** | **0.69** | **0.32** | **8 h** |
| **shipped** | **T+6h** | **52.3%** | **86.1%** | **0.80** | **0.42** | **5 h** |

### The headline: episode FAR is about 2.4× worse than the row-level figure

§5a reports 15.2% HIGH false alarm rate at T+1h. The episode-level figure for
the same model on the same gauges is **32.7%** (classifier) or **36.7%**
(shipped). That is not a contradiction and neither number is wrong — they count
different things, and **the episode number is the operationally honest one.**

The gap is structural. A true flood episode is long (median 13 hours at T+1h),
so it contributes many correct rows to row-level precision. A false alarm is
typically short — a brief spurious excursion above stage. Row-level precision is
therefore dominated by the long true episodes, while episode-level counting
gives a 1-hour false alert exactly the same weight as a 13-hour real flood.
**Anywhere this system is pitched, §5b is the number to give.** Leading with
15.2% and having someone later collapse it into episodes is the kind of thing
that ends a pilot.

The absolute rate is nonetheless low, and that is the part worth saying next:
**0.59 alerts per official gauge per year, of which 0.22 are false.** One false
alert per gauge roughly every 4.6 years. Across all 366 official-stage gauges
that is ~79 false alerts statewide per year at T+1h — about 1.5 a week — rising
to ~154/yr (3 a week) at T+6h. That is an operationally tolerable load, and it
is a far more useful sentence to an EM than any percentage.

### The shipped rule buys recall with false alarms, and at T+1h that trade is good

This is the first end-to-end measurement of the `max(classifier, threshold)`
escalation adopted 2026-08-13, and it mostly vindicates the decision — at short
horizons:

| Horizon | ΔFAR (shipped − classifier) | ΔPOD |
|---|---|---|
| T+1h | +4.0 pp | **+8.2 pp** (89.6% → 97.8%) |
| T+3h | +8.3 pp | +8.5 pp |
| T+6h | +12.1 pp | +9.2 pp |

At T+1h, four percentage points of false alarms buy eight points of detection,
and it lifts POD to 97.8% — the shipped system misses about 1 in 45 real flood
episodes at official gauges, against 1 in 10 for the classifier alone. Given
"over-warning is recoverable, under-warning isn't," that is the right side of
the trade. By T+6h the exchange rate has inverted (+12.1 pp FAR for +9.2 pp
POD) and over half of shipped 6-hour alerts are false. That does not make the
rule wrong — a 6-hour alert is a *prepare* signal, not a *evacuate* signal —
but **the escalation is doing most of its damage at the long horizons**, and
horizon-dependent escalation is worth testing.

### Estimated-stage gauges are again the weak half

Under the shipped rule at T+6h, estimated-threshold gauges generate **2.09
alerts/station-yr (1.10 false)** against official gauges' 0.80 (0.42) — nearly
triple the alert volume and 2.6× the false alerts, at lower POD (74.7% vs
86.1%). Same conclusion as everywhere else in this project: the 366 official
gauges are the product, and `is_official` exists so the other 434 can be
presented differently or suppressed entirely.

### Sensitivity to the episode definition

Episode counts depend on the two definition constants, so they were swept
rather than asserted. Official gauges, shipped rule:

| merge gap / tolerance | T+1h FAR | T+1h POD | T+6h FAR | Alerts/station-yr (T+1h) | Median alert |
|---|---|---|---|---|---|
| 0 h / 0 h (strict) | 19.1% | 96.6% | 19.6% | 23.94 | 1 h |
| **2 h / 1 h (default)** | **36.7%** | **97.8%** | **52.3%** | **0.59** | **13 h** |
| 4 h / 2 h (loose) | 33.2% | 99.4% | 49.1% | 0.54 | 15 h |

Default vs loose moves FAR by 2–3 pp, so **the conclusions above are not
artifacts of the constants.** The strict end is degenerate and should not be
read as a better result: with no merging at all, every isolated hour becomes
its own episode, giving a median alert duration of 1 hour and 24 alerts per
gauge per year. That is not an episode metric, it is row counting.

Which is exactly why it is a useful check. With merging disabled, episode FAR
should collapse back to approximately the row-level figure — and it does:
strict-mode classifier FAR at official gauges is **16.1% (T+1h)** against
§5a's row-level **15.2% HIGH**. (Not identical, and shouldn't be: §5a scores
HIGH and CRITICAL as separate classes while episodes pool them as HIGH+.) The
two independent measurements agreeing at the degenerate limit is good evidence
neither is miscounting.

### What this still does not measure

- **Ground truth is unchanged** — still threshold exceedance at the gauge, so
  this is "did the river do what we said," not "was the alert operationally
  warranted." The second qualification in §5a applies verbatim.
- **Still no NWS comparison.** This gives the model's episode FAR; NWS's
  episode FAR on a comparable basis remains the open blocker of §7.1. The
  episode framing does make that comparison more tractable, since an NWS
  warning is natively an episode with an issuance and an expiry, whereas
  matching it to station-hours never had an obvious denominator.
- **Per-gauge, not per-operator.** A county EM watching 12 gauges sees the sum
  of 12 gauges' alert streams, and correlated false alarms across a basin
  during one storm may feel like one event rather than twelve. Statewide and
  per-county episode counts are a natural extension and are not computed here.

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
2. ~~**Measure episode-level false alarm rate.**~~ **Done 2026-09-20** —
   `scripts/28` and §5b. Episode FAR is 36.7% at T+1h on official gauges
   (2.4× the row-level figure), at 0.59 alerts/gauge-yr of which 0.22 are
   false. It also produced the first end-to-end measurement of the shipped
   `max(classifier, threshold)` rule. Still open underneath it: **per-county /
   per-operator episode counts** — a county EM watching 12 gauges experiences
   their summed alert stream, and basin-correlated false alarms during one
   storm may feel like one event rather than twelve.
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

§5b is a separate script and **does** need the external drive (it reads the
full forecast dataset and the model bundle):

```bash
python3 scripts/28_episode_false_alarms.py                                  # default 2h/1h
python3 scripts/28_episode_false_alarms.py --merge-gap 0 --match-tolerance 0 \
    --horizons 1,6 --out data/episode_far_strict.json
python3 scripts/28_episode_false_alarms.py --merge-gap 4 --match-tolerance 2 \
    --horizons 1,6 --out data/episode_far_loose.json
```

Output: `data/episode_false_alarms.json`, logs at `logs/28_episode_far*.log`.
Takes ~20 min for the full sweep. Like script 20 it re-runs the model, so it
reflects whatever bundle is in `models/` — **re-run it after any retrain.**

The model-side timings in `scripts/25`'s `MODEL_RESULTS` are copied from
script 18's v5 run (`logs/18_backtest_v5.log`). **They go stale on retrain** — re-run script 18 and update
them, or this comparison will silently describe an old model.
