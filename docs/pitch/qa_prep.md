# Questions an emergency manager will ask — and honest answers

For the presenter. Every answer is short enough to say out loud, then the
source if they want to check. Rule of thumb: answer the question asked, give
the bad number as readily as the good one, and stop.

---

## About what it is

**"How is this different from the NWS river forecasts we already get?"**
NWS forecasts about 347 points in Texas, updated by forecasters a few times a
day, and its warnings cover areas. FlowWatch forecasts every USGS gauge — all
18 in Dallas County, including the 13 NWS doesn't forecast — every 15 minutes,
with a height, an 80% range and a stated chance of flooding at that gauge. At
gauges where NWS does forecast, its forecast is shown beside ours, and NWS's
takes precedence. It's a second pair of eyes at gauge level, not a
replacement. *(Slide 7; scorecard.)*

**"Is this AI? What kind of model?"**
Gradient-boosted decision trees (XGBoost), trained on about 16 years of USGS
gauge records, October 2007 to November 2023. Not a neural network — there's code for
one, but none is trained. Every forecast lists the readings that moved it
most, so it's explainable. *(README, model section.)*

**"Is it official?"**
No. It's not an NWS product and never claims to be; pages say "NWS warnings
take precedence". The ask is a shadow pilot that changes nothing about how
you respond.

## About the numbers

**"Forty-seven percent false alarms — that's a lot."** (46.9% live, measured)
It is, and here's what "false" means: the page said moderate flooding was
possible and the river stopped short. In Dallas (59% live, 13 of 22 pages;
61% with instant data), none of the 14 false pages
came on a quiet river; 79% came with the river already in minor flooding, a
median 0.8 ft short of moderate. NWS's river warnings run 26.7% false — with
an 11.8-hour median lead against our 3. And the threshold is a dial: at 50%,
false alarms drop to under a quarter (23–24%), and it still warns more floods before
onset than NWS's river warnings (76% vs 67%), with less lead. Where to set it
is your call. *(Slides 6 and 9; §5z, §5y.)*

**"What does 79% warned an hour ahead actually mean?"**
Of 303 moderate floods at Texas's official-stage gauges on time the model
never saw, 79% got a page at least an hour before the river reached moderate
stage — replayed through the live system with the data as late as it really
arrives, about 40 minutes. With instant data it would be 92%; the gap is the
USGS data delay. *(Slide 9; §5x.)*

**"What about Dallas specifically?"**
The hardest numbers in the talk. Nine moderate floods at the county's five
official gauges: 2 paged before onset live — the Elm Fork near Carrollton
5½ hours ahead, White Rock Creek 1¼ — and 5 more within 15 minutes of onset.
Eight of the nine were White Rock Creek, which goes from quiet to flood in
about two hours. On Dallas's urban creeks this is situational awareness, not
warning. *(Slide 5.)*

**"Which of these results did the model see in training?"**
The 2013, 2015 and 2017 floods (Halloween, Wimberley, Harvey) are in-sample —
say "in-sample" every time. Kerr County 2025 and all the statewide and Dallas
rates are on time after the November 2023 cutoff. But the routing rule was
designed after looking at Kerr County, so Kerr isn't independent proof of it.

**"How accurate are the heights?"**
Mean error 0.017 ft one hour out and 0.096 ft six hours out on unseen time,
better on average than assuming the river stays put. Not on every river: live,
at about one gauge in four that was moving, six-hour heights did worse than
"stays put" — slow rivers on long recessions. The chance-of-flooding numbers
are calibrated separately: a stated 25% comes true 26–28% of the time.
*(Scorecard, "What is weak".)*

## About failure

**"Why didn't it warn for Kerr County?"**
Two reasons. At Hunt the river went from normal to major in two hours on rain
no gauge sees — nothing gauge-based could warn. At Kerrville it was a defect:
the model saw Hunt in record flood and still forecast Kerrville at 5.4 ft. The
fix is routing — page when an official gauge upstream floods and rises fast —
which replayed live gives Kerrville about 1¼ h and Comfort 2¾ h, a little
ahead of NWS's Flash Flood Warnings there and behind their river warnings.
*(Slides 2–3.)*

**"What happens if a gauge breaks or USGS goes down?"**
- A gauge that stops reporting while its river is high sends one "gauge not
  reporting" notice instead of silence, and an open alert is never
  all-cleared from a dark gauge.
- If the whole USGS feed fails, the system refuses to run and says so, rather
  than reading quiet rivers.
- USGS retires its old feed in February 2027; FlowWatch already reads the
  replacement and switches over by itself.
- A heartbeat tells someone if the whole system stops.
*(Alerting rules; go-live checklist.)*

**"Has it ever sent a false page live?"**
Yes, and say it plainly. On 18–19 October a sensor on the Rio Grande in Big
Bend failed: it jumped ten feet overnight in a dry week, while NWS forecast
three feet. FlowWatch paged on it (to a test log, nobody received it). Now
every reading is checked against NWS's forecast where one exists, and a page
from a gauge that disagrees says "CHECK THE GAUGE". And on its first night,
5 October, two bugs sent false pages at five gauges; both fixed that day.
*(Test plan, 19 Oct; slide 10 notes.)*

**"Has it ever caught a real flood live?"**
Not yet — no official gauge has reached moderate flooding while it has been
running. It has watched three NWS-advised rises (Pease River, Beaver Creek,
Red River) and correctly paged nothing; on all three the river stayed below
moderate. That's exactly why the ask is a shadow pilot. *(Test plan.)*

**"Would it help for low-water crossings or street flooding?"**
No. It forecasts rivers at USGS gauges — 18 in Dallas County. It says nothing
about a street or a crossing between gauges.

**"Why not use rainfall forecasts?"**
Tested, including with a perfect one — the rain that actually fell, averaged
over each basin. At the same false alarm rate it warned no more floods,
because heavy rain without a flood is far more common than heavy rain with
one. Flash creeks are what NWS Flash Flood Warnings are for. *(§5r.)*

## About running it

**"Who maintains this? What happens when you go to college?"**
Honest answer: it's a student project. The code is open
(github.com/aadison1/FlowWatch), it deploys to a ~$6/month server with one
command tested on every change, and it reports its own health. A long-term
pilot would need an owner — that's part of what the debrief should decide.

**"What would we have to do?"**
Give a test inbox or a Teams/Slack channel. Pages go there for one flood
season, alongside your current workflow. Nothing about your response
changes. Then twenty minutes after the first real event: what helped, what
was noise.

**"Can it feed our CAD or EOC system?"**
Every forecast is available as JSON (TX-FloodForecast-1.0) with flood
probability by hour, height ranges, data quality, whether the gauge's stages
are official, and how far ahead it can be trusted — specified field by field
in `docs/em_payload_schema.md` with a JSON Schema. Pages go by webhook (JSON,
a Teams card, or Slack/Google Chat text) or email. It describes forecasts; it
never tells your system to do anything. No personal data anywhere.

**"How would we know if it stopped working?"**
Two heartbeats tell the operator: one if it stops or fails, one hourly for
slow problems (forecast skill slipping, NWS changing a flood stage, disk,
restarts). And a labelled TEST page reaches your channel once a week — if
that stops arriving, so would real pages. *(docs/operations.md.)*

**"Is it running on your laptop right now? What if the laptop sleeps?"**
Yes, today it runs on my laptop, and that's exactly why a pilot needs a
server. On 22 October the laptop, unplugged, slept about seven hours in all: no forecasts,
no pages. It reported itself degraded and refused to page on stale data, but
nobody was told, because the heartbeat that would tell someone only works
once it's hosted. *(launch_readiness.md, known limits.)*

**"How much does it cost?"**
About $6 a month for a server. The data (USGS, NWS) is public and free.

---

If you don't know: "I don't know — I'll find out and email you." Then do.
