# NWS Baseline Comparison

`docs/historical_event_validation.md` found the v5 model producing 2–4 hours
of advance warning on three real historical Texas floods — **in-sample**
(all three predate the training cutoff) and measured to the crest. It also flagged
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

> **Superseded as the headline by §5l–§5p.** This section compares three
> in-sample floods (v5 classifier, lead measured to the crest). The
> unseen-time comparison over 304 floods at 336 gauges is §5p: the
> dispatcher pages 92% of floods ≥ 1 h before onset (median 4 h, 47.9% false
> alarms, with the §5q upstream-wave watch live since 2026-10-10) against NWS river warnings' 67% before onset (median 11.8 h, 26.7%
> false). On v8 the same three events read 2.0 / 4.0 / 13.0 h to the crest
> for the classifier, and 0 / 0 / 16 h before onset through the real
> dispatcher (§5e) — NWS's FF.W was still earlier on Wimberley and Onion
> Creek, and on Harvey (43.3 h).

Lead time = hours between issuance and the gauge's own observed peak. All
times UTC. Negative delta means NWS warned first. Model column: v5, in-sample.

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

> **v5, in-sample, superseded.** Through today's v8 pager, measured to
> moderate-flood *onset*, Wimberley 2015 and Onion Creek 2013 are paged at
> onset — 0 h (§5e; `data/alert_replay_v8_prob20_20261009.json`) — so this
> section's "beat FL.W" no longer describes the shipped system. The
> population-level comparison against NWS is §5l–§5p.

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
3. **Lead time alone proves nothing.** A model that predicted CRITICAL
   constantly would post infinite lead time and be worthless. False alarm
   rates are now compared on the same basis and with lead time attached
   (§5l, §5p): NWS river warnings 26.7% false (median lead 11.8 h), this
   system's default pages 47.9% false (median lead 4 h). It over-warns
   relative to NWS; that is the price of paging more floods ahead of onset.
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
  of 12 gauges' alert streams. Measured 2026-09-21 in §5c: the correlation is
  weaker than expected (median clustering factor 1.00), so the per-gauge sum is
  close to the real notification load, and Dallas County specifically runs five
  times the statewide official-gauge alert rate. §5c also decomposes these
  false alarms by how high the river actually got — which is the context this
  section's percentage lacks.

---

## 5c. County-level alert load, and what the false alarms were wrong by

§5b measures a gauge. Nobody is assigned a gauge. Dallas County has 18 USGS
gauges (5 with official NWS flood stages) and Harris County has 55, and what a
county EM experiences is their summed alert stream. `scripts/29` rebuilds the
§5b episodes with hours indexed from a common epoch so intervals from different
gauges can be unioned, then reports per county both the raw stream (one page
per gauge) and the unioned one (a storm lighting five gauges is one county
alert). `scripts/30` then asks what the false alerts were actually wrong by.

**The county numbers are worse than §5b, and Dallas is worse than the state.**
That has to be said first, because it is the number the pitch target will
experience.

### Dallas County — shipped rule, post-cutoff, genuinely unseen

| Scope | Horizon | County alerts/yr | False/yr | County FAR | County POD | Events |
|---|---|---|---|---|---|---|
| 5 official gauges | T+1h | 14.1 | 10.7 | **75.7%** | **100%** (9/9) | 9 |
| 5 official gauges | T+3h | 13.8 | 11.8 | 86.1% | 66.7% | 9 |
| 5 official gauges | T+6h | 7.6 | 7.3 | 95.0% | 11.1% | 9 |
| all 17 gauges | T+1h | 18.7 | 11.5 | 61.2% | 100% (19/19) | 19 |
| all 17 gauges | T+6h | 13.8 | 9.9 | 72.2% | 52.6% | 19 |

Dallas's official gauges produce **2.9 alerts per gauge-year against a
statewide official-gauge average of 0.59** — five times the rate — at 75.7%
false rather than §5b's 36.7%. At T+1h the county caught every one of its nine
real HIGH+ episodes; at T+6h it caught one of nine. **A 6-hour Dallas forecast
is, on this evidence, not usable: 19 of 20 alerts wrong and 8 of 9 floods
missed.** The README's promise of "6 hours of advance warning" is carried by
the statewide official-gauge population; it does not hold in Dallas County on
this evidence, and a pitch that leads with six hours there will not survive
the first backtest an emergency manager asks for. **§5d explains why, and the
reason is physical rather than a model defect: Dallas's official gauges rise
from quiet to HIGH in a median of 2 hours.** Read §5d before quoting this row
— on its own it understates what the system does and overstates what any
gauge-based system could do.

Statewide, across 185 counties: the median county sees 0.8 county alerts/yr
(0.4 false) at T+1h. Dallas is an outlier at the busy end, behind Montgomery
(33/yr, 93% false), Harris (25/yr, 67%), Cameron and Liberty.

### Clustering barely helps, which was not the expected answer

The hypothesis behind unioning was that basin-wide storms would collapse many
gauge alerts into few county alerts. They mostly don't. Median clustering
factor is **1.00** and the mean 1.35; Dallas's official gauges run 1.03. Only
where many gauges sit on one reach does it bite — Brazoria 3.38, Orange 2.17,
Hunt 2.12. **Alerts arrive as separate interruptions, so the raw per-gauge sum
is close to the real notification load.** Collapsing them in the UI is
therefore a product decision worth making deliberately, not a property the
data hands over for free.

### The reframe: almost none of these false alarms are fabrications

A 75.7% false alarm rate reads like a system crying wolf at a dry riverbed.
That is not what is happening, and `scripts/30` separates the two by asking how
high the river actually got during each false alert:

| Scope | Horizon | near-miss (reached MODERATE) | low | **quiet (never left NONE)** |
|---|---|---|---|---|
| official | T+1h | 83.2% | 16.8% | **0.0%** (0 of 185) |
| official | T+3h | 80.4% | 17.4% | **2.2%** |
| official | T+6h | 78.8% | 16.7% | **4.5%** |
| Dallas | T+1h | 90.2% | 9.8% | **0.0%** (0 of 41) |
| Dallas | T+6h | 76.3% | 18.4% | 5.3% |
| all gauges | T+1h | 70.6% | 14.3% | 15.0% |
| all gauges | T+6h | 58.7% | 19.4% | 21.9% |

**Not one of the 185 false alarms at official-stage gauges at T+1h was raised
while the river was at baseline.** Every one happened with the river genuinely
elevated, and 83% of them with it one severity class below the alert. In
Dallas, 0 of 41.

The clearest case is the gauge that matters most for this pitch. **Trinity Rv
at Dallas (08057000) contributes 9 of the county's 37 official-gauge alerts and
every one scores false — a 100% false alarm rate on the flagship gauge. The
river peaked at 37.05 ft against a 38.0 ft moderate stage.** It missed HIGH by
0.95 ft on a gauge that ranged 11.5–37.1 ft over the test period. These are
classifier calls, not threshold escalation (`classifier` and `shipped` agree at
all three horizons there), so this is not an artifact of the §5a reconciliation
rule.

That is a calibration problem, not a credibility problem, and the distinction
survives contact with an emergency manager in a way the raw percentage does
not: *"it warned while the Trinity was a foot under moderate flood stage"* is a
defensible miss. **Quote §5c's decomposition alongside the FAR, never the FAR
alone** — and never the reverse either, because the near-miss framing is only
honest while the `quiet` column stays near zero.

### Where the fabrications actually live

The `quiet` alerts — 15% of all-gauge false alarms at T+1h — are concentrated
almost entirely in estimated-threshold gauges, and overwhelmingly in one:

**Alligator Ck at TX 105, Conroe (08067656) produced 83 of the 110 statewide
unsupported alerts at T+1h — 75% of them, from one gauge.** It is
`calibrated_recent`, the weakest threshold category. Its four flood stages are
packed into a **2.76 ft band** (action 167.23, major 169.99) sitting 2.83 ft
above a creek whose middle 99% of readings span 0.76 ft. It observed NONE for
17,471 of 17,485 test hours. The stages are essentially noise thresholds, and
the model crosses them on noise.

**A stage-band width screen looked like the obvious fix and it is not.**
71 of 792 gauges have an action→major span under 3 ft and 65 of those are
estimated, so screening on width is tempting — Stoneledge Div nr Manchaca
spans 0.12 ft between action and major. Tested against the cached episodes it
is a bad trade: a `span < 3 ft` screen removes 89.1% of unsupported alerts but
also **23.6% of all real flood episodes**, and it catches six official gauges,
two of which have real events. A narrow band means the river's range is
compressed, not that its thresholds are meaningless.

What actually distinguishes the bad gauges is **headroom** — how far the action
stage sits above anything the river ever does, measured in river-widths:
`(action_stage − median height) / (p99 − p1 of height)`. Alligator Ck scores
3.74: its action stage is nearly four full operating ranges above the creek's
median. Screening on that is a far better trade:

| Screen | Gauges | Unsupported alerts removed | **Real events lost** |
|---|---|---|---|
| span < 3 ft | 64 | 89.1% | **23.6%** |
| headroom > 3 river-widths | 161 | 75.5% | 4.1% |
| <0.1% of record above action, estimated only | 132 | 77.3% | **2.7%** |

But the honest headline is smaller than any screen: **Alligator Ck alone is 83
of the 110 unsupported alerts (75.5%), and it has 4 real events out of 1,316
statewide (0.3%).** There is no class to screen so much as one station to fix.
Suppressing or re-deriving that single gauge buys three quarters of the
available improvement at a cost of 0.3% of real episodes, and needs no
threshold rebuild.

Note that all three of these *suppress*, which runs against this project's
standing preference that under-warning is the worse failure. The defensible
default is to mark these gauges unreliable (`threshold_confidence`) and let the
UI de-emphasise them, rather than silently dropping their alerts. Actually
fixing the thresholds is a `scripts/11` change and costs a dataset rebuild plus
a retrain (~16 h), which is why it has not been done here.

### Caveats

- **County POD is lenient.** A county alert is a hit if it overlaps any county
  event, so one gauge alerting falsely while a *different* gauge in the county
  floods scores as a hit. The county was correctly told something was
  happening; the wrong gauge was named. County POD therefore reads better than
  per-gauge POD by construction, and per-gauge §5b is the stricter number.
- **Dallas's POD rests on 9 events** over 2.6 years. The FAR (n=37 alerts) is
  adequately sampled; the POD is not, and the T+6h 1-of-9 could move a lot on
  another wet year. The FAR is the load-bearing Dallas number here.
- **The near-miss decomposition uses the same estimated thresholds it is
  judging.** At official gauges "MODERATE" is an NWS-designated stage and the
  near-miss reading is solid; at estimated gauges the whole ladder is a guess,
  which is part of why `quiet` is 15% there and 0% at official gauges.
- **797 of 800 gauges**; three have no county code and are absent from §5c
  (they are present in §5b, which is why official false-alert counts differ by
  three between the sections).

---

## 5d. Why Dallas fails at six hours — and why that is not a model defect

§5c reported that Dallas County's official gauges catch 9 of 9 real HIGH+
episodes at T+1h and 1 of 9 at T+6h, and called the 6-hour horizon unusable
there. That reads like the model is broken in the one county this project cares
most about. `scripts/31` says it is not, and the distinction matters enormously
for what can honestly be claimed.

### Dallas's rivers arrive too fast to forecast from a gauge

For every upcrossing of HIGH at an official-stage gauge, measure back to the
last hour the river was below action stage. That gap is how much warning the
gauge itself could possibly give:

| Group | Gauges | Onsets | Median rise | Onsets arriving <6h | <3h |
|---|---|---|---|---|---|
| All official | 108 | 282 | 10.0 h | 29.8% | 11.3% |
| **Dallas County** | 2 | 9 | **2.0 h** | **88.9%** | **55.6%** |
| Rest of state | 106 | 273 | 10.0 h | 27.8% | 9.9% |

**Dallas's official gauges go from quiet to HIGH in a median of two hours,
against ten hours statewide.** Six hours before those episodes the river had
not started rising. The model's inputs are 48 hours of gauge height, upstream
gauges, and *observed* precipitation — none of which can anticipate a rise that
has not begun. A 6-hour forecast there is not a harder regression problem; it
is a different problem, and it needs forecast rainfall (QPF), which this system
does not ingest.

Eight of Dallas's nine onsets are one gauge: **White Rk Ck at Greenville Ave,
where 100% of HIGH onsets arrive within 6 hours of the creek being below action
stage, at a median of 2.0 h.** It is a flashy urban creek, which is exactly the
kind of watershed that kills people in Texas and exactly the kind a gauge-based
forecast serves worst.

### The explanation was tested, not asserted

If rise time is really the cause, gauges that rise fast should lose far more
detection with horizon than gauges that rise slowly. Splitting the official
gauges that have repeat events:

| Group | Gauges | POD T+1h | POD T+6h | Drop |
|---|---|---|---|---|
| Fast (median rise ≤ 6 h) | 16 | 0.988 | 0.520 | **0.468** |
| Slow (median rise > 6 h) | 46 | 1.000 | 0.947 | **0.053** |

**Fast gauges lose nine times as much detection as slow ones**, and
correlation(median rise time, POD drop) is −0.386 — slower rivers lose less,
the direction the explanation predicts. At T+1h both groups are essentially
perfect (0.988 / 1.000), so this is not a model that is simply worse at fast
gauges; it is a model that runs out of physical signal exactly where the
physics says it should.

### What this changes

**The 6-hour horizon is sound for most of the network and structurally
impossible for a small, identifiable part of it.** Only 5 of 108 official
gauges with repeat events have ≥75% of their onsets arriving inside 6 hours:
White Rk Ck (Dallas), Nelson Ck nr Huntsville, Llano Rv at Llano, Leon Rv at
Gatesville, Old Brazos Rv nr Freeport. Dallas's problem is that one of those
five is the county's dominant flood gauge.

Three consequences:

1. **The pitch can keep its 6-hour claim, with a named exception.** "Six hours
   at 0.95 detection on rivers that rise slowly; on flashy urban creeks like
   White Rock we are a 1-2 hour system, because that is all the creek gives
   anyone" is both true and more credible than a flat six-hour promise.
2. **Horizon should be a per-gauge property in the UI**, not a global slider
   position. `scripts/31` already emits the per-gauge rise-time distribution
   needed to cap or annotate it, and showing a confident 6-hour severity at
   White Rock Creek is the single most misleading thing this dashboard
   currently does.
3. **QPF is the unlock, not a better model.** More XGBoost will not recover
   detection that is not in the inputs. Ingesting forecast rainfall — NWS
   HRRR/QPF — is the only route to genuine 6-hour lead at flashy gauges, and
   it is a data-source project rather than a modelling one.

### Shipped 2026-09-21

This is no longer just a finding. `scripts/32` profiles every gauge's rise
times **on pre-cutoff data only** and writes
`data/raw/gauge_horizon_reliability.csv`, which the API loads and applies:

- Every hourly forecast carries a `horizon_reliability` block — `OK` /
  `LIMITED` / `UNKNOWN` plus `lead_frac`, the share of that gauge's past
  floods that gave at least this much warning.
- `LIMITED` **caps `confidence_pct`**, scaled by how little warning the gauge
  actually gives (`lead_frac` 0.00 → 30%, 0.49 → ~69%). It composes with the
  data-quality ceiling; the tighter limit wins.
- `UNKNOWN` (fewer than 3 past floods to profile) caps nothing. Degrading
  confidence to signal ignorance would be its own dishonesty.
- The response carries `max_reliable_horizon_h`, and the block is duplicated
  **inside** `emergency_services_payload` for the same reason `data_quality`
  is: a CAD/EOC ingests that object and nothing around it.
- The dashboard marks capped hours and explains the limit in plain language.

**The intervention is proportionate**, which is the test of whether a
correction like this is honest or just defensive:

| Horizon | Gauges capped (of 316 profiled) | Official among them |
|---|---|---|
| T+1h | 0 (0%) | 0 |
| T+3h | 51 (16%) | 11 |
| T+5h | 94 (30%) | 23 |
| T+6h | 117 (37%) | 28 |

Nothing is capped at T+1h — the system was never over-claiming there. 370 of
686 gauges have too little flood history to profile and are untouched.

**Validated out of sample.** The profile is built only from pre-cutoff data
and never sees a post-cutoff flood, yet it predicts which gauges failed in the
test period: gauges it flags fell from 0.911 detection at T+1h to 0.426 at
T+6h, while gauges it clears fell 0.989 → 0.949. The flagged set lost **0.444
more detection**. A per-gauge honesty signal that generalises is worth more
than a global caveat in a document nobody reads at 3 a.m.

### Caveats

- **Dallas rests on 9 onsets across 2 gauges.** The mechanism test (16 fast vs
  46 slow gauges, statewide) is the load-bearing evidence; the Dallas row is an
  instance of it, not independent proof.
- **Only 108 of 366 official gauges** had any HIGH onset in the 2.6-year test
  period with a measurable preceding quiet period, so this describes gauges
  that actually flooded recently.
- **Rise time is measured on observed height at hourly resolution**, so 2.0 h
  is two samples and the true rise may be faster than the data can show. That
  makes the constraint tighter, not looser.

---

## 5e. Replaying three real floods through the actual alerting pipeline

`docs/alerting.md` admits the dispatcher "has never run through a live Texas
flood event." `scripts/34` is the closest available substitute: it replays the
three named events through the *real* pipeline — same model, same shipped
`max(classifier, threshold)` severity, and the episode state machine imported
from `scripts/33` rather than reimplemented — and prints the pager traffic.

**These events are in-sample** (v5 cutoff 2023-11-17), so the lead times are
optimistic. What is *not* compromised by that is the **alert behaviour**: how
many messages an operator receives, and in what order. That is the finding
here. For accuracy on unseen time, use `scripts/45`/`57` and `scripts/47 --combined`.

### The anti-fatigue design holds

| Event | Polls (15 min) | Messages | Lead vs. HIGH onset |
|---|---|---|---|
| Memorial Day 2015 — Blanco R. at Wimberley | 228 | **1** | **0.0 h** |
| Halloween 2013 — Onion Ck nr Driftwood | 484 | **3** | 1.0 h |
| Hurricane Harvey 2017 — Buffalo Bayou | 668 | **10** | 27.0 h |

**14 messages across 1,380 polls — 1.0%.** Harvey is the case that matters:
a multi-day catastrophe generated ten messages (one NEW, one ESCALATION to
CRITICAL, eight six-hourly reminders) rather than 668. That is the episode
design working on a real event rather than in a unit test.

### Re-run on v7 with the shipped gates (2026-10-06)

The table above is v5 with no confidence floor — the dispatcher's 25% floor
and the one-hour confirmation of new long-horizon calls (§5l) were never in
the replay until now. `scripts/34` now applies both, using the dispatcher's
own functions and the API's own calibrated confidence.

| Event | v5, ungated | v7, ungated | **v7, as shipped** |
|---|---|---|---|
| Memorial Day 2015 — Wimberley | 1 msg, 0.0 h | 1 msg, 2.0 h | **1 msg, 2.0 h** |
| Halloween 2013 — Onion Ck | 3 msgs, 1.0 h | 4 msgs, 3.0 h | **3 msgs, 3.0 h** |
| Harvey 2017 — Buffalo Bayou | 10 msgs, 27.0 h | 9 msgs, 19.0 h | **8 msgs, 15.0 h** |

- **The confirmation rule never delayed a real flood** (0 polls held on any
  of the three). Real floods trigger at short horizons or at CRITICAL, both
  of which it exempts by design; what it removes is long-horizon flicker.
- **The confidence floor has a measurable cost:** it held Harvey's first
  page back four hours (19 → 15 h) — honest confidence on an early
  long-horizon HIGH is low, and the floor is doing what it is for.
- **v7 warns for Wimberley two hours before onset where v5 gave zero** —
  but this is in-sample, and two hours on a river that rises in ninety
  minutes is the edge of what any gauge-based system can do. The paragraph
  below still stands.
- **v7 warns for Harvey later than v5 did** (19 h vs 27 h ungated). Not every
  event moved the same way, and this one moved the wrong way.

### The result that must not be buried

**On the Blanco River at Wimberley — the deadliest event of the three — this
system would have sent exactly one alert, at the same hour the river reached
HIGH. Zero hours of warning.**

The Memorial Day 2015 flood killed people at Wimberley. The river went from a
5.0 ft baseline to a 40.2 ft peak, and crested **two hours** after first
reaching HIGH. An operator would have received a CRITICAL page at the moment
the flood arrived, which is a notification, not a warning.

This is not a surprise and it is not a bug — it is §5d's mechanism showing up
in the most consequential possible place. Rise time predicts lead time almost
exactly across the three:

| Gauge | Median rise to HIGH | Lead delivered |
|---|---|---|
| Blanco R. at Wimberley | **1.5 h** | 0.0 h |
| Onion Ck nr Driftwood | 3.0 h | 1.0 h |
| Buffalo Bayou, Houston | 5.0 h | 27.0 h |

A river that goes from below action stage to major flooding in ninety minutes
cannot be forecast six hours ahead from its own level history, and the Blanco
at Wimberley is that river. **No amount of model improvement fixes this
one** — the signal is not in the inputs. Forecast rainfall is (§5d).

### The horizon-reliability feature could not warn about Wimberley — now it can

As first shipped, the per-gauge horizon caps would **not** have flagged the
Blanco. It has only **2** HIGH onsets in its pre-cutoff record, below the
3-onset minimum, so it reported `UNKNOWN` and capped nothing: the gauge with
the worst lead time in this project was one the profile declined to judge. That
is the wrong way round, because rarity correlates with catastrophe.

Fixed 2026-09-22 with a spatial fallback. How fast a river rises is largely a
basin property — drainage area, slope, soil, urbanisation — and neighbouring
gauges share most of it, so an under-sampled gauge borrows the median profile
of the nearest well-sampled ones (≤120 km, up to 5 gauges, minimum 3).

**Borrowed profiles predict as well as own-record ones**, which is the test
that matters and is run out-of-sample against post-cutoff detection:

| Profile source | Gauges | POD T+1h | POD T+6h | Drop |
|---|---|---|---|---|
| says 6h is fine | 179 | 0.977 | 0.878 | 0.099 |
| flagged, from own record | 65 | 0.911 | 0.426 | **0.484** |
| flagged, from neighbours | 47 | 0.948 | 0.423 | **0.525** |

Coverage goes from 316 profiled gauges to **640 of 686**, and the Blanco now
reports `max_reliable_horizon = 2` — T+1h `OK`, T+3h and T+6h `LIMITED` with
confidence capped to 56.7% and 30%. The API marks these `profile_source:
neighbours` and says so in the note, so nobody reads a neighbour's record as
this gauge's own. 46 gauges still have neither their own record nor usable
neighbours and remain `UNKNOWN`, capping nothing.

**This does not give Wimberley any warning time.** It gives the operator an
honest statement that there isn't any, which is the most this layer can do.

### An incidental finding: the shipped rule warns much earlier than the classifier

`scripts/18` reports Harvey at **0.0 h** lead; this replay reports **27.0 h**.
Both are correct and the difference is the severity rule. Script 18 measures
the classifier alone; this measures `max(classifier, threshold-derived)`, which
is what the API actually serves. On Harvey the escalation rule opened an alert
episode 27 hours before the river reached HIGH, and that episode stayed open
into the real flood.

That is a strong argument for the reconciliation rule on slow-onset events,
and it is the same trade §5b priced at +8.2 pp POD for +4.0 pp FAR at T+1h.
It changes nothing at Wimberley, where the water simply arrives too fast.

---

## 5f. A rainfall watch layer, and why it does not ship

§5e's Wimberley result — one alert, at the hour the river reached HIGH, zero
hours of warning — has only one available answer. The gauge cannot see a flood
that has not started, but **rain precedes runoff**, so a rainfall layer can in
principle fire before the river moves. §5d said the unlock was forecast
rainfall; this is the attempt.

Adding QPF as a *model feature* is blocked: that needs a historical QPF archive
to train against, and api.weather.gov serves only current forecasts. So
`scripts/35` builds it as an independent layer instead — per gauge, on
pre-cutoff data only, the antecedent-rainfall threshold that best predicts
"reaches HIGH within 12 hours", then measured on the unseen tail.

**It does not work well enough to ship, and is not wired into the API.**

### What it buys, and what it costs

Measured on post-cutoff data using **observed** rainfall — i.e. assuming a
perfect forecast, so an upper bound on anything QPF could achieve:

| | All scorable (76) | Official stages (28) |
|---|---|---|
| Median POD (flood onsets caught) | 0.667 | **0.794** |
| Median watch false alarm rate | 0.913 | 0.938 |
| Median watches per gauge-year | 7.6 | 8.4 |
| **Median lead time** | 8.0 h | **12.0 h** |

**The signal is real.** Twelve hours of median lead at 79% detection, on
gauges where the model itself offers between zero and six, is not nothing —
the rainfall-to-flood relationship is genuinely there.

### Why it still fails

**The alert budget does not survive the split.** Thresholds were fitted to
spend at most 6 watch episodes per gauge-year on the training period. On the
test period **67% of gauges exceeded that budget, by a median factor of 1.88
and up to 8×** — White Rk Ck was fitted at ≤6/yr and measured at 48.9/yr. A
watch layer whose alert volume cannot be predicted within an order of
magnitude cannot be handed to an emergency manager.

Only **3 of 735 gauges** clear a usable bar (POD ≥ 0.8, ≤6 watches/yr, ≥6 h
lead). And it fails completely on the gauge it was written for: the Blanco at
Wimberley has too few pre-cutoff onsets to fit a threshold at all, so the
flashiest, deadliest gauge in this project gets nothing from the layer built
to rescue it.

### The diagnosis is spatial, and it points somewhere specific

The precipitation this project has is **ASOS point observations**, mapped to
each gauge by nearest neighbour: median 17 km away, 29% beyond 25 km, some
beyond 100 km. Texas flash floods come from convective cells of roughly that
same scale. An airport rain gauge 17 km from the basin frequently measures a
different storm — and even when it measures the right one, a point total is
not a basin-average depth over the contributing area.

That is a physical limitation, not a tuning problem, and no amount of
threshold fitting fixes it. **The finding is therefore an argument with a
number attached: gridded basin rainfall is the prerequisite.** MRMS QPE
(radar-derived observed rainfall, ~1 km grid) for the antecedent side, HRRR
QPF for the forecast side. The 12-hour lead at 79% detection visible even
through a 17 km spatial error is the reason to expect that investment to pay.

**Tested 2026-10-12 (§5r), and it does not pay.** Basin-average rainfall at
1 km, observed and as a perfect six-hour forecast, warns no more floods at a
matched false alarm rate; the "12 h at 79%" here was bought at a 94% watch
false alarm rate, and a perfect basin total does not change that arithmetic.

Until then the honest position is unchanged from §5e: on flash-prone gauges
this system reports a flood at the moment it arrives, and says so.

---

## 5g. The model has almost no rainfall data, and was told otherwise

§5f's rainfall watch failed badly enough to be worth asking *why*. The answer
is not the method. **The precipitation features this project trains on are
largely absent, and for a substantial slice of the record they are fabricated
zeros labelled as valid observations.**

### What the model was told, against what fell

`scripts/36 --compare-aorc` checks the three events this project validates
against, using NOAA's AORC reanalysis (1 km hourly, 1979–present) as ground
truth:

| Event | Rain that actually fell | Rain in the training data | |
|---|---|---|---|
| Memorial Day 2015 — Blanco R. Wimberley | **6.54 in** | 0.00 in | flagged as valid data |
| Halloween 2013 — Onion Ck Driftwood | **5.84 in** | 0.00 in | flagged as valid data |
| Hurricane Harvey 2017 — Buffalo Bayou | **40.62 in** | 0.00 in | honestly unflagged |

Forty inches of rain recorded as none. Every one of these is an event this
project cites as validation.

### Two separate problems

**1. The ASOS archive begins 2016-05-02; the gauge record begins 2007.**
`scripts/15` is written to fetch 25 years and the downloaded parquets all start
within days of each other in May 2016 — 171 of the 270 mapped stations record
their first rainfall that year. That cliff is the download window, not the
weather. Roughly 45% of the training period has no rainfall observations at
all. Whether IEM actually serves the older data is unresolved: it returned
`503 server over capacity` and then `429 too many requests` when probed, and
hammering a free public service to find out is not acceptable.

**2. Missing rainfall is encoded as zero rainfall, and flagged as real.**
`scripts/12` built the block as:

```python
if precip_window is not None and len(precip_window) >= LOOKBACK_HOURS:
    pw = np.nan_to_num(precip_window, nan=0.0)      # missing -> 0.0 rain
    ...
    feats["has_precip_data"] = 1.0                  # ...and call it observed
```

A station with an ASOS mapping gets `has_precip_data = 1` and eight
precipitation features reading exactly 0.0 for every hour before its archive
begins. **10.3 million rows — 13.2% of the dataset — carry that signature**,
and nothing in the row distinguishes "it did not rain" from "nobody was
looking."

To be fair to the code, it gets the larger case right: the 465 stations
(63%, 49.8M rows) with no ASOS mapping at all are honestly flagged `0`, and a
model can learn to ignore their precipitation block. Harvey falls in that
honest category. The defect is narrower and sits in the mapped stations before
their archive starts — which is precisely where Wimberley 2015 and Onion Creek
2013 sit.

### What this means for everything upstream of it

- **§5f's negative result is now better explained.** The rainfall watch was
  fitted on a feature that is empty for 45% of the record and silently zero
  elsewhere. Its failure says much less about rainfall-based warning than it
  first appeared to.
- **Published model metrics are unaffected in validity but not in
  interpretation.** The backtests are honest measurements of *this* model.
  They are measurements of a model that effectively does not have rainfall as
  an input, which is a different claim from "rainfall does not help."
- **The 2013 and 2015 event backtests are weaker than they looked.** The model
  predicted those floods from gauge dynamics alone, with its rainfall channel
  reading zero. That is arguably impressive; it is certainly not the system
  described in §6 of the README.

### The fix, and its cost

`scripts/12` now computes `has_precip_data` as the **fraction of the lookback
window actually observed** rather than a flat 1.0. That is honest, strictly
more informative, and takes effect only on a dataset rebuild — v5 was trained
on the old flag.

The real fix is better data, and the path is now evidenced rather than assumed:
**AORC covers 1979–present at 1 km and correctly reports all three events.**
Point extraction is fast (0.7 s for a 5-day window). The obstacle is volume —
Texas-wide hourly extraction is on the order of 10 GB per year over the
network, so ~200 GB for the full record, which is a data-engineering project
rather than an afternoon. Doing it would give the model nine additional years
of rainfall *and* replace a point observation a median of 17 km away with
gridded rainfall over the basin — the two failures §5f identified, fixed
together.

---

## 5h. Gridded rainfall does not improve the forecast — and that is good news

§5g found the rainfall channel was effectively empty and fixed the data.
`scripts/37` then pulled NOAA AORC: 1 km gridded hourly rainfall covering the
entire gauge record, correctly reporting the floods where ASOS reported zero.
The obvious next step was a rebuild and retrain, at about fifteen hours.

`scripts/39` asked first, on a subset, in about twenty minutes. Controlled
ablation: same 90 stations, same 900k rows, same chronological split at the v5
cutoff, same hyperparameters. The only difference is whether the eight
precipitation features carry the ASOS values the model trains on today or AORC
gridded rainfall. Each arm runs under three seeds, because a difference is only
believable if it exceeds the same arm's own seed-to-seed variation.

| Horizon | Class | n | ASOS f1 | AORC f1 | Δ | noise floor | verdict |
|---|---|---|---|---|---|---|---|
| T+1h | HIGH | 11,154 | 0.911 | 0.916 | +0.005 | 0.015 | within noise |
| T+1h | CRITICAL | 3,108 | 0.812 | 0.804 | −0.008 | 0.040 | within noise |
| T+6h | HIGH | 12,028 | 0.881 | 0.886 | +0.005 | 0.017 | within noise |
| T+6h | CRITICAL | 3,126 | 0.685 | 0.699 | +0.014 | 0.021 | within noise |

**Every difference is smaller than the noise floor.** Three of the four lean
positive, and the largest (+0.014 on CRITICAL at T+6h) is the one where
rainfall *should* help most — but at a 0.021 spread it is not evidence.

### Why this is reassuring rather than disappointing

The natural reading of §5g was that the model is crippled: it has been
forecasting floods with its rainfall channel reading zero. This says otherwise.
**The information rainfall would provide is already reaching the model through
another door** — upstream gauge levels. A river's level at an upstream station
is an integral of rain that has already fallen over the contributing basin,
measured directly rather than inferred, and the model has three upstream gauges
per station.

So the standing metrics are not hiding a missing input. They measure a model
that gets basin rainfall in the form that matters, and adding a point rainfall
observation on top adds nothing detectable.

### What this does and does not settle

- **The retrain is not justified.** Fifteen hours of rebuild and training, for
  an effect this ablation is powered to detect and does not see. Not done.
- **It does not vindicate the old data.** The §5g bugs were real and are fixed
  (`scripts/12` now records observed *fraction*, and `resample(...).sum(min_count=1)`
  stops gaps becoming zero rain). A future rebuild inherits honest features.
- **It tests point rainfall, not basin rainfall.** AORC was sampled at each
  gauge's own coordinates. A flood is driven by rain over the contributing
  area, and rain at the outlet is the wrong quantity — which is very likely
  *why* upstream levels beat it. Basin-average rainfall is the physically
  correct feature and remains untested.
- **It says nothing about forecast rainfall.** Everything here is observed
  rain, which cannot extend lead time past the moment rain falls. §5e's
  Wimberley problem — a river that rises in ninety minutes — needs QPF, not
  better observations of the past.

### Method note worth keeping

The first version of this ablation reported a −0.062 CRITICAL delta and I
nearly wrote it up as a negative result. It rested on **79 test cases**. The
seeded version, with 3,126, shows the honest answer is a flat zero. An
ablation without a measured noise floor is a random number generator with a
table around it.

It also OOM-killed this machine once, by applying its row cap *after*
concatenating 110 stations — CLAUDE.md gotcha #2, in new clothes. Subsampling
per station on load brought peak RSS to 2.35 GB.

---

## 5i. Comparing two models after the labels move, and what it exposed

The September 2026 flood-stage rebuild (§5j) changed the severity labels at
434 estimated-threshold gauges. That makes the obvious comparison invalid:
v5's published backtest and v6's are scored against **different ground
truths**, so their difference measures the labels, not the models.

`scripts/20` therefore grew a `--model` flag, and both bundles were scored on
the same current dataset. `scripts/41` prints the difference, split by
threshold source, because the split is the whole point — official NWS stages
did not move, so those rows are a clean like-for-like test of the model
itself, while the calibrated rows are scored against labels that deliberately
changed and cannot settle anything on their own.

### Official-stage gauges — the fair comparison

| Horizon | Class | n | v5 | v6 | Δ |
|---|---|---|---|---|---|
| T+1h | HIGH | 29,832 | 0.8662 | 0.8722 | +0.006 |
| T+1h | CRITICAL | 7,958 | 0.8512 | 0.8396 | **−0.012** |
| T+3h | HIGH | 29,789 | 0.8477 | 0.8571 | +0.009 |
| T+6h | HIGH | 29,691 | 0.8233 | 0.8268 | +0.004 |
| T+6h | CRITICAL | 7,986 | 0.8211 | 0.8046 | **−0.017** |

The HIGH gains sit inside the noise floor. The two CRITICAL losses do not.
Decomposed, the cause is specific: **precision fell and recall did not move**
— 0.894 → 0.869 at T+1h, 0.881 → 0.853 at T+6h, with recall flat to +0.001.
v6 calls CRITICAL slightly more often at official gauges and is slightly more
often wrong when it does.

On estimated gauges v6 is far ahead (+0.18 to +0.22 F1), but that is close to
circular: v6 was trained on those labels and v5 was not. What it does
establish is the cost of the alternative — pairing v5's classifier with the
new, better-grounded thresholds would run it at HIGH F1 0.48 where v6 gets
0.68, because v5 learned a ladder that no longer exists.

### The regression led somewhere more useful

Looking for the cause turned up something the documentation had been wrong
about for the life of the project. This file claimed the training used
"inverse-frequency class weights". **It never did.** `scripts/13` ran
`cls.fit(Xtr, ytr_s)` with no `sample_weight` at all.

That is not a cosmetic error. CRITICAL is about 0.4% of rows, so an
unweighted multiclass fit optimises a log-loss dominated by the 99% of hours
in which nothing is happening. Measured on official gauges alone
(`scripts/42`, 90 stations, 1.08M rows, two seeds):

| | CRITICAL precision | CRITICAL recall |
|---|---|---|
| T+1h | 0.980 | 0.687 |
| T+6h | 0.969 | **0.552** |

The model almost never says CRITICAL and is nearly always right when it does.
For a system whose stated principle is that over-warning is recoverable and
under-warning is not, that is backwards: it means **missing 45% of the most
severe events six hours out** to protect a precision nobody asked for.

### Weighting buys recall at no cost in precision

Four schemes, same rows, only the weights differing:

| Scheme | T+1h CRIT F1 | T+6h CRIT F1 | T+1h HIGH F1 |
|---|---|---|---|
| none (shipped through v6) | 0.8074 | 0.7028 | 0.8962 |
| **inverse frequency** | **0.8393** | **0.7456** | **0.9074** |
| sqrt-inverse | 0.8309 | 0.7344 | 0.9002 |
| inverse, capped at 50× | 0.8393 | 0.7456 | 0.9074 |

Precision holds while recall moves: CRITICAL 0.687 → 0.733 at T+1h and
0.552 → 0.606 at T+6h. That is the unusual case where there is no trade to
argue about. sqrt-inverse is a weaker version of the same effect, and a 50×
cap never binds at these frequencies, so plain inverse frequency is the
choice.

The T+1h deltas clear the seed-to-seed spread. The T+6h CRITICAL delta
(+0.043) sits right at its edge (0.043), so on its own it would be "no
evidence" — but the direction is consistent across all four measurements and
the mechanism is coherent rather than a coin flip.

### What this means for the retrain

The expected +0.032 and +0.043 on official CRITICAL F1 are larger than the
−0.012 and −0.017 v6 gave up. So the honest sequence is:

1. The stage rebuild improved the **thresholds**, measured against real NWS
   stages, and that stands on its own (§5j).
2. It did **not** improve the model, and cost a little official CRITICAL
   precision. v6 alone was not worth shipping on its metrics.
3. Chasing that regression found a real defect that predates all of it, and
   fixing it should buy back more than was lost — on the class that matters
   most, in the direction that matters most.

A retrain with weights enabled is under way. Until its numbers are in, no
claim here about v7 is settled.

---

## 5k. v7: the weighted retrain, and what "unseen" had been meaning

v7 is v6's dataset and features with inverse-frequency class weights on the
severity classifier — nothing else changed (height MAE is identical to v6 to
four decimals, as it should be: the regressors are untouched).

### On scripts/20, the gain was too large to believe

Scored the usual way (`scripts/20` + `41`, same dataset), v7 beat v6 on every
decided comparison, and by a lot on official gauges: HIGH F1 +0.054 and
CRITICAL +0.067 at T+1h. That was two to five times what the controlled
ablation (`scripts/42`) predicted, which is what an artefact would look like,
and there was a specific candidate. Script 20's "unseen" rows are the hours
training's 8% subsample skipped — mostly an hour away from a training hour at
the same gauge. Rare-class weighting makes a model fit flood hours 50-250×
harder, so it could score better on their unsampled neighbours without
forecasting any better.

### On genuinely unseen time, the gain is larger, not smaller

`scripts/45` scores both bundles only after the training cutoff and puts a
95% interval on the difference by resampling whole stations (hours at one
gauge are not independent; a row bootstrap would be several times too
narrow). Official-stage gauges, 331 stations:

| Horizon | Class | v6 | v7 | Δ | 95% CI | Precision | Recall |
|---|---|---|---|---|---|---|---|
| T+1h | HIGH | 0.771 | **0.873** | +0.102 | [+0.073, +0.126] | 0.779 → 0.845 | 0.764 → 0.902 |
| T+1h | CRITICAL | 0.614 | **0.809** | +0.195 | [+0.078, +0.326] | 0.687 → 0.794 | 0.555 → 0.825 |
| T+3h | HIGH | 0.755 | 0.845 | +0.089 | [+0.057, +0.121] | 0.751 → 0.808 | 0.760 → 0.884 |
| T+3h | CRITICAL | 0.599 | 0.763 | +0.163 | [+0.076, +0.280] | 0.682 → 0.836 | 0.534 → 0.702 |
| T+6h | HIGH | 0.705 | 0.798 | +0.092 | [+0.057, +0.129] | 0.713 → 0.756 | 0.697 → 0.844 |
| T+6h | CRITICAL | 0.555 | 0.675 | +0.120 | [+0.028, +0.226] | 0.667 → 0.765 | 0.476 → 0.603 |

Every interval excludes zero, at estimated gauges too (HIGH +0.08 to +0.19).
Precision rose with recall at every row — the weighting is not buying
detection with false alarms at the hourly level. The artefact hypothesis was
tested and is rejected. **v7 ships.**

### What this exposed about every number quoted so far

The same table puts v7's T+1h official CRITICAL F1 at **0.809** on unseen
time and **0.906** on `scripts/20`. That gap is not v7's — it is the
row-neighbour effect, and it has been in every severity number this project
has published, including v5's headline 0.851. Script 20 measures how well the
model interpolates between hours it was trained beside; the chronological
holdout measures forecasting. **From here on, the number to quote is
`scripts/45`'s, and `scripts/20`'s are for comparing two bundles on the same
footing, not for describing performance.** The scorecard is updated to the
holdout figures.

### The cost, which only shows up at the episode level

Hourly precision rose, but episodes are what an operator receives
(`scripts/28`, shipped rule, official gauges, post-cutoff — labels at these
gauges did not change between v5 and v7, so this is like-for-like):

| | v5 FAR | v7 FAR | v5 POD | v7 POD | v5 alerts/gauge-yr | v7 |
|---|---|---|---|---|---|---|
| T+1h | 36.6% | **32.5%** | 0.978 | **0.994** | 0.59 | **0.53** |
| T+3h | 46.5% | 51.0% | 0.927 | 0.965 | 0.69 | 0.73 |
| T+6h | 52.3% | **64.2%** | 0.861 | 0.896 | 0.80 | **1.00** |

At T+1h v7 is better on every axis at once. At T+6h it buys 3.5 points of
detection for 25% more alerts and 52% more false ones — short episodes
(median 4 h) where the weighted classifier briefly tips into HIGH. That is the
same weighting, viewed where it costs: a classifier pushed toward the rare
class flickers into it more at the horizon where it is least sure.

### The confidence score had been inflated too

Weighting a class by w multiplies the probability the model puts on it by
roughly w, and `confidence_pct` is read straight off those probabilities.
Measured on unseen time (`scripts/46`), v7 stated 0.82 on HIGH+ calls that
were right 0.73 of the time at T+1h. A per-horizon prior-shift correction —
fitted on the first half of the post-cutoff period, scored on the second —
brings stated confidence back in line; the call itself is unchanged, so the
recall above is kept. Details and the residual in §5m.


## 5l. NWS's own false alarm rate, measured on the model's footing

Every comparative claim about over-warning was blocked on this (§7 item 1).
`scripts/44` measures it for the river Flood Warning (FL.W), the NWS product
that is actually comparable: it is issued for a specific forecast point, and
its H-VTEC line says which category NWS expects that point to reach.

| this model | NWS |
|---|---|
| HIGH+ alert episode: "moderate stage or worse" | FL.W while its H-VTEC severity is 2 or 3: the same claim |
| — | any FL.W, against observed minor flooding: the warning's own claim |

**Footing.** Same 336 official-stage gauges (every `nws`-source gauge NWS maps
to a USGS site), the same post-cutoff window (2023-11-17 → 2026-07-03, 874
gauge-years), the same flood stages, and the same hourly gauge series the
model's labels are built from.

**Why product text and not IEM's summary table.** The table carries one
severity per event, and it is not the maximum. Fort Worth's event 112 of 2024
at CART2 was issued *minor*, upgraded to *moderate* four hours later, and
eased back; the table says minor. **152 of 1,003 warnings were upgraded to
moderate+ after issuance** and would have been mis-scored. Every FLW/FLS
product is parsed instead, pairing each segment's P-VTEC (the event) with its
H-VTEC (the point and the category forecast at that moment). The parse was
checked against IEM's independent event table and matches it: Fort Worth
346/346 events, Austin/San Antonio 65/65, Houston 187/187, Shreveport 415/414
(one event spanning New Year, which the parser splits). Brownsville and El
Paso issued no river Flood Warnings in the window — confirmed against the
same table, not a parsing gap.

### Result

| | NWS moderate+ FL.W | NWS any FL.W |
|---|---|---|
| warnings | 277 | 1,006 |
| **false alarm rate** | **26.7%** (74) | 29.5% (297) |
| … re-checked on 15-min readings | 26.0% | 28.5% |
| warnings per gauge-year | 0.32 (0.09 false) | 1.15 (0.34 false) |
| observed floods warned for | 243 of 304 (POD 0.80) | 744 of 994 (POD 0.75) |
| … with the warning out *before* onset | 0.67 | 0.57 |
| median lead, from the warning saying so to onset | **11.8 h** | 6.8 h |

Checks that came back clean, and are worth stating because each could have
quietly favoured one side:

- **Hourly means do not penalise NWS.** An hourly mean clips short crests,
  which would count some correct warnings as false. Every hourly miss was
  re-checked against USGS instantaneous readings: 2 of 74 moderate false
  alarms flip. The hourly series is a fair ground truth here.
- **The matching tolerance barely matters** (26.7% at ±1 h, 26.4% at ±24 h),
  because NWS warnings run for days and a real crest anywhere in them counts.
  This cuts the other way for the model, whose episodes are hours long — see
  the caveat below.
- **Gauge outages were not scored as NWS errors.** A warning with no gauge
  reading anywhere in its window is excluded as unverifiable (2 of 1,006),
  as the model is never scored on hours without data.
- **NWS's false warnings are near-misses too**, as the model's are (§5c): of
  72 false moderate warnings, the median river fell 1.52 ft short, 27 were
  within a foot, and 43 reached minor flooding — one class below.

### Against the model, on the same gauges and through the real gates

`scripts/47` scores the model on exactly the 336 gauges above, over the same
window, as the dispatcher would actually page: shipped severity, the API's
own confidence formula, the 25% confidence floor (never applied to
CRITICAL), and — from v7 — a new HIGH at 4 h or more must persist for an
hour before it pages. Each horizon is a separate stream: "T+6h" is the alert
an operator would get if the dispatcher only looked six hours out.

| | FAR | POD | alerts / gauge-yr | false / gauge-yr |
|---|---|---|---|---|
| **NWS moderate+ FL.W** | **26.7%** | **0.80** (0.67 before onset) | 0.32 | 0.09 |
| v7, T+1h | 27.1% | 0.947 | 0.47 | 0.13 |
| v7, T+3h | 37.3% | 0.928 | 0.55 | 0.21 |
| v7, T+6h (1-h persistence) | 41.8% | 0.822 | 0.58 | 0.24 |
| v5 as shipped, T+1h | 36.1% | 0.934 | 0.57 | 0.21 |
| v5 as shipped, T+6h | 43.5% | 0.816 | 0.67 | 0.29 |

What this supports, and what it does not:

- **At one hour out, the model's false alarm rate matches NWS's** (27.1% vs
  26.7%) **while catching more of the floods** (0.947 vs 0.80). That is the
  strongest comparative statement this project can make, and it is a
  statement about specificity at short range — NWS's warning was out a median
  11.8 h before onset; the model's is out one hour before.
- **At six hours out the model over-warns relative to NWS** (41.8% vs
  26.7%, and 0.58 vs 0.32 alerts per gauge-year) for similar detection. Do
  not claim parity there.
- **v7 with these gates beats v5 as it shipped at every horizon on every
  measure**, which is the point of §5k's weighting: the recall is kept and
  the six-hour flicker it introduced is removed by the persistence rule
  rather than by giving the recall back.

How much each gate does, at T+6h (v7): no gates 64.3% FAR / 0.98 alerts per
gauge-yr → 25% floor on raw confidence 54.2% / 0.81 → on calibrated
confidence 51.5% / 0.73 → plus persistence 41.8% / 0.58. Persistence does
most of the work; honest confidence makes the floor bite where it should.
The cost of honest confidence is at T+1h, where the floor now holds back
some correct calls: POD 0.974 on raw confidence, 0.947 calibrated. That was
kept — a confidence score that overstates is a non-negotiable failure, a
2.7-point detection cost is a disclosed trade.

**Caveats.** The gates were not tuned on this data: the 25% floor is from
§5b and the persistence rule (1 hour, ≥4 h horizons) was fixed in the
dispatcher before `scripts/47` ran. The calibration it uses was fitted on the
first half of this window. Episode counts per gauge-year are not comparable
one-for-one with NWS's — one long human-maintained warning versus several
machine episodes — which is why FAR and POD, both ratios, lead the table.

---

## 5m. Making the confidence score honest after class weighting

Weighting a class by w multiplies the odds the model puts on it by roughly w,
and `confidence_pct` is read straight off those probabilities. v7 overstated
— on unseen time, the calls an emergency manager acts on read high:

| | HIGH+ calls: stated / right | LOW–MODERATE calls: stated / right |
|---|---|---|
| T+1h, v7 raw | 0.823 / 0.729 | 0.936 / 0.871 |
| T+6h, v7 raw | 0.698 / 0.558 | 0.813 / 0.582 |
| T+1h, v7 corrected | **0.737 / 0.729** | **0.902 / 0.871** |
| T+6h, v7 corrected | **0.626 / 0.558** | **0.610 / 0.582** |
| T+1h, v6 (unweighted) | 0.748 / 0.686 | 0.903 / 0.876 |

The textbook repair divides each class's probability by its training weight.
In full it overshoots — HIGH+ calls at T+6h then state 0.395 for 0.558 —
because a regularised, depth-limited booster never reaches the weighted
optimum the formula assumes. So `scripts/46` applies a fraction α of it,
fitted per horizon on the **first half** of the post-cutoff period and scored
on the **second**, with separate α for HIGH+ calls and lower ones: they are
distorted differently (α_high 0.50 → 0.25 from T+1h to T+6h; α_low 0.7–0.8).
Calibration error on HIGH+ calls roughly halves at every horizon (T+1h
0.098 → 0.046, T+6h 0.140 → 0.068), and on lower calls falls from up to 0.23
to ~0.03 — v7 corrected is now better calibrated than the unweighted v6 it
replaced.

Only the stated probability changes. The call is still the weighted model's
`predict()`, so §5k's recall is untouched. The training class counts the
correction needs were never saved in the v7 bundle and were reconstructed
from the sampling seed; `scripts/13` now saves them.

## 5n. Train/serve parity, and why it does not need a retrain

Running the live system overnight surfaced quiet gauges forecast to move
20+ ft in an hour, which the same model did not do on those gauges'
training rows. Two mismatches between how `scripts/12` built inputs for
training and how the API built them live (CLAUDE.md gotcha 15b):

- **Long-term station statistics** (hist_p10…p90, mean, std) came from the
  last 48 h live instead of the gauge's whole record, and drainage area was
  served as 0. `scripts/50` now ships the trained values.
- **Upstream slots** were filled in pair order with real readings, where
  training skipped pairs with no history file and, when a loaded upstream
  had no reading in a window, substituted the station's own height with
  `has_data` still 1 — 25% of all upstream training values. `scripts/51`
  ships the layout training used and the API fills slots the same way.

On a quiet day across 715 live gauges, the predicted one-hour change fell
from a median 0.063 to 0.016 ft (p99 7.08 → 1.41 ft; gauges forecast to
move > 5 ft, 12 → 3). `scripts/53` re-checks parity on demand.

**Would fixing the training side help?** The has_data defect could instead
be fixed in the dataset and the model retrained. `scripts/52` tested that
without the 5-hour rebuild: the fallback rows are identifiable, so both
encodings were trained on identical rows (80 affected official gauges,
960k rows, 27% of upstream slot-rows rewritten), split and seeds:

| | as trained | honest flag | Δ | seed noise |
|---|---|---|---|---|
| T+1h HIGH | 0.9385 | 0.9425 | +0.004 | 0.004 |
| T+1h CRITICAL | 0.9655 | 0.9653 | −0.000 | 0.008 |
| T+6h HIGH | 0.9140 | 0.9221 | +0.008 | 0.008 |
| T+6h CRITICAL | 0.8451 | 0.8379 | −0.007 | 0.025 |

Nothing clears its own noise except a +0.004 that only just does. **No
retrain.** It also says why the serving fix was the right one: the model
leans little on those slots, so what mattered was feeding it what it had
learned, not re-teaching it. (This ablation's absolute F1s are higher than
§5k's because it samples flood-heavy official gauges; only the deltas
between its arms mean anything.)

---

## 5o. v8: forecasting the change in height, not the height

Scoring every gauge against persistence — "the river reads in an hour what
it reads now" — on unseen time (`scripts/54`) found v7's height forecast
**losing at 544 of 711 gauges**, median skill −0.74 at T+1h. Not a bug in
the plumbing: a tree ensemble predicting *absolute* height carries rounding
error far larger than an hour of river movement, worst at gauges whose datum
puts them at 160–200 ft. Those phantom moves fed the shipped severity rule
and were what read CRITICAL on gauges with sub-foot stage bands.

`scripts/55` tested predicting the change instead, on identical rows, split
and seeds (140 stations), and it was not close. `scripts/56` then retrained
**only the height models** — point forecast and both interval bounds — on
the full v7 training set. The severity classifiers, scaler and confidence
correction are v7's, so §5k and §5m carry over unchanged.

| Held-out 20% | T+1h | T+2h | T+3h | T+4h | T+5h | T+6h |
|---|---|---|---|---|---|---|
| v7 height MAE (ft) | 0.113 | 0.130 | 0.147 | 0.162 | 0.176 | 0.190 |
| **v8 height MAE** | **0.017** | **0.034** | **0.051** | **0.067** | **0.082** | **0.096** |
| persistence | 0.031 | 0.058 | 0.083 | 0.107 | 0.128 | 0.147 |
| v8 80% interval coverage | 0.815 | 0.811 | 0.805 | 0.802 | 0.801 | 0.799 |

v8 beats persistence at every horizon and its intervals are calibrated to
within a point and a half. Per gauge: median skill −0.74 → **+0.33** at
T+1h (+0.17 at T+6h); gauges losing to persistence 544 → 76, nearly all of
them gauges whose errors are measured in millimetres. Live, on a quiet day,
the median predicted one-hour change across 711 gauges is 0.0012 ft and the
99th percentile 0.27 ft (v7 before the 2026-10-05 parity fixes: 0.063 and
7.1 ft).

**Alerting, on NWS's 336 gauges through the shipped gates** (`scripts/47`):

| | v7 FAR / POD / alerts per gauge-yr | **v8** |
|---|---|---|
| T+1h | 27.1% / 0.947 / 0.47 | **26.0% / 0.964 / 0.47** |
| T+3h | 37.3% / 0.928 / 0.55 | 39.7% / 0.938 / 0.56 |
| T+6h (1-h persistence) | 41.8% / 0.822 / 0.58 | **40.9% / 0.849 / 0.60** |

Better on both axes at T+1h and T+6h; at T+3h a 2.4-point FAR rise for a
1-point POD gain, inside the ±2-point noise of ~470 episodes. **At one hour
out the model now over-warns slightly less than NWS's moderate-flood river
warnings (26.0% vs 26.7%) while catching 0.964 of floods against 0.80.**

**Deployed 2026-10-07.** v7 (with its confidence correction) is kept as
`forecast_model_xgb_v7_live.pkl`. Every height consumer goes through one
helper that adds the current reading back, so a change-in-height bundle can
never be read as absolute.

---

## 5p. Severity from the height forecast — and measuring lead time at last

### Overlap-based FAR and POD were hiding something

Every alert comparison until now matched an alert to a flood if they
overlapped. A rule that knows nothing about the future passes that test
perfectly: persistence (today's flood class, carried forward) scores **0%
false alarms and 100% detection** — with a median lead of **0 hours**,
because it "detects" each flood at the moment it is already happening.
`scripts/47` now reports lead time per caught flood, and `--combined` scores
the stream the dispatcher actually sends: in each hour, the earliest of
T+0…T+6h that passes its gates, matched to observed floods it preceded by up
to six hours or overlapped. That is the measure below.

### The classifier was the weak partner

On unseen time at official gauges (`scripts/57`, station-bootstrap 95%
intervals on every difference):

| CRITICAL F1 | persistence | classifier | **height forecast's class** | max() (was shipped) |
|---|---|---|---|---|
| T+1h | 0.975 | 0.809 | **0.988** | 0.895 |
| T+3h | 0.929 | 0.763 | **0.967** | 0.913 |
| T+6h | 0.866 | 0.675 | **0.921** | 0.860 |

The classifier does not even beat persistence; v8's height forecast does, at
every horizon and class, at official and estimated gauges alike.

### What an emergency manager would receive

Combined dispatcher stream, NWS's 336 gauges, the same 304 observed
moderate floods §5l scored NWS on, all gates as shipped (25% floor, one-hour
confirmation from 4 h out):

| | max() (was) | height | hybrid | persistence |
|---|---|---|---|---|
| false alarm rate | 46.8% | **20.4%** | 49.7% | 0% |
| false alerts per gauge-year | 0.31 | **0.09** | 0.35 | 0 |
| median lead before onset | 2.0 h | 2.0 h | **3.0 h** | 0 h |
| floods warned ≥ 1 h ahead | 79.6% | 85.2% | **90.8%** | 3.6% |
| CRITICAL floods warned ≥ 1 h ahead (n=74) | 72% | 82% | **85%** | — |
| fast-rising floods warned ≥ 1 h ahead (n=47) | 30% | 40% | **55%** | — |

*height* is the flood class of the forecast height alone. *hybrid* is the
same, except the severity classifier may raise it when the classifier calls
HIGH or worse. Both beat the old max() rule: height on false alarms by more
than half, with somewhat more warning; hybrid on warning time everywhere —
most of all on fast-rising floods — at max()'s false alarm rate.

**The named-flood replay pointed the other way, and why it is overruled.**
Through `scripts/34`, the pure height rule paged Wimberley, Harvey and Onion
Creek only at onset (0 h), where max() and hybrid warned 2, 19 and 3 h
ahead. Those three floods are inside the training period, and the
classifier — which is what warned early there — was trained on them. On 74
unseen CRITICAL floods and 47 unseen fast-rising ones the height rule is
*better* than max(), not worse. Three in-sample events do not outweigh 121
unseen ones; they do show that the classifier carries signal on extreme
rises that the change model shrinks, which is exactly what the hybrid keeps.

### Paging on probability beats both

The height forecast's calibrated interval gives more than a class: it gives
the **chance** of reaching each flood stage. Paging when P(height ≥ moderate
stage) reaches a threshold τ (CRITICAL on P(≥ major)) turns the alert rule
into one interpretable dial, and on the same unseen stream it beats every
rule above:

| | max() (was) | hybrid | **P ≥ 20% (shipped)** | P ≥ 30% | P ≥ 50% (= height) |
|---|---|---|---|---|---|
| false alarm rate | 46.8% | 49.7% | **46.9%** | 37.0% | 20.4% |
| median lead | 2.0 h | 3.0 h | **4.0 h** | 3.0 h | 2.0 h |
| warned ≥ 1 h ahead | 79.6% | 90.8% | **91.8%** | 89.1% | 85.2% |
| warned ≥ 3 h ahead | 38.5% | 56.6% | **65.1%** | 58.6% | 48.4% |
| CRITICAL floods ≥ 1 h | 72% | 85% | **85%** | 82% | 82% |
| fast-rising floods ≥ 1 h | 30% | 55% | **60%** | 51% | 40% |

**The probability a page quotes means what it says.** Stated against
observed on unseen time, official gauges (`scripts/58`):

| stated P(≥ moderate) | observed, T+1h | T+3h | T+6h |
|---|---|---|---|
| 0.25 (around the paging threshold) | 0.28 | 0.27 | 0.26 |
| 0.40 | 0.42 | 0.45 | 0.43 |
| 0.60 | 0.62 | 0.61 | 0.64 |
| 0.81 | 0.82 | 0.85 | 0.85 |

Where it errs it understates the risk slightly — the safe direction for a
warning — and estimated-stage gauges behave the same way.

At τ = 20% it matches the old rule's false alarm rate while warning more
floods, earlier, on every kind of flood. Adding the classifier on top (page
on P ≥ 20% or a classifier HIGH+) buys about one point of warning for
fifteen points of false alarms, and is left out. It does recover the
classifier's in-sample lead on Wimberley and Onion Creek (2 and 3 h, where
P ≥ 20% gives 0), but those floods are in the classifier's training data;
the 304 unseen floods are the test.

**Shipped 2026-10-07.** The dispatcher pages on flood probability
(`--alert-on probability --min-probability 0.20`); every forecast hour
carries `flood_probability` (P of reaching the moderate and major stages,
null where NWS defines none), and so do the statewide snapshot and the EM
payload. Displayed severity is the most likely class (`SEVERITY_RULE =
"height"`) with the class-probability confidence above; the dashboard shows
each hour's chance of moderate flooding, so a page never arrives on a
screen that looks calm without saying why. τ is the operator's dial:
**30% cuts false alarms to 37% for about two points of warning; 50%
reproduces the strict height rule (20.4%).** `--alert-on severity` and
`FLOODWATCH_SEVERITY_RULE=max` restore the old behaviour.

**Dallas County, the pitch county** — its 5 official-stage gauges, 9
observed moderate-or-worse floods in the unseen period (small numbers;
indicative, not firm):

| | old severity rule | **P ≥ 20% (shipped)** | P ≥ 30% |
|---|---|---|---|
| floods warned ≥ 1 h ahead | 5 of 9 | **7 of 9** | 7 of 9 |
| fast-rising floods warned ≥ 1 h | 3 of 6 | **4 of 6** | 4 of 6 |
| false alarm rate | 73.5% | **65.4%** | 62.5% |
| alerts per gauge-year (false) | 2.60 (1.91) | **1.99 (1.30)** | 1.83 (1.15) |

Better than the old rule on every row, and still a hard county: its urban
creeks (White Rock Ck above all, §5d) rise in about two hours, so the median
lead is one hour and most alerts do not end in moderate flooding — about 10
alerts a year across the five gauges, 6–7 of them false. Say both halves.

Against NWS on the same floods: NWS's moderate+ river warnings were false
26.7% of the time and went out before onset for 67% of floods, with a far
longer median lead (11.8 h). Paging at P ≥ 20% warns 92% of them at least
an hour ahead (median 4 h) at 46.9% false alarms; at P ≥ 50%, 85% at 20.4%.

### What the false pages were wrong by

A false alarm rate says how often a page did not come true; it does not say
how wrong it was. `scripts/47 --combined` now records, for every false page,
the highest class the river reached while the page could still have come
true (the alert plus the six-hour look-ahead), and how far below the
moderate stage it crested. Same 336 gauges, unseen time:

| | false pages | river stayed quiet | reached action stage | reached minor flooding | median crest below moderate |
|---|---|---|---|---|---|
| old severity rule | 266 | 10% | 18% | 72% | 1.91 ft |
| **page at 20%** | 268 | **1%** | 10% | **88%** | **0.78 ft** |
| page at 30% | 177 | 1% | 5% | 94% | 0.43 ft |
| page at 50% | 80 | 0% | 2% | 98% | 0.27 ft |

Probability paging produces as many false pages as the old rule did, but
almost none of them on a river that did nothing: nine in ten are rivers
already in minor flooding that stopped under a foot short of the line. The
most frequent are official gauges with 3 ft between minor and moderate
stage (Cowleech Fork Sabine at Greenville, 19; South Fork Sabine near
Quinlan and East Fork Angelina near Cushing, 12 each) and White Rock Creek
in Dallas. Dallas alone: 17 false pages, none quiet, 82% in minor flooding,
median 1.1 ft short.

### Confidence to match

Severity now comes from the height forecast, so confidence does too: the
probability, under the forecast and its calibrated q10/q90, that the height
lands in the reported class's stage band. Nothing is fitted, and on unseen
time (`scripts/58`) it states almost exactly how often it is right:

| official gauges, HIGH+ calls | stated | right | calibration error | classifier-based (error) |
|---|---|---|---|---|
| T+1h | 0.990 | 0.988 | 0.003 | 0.159 |
| T+3h | 0.970 | 0.971 | 0.007 | 0.167 |
| T+6h | 0.940 | 0.941 | 0.012 | 0.179 |

The dispatcher's 25% confidence floor removes nothing under it (identical
results at 0% and 25%); it starts trading lead for fewer alarms only from
50%. Defaults unchanged.

**Tried and rejected: weighting flood hours.** Upweighting rows whose
target is MODERATE or worse ×10 when training the change-in-height models
(`scripts/59`, 140 stations, identical rows/split/seed) moved onset recall at
the paging threshold from 0.618 to 0.643 at T+3h — inside the ±2.8-point
noise of 600 onsets — and not at all at T+6h (0.507 → 0.505), while quiet
hours that would page rose 60% at T+6h and height error worsened. The
fast-rise limit is in the data, not the loss; forecast rainfall remains the
route to more warning on flash-prone creeks.

**Caveat.** Severity labels are themselves the flood class of observed
height, so a good height forecast is structurally favoured over a
classifier at this task — which is the point, not a flaw: the labels are
what an emergency manager means by "flooding". What the change does not do
is add warning time the gauge record cannot give: median lead is two hours
either way, and Wimberley-type rivers (§5e) are no better served.

## 5q. Routing an upstream flood downstream — Kerr County 2025

The unseen Kerr County flood (`historical_event_validation.md`) was paged at
onset at Hunt, Kerrville and Comfort. Downstream of Hunt that is not
physics: the model read Hunt in record flood, rising 18 ft in three hours,
and forecast Kerrville three hours downstream to rise five feet. The obvious
remedy, without a retrain, is what a river forecaster does by hand: page a
gauge when an official gauge upstream of it is in moderate flooding and
rising. `scripts/47 --rules prob20up…` adds that watch to the default stream
(same upstream slots the model reads, `scripts/51`). Unseen time, NWS's 336
gauges, 304 floods:

| | FAR | false pages | warned ≥ 1 h | median lead | CRITICAL ≥ 1 h | fast-rising ≥ 1 h | false pages on a quiet river |
|---|---|---|---|---|---|---|---|
| page at 20% (shipped) | 46.9% | 268 | 91.8% | 4 h | 85% | 60% | 1% |
| + any upstream flood, rising | 63.4% | 529 | 92.4% | 4 h | 88% | 64% | 20% |
| + upstream rising ≥ 3 ft / 3 h | 49.3% | 296 | 92.4% | 4 h | 88% | 64% | 8% |
| + upstream rising ≥ 6 ft / 3 h | 47.9% | 279 | 92.4% | 4 h | 88% | 64% | 4% |

**The naive version does not ship**: it doubles false pages, mostly on the
lower Trinity and Sabine, long backwater-influenced rivers where upstream
flooding lasts for weeks and attenuates before the next gauge. Requiring a
flood *wave* upstream (the 3 ft threshold was fixed before the run; 6 ft is
a sensitivity check) removes nearly all of that cost, and the gain survives:
two more CRITICAL and two more fast-rising floods warned an hour ahead, for
11 extra false pages statewide over 2.6 years.

**Shipped 2026-10-10 (the 6 ft wave version).** It was held back at first
because the gain is two floods, and Kerrville and Comfort — the event that
motivated the rule — are inside this same test set, so it is not independent
confirmation. It went live because it is the only measured remedy for the
one unseen catastrophic flood, it costs 11 false pages statewide over 2.6
years, and in Dallas County it changes nothing (7 of 9 floods paged ≥ 1 h
ahead and 17 false pages either way; `data/combined_stream_dallas_tau_20261010.json`).
The 6 ft threshold was a sensitivity check beside the pre-registered 3 ft
one. The two warn the same floods, and 6 ft costs 17 fewer false pages:
that choice was made on test data, and is disclosed as such. The model-side fix — upstream inputs expressed
relative to the upstream gauge's own flood stages, so a record flood
upstream reads as one — needs a dataset rebuild and retrain.

### The model-side fix, measured

`scripts/61` adds six inputs — per upstream slot, the upstream height minus
that gauge's own moderate stage and its 3-hour rise, both scaled by its
action-to-moderate band — and retrains only the height models, on identical
rows and split (140 gauges with a staged upstream gauge). Post-cutoff rows,
page at a 20% chance, T+6h, two model seeds:

| | onset recall | onsets with upstream already above moderate | quiet-river pages / 10k rows | MAE |
|---|---|---|---|---|
| plain (v8 inputs), seed 42 / 7 | 0.689 / 0.669 | 0.790 / 0.805 (n=333) | 3.4 / 3.7 | 0.131 / 0.135 |
| + relative upstream, seed 42 / 7 | **0.716 / 0.706** | **0.862 / 0.853** | 5.7 / 4.1 | 0.131 / 0.131 |

Routed onsets improve by 5–7 points at both seeds, about four times the
plain arm's own seed-to-seed spread; overall onset recall by 3–4 points;
error does not get worse; quiet-river pages rise by 0.4–2.3 per 10k rows.
At T+3h the change is within noise (routed 0.825 → 0.842). This is the
first input change since v8 that moves onsets rather than averages, and it
needs no dataset rebuild — the inputs derive from columns already stored.

### Built as v9 — and not deployed

The full retrain (`scripts/56 --upstream-relative`, v8's classifiers with the
height models refit on all 7.6M rows plus the six inputs) gives the same
height error as v8 at every horizon (T+6h 0.0960 vs 0.0957 ft) and, on the
dispatcher's real stream over the same 304 unseen floods:

| | FAR | warned ≥ 1 h | ≥ 3 h | median lead | fast-rising ≥ 1 h | false pages |
|---|---|---|---|---|---|---|
| v8, page at 20% | 46.9% | 91.8% | 65.1% | 4 h | 60% | 268 |
| v9, page at 20% | 47.2% | 92.1% | 65.8% | 4 h | 62% | 272 |
| v8, page at 50% | 20.4% | 85.2% | 48.4% | 2 h | 40% | 80 |
| v9, page at 50% | 21.9% | 84.2% | 47.7% | 2 h | 40% | 88 |

One more flood warned, four more false pages: a wash. And replayed through
Kerr County 2025 (`data/alert_replay_kerr2025_v9.json`), **v9 still pages
Kerrville and Comfort only at onset**. The row-level gain in the ablation was
real but sat on floods the stream was already paging; on the event that
motivated it, the trees still cannot forecast a 30 ft rise with almost no
precedent in training, however the upstream gauge is described. That is an
extrapolation limit, not a missing input. v9 is kept on the drive as
`forecast_model_xgb_v9.pkl`; v8 stays live.

What does reach Kerrville and Comfort ahead of onset is the dispatcher-level
upstream-wave rule above (2 and 3 h) — routing, not forecasting — which is
the remaining lever, with its measured cost. It has been live since
2026-10-10: every forecast reports `upstream_wave`, and `scripts/33` pages on
it unless run with `--no-upstream-wave` (`docs/alerting.md`).

---

## 5r. Is the paging rule at its ceiling? Three attempts to beat it, and what rainfall is worth

*2026-10-12.* The shipped stream warns 92.4% of floods an hour ahead at a
47.9% false alarm rate. Three independent attempts were made to beat that
frontier — not to move along it by changing τ, but to warn more floods at
the same false alarm rate. All three were scored by `scripts/47`'s own
`tally_stream()` (split out for this so nothing is a copy), on the same 336
NWS gauges, and the harness first reproduced the published stream exactly
(583 pages, 279 false, 92.4%, 4 h) before anything new was trusted.

**1. A model trained on the pager's actual question** (`scripts/63`).
The shipped probability is read off the v8 height forecast, horizon by
horizon. This trains a binary model directly on "will this gauge reach its
moderate stage in the next six hours?", on official gauges, with the
gauge's own stages as inputs (distance to each stage in feet and in
stage-band units, hours to moderate at the current rise rate, each upstream
gauge against *its* stages). Time split three ways — train to 2022-11, a
tune year for early stopping and to choose the threshold by a criterion
fixed in the code before test was looked at, then the unseen test period.
**It is worse at every point of the curve**: at the threshold chosen on
the tune year, 83.6% warned ≥ 1 h at 52.3% FAR, against 92.4% at 47.9%.
7,753 flood-onset rows are too few to learn river dynamics that the height
model learns from millions of ordinary hours.

**2. That model as a veto on the shipped pages.** Page only when the
shipped rule fires *and* the exceedance model gives at least v%. This does
move the frontier slightly — at v = 0.5%, 92.8% warned at 46.8% FAR (vs
92.4% / 47.9%); at v = 2% with τ = 20%, 91.1% at 40.0% (τ = 25% alone:
91.4% at 43.0%). But both settings were picked by looking at the test
set, the gain is 10–20 pages out of ~550, and on the tune year the veto
cost detection (95.2% → 92.9%). **Not shipped**; it is a hint at most.

**3. Rainfall, including a perfect forecast of it.** §5f concluded that
rainfall at the gauge, or over its basin, was the prerequisite for warning
time on fast creeks, and §7 4d made forecast rainfall (HRRR/QPF) the
highest-value open item. Before building an HRRR archive (feasible:
~41,000 runs/hour by byte-range, ~0.5 MB a run), its *ceiling* was
measured: give the model the rain that actually fell in the next 1, 3 and
6 hours. No real forecast can do better than that.

Rain came from AORC (1 km, hourly), two ways: at the gauge and its
upstream gauges' cells, and averaged over the gauge's NLDI basin (and the
basin within 50 km of the gauge) — `scripts/64`, 347 official basins,
2007–2025. The basin average is the physically right quantity and is not
the same signal: over the Memorial Day 2015 storm it reads 6.52 in on the
Blanco above Wimberley, against 3.26 in at the gauge cell.

*In the exceedance model* (`scripts/63 --rain …`, 291 floods — the test
period clipped to the end of AORC, 2025-12-31), share of floods warned
≥ 1 h ahead, interpolated at a matched false alarm rate:

| FAR | no rain | gauge rain, observed | gauge rain, **perfect forecast** | basin rain, observed | basin rain, **perfect forecast** | shipped rule |
|---|---|---|---|---|---|---|
| 50% | 83.1% | 82.2% | 84.9% | 81.7% | 77.7% | **93.2%** |
| 55% | 86.5% | 87.8% | 88.5% | 85.6% | 83.2% | **93.6%** |
| 60% | 91.2% | 91.7% | 91.4% | 89.1% | 87.3% | **93.8%** |

No arm closes the gap to the shipped rule, and perfect basin rainfall is no
better than observed basin rainfall. One flood is 0.34 points here; the
differences between rain arms are a few floods either way, in no
consistent direction.

*In the height model that actually pages* (`scripts/66`, scripts/61's
harness: v8's three height models refit on identical rows from 140
official gauges, post-cutoff rows to 2025; two model seeds, 42 / 7):

| | T+3h onset | T+3h flash onset (n=14) | T+6h onset | T+6h flash onset (n=73) | T+6h quiet false pages /10k | T+6h MAE (flood hours) |
|---|---|---|---|---|---|---|
| no rain | 0.781 / 0.771 | 0 / 0 | 0.639 / 0.631 | 9 / 9 | 1.8 / 1.7 | 0.108 (0.30 / 0.31) |
| basin rain, observed | 0.801 / 0.817 | 2 / 1 | 0.709 / 0.684 | 16 / 15 | 3.4 / 3.3 | 0.104 (0.28 / 0.28) |
| basin rain, perfect forecast | 0.843 / 0.830 | 6 / 5 | 0.763 / 0.760 | 23 / 22 | 4.2 / 5.2 | 0.096 (0.25 / 0.26) |
| *perfect forecast, at no-rain's false page rate* | *0.784 / 0.807* | *3 / 4* | *0.644 / 0.615* | *14 / 11* | *1.8 / 1.7* | |

("Flash" = the river below action stage now and at or above moderate at
T+h — the floods rainfall exists to rescue.) A perfect rainfall forecast
makes the height forecast genuinely better: 11% less error at T+6h, about
15% less during floods, at both seeds. At the 20% threshold it pages far
more onsets — and **2.3–3× as many false pages on quiet rivers**, because
heavy rain that does not become a flood is much more common than heavy
rain that does. Held to the same false page rate, **overall onset
detection moves by −1.6 to +3.6 points across seeds and horizons** — noise
around zero. What survives at both seeds is a small gain on flash onsets:
3–4 more of 14 at T+3h, 2–5 more of 73 at T+6h.

Why the ceiling is so low, in one number (pre-cutoff rows, official
gauges): when a quiet river floods within six hours, ≥ 1 in fell in that
window 61% of the time — but ≥ 1 in also falls in 0.5% of all no-flood
hours, which are so much more numerous that a perfectly known inch of rain
still means roughly a 0.1% chance of a flood at that gauge that hour.
**Rain is necessary for a flash flood and nowhere near sufficient.** What
decides it — soil moisture, where in the basin the cell sits, how fast it
moves — is not in a rain total.

### What this changes

- **The shipped rule is close to the frontier this data supports.** Three
  different models and rules landed on or inside it. The remaining false
  pages are near-misses (86% with the river in minor flooding, a median
  0.84 ft short), which is where a stage forecast's irreducible error sits.
- **Forecast rainfall is not the unlock §5d/§5f/§7 said it was.** Even a
  perfect one buys no overall detection at a fixed false alarm rate, only
  a handful of flash floods; a real HRRR forecast, whose skill for
  convective rain over a single basin is far below perfect, would buy a
  fraction of that. It is no
  longer the highest-value open item. It remains the only measured route
  to *any* gain on flash onsets, and the place to spend effort if that one
  category is the priority.
- **What warns a headwater creek is a forecaster with radar.** At Hunt —
  the Kerr County gauge with nothing upstream to route — NWS's Flash Flood
  Warning came 1.8 h before onset and this system paged at onset
  (`historical_event_validation.md`). Downstream, routing is what works
  (§5q: Kerrville 2 h, Comfort 3 h). Saying that plainly in the pitch is
  stronger than promising a rainfall feature that measurement says will
  not deliver.

Reproduce: `scripts/63_exceedance_model.py extract|train|stream [--rain
none|past|oracle|basinpast|basin] [--end 2025-12-31 17:00]`,
`scripts/64_basin_rainfall.py basins|aorc`, `scripts/66_rain_oracle_height_ablation.py
[--seed 7]`. Results: `data/exceedance_stream*.json`,
`data/rain_oracle_height_ablation*.json`.

---

## 5s. Would more training rows help the height forecast? (2026-10-12)

v8's height models were fit on scripts/13's 8% row sample, short-record
`calibrated_recent` gauges included. `scripts/67` refits them (v8's
parameters, change-in-height target) on identical stations and test rows —
131 gauges: 80 random plus every `calibrated_recent` one — three ways: A 8%
(what v8 had), B 24% (A's rows are a subset of B's), C 8% plus every row of
the short-record gauges. One seed. Post-cutoff test rows:

| | T+1h MAE (flood hours) | T+6h MAE (flood hours) | official T+6h MAE | short-record T+6h MAE | onset recall at A's quiet false page rate, T+1h / T+6h |
|---|---|---|---|---|---|
| A 8% (v8) | 0.0213 (0.088) | 0.1192 (0.931) | 0.0952 | 0.1211 | 0.699 / 0.491 |
| B 24% | 0.0203 (0.094) | 0.1200 (0.879) | 0.0925 | 0.1269 | 0.783 / 0.545 |
| C 8% + short records in full | 0.0204 (0.094) | 0.1192 (0.889) | 0.0952 | 0.1210 | 0.771 / 0.478 |

**Second seed (2026-10-13, model seed 7, same rows):**

| | T+1h MAE (flood hours) | T+6h MAE (flood hours) | short-record T+6h MAE | onset recall at A's quiet false page rate, T+1h / T+6h |
|---|---|---|---|---|
| A 8% (v8) | 0.0212 (0.090) | 0.1209 (0.893) | 0.1252 | 0.735 / 0.504 |
| B 24% | 0.0204 (0.099) | 0.1228 (0.892) | 0.1348 | 0.747 / 0.501 |
| C 8% + short records in full | 0.0205 (0.092) | 0.1187 (0.881) | 0.1186 | 0.723 / 0.475 |

**It does not replicate. Three times the rows is a wash** — the T+6h onset
gain at seed 42 (+5 points) is +0.3 points the other way at seed 7, flood-hour
error is unchanged, and short-record gauges are worse at T+6h at both seeds.
The seed-to-seed spread is as large as the effect. **No retrain**; the
streamed-QuantileDMatrix refit (`scripts/69`, built and smoke-tested so ~18M
rows fit in ~3 GB) stays on the shelf.

**Seed 42 alone (superseded by the second-seed table above):** mixed, leaning positive, not decisive. Three times the data leaves
overall error flat, improves flood-hour error at T+6h by 6% and official
gauges by 3%, and raises onset recall at a matched false page rate by 5
points at T+6h (21 of 387 onsets) — about 2.5× the seed-to-seed spread
seen in §5q, on one seed. It also makes short-record gauges *worse* at T+6h
and flood hours worse at T+1h. Giving only the short-record gauges their
full record (C) helps them at T+1h and nothing else.

**Not retrained before the 2026-10-18 deadline.** A 24% fit is ~3× v8's
7.6M rows, which does not fit this 8 GB machine without external-memory
training, and every published number (stream, calibration, figures, pitch)
would have to be re-derived on it. The second seed was then run (table above): it does not hold.

---

## 5t. Never page from a horizon the gauge cannot support (shipped 2026-10-14)

Every gauge carries a reliable horizon (`scripts/32`, §5d): how far ahead its
floods can be seen, profiled on pre-cutoff data only and validated out of
sample. In severity mode it capped confidence; once paging moved to flood
probability (§5p) it stopped doing anything — a 20% chance at T+6h paged even
at a gauge whose floods arrive in four hours. The rule tested: a page may
come only from hours up to the gauge's reliable horizon (gauges without a
profile keep all six). The gate is fixed by pre-cutoff data and was the rule
stated before the run (`scripts/70`; a softer variant, 50% beyond the
horizon, did no better), so the unseen floods are a fair test.

Through `scripts/47`'s own scorer (rule suffix `rh`), NWS's 336 gauges, the
same 304 floods:

| | FAR | pages (false) | warned ≥ 1 h | ≥ 3 h | median lead | CRITICAL ≥ 1 h | fast-rising ≥ 1 h | false: quiet / minor / ft short |
|---|---|---|---|---|---|---|---|---|
| 20% + upstream wave (was shipped) | 47.9% | 583 (279) | 92.4% | 65.5% | 4 h | 88% | 64% | 4% / 86% / 0.84 |
| **+ reliable-horizon gate (shipped)** | **47.3%** | **577 (273)** | **92.4%** | **65.1%** | **4 h** | **88%** | **64%** | **4% / 86% / 0.81** |
| 30% + wave, gated | 37.9% | — (184) | 89.8% | 58.9% | 3 h | 85% | 55% | |
| 50% + wave, gated | 22.4% | — (90) | 85.9% | 48.7% | 2 h | 85% | 45% | |

Dallas County's 5 official gauges, 9 floods (`data/combined_stream_dallas_rh_20261014.json`):

| | FAR | pages (false) | warned ≥ 1 h | median lead | false: quiet / minor / ft short | White Rock Ck |
|---|---|---|---|---|---|---|
| was shipped | 65.4% | 26 (17) | 7 of 9 | 1 h | 0 / 14 / 1.10 | 10 of 17 |
| **gated (shipped)** | **60.9%** | **23 (14)** | **7 of 9** | **1 h** | **0 / 11 / 0.78** | **10 of 14** |
| gated, 50% | 47.1% | 17 (8) | 5 of 9 | 1 h | 0 / 8 / 0.77 | 7 of 8 |

**A small, clean gain: six fewer false pages statewide and three in Dallas,
no flood lost.** The three Dallas pages it removes were all Trinity River at
Dallas — reliable to +4 h — calling floods five and six hours out that never
came. One flood statewide goes from ≥ 3 h of warning to under 3 h. It is
now the dispatcher default (`scripts/33 --reliable-horizon-gate`, on;
`--no-reliable-horizon-gate` restores the old behaviour), and
`data/combined_stream_live.json` — the badge, the figures and the pitch —
is the gated stream (`live_prob20rhupf6_floor25`). The upstream-wave rule's
cost (+11 false pages, §5q) was measured before the gate.

---

## 5u. Lead time in live operation: the data a page is computed on is already old (2026-10-14)

> **Superseded 2026-10-16 by §5x**, which measures what this section
> estimated. The data age measured here (median 42 min) is what §5x uses;
> the live counts below (80% / 65%) were too low.

Every lead time above is measured on rows built after the fact: a forecast
"issued" at hour *t* already has every reading through *t*. Live, it does
not. Sampling the newest reading at every official gauge on USGS's service
every 15 minutes (`scripts/73`), its age when the system decides is a
**median 42 minutes** (time-averaged; middle half 27–57 min, mean 46). It
cycles with the hourly satellite transmissions — a single sample at the top
of the cycle read 72 min, which is why one sample is not enough. The API
matches USGS exactly (checked gauge by gauge), so this is the data, not the
system.

Two things separate a backtest lead from the warning an EM would receive:

- **data age** — the reading behind a page is ~42 min old (27–57) when the
  page is computed;
- **alignment** — a training row is the *mean* of an hour, labelled by the
  hour's start; the same river state shows up in a live reading about half
  an hour later.

Together: **real warning ≈ backtest lead − 1.2 h (range 1.0–1.5 h).**
NWS's lead times are measured from actual issuance, so they already include
their own delays; the NWS comparison had been tilted toward this system by
that amount. Backtest leads are whole hours, so the effect is lumpy: a flood
paged one hour ahead in the backtest is paged within about half an hour of
onset live. Statewide (`data/usgs_latency.json`; per-flood leads in
`data/combined_stream_events*.json`):

| shipped stream | backtest (instant data) | **live, central (range)** | NWS river warnings |
|---|---|---|---|
| floods warned before onset | 92.4% | **80%** (80–92%) | 67% |
| floods warned ≥ 1 h before onset | 92.4% | **65%** (65–80%) | — |
| median lead | 4 h | **2.8 h** (2.5–3.0) | 11.8 h |
| false alarm rate | 47.3% | 47.3% (unchanged) | 26.7% |

**Dallas County is hit hardest**: five of its nine floods were paged exactly
one hour ahead in the backtest (White Rock Creek rises in about two hours).
Live they land within minutes of onset — at the central delay just after it:

| Dallas, 9 floods | backtest | **live, central** |
|---|---|---|
| warned before onset | 7 of 9 | **2 of 9** (5 more within minutes of onset) |
| warned ≥ 1 h before onset | 7 of 9 | **1 of 9** |

### What this changes

- **Statewide, it still warns more floods before onset than NWS's river
  warnings (80% vs 67%), but with far less lead (2.8 h vs 11.8 h) and more
  false alarms (47% vs 27%).** Quote the live figures; the 92%/4 h backtest
  figures describe the model with instant data.
- **In Dallas County it is situational awareness, not warning,** on the
  urban creeks: they flood about as fast as the data arrives. The Trinity's
  slower floods are where it gives real lead.
- **The live API was mislabelling time** and is fixed: forecast valid
  times were stamped from the clock rather than from the reading, so "T+1h"
  described an hour 40–70 min earlier than it said; pages now say "by HH:MM
  UTC" counted from the reading.
- **The data age is the gauge network's telemetry** and cannot be
  engineered away here. It is the strongest argument for pairing this with
  NWS's radar-driven Flash Flood Warnings rather than presenting it alone.

## 5v. Live inputs at 5-minute gauges, and USGS's retiring feed (2026-10-15)

**A live train/serve defect at a quarter of the network, most of the Hill
Country.** The model is trained on hourly means (`scripts/12`,
`resample("1h").mean()`), whatever the gauge's reporting interval. The live
API built its 48-hour input by taking every 4th reading from the end, which
is hourly only at a 15-minute gauge. **194 of ~757 reporting Texas gauges
report every 5 minutes — 77 with official stages, among them Hunt,
Kerrville, Comfort, Wimberley, Onion Creek and the Colorado at Austin;
none in Dallas County.** There every "hourly" lag was 20 minutes apart: the
model saw 16 hours of history labelled 48, its "6-hour rise" was a 2-hour
rise, and the upstream-wave rule's "6 ft in 3 h" (§5q) was 6 ft in 1 h at
Hunt. The backtests (§5a–§5u) are unaffected — they run on dataset rows —
but the live system at these gauges was not the system they measured.

It showed in the live verification once split by interval (20 h, ~85
snapshots): at 15-minute gauges the 1-hour forecast beat persistence on
rivers that moved (0.525 vs 0.726 ft); at 5-minute gauges it did not
(0.656 vs 0.650).

The API now picks readings **by time** (the reading at or just before each
hour back). At a regular 15-minute gauge the result is identical to before
(542 of 542 checked against live data); it changes 5-minute gauges and
15-minute gauges with gaps (27), where the index rule drifted. Measured by
a controlled replay (`scripts/74`): 66 issue hours of real USGS data
(12–15 Oct), both rules, the shipped model, every forecast scored against
the reading observed *h* hours later; rainfall withheld in both arms.

| 5-min gauges (194), rivers that moved ≥ 0.25 ft | index rule (old) | time rule (shipped) | persistence |
|---|---|---|---|
| T+1h | 0.661 ft | **0.624** | 0.634 |
| T+3h | 0.566 | **0.491** | 0.570 |
| T+6h | 0.612 | **0.475** | 0.628 |

15-minute control (120 gauges): identical in both arms to the fourth
decimal. Over all rows, including quiet rivers, the 5-minute gauges remain
a hair behind persistence (T+6h 0.0532 vs 0.0529 ft; the 15-minute gauges
0.0697 vs 0.0829) — likely because point readings at 5-minute gauges are
noisier than the hourly means the model learned from; not yet addressed.
These were quiet days (few moving rivers), so the table is a direction and
a size, not a flood-time figure. `data/sampling_interval_replay.json`.

*Would hourly means — what training's rows are — do better than point
readings?* Measured, not shipped (`scripts/74 --arms time,mean`, 65 issue
hours, `data/sampling_interval_replay_mean.json`). On moving rivers:

| | T+1h | T+3h | T+6h | persistence T+6h |
|---|---|---|---|---|
| 5-min gauges, time rule / trailing means | 0.629 / **0.547** | 0.486 / **0.440** | 0.479 / **0.446** | 0.630 |
| 15-min gauges, time rule / trailing means | **0.305** / 0.377 | **0.351** / 0.391 | **0.572** / 0.596 | 0.915 |

Means help the noisier 5-minute gauges (and put them ahead of persistence
over all rows from T+2h) but cost the 15-minute gauges on moving rivers: a
trailing mean lags a rising river by about half an hour. Means at 5-minute
gauges only would gain ~7% there, at the price of changing those gauges'
measured live lead times (§5u). Left as an option, not shipped before the
pitch.

**What it means for published numbers:** the live figures in §5u are
backtest leads minus measured data delay, and assume live inputs match
training. At 5-minute gauges that assumption did not hold before
2026-10-15 and does now; the figures describe the system as it now runs.
Kerr County's live routing estimates (Kerrville ~¾ h, Comfort ~1¾ h) were in
that category; §5w replaces them with a measurement.

**USGS is retiring the feed.** The legacy WaterServices endpoint that every
training row and live forecast came from is decommissioned in Q1 2027
(USGS's WaterServices test tool: 22 Feb 2027). The API now also reads the
replacement Water Data API and fails over to it per request (three
failures in a row make it preferred for 30 min; `/health` → `usgs_source`).
The new API returns every water-level sensor at a gauge, and at 17 gauges
the one it flags "Primary" is not the sensor legacy serves (07332605: 8.28
vs 22.63 ft). `scripts/75` pins each gauge to the series that reproduces
legacy's readings (746 matched; required in the bundle). Checked against
legacy at all gauges with the map: **722 of 753 identical model inputs, 24
newer in the new API, 0 different**; a full statewide sweep from the new API
alone forecast 748 gauges (legacy 750) with 0 severity disagreements across
4,362 hour-rows. Five gauges exist only in legacy (08161400, 08161500,
08161950, 08189320, 08212820) and go dark when it does.

## 5w. Kerr County 2025 through the live code, and a faster upstream wave (2026-10-16)

Every Kerr County lead time so far came from dataset rows — hourly means,
the model's training inputs (§5q, `scripts/68`) — with the live delay
estimated by subtraction (§5u). `scripts/76` replaces the estimate with a
measurement: the real 4 July 2025 readings (5-minute, USGS archive) run
through the code that serves — the parser, feature build, model,
upstream-wave flag and reliable horizon of `/live`, and `scripts/33`'s
paging rule — every 15 minutes, with the clock pinned to each moment and
the data delay swept (the system sees readings up to *t* − D). Rainfall is
withheld (no archive of the live feed). Onset = first raw reading at or
above the official moderate stage. At D = 0 it reproduces the dataset-row
backtest (Kerrville 1.75 h vs 2 h; Comfort 3.25 h vs 3 h), so the live path
and the backtest agree.

**It also showed the upstream-wave rule reading Hunt late.** The rule read
the model's upstream inputs — a 3-hour mean of the upstream level and the
change in that mean — so Hunt's mean crossed its moderate stage about an
hour after the river did. The rule is a paging rule, not a model input, so
it now reads the upstream gauge's **own latest level** (the lower of its two
newest readings, so a single spiking reading cannot page) and needs a
**10 ft rise in 3 h**. Scored on unseen time with the rest of the shipped
stream unchanged (`scripts/77`, NWS's 336 gauges, 304 floods,
`data/raw_upstream_wave.json`):

| upstream wave | FAR | pages | false | warned ≥ 1 h | ≥ 3 h |
|---|---|---|---|---|---|
| 3-hour means, ≥ 6 ft (shipped to 2026-10-16) | 47.3% | 577 | 273 | 92.4% | 65.1% |
| latest level, ≥ 6 ft | 47.9% | 583 | 279 | 92.4% | 65.8% |
| **latest level, ≥ 10 ft (shipped)** | **47.3%** | **577** | **273** | **92.4%** | **65.5%** |
| no upstream wave | 46.3% | 566 | 262 | 91.8% | 64.8% |

Dallas County: identical under every variant (60.9%, 7 of 9 ≥ 1 h). The
10 ft floor was chosen on the statewide false-alarm count, not on Kerr.
Hourly rows cannot show sub-hour gains; the live path can:

| Kerr County, live path (`scripts/76`) | Hunt | Kerrville | Comfort |
|---|---|---|---|
| onset (first raw reading ≥ moderate), UTC | 08:15 | 11:00 | 14:45 |
| page, data delay 0 / 30 / 60 min | 0 / −0.5 / −1 h | **2.0 / 1.5 / 1.0 h** | **3.5 / 3.0 / 2.5 h** |
| (same, before this change) | 0 / −0.5 / −1 h | 1.75 / 1.25 / 0.75 h | 3.25 / 2.75 / 2.25 h |
| NWS Flash Flood Warning | 2.0 h | 0.4 h | 2.35 h |
| NWS river Flood Warning | 0.3 h after | 2.0 h | ~3.7 h |

**Quote: with today's data delays (a median ~42 min, §5u), Kerrville about
1¼ h and Comfort about 2¾ h before onset (1–1½ h and 2½–3 h); Hunt ½–1 h
after onset.** A little ahead of NWS's Flash Flood
Warnings at Kerrville and Comfort (0.4 h and 2.4 h), behind its river Flood Warnings at both,
and behind both at Hunt. The rule was designed after this flood, in the
same test period: not independent proof. `data/kerr2025_live_path_replay.json`
holds every 15-minute decision with what the system saw.

The old index rule (§5v) happened to fire the wave earlier at Kerrville (it
read Hunt's last 40 minutes as its last 3 hours); the same compression cost
forecast accuracy at every 5-minute gauge, which is why it was replaced.

## 5x. Every unseen flood through the live code: the live figures, measured (2026-10-16)

§5u's live figures were an estimate: each flood's backtest lead minus the
data delay (0.5 h hourly-mean alignment + ~42 min data age). Backtest leads
are whole hours, so subtracting 1.2 h sent every flood warned by one hour —
and many warned by two — to "after onset", whatever the minutes actually
were. `scripts/78` measures instead, the way §5w did for Kerr County: for
each of the 304 moderate floods at NWS's 336 official gauges since the
training cutoff, the gauge's and its upstream gauges' archived readings run
through the live code (`/live`, clock pinned) and `scripts/33`'s paging
rule every 15 min from 8 h before onset to 1 h after, with the newest
reading as old as it is today. Scored as `scripts/47` scores the stream (a
page live within 6 h before onset warns; lead from the earliest such
page). 303 replayed (one gauge has no archived readings for its flood);
onset = first raw reading at or above the moderate stage.

| newest reading's age (min) | warned before onset | ≥ 1 h ahead | median lead |
|---|---|---|---|
| 0 (check: backtest 92.4% ≥ 1 h) | 97.7% | 88.1% | 3.75 h |
| 27 (IQR low) | 92.4% | 84.2% | 3.3 h |
| **42 (median today, §5u)** | **88.8%** | **79.5%** | **3.1 h** |
| 57 (IQR high) | 86.1% | 76.6% | 3.0 h |

Live, as first measured (no short hold; superseded by §5y): 89% of floods
paged before onset (86–92%), 80% at least an hour ahead (77–84%), median
3 h (3–3⅓). **Quote §5y's figures**, which include the paging hold shipped
the same night.
This supersedes §5u's 80% / 65% / 2.8 h, which undercounted.

*Correction, same night:* the first run of this replay reset a call held
for confirmation on every poll it was held, so a held call (the dispatcher
holds calls 4+ h out for 60 min) could never page. Fixed and re-run; a
regression test pins it. The first run read 78.5% ≥ 1 h and a 2.75 h
median; floods paged before onset and Dallas's figures did not change. The false alarm rate is the backtest's, 47.3%: a data delay
moves pages later, not more or fewer of them (not replayed; it would need
the full 2.6 years of readings).

Dallas County's 9 floods at a 42-minute data age (no short hold): 3 of 9
paged before onset (Elm Fk Trinity nr Carrollton 5.5 h, White Rock Ck 1.5 h and ¼ h),
2 of 9 at least an hour ahead, 5 more within 15 minutes of onset. §5u said
2 of 9 and 1 of 9. With the §5y hold: 2 of 9, both an hour or more ahead.

Rainfall is withheld in the replay (no archive of the live feed; §5h/§5r
measured its value as small), and the delay is held fixed per run where it
really varies reading to reading — the 27–57 min rows bracket that. The
per-flood record (`data/live_path_flood_replay.json`) carries every page's
time and cause; `data/live_path_operation.json` is what `/health` →
`live_operation` and the dashboard badge now quote.

## 5y. The live system pages falsely more than the backtest says — and the fix (2026-10-16)

§5x measured the warning side through the live code. `scripts/79` does the
false side, where false pages come from: every one of the backtest's 273
false alarms, and a sample of 200 of the 952 stretches when a river sat at
or above its minor stage with no backtest page and no flood within 6 h —
each replayed through the live code with data 42 min old, scored with
`scripts/33`'s own episode logic (a page needs confirming; an episode
closes after two quiet polls).

**It does.** The live system repeats 232 of the 273 backtest false alarms
and adds pages the backtest cannot see: at a gauge sitting near a stage,
the chance of moderate flooding crosses 20% for a single 15-minute poll,
drops, and crosses again — each crossing a page. The hourly backtest, on
hourly means, never sees a 15-minute blip. Nearly all of these were
forecast calls at 15-minute gauges, not reading noise at 5-minute ones,
and not upstream waves. Estimated live false alarm rate **57–69%**
(scaling the quiet-stretch sample by count or by hour, against the live
system's own true pages), not 47.3%.

**The fix is the confirmation the dispatcher already had.** Calls 4+ h out
were already held 60 min before paging; calls under 4 h paged at first
sight. `scripts/80` holds those too, to the next poll (upstream waves,
CRITICAL calls and rivers already flooding never wait), on the same
floods, false windows and quiet sample:

| live, data 42 min old | before onset | ≥ 1 h | median lead | live false alarm rate (est.) |
|---|---|---|---|---|
| no short hold (to 2026-10-16) | 88.8% | 79.5% | 3.1 h | 57–69% |
| **hold to the next poll (shipped)** | **86.8%** | **78.9%** | **3.0 h** | **46–53% (measured: 46.9%, §5z)** |
| hold two polls | 85.1% | 75.6% | 2.75 h | 43–48% |

The one-poll hold removes 73% of the quiet-stretch pages (44 → 12 in the
sample) for 2 points of floods paged before onset; two polls buys little
more and costs more warning. Shipped as `scripts/33 --short-hold-minutes 10`
(10 min = "still there at the next 15-minute poll"; 0 restores the old
behaviour). Chosen on the same unseen floods it is scored on — a policy
choice among three, made in the open, not a model fit.

**Quote (shipped, live, every unseen flood replayed through the live code,
data 42 min old): 87% of floods paged before onset (86–89%) against NWS's
67%; 79% at least an hour ahead (75–83%); median 3 h (2¾–3¼); 46.9% of
pages false (measured, §5z) against NWS's 26.7%.** Dallas County: **2 of 9
floods paged before onset, both at least an hour ahead (Elm Fk Trinity nr
Carrollton 5.5 h, White Rock Ck 1¼ h); 5 more within 15 minutes of onset; about 13
false pages live against the backtest's 14** (every quiet stretch
replayed). Kerr County is unchanged: its pages are upstream waves.

**The dial, live** (one-poll hold, data 42 min old; `scripts/80 --taus`,
`--dallas`):

| threshold | before onset | ≥ 1 h | median lead | false (live est.) | backtest: ≥ 1 h / false | Dallas live: ahead / false pages |
|---|---|---|---|---|---|---|
| 20% (shipped) | 86.8% | 78.9% | 3.0 h | 46.9% (measured) | 92.4% / 47.3% | 2 of 9 / 13 |
| 30% | 84.8% | 73.6% | 2.5 h | 37–41% | 89.8% / 37.9% | 2 of 9 (1 ≥ 1 h) / 12 |
| 50% | 75.9% | 63.4% | 1.75 h | 23–24% | 85.9% / 22.4% | 1 of 9 / 6 |

*Re-validated 21 Oct 2026 on the current code with the shipped 2-hour
clearing rule (`scripts/84_full_validation.sh`; Dallas at 30%/50%:
`data/live_paging_hold_dallas_tau30.json`, `_tau50.json`). Warning figures
are unchanged; the live false-alarm estimates moved by 1–2 points.*

Live, the false alarm rate at 30% and 50% matches the backtest (the blips
were a 20%-threshold effect); the warning is lower at every setting. At 50%
the live system pages more floods before onset than NWS's river warnings
(76% vs 67%) at a lower false alarm rate (23–24% vs 26.7%), with far less
lead (1.75 h vs 11.8 h).

*Closing an episode after 1 h or 2 h of quiet polls instead of 30 min* (`scripts/80 --holds 15 --clear-polls 2,4,8`) — **2 h shipped on 18 Oct** (`--clear-polls 8`, after the lower Trinity rehearsal, §5z′).
Warning is identical (86.8% / 78.9% / 3.0 h); false pages 251 → 233 → 215
at the backtest's false windows, but true pages fall with them (362 → 327 →
315), so the false alarm rate does not move (46–53%, 47–54%, 46–53%). It
sends ~13% fewer messages and an all-clear up to 2 h later. Measured first as not worth it for the rate; shipped for the message volume.

The backtest tables elsewhere in this document are hourly and do not
model a 15-minute hold; they stand as what they measure.
`data/live_path_false_alarms.json`, `data/live_paging_hold.json`,
`data/live_path_operation.json`.

## 5z. The live false alarm rate, measured (2026-10-17)

§5y's 46–53% was an estimate: the backtest's false alarms replayed in full,
but quiet stretches sampled (200 of 952, capped at 48 h) and scaled two
ways, and the rest of the record assumed quiet. `scripts/82` replaces the
sample with a complete pass over every hour at NWS's 336 gauges on unseen
time where a live page could plausibly come and that no other replay
covered: the backtest's chance of moderate flooding reached 5% at a paging
horizon, an official gauge upstream was at moderate and up ≥ 6 ft in 3 h,
or the river was at or above minor stage — 1,305 windows, 74,819 hours,
each replayed in full through the live code with the shipped policy (one-
poll hold, data 42 min old). The screen was checked first: it contains all
44 of the live-only pages `scripts/79`'s sample found.

| live, shipped policy | pages |
|---|---|
| false, at the backtest's own false alarms (`scripts/80`) | 215 |
| false, everywhere else a live page could come (`scripts/82`) | 63 |
| true — warned for a flood (`scripts/80`) | 315 |
| **false alarm rate** | **46.9%** (278 of 593) |

*Re-validated 21 Oct 2026 with the dispatcher's shipped 2-hour clearing
rule (`scripts/84_full_validation.sh`). The first measurement, 16–17 Oct,
closed a replayed episode after 30 min of quiet: 251 + 76 false, 362 true,
47.5% (327 of 689). Fewer, longer episodes — fewer pages of both kinds.*

**Quote 46.9%** — the backtest's 47.3% held up live, once the one-poll hold
was in. That is 0.68 pages per official gauge per year, 0.32 of them false.
Dallas County: 13 false and 9 true pages over 2.6 years (11 at the
backtest's false alarms, 2 elsewhere), 59% live against the backtest's 61%.
The remaining assumption: no live page where the backtest's hourly chance
of moderate flooding stayed under 5%, the river was below minor and no
upstream wave was building — the screen check supports it. All 63 extra
pages were forecast calls; one gauge (08067100) produced 12 of them.
`data/live_far_full.json` (per-page list), `data/live_path_operation.json`
(what `/health` and the badge quote).

## 5z′. Dress rehearsal: Kerr County 2025 through the whole paging loop (2026-10-18)

Every replay above ran the forecast and the paging *rule*; none ran
`scripts/33` itself — its state file, episodes, rechecks and delivery.
`scripts/83` does: the real dispatcher, unmodified, every 15 minutes through
4–5 July 2025, fed what the API would have served at each moment (archived
readings 42 min old, through the live code), its webhook pointed at a local
receiver. 169 polls, every dispatch exit 0, every page delivered and
audited. It found two defects no earlier test could:

- **An all-clear 15 minutes before the flood.** Comfort's upstream-wave page
  (12:00) was cleared at 14:30: Kerrville had crested, so the wave rule (≥ 10
  ft rise in 3 h) stopped firing while the water was still on its way;
  Comfort reached moderate at 14:45. Fix: `--wave-clear-hold-hours 6` — an
  episode a wave opened is not cleared until 6 h after the wave was last
  seen. It can only delay an all-clear, never add a page.
- **A dark gauge paging a receded river for 30 hours.** Hunt's gauge went
  dark at its 37.5 ft crest; its frozen readings kept satisfying the wave
  rule, and Kerrville got "Still HIGH" reminders every 6 h with its river
  back at 3 ft. Fix: an upstream gauge whose latest reading is over 3 h old
  cannot raise a wave.

After both: Hunt paged at 09:00 and escalated at 09:30; Kerrville paged by
the wave at 09:45 (onset 11:00) and escalated at 12:00; Comfort paged by the
wave at 12:00 (onset 14:45) and escalated to CRITICAL at 15:15; 17 pages in
42 hours instead of 20. Hunt's 6-hourly reminders continue, correctly, each
carrying the dark-gauge warning. Remaining noise: Comfort's receding river
hovered just under its moderate stage and drew one more page and clear
overnight.

**Dallas County, 27 May – 1 June 2024** (`--name dallas2024`, the five
official gauges, `--counties 48113` as the pilot would run): Elm Fork near
Carrollton paged 5.5 h before its flood, White Rock Ck 1¼ h before one and
15 min after the other's onset. It found two more defects:

- **With `--counties`, the reliable-horizon gate was off.** County mode
  passed the 6-hour maximum where the statewide path applies each gauge's
  reliable horizon (§5t) — the recommended Dallas configuration would have
  paged the three Trinity false alarms the gate exists to remove. Fixed.
- **All-clears while the creek was still out of its banks.** White Rock got
  an ALL_CLEAR at 87.9 ft, 0.1 ft under its moderate stage, and a NEW page
  15 minutes later. An episode is now held open until the gauge reads below
  its minor stage.

**A slow lowland flood, the lower Trinity, 1–25 May 2024** (Romayor,
Liberty, Moss Bluff — the last the gauge with the most live-only false
pages, §5z): **232 pages in 24 days**, 180 of them 6-hourly reminders of a
flood everyone knew about, plus an ESCALATION each time a river hovering at
its major stage flipped HIGH → CRITICAL (the episode compared with its latest
level, which a HIGH reminder had reset), plus NEW / ALL_CLEAR pairs every
hour or two at Romayor. Fixed: escalate only past the episode's peak;
reminders every 6 h for the first day, then daily; an all-clear after 2 h of
quiet (`--clear-polls 8`; measured in §5y: no change to warning or false
alarm rate). **232 → 68**, first pages unchanged.

**Hurricane Harvey, Buffalo and Brays Bayous, 25 Aug – 2 Sep 2017**
(in-sample; a test of the paging loop, not of the forecast): 46 pages in 8
days at five gauges. It showed a limitation: **a gauge that goes dark while
no episode is open paged nothing.** Buffalo Bayou at Houston was cleared at
20:30 UTC on the 27th (27.7 ft, below minor, reading 45 min old), went dark
half an hour later, and rose to 41.9 ft unseen; the next page was "in major
flooding now" when it reported again at 06:00. Added the same day: no
all-clear is ever issued from a STALE or OUTAGE gauge, and a **`GAUGE_DARK`
notice** — once per outage, at an official gauge whose last reading was at
or above action stage, with no episode open. Re-run: one extra message,
every other page identical — *"GAUGE NOT REPORTING: Buffalo Bayou at
Houston, TX went quiet at or above its action stage, last reading 27.9 ft
195 min ago. FlowWatch cannot see this river until it reports again"* at
23:15, 7½ h before the 41.9 ft page. It fires when the gauge turns STALE
(3 h after the last reading), not sooner: readings 1–3 h old are routine.
Its cost on ordinary days, from 3.9 days of live snapshots: official gauges
went dark 11 times at 7 gauges (335 snapshots, 14–18 Oct), none at or above action stage — so zero
notices. It is an operational notice, not a flood call, and counts in no
false alarm rate. `logs/dress_rehearsal_harvey2017.json`.

With all the fixes: Kerr 13 pages in 42 h (one episode per gauge,
escalations as the water arrived, all-clears as each river left flood),
Dallas 11 in five days, lower Trinity 68 in 24 days; no flapping. The statewide live
figures (§5x–§5z) were measured before these changes; the dispatcher
changes can only remove or merge pages, and the county-mode fix applies the
gate those figures already assumed. Re-validated 21 Oct with the shipped
clearing rule: 46.9%.
`logs/dress_rehearsal_kerr2025.json`, `logs/dress_rehearsal_dallas2024.json`.

---

## 6. What this means for the pitch

The "we warn earlier than NWS" framing is dead. This data does not support it,
and an emergency manager would find that out immediately.

The defensible framing is **specificity, not speed** — and as of §5p it
has numbers behind it. On the same official gauges and the same 304 observed
moderate floods over unseen time, the alert stream the dispatcher actually
sends (forecast probability within each gauge's reliable horizon, §5t, plus
the §5q upstream-wave watch) warns 92% of floods at least an hour before
onset with instant data — **live, replayed through the live code with
today's data delay and the paging hold (§5x–§5y), 87% before onset against
NWS's 67% and 79% at least an hour ahead, median 3 h** — at a false
alarm rate of 47.3% in the backtest and 46.9% live, measured (§5z; NWS: 26.7%). At a stricter 50% probability threshold
it is 86% at 22.4% in the backtest. NWS warns far earlier when it does
warn (median 11.8 h vs 4 h); say so. And a page from this system can say
how likely the flood is: "34% chance of reaching moderate flood stage in
3 hours at this gauge" is something no NWS product offers.


- NWS tells Dallas County that flash flooding is occurring somewhere inside a
  polygon. It does not tell them *this gauge will reach 13.1 ft in three hours,
  with an 80% confidence interval of 11.4–15.2 ft, and here are the features
  driving that call.* This system does.
- Per-gauge, per-horizon, confidence-scored severity is a genuinely different
  product that complements NWS warnings rather than replacing them — and the
  county-level rollup and the 6-hour forecast timeline are things an EM
  currently has to assemble by hand from AHPS.
- The honest summary: **live, this system pages more floods before onset
  than NWS's river warnings do (87% vs 67%, §5y), with far less lead (3 h
  vs 11.8 h) and almost twice NWS's false alarm rate — and tells you, per
  gauge, how high and how likely.** (The earlier "about the moment NWS
  escalates" line rested on three in-sample v5 events; don't use it.)

Leading with that, and disclosing §5 unprompted, is far stronger than a lead
time claim that collapses under one question.

**Four things to say to Dallas County specifically** (v8, the shipped rule —
20% chance within the reliable horizon, upstream wave on — unseen time,
`data/combined_stream_dallas_rh_20261014.json`):

1. **Give the Dallas number, not the statewide one — and the live one.**
   Dallas's 5 official-stage gauges had 9 moderate floods after the cutoff;
   with instant data the dispatcher paged **7 of 9 at least an hour before
   onset, median lead 1 hour; live, replayed through the live code, that is
   2 of 9 before onset, both an hour or more ahead, with five more landing
   within 15 minutes of onset (§5y)**, at a **60.9% false alarm rate** (about 1.8 pages per gauge per
   year, 1.1 of them false). Statewide it is 92% at a 4 h median — Dallas is
   harder because 6 of its 9 floods were fast-rising (§5d: White Rock Creek
   goes from below action stage to HIGH in about 2 hours). Its 3 slow-rising
   floods were all paged ahead, median 2 h. Say "a few hours where the river
   gives a few hours, about one on your urban creeks, and here is which gauge
   is which" — the per-gauge `max_reliable_horizon_h` shows it.
2. **Bring the near-miss decomposition, not just the FAR.** "61% of our
   Dallas pages were false alarms" is indefensible alone. Next to it: of
   those 14 false pages, **none came on a quiet river; 11 (79%) came with
   the river in minor flooding — one class short — and the median crest was
   0.78 ft below the moderate stage** (`scripts/47 --combined`,
   `combined_false_detail`). Ten of the 14 were White Rock Creek at
   Greenville Ave, Dallas's flashiest gauge. At a 50% threshold Dallas gets
   8 false pages instead of 14, every one with the river in minor flooding,
   but only 5 of 9 floods paged an hour ahead.
3. **Say the Kerr County 2025 result out loud, first** — it is the only
   unseen catastrophic flood, and an EM in Texas will ask about it. The
   system paged Hunt, Kerrville and Comfort at onset, no lead, and NWS's
   Flash Flood Warnings were earlier at all three
   (`historical_event_validation.md`). Then say what was learned (§5q).
   **And Wimberley:** §5e replayed the Memorial
   Day 2015 Blanco River flood — the deadliest of the three — through the real
   alerting pipeline (re-run on v8 with probability paging, still in-sample)
   and it produced **one alert, at the same hour the river reached moderate
   flooding: zero hours of warning**. That river rises to major flooding in
   about ninety minutes and crested two hours after onset. An emergency manager
   in the Hill Country will ask about Wimberley, and the answer is that a
   gauge-based system cannot warn for it and this one does not pretend to. What
   it does offer there is specificity at the moment of onset, and what would
   actually change the answer is forecast rainfall, not a better model.
4. **Know Alligator Ck before any demo.** That one estimated-stage gauge
   generated 75% of the unsupported alerts statewide under the old rule. The
   dispatcher pages only official-stage gauges by default, so it never pages
   for it — but it still colours the map, and someone will click it.

---

## 7. Next steps this opens up

1. ~~**Measure NWS's false alarm rate on the same basis.**~~ **NWS side done
   2026-09-28** — `scripts/44`, §5l: river Flood Warnings forecasting
   moderate+ are false 26.7% of the time at official gauges, with POD 0.80
   and 11.8 h median lead. The model's population-matched, dispatcher-gated
   counterpart is done too (`scripts/47 --combined`, §5p). FF.W remains unmeasured, and
   deliberately so: it warns for road and creek flooding no river gauge
   records, so a gauge ground truth would penalise it unfairly.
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
4a. **Re-derive the high-headroom estimated gauges** (opened by §5c). Not by
   stage-band width — that was tested and loses 23.6% of real episodes. By
   headroom: gauges whose action stage sits >3 river-widths above their median,
   where 75-77% of unsupported alerts live for 2.7-4.1% of real events, and
   where one station (Alligator Ck, Conroe) is three quarters of the problem on
   its own. Marking them via `threshold_confidence` is the no-rebuild version;
   a real fix is a `scripts/11` change plus rebuild and retrain.
4b. ~~**Diagnose Dallas at long horizons.**~~ **Done 2026-09-21** —
   `scripts/31`, §5d. It is rise time: Dallas gauges go quiet-to-HIGH in a
   median 2 h vs 10 h statewide, and statewide the fast gauges lose 0.468 of
   their detection from T+1h to T+6h while slow ones lose 0.053. What this
   opens instead: **ingest forecast rainfall (HRRR/QPF)**, the only route to
   real 6-hour lead at flashy gauges (since measured: even a perfect one
   adds little, §5r), and **make horizon a per-gauge property
   in the UI** rather than a global slider.
4d. ~~**Ingest gridded basin rainfall**~~ **Measured 2026-10-12 (§5r) and
   demoted.** Even a perfect basin-rainfall forecast warns no more floods at
   a matched false alarm rate — only 3–4 of 14 more flash onsets at T+3h —
   so HRRR/QPF is no longer the highest-value item. Original text: (opened
   by §5f, and the highest-value item on this list). MRMS QPE for observed rainfall and HRRR QPF for the
   forecast side. §5f showed that even ASOS point rainfall a median of 17 km
   from the basin carries 12 hours of median lead at 79% detection on
   official-stage gauges — the signal is there and the spatial error is what
   destroys it. This is the only route to warning time on flash-prone gauges
   like the Blanco at Wimberley, where §5e measured zero. It is a data-source
   project: MRMS is ~1 km gridded and public, HRRR's archive is on S3 from
   2014, and both mean GRIB2 decoding over 800 basins.
4c. ~~**Test horizon-dependent severity escalation.**~~ **Obsolete
   2026-10-07** — the `max` rule it would have tuned is no longer shipped;
   severity comes from the height forecast and paging from its probability
   (§5p).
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

§5c is scripts 29 and 30, and both need the drive:

```bash
python3 scripts/29_county_alert_load.py --horizons 1,3,6   # ~20 min, re-runs the model
python3 scripts/30_near_miss_decomposition.py              # ~2 min, reads 29's cache
python3 scripts/31_rise_time_feasibility.py                # ~2 min, §5d
python3 scripts/32_gauge_horizon_reliability.py --validate # ~10 min, ships to the API
python3 scripts/34_replay_alerts.py                        # ~3 min, §5e
python3 scripts/35_rainfall_watch.py                       # ~6 min, §5f (negative)
python3 scripts/36_precip_coverage_audit.py --compare-aorc # ~2 min, §5g
python3 scripts/37_download_aorc_precip.py --by-station     # ~26 min, gridded rain
python3 scripts/39_rainfall_ablation.py --seeds 42,7,1234   # ~25 min, §5h
```

§5k–§5m — the v7 evaluation and the NWS false-alarm comparison:

```bash
python3 scripts/45_holdout_compare.py models/forecast_model_xgb_v6.pkl \
    models/forecast_model_xgb_v7.pkl --labels v6 v7      # ~25 min, §5k
python3 scripts/44_nws_false_alarm_rate.py              # ~40 min first run (network), §5l
python3 scripts/46_confidence_calibration.py models/forecast_model_xgb.pkl \
    --compare models/forecast_model_xgb_v6.pkl --labels v6 v7   # ~40 min, §5m
python3 scripts/47_gated_alert_stream.py --bundle v5=models/forecast_model_xgb_v5.pkl \
    --bundle v7=models/forecast_model_xgb.pkl \
    --stations-from data/nws_false_alarm_rate.json      # §5l, the model's side
```

Script 44 caches every NWS product under `data/raw/nws_products/` and every
15-min USGS re-check under `data/raw/usgs_iv_instant/`; re-runs need no
network. Script 46 checkpoints its scoring pass to `.local_checkpoints/` and
resumes after a drive drop.

`--compare-aorc` needs `pip install zarr s3fs`, which are deliberately not in
`requirements.txt` — it is an investigation, not part of the pipeline.

Script 32 writes `data/raw/gauge_horizon_reliability.csv`, which the API reads
at startup and `scripts/27` ships in the runtime bundle. **Re-run it after any
retrain** — it profiles on data before the training cutoff, and the cutoff
moves between builds.

Script 29 writes `data/county_alert_load.json` plus
`data/episode_intervals.json`, a cache of every station's episode intervals
that exists so a rollup doesn't have to re-run the model — script 30 is its
first consumer. Script 30 writes `data/false_alarm_decomposition.json`. Logs at
`logs/29_county_alert_load.log` and `logs/30_false_alarm_decomposition.log`.

The model-side timings in `scripts/25`'s `MODEL_RESULTS` are copied from
script 18's v5 run (`logs/18_backtest_v5.log`). **They go stale on retrain** — re-run script 18 and update
them, or this comparison will silently describe an old model.
