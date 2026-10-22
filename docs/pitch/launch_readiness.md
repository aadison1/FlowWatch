# FlowWatch — launch readiness, 21 October 2026

Six-hour flood forecasts for every USGS river gauge in Texas, refreshed every
15 minutes, with one page per flood at gauges that have official NWS flood
stages. It complements NWS warnings and is not faster than them.

## Status

- **Live and running end to end:** forecasts, dashboard and paging. It runs on
  a laptop today. On 21 Oct it forecast 748 of 800 gauges, with the latest
  sweep 61 s old.
- **System check, 21 Oct 2026, 22:20 CDT:** 25 of 25 checks passed
  (`logs/49_prelaunch_20261021.log`).
- **Tests:** 374 automated tests on the forecast and paging code and 46 on the
  dashboard. CI passes on every change, including a full deploy to a fresh
  Ubuntu server, an update, and a rollback.
- **Re-validated 21 Oct:** every published number was regenerated from
  scratch on the current code (`scripts/84_full_validation.sh`).
  - Matched exactly: the model's accuracy on unseen data, its probability
    calibration, the backtest of the paging rule against NWS, Dallas, the live
    replay of all 303 floods, and Kerr County.
  - Moved: the live false-alarm rate, from 47.5% to 46.9%, and Dallas, from
    57% to 59%. The replay now uses the paging system's actual 2-hour rule for
    closing an alert.

## The numbers (live, on floods the model never saw)

336 official-stage gauges, 304 moderate floods (303 replayable live),
November 2023 – July 2026.

| | FlowWatch live | With instant data | NWS river warnings |
|---|---|---|---|
| Floods warned before onset | **86.8%** | — | 67% |
| Warned ≥ 1 h ahead | **78.9%** | 92.4% | — |
| Median lead | **3 h** | 4 h | 11.8 h |
| False alarms | **46.9%** | 47.3% | 26.7% |

- **Dallas County** (5 official gauges, 9 floods, 8 of them White Rock Creek):
  - 2 of 9 paged before onset live, both at least an hour ahead; 5 more
    within 15 minutes of onset. With instant data, 7 of 9 at least an hour
    ahead.
  - False alarms: **59%** live (13 of 22 pages), 61% with instant data. None
    came on a quiet river; most were near-misses with the river already in
    minor flooding.
- **Kerr County, July 2025:** Kerrville paged about 1¼ h and Comfort about
  2¾ h before onset, by the upstream-flood rule, which was designed after
  this flood. Hunt was paged ½–1 h after onset.
- **Threshold dial (live):**
  - 30%: 73.6% ≥ 1 h ahead, 37–41% false.
  - 50%: 63.4% ≥ 1 h ahead, 75.9% before onset, 23–24% false.
- **Accuracy:**
  - Height error 0.017 ft one hour ahead, 0.096 ft six hours ahead.
  - Probabilities are calibrated: a stated 25% comes true 26–28% of the time.

Sources: `data/live_path_operation.json`, `data/live_far_full.json`,
`data/live_paging_hold*.json`, `data/combined_stream_live.json`; the full
table is at the end of `docs/pitch/dallas_em_pitch.md`.

## Known limits

- Not faster than NWS (median 3 h against NWS's 11.8 h).
- No warning on flash creeks like Wimberley or Hunt.
- A frozen sensor reads as healthy, except where NWS has a current forecast to compare against.
- Six-hour heights do worse than "stays put" on about one moving gauge in four.
- It has never paged through a real moderate flood live — that's what the shadow pilot is for.

## What is left before production

1. **Hosting (Aadi's decision).** A ~$6/month server, deployed with one
   command (`docs/go_live.md`), plus two free healthchecks.io checks.
   Until then it runs on a laptop.
2. **Sending the email (Aadi's decision).** Cover email, one-pager and deck
   (`docs/pitch/SUBMISSION.md`).
3. **A shadow pilot through the first real event.** Pages go to a test inbox
   or channel alongside the office's normal workflow, followed by a debrief.
