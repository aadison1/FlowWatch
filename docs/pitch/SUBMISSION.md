# Submission kit — Dallas County OEM

Everything for the submission, where it is, and what is left that only you
can do. State as of 20 Oct 2026: system live on the laptop, all checks green,
every number in the materials audited against the data files.

## What's in the kit

| Piece | Where | State |
|---|---|---|
| **Launch readiness, one page** | `docs/pitch/launch_readiness.md` | status, re-validated numbers, limits, what's left |
| Deck (12 slides + speaker notes) | https://claude.ai/artifact/8c6Wm2TxxtmDNe37rCMYBH (v44) | audited 19–20 Oct; **private** until you share it |
| Deck master text (on-slide, notes, sources) | `docs/pitch/dallas_em_pitch.md` | matches the deck; change both together |
| One-pager | `docs/pitch/one_pager.pdf` (from `one_pager.md`) | one Letter page, verified |
| Cover email | `docs/pitch/cover_email_draft.md` | draft — fill in name and phone, then you send it |
| Q&A prep | `docs/pitch/qa_prep.md` | the hard questions, honest answers, sources |
| Live demo script | `docs/pitch/demo_script.md` | ~5 min; Tab 3 = `demo_pages_kerr2025.txt` |
| Dashboard screenshots | `docs/pitch/screens/` | 19 Oct, the ones on slide 8 |
| What is solid / weak / unknown | `docs/model_scorecard.md` | for anyone who wants the full picture |
| Going live on a server | `docs/go_live.md` | ~45 min, one command; needs your account |
| Running it through a season | `docs/operations.md` | every recurring task, alerts, backups, rollback |
| For the county's IT / CAD people | `docs/em_payload_schema.md` (+ JSON Schema) | the `TX-FloodForecast-1.0` payload, field by field |
| For the office receiving pages | `docs/pilot_setup.md` | what a page says; email, Teams, Slack or CAD |

## Only you can do these

1. **Share the deck, or export it.** It is private. Either open it → share →
   "anyone with the link can view", or download it as PDF and attach that.
   The PDF is the safer attachment: it can't change after you send it.
2. **Fill in and send the cover email** (`cover_email_draft.md`): the
   recipient's name and your phone number. Attach `one_pager.pdf` and the
   deck PDF.
3. **Decide on hosting before or after the meeting.** Not needed to submit
   or to demo — the demo runs from the laptop. But "it runs on my laptop" is
   on slide 10 as a limit, and a pilot needs a server (`docs/go_live.md`,
   ~$6/month, about 45 minutes). If you host first, update slide 10.
4. **For a pilot: a test inbox or channel** for pages, and a free
   healthchecks.io check for the heartbeat (`docs/go_live.md` step 5).

## Plan for the next 3–4 days

**Day 1 — read and decide (2–3 h)**
- Read the master (`dallas_em_pitch.md`) top to bottom, then flip through
  the deck. Change anything that doesn't sound like you; keep the numbers.
- Read `qa_prep.md` twice. The answers you'll most need: false alarms, Kerr
  County, the Big Bend false page, and who maintains it.
- Decide: host now or after? Share link or PDF?

**Day 2 — rehearse (2 h)**
- Out loud, timed, twice: 12 min of slides, then the 5-min demo
  (`demo_script.md`). Cut words, not numbers, if you run long.
- Run the demo on the live system exactly as written. Re-read the Trinity
  "ft above now" figure that day (step 4 says so).
- Have someone ask you the `qa_prep.md` questions in random order.

**Day 3 — send**
- Export the deck PDF; check it opens and the charts show.
- Send the email with both PDFs attached.
- Run `python3 scripts/49_system_check.py` — expect 0 fail (about 25 checks).

**Day of the meeting**
- Laptop plugged in (the Mac stays awake only on power), Wi-Fi tested.
- `python3 scripts/49_system_check.py` 30 minutes before: 0 fail.
- Tabs open per `demo_script.md` (dashboard, the raw `/live` payload, the
  Kerr pages file). If Wi-Fi fails, the map shows the last sweep and every
  gauge says its data is stale — say so, that *is* the feature.

## The six rules (from the master)

1. Never say "we warn before NWS." When NWS warns, it warns earlier.
2. Never give a false alarm rate without the warning time beside it.
3. Say *in-sample* whenever 2013, 2015 or 2017 come up.
4. Dallas numbers for Dallas, not statewide ones.
5. An estimated-stage gauge is never equivalent to an NWS one.
6. Quote live lead times; backtest figures labelled "with instant data".

## Numbers to have in your head

| | Live | NWS river warnings |
|---|---|---|
| Statewide, floods paged before onset | 87% (79% ≥ 1 h) | 67% |
| Median lead | 3 h | 11.8 h |
| False alarms | 46.9% | 26.7% |
| Dallas | 2 of 9 before onset, both ≥ 1 h; 5 more within 15 min; 59% false (13 of 22) | — |
| Kerr County, with the routing rule | Kerrville ~1¼ h, Comfort ~2¾ h before; Hunt ½–1 h after | FF.W 0.4 h / 2.4 h before (Kerrville / Comfort) |

## If something breaks before the meeting

- `python3 scripts/49_system_check.py` names what failed.
- Service down: `python3 scripts/48_serve.py` (from the repo; it keeps the
  Mac awake).
- External drive missing: not needed to run or demo — the runtime bundle at
  `~/flowwatch-runtime` serves everything.
