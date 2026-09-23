# Model scorecard

One page on what this system does well, where it does not, and how much of
each claim is actually backed. Written to be read before any of the deep-dive
docs, and to be calibrating rather than flattering.

**Model v5**, trained 2026-09-20 on 735 stations / 7.6M sampled rows,
2007-10-03 → 2026-07-02. Chronological train/test cutoff 2023-11-17 15:00.

---

## What is solid

**Short-horizon severity at gauges with real NWS flood stages.** This is the
product. On the 366 official-stage gauges, from the full-dataset backtest on
rows excluded from training (`scripts/20`):

| Horizon | macro F1 | HIGH F1 | CRITICAL F1 | Height MAE |
|---|---|---|---|---|
| T+1h | 0.915 | 0.866 | 0.851 | 0.067 ft |
| T+3h | 0.904 | 0.848 | 0.837 | — |
| T+6h | 0.886 | 0.824 | 0.821 | 0.140 ft |

The original target was F1 > 0.82 on HIGH/CRITICAL. It clears that at every
horizon on official-stage gauges. (v4 never actually did — its apparent pass
came from percentile labels. See `fallback_threshold_calibration.md`.)

**Detection holds up at six hours where the river allows it.** On slow-rising
gauges, detection only falls from 0.99 at T+1h to 0.95 at T+6h.

**Alert volume is measured, not guessed.** 0.59 alert episodes per official
gauge-year, 0.22 of them false. Across Dallas County's five official gauges
that is roughly 14 alerts a year. Replaying three real floods through the
actual alerting pipeline produced **14 messages across 1,380 polls** — Harvey's
multi-day catastrophe generated ten, not 668.

**False alarms are near-misses, not fabrications.** Of the 185 false alarms at
official gauges at T+1h, **zero** were raised on a quiet river; 83% came with
the river one severity class below the alert. The clearest case: Trinity at
Dallas scores a 100% false alarm rate having peaked 0.95 ft under its moderate
stage.

**The system knows what it cannot do.** Every forecast carries per-gauge
`horizon_reliability` and caps its own confidence where the watershed cannot
support the horizon. That flag was profiled on pre-cutoff data only and
**validated out of sample**: gauges it flags lost 0.444 more detection at T+6h
than gauges it clears, having never seen a post-cutoff flood.

**It runs without the external drive**, from a 142 MB bundle, API up in 6 s.

---

## What is weak, and by how much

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
everywhere they surface. CRITICAL recall there is ~0.47 at T+1h against 0.81 at
official gauges (measured pre-improvement; a retrain is in flight).

**Episode-level false alarms are 2.4× the row-level figure.** 36.7% at T+1h on
official gauges, against the 15.2% per-station-hour number. The episode figure
is the one an operator experiences and the one to quote.

**One gauge dominates the unsupported alerts.** Alligator Ck at Conroe produces
83 of the 110 statewide alerts raised on rivers that never left their banks —
75%, from a single station whose estimated stages sit in a 2.76 ft band above a
creek that barely moves.

---

## What is not known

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

## Bugs found and fixed in the 2026-09-21/22 audit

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
