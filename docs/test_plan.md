# Test plan — week of 2026-10-12

The model is v8 (deployed 2026-10-07). This week is about proving the **system** does
what the docs say, on real data, and finding what breaks before a judge or an
emergency manager does. Every item has a command and a pass criterion; log
results in the table at the bottom as you go.

Run everything from a runtime bundle (`scripts/48_serve.py`), not the drive,
except where a step says it needs the drive.

---

## Day 1 — automated suites and a clean start

| # | What | Command | Pass |
|---|---|---|---|
| 1.1 | Python suite | `python3 -m pytest tests/ -q` | all pass (244+) |
| 1.2 | Dashboard suite | `cd web && CI=true npx react-scripts test --watchAll=false` | all pass (20+) |
| 1.3 | Bundle complete | `python3 scripts/27_export_runtime_bundle.py ~/flowwatch-runtime --check` | exit 0 |
| 1.4 | Cold start | `python3 scripts/48_serve.py` with the drive **unplugged** | "API ready" in < 60 s |
| 1.5 | System check, fresh | `python3 scripts/49_system_check.py --skip-slow` right after start | only WARNs are the not-yet-landed sweep |
| 1.6 | System check, warm | same, ~25 min later, without `--skip-slow` | 0 FAIL |
| 1.7 | Train/serve parity | `FLOODWATCH_MODELS_DIR=~/flowwatch-runtime/models python3 scripts/53_feature_parity_scan.py` (drive) | exit 0: no feature out of range at > 10% of gauges |

## Day 2 — soak: leave it running 24 h

| # | What | How | Pass |
|---|---|---|---|
| 2.1 | Stays up | `logs/serve.log` | no unexplained API restarts |
| 2.2 | Sweep keeps pace | `grep "phases" logs/serve_api.log` | total < 900 s per sweep, or the slow phase is named |
| 2.3 | Coverage holds | `grep "stations forecast" logs/serve_api.log` | ≥ 85% every sweep; any "failed" count explained |
| 2.4 | Memory flat | `ps -o rss -p <api pid>` every few hours | no steady climb |
| 2.5 | Check every 6 h | `scripts/49 --json logs/check_<time>.json` | 0 FAIL each time |

## Day 3 — dashboard, by hand and by browser

Open `http://localhost:8001/app/`. For each, note pass/fail and a screenshot:

- [ ] Map loads with gauges coloured by severity; legend matches colours
- [ ] Time slider: Now → T+6h scrubs smoothly; colours never blend between categories
- [ ] Map freshness label reports the **older** of the two layers
- [ ] Search finds Trinity Rv at Dallas, Buffalo Bayou, Blanco at Wimberley
- [ ] Forecast panel: staff gauge, all 6 hours, depth, confidence, interval, severity source
- [ ] An hour where the classifier disagrees shows ◆ with its call (▲ "classifier-escalated" appears only under `SEVERITY_RULE=hybrid`); each hour shows its chance of moderate flooding
- [ ] An estimated-stage gauge is visibly marked as estimated
- [ ] A LIMITED-horizon gauge (e.g. White Rk Ck) shows its reliable horizon
- [ ] Counties panel: Dallas shows "N of 18 in this sweep", worst gauge first
- [ ] Model badge: F1 from **unseen time**, tooltip names the measurement
- [ ] Phone width (Chrome devtools, 390 px): usable, no horizontal scroll
- [ ] Stop the API with the page open: page says offline, does not show stale data as live

## Day 4 — alerting

| # | What | How | Pass |
|---|---|---|---|
| 4.1 | Dry run on live data | `python3 scripts/33_alert_dispatcher.py --dry-run` | runs, numbers plausible vs §5p (~0.7 pages/official gauge-yr) |
| 4.2 | Real floods replayed | `python3 scripts/34_replay_alerts.py` (drive) | Harvey/Memorial Day/Halloween: one NEW per episode, reminders not repeats |
| 4.2b | Probability pages read right | dry-run with `--min-probability 0.05 --include-estimated --confirm-minutes 0` on a county with a nonzero chance | message reads "N% chance of moderate flooding in Xh at …" and carries `flood_probability_pct` |
| 4.3 | Webhook end to end | run a local receiver (`python3 -m http.server` won't do — use `nc -l 9999`) and `--webhook http://localhost:9999` | payload arrives, contains TX-FloodForecast-1.0 |
| 4.4 | Stale sweep refusal | stop the API's refresh (or wait out a USGS outage) | dispatcher exits 3, says why |
| 4.5 | County that can't be polled | `--counties 48113,99999` | exits non-zero naming 99999, still dispatches Dallas |
| 4.5b | Severity rule in force | `curl localhost:8001/live/08057000` | every hour's `severity_source` is `height-forecast` (default `SEVERITY_RULE=height`; `classifier-escalated` appears only under `hybrid`), and every hour carries `flood_probability` |
| 4.5c | Rule comparison still holds | `python3 scripts/47_gated_alert_stream.py --bundle v8=models/forecast_model_xgb.pkl --rules prob20,prob30,prob50,shipped --combined --floors 25 --stations-from data/nws_false_alarm_rate.json` (drive, ~30 min) | prob20 ≈ 92% of floods warned ≥ 1 h ahead at FAR ≈ 47%, median lead 4 h; prob50 FAR ≈ 20% (matches `docs/figures/warning_vs_false_alarms.csv`) |
| 4.6 | Persistence rule | `pytest tests/test_alert_dispatcher.py -k confirm` and read a dry-run log for "held for confirmation" | long-horizon HIGH held, CRITICAL and < 4 h never |

## Day 5 — failure injection

| # | Break this | Expected |
|---|---|---|
| 5.1 | Kill the API process (`kill <pid>`) | scripts/48 restarts it within ~30 s, logs it |
| 5.2 | Wi-Fi off for 10 min | forecasts degrade with data_quality STALE/OUTAGE, confidence capped; nothing crashes; recovers when back |
| 5.3 | Unplug NO NAME while serving | **nothing happens** (bundle) |
| 5.4 | Corrupt `<bundle>/var/alert_state.json` | dispatcher warns, starts fresh, keeps running |
| 5.5 | Fuzz the API | `python3 scripts/21_api_fuzz_test.py` | no 500s |

## Day 6 — numbers audit

Every number in `docs/model_scorecard.md` and the pitch must trace to a log
or JSON produced by a script on the v8 bundle. Go line by line:

- [ ] Holdout F1 table → `data/holdout_live.json` / `logs/post_retrain_45.log`
- [ ] Height accuracy (v8) → `models/forecast_model_xgb.pkl` `height_models_eval`, `data/raw/gauge_model_skill_v8.csv`
- [ ] Severity rules on unseen time → `data/severity_rule_holdout.json` (scripts/57)
- [ ] Dispatcher stream, lead by kind of flood → `data/combined_stream_bykind_v8.json` (scripts/47 --combined)
- [ ] Height-confidence calibration → `data/height_confidence_calibration.json` (scripts/58)
- [ ] Episode FAR/POD → `data/episode_false_alarms.json`
- [ ] Model vs NWS → `data/gated_alert_stream_nws336.json` + `data/nws_false_alarm_rate.json`
- [ ] Calibration → `data/confidence_calibration.json`
- [ ] Three named floods → `logs/post_retrain_18.log` (and they are **in-sample** — say so)
- [ ] Nothing anywhere quotes `scripts/20` numbers as performance
- [ ] No false-alarm or detection figure is quoted without its lead time
- [ ] The named-flood lead times (scripts/18, 34) are called in-sample wherever quoted

## Day 7 — hosting (needs a decision first)

Pick a host (see `docs/deploy.md`), build the image once, then repeat 1.5–1.6
and 2.5 against the hosted URL.

---

## Results log

| Date | Item | Result | Notes |
|---|---|---|---|
| 2026-10-07 | 1.1 / 1.2 | pass | 244 pytest, 25 jest |
| 2026-10-07 | 1.5 / 1.6 | pass | 19/19 on the live system, v8, probability alerting |
| 2026-10-07 | 1.7 | pass | worst feature out of range at 5.1% of gauges (record-low water) |
| 2026-10-07 | 4.3 | pass | page received over a local webhook with its probability and the TX-FloodForecast-1.0 payload |
| 2026-10-07 | 5.1 | pass | API SIGKILLed; scripts/48 restarted it, back in 10 s |
| 2026-10-07 | 5.4 | pass | corrupt alert state: warned, started fresh, rewrote a valid file |
| 2026-10-07 | 5.5 | pass | fuzz 85/85 after the probability changes |
| 2026-10-07 | 1.3 | pass | bundle check exit 0 |
| 2026-10-07 | 4.5 | pass | exit 6, names 99999, says "not an all-clear", Dallas still polled |
| 2026-10-07 | 4.5b | pass | 08057000: all hours `height-forecast`, each with `flood_probability` |
| 2026-10-07 | 4.6 (unit half) | pass | `-k confirm` passes; the dry-run-log half needs a live HIGH forecast |
| 2026-10-07 | 3 (search) | **fail → fixed** | results list was clipped invisible by its scrolling panel; "Wimberley" quick button opened Guadalupe nr Spring Branch. In-flow list, word match, arrow/Enter keys, 3 jest tests |
| 2026-10-07 | 3 (panel) | **fail → fixed** | map zoom buttons printed over the drawer's confidence column; controls now slide left of an open drawer |
| 2026-10-07 | 3 (offline) | **fail → fixed** | header said "Service offline" while the slider still said "Live reading"; now "Last reading · offline" |
| 2026-10-07 | 3 (load, phone, counties) | pass | headless Chromium: no console errors, no horizontal scroll at 390/1440 px, Dallas "N of 18 in this sweep", `est.` tags |
| 2026-10-07 | 3 (LIMITED, phone drawer, freshness) | pass | White Rk Ck shows "Reliable to +4h", +5/+6h at reduced confidence; phone drawer full-screen, search → drawer, no horizontal scroll; header and slider ages agree |
| 2026-10-07 | 6 (numbers audit) | **40 findings → fixed** | v5/v7/old-rule figures presented as current, rates without lead time, unlabelled in-sample floods, scripts/20 pointers; badge now shows the alert record |
| 2026-10-07 | system check | fixed | `/alerts/dallas` printed the response's key count as "9 at WARNING+" |
| 2026-10-08 | dispatcher, disk full | **fail → fixed** | 10-07 a training run filled the disk; dispatcher died writing state (ENOSPC). Audit log was written *before* the webhook, so a page would have been lost, along with every later page that cycle. Pages now go first, delivery is tracked, a page that reached nobody retries next cycle, exit 7 |
| 2026-10-08 | 1.5 cold start | **fail → fixed** | after an overnight shutdown the 20 h-old disk cache read FAIL while the first sweep ran; now WARN while a first sweep is running, FAIL only if none is. 19/19 after restart |
| 2026-10-08 | 2.3 coverage | pass, explained | 715–716/800 every sweep; the "35 failed" were the elevation-datum gauges refused by design, now logged as such (0 failed). Sweeps 77–272 s (was ~1226 s in September) |
| 2026-10-08 | 5.1 | pass | API killed twice; back in 9 s both times |
| 2026-10-08 | 4.1 | pass | live dry run: 0 pages statewide on default gates |
| 2026-10-08 | live event | observed | NWS Brownsville Flood Advisories 10-07 17:28–21:00 CDT. Cameron Co Ditch 1 peaked 9.24 ft 21:30 (est. major 7.85), North Main Drain 3.03 ft (est. major 2.97), still high 19 h later. All four gauges run on estimated stages, so the default dispatcher correctly paged nothing; with `--include-estimated` they page HIGH/CRITICAL "now". Resaca del Rancho Viejo reads CRITICAL off a 0.26 ft action→major band (the known sub-foot-band case) |
| 2026-10-09 | 2.1–2.3 soak (20 h) | pass | 10-08 15:48 → 10-09 11:55: no unexplained restarts (only the 2 deliberate kills); 80 dispatch cycles, all clean; ~80 sweeps at 70–310 s (all < 900 s); coverage 714–715/800 (89%) every sweep, 0 failed; the only log errors were USGS 503s absorbed by the retry and a pydantic deprecation (fixed) |
| 2026-10-09 | 2.4 memory | **in progress** | API footprint 697 MB at 20 h (RSS is misleading: most of it is swapped). A footprint logger writes `logs/soak_memory.log` every 30 min from the 11:55 restart |
| 2026-10-09 | 4.4 | pass | `--max-sweep-age-s 5` against an 816 s-old sweep: exit 3, "Refusing to dispatch: alerting from a stale sweep would report quiet rivers during a live flood" |
| 2026-10-09 | exit 7 live | pass | real (non-dry) dispatch with a dead webhook, throwaway state: cycles 1–2 exit 7, "reached nobody; will retry", no episode recorded; cycle 3 against a 200-responding receiver delivered all 4 pages once (TX-FloodForecast-1.0 in each), cycle 4 silent |
| 2026-10-09 | 4.2b | **fail → fixed** | pages read "0% chance of moderate/major flooding". Three defects: a CRITICAL page quoted P(major) at the hour P(moderate) crossed; pages fired on the snapshot but quoted a fresher /live fetch; and a failed /live fetch silently skipped a tripped gauge. Now re-decided on the fresh forecast, quoting the hour that set the severity, and paged from the snapshot if the fetch fails. After the fix: "1% chance of moderate flooding in 6h at North Main Drain…" at a 1% test threshold. 3 new tests (263 total) |
| 2026-10-09 | 4.2 | pass | `scripts/34 --rule prob20 --events all` on v8: Wimberley 0 h, Harvey 16 h, Onion Ck 0 h (in-sample), Kerr Hunt/Kerrville/Comfort 0 h (unseen); exactly one NEW per episode, then escalations/reminders; 18 messages across 2,412 polls. `data/alert_replay_v8_prob20_20261009.json` |
| 2026-10-09 | 5.3 | pass | NO NAME force-unmounted while serving (`data/` dangling): 19/19, /live 200 in 0.26 s, next full sweep 714/800, 0 failed, snapshot persisted |
| 2026-10-09 | 1.4 | pass | API killed with the drive off: model loaded, 800 stations, 12 s after the kill (incl. 5 s backoff) |
| 2026-10-09 | drive | **needs a replug** | after the forced unmount, `diskutil mount` failed and the drive then dropped off the USB bus entirely (absent from `diskutil list`). Nothing was writing to it. Blocks 4.5c and the drive-side Day 6 trace until replugged |
| 2026-10-09 | 3 (legend, slider, panel, probability, LIMITED, counties, badge) | pass | legend swatches match the API colours exactly (#2E7D32/#F9A825/#EF6C00/#D32F2F/#4A148C, read from the DOM); slider: T+4.4h "Interpolated between real hourly forecasts", T+6.0h "Model forecast", only legend colours; panel: 6 hours with height, depth vs action, severity, confidence, ◔ at reduced-confidence hours, SHAP; "1% / 2% / 6% / 6% chance of moderate flooding" on North Main Drain; White Rk Ck "Reliable to +4h at this gauge"; an adjusted interval reads "range unreliable"; Dallas "18 of 18 gauges in this sweep · 5 on official NWS stages"; badge tooltip from /health, "Measured by: scripts/47 --combined, on time after the training cutoff" |
| 2026-10-09 | 3 (estimated marking) | **fail → fixed** | an estimated-stage gauge said so only in a footnote under the SHAP list; now an ESTIMATED STAGES tag beside the severity at the top |
| 2026-10-09 | 3 (drawer layout) | **fail → fixed** | with the drawer open the zoom buttons printed over the slider readout, and the slider (centred on the window) ran under the drawer; zoom lifted, slider centred on the visible map |
| 2026-10-09 | 3 (phone) | pass, at 454 px | Chrome will not size a window below 454 px; mobile layout, no horizontal scroll (scrollWidth = innerWidth). 390 px still to check in devtools device mode |
| 2026-10-09 | build gotcha | noted | a plain `npm run build` drops `scripts/48`'s build stamp and env; rebuild with `scripts/48`'s `build_web(force=True)` (or restart 48) |
| 2026-10-09 | 4.6 (dry-run half) | pass | 5% test threshold: "08474320 HIGH at T+5h held for confirmation (… needs 60 min)", while a CRITICAL "now" paged undelayed |
| 2026-10-09 | 2.5 | in progress | `scripts/49 --json` every 6 h × 5 from 12:26 (`logs/soak_checks.log`); first: exit 0 |
| 2026-10-09 | 6 (re-check of docs changed since the audit) | pass, 2 items pending the drive | §5q table (FAR 46.9/63.4/49.3/47.9%, false pages 268/529/296/279, quiet 1/20/8/4%, warned 91.8→92.4%, CRITICAL 85→88%, fast 60→64%) traces to `logs/47_upstream*.log`; v9 table and MAE (0.0960 vs 0.0957) to `logs/47_v8_v9.log`, `logs/56_v9_upstream_rel.log`; Kerr 0 h ×3 re-measured today. Pending replug: Kerr NWS warning leads (1.8/0.4/2.6 h) and the model's Kerrville/Comfort forecasts, which live in `data/alert_replay_kerr2025_v8.json` |
| 2026-10-09 | 3 (phone, 390 px) | pass | dashboard in a 390 px same-origin iframe: mobile layout, scrollWidth = innerWidth (388 inside the border), no horizontal scroll |
| 2026-10-09 | EM payload | **fail → fixed** | `risk_pct` was a fixed per-class value (NONE = 5%) printed beside a calibrated `flood_probability` of 0.0; now equals P(moderate) where a moderate stage exists, with `risk_basis`. Verified live on 08474320: 0/0/0.5/1.5/5.6/5.7 both ways |
| 2026-10-09 | 1.1 without the drive | **fail → fixed** | one test needed the drive: `scripts/12`'s module-level mkdir broke importing 18/34 on a dangling symlink; moved into `run()`. 264 pass with NO NAME unplugged |
| 2026-10-09 | soak restart | noted | API restarted 12:32 onto the day's fixes; the 24 h memory/check series counts from there (`logs/soak_memory.log`, `logs/soak_checks.log`) |
| 2026-10-09 | drive | replugged, intact | remounted as disk4s1; live model and `combined_stream_live.json` byte-identical (sha256) to the bundle copies; 735 dataset files; key JSONs parse |
| 2026-10-09 | 4.5c | pass, exact | fresh `scripts/47 --combined` run on v8, NWS's 336 gauges: prob20 46.9% FAR / 91.8% ≥ 1 h / 4 h; prob30 37.0% / 89.1% / 3 h; prob50 20.4% / 85.2% / 2 h; old severity rule 46.8% / 79.6% / 2 h; quiet-river false pages 1% / 1% / 0% / 10%. Peak 965 MB while serving, under a disk-space watchdog. `data/combined_stream_4_5c_20261009.json`, `logs/test_4_5c.log` |
| 2026-10-09 | 6 (drive-side trace) | pass, 1 gap fixed | Dallas pitch numbers all match `data/combined_stream_dallas_v8.json` (7/9, 1 h, 65.4% = 17 of 26 pages, 0 quiet, 14/17 minor, 1.10 ft, White Rock 10; at 50%: 9 false, 5/9, **50% FAR**, now stated in the pitch). Kerr NWS leads match `data/alert_replay_kerr2025_v8.json` (FF.W 1.77/0.43/2.6 h; FL.W −0.32/1.97/3.92 h). The model's Kerrville 5.4 ft / Comfort 3.8 ft (+3h) and 7.5 ft (+6h) forecasts had **no saved source**: reproduced exactly by the new `scripts/62` → `logs/62_kerr_forecast_trace.log` |
| 2026-10-10 | 2.1–2.5 soak (26 h) | pass | API pid unchanged 12:32 → 14:11 next day (no restarts); footprint 685 → 692 MB (flat; 704 max); 5 of 5 six-hourly `scripts/49` runs exit 0; every dispatch cycle clean |
| 2026-10-10 | 5.2 Wi-Fi off | skipped | not run: turning Wi-Fi off cuts the operator session. The outage path (STALE/OUTAGE, confidence caps, `gauge_dark_while_rising`) is covered by `tests/test_data_quality.py`, and USGS 503s were absorbed live throughout the soak |
| 2026-10-11 | paging decision | shipped | τ stays 0.20: Dallas at 0.30 warns the same 7/9 floods for 15 vs 17 false pages (noise on 9 floods), while statewide 0.30 drops fast-rising floods warned ≥ 1 h from 60% to 51% (`logs/47_dallas_tau.log`, `logs/47_live_upwave.log`). Upstream-wave paging turned ON (Aadi approved): statewide 92.4% ≥ 1 h, 4 h, FAR 47.9%, CRITICAL 88%, fast-rising 64%, 279 false (4% quiet); Dallas unchanged. Badge, README, scorecard, §5q/§6, figures and pitch updated; `data/combined_stream_live.json` = the shipped stream (previous kept as `combined_stream_live_v8_prob20_pre_upwave.json`) |
| 2026-10-11 | final system check | pass | full `scripts/49` (not --skip-slow): 20/20 on v8 with upstream-wave paging on; badge serves the shipped stream (92.4% / 4 h / 47.9%); 714/800 gauges, sweep 435 s old; Dallas county forecast 1 s. `logs/final_check_20261011.json` |
| 2026-10-12 | elevation-datum gauges live | pass, paging unvalidated | bundle `--check` complete and byte-identical to the drive (`datum_offsets.csv`, static features, slot layout); statewide 747/800, 0 refused (was 713, ~35 refused). Official elevation gauges forecast live in their own datum: Hurricane Bayou 255.84, Caney 218.96, Mathis 275.11, Carters 240.58, Grassy 218.56 ft; Little Bernard 180.87 (never needed the shift); New Year Ck absent — USGS sensor reporting -999999 'Eqp'. **Their paging is unvalidated: none reached moderate stage after the training cutoff** (`scripts/65 score`: 42/45 beat persistence, MAE 0.019 ft T+1h). Also fixed: `/stations` labelled 4 gauges with no NWS action stage as "reports water-surface elevation" (2 of them forecast every sweep) — now 0 of 800 flagged |
| 2026-10-12 | final system check | pass | full `scripts/49` (not --skip-slow), 03:54Z 10-13: 20/20 on v8, upstream-wave paging on; 747/800 gauges (93%, incl. the elevation-datum gauges), 0 of 800 flagged unsupported; 274 pytest + 28 jest green; `logs/49_final_20261012.log`. Pitch cover claim verified against Han & Sharif (2021)'s abstract |
| 2026-10-13 | pre-submission check | pass | full `scripts/49` (not --skip-slow): 20/20; 750/800 gauges this sweep (747 on 10-12 — varies with which USGS sensors report); 274 pytest + 28 jest green; `scripts/60` figures regenerate byte-identical and show the shipped stream (92.4% / 47.9%, upstream wave on); `logs/49_final_20261013.log`. Pitch materials re-traced number by number; Kerr routing lead (Kerrville 2 h, Comfort 3 h) now reproducible via `scripts/68` |
| 2026-10-14 | reliable-horizon gate shipped | pass | `scripts/70` then `scripts/47` (rule `prob20rhupf6`, now the dispatcher default): statewide 47.9% → 47.3% FAR (279 → 273 false), 92.4% ≥ 1 h unchanged, 65.5% → 65.1% ≥ 3 h; Dallas 17 → 14 false (65.4% → 60.9%), 7/9 unchanged. `data/combined_stream_live.json` regenerated (previous kept as `_pre_rhgate_20261014`), figures regenerated, bundle re-exported, API restarted: /health badge 92.4% / 47.3%; dispatcher dry run clean; 279 pytest green. Second seed of §5s: 3× rows a wash, no retrain |
| 2026-10-14 | map accuracy: unrated stages | pass | 21 estimated gauges with ladders < 1.5 ft (narrower than any NWS ladder in Texas) now `unrated`: live snapshot carries 21; `/live/08474115` alert_level NOT_RATED in response and EM payload; dashboard checked in the browser — grey marker, header NOT RATED, no FLOOD WARNING banner. Stage audit (`scripts/71`): 350/352 official stages match NWS today. 281 pytest + 29 jest |
| 2026-10-14 | live lead time (USGS latency) | **finding, published numbers revised** | `scripts/73`: newest USGS reading a median 72 min old at official gauges (p10 57, p90 102; API matches USGS exactly). Backtest leads assume instant data, so real warning = backtest − 1.25–2 h: statewide 65% ≥ 1 h (was 92.4%), 65–80% before onset (NWS 67%), median 2–2.75 h (was 4); Dallas 2 of 9 before onset, 1 of 9 ≥ 1 h (was 7 of 9). §5u; pitch, deck, one-pager (1 page), demo, scorecard, README, alerting.md, figure, `/health` (`live_operation`) and badge updated. Also fixed: forecast valid times stamped from the clock, now from the reading (Trinity: reading 21:30, T+1 22:30); pages say "by HH:MM UTC". 283 pytest + 29 jest |
| 2026-10-14 | live lead time, corrected | revised | The 72-min figure above was one sample at the top of the hourly transmission cycle. Time-averaged over a full cycle (`scripts/73`, 5 samples; confirmed by 14 samples over 3¼ h, 4,900 gauge-readings: same 1.21 h): newest reading a median 42 min old when the system decides (IQR 27–57). With 0.5 h hourly-mean alignment, real lead = backtest − 1.2 h (1.0–1.5). Live: statewide 80% before onset (80–92%; NWS 67%), 65% ≥ 1 h (65–80%), median 2.8 h (2.5–3.0); Dallas 2 of 9 before onset, 5 more within minutes of onset, 1 of 9 ≥ 1 h; Kerrville ~¾ h, Comfort ~1¾ h. "More floods before onset than NWS" holds live; every doc, the deck (v15), `/health` and the badge carry these |
| 2026-10-15 | production hardening + live verification | pass | Clean-room deploy (fresh venv from requirements.txt, image layout, bundle only): `scripts/49` 20/20, peak RSS 561 MB. Heartbeat (`FLOODWATCH_HEARTBEAT_URL`), dispatcher status in /health (+49 check), log rotation, endpoint caches (/live 0.35 → 0.009 s cached), `--test-page`, Central-time pages and dashboard. Live verification over 20 h (82 snapshots): model beats persistence at T+1..T+6h, 15–20% lower error where rivers moved; class right 99.3–99.9%. 290 pytest + 31 jest; CI green |
| 2026-10-15 | container image in CI + continuous live verification | pass | New CI job builds and boots the real image (fixture bundle): healthy; its first run caught two dashboard build failures only a clean `npm ci` shows (fixed). Supervisor now records every sweep and scores hourly: first rolling score 84 snapshots, T+1h live MAE 0.027 vs persistence 0.030 ft (moving rivers 0.56 vs 0.71). `scripts/49` 21/21 incl. new dispatcher-running and live-verification checks |
| 2026-10-15 | page delivery end to end + final check | pass | Local webhook receiver: text-format (chat) and JSON (CAD) test pages both received as specified; dead URL reported "NOT delivered", exit 4. TEST pages now read "[TEST] FlowWatch test page" with no severity or /live link. Pilot setup guide (`docs/pilot_setup.md`). Full `scripts/49` 22/22 (incl. the four /live gauges and Dallas county forecast). 293 pytest + 31 jest |
| 2026-10-15 | live inputs at 5-min gauges + USGS source failover | **defect found and fixed** | 194 of ~757 gauges report every 5 min (77 official, Hill Country); the live parser took every 4th reading as hourly, so lags were 20 min apart. Live verification split by interval: 15-min gauges beat persistence on moving rivers (0.525 vs 0.726 ft), 5-min did not (0.656 vs 0.650). Fixed (time-based); `scripts/74` replay, 66 h, moving rivers at 5-min gauges T+6h 0.612 → 0.475 ft (persistence 0.628); 15-min identical. USGS legacy feed retires Q1 2027: failover to api.waterdata.usgs.gov, series pinned by `scripts/75` (17 gauges' 'Primary' is a different sensor); 722/753 identical inputs, 24 newer, 0 different; statewide sweep from the new API alone 748 gauges, 0 severity disagreements in 4,362 hour-rows. Also: live-verification scorer bounded to ~50 MB (was ~0.9 GB at 7 days); stale July LSTM no longer loadable; a lock re-entry in the new /health field caught by its test. After the fix: `scripts/53` parity scan 713 gauges, worst feature out of range at 7.4% (limit 10%; level features — low water), no 1-h jump > 5 ft; `scripts/49` 23/23. 302 pytest |
| 2026-10-16 | live code replayed on real floods | **published live figures revised (up)** | `scripts/76`: Kerr 2025's archived 5-min readings through the live parser/model/paging every 15 min, data delay swept — reproduces the backtest at 0 delay; showed the upstream-wave rule reading Hunt through 3-h means. Rule now reads the upstream gauge's latest level (≥ 10 ft / 3 h, two-reading spike guard): `scripts/77` on 304 unseen floods identical counts to shipped (577 pages, 273 false, 92.4% ≥ 1 h; ≥ 3 h 65.1 → 65.5%), Dallas unchanged; Kerrville/Comfort 15 min earlier live (~1¼ h / ~2¾ h at 42-min delay). `scripts/78`: all 304 floods through the live code (303 replayed): live 88.8% before onset, 78.5% ≥ 1 h, median 2.75 h (IQR delays 86–92%, 76–84%, 2.5–3 h) — supersedes §5u's 80% / 65% / 2.8 h; Dallas 3 of 9 before onset, 2 of 9 ≥ 1 h. /health, badge, figure, pitch, deck (v22), one-pager (1 page), README, scorecard, alerting, pilot guide updated. `scripts/49` 23/23; 307 pytest + 31 jest |
| 2026-10-16 | live false alarms + paging hold | **defect found, policy changed** | `scripts/79`: every backtest false alarm (273) and 200 of 952 quiet stretches (river ≥ minor, no backtest page) replayed through the live code with scripts/33's episode logic: live repeats 232/273 and adds single-poll blips the hourly backtest cannot see — est. live FAR 57–69% (backtest 47.3%). Two harness bugs found and fixed on the way (episode closed on one quiet poll; held call reset each poll — the second also understated §5x's ≥ 1 h and median, now 79.5% / 3.1 h without the hold). `scripts/80`: hold forecast calls < 4 h to the next poll → est. live FAR 46–53%, 86.8% before onset (−2.0), 78.9% ≥ 1 h (−0.6), median 3.0 h; two polls 43–48% for −3.7/−3.9. Shipped `--short-hold-minutes 10`; Dallas 2 of 9 before onset (both ≥ 1 h), ~13 false pages live (backtest 14); Kerr unchanged. /health, badge, figure, docs, pitch, deck (v26), one-pager (1 page) carry shipped live figures. `scripts/49` 23/23; 310 pytest + 31 jest |
| 2026-10-16 | live event: North Texas rivers | **observed; nothing paged, correctly** | NWS Norman river Flood Warnings: Pease Rv nr Vernon (07308200, official) moderate forecast, crest 17.0 ft (= our moderate stage) this afternoon, 14.6 ft at 07:00Z; Beaver Ck nr Electra minor, Sat–Mon. FlowWatch at 10:37Z: Pease 14.69 ft LOW, 0% chance of moderate T+1..6 (the gauge has no upstream slots); Beaver Ck 22.85 ft LOW. Estimated-stage Wichita-basin gauges at HIGH/MODERATE (N Wichita nr Truscott 18.8 ft), correctly not paged. Readings + forecasts logged every 15 min to `logs/live_event_20261016.jsonl`. **Outcome (20:00Z):** Pease rose slowly to 15.07 ft (17:45Z), just over its 15.0 ft minor stage, and held there — no moderate flooding. NWS revised at 19:19Z to a 15.4 ft minor crest overnight; that did not come either — the river fell to 13.4 ft by 02:00Z on the 17th. FlowWatch's forecast stayed 14.7–15.1 ft, 0% chance of moderate, all day: no page, which was right. One event; it shows the two can disagree in either direction, which is why the dashboard now shows NWS's forecast beside FlowWatch's. Also overnight: the legacy USGS feed failed 11 requests and the replacement API answered all 11 (`/health` → `usgs_source`) — the failover's first real use. Logging continued for Beaver Ck nr Electra (NWS: minor flooding Sat–Mon). **Outcome (logger ended 10-18 19:43Z, 50 h):** Beaver Ck crested 23.58 ft at 21:00Z on the 16th — above its 22.0 ft action stage, 0.42 ft under its 24.0 ft minor stage — and fell to 11.0 ft; no minor flooding. FlowWatch read LOW at the crest, 0% chance of moderate throughout, and at 18:00Z forecast a 23.56–23.66 ft crest. Its live forecasts against the readings that followed (distinct hourly readings): T+1h / T+3h / T+6h mean error 0.03 / 0.10 / 0.33 ft at Beaver Ck (persistence 0.21 / 0.63 / 1.26) and 0.03 / 0.15 / 0.36 ft at the Pease (persistence 0.14 / 0.45 / 0.92). Nothing paged, correctly |
| 2026-10-18 | live event: Red River near Burkburnett (NWS Flood Advisory) | **observed; nothing paged, correctly** | NWS Norman advisory 10-15 to 10-19: crest 7.7 ft forecast against a 7.0 ft action and 9.0 ft flood stage. USGS: crested 7.54 ft at 15:15Z on the 17th — action stage, never flood stage — and fell to 6.4 ft by 10-19 00:30Z; NWS's crest forecast was within 0.2 ft. FlowWatch (07308500, official) read LOW (action stage) at the crest, 0% chance of moderate throughout. Its live forecasts over 3.1 days (270 snapshots, `var/live_verification`), against the reading h hours later: T+1h 0.06 ft (persistence 0.08), T+3h 0.19 (0.21), **T+6h 0.48 ft — worse than persistence (0.43)** on this slow, flat-topped crest: the model kept forecasting small falls the river did not make. One event, but the same pattern as §5o's "beats persistence" being an average, not every river |
| 2026-10-19 | live event: a failed sensor paged — Rio Grande at Rio Grande Village, Big Bend (08375300, official) | **false pages; two fixes shipped** | NWS's observed feed at the gauge: about 2.5 ft through 14 Oct, 1.4 ft with no flow on the 15th, then 12.2 ft overnight on the 16th and 11–12.8 ft since, jumping up to 0.8 ft between 15-minute readings — in a dry week. USGS has since withdrawn the whole stretch (-999999, equipment malfunction), and NWS's forecasters kept forecasting 2.8–3.0 ft (80 cfs). FlowWatch took the readings at face value: NEW (39%) and ALL_CLEAR on the 18th; on the 19th, when USGS stopped sending readings, a GAUGE_DARK ("went quiet at or above its action stage and rising"), a NEW (24%, with the dark-while-rising warning) and a REMINDER. They reached only the laptop's audit log (no sink configured), but on a pilot they would have reached the office. Measured the same night: at the 50 NWS forecast points with a forecast within 3 h of the latest reading, reading and forecast differed by a median 0.03 ft (99th percentile 0.62 ft) — and this gauge by 9.6 ft. Shipped: (1) `reading_check` on /live and in the EM payload — a reading more than max(2 ft, a quarter of the action-to-major band) from NWS's own forecast for that time is flagged, on the panel and in every page from that gauge ("CHECK THE GAUGE: NWS's river forecast puts this river at 3.0 ft; the gauge reads 12.6 ft …"); not a veto, because a flood NWS has not caught up with disagrees too. (2) A full 48 h USGS refetch every 6 h, so readings USGS withdraws after the fact leave the cache: after the restart the gauge dropped out of the feed and its episode is held, with one "dropped out of the live feed" notice, then closed. This gauge was also the worst in the live per-gauge skill count (scorecard): scored against bad readings, and now excluded there |
| 2026-10-20 | launch-readiness: dispatcher stress test | **pass** | `tests/test_dispatcher_fuzz.py`: 12 runs × 60 h of random rivers (rising, flapping at stages, gauges dark / missing / unforecastable, upstream waves, 1 delivery in 10 failing), statewide and county modes, the real main() every 15 min. Invariants checked every cycle (no NEW with an alert open, no REMINDER/ESCALATION/ALL_CLEAR without one, one flood message per gauge per cycle, no all-clear from a dark or missing gauge or at minor flood or worse, one GAUGE_DARK per outage, an official gauge already in moderate flooding is paged that cycle). Exercised: 90 NEW, 61 ESCALATION, 162 REMINDER, 54 ALL_CLEAR, 295 GAUGE_DARK, 71 failed deliveries retried. No violation |
| 2026-10-20 | DST fall-back (1 Nov 2026) | **pass** | parser: readings stamped -05:00 then -06:00 through the repeated 1 AM hour stay in true order, latest reading correct, none lost; dashboard: 06:30Z reads 1:30 AM CDT, 07:30Z 1:30 AM CST |
| 2026-10-20 | 5.5 API fuzz, live | **pass** | `scripts/21_api_fuzz_test.py` against the running system: 85 passed, 0 failed (the 404s in the concurrency block are the deliberately invalid 99999999) |
| 2026-10-20 | API hang, live | **pass** | `kill -STOP` on the running API: scripts/48 logged "API not answering /health for 5 min — killing it for a restart" at 300 s and the API was serving again seconds later (model loaded, health ok) |
| 2026-10-20 | rate limit and concurrency, live | **pass** | an outside address (X-Forwarded-For) got 20 of 25 /live requests, then 429; the server itself 25 of 25; 30 simultaneous requests for one gauge all 200, max 0.5 s (single-flight); county + statewide + health in parallel all 200, max 0.8 s |
| 2026-10-20 | NWS stage audit, weekly on the server | **found 2 revisions** | first run of the scheduled `scripts/71`: 350 official stages match NWS; Barton Ck at Loop 360 action stage 8 → 6 ft (moderate/major unchanged); Tierra Blanca Ck abv Buffalo Lk — NWS now publishes an action stage only (13 ft). Applied after the validation run (below) |
| 2026-10-20 | holdout F1 reproduced | **pass, exact** | fresh `scripts/45` on v8: official gauges HIGH 0.873 / CRITICAL 0.809 at T+1h — identical to the published `data/holdout_validation.json` |
| 2026-10-18 | dress rehearsal: Kerr 2025 through scripts/33 itself | **2 defects found and fixed** | `scripts/83`: the real dispatcher every 15 min through 4–5 Jul 2025, fed what the API would have served (archived readings, 42-min data age, live code), webhook to a local receiver: 169 polls, exit 0 throughout, every page delivered and audited. Found: Comfort ALL_CLEAR at 14:30, 15 min before it flooded (wave rule stops at the upstream crest) → `--wave-clear-hold-hours 6`; Hunt dark at its crest kept raising a wave for Kerrville for 30 h → upstream readings > 3 h old can't. After: Hunt 09:00/09:30, Kerrville 09:45 (onset 11:00), Comfort 12:00 (onset 14:45) → CRITICAL 15:15; 17 pages vs 20. Dallas May 2024 rehearsal (`--counties 48113`): found the reliable-horizon gate off in county mode (fixed) and all-clears with the creek 0.1 ft under moderate (now held until below minor stage); Lower Trinity May 2024 (24 days, 3 gauges): 232 pages — 6-hourly reminders, an ESCALATION on every HIGH↔CRITICAL flip, NEW/ALL_CLEAR pairs — fixed (escalate past the peak, daily reminders after day 1, 2 h clear) → 68. After all fixes Kerr 13 / 42 h, Dallas 11 / 5 days, Trinity 68 / 24 days; first pages and leads unchanged. Harvey 2017 rehearsal (Buffalo/Brays, 8 days): 46 pages; limitation documented — a gauge going dark with no episode open pages nothing (Buffalo Bayou at Houston rose 27.7 → 41.9 ft unseen); added: no all-clear from a STALE/OUTAGE gauge. Also this day: go-live kit (`docs/go_live.md`, `deploy/push_to_server.sh`) tested in CI over SSH on Ubuntu 24.04 incl. HTTPS and kill-recovery; live FAR measured 47.5% (§5z). 316 pytest + 34 jest |
| | | | |
