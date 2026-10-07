# Model scorecard

One page on what this system does well, where it does not, and how much of
each claim is actually backed. Written to be read before any of the deep-dive
docs, and to be calibrating rather than flattering.

**Model v8**, deployed 2026-10-07: v7's severity classifiers (inverse-
frequency class weights, trained 2026-09-28 on 735 stations / 7.6M sampled
rows, 2007-10-03 → 2026-07-02) with height models retrained to forecast the
**change** in height (`nws_baseline_comparison.md` §5o). Chronological
train/test cutoff 2023-11-17 15:00.

**Every figure below is measured on time after that cutoff** — chronologically
unseen — unless it says otherwise. Earlier versions of this page quoted
`scripts/20`, whose "unseen" rows sit an hour away from training rows at the
same gauge; it reads about 0.1 F1 higher than forecasting genuinely unseen
time does, and is now used only to compare two bundles on equal footing
(`nws_baseline_comparison.md` §5k).

---

## What is solid

**Short-horizon severity at gauges with real NWS flood stages.** This is the
product. On 331 official-stage gauges, post-cutoff rows only (`scripts/45`):

| Horizon | HIGH F1 | CRITICAL F1 | HIGH P / R | CRITICAL P / R |
|---|---|---|---|---|
| T+1h | 0.873 | 0.809 | 0.85 / 0.90 | 0.79 / 0.83 |
| T+3h | 0.845 | 0.763 | 0.81 / 0.88 | 0.84 / 0.70 |
| T+6h | 0.798 | 0.675 | 0.76 / 0.84 | 0.77 / 0.60 |

Station-bootstrap 95% intervals on v7's gain over the unweighted v6 exclude
zero at every row (e.g. T+1h CRITICAL +0.195, [+0.078, +0.326]); precision
rose with recall throughout. The original target — F1 > 0.82 on HIGH and
CRITICAL — is met for HIGH through T+3h and for CRITICAL at T+1h, and is
**not** met for CRITICAL beyond T+1h on unseen time. (v5's published
"cleared at every horizon" rested on `scripts/20`.)

**Height forecasts beat "the river stays put" at every horizon.** Held-out
mean absolute error 0.017 ft at T+1h and 0.096 ft at T+6h, against 0.031 and
0.147 for persistence (v7: 0.113 and 0.190 — it lost to persistence at 544 of
711 gauges). The 80% intervals cover 80–81.5% of outcomes. This is the
"flood depth in feet" every forecast carries, and it feeds the severity rule.

**At one hour ahead, the shipped rule alerts less and catches more.**
Episode-level, official gauges, before the dispatcher's gates: false alarm
rate 29.2% (v5: 36.6%), detection 0.997, 0.51 alerts per gauge-year, 0.15 of
them false.

**Detection holds up at six hours where the river allows it.** On slow-rising
gauges, detection only falls from 0.99 at T+1h to 0.95 at T+6h.

**False alarms at one hour ahead are near-misses, not fabrications.** Of
v8's 128 false alarms at official gauges at T+1h, **zero** were raised on a
quiet river; 81% came with the river one severity class below the alert.
Across all gauges, quiet-river false alarms at T+1h fell from 115 (v7) to 18
once phantom height jumps stopped escalating severity. This does
**not** hold at six hours ahead — see below.

**What the dispatcher sends warns more floods in advance than NWS.** Its
real alert stream — the earliest of T+0…T+6h that passes its gates — over
the same 336 official gauges and the same 304 observed moderate floods NWS
was scored on (`scripts/47 --combined`, §5p): **91% of floods warned at
least an hour before onset**, 85% of CRITICAL floods, 55% of fast-rising
ones, median lead 3 h — against NWS's 67% before onset. At a **49.7% false
alarm rate** (NWS: 26.7%); the stricter height rule, one setting away,
warns 85% at 20.4%. NWS's warnings come far earlier when they do come
(median 11.8 h) — this is specificity, not speed.

**Severity comes mainly from the height forecast, with an honest
confidence.** The flood class of the forecast height beats the classifier
(which does not beat persistence) at every horizon — CRITICAL F1 0.921 vs
0.675 at T+6h. The classifier may still raise a call to HIGH+, which is
what keeps warning time on fast, extreme rises. Where the height sets the
call, confidence is its probability of the class, accurate to about 0.01 on
unseen time (§5p).

**The system knows what it cannot do.** Every forecast carries per-gauge
`horizon_reliability` and caps its own confidence where the watershed cannot
support the horizon. That flag was profiled on pre-cutoff data only and
**validated out of sample**: gauges it flags lost 0.444 more detection at T+6h
than gauges it clears, having never seen a post-cutoff flood.

**It runs without the external drive**, from a 142 MB bundle, API up in 6 s.

---

## What is weak, and by how much

**Warning time is short.** The median alert precedes a moderate flood by
two hours, and about half of floods get three or more. That is what a
gauge's own record can support: flash-prone creeks give little or none
(Wimberley, §5e), and nothing in the severity-rule change adds lead the
data does not hold. Forecast rainfall is the only route to more.

**Confidence had been inflated by the weighting, and is corrected.** v7
stated 0.82 on HIGH+ calls that were right 0.73 of the time (T+1h). A
correction fitted on the first half of unseen time and checked on the second
brings that to 0.74 / 0.73, and v7 is now better calibrated than v6 was
(§5m). It costs 2.7 points of T+1h detection, because honest confidence falls
under the 25% paging floor more often.

**Flash-prone gauges get little or no warning.** This is physics, not a defect:
a creek that goes from below action stage to major flooding in ninety minutes
has nothing in its level history to read six hours out. Replayed through the
real pipeline, the Memorial Day 2015 Blanco River flood at Wimberley produced
**one alert, at the hour the river reached HIGH — zero hours of lead**. Rise
time predicts lead almost exactly (Blanco 1.5 h rise → 0.0 h lead; Buffalo
Bayou 5.0 h → 27.0 h). Only 5 of 108 official gauges with repeat events are
structurally unsupported at six hours, but Dallas's dominant flood gauge is one.

**Estimated flood stages are much weaker than official ones.** 434 of 800
gauges have no NWS-designated stage. Scored against real stages by
leave-one-out, the estimates reach **HIGH+ F1 0.461** — improved from 0.386 on
2026-09-23 by borrowing each gauge's stage positions from its nearest
calibrated NWS neighbours rather than from a single Texas-wide average
(`scripts/40`), with almost all of the gain in precision (0.292 → 0.401). A
plausibility guard also stops a gauge's ladder sitting below its own everyday
level: the worst case went from reading HIGH+ for 27.4% of its record to 1.4%,
and spurious HIGH+ labelling across all estimated gauges fell 0.687% → 0.498%.

Still much weaker than official stages, and still flagged `estimated`
everywhere they surface. On unseen time v7 reaches HIGH F1 0.73 there at
T+1h (official: 0.87), but CRITICAL recall is still only 0.48 (official:
0.83) at precision 0.91 — near-record events at estimated gauges are missed
about half the time, retrain or not.

**Episode-level false alarms are 2.4× the row-level figure.** 36.7% at T+1h on
official gauges, against the 15.2% per-station-hour number. The episode figure
is the one an operator experiences and the one to quote.

**One gauge dominates the unsupported alerts.** Alligator Ck at Conroe produces
83 of the 110 statewide alerts raised on rivers that never left their banks —
75%, from a single station whose estimated stages sit in a 2.76 ft band above a
creek that barely moves.

---

## What is not known

- **How well the live system forecast before 2026-10-05.** Every number on
  this page comes from rows built by `scripts/12` — the inputs the model was
  trained on. Until 2026-10-05 the live API did not build those inputs: it
  invented each gauge's long-term statistics from the last 48 hours, served
  a drainage area of 0, and filled the upstream-gauge slots in a different
  order and with different fallbacks than training. On one quiet gauge that
  turned a correct 161.6 ft forecast into 180.5 ft. Fixed and verified
  (`scripts/50`, `51`; a scan of all 84 inputs at 665 live gauges finds no
  remaining systematic mismatch), and on a quiet day the median predicted
  one-hour change across 715 live gauges fell from 0.063 to 0.016 ft. But
  the live system's accuracy before that date was never what this page
  reports, and was never measured.

- **NWS's own false alarm rate on a comparable basis.** This blocks any
  "we over-warn less than NWS" claim. Not measured.
- **Whether the 41 elevation-datum gauges could be modelled at all.**
  `scripts/12` discards any reading above 200 ft, on the grounds that a gauge
  reporting water-surface elevation is a different quantity from stage above a
  local datum — 1.4M readings, 39 gauges losing their entire record, including
  Hill Country flash-flood sites. That is a deliberate modelling choice, not an
  oversight, and changing the training feature space deserves its own ablation
  rather than an assumption. Today those gauges are refused with a 422 and
  marked unsupported rather than answered badly.
- **Out-of-sample performance on the three named events.** They predate the
  cutoff, so those lead times are optimistic. `scripts/20` and `23` are the
  genuinely unseen numbers.
- **Whether basin-average rainfall would help.** Point rainfall demonstrably
  does not (below), but rain at the outlet is the wrong quantity and the right
  one is untested.

---

## Things that were checked and came back clean

Worth recording, because most of this document is caveats and it would give a
skewed impression to omit the audits that found nothing wrong.

- **Gridded rainfall does not improve the model.** A seeded ablation (same
  stations, rows, split; only the precipitation source differing) puts every
  delta inside the arms' own noise at both T+1h and T+6h. The likely reason is
  that upstream gauge *levels* already integrate basin rainfall, and better
  than a point observation does. **The published metrics are not hiding a
  missing input**, and a 15-hour retrain was avoided on the evidence.
- **Confidence-interval coverage is sound** — 76.6–79.2% against a nominal 80%.
- **The Python and JavaScript severity ladders agree exactly**, now enforced by
  a test that runs the real JS through node.
- **The drive-free runtime bundle is complete**, enforced by a test that
  discovers the API's runtime paths rather than listing them.

---

## Bugs found and fixed in the 2026-09-21/22 and 2026-09-28 audits

Listed because a system's trustworthiness rests partly on what its own
maintenance has caught.

| Bug | Effect |
|---|---|
| `except: continue` around a 90-site USGS batch | one failed chunk silently deleted 90 gauges from the map; 649 of 800 in an observed sweep |
| `zfill(8)` on 10-digit site numbers | five gauges unfetchable *forever*, including one in Dallas reading 33.6 ft |
| `resample("1h").sum()` on precipitation | every gap became "it did not rain", inside the series |
| `has_precip_data = 1.0` regardless of coverage | 10.3M rows read "no rain, observed" when nobody was looking |
| Python/JS severity ladders diverged on a 0.0 stage | latent map/panel contradiction |
| Statewide snapshot unversioned | an older cache served silently missing fields |
| Horizon profile gated on the gauge's own onset count | rejected exactly the rare gauges the feature exists for |
| Estimated stages placed below the gauge's own everyday level | one gauge read HIGH+ for 27.4% of its record; real flooding is ~0.5% |
| `GaugeReading` capped height at 600 ft | 41 gauges reporting water-surface *elevation* returned 500; widening the bound instead produced a confident wrong answer (762.94 ft in → 199.10 ft out, NONE, 93% confidence) |
| Class weights documented, never applied | CRITICAL recall 0.55 at T+6h; fixed in v7 |
| `scripts/20` treated as "unseen" | every published F1 ~0.1 high; holdout now quoted |
| Confidence read off class-weighted probabilities | v7 overstated HIGH+ confidence by ~0.09 |
| Severity was max(classifier, height) | the classifier, worse than persistence, set most calls; hybrid warns 91% vs 80% of floods >= 1 h ahead at the same false alarm rate |
| Alert metrics ignored lead time | persistence scored a perfect FAR/POD with zero warning; lead now measured |
| Height regressor predicted absolute height | lost to persistence at 544 of 711 gauges; phantom jumps escalated severity |
| Non-atomic checkpoint and bundle writes | a full disk truncated the last good checkpoint; could have corrupted the live bundle |
| Live API served long-term station statistics from 48 h, drainage area 0 | quiet gauges forecast to jump 20 ft in an hour live; training-row forecasts were fine |
| Live upstream slots ordered and filled differently from training | the model saw upstream inputs it never learned (182 of 775 slots) |
| Undefined NWS moderate/major stages filled with 15/20 ft | three official Houston gauges paged CRITICAL all night |
| USGS sweep re-downloaded 48 h for 800 gauges each cycle | 503s blacked out 390 gauges in one sweep |
| `~` unexpanded in the bundle export path | the pipeline "exported" 169 MB into a folder named `~` in the repo |
| `except Exception → 500` in both `/forecast` handlers | swallowed deliberate statuses, relabelling a precise 422 refusal as "something broke" |

---

## How to read the rest of the docs

- `nws_baseline_comparison.md` — the deep dive. §5a–§5h, in order: row-level
  false alarms, episode-level, county load, why Dallas fails at six hours,
  the alerting replay, the rainfall watch that did not work, the precipitation
  data audit, and the rainfall ablation.
- `historical_event_validation.md` — the three named floods.
- `fallback_threshold_calibration.md` — why estimated stages were rebuilt.
- `alerting.md` — the dispatcher.
- `model_maintenance_policy.md` — retrain triggers and the checklist.
