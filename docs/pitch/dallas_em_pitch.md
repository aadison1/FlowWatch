# FlowWatch — Pitch to Dallas County Office of Emergency Management

**Presenter:** Aadi Soni · Dallas, TX · mr.aadi.soni@gmail.com
**Format:** 12 slides, about 12 minutes, then a 5-minute live demo (`demo_script.md`) and questions.
**Deck:** https://claude.ai/artifact/8c6Wm2TxxtmDNe37rCMYBH — the same slides and notes as this document, which is the master copy.
**Numbers:** every figure below is measured on time after the model's 17 November 2023 training cutoff unless it says *in-sample*, and every one traces to a file in the repository (Sources, end).

### How this talk is built

The failures come first. A Texas emergency manager will ask about Kerr County and Wimberley within five minutes; answering before they ask is what earns the next ten. Then Dallas County's own record, then what the system gives an EM that NWS does not, then the limits, then a small ask.

### Six rules for whoever presents it

1. Never say "we warn before NWS." When NWS warns, it warns earlier.
2. Never give a false alarm rate without the warning time beside it.
3. Say *in-sample* whenever the 2013, 2015 or 2017 floods come up.
4. Use Dallas's numbers for Dallas, not the statewide ones.
5. An estimated-stage gauge is never equivalent to an NWS one.
6. Quote **live** lead times. The newest USGS reading is about 40 minutes old when the system decides, so every unseen flood was replayed through the live system with that delay (§5x) and the live figures are what it would have paged; NWS's numbers already include their delays. Backtest figures may follow, labelled "with instant data".

---

## Slide 1 — Six-hour flood forecasts for every river gauge in Dallas County

**On the slide**

> FlowWatch · for Dallas County OEM
>
> **Six-hour flood forecasts for every river gauge in Dallas County**
>
> Texas recorded significantly more flood deaths than any other state in the contiguous US from 1959 to 2019. NWS warnings cover areas. An emergency manager still has to work out which gauge, how high, and how sure.
>
> Aadi Soni · Dallas, TX · October 2026
> *Source line:* Han & Sharif (2021), *Water* 13(13):1871

**Speaker notes**

Open with the problem in one breath: Texas has the worst flood death record of any state in the lower 48, and an NWS warning tells you something is happening inside a polygon — not which of your gauges, how high, or how sure anyone is. FlowWatch forecasts every USGS river gauge in Texas six hours ahead, every fifteen minutes, and pages when a flood becomes likely at a gauge with official NWS flood stages.

Then turn straight to the failures: "Before I show you any good number, I'm going to show you where it failed." Do not quote a death count; the study's abstract supports the ranking, not a number.

---

## Slide 2 — Kerr County, 4 July 2025: a flood the model never saw

**On the slide**

> **No warning from the forecast at any of three gauges. NWS warned first at all three.**

| Guadalupe River at | Rose (hourly mean) | FlowWatch forecast paged | NWS Flash Flood Warning |
|---|---|---|---|
| Hunt | 7.6 → 37.5 ft | at onset | 1.8 h before |
| Kerrville | 0.2 → 31.6 ft | at onset | 0.4 h before |
| Comfort | 2.9 → 34.4 ft | at onset | 2.6 h before |

> **Hunt — physics.** Normal to major flooding in two hours, on rain no river gauge sees.
> **Kerrville — a defect.** It saw Hunt at 25.9 ft, up 17.9 ft in three hours, and forecast Kerrville at 5.4 ft. Kerrville reached 31.6 ft (hourly mean; its highest reading 37.5 ft).
>
> *Footer:* Training data ends November 2023, so this flood was never seen. "Onset" = the river reaching moderate flood stage, hourly (from the first raw reading at moderate, NWS led by 2.0 / 0.4 / 2.35 h). Live, Hunt's page would have come ½–1 h after onset.

**Speaker notes**

This is the one catastrophic flood the model never saw — its training data ends in November 2023 — so it is the honest test. The forecast paged all three gauges at the hour they reached moderate flooding: zero hours of warning. NWS's Flash Flood Warnings came 1.8, 0.4 and 2.6 hours before onset.

Two different failures, and they need different answers. At Hunt, the river went from normal to major in two hours on rain that fell where no river gauge was; nothing based on gauges could have warned there. Kerrville and Comfort are not physics. The crest took three more hours to reach Kerrville and four more to reach Comfort, and the model was looking at Hunt the whole time — 25.9 feet and up nearly 18 feet in three hours — and still forecast Kerrville at 5.4 feet. That is a defect, and the next slide is what I did about it.

(If asked: NWS's *river* Flood Warnings came 0.3 h after onset at Hunt, 2.0 h and 3.9 h before at Kerrville and Comfort.)

---

## Slide 3 — The fix: route the flood downstream

**On the slide**

> **Kerrville and Comfort paged ahead of onset** with the rule that is now on — **about 1¼ h and 2¾ h**, replaying the flood's real readings through the live system with today's data delays (NWS Flash Flood Warnings: 0.4 h and 2.4 h, counted from the first reading at moderate stage)

- **Retraining did not fix it.** A model that reads upstream gauges against their own flood stages ("v9") still paged Kerrville and Comfort at onset. A 30-foot rise with almost no precedent is beyond what this kind of model extrapolates.
- **Routing does.** Page a gauge when an official gauge upstream of it is in moderate flooding and rising ≥ 10 ft in 3 h — what a river forecaster does by hand.
- **The cost, statewide, over 2.6 years:** 11 more false pages; 2 more major floods and 2 more fast-rising floods warned at least an hour ahead (with instant data).
- **In Dallas County it changes nothing:** no extra floods warned, no extra false pages.

> *Footer:* The rule was designed after this flood, in the same test period — so Kerr County is not independent proof that it works.

**Speaker notes**

I tried the model fix first: a retrained version that understands an upstream gauge relative to its own flood stages. It was no better — it still paged Kerrville and Comfort at onset — because a tree-based model cannot forecast a 30-foot rise it has almost never seen. I didn't deploy it.

What works is routing, which is what a human river forecaster does: if an official gauge upstream is in moderate flooding and has risen ten feet in three hours, page the gauges below it. I replayed the flood's real readings, five-minute by five-minute, through the live system itself, with the data arriving as late as it does today — about forty minutes. Kerrville would have been paged about an hour and a quarter before the river reached moderate flooding, and Comfort about two and three-quarter hours before. That is a little ahead of NWS's Flash Flood Warnings there, on a flood the rule was designed after, and behind their river Flood Warnings. Hunt still gets nothing — nothing gauged sits upstream of it.

It is switched on. Across the state it cost 11 extra false pages over two and a half years, and in Dallas County it changes nothing at all. Say the caveat out loud: I designed this rule after looking at Kerr County, and Kerr County is in the same test period, so its success there is not independent proof. It's a single switch; if you'd rather not have it, it goes off.

---

## Slide 4 — Wimberley, Memorial Day 2015 (in-sample)

**On the slide**

> **0 h** of warning at Wimberley
>
> **One page, at the hour the river reached moderate flooding**

- The Blanco rises to major flooding in about 90 minutes
- This flood is in the training data, so the result is if anything generous
- Rise time sets warning time: Buffalo Bayou in Harvey rose over hours and was paged 16 h ahead with instant data (in-sample). Through the live system it was all-cleared when the river dipped and the gauge went dark; it now sends a "gauge not reporting" notice 7½ h before the 41.9 ft reading
- A rainfall forecast doesn't fix it: tested with a *perfect* one, it warns no more floods at the same false alarm rate

> *Footer:* Every forecast states its gauge's reliable horizon. Wimberley's is 2 hours.

**Speaker notes**

The Blanco at Wimberley goes from normal to major flooding in about ninety minutes. Replayed through the real pager, FlowWatch paged once — at the hour the river reached moderate flooding. Zero hours. And this flood is *in* the training data, so if anything the replay flatters it.

Rise time sets warning time. Buffalo Bayou during Harvey rose over several hours, and the same system paged it 16 hours before moderate flooding with instant data — in-sample. Replayed through the live paging system, fifteen minutes at a time, it paged on the 27th, then gave an all-clear when the river dipped below minor flood stage, and the gauge went dark; the river rose to 41.9 feet unseen. That is the failure the "gauge not reporting" notice now covers: it would have gone out seven and a half hours before the gauge came back at 41.9 feet.

I tested whether a rainfall forecast would rescue creeks like this. I gave the model a perfect one — the rain that actually fell over each basin in the next six hours. At the same false alarm rate it warned no more floods overall, and only a few more flash floods, because heavy rain that never becomes a flood is far more common than heavy rain that does. Creeks like this are what NWS Flash Flood Warnings — a forecaster watching radar — are for. FlowWatch sits beside them, and every forecast says how far ahead that gauge can be trusted: two hours here.

---

## Slide 5 — Dallas County, on time the model never saw

**On the slide**

> Dallas County · Nov 2023 – Jul 2026 · 9 moderate floods at the county's 5 official gauges

| **2 of 9** | **7 of 9** | **61%** |
|---|---|---|
| floods paged before onset **live**, both at least an hour ahead; 5 more within 15 minutes of onset | paged at least an hour ahead with instant data — the forecast saw them coming; the data could not keep up | of pages were false alarms with instant data: 14 of 23 (live, measured: 13 of 22, 59%) |

> Six of the nine floods were fast-rising. White Rock Creek at Greenville Ave goes from quiet to flood in about two hours, about as fast as gauge data reaches the system. On Dallas's urban creeks this is situational awareness, not warning.
>
> *Footer:* 5 of Dallas County's 18 gauges have official NWS flood stages; only those page. Live = the real readings replayed through the live system, as late as they arrive (~40 min).

**Speaker notes**

These are Dallas's own numbers, not the state's, and they are the hardest numbers in this talk. Five of the county's eighteen gauges have official NWS flood stages, and they saw nine moderate floods between November 2023 and July 2026. Replayed with instant data, the forecast paged seven of the nine at least an hour before the river reached moderate stage, median one hour. But the newest reading is about 40 minutes old when the system decides, and five of those seven were exactly one hour ahead. I replayed each flood's real readings through the live system with that delay: two of the nine would have been paged before onset — the Elm Fork of the Trinity near Carrollton five and a half hours ahead, White Rock Creek an hour and a quarter — and five more within fifteen minutes of onset.

Say it plainly: on Dallas's urban creeks this is situational awareness — which gauge, how high, how likely — not advance warning. The Elm Fork's slower flood is where it gave real lead. Of the 23 pages it sent with instant data, 14 did not end in moderate flooding — 61%, about nine pages a year across the five gauges, five of them false; replayed live, measured, 13 of 22 pages were false, 59%. It never pages from further ahead than a gauge can be trusted; that alone removed three false pages at Trinity River at Dallas. Nine floods is a small number; treat all of this as indicative, not firm. The next slide is what "false" actually meant.

---

## Slide 6 — The false alarms were near-misses

**On the slide**

> Dallas County's 14 false pages (instant data; 13 live, measured)

| **0** | **79%** | **0.8 ft** | **10** |
|---|---|---|---|
| on a quiet river | with the river already in minor flooding | median crest short of moderate stage | from one gauge: White Rock Ck at Greenville Ave |

> "We said moderate flooding was possible; the river went into minor flooding and stopped under a foot short."
>
> *Footer:* Statewide, instant data: 273 false pages, 4% on a quiet river, 86% in minor flooding, median 0.81 ft short.

**Speaker notes**

"61% false" on its own sounds indefensible, so here is what it means. Not one of Dallas's 14 false pages came on a quiet river. Eleven of them — 79% — came with the river already out of its banks in minor flooding, one class short of the moderate stage the page was about, and the median crest stopped 0.8 feet short. Ten of the 14 came from one gauge, White Rock Creek, the flashiest in the county.

Statewide it's the same shape: 273 false pages, 86% with the river in minor flooding, a median 0.81 feet short. The 4% on a quiet river are almost all the upstream-wave pages, which by design fire before the local river moves; from the forecast alone it is 1%.

For comparison, NWS's own false river warnings are near-misses too — a median 1.5 feet short of moderate stage.

---

## Slide 7 — What FlowWatch adds to an NWS warning

**On the slide**

> Specificity, not speed

| NWS warnings | FlowWatch, per gauge, every 15 minutes |
|---|---|
| Flash flooding is imminent somewhere inside a polygon | Height for each of the next 6 hours, with an 80% range |
| River warnings at forecast points, issued by forecasters | Chance of moderate and major flooding, calibrated |
| Earlier when they come: median 11.8 h before a moderate flood | How far ahead this gauge can be trusted |
| | One page per flood, as JSON a CAD or EOC system can ingest |
| | NWS's own river forecast shown beside ours, at the 347 gauges where NWS issues one |

> *Footer:* A complement to NWS warnings — not a replacement, and not a faster one.

**Speaker notes**

The case for FlowWatch is specificity. NWS tells you flooding is happening somewhere in a polygon, or issues a river warning at a forecast point. FlowWatch tells you: this gauge, this height in three hours, with an 80% range, and a 34% chance of reaching moderate flood stage.

Those numbers mean what they say. Height error on unseen time is 0.017 feet one hour out and 0.096 feet six hours out, better on average than "the river stays where it is" at every horizon — though not on every river: live, at about one gauge in four that moved, six-hour heights did worse, mostly slow rivers on long recessions. A stated 25% chance of moderate flooding comes true 26 to 28% of the time. Every gauge carries its own reliable horizon, and confidence is capped automatically when a gauge goes stale or the horizon is beyond what that gauge supports. If a gauge goes dark while rising — the Harvey failure — the forecast says so.

Say it plainly: NWS warns earlier when it warns. This is a second pair of eyes at gauge level, not a race.

---

## Slide 8 — What an emergency manager sees (then switch to the live demo)

**On the slide**

> Three screens from the live dashboard (county panel 19 October, White Rock Creek 22 October 2026; `docs/pitch/screens/`): the Dallas County panel (18 of 18 gauges in the sweep, 5 official, worst first, each with its reliable horizon); White Rock Creek's next six hours (height, depth against action stage, severity, confidence that drops past its reliable +4 h); and the same forecast as JSON (`TX-FloodForecast-1.0`: flood probability by hour, data quality, dark-while-rising, horizon reliability).
>
> *Footer:* Quiet day: every gauge reads NONE. The live demo follows this slide.

**Speaker notes**

Switch to the live demo here (`demo_script.md`, about five minutes). The county panel is the emergency manager's view: every Dallas County gauge, worst first, official ones marked, and it says when a gauge drops out of a sweep rather than letting silence look like an all-clear. Click White Rock Creek: six hours of height, depth against action stage, severity, and confidence that falls past the four hours this creek supports. The JSON is what a CAD or EOC system would ingest — the same forecast, plus data quality and the dark-while-rising flag.

On a quiet day the map is all green, and that is the point: one page per flood, not a stream of alerts.

---

## Slide 9 — Statewide, against NWS on the same floods

**On the slide**

> 336 official gauges · the same 304 floods for both (live: 303 of them; one gauge has no archived readings) · unseen time, Nov 2023 – Jul 2026

| | FlowWatch, live | (with instant data) | NWS river Flood Warning |
|---|---|---|---|
| Floods warned before onset | **87%** (79% at least 1 h) | 92.4% at least 1 h | 67% |
| Median warning | **3 h** | 4 h | **11.8 h** |
| False alarm rate | 46.9% | 47.3% | **26.7%** |

> Chart: share of floods warned ahead against false alarm rate, FlowWatch at 20%, 30% and 50% thresholds — with instant data and live — beside NWS. FlowWatch plotted at ≥ 1 h ahead, NWS at any lead before onset. Live at 50%, FlowWatch still pages more floods before onset (76% vs 67%) at fewer false alarms (23–24%).
>
> *Footer:* NWS = river Flood Warnings forecasting moderate flooding, timed from issuance. FlowWatch live = every flood's real readings replayed through the live system, with the newest reading a median 42 min old as it is today. Default = page at a 20% chance of moderate flooding within the gauge's reliable horizon, plus the upstream-wave rule.

**Speaker notes**

Never give the false alarm rate without the warning time next to it — persistence ("it's flooding now") has a perfect false alarm rate and zero warning. On the same 336 gauges and the same 304 observed moderate floods, NWS's river warnings went out before onset for 67% of floods, at a median 11.8 hours, and 26.7% were false.

FlowWatch, replayed with instant data, paged 92% of floods at least an hour before onset at a median four hours. But live, the newest reading is about 40 minutes old when it decides, and NWS's figures are timed from real issuance — so I replayed every one of these floods through the live system itself, with the data arriving as late as it does today: 87% of floods paged before onset, 79% at least an hour ahead, median about three hours, and 46.9% of pages false, about the same as the backtest. That took work: polling every fifteen minutes, a gauge sitting near its flood stage could tip over 20% for one check and page, which the hourly backtest never saw. A call under four hours now has to still be there at the next check before it pages, which brought false pages back to about where the backtest put them for two points of warned floods.

So, honestly: more floods than NWS's river warnings catch before onset, much later, with more false alarms — and with a height, a range and a probability for each gauge, which NWS does not give.

The threshold is a dial you set, not a model result: live, raising it from 20% to 50% cuts false alarms from about half to under a quarter, and floods paged an hour ahead from 79% to 63%. At 50% it pages more floods before onset than NWS's river warnings, 76% to 67%, at a lower false alarm rate, though with much less lead. In Dallas, 50% means 6 false pages instead of 13, and one flood paged ahead instead of two.

---

## Slide 10 — What it can't do yet

**On the slide**

| Not faster than NWS | Flash creeks | Estimated stages |
|---|---|---|
| Median 3 h of warning live against NWS's 11.8 h; gauge data is already ~40 min old when it arrives. | Wimberley and Hunt get no warning, and a rainfall forecast was tested and doesn't change that. | 13 of Dallas's 18 gauges have no NWS stage. They are marked "estimated" and never page. |
| **Never paged a real EM** | **No SMS or escalation** | **Not hosted yet** |
| No official gauge has reached moderate flooding while it has been running. | Pages go to email or a webhook today. | It runs on a laptop. A pilot needs a ~$6/month server; deploying to one is a single command, tested on a fresh server in CI. |

> *Footer:* A student project, built and tested since July 2026. Every number here is reproducible from the code.

**Speaker notes**

Disclose these before anyone asks.

Estimated stages: where NWS has set no flood stages, FlowWatch estimates them from the gauge's own record. The forecast tracks those estimated lines well, but where real flooding starts often isn't where the estimate puts it — checked against gauges that do have NWS stages, the estimates reach an F1 of only 0.46. That is why only official-stage gauges page. Statewide it now forecasts 747 of 800 gauges, including 44 that report elevation rather than stage; seven of those have official stages and have not had a moderate flood since the training cutoff, so their paging is untested.

The live events so far: Brownsville flood advisories on 7 October hit estimated-stage gauges and correctly paged nothing; on 16 October NWS forecast moderate flooding on the Pease River near Vernon, FlowWatch did not, the river peaked in minor flooding, and nothing paged — correctly. It has never paged a real emergency manager through a flood. Its first overnight run, on 5 October, did send false CRITICAL pages at five gauges, from two bugs found and fixed that afternoon: flood stages NWS never set were being filled with generic values, and the live system was building the model's inputs differently from training. Since then it has paged falsely once more, live: on 18–19 October a failed sensor on the Rio Grande in Big Bend jumped ten feet overnight while NWS forecast three feet; every reading is now checked against NWS's forecast where one exists, and a page from a gauge that disagrees says so. It runs on my laptop; a pilot needs a hosted server. On 22 October, unplugged, the laptop slept about seven hours in all: no forecasts, no pages. It reported itself degraded and refused to page on stale data, but a sleeping laptop warns nobody. The container image is built and booted automatically on every change, the system scores its own live forecasts against what the rivers then do, and a heartbeat can alert someone if it ever stops. USGS retires the gauge feed it was built on in February 2027; it already reads the replacement and switches over by itself, pinned to the same sensors. Before any pilot I replayed real floods — Kerr County, Dallas in May 2024, a three-week Trinity flood, Harvey — through the whole paging system, fifteen minutes at a time, and fixed what an emergency manager would have hated: an all-clear fifteen minutes before Comfort flooded, a dead gauge paging a dry river for a day, and 232 pages in 24 days for one slow flood, 180 of them reminders (now 68). Harvey showed one more: a gauge that went dark while its river was high sent nothing at all; now it sends one “gauge not reporting” notice instead of silence. Then I had the paging code, the server code, the deployment scripts and the dashboard each reviewed independently for ways they could fail silently or mislead; every real problem found was fixed and is listed in the scorecard. The pilot setup guide (docs/pilot_setup.md) covers receiving and testing pages.

---

## Slide 11 — What I'm asking for

**On the slide**

1. **Twenty minutes of feedback.** Which gauges matter to you, and how many false pages a year you'd accept for an extra hour of warning.
2. **A shadow pilot.** Pages to a test inbox or webhook for one flood season, alongside your current workflow. Nothing about your response changes.
3. **A debrief.** After the first real event: what helped, and what was noise.

> Aadi Soni · mr.aadi.soni@gmail.com · github.com/aadison1/FlowWatch

**Speaker notes**

Keep the ask small and concrete. Nothing about how they respond changes — the pilot adds a test inbox, nothing more. Two decisions are theirs, not mine: where to set the paging threshold (20%, 30% or 50% — the dial on slide 9), and whether to keep the upstream-wave rule on. Then stop talking and let them ask.

---

## Slide 12 — Where every number comes from

**Speaker notes**

Everything is measured on time after the 17 November 2023 training cutoff unless it is marked in-sample; the 2013, 2015 and 2017 named floods are in-sample. The one-page summary of what is solid, weak and unknown is `docs/model_scorecard.md`.

### Sources

| Claim | Source in the repository |
|---|---|
| Texas: significantly more flood deaths than any other state, contiguous US, 1959–2019 | Han, Z. & Sharif, H. O. (2021), "Analysis of Flood Fatalities in the United States, 1959–2019", *Water* 13(13):1871, [doi:10.3390/w13131871](https://doi.org/10.3390/w13131871). Verified 2026-10-12 against the abstract (Crossref record): "…with the exception of Texas, which had significantly higher flood-related fatalities than any other state." No death count is quoted |
| Kerr County: forecast paged at onset at all three; NWS FF.W 1.8 / 0.4 / 2.6 h, FL.W −0.3 / 2.0 / 3.9 h; rises | `scripts/34 --events unseen --nws` → `data/alert_replay_kerr2025_v8.json`; `docs/historical_event_validation.md`; re-run 2026-10-09 `logs/test_4_2_replay.log` |
| Kerrville forecast 5.4 ft at +3 h with Hunt at 25.9 ft, up 17.9 ft in 3 h | `scripts/62_kerr_forecast_trace.py` → `logs/62_kerr_forecast_trace.log` (10:00 UTC row) |
| Upstream-wave rule, instant data: Kerrville 2 h, Comfort 3 h, Hunt none (live: ~1¼ h, ~2¾ h, after onset) | `scripts/68_kerr_upstream_wave.py` → `data/kerr2025_upstream_wave.json`, `logs/68_kerr_upstream_wave.log` |
| Upstream-wave rule statewide: +11 false pages, +2 major / +2 fast-rising warned ≥ 1 h | `logs/47_upstream_wave.log`, `logs/47_live_upwave.log`; `docs/nws_baseline_comparison.md` §5q |
| v9 (upstream-relative retrain) rejected | `logs/47_v8_v9.log`, `logs/56_v9_upstream_rel.log`; §5q |
| Wimberley 0 h; Harvey 16 h with instant data (in-sample) | `scripts/34 --rule prob20` → `data/alert_replay_v8_prob20_20261009.json`, `logs/test_4_2_replay.log` |
| Harvey through the live paging system: paged, all-cleared, gauge dark, river to 41.9 ft unseen; "gauge not reporting" 7½ h before it reported again; dress rehearsals Kerr 13 pages / Dallas 11 / lower Trinity 232 → 68 / Harvey 47 | `scripts/83_dress_rehearsal.py` → `data/dress_rehearsal_*.json`; `docs/nws_baseline_comparison.md` §5z′ |
| From the forecast alone ~1% of false pages on a quiet river (3 of 268) | `data/combined_stream_live.json` (`live_prob20_floor25`) |
| Five of Dallas's seven instant-data pages exactly one hour ahead | `data/live_path_flood_replay.json` (`backtest_lead_h`) |
| One-poll hold: two points of floods paged before onset (88.8% → 86.8%) for far fewer false pages | `docs/nws_baseline_comparison.md` §5y (`scripts/80`) |
| Rio Grande at Rio Grande Village false pages from a failed sensor; reading vs NWS forecast median gap 0.03 ft at 50 points, this gauge 9.6 ft | `docs/test_plan.md` (19 Oct 2026); `scripts/14 reading_check` |
| Reliable horizon: Wimberley 2 h, White Rock Ck 4 h | live `/live/08171000` and `/live/08057200` `max_reliable_horizon_h` (`scripts/32`), checked 2026-10-13 |
| Perfect rainfall forecast: no more floods warned at a matched false alarm rate | `scripts/66` → `data/rain_oracle_height_ablation.json`, `_seed7.json`; `scripts/63 --rain basin`; §5r |
| Dallas: 9 floods at 5 official gauges; 7 of 9 ≥ 1 h; median 1 h (2 h slow-rising, 3 of 3); 60.9% = 14 of 23; 1.1 false per gauge-year; 6 of 9 fast-rising | `scripts/47 --combined` (shipped rule: reliable-horizon gate + upstream wave) → `data/combined_stream_dallas_rh_20261014.json`, key `v8_prob20rhupf6_floor25` |
| Dallas false pages: 0 quiet, 11 of 14 (79%) minor, median 0.78 ft short, 10 of 14 White Rock Ck; the gate removed 3 (Trinity at Dallas) | same file, `combined_false_detail`; before the gate: `data/combined_stream_dallas_tau_20261010.json` (17 of 26); `docs/nws_baseline_comparison.md` §5t |
| Dallas at 50%: 8 false, 5 of 9 ≥ 1 h, 47.1% FAR (instant data); live 6 false, 1 of 9 ahead | same file, `v8_prob50rhupf6_floor25`; live `data/live_paging_hold_dallas.json` (scripts/80 --dallas) |
| Dallas: 18 gauges, 5 official, 13 estimated | `data/raw/flood_stages.csv` (`county_name`, `source`) |
| Statewide: 92.4% ≥ 1 h, 88% of major floods, median 4 h, 47.3% FAR; 273 false, 4% quiet, 86% minor, 0.81 ft; dial at 30% (89.8%, 37.9%) / 50% (85.9%, 22.4%); live dial 30% (73.6% ≥ 1 h, 37–41% false) / 50% (63.4% ≥ 1 h, 23–24% false, 75.9% before onset) in `data/live_paging_hold.json` (scripts/80, shipped hold and 2-h clear; re-validated 21 Oct) | `data/combined_stream_live.json`, key `live_prob20rhupf6_floor25` (ships in the runtime bundle; served at `/health`); §5t |
| Live operation: newest USGS reading a median 42 min old when the system decides (time-averaged; IQR 27–57); every unseen flood replayed through the live code with that delay: statewide 87% before onset (86–89), 79% ≥ 1 h (75–83), median 3 h (2¾–3¼), live false pages 46.9% (278 of 593 pages; scripts/82, every plausible hour replayed; re-validated 21 Oct with the dispatcher's 2-h clearing rule); Dallas 2 of 9 before onset (Elm Fork 5½ h, White Rock Ck 1¼ h), 5 more within 15 min; Dallas live 13 false / 9 true pages (59%; `scripts/80 --dallas` → `data/live_paging_hold_dallas.json`; at 50%, 6 false: `data/live_paging_hold_dallas_tau50.json`) | `scripts/73_usgs_latency.py` → `data/usgs_latency.json`; `scripts/78_live_path_flood_replay.py` → `data/live_path_flood_replay.json`, `data/live_path_operation.json`; `docs/nws_baseline_comparison.md` §5u, §5x |
| Kerr County live path: Kerrville ~1¼ h, Comfort ~2¾ h before onset (1–1½, 2½–3 over 30–60 min delay); Hunt ½–1 h after; NWS FF.W 0.4 / 2.4 h vs raw-reading onset; raw upstream wave = shipped stream counts (577 pages, 273 false) | `scripts/76` → `data/kerr2025_live_path_replay.json`; `scripts/77` → `data/raw_upstream_wave.json`; `docs/nws_baseline_comparison.md` §5w |
| NWS river forecast shown beside FlowWatch's at 347 gauges (306 official) that are NWS forecast points; Pease Rv nr Vernon 16 Oct 2026: NWS forecast crest 17.0 ft, FlowWatch flat 14.7 ft; observed 15.07 ft (minor), NWS revised to 15.4 ft | `scripts/81` → `data/raw/nws_forecast_points.csv`; NWS NWPS API; `logs/live_event_20261016.jsonl` |
| USGS retires the legacy gauge feed in Q1 2027 (test tool: 22 Feb 2027); failover to the replacement API, each gauge pinned to the same sensor (722 of 753 identical inputs, 24 newer, 0 different) | USGS Water Data APIs page and WaterServices test tool; `scripts/75` → `data/raw/usgs_series_map.csv`; `docs/nws_baseline_comparison.md` §5v |
| NWS: 67% before onset, median 11.8 h, 26.7% FAR; false warnings a median 1.52 ft short | `logs/44_nws_far.log`; `data/nws_false_alarm_rate.json` (`false_warning_near_miss`); §5l |
| Height error 0.017 ft (T+1h), 0.096 ft (T+6h); beats persistence on average at every horizon; live, worse than persistence at 32 of 126 moving gauges at T+6h (15–19 Oct 2026; one failed sensor excluded) | `docs/model_scorecard.md` (`scripts/56`, `scripts/54`; live: `var/live_verification`, scorecard "What is weak") |
| Probability calibration: stated 25% → observed 26–28% | `docs/figures/probability_calibration.csv` (`scripts/58`, `scripts/60`) |
| Estimated stages: F1 0.46 against real NWS stages | `scripts/40` leave-one-out; `docs/model_scorecard.md` |
| Coverage 747 of 800; 44 elevation-datum gauges, 7 official with no post-cutoff moderate flood | `logs/49_final_20261012.log`; `scripts/65` → `data/datum_offset_eval.json`; `docs/test_plan.md` |
| Brownsville advisories, 7 Oct 2026, nothing paged; 5 Oct false CRITICAL pages at five gauges from two bugs, none since | `docs/test_plan.md` results log, 2026-10-08; dispatcher audit log `~/flowwatch-runtime/var/alerts.jsonl` (last event 2026-10-05 21:40 UTC); fixes `cee964f` (undefined stages) and `88022c9` (train/serve inputs) |
