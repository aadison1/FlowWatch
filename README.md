# Texas Flood Forecast

Hyperlocal, real-time flash flood prediction for Texas, starting with Dallas County.
Gives emergency managers 6 hours of advance warning with confidence-scored severity
predictions (NONE / LOW / MODERATE / HIGH / CRITICAL) at the individual gauge-station level.

Built by Aadi Soni.

See [CLAUDE.md](CLAUDE.md) for full technical documentation: architecture, data
pipeline, model design, API spec, and current project status.

## Quick start

Requires the external data drive ("NONAME") mounted at `/Volumes/NO NAME/FlashfloodSpread/`
— `data/` and `models/` in this repo are symlinks to it and are not tracked in git.

```bash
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

## Structure

```
scripts/    data pipeline, model training, API server (numbered 10-17, run in order)
web/        React + Leaflet dashboard
tools/      one-off setup/utility scripts (.command files, legacy shell scripts)
logs/       pipeline run logs (not tracked in git)
data/       -> external drive (symlink, not tracked)
models/     -> external drive (symlink, not tracked)
```
