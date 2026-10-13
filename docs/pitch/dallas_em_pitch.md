# FlowWatch: pitch to Dallas County Office of Emergency Management

**The presentable deck (11 slides, speaker notes on each):**
https://claude.ai/artifact/8c6Wm2TxxtmDNe37rCMYBH. It follows this outline,
with live dashboard screenshots from 2026-10-11. This file stays as the
source of the notes and the full sources table.

Slide-by-slide outline with speaker notes. About 12 minutes plus a 5-minute
live demo (`demo_script.md`). The order is deliberate: **the failures come
first.** An emergency manager in Texas will ask about Kerr County and
Wimberley within the first five minutes, so get to them first.

Rules for whoever presents this:
- Never say "we warn before NWS". The data says the opposite.
- Never give a false-alarm rate without the warning time next to it.
- Say "in-sample" whenever the 2013, 2015 or 2017 floods come up.
- Use the Dallas numbers for Dallas, not the statewide ones.
- An estimated-stage gauge is never equivalent to an NWS one.

---

## Slide 1: Title

**FlowWatch: six-hour, gauge-level flood forecasts for Dallas County.**
Aadi Soni · Dallas, TX

Texas recorded significantly more flood deaths than any other state in the
contiguous US from 1959 to 2019 (Han & Sharif, 2021). NWS warnings cover areas; an emergency manager still
has to work out which gauge, how high, and how sure.

> I built a system that forecasts every river gauge in Texas six hours
> ahead and pages when a flood becomes likely. I'm going to start with
> where it failed.

---

## Slide 2: Kerr County, 4 July 2025, a flood the model never saw

| Gauge | Rose | FlowWatch first page | NWS Flash Flood Warning |
|---|---|---|---|
| Guadalupe at Hunt | 7.6 → 37.5 ft | at flood onset (0 h) | 1.8 h before |
| Guadalupe at Kerrville | 0.2 → 31.6 ft | at flood onset (0 h) | 0.4 h before |
| Guadalupe at Comfort | 2.9 → 34.4 ft | at flood onset (0 h) | 2.6 h before |

> The model's training data ends in November 2023, so this is a genuine
> test. We gave no warning at any of the three, and NWS warned first at
> all three.
>
> At Hunt, the river went from normal to major flooding in two hours, on
> rain that no river gauge sees. Nothing based on gauges could have warned
> there.
>
> Kerrville and Comfort are different, and that is a defect. The crest took
> three and four more hours to arrive. The model could see Hunt at 25.9 ft,
> up 18 ft in three hours, and still forecast Kerrville at 5.4 ft.

---

## Slide 3: What we learned, and the decision it leaves you

- **Retraining didn't fix it.** I built a model that reads upstream gauges
  against their own flood stages ("v9"). It still paged Kerrville and
  Comfort at onset. A 30 ft rise with almost no precedent is beyond what
  this kind of model can extrapolate.
- **Routing does fix it.** Page a gauge when an official gauge upstream is
  in moderate flooding and rising ≥ 6 ft in 3 h. That reaches Kerrville 2 h
  and Comfort 3 h before onset.
- **The cost, measured over 2.6 years statewide:** 11 extra false pages;
  2 more CRITICAL floods and 2 more fast-rising floods warned an hour ahead.
- **It's on.** I switched it on because it's the only fix I found for the
  worst failure, and in Dallas County it changes nothing: the same 7 of 9
  floods and the same 17 false pages either way. It's a single switch, so
  if you'd rather not have it, it goes off.

> One caveat, said honestly: Kerr County is in the same test period that
> motivated the rule, so its success there isn't independent proof.

---

## Slide 4: Wimberley, Memorial Day 2015 (in-sample)

- Blanco River at Wimberley: one page, **at the hour the river reached
  moderate flooding: zero hours of warning.**
- The river rises to major flooding in about 90 minutes.
- This flood is part of the training data, so the replay is if anything
  generous, and it still gives zero.

> Rise time predicts warning time. Buffalo Bayou in Harvey rose over about
> five hours, and FlowWatch paged it 16 hours before moderate flooding (also
> in-sample). A creek that rises in 90 minutes gives nothing to read six
> hours out. I tested whether a rainfall forecast would fix that, using a
> perfect one (the rain that actually fell over each basin): it warns no
> more floods at the same false-alarm rate, because heavy rain that never
> floods is far more common than rain that does. Creeks like this are what
> NWS Flash Flood Warnings are for; FlowWatch sits beside them.

---

## Slide 5: Dallas County, on time the model never saw

Five of the 18 gauges have official NWS stages, with 9 moderate floods
between Nov 2023 and Jul 2026.

| At the default 20% threshold | |
|---|---|
| Floods paged ≥ 1 h before onset | **7 of 9** |
| Median warning | **1 h** (2 h on the 3 slow-rising floods) |
| False alarm rate | **65%**: 17 of 26 pages, about 1.3 false per gauge per year |

> Dallas is harder than the state average, because 6 of its 9 floods were
> fast-rising. White Rock Creek at Greenville Ave goes from quiet to flood
> in about two hours. So the honest promise for Dallas is "a few hours where
> the river gives a few hours, about one hour on the urban creeks, and the
> system tells you which gauge is which." Every forecast carries its own
> reliable horizon.

---

## Slide 6: What the false alarms actually were

Of Dallas's **17** false pages:
- **0** on a quiet river
- **82%** with the river already in minor flooding, one class short
- crest a median **1.1 ft** below moderate stage
- **10 of 17** from one gauge, White Rock Ck at Greenville Ave

Statewide: 279 false pages, **4%** on a quiet river (upstream-wave pages
fire before the local river moves; 1% from the forecast alone), **86%** in
minor flooding, median 0.84 ft short.

> "65% false" sounds bad on its own. What it means is: "we said moderate
> flooding was possible, and the river went into minor flooding and stopped
> about a foot short." That's a near miss, not a false alarm on a dry day.

---

## Slide 7: The threshold is a dial you set

![Floods warned vs false alarms](../figures/warning_vs_false_alarms.png)

| Page at a chance of (+ upstream-wave watch) | Floods warned ≥ 1 h (statewide) | Median warning | False alarm rate |
|---|---|---|---|
| **20% (default)** | 92% | 4 h | 48% |
| 30% | 90% | 3 h | 38% |
| 50% | 86% | 2 h | 23% |

In Dallas at 50%: 9 false pages instead of 17, but 5 of 9 floods paged an hour ahead instead of 7, and still **50% false** (Dallas's floods are flashier than the state's, so the dial buys less here).

---

## Slide 8: Against NWS, on the same 336 gauges and 304 floods

| | FlowWatch (20%) | NWS river Flood Warning |
|---|---|---|
| Floods warned before onset | **92% (≥ 1 h)** | 67% |
| Median warning | 4 h | **11.8 h** |
| False alarm rate | 48% | **27%** |

> NWS warns much earlier when it warns, and with fewer false alarms. We
> warn more floods, later, with a stated probability for each gauge. This is
> a complement to NWS, not a competitor.

---

## Slide 9: What you get that NWS doesn't give you

For each of Dallas County's 18 gauges, every 15 minutes, for each of the
next 6 hours:
- predicted **height**, with an **80% range**
- **depth above or below action stage**
- **chance of moderate and major flooding.** These probabilities are
  calibrated: a stated 25% happens about 26–28% of the time.
  ![Calibration](../figures/probability_calibration.png)
- **confidence**, capped automatically when the gauge goes stale or the
  horizon is beyond what that gauge supports
- **why**: the readings that drove the forecast
- a **gauge-went-dark-while-rising** flag (the Harvey failure mode)
- **one page per flood**: Harvey's six days produced 8 messages, not 668
- all of it in a JSON payload (`TX-FloodForecast-1.0`) a CAD/EOC system can ingest

---

## Slide 10: Limits, said up front

- **Not faster than NWS**, and no use where rain outruns the river (Wimberley, Hunt).
- **No forecast rainfall, by measurement.** Even a perfect rainfall forecast
  warned no more floods at the same false-alarm rate (it adds a few flash
  floods, and many more false pages). Flashy creeks stay NWS Flash Flood
  Warning territory.
- **13 of Dallas's 18 gauges use estimated flood stages.** They're marked
  "estimated" everywhere and never page by default.
- **Not yet hosted.** It runs today on my laptop, and a pilot needs a hosted server.
- **A student project**, built and tested since July 2026. Every number
  here is reproducible from the code.

---

## Slide 11: The ask

1. **Twenty minutes of feedback:** which gauges matter, how many false
   pages per year are tolerable, and whether the upstream-wave rule should
   stay on.
2. **A shadow pilot** for one flood season: pages to a test inbox or
   webhook, alongside your normal workflow, with no change to how you respond.
3. **A debrief after the first real event:** what helped, what was noise.

---

## Sources (for every number above)

| Claim | Source in the repository |
|---|---|
| Texas: significantly more flood deaths than any other state, contiguous US, 1959–2019 | Han, Z. & Sharif, H. O. (2021), "Analysis of Flood Fatalities in the United States, 1959–2019", *Water* 13(13):1871, [doi:10.3390/w13131871](https://doi.org/10.3390/w13131871). **Verified 2026-10-12 against the paper's abstract** (Crossref record): "…with the exception of Texas, which had significantly higher flood-related fatalities than any other state." No death count is quoted in the deck; AP's 1,069 figure is not from the abstract and is not used |
| Kerr County 2025 replay, NWS warning times | `scripts/34 --events unseen --nws` → `data/alert_replay_kerr2025_v8.json`; `docs/historical_event_validation.md`; re-run 2026-10-09: `logs/test_4_2_replay.log` |
| Model forecast at Kerrville (5.4 ft at +3h, Hunt 25.9 ft rising 17.9 ft) | `scripts/62_kerr_forecast_trace.py` → `logs/62_kerr_forecast_trace.log` |
| Upstream-wave rule (+11 false, +2/+2 warned) | `logs/47_upstream_wave.log`; `docs/nws_baseline_comparison.md` §5q |
| v9 rejected | `logs/47_v8_v9.log`, `logs/56_v9_upstream_rel.log`; §5q |
| Wimberley 0 h, Harvey 16 h / 8 messages (in-sample) | `scripts/34 --rule prob20` → `data/alert_replay_v8_prob20_20261009.json`, `logs/test_4_2_replay.log` |
| Dallas: 7/9, 1 h, 65.4%, 17 false, 0 quiet, 82%, 1.1 ft, 10 of 17 White Rock; at 50%: 9 false, 5/9, 50% FAR | `scripts/47 --combined` → `data/combined_stream_dallas_v8.json` (verified 2026-10-09); `docs/nws_baseline_comparison.md` §6 |
| Statewide (with upstream wave): 92.4% / 4 h / 47.9%; dial at 30% and 50%; 279 false, 4% quiet, 86% minor, 0.84 ft | `data/combined_stream_live.json` (ships in the runtime bundle; served at `/health`) |
| NWS: 67% before onset, 11.8 h, 26.7% FAR | `logs/44_nws_far.log`; `data/nws_false_alarm_rate.json`; §5l |
| Even a perfect rainfall forecast: no more floods warned at the same false-alarm rate; a few more flash floods; more false pages | `scripts/66` → `data/rain_oracle_height_ablation.json` / `_seed7.json` (`logs/66_rain_oracle*.log`); `scripts/63 --rain basin` → `data/exceedance_stream_basin_to20251231.json`; `docs/nws_baseline_comparison.md` §5r |
| Probability calibration | `docs/figures/probability_calibration.csv` (`scripts/58`, `scripts/60`) |
| Reliable horizon, White Rock Ck +4 h | live `/live/08057200` `max_reliable_horizon_h` (`scripts/32`) |
