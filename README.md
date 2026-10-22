# FlowWatch

Hyperlocal, real-time flash flood prediction for Texas, starting with Dallas County.
Produces confidence-scored severity predictions (NONE / LOW / MODERATE / HIGH /
CRITICAL) with a predicted height and interval at each individual gauge, out to six
hours, plus a live statewide map, a per-county view, and episode-based alerting.

Built by Aadi Soni.

## What it does, measured

Each gauge gets a six-hour forecast of its height, with a calibrated 80%
interval, and from that forecast: the most likely flood class, how confident
that call is, and the **chance of reaching moderate and major flood stage**
hour by hour. Alerts go out when that chance reaches 20%, or when an
official gauge upstream is in moderate flooding and rising fast (a flood wave
on its way down).

Measured on time the model never saw (after 2023-11-17), at the 336
official-stage gauges NWS's river warnings were scored on, against the same
304 moderate-or-worse floods (live: 303 of them; one gauge has no archived
readings):

| | this system, live | (with instant data) | NWS river Flood Warnings |
|---|---|---|---|
| floods warned ahead of onset | **87% before onset; 79% ≥ 1 h ahead** | 92% ≥ 1 h | 67% before onset |
| median lead | 3 h | 4 h | **11.8 h** |
| false alarm rate | 46.9% | 47.3% | **26.7%** |

"Live" counts what a backtest cannot: the newest USGS reading is a median
42 min old when the system decides. Every one of those floods' real
readings was replayed through the live system with that delay (§5x–§5y).
NWS's figures already include their own delays. In Dallas County, whose
urban creeks rise in about two hours, that leaves 2 of 9 floods warned
before onset live, both at least an hour ahead, and five more within 15 minutes
of onset (7 of 9 at least an hour ahead with instant data).

The 20% threshold is a dial: at 50%, live, 23–24% of pages are false (estimated)
and 63% of floods are still warned an hour ahead (76% before onset), at a
median lead of 1.75 h (with instant data: 22.4% and 86%). NWS warns much earlier when it
warns; this system's case is a per-gauge forecast with a stated probability,
not speed. Height forecasts beat "the river stays put" on average at every horizon
(mean error 0.017 ft at one hour, 0.096 ft at six; live, not at every river —
worse at 32 of 126 moving gauges at six hours), and the probabilities
mean what they say (a stated 25% chance comes true 26–28% of the time).
Full account in [`docs/nws_baseline_comparison.md`](docs/nws_baseline_comparison.md)
§5k–§5p and, in one page, [`docs/model_scorecard.md`](docs/model_scorecard.md).

**How much warning it actually gives depends on the river, and the system says so.**
With instant data, on slow-rising rivers 98% of floods are paged at least an hour
ahead, median lead 4 h. On fast-rising ones it is 64%, median 1 h, and on the flashiest it is zero, because
it cannot be otherwise: a creek that goes from below
action stage to major flooding in ninety minutes has nothing in its level history to
read six hours out. Replayed through the real alerting pipeline, the Memorial Day
2015 Blanco River flood at Wimberley produced **one alert, at the hour the river
reached moderate flooding — zero hours of warning** (and that flood is in the
training period, so the real figure is no better). Every forecast now carries a per-gauge
`horizon_reliability` block and caps its own confidence where the watershed cannot
support the horizon. Details in
[`docs/nws_baseline_comparison.md`](docs/nws_baseline_comparison.md) §5d–§5e.

## Status (October 2026)

- **Model v8:** XGBoost, 24 models per bundle (per horizon: height change,
  severity class, and 10th/90th-percentile height). Trained on 735 gauges,
  2007–2023; everything after 17 November 2023 is held out. There is **no
  LSTM**: the code for one exists, but none has been trained into the bundle.
- **Paging:** at a 20% chance of moderate flooding at an hour the gauge can
  be trusted that far ahead, or on an upstream flood wave, at official-stage
  gauges only, one page per flood. The numbers above
  are this exact stream.
- **Tested end to end:** 356 Python + 45 dashboard tests in CI, and the Docker
  image built and booted in CI on every push; a 26-hour soak, outage and
  failure injection (`docs/test_plan.md`).
- **Checks itself live:** every live forecast is scored against what the river
  then did (rolling 7 days, `/health` → `live_skill`); over its first 20 hours
  it beat "the river stays put" on average at every horizon from 1 to 6 h. An audit of
  the data feed found the 5-minute gauges (194, most of the Hill Country)
  were being fed inputs 20 minutes apart, and the live score, split by
  gauge, showed it had cost them their edge; fixed 2026-10-15
  (`docs/nws_baseline_comparison.md` §5v).
- **Rehearsed end to end:** Kerr County 2025, Dallas May 2024, the lower
  Trinity's three-week flood and Harvey were replayed through the real
  dispatcher every 15 minutes, pages delivered to a webhook
  (`scripts/83`). It found and fixed an all-clear 15 minutes before Comfort
  flooded, a dark gauge paging a dry river for a day, the reliable-horizon
  gate off in county mode, and 232 pages in 24 days on one slow flood (now
  68). Harvey also showed a gauge going dark at a high river paged nobody;
  it now sends one "gauge not reporting" notice (Buffalo Bayou: 7½ h before
  it reported again at 41.9 ft). `docs/nws_baseline_comparison.md` §5z′.
- **Reviewed for silent failures:** the paging code, the server, the
  deployment scripts and the dashboard were each reviewed independently
  (2026-10-18), then the day's fixes were reviewed again. What was found —
  an all-clear possible during a USGS outage, a county-panel forecast that
  was not live, a deploy that left port 8001 open beside HTTPS, among others
  — is fixed and listed in `docs/model_scorecard.md`; what was not fixed
  (a frozen sensor reads as healthy) is listed there too.
- **Ready for USGS's feed change:** the legacy gauge feed is retired in
  Q1 2027. The API already reads the replacement and fails over to it
  per request, each gauge pinned to the same sensor (`scripts/75`).
- **Not hosted yet.** It runs on a laptop today, and a sleeping laptop warns
  nobody. Going live on a ~$6/month Ubuntu server is one command
  (`deploy/push_to_server.sh`), tested on a fresh Ubuntu 24.04 machine in CI
  on every push; the checklist is `docs/go_live.md`.

## Validation

**Start with [`docs/model_scorecard.md`](docs/model_scorecard.md)** — one page
on what this system does well, where it does not, and how much of each claim is
actually backed.

Backtested against the full historical dataset (~800 TX gauge stations) and against
three real, named historical Texas flash floods (Memorial Day 2015 / Wimberley,
Hurricane Harvey 2017 / Houston, Halloween 2013 / Onion Creek) — see
[`docs/historical_event_validation.md`](docs/historical_event_validation.md) for the
full results, including an honest account of where and why it fell short.
**All three floods predate the 2023-11-17 training cutoff, so they are
in-sample**: they show how the system behaves in a real flood, not how well it
forecasts unseen ones. The unseen-time numbers are the table above.

**The one unseen catastrophic flood is the result to read first.** On 4 July
2025 the Guadalupe flooded Kerr County after the training cutoff. Replayed
through the real dispatcher, Hunt, Kerrville and Comfort were each paged at
the hour they reached moderate flooding — no warning — and NWS's Flash Flood
Warnings were earlier at all three. Downstream of Hunt the crest took hours
to arrive and the model was reading the upstream gauge the whole time. A
retrain did not fix that; a routing rule did: since 2026-10-11 the dispatcher
also pages a gauge when an official gauge upstream is in moderate flooding and
rising fast. Replaying the flood's real readings through the live system, with
today's data delays, that pages Kerrville about 1¼ h and Comfort about 2¾ h
before onset (Kerr County motivated the rule, so this is not independent
confirmation).
Details in [`docs/historical_event_validation.md`](docs/historical_event_validation.md).

Those lead times are also compared against what the National Weather Service
actually issued for the same events, in
[`docs/nws_baseline_comparison.md`](docs/nws_baseline_comparison.md). NWS's Flash
Flood Warning was earlier on all three, so this system's case rests on
gauge-level specificity — predicted height, severity class, and confidence
interval per station — rather than on beating NWS to the alert.

**Rainfall barely enters the forecast.** Point rainfall from airport stations
covers only 2016 onward and about a third of gauges, and a controlled test with
gridded 1 km rainfall (NOAA AORC) found no improvement — upstream gauge levels
already carry the signal (§5g–§5h). Treat this as a system that forecasts floods
from river dynamics. Forecast rainfall would not change that much: tested
with a *perfect* forecast (the rain that actually fell, averaged over each
basin), it warns no more floods at the same false alarm rate and only a few
more flash floods (§5r).

Only 366 of the 800 gauges have flood stages designated by the NWS. The rest
use stages estimated from the gauge's own history, which are far less
reliable and are flagged as `estimated` everywhere they surface — see
[`docs/fallback_threshold_calibration.md`](docs/fallback_threshold_calibration.md),
which also covers why those estimates were recalibrated in September 2026 and
what the old ones got wrong.

## Quick start

Rebuilding the dataset or retraining requires the external data drive ("NONAME")
mounted at `/Volumes/NO NAME/FlashfloodSpread/` — `data/` and `models/` in this repo
are symlinks to it and are not tracked in git.

**Running the system does not.** Serving reads ~170 MB of model and lookup
files, which `scripts/27_export_runtime_bundle.py` copies into a self-contained
directory, and `scripts/48_serve.py` runs everything from it — the API, the
dashboard at `/app/`, and the alert dispatcher every 15 minutes:

```bash
python3 scripts/27_export_runtime_bundle.py ~/flowwatch-runtime   # once per retrain
python3 scripts/48_serve.py                                          # then open http://localhost:8001/app/
python3 scripts/49_system_check.py                                   # checks the running system
```

See [`docs/deploy.md`](docs/deploy.md) for keeping it running (launchd or a container).

Live forecasts still need network access to USGS NWIS (and Iowa State IEM for
precipitation). Re-export the bundle after any retrain — a stale one serves the old
model without saying so.

```bash
# Python deps
pip install -r requirements.txt

# Run the data + training pipeline (in order, scripts/10 through scripts/13)
python3 scripts/10_download_iv_data.py
python3 scripts/11_compute_flood_stages.py
python3 scripts/12_build_forecast_dataset.py
python3 scripts/13_train_forecast_model.py

# API (port 8001)
python3 scripts/14_forecast_api.py

# Dashboard (port 3000)
cd web && npm install ajv@^8 --legacy-peer-deps && npm start
```

## Testing

```bash
pip install -r requirements-dev.txt
pytest tests/ -v
```

Every live forecast also carries a `data_quality` block reporting whether the gauge
feeding it is actually still reporting — stale and dead gauges cap forecast
confidence and raise an explicit flag rather than being silently forecast from.
This exists because of Hurricane Harvey; see the validation doc above.

Runs against small synthetic fixtures (`tests/fixtures/`), not the real trained
model or external drive — this suite needs neither and runs in CI on every push
(see `.github/workflows/tests.yml`). Regenerate fixtures with
`python3 tests/fixtures/generate_fixtures.py` if `scripts/14_forecast_api.py`'s
expected feature columns ever change shape.

### Pipeline health check

```bash
python3 scripts/24_pipeline_health_check.py
```

Pings every live external dependency (USGS, IEM, NWS) plus the local API and
reports pass/fail. A diagnostic, not the alerting system — that is `scripts/33`.

### Alerting

```bash
python3 scripts/33_alert_dispatcher.py --counties 48113 --dry-run --stdout
```

Alerts on *episodes*, not readings: a gauge going HIGH, staying a while and coming
back down is one alert whether it lasted two hours or fourteen. Polled every fifteen
minutes through a 14-hour flood that is one page and two reminders, not 56. It pages
when a gauge's forecast gives a 20% chance of moderate flooding within six hours —
and within the gauge's own reliable horizon (official-stage gauges only), quotes that chance in the message, and a stale sweep
or an unpollable county exits non-zero rather than going quietly silent. See [`docs/alerting.md`](docs/alerting.md).

## Structure

```
scripts/
  10-17   data pipeline: USGS gauge data, flood stages, dataset build, model
          training, API server, precipitation, river network, boundaries
  18      backtest against real named historical flood events
  19      map geometry prep (FEMA zones + streams) for the frontend
  20      comprehensive backtest across the full historical dataset
  21      API fuzz/edge-case testing
  22      hyperparameter search
  23      targeted evaluation for small/rare station categories
  24      external-dependency health check
  25      compare model lead time vs. actual NWS warnings (needs
          requirements-geo.txt; no external drive required)
  26-27   validate estimated flood stages; export the drive-free runtime bundle
  28-31   false-alarm analysis: episode-level rates, county alert load, what
          the false alarms were wrong by, and which horizons each gauge can
          physically support
  32      per-gauge horizon reliability the API loads to cap confidence
  33      alert dispatcher — episode-based, the part that tells somebody
  34      replay real floods through the real alerting pipeline
  35-37   rainfall: a watch layer that did not work, an audit of why, and
          gridded AORC rainfall covering the whole record
web/      React + Leaflet dashboard (time-slider flood map, mobile-responsive)
tests/    pytest suite against synthetic fixtures — see Testing above
docs/     historical validation report, model maintenance policy
data/     -> external drive (symlink, not tracked)
models/   -> external drive (symlink, not tracked)
```

## Documentation

- [`docs/historical_event_validation.md`](docs/historical_event_validation.md) —
  backtest against Memorial Day 2015, Harvey 2017, Halloween 2013
- [`docs/nws_baseline_comparison.md`](docs/nws_baseline_comparison.md) —
  model lead time vs. actual NWS warnings, and what it does and doesn't support
- [`docs/model_scorecard.md`](docs/model_scorecard.md) — **read this first**:
  what is solid, what is weak and by how much, what is unknown, and what the
  2026-09 audit found and fixed
- [`docs/model_maintenance_policy.md`](docs/model_maintenance_policy.md) —
  retraining cadence, triggers, and known standing limitations
- [`docs/alerting.md`](docs/alerting.md) — the dispatcher: episode
  deduplication, gating defaults, exit codes, and what it still is not
- [`docs/fallback_threshold_calibration.md`](docs/fallback_threshold_calibration.md)
  — why the estimated flood stages were rebuilt and what the old ones got wrong
- [`docs/go_live.md`](docs/go_live.md) — putting it on a server: the
  checklist, ~45 minutes
- [`docs/operations.md`](docs/operations.md) — running it through a season:
  every recurring task, what each alert email means, backups, rollback,
  the USGS feed retirement in Feb 2027
- [`docs/pilot_setup.md`](docs/pilot_setup.md) — for the receiving office:
  what a page says, how to receive pages (email, Teams, Slack, CAD/EOC)
- [`docs/em_payload_schema.md`](docs/em_payload_schema.md) — the
  `TX-FloodForecast-1.0` payload for CAD/EOC integrators, with a JSON Schema
- [`docs/test_plan.md`](docs/test_plan.md) — every test run and its result
- [`docs/pitch/SUBMISSION.md`](docs/pitch/SUBMISSION.md) — the Dallas County
  OEM pitch kit
