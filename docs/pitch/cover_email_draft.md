# Cover email — draft for Aadi to edit and send

Fill in your phone number, then send. Attach **`docs/pitch/one_pager.pdf`**
and **`docs/pitch/FlowWatch_deck.pdf`** (the deck, exported 22 Oct, 12 pages,
no speaker notes). The deck link is private, so attach the PDF rather than
linking it.

**To:** Scott T. Forster, Department Manager / Chief of Emergency Services,
Dallas County Office of Homeland Security & Emergency Management —
scott.forster@dallascounty.org, (214) 653-6933. Optional cc: James Pogue,
Emergency Management Officer – Operations, james.pogue@dallascounty.org.
Source: the county's HSEM contact page,
https://www.dallascounty.org/departments/hsem/contact-us.php (read 22 Oct
2026). The page is undated, so a 1-minute call to the main line
(214) 653-7980 to confirm he is still the right person is worth it. (The
county judge is HSEM's director by title; the Chief runs it day to day.)

---

**Subject:** Gauge-level flood forecasts for Dallas County — request for 20 minutes of feedback

Dear Mr. Forster,

My name is Aadi Soni; I'm a high school student in Dallas. Over the past
several months I've built FlowWatch, a system that forecasts every USGS river
gauge in Texas six hours ahead, every 15 minutes, including all 18 in Dallas
County. For each gauge it gives a predicted height with a range, the chance
of reaching moderate and major flood stage, and how far ahead that gauge can
be trusted. It sends one page per flood, by email or webhook, with a JSON
payload a CAD or EOC system can ingest. It is meant to sit beside NWS
warnings, not replace them, and it is not faster than they are.

I've tried to be straight about where it falls short. On a flood the model
never saw — Kerr County in July 2025 — it gave no warning. I've since added
a rule that routes floods downstream, but I designed it after studying that
flood, so it isn't independent proof. In Dallas County, whose creeks rise in
about two hours, it would have warned 2 of 9 recent floods ahead of time, and
59% of its pages there would have been false alarms: none on a quiet river,
most with the river already in minor flooding. The attached one-page summary
and slides have the full numbers, measured on floods the model never saw.

I'd be grateful for two things:

1. **Twenty minutes of feedback** from you or your staff: which gauges matter
   to you, and how many false alarms a year would be acceptable for an extra
   hour of warning.
2. If it seems useful, **a shadow pilot** for one flood season: pages to a
   test inbox alongside your current workflow, changing nothing about how
   you respond.

I can present in person or by video, with a short live demo, at whatever
time suits you. The code is open at github.com/aadison1/FlowWatch.

Thank you for your time and for the work your office does.

Sincerely,
Aadi Soni
mr.aadi.soni@gmail.com · [phone]
