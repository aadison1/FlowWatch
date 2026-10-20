# FlowWatch: gauge-level flood forecasts for Dallas County

*Aadi Soni · Dallas, TX · mr.aadi.soni@gmail.com · github.com/aadison1/FlowWatch*

**What it is.** A six-hour forecast for every USGS river gauge in Texas,
including all 18 in Dallas County, every 15 minutes: predicted height with an
80% range, the chance of moderate and major flooding (a stated 25% comes true
26–28% of the time), and how far ahead that gauge can be trusted. It sends **one page per flood**, such as *"34% chance of
moderate flooding by 6:15 PM CDT at …"*, with JSON (`TX-FloodForecast-1.0`) a
CAD or EOC system can ingest. It complements NWS warnings; it is not faster.

## Two results to hear first

**Kerr County, 4 July 2025, a flood the model never saw.** The forecast paged
Hunt, Kerrville and Comfort only as each reached moderate flood stage:
**no warning.** NWS Flash Flood Warnings came 0.4–2.6 h earlier at all three.
Kerrville was a defect: the model saw Hunt at 25.9 ft, up 17.9 ft in 3 h, and
forecast Kerrville at 5.4 ft.
A routing rule, **now on**, pages when an official gauge upstream floods and
rises fast: Kerrville about 1¼ h and Comfort 2¾ h ahead, replaying the flood's
real readings through the live system, for 11 extra false pages statewide over 2.6 years (designed
after this flood, so not independent proof).

**Wimberley, Memorial Day 2015** (in-sample): **zero hours of warning.** The
Blanco rises to major flooding in 90 minutes; even a perfect rainfall forecast,
tested, warned no more floods at the same false alarm rate.

## Dallas County, Nov 2023 – Jul 2026 (time the model never saw)

Five of the county's 18 gauges have official NWS flood stages; only those page.
They saw **9 moderate floods**. "Onset" is the hour the river reached moderate stage.

| At the default setting (page at a 20% chance) | |
|---|---|
| floods paged before onset, **live** | **2 of 9**, both at least an hour ahead |
| …with instant data | 7 of 9 at least an hour ahead, median 1 h |
| false alarms | **61%** with instant data: 14 of 23 pages, about 1.1 false per gauge per year (live, measured: 13 of 23, 57%) |
| …of those: on a quiet river / in minor flooding | **0** / **79%**, a median **0.8 ft** short of moderate |

Ten of the 14 were White Rock Creek. A 50% setting, replayed live, cuts false
pages from about 13 to 6, and paged 1 flood ahead instead of 2. **Where to set that dial is your call.**

*Live* = the real readings run through the live system as late as they arrive
(~40 min); 5 more floods were paged within 15 minutes of onset.
6 of the 9 rose in about two hours. Here it is situational awareness, not warning.

**Statewide** (336 official gauges, the same 304 floods NWS was scored on; live, 303 of them — one gauge has no archived readings),
live: **87%** of floods paged before onset (79% an hour ahead), median
**3 h**, **47.5%** false. NWS river Flood Warnings: **67%** before onset,
median **11.8 h**, **26.7%** false.

**Not yet:** never paged a real EM through a flood, no SMS, not hosted (it
runs on a laptop). Gauges without NWS stages are marked estimated and never page.

## What I'm asking for

1. **Twenty minutes of feedback:** which gauges matter, and how many false
   pages a year you'd accept.
2. **A shadow pilot** for one flood season: pages to a test inbox, changing
   nothing about how you respond.

*All figures are on time after the model's 17 Nov 2023 training cutoff unless
marked otherwise, reproducible from the repository; sources come with the deck.*
