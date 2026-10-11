# FlowWatch: gauge-level flood forecasts for Dallas County

*Aadi Soni · Dallas, TX · mr.aadi.soni@gmail.com · github.com/aadison1/FlowWatch*

**What it is.** A six-hour forecast for every USGS river gauge in Texas,
including all 18 in Dallas County, refreshed every 15 minutes from the live
feed. For each gauge and hour: the predicted height with an 80% range, the
chance of reaching moderate and major flood stage (a stated 25% comes true
about 26–28% of the time), and how far ahead that gauge can be trusted. It
sends **one page per flood**, such as *"34% chance of moderate flooding in 3h
at …"*, with a JSON payload (`TX-FloodForecast-1.0`) a CAD or EOC system can
ingest. It complements NWS warnings; it is not a replacement, and it is not faster.

## Two results to hear first

**Kerr County, 4 July 2025, a flood the model never saw.** FlowWatch paged
Hunt, Kerrville and Comfort only as each reached flood stage: **no warning.**
NWS Flash Flood Warnings came 0.4–2.6 h earlier at all three. Hunt was
physics (normal to major in two hours, on rain no gauge sees). Kerrville was
a defect: the model saw Hunt at 25.9 ft, up 17.9 ft in 3 h, and forecast
Kerrville at 5.4 ft. A routing rule, **now switched on**, pages when an
official gauge upstream floods and rises fast: Kerrville 2 h and Comfort 3 h
ahead, for 11 extra false pages statewide over 2.6 years. In Dallas it
changes nothing.

**Wimberley, Memorial Day 2015** (in the training data, so if anything
generous): **zero hours of warning.** The Blanco rises to major flooding in
about 90 minutes. No gauge-based forecast can warn there, and FlowWatch says
so: Wimberley's reliable horizon is 2 hours.

## Dallas County, Nov 2023 – Jul 2026 (time the model never saw)

Five of the county's 18 gauges have official NWS flood stages; only those page.
They saw **9 moderate floods**.

| At the default setting | |
|---|---|
| floods paged ≥ 1 h before onset | **7 of 9** (6 of the 9 were fast-rising) |
| median warning | **1 h** (2 h on the 3 slow-rising floods) |
| false alarms | **65%**: 17 of 26 pages, about 1.3 false per gauge per year |
| …of those, on a quiet river | **0** |
| …with the river already in minor flooding | **82%**, a median **1.1 ft** short of moderate |

Ten of the 17 were White Rock Creek at Greenville Ave. A stricter setting
cuts false pages to 9 but warns only 5 of 9 floods an hour ahead, and half
the pages are still false. **Where to set that dial is your call.**

**Statewide** (336 official gauges, the same 304 floods NWS was scored on):
FlowWatch warned **92%** at least an hour before onset, median **4 h**, with
**48%** false alarms. NWS river Flood Warnings: **67%** before onset, median
**11.8 h**, **27%** false. NWS warns earlier when it warns.

**Not yet:** no forecast rainfall, no SMS, never paged a real EM through a
flood, and not hosted (it runs on a laptop today).

## What I'm asking for

1. **Twenty minutes of feedback:** which gauges matter, and how many false
   pages a year you'd accept for an extra hour of warning.
2. **A shadow pilot** for one flood season: pages to a test inbox or
   webhook, alongside your current workflow, changing nothing about how you respond.

*Every number is reproducible from the repository; sources are listed in
`docs/pitch/dallas_em_pitch.md`. All figures are on time after the
17 Nov 2023 training cutoff unless marked otherwise.*
