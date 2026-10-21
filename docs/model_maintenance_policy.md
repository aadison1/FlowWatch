# Model Maintenance Policy

A trained model is a snapshot of a moment — watershed conditions change,
USGS adds/retires gauges, station configurations drift, and years pass
between the training window and whenever this is actually being relied on.
Without a stated policy, quality silently rots and nobody notices until
something goes wrong. This is that policy.

## Revalidation cadence

**Continuously, on the server:** every live forecast is scored against what
the river then did (`/health` → `live_skill`), and the hourly ops check
(`scripts/48`, `FLOODWATCH_OPS_HEARTBEAT_URL`) fails when the one-hour
forecast on moving rivers has been worse than persistence for 6 hours
running. That is the earliest sign of drift.

**Monthly, and after any trigger below** (needs the drive; ~7 h, run with
the system serving or not — one heavy step at a time):

```bash
nohup caffeinate -i sh scripts/84_full_validation.sh > logs/84_driver.log 2>&1 &
```

It regenerates every published number from scratch on the current code —
the holdout F1 (`scripts/45`), calibration (`58`), per-gauge skill (`54`),
the paging stream against NWS (`47 --combined`), Dallas (`70 --dallas`),
and the live-path replays of every unseen flood and every plausible false
page (`76`, `78`–`80`, `82`) — and `logs/84_full_validation.log` lists each
step. Snapshot `data/*.json` first and compare. Watch:

- live floods warned ≥ 1 h ahead and the live false alarm rate
  (`data/live_path_operation.json`) — a move of more than ~3 points is real;
- holdout HIGH/CRITICAL F1 on official gauges — a drop > 0.03 is a
  regression (fold-to-fold variance is ±0.02–0.03);
- the estimated-stage rows separately — a category can degrade unseen in
  the aggregate.

`scripts/20` (the old comprehensive backtest) is **not** a revalidation: it
scores the classifier, not the shipped paging rule, and its numbers are never
quoted.

## Retraining triggers

Retrain (`scripts/13_train_forecast_model.py`) when any of these happen —
don't wait for the monthly cadence if one fires:

1. **The monthly backtest shows regression** per the thresholds above.
2. **The station roster changes materially** — new gauges added via
   script 10/11, or a meaningful fraction of existing ones retired by USGS.
3. **A full year of new data has accumulated** since the last training run,
   even with no other trigger — the walk-forward CV train/test split shifts
   forward in time either way, and stale training data means the model has
   never seen the most recent year of actual river behavior.
4. **A named historical-event backtest is added** (see
   `scripts/18_backtest_historical_events.py`) and the model performs
   worse than the documented baseline in `docs/historical_event_validation.md`.

## What "retrain" actually means operationally

This is not automated yet — each retrain has, in practice, required several
manual steps and real supervision (see this project's July 2026 retrain
cycle, which took multiple days fighting an 8GB RAM ceiling before
succeeding). Until an automated pipeline exists:

1. Confirm NONAME (or whatever storage the data/models symlinks point to)
   is connected and stable.
2. Run script 12 (dataset rebuild) if the station roster or thresholds
   changed; otherwise skip straight to training. Thresholds define both the
   severity labels and several features, so a change to `scripts/11` always
   means a full rebuild — and script 12 **resumes** by skipping stations that
   already have an output file, so the output directory has to be emptied
   first or the rebuild silently does nothing. Back up first: the convention
   is `_v4`-style suffixed copies of `flood_stages.csv`, the model bundle,
   `backtest_results.json`, and the dataset directory (~6 GB, ~4 min on the
   external drive) — that's what makes a bad retrain revertible without
   another 5-hour rebuild.
   If `scripts/11`'s estimation rule itself changed, re-run
   `scripts/26_validate_fallback_stages.py` and update
   `docs/fallback_threshold_calibration.md` with its numbers.
3. Run script 13 with `--no-lstm` unless GPU/MPS training is specifically
   needed — the per-horizon checkpointing (`.local_checkpoints/`, added
   after 5 silent OOM kills) means a crash mid-run no longer loses all
   progress, but the run itself still needs to be launched via
   `nohup ... & disown` and monitored, not run in a foreground terminal
   that could be interrupted.
4. Restart the API process to load the new bundle.
5. Run script 20 (comprehensive backtest) and script 18 (named historical
   events) and compare against the previous run per the cadence above
   before considering the new model "live."
6. **Update `scripts/25_nws_baseline_comparison.py`'s `EVENTS` entries**
   (`peak_utc`, `model_first_alert_utc`, and `MODEL_VERSION`) from the new
   script 18 run. Script 25 carries the model's side of the NWS comparison
   as constants so it can run without the drive — which means a retrain
   silently invalidates it, with no error, until those are refreshed. Then
   re-run script 25 and update `docs/nws_baseline_comparison.md`.
7. **Re-run script 28 (episode-level false alarms)** and refresh §5b of
   `docs/nws_baseline_comparison.md`. Unlike script 25 it re-runs the model
   rather than carrying constants, so it can't go silently stale. It scores
   the pre-v8 `max(classifier, threshold)` rule without lead time; what the
   dispatcher actually sends, and the false-alarm figure the pitch quotes, is
   `scripts/47 --combined` (step 47 of `scripts/43`), so check that one
   before the model goes live. Full sweep is ~20 min; the default run alone is enough
   for a regression check.
8. **Re-run scripts 29 and 30** (county alert load, false-alarm
   decomposition) and refresh §5c. Script 29 re-runs the model (~20 min) and
   rewrites `data/episode_intervals.json`; script 30 reads that cache and
   takes ~2 min, so run them in that order. These carry the Dallas County
   numbers the pitch quotes, including the finding that T+6h is currently
   unusable there — if a retrain moves that, it changes what can be claimed
   in a room, which is the highest-stakes number this project produces.
9. **Re-run `scripts/32` and re-export the runtime bundle.** It profiles each
   gauge's rise times against data *before the training cutoff*, and the cutoff
   moves between builds — a stale profile silently judges the new model's
   horizons by the old split. This one is not just reporting: the API caps
   live confidence from this file, so leaving it stale changes what operators
   are told. Then re-run `scripts/27` so the bundle carries the new CSV.

### Running all of that

```bash
python3 scripts/43_post_retrain.py            # ~112 min, resumable
python3 scripts/43_post_retrain.py --dry-run  # what would run, and for how long
```

Steps 5, 7, 8 and 9 above are a required *order*, several take tens of
minutes, and on this machine a run dies when the external drive drops —
leaving no record of how far it got. `scripts/43` runs them in order,
records each completion in `.local_checkpoints/post_retrain.json`, and
resumes rather than repeating a forty-minute backtest. The checkpoint is
keyed to the model bundle's fingerprint, so a new model correctly
invalidates the whole sequence instead of inheriting a half-finished one.

It deliberately does not touch `scripts/25` (step 6): those constants are
hand-copied from script 18's output and need a human who has read them.

## Reported severity is not purely the classifier's output

**Superseded 2026-10-07 (v8).** The API now reports the flood class of the
forecast height (`SEVERITY_RULE=height`, the default; `hybrid` and `max`
remain selectable), and the dispatcher pages on the forecast's probability
of reaching the moderate stage rather than on reported severity at all
(`docs/nws_baseline_comparison.md` §5p). The section below is the history of
the `max` rule, kept because the reasoning about threshold quality still
applies.

From 2026-08-13 to 2026-10-07 the API reported `max(classifier severity, severity derived
from the predicted height against the station's flood stages)`. The two
models disagreed often enough to emit self-contradicting responses — 4.34 ft
against a 3.75 ft major stage reported as MODERATE — and for a flood warning
system under-warning is the worse failure, so the more severe reading wins.

Two consequences worth keeping straight:

- **`mean_severity_f1` in `forecast_training_summary.json`, and the macro/
  HIGH/CRITICAL F1 in `scripts/20`, all measure the classifier alone.** They
  no longer describe exactly what the API ships. Shipped severity is at least
  as severe as those numbers imply, never milder, so treat published F1 as a
  lower bound on recall and an upper bound on precision for HIGH/CRITICAL.
  **The reconciled rule was finally measured end-to-end on 2026-09-20**
  (`scripts/28`, §5b of the NWS baseline doc): at official-stage gauges it
  raises episode-level detection from 89.6% to 97.8% at T+1h for +4.0 pp of
  episode false alarms, which is the trade this policy intended. The same
  measurement shows the cost growing with horizon — at T+6h it is +12.1 pp
  FAR for +9.2 pp POD, and over half of shipped 6-hour alerts are false — so
  a horizon-dependent escalation rule is worth testing before the next
  retrain.
- **Reported severity now depends on threshold quality.** For the 434
  stations without an NWS-designated stage, the stages are estimated from
  the gauge's own history (`scripts/11`, recalibrated 2026-09-20). Measured
  against real stages at NWS gauges they're right only loosely — HIGH+ F1
  ≈ 0.39 — so escalation there carries much weaker evidence.
  `threshold_confidence` and the per-hour `severity_source` field exist to
  disclose this; don't strip them. Full analysis:
  `docs/fallback_threshold_calibration.md`.

## Retrain log

**v8 — 2026-10-07.** Only the height models were retrained (`scripts/56`),
to forecast the **change** in height rather than the height: v7's absolute
height forecast lost to persistence at 544 of 711 gauges (§5o). Held-out
MAE 0.017 ft at T+1h and 0.096 ft at T+6h, against persistence's 0.031 and
0.147 (v7: 0.113 and 0.190). Severity classifiers, scaler and confidence
correction are v7's. Shipped with two behaviour changes measured on unseen
time (§5p): displayed severity from the forecast height, and paging on flood
probability (92% of floods paged ≥ 1 h ahead, median lead 4 h, 46.9% false
alarms, at NWS's 336 gauges). v7 is kept as `forecast_model_xgb_v7.pkl`.

**v7 — 2026-09-28.** v6's dataset and features with inverse-frequency class
weights on the severity classifier (§5k). On unseen time at 331
official-stage gauges, T+1h HIGH F1 0.771 → 0.873 and CRITICAL 0.614 →
0.809, with station-bootstrap intervals excluding zero at every horizon. It
inflated stated confidence (0.82 stated vs 0.73 observed on HIGH+), which a
correction fitted on unseen time repairs (§5m).

**v6 — 2026-09-23.** Retrained on the regionally-calibrated estimated flood
stages (`scripts/40`: HIGH+ F1 against real stages 0.386 → 0.461) and the
fixed precipitation-coverage flag. Compared against v5 on the same dataset
by threshold source (`scripts/41`, §5i), since the labels moved.

**v5 — 2026-09-20.** Triggered by the fallback-threshold recalibration
(`docs/fallback_threshold_calibration.md`), which changed both the severity
labels and several features, so scripts 11 → 12 → 13 all had to re-run.

| Metric | v4 | v5 |
|---|---|---|
| Height MAE (mean of 6 horizons) | 0.152 ft | 0.150 ft |
| Severity macro F1 (classifier, all gauges) | 0.879 | 0.788 |
| HIGH F1 @T+1h, **official-stage gauges** | 0.769 | **0.866** |
| CRITICAL F1 @T+1h, **official-stage gauges** | 0.700 | **0.851** |
| CRITICAL false-alarm rate, official-stage gauges | 37.4% | **10.6%** |

**The drop in headline F1 is an improvement.** v4's 0.879 was dominated by
gauges whose "CRITICAL" label only meant "above this gauge's 95th
percentile" — 93% of all CRITICAL hours in the v4 backtest came from those
gauges. v5 is measured against labels that mean flooding, and it is better at
every real-flood metric. When quoting a single number, quote the
official-stage figures and say so.

Weak categories in v5, all disclosed rather than averaged away:

- `calibrated_recent` (70 gauges with under a year of pre-cutoff history):
  HIGH F1 0.52 at T+1h, CRITICAL F1 0.22. Worst category in the model.
- `nws_spatial` (15 gauges, `scripts/23`): HIGH F1 0.59 at T+1h falling to
  0.21 at T+6h, on 184 HIGH hours — small-sample and noisy.
- CRITICAL recall at estimated-threshold gauges is ~0.47 at T+1h, i.e. about
  half of near-record events are missed there. *(v5/v7 classifier. Since
  v8 severity comes from the height forecast: 0.97 at T+1h, 0.83 at T+6h
  against the estimated stages themselves — `scripts/57`, scorecard.)*

Two memory fixes in `scripts/13` were needed before this run would complete
at all — the first two attempts were SIGKILLed during CV after ~30 minutes:

1. `StandardScaler(copy=False)` plus dropping the unscaled matrices. Keeping
   both unscaled and scaled train/test arrays alive cost ~2.5 GB of 8 GB, and
   the unscaled ones were never read again. `scaler.copy` is restored to True
   before the bundle is saved — scripts 14 and 20 call `transform()` on
   arrays they keep using.
2. CV folds now index the already-scaled matrix instead of materializing
   `train_df.iloc[fold_idx]` (all 102 columns, ~1.9 GB per fold) and copying
   the features out of it twice more. Fold indices are `np.int32` arrays, not
   Python lists (~0.5 GB saved).

Peak RSS went from hitting the 8 GB ceiling to **3.67 GB**, and the run took
10.5 hours. The log now prints peak RSS at each high-water mark, because the
failure mode here is a silent SIGKILL with nothing in the log.

## Known standing limitations (don't re-discover these by accident)

- **nws_spatial and default_degenerate_quantile station categories**
  (32 stations total) are exempted from the standard training subsample —
  they're loaded at 100% instead — specifically because they're both
  small-sample AND were shown to regress under subsampling. If the
  training script's `WEAK_THRESHOLD_SOURCES` set or `load_dataset()`'s
  sampling logic changes, re-verify these two categories specifically via
  `scripts/23_evaluate_weak_sources.py`, not just the aggregate backtest.
- **Harvey 2017 backtest shows 0 hours of lead time** — not a model defect,
  but a 13-hour real gauge reporting gap right before the peak. See
  `docs/historical_event_validation.md`. If this ever needs re-explaining
  in a pitch context, that's where the detail lives.
- **The three named historical events are all in-sample.** The chronological
  train/test cutoff is 2023-11-17 15:00, so 2013/2015/2017 sit in the training
  period. Script 18's lead times are optimistic and are not out-of-sample
  performance. Don't quote them as such — see
  `docs/historical_event_validation.md`.
- **Quantile crossing is expected, not a training bug.** q10 and q90 are fit
  independently with nothing forcing q10 <= q90, and they cross on ~1% of
  predictions (measured over 236k rows / 40 stations). The API repairs this
  at inference — sorts the bounds, widens to contain the prediction, and
  flags `confidence_interval_ft.adjusted`. Interval *calibration* is fine:
  80–81.5% coverage against a nominal 80% (v8; v5 was 76.6–79.2%). Don't "fix" the training in
  response to a crossed interval; fix it only if coverage drifts.
- **NWS beat this model on Flash Flood Warning lead time on all three
  events.** Any "we warn earlier than NWS" claim is unsupported; the
  defensible claim is specificity, not speed. Full analysis and the
  correct framing are in `docs/nws_baseline_comparison.md`. Re-read it
  before writing pitch material.
- **~~The comprehensive backtest hardcodes the training sample fraction~~ —
  fixed 2026-08-11.** `scripts/20` and `scripts/23` now import
  `SAMPLE_FRACTION` and `WEAK_THRESHOLD_SOURCES` directly from
  `scripts/13_train_forecast_model.py` instead of keeping hand-maintained
  copies. The copies had drifted once already (frac 0.10 vs 0.05), silently
  breaking script 20's "unseen data" guarantee with no visible error, and
  happened not to matter purely by luck of how pandas' seeded sampling
  nests. Changing the fraction in script 13 now propagates automatically.
  **Do not reintroduce a literal fraction in either script.**
- **Importing `scripts/13` no longer requires the external drive.** Its
  output-directory `mkdir` calls moved from module scope into
  `_ensure_output_dirs()`, called from `run()`. Keep it that way — scripts
  20 and 23 import that module purely for constants, and a module-level
  `mkdir` on a dangling symlink fails with a confusing FileExistsError
  about a path that doesn't exist.
