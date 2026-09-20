# FlowWatch

Hyperlocal, real-time flash flood prediction for Texas, starting with Dallas County.
Gives emergency managers 6 hours of advance warning with confidence-scored severity
predictions (NONE / LOW / MODERATE / HIGH / CRITICAL) at the individual gauge-station
level, plus a live map with a scrubbable time slider showing forecasted flood risk
statewide.

Built by Aadi Soni.

## Validation

Backtested against the full historical dataset (~800 TX gauge stations) and against
three real, named historical Texas flash floods (Memorial Day 2015 / Wimberley,
Hurricane Harvey 2017 / Houston, Halloween 2013 / Onion Creek) — see
[`docs/historical_event_validation.md`](docs/historical_event_validation.md) for the
full results, including an honest account of where and why it fell short.

Those lead times are also compared against what the National Weather Service
actually issued for the same events, in
[`docs/nws_baseline_comparison.md`](docs/nws_baseline_comparison.md). NWS's Flash
Flood Warning was earlier on all three, so this system's case rests on
gauge-level specificity — predicted height, severity class, and confidence
interval per station — rather than on beating NWS to the alert.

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

**Running the API and dashboard does not.** Serving forecasts reads ~142 MB of model
and lookup files, which `scripts/27_export_runtime_bundle.py` copies into a
self-contained directory:

```bash
python3 scripts/27_export_runtime_bundle.py ~/flowwatch-runtime
FLOODWATCH_DATA_DIR=~/flowwatch-runtime/data \
FLOODWATCH_MODELS_DIR=~/flowwatch-runtime/models python3 scripts/14_forecast_api.py
```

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
reports pass/fail — a diagnostic, not an alerting system (no email/SMS yet; see
`docs/model_maintenance_policy.md`).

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
- [`docs/model_maintenance_policy.md`](docs/model_maintenance_policy.md) —
  retraining cadence, triggers, and known standing limitations
