# Submission kit — Dallas County OEM

Everything for the submission, where it is, and what is left that only you
can do. State as of 22 Oct 2026: system live on the laptop, all checks green,
every number in the materials audited against the data files; deck PDF
exported; email addressed.

## What's in the kit

| Piece | Where | State |
|---|---|---|
| **Launch readiness, one page** | `docs/pitch/launch_readiness.md` | status, re-validated numbers, limits, what's left |
| Deck (12 slides + speaker notes) | https://claude.ai/artifact/8c6Wm2TxxtmDNe37rCMYBH (v50) | audited 19–20 Oct, every slide rechecked 22 Oct; **private** until you share it |
| **Deck PDF, ready to attach** | `docs/pitch/FlowWatch_deck.pdf` | exported 22 Oct from v48, 12 pages, no speaker notes (v50 changed only notes) |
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

## Tomorrow — the checklist (everything else is done)

**To send (about 30 min)**
1. Read `cover_email_draft.md`. Put in your phone number. Change any sentence
   that doesn't sound like you; keep the numbers.
2. Optional, 1 minute: call (214) 653-7980 and ask whether Scott Forster is
   still the Chief of Emergency Services (the county page is undated).
3. Send it to scott.forster@dallascounty.org with two attachments:
   `docs/pitch/one_pager.pdf` and `docs/pitch/FlowWatch_deck.pdf`.

**To keep the system reliable (2 min, recommended)**
4. Make FlowWatch start by itself after a restart or crash (I wasn't allowed
   to install this for you):
   ```bash
   pkill -f scripts/48_serve.py; sleep 5; sh deploy/install_launchd.sh
   ```
   Check: `python3 scripts/49_system_check.py` → 0 fail. Undo:
   `sh deploy/install_launchd.sh --uninstall`. Keep the Mac plugged in
   either way; unplugged, it sleeps and stops forecasting.

**Before any meeting (2 h)**
5. Read `dallas_em_pitch.md` (the master) and `qa_prep.md`. Rehearse out
   loud twice: 12 min of slides + the 5-min demo (`demo_script.md`, checked
   live 22 Oct).
6. Day of: plugged in, `python3 scripts/49_system_check.py` 30 min before.

**Still your decisions, no rush:** hosting (`docs/go_live.md`, ~$6/month,
needed for a pilot, not for sending); the paging threshold dial (20/30/50%)
is the county's call in the meeting.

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
