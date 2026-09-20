# Fallback Flood Thresholds — Recalibration (September 2026)

Severity in this system is a gage height compared against that gauge's flood
stages. 366 of 800 Texas gauges have stages designated by the NWS. The other
434 do not, so script 11 estimates them — and for two years it estimated them
badly enough that the map was unusable on an ordinary day.

This documents what was wrong, what replaced it, how well the replacement
works, and what it still cannot do.

## 1. The symptom

On 2026-09-19, with **zero active NWS alerts of any kind in Texas**, the API
reported:

| | NONE | LOW | MODERATE | HIGH | CRITICAL |
|---|---|---|---|---|---|
| 332 gauges with official NWS stages | 332 | 0 | 0 | 0 | 0 |
| 372 gauges with estimated stages | 290 | 27 | 31 | 12 | 12 |

Every gauge with a real flood stage read NONE, correctly. 55 estimated gauges
read MODERATE or worse, including 12 CRITICAL. Turtle Creek at Dallas — in
the county this project is pitched to — read MODERATE.

## 2. The cause

The retired rule set each gauge's stages at percentiles of its own hourly
record: action at the 60th, minor 75th, moderate 88th, major 95th. So by
construction, every estimated gauge sits at or above:

- "action stage" ~40% of the time,
- "major flood stage" ~5% of the time — roughly 438 hours a year.

"CRITICAL" meant "this gauge is higher than it usually is," not "this gauge
is flooding." Boggy Creek at Manor Rd in Austin had its major stage at
1.10 ft against a median of 0.96 ft — 1.7 inches above normal — while its
record flood reached 10.4 ft.

Measured where real stages exist, real NWS stages sit far higher in a gauge's
own distribution (median over 342 gauges):

| Stage | Percentile of hours | Hours/year at or above | Reached in |
|---|---|---|---|
| Action | 99.6th | ~34 | ~50% of years |
| Minor | 99.9th | ~9 | ~29% of years |
| Moderate | 99.98th | ~1.6 | ~11% of years |
| Major | at/above the 19-year record max | ~0 | <5% of years |

The retired rule put action stage roughly 100× too low in exceedance terms.

## 3. The replacement

Each stage is placed at the position within the gauge's own record that real
NWS stages occupy at real NWS gauges:

```
stage = median + RANGE_SCALE * position * (max - median)
```

- `position` is the median over all direct-matched NWS gauges with a year of
  history: **action 0.541, minor 0.717, moderate 0.896, major 1.068.**
  A real major flood stage typically sits just *above* the highest reading on
  record, which is why the retired rule's 95th percentile was so far off.
- `RANGE_SCALE = 0.9`. Median-unbiased stage estimates are not label-unbiased:
  an estimate set too high misses every hour of a flood, and long records
  whose max is a once-in-decades event push estimates up. At 1.0 the estimates
  caught only ~28% of real HIGH+ hours. See §5.
- Fitting uses only readings before `THRESHOLD_FIT_END` (2023-11-18), so a
  flood inside the model's test period cannot move a threshold. Gauges with
  under a year of pre-cutoff history fall back to their full record and are
  tagged `calibrated_recent` so they stay separable in every backtest.

## 4. How it was validated

`scripts/26_validate_fallback_stages.py`. There is no ground truth at gauges
without official stages, so the test uses the gauges that have them: pretend
each NWS gauge has none, estimate its stages from every *other* NWS gauge
(leave-one-out), and score the resulting hourly severity labels against the
labels its real stages produce.

Two disjoint time windows, so nothing is tuned and tested on the same data:

- **tuning** — fit before 2019, score 2019 → 2023-11-18. This is where
  `RANGE_SCALE` was chosen, entirely inside the training period.
- **held out** — fit before 2023-11-18, score after. Reported below.

## 5. Results

Held out, 297 NWS gauges, hours after 2023-11-18. `full` fits on the whole
pre-cutoff record; `short` on the last 5 years only, which is closer to what
many estimated gauges actually have.

| Rule | HIGH+ precision | HIGH+ recall | HIGH+ F1 | False HIGH+ hours per gauge-year (median / p90) |
|---|---|---|---|---|
| Retired percentile rule | 0.017 | 1.000 | 0.033 | 932 / 2,332 |
| Calibrated, full record | 0.291 | 0.575 | 0.386 | **0.0** / 69.8 |
| Calibrated, 5-yr record | 0.246 | 0.847 | 0.381 | 4.7 / 163.2 |

The retired rule caught everything because it called almost everything: ~98%
of its HIGH+ calls were wrong, and a median gauge spent about 932 hours a
year in a false HIGH+ state.

`RANGE_SCALE` tuning (tuning window, `short` fit), showing the knee:

| Scale | HIGH+ precision | HIGH+ recall | HIGH+ F1 | False HIGH+ h/gauge-yr (median) |
|---|---|---|---|---|
| 0.7 | 0.132 | 0.900 | 0.230 | 6.6 |
| 0.8 | 0.184 | 0.767 | 0.297 | 1.6 |
| **0.9** | **0.269** | **0.617** | **0.374** | **0.0** |
| 1.0 | 0.289 | 0.269 | 0.279 | 0.0 |

0.9 maximizes F1 in both fit regimes. 0.8 is the option if recall is later
judged more important than alert fatigue — it buys recall 0.77 for roughly
4× the false-alarm tail. That is a policy choice, not a modeling one, and it
is one constant in `scripts/11`.

## 6. What this does not fix

**Estimated stages are still weak, and they always will be.** HIGH+ F1 of
0.39 means these thresholds are loosely right, not right. Where a river
floods depends on channel geometry, bank height, and what is built in the
floodplain — none of which is visible in a record of water levels. A gauge's
own history cannot tell you the elevation at which water reaches a road.

Concretely, at gauges without official stages:

- about 4 in 10 real HIGH+ hours are missed (full-record fits),
- about 3 in 4 HIGH+ calls are still wrong in the leave-one-out test.

They remain `threshold_confidence: "estimated"` in the API and are labeled
as such in the dashboard. **An estimated CRITICAL is not an NWS-grade alert
and must never be presented as one.** Any claim made to an emergency manager
should rest on the 366 official-stage gauges.

The 17 `default` stations (no usable gauge history at all) still get generic
5/10/15/20 ft stages. They have no data to calibrate against and are not in
the training set.

## 7. Knock-on effects

- **The dataset and model were rebuilt** (scripts 12 and 13) — thresholds
  define both the severity labels and several features.
- **Published severity F1 fell from 0.879 to 0.788**, and that is an
  improvement, not a regression: v4's number was mostly measuring the easy
  percentile labels. On gauges with real NWS stages, HIGH F1 rose 0.769 →
  0.866 and CRITICAL F1 rose 0.700 → 0.851 at T+1h. See
  `docs/model_maintenance_policy.md`.
- **Reported false-alarm rates changed meaning.** The 5.2% CRITICAL figure
  previously published was measured against percentile labels; on official
  stages v4's real CRITICAL false-alarm rate was 37.4%. v5's is 10.6% at the
  same recall. See `docs/nws_baseline_comparison.md` §5a.

## 8. Two bugs found on the way

- **Ten-digit site numbers were silently mis-handled.** `_station_index.csv`
  strips leading zeros, so `0810464660` became `810464660`, and `zfill(8)`
  could not restore it. Five gauges therefore looked like they had no data
  and received generic 5/10/15/20 ft stages — against everyday levels above
  20 ft, i.e. permanently CRITICAL. This is where the backtest's bogus
  "default source, CRITICAL F1 = 1.000" came from. Fixed in `iv_path()`.
- **Script 12 invented thresholds for unknown stations.** A station missing
  from `flood_stages.csv` silently got 5/10/15/20 ft. It now skips the
  station with a warning; one station (`08401900`) is affected and is no
  longer in the dataset.
