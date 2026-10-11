# FlowWatch: gauge-level flood forecasts for Dallas County

*Aadi Soni · Dallas, TX · mr.aadi.soni@gmail.com · github.com/aadison1/FlowWatch*

## What it is

FlowWatch forecasts every USGS stream gauge in Texas, including all 18 in
Dallas County, six hours ahead. It refreshes every 15 minutes from the live
USGS feed. For each gauge and each hour it gives:

- **the predicted river height**, with an 80% range;
- **the chance of reaching moderate and major flood stage** (a stated 25%
  chance comes true about 26–28% of the time);
- **how far ahead this gauge can be trusted.** On White Rock Creek at
  Greenville Ave that is 4 hours, and the forecast says so.

When the chance of moderate flooding at a gauge with an NWS flood stage
reaches 20%, or a flood wave is coming down from an official gauge upstream,
it sends **one page per flood**, not one per update. Each page
reads like *"34% chance of moderate flooding in 3h at …"* and carries a
machine-readable payload (`TX-FloodForecast-1.0`) that a CAD or EOC system
can ingest.

**What it is not:** a replacement for NWS warnings, or a faster one. It is
the per-gauge detail that NWS polygons do not give.

## Two results to hear first

**Kerr County, 4 July 2025.** This flood happened after the model's
training data ends, so the model never saw it. Replayed through the real
paging pipeline, FlowWatch paged Hunt, Kerrville and Comfort **only as each
reached flood stage: no warning.** NWS Flash Flood Warnings came 0.4 to 2.6
hours earlier at all three.

- At Hunt, that is physics. The river went from normal to major flooding in
  two hours, on rain no river gauge can see.
- At Kerrville and Comfort, it was a defect. The model read Hunt in record
  flood and still forecast Kerrville to rise a few feet.
- A routing rule fixes it: page a gauge when an official gauge upstream is
  flooding and rising fast. That reaches Kerrville 2 h and Comfort 3 h
  ahead, at a measured cost of 11 extra false pages statewide over 2.6
  years. **It is switched on.** In Dallas County it changes nothing: the same
  floods are warned and there are the same false pages either way.

**Wimberley, Memorial Day 2015** (this flood was part of the training data,
so if anything the result is generous): **zero hours of warning.** The
Blanco rises to major flooding in about 90 minutes. A gauge-based forecast
cannot warn there, and FlowWatch does not pretend to.

## Dallas County, on time the model never saw (Nov 2023 – Jul 2026)

Five of Dallas County's 18 gauges have official NWS flood stages. They saw
**9 moderate floods** in that period.

| | at the default 20% threshold |
|---|---|
| floods paged ≥ 1 hour before onset | **7 of 9** |
| median warning | **1 hour** (2 h on the 3 slow-rising floods; 6 of 9 were fast-rising) |
| pages that were false alarms | **65%**: 17 of 26 pages (about 2 pages per gauge per year, 1.3 false) |
| false pages on a quiet river | **0 of 17** |
| false pages with the river in minor flooding | **82%**, cresting a median **1.1 ft** short of moderate |

Ten of the 17 false pages were White Rock Creek at Greenville Ave, the
county's flashiest gauge. At a 50% threshold Dallas gets 9 false pages
instead of 17, but only 5 of the 9 floods are paged an hour ahead, and half
the pages are still false. **Where to set that dial is your call, not ours.**

## Statewide, against NWS on the same 336 gauges and 304 floods

| | FlowWatch (20%) | NWS river Flood Warnings |
|---|---|---|
| floods warned at least 1 h before onset | **92%** | 67% before onset |
| median warning | 4 h | **11.8 h** |
| false alarm rate | 48% | **27%** |

NWS warns much earlier when it warns. FlowWatch warns more floods, with a
probability per gauge, at roughly twice the false-alarm rate.

## What I'm asking for

1. **Twenty minutes of feedback:** which Dallas gauges matter to you, and
   how many false pages per year you would tolerate for an extra hour of
   warning.
2. **A shadow pilot:** FlowWatch pages a test inbox or webhook during the
   next flood season, alongside your current workflow, and changes nothing
   about how you respond.

*Every number above is reproducible from the repository (the sources are
listed in `docs/pitch/dallas_em_pitch.md`). Severity and alert figures are
measured on time after the 17 Nov 2023 training cutoff unless marked
otherwise.*
