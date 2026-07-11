# Texas Flood Forecast — Claude Code Context

> Read this entire file before touching any code. Everything you need to understand
> this project, its history, its goals, and how to work on it is here.

---

## 1. Who Is Building This and Why

**Builder:** Aadi Soni, high school student, Dallas TX. Email: mr.aadi.soni@gmail.com

**The idea:** Build a hyperlocal, real-time flood prediction system for Texas — starting with
Dallas County — that gives emergency managers 6 hours of advance warning with actionable,
confidence-scored severity predictions. This is a summer passion project that Aadi intends
to pitch directly to Dallas County Emergency Management as a real operational tool.

**The motivation is real.** Texas has the worst flash flood death toll in the United States.
The Hill Country (Guadalupe, Blanco, Pedernales river basins) kills people every year. Dallas
County floods regularly. Existing NWS alerts are too late, too coarse, and not localized
enough. This system is meant to change that — county-level, station-level, 6 hours ahead,
with confidence intervals that an emergency manager can actually act on.

**Aadi's working style:**
- Patient. Long-running processes (30+ min) are fine. Do not rush.
- One thing at a time. Do not spin up multiple processes simultaneously.
- Quality over speed. This is a 3–4 week backend build before the frontend matters.
- Data lives on an external drive (see Storage section). Do not put large files on the MacBook.
- Transitioning from Cowork → Claude Code for more efficient development.

---

## 2. The Non-Negotiables

These are hard requirements. Do not simplify, skip, or work around them:

1. **Multi-class severity output** — NONE / LOW / MODERATE / HIGH / CRITICAL. Never binary.
2. **Flood depth in feet** on every single prediction (not just gage height — depth above action stage).
3. **Confidence score (%)** on every prediction, plus confidence intervals (low/high ft).
4. **6-hour advance forecast** — T+1h, T+2h, T+3h, T+4h, T+5h, T+6h. All six horizons always.
5. **Real-time data** — live USGS NWIS IV feed on every forecast request, no stale cache.
6. **Texas-only scope** for now. Do not generalize nationally yet.
7. **SHAP feature attribution** — explainability is required for emergency manager trust.
8. **Emergency services API compatibility** — Dallas County EM schema (TX-FloodForecast-1.0).
9. **Model flexibility** — architecture must support swapping XGBoost, LSTM, or hybrid ensemble.
10. **Walk-forward temporal cross-validation only** — never random train/test splits (label leakage).

---

## 3. What the Final App Looks Like

Think weather.com radar but for floods, built for emergency managers.

**Web dashboard (React + Leaflet):**
- Dark-themed interactive Texas map centered at [31.0, -99.5]
- Every USGS gauge station rendered as a colored dot (severity-coded):
  - NONE = #2E7D32 (dark green)
  - LOW = #F9A825 (amber)
  - MODERATE = #EF6C00 (orange)
  - HIGH = #D32F2F (red)
  - CRITICAL = #4A148C (deep purple)
- Click any station → left panel shows 6-hour forecast timeline (recharts AreaChart)
- Station search with quick-access buttons: Austin, Houston, San Antonio, Wimberley
- Alert banner triggers on WARNING or EMERGENCY level stations
- County-level choropleth overlay (future: polygon fill by worst station in county)
- Header: live UTC clock, model badge, API connection status dot

**API (FastAPI on port 8001):**
- `GET /stations` — all 696 TX gauge stations with flood stage thresholds
- `POST /forecast` — 6-hour prediction given a gauge reading
- `GET /live/{station_id}` — fetch live USGS data + generate forecast in one call
- `GET /alerts/dallas` — all Dallas County stations at WARNING or above
- `GET /health` — API status + model loaded boolean
- `POST /forecast/batch` — up to 50 stations simultaneously (county overview)

**Emergency services payload** (included in every `/live/` response):
```json
{
  "schema_version": "TX-FloodForecast-1.0",
  "alert": { "level": "WARNING", "peak_severity": "MODERATE", "action_recommended": "..." },
  "forecast_summary": [{ "hour_ahead": 1, "severity": "MODERATE", "height_ft": 13.1, ... }]
}
```

**Where Aadi wants to take this:**
1. Pitch to Dallas County Emergency Management (first real customer)
2. Expand to all Texas counties, partner with TxDOT and NWS
3. Potential startup / nonprofit product for emergency management
4. Possibly national scale after Texas is solid

---

## 4. Project Structure

```
Flashflood Spread (CNN)/
├── CLAUDE.md                    ← you are here
├── scripts/
│   ├── 10_download_iv_data.py   ← USGS IV gage height + discharge, 25yr, all TX stations
│   ├── 11_compute_flood_stages.py ← NWS AHPS flood thresholds (696 stations)
│   ├── 12_build_forecast_dataset.py ← sliding-window ML dataset (rebuild after new data)
│   ├── 13_train_forecast_model.py   ← XGBoost multi-output model training
│   ├── 14_forecast_api.py           ← FastAPI production server (port 8001)
│   ├── 15_download_precipitation.py ← ASOS hourly precipitation via Iowa State IEM
│   ├── 16_build_river_network.py    ← NLDI upstream/downstream station pairs
│   ├── 17_download_boundaries.py    ← TX county, ZIP, FEMA, stream GeoJSON
│   └── _v1_archive/             ← old v1 scripts, ignore
├── web/                         ← React + Leaflet dashboard (port 3000)
│   ├── src/
│   │   ├── App.js               ← main app, StatusDot, Header, MapLegend
│   │   ├── components/
│   │   │   ├── TexasMap.js      ← Leaflet map with severity-colored markers
│   │   │   ├── ForecastPanel.js ← 6-hour recharts timeline panel
│   │   │   ├── AlertBanner.js   ← WARNING/EMERGENCY alert bar
│   │   │   └── StationSearch.js ← search + quick-access buttons
│   │   └── hooks/
│   │       ├── useForecast.js   ← fetches /live/{id} or POST /forecast
│   │       └── useStations.js   ← fetches /stations on mount
│   ├── .env                     ← SKIP_PREFLIGHT_CHECK=true
│   └── package.json             ← proxy: http://localhost:8001, ajv@^8.20.0
├── data → /Volumes/NO NAME/FlashfloodSpread/data    ← SYMLINK (external drive)
├── models → /Volumes/NO NAME/FlashfloodSpread/models ← SYMLINK (external drive)
├── BUILD_AND_TRAIN.command      ← runs script 12 then 13
├── FAST_DOWNLOAD.command        ← downloads station data, then runs full pipeline
├── RESTART_API.command          ← kills port 8001, restarts with trained model
├── FIX_AND_START_DASHBOARD.command ← fixes ajv, starts React dev server
├── MIGRATE_TO_NONAME.command    ← migrates data to external drive (already done)
└── RUN_PIPELINE_V2.sh           ← full pipeline shell script
```

---

## 5. Storage Architecture

**CRITICAL:** `data/` and `models/` are symlinks to an external hard drive called "NO NAME".

```
/Volumes/NO NAME/FlashfloodSpread/
├── data/
│   ├── raw/
│   │   ├── usgs_iv/             ← parquet per station, 25yr hourly gage height
│   │   ├── usgs_discharge/      ← parquet per station, 25yr hourly flow (cfs)
│   │   ├── precipitation/
│   │   │   └── asos/            ← parquet per ASOS station, 25yr hourly precip
│   │   │       ├── {ICAO}.parquet
│   │   │       ├── _station_index.csv
│   │   │       └── _usgs_to_asos_map.csv
│   │   ├── nhd/
│   │   │   ├── upstream_pairs.json   ← {station_id: [{upstream_id, distance_km, travel_time_h}]}
│   │   │   ├── upstream_pairs.csv    ← flat version for pandas
│   │   │   └── station_basin_info.json
│   │   └── boundaries/
│   │       ├── tx_counties.geojson       ← 254 TX counties
│   │       ├── tx_zipcodes.geojson       ← ~1,900 TX ZIP polygons
│   │       ├── tx_fema_flood_zones.geojson ← FEMA SFHA (A/AE/VE zones)
│   │       ├── tx_streams.geojson        ← major TX rivers (NHD order ≥ 4)
│   │       └── _manifest.json
│   ├── processed/
│   │   └── forecast_dataset.parquet  ← sliding-window ML dataset (rebuild after data expands)
│   └── flood_stages.csv              ← NWS AHPS thresholds (was flood_stages.json)
└── models/
    └── forecast_model_xgb.pkl ← trained model bundle (NOT YET TRAINED)
```

The MacBook only has 256GB. All data downloads must go to the external drive.
The symlinks handle this transparently — scripts use `data/` and `models/` as normal.

**If NONAME is not plugged in:** Scripts will fail with path errors. Always plug in before running.

**Data scale target:** 500+ TX gauge stations × 25 years × 8,760 hrs = ~110M water level readings.
Matched with ASOS precipitation (2012-present) = ~57M richly-featured training samples after windowing.

---

## 6. Technical Architecture (Deep Dive)

### Data Pipeline

**Source 1: USGS NWIS Instantaneous Values (script 10)**
- Endpoint: `https://waterservices.usgs.gov/nwis/iv/`
- Parameters: `00065` (gage height, ft) + `00060` (discharge, cfs) with `--discharge`
- Resolution: 15-min raw → resampled to 1-hour
- Coverage: all active TX stream gauges (~500+), 25 years of history
- Downloads in 5-year chunks to avoid API timeouts

**Source 2: ASOS Precipitation — Iowa State IEM (script 15)**
- Endpoint: `mesonet.agron.iastate.edu/cgi-bin/request/asos.py`
- Variable: `p01i` — 1-hour precipitation accumulation (inches)
- Coverage: ~150 Texas ASOS stations, matched to nearest USGS gauge within 150 km
- History: 25 years (IEM archive goes back to ~1997)
- Output: per-ASOS-station parquet + USGS→ASOS mapping CSV

**Source 3: River Network — USGS NLDI (script 16)**
- Endpoint: `labs.waterdata.usgs.gov/api/nldi/`
- Traces upstream USGS gauge sites within 500 km for each of our stations
- Outputs travel time estimates (straight-line distance × 1.4 river multiplier ÷ 3 km/h)
- Key accuracy benefit: upstream gauge spikes → early downstream flood warning

**Source 4: Geographic Boundaries (script 17)**
- Texas county polygons: Census TIGER REST API (254 counties)
- Texas ZIP code polygons: Census TIGER REST API (~1,900 ZCTAs)
- FEMA flood zones: FEMA NFHL ArcGIS REST (SFHA zones A/AE/VE)
- Texas rivers: USGS NHD flowlines (Strahler order ≥ 4)

**Flood stage thresholds** (from NWS AHPS API, script 11):
- Action stage, Minor flood, Moderate flood, Major flood
- Used to label severity classes during feature engineering

### Feature Engineering (script 12)

**Sliding window approach:**
- Lookback: 48 hours of gage height history
- Forecast: 6 hours ahead (T+1h through T+6h)
- Window step: 1 hour

**Features per window:**
```python
# Lag features
height_lag_1h, height_lag_2h, height_lag_3h, height_lag_6h,
height_lag_12h, height_lag_24h, height_lag_36h, height_lag_48h

# Rate-of-change features
rate_1h, rate_3h, rate_6h, rate_12h, rate_24h

# Rolling statistics
rolling_mean_6h, rolling_mean_12h, rolling_mean_24h,
rolling_std_6h, rolling_std_12h, rolling_std_24h,
rolling_max_6h, rolling_max_12h, rolling_max_24h

# Flood stage context
depth_above_action, depth_above_minor, depth_above_moderate,
pct_of_minor_stage, pct_of_major_stage

# Historical percentiles (station-specific)
historical_p50, historical_p75, historical_p90, historical_p95, historical_p99

# Temporal features
hour_sin, hour_cos, month_sin, month_cos, day_of_week_sin, day_of_week_cos

# Station geography
latitude, longitude, coastal_flag (lat < 29.5),
hill_country_flag (lat 29.5–31.5, lon -100 to -98)
```

**Target variables (per horizon h in {1,2,3,4,5,6}):**
```python
target_height_{h}h       # gage height in feet at T+h
target_severity_{h}h     # 0=NONE, 1=LOW, 2=MODERATE, 3=HIGH, 4=CRITICAL
target_depth_{h}h        # depth above action stage at T+h
```

**Known bug (FIXED):** Some parquet files have tz-aware DatetimeIndex, others tz-naive.
After `pd.concat()` across stations, `sort_values("datetime")` crashed with TypeError.
Fix: strip tz before resample (per-station) and after concat (post-merge normalization).

### Model Architecture (script 13)

**Per-horizon multi-output XGBoost:**
For each of the 6 forecast horizons, four models are trained:
1. `horizon_models_reg[h]` — XGBRegressor → predicted height in feet
2. `horizon_models_cls[h]` — XGBClassifier (5-class) → severity category
3. `horizon_models_q10[h]` — XGBRegressor (quantile 0.10) → lower confidence bound
4. `horizon_models_q90[h]` — XGBRegressor (quantile 0.90) → upper confidence bound

Total: 24 XGBoost models per trained bundle.

**Training config:**
- Walk-forward temporal cross-validation (4 folds), never random splits
- StandardScaler on feature matrix (fitted on train, applied to test)
- Class weights: inverse frequency (handles severe event imbalance)
- XGBoost params: n_estimators=500, max_depth=6, learning_rate=0.05, subsample=0.8

**Model bundle** (`forecast_model_xgb.pkl` via joblib):
```python
{
  "feature_cols": [...],        # exact feature names the model expects
  "scaler": StandardScaler,     # fitted scaler
  "horizon_models_reg": {1: model, 2: model, ...},
  "horizon_models_cls": {1: model, 2: model, ...},
  "horizon_models_q10": {1: model, 2: model, ...},
  "horizon_models_q90": {1: model, 2: model, ...},
  "forecast_horizons": [1, 2, 3, 4, 5, 6]
}
```

**Heuristic fallback** (when no model is loaded):
The API detects `model_loaded = False` and generates heuristic forecasts using
linear extrapolation of the current rate of change. Confidence is fixed at 40%.
Every heuristic response includes `"interpretation": "Heuristic extrapolation (no model). Run script 13 to train."`

### API Architecture (script 14)

**FastAPI on port 8001, Uvicorn ASGI**

Key design decisions:
- CORS: `allow_origins=["*"]` — open for dashboard and EM integrations
- Pydantic v2: uses `model_config = {...}` not deprecated `class Config:`
- Live USGS fetch: `fetch_live_usgs()` hits NWIS IV API with 15-min window, retries 3x
- Feature builder: `build_forecast_features()` produces identical features to script 12
- Station metadata: loaded from `data/flood_stages.json` at startup (696 stations)
- Model: loaded from `models/forecast_model_xgb.pkl` at startup if it exists
- All stations include `"live": True` in /stations response so dashboard uses /live/{id}

**Region flags (must match script 12 exactly):**
```python
coastal_flag = 1 if latitude < 29.5 else 0
hill_country_flag = 1 if (29.5 <= latitude <= 31.5 and -100 <= longitude <= -98) else 0
```

### Dashboard Architecture (web/)

**React 18, Leaflet, recharts, CRA**

Key files:
- `App.js`: Layout, StatusDot (polls `/health` every 30s), alert banner logic
- `TexasMap.js`: Leaflet map, 696 markers, dark CartoDB tiles, click handler adds `live: true`
- `ForecastPanel.js`: recharts AreaChart of 6-hour prediction, severity colors, confidence band
- `AlertBanner.js`: dismissible red/orange bar for WARNING/EMERGENCY stations
- `StationSearch.js`: fuzzy search over station names, quick-access buttons
- `useForecast.js`: if `station.live`, calls `GET /live/{id}`; else `POST /forecast`
- `useStations.js`: fetches `/stations` on mount, populates map

**Dev server quirk:** CRA ships with ajv@6 but webpack-dev-server needs ajv@8.
Fix: `npm install ajv@^8 --legacy-peer-deps` before `npm start`. Already in `FIX_AND_START_DASHBOARD.command`.

**Proxy:** `package.json` has `"proxy": "http://localhost:8001"` — relative URLs (like `/health`)
go through the proxy. Absolute URLs (`http://localhost:8001/stations`) go direct (CORS required).

---

## 7. Current State — What Is and Isn't Done

### ✅ Done and on disk

| Component | Status | Location |
|-----------|--------|----------|
| USGS station data | 54 stations, 3yr hourly | `data/raw/usgs_iv/*.parquet` |
| Flood stage thresholds | 696 TX stations | `data/flood_stages.json` |
| Forecast dataset | 100MB, ~1.3M windows | `data/processed/forecast_dataset.parquet` |
| Dataset builder script | Timezone bug fixed | `scripts/12_build_forecast_dataset.py` |
| Model training script | Written, not yet run to completion | `scripts/13_train_forecast_model.py` |
| API server | Working in heuristic mode | `scripts/14_forecast_api.py` |
| React dashboard | Compiled, working, 696 stations | `web/` |
| Live USGS endpoint | Tested, returning real data | `GET /live/08158000` |
| Emergency services payload | TX-FloodForecast-1.0 schema | In every /live/ response |
| Data migration to NONAME | Complete, symlinks in place | `/Volumes/NO NAME/FlashfloodSpread/` |

### ❌ Not done yet — Data Phase

Run these IN ORDER with NONAME plugged in. Each takes time; run one at a time.

| Step | Script | Est. Time | Notes |
|------|--------|-----------|-------|
| 1. Expand USGS to 25yr, all stations | `python3 scripts/10_download_iv_data.py --years 25` | 2–5 hrs | Resumable. Also add `--discharge` for flow data. |
| 2. Recompute flood stages | `python3 scripts/11_compute_flood_stages.py` | 10–20 min | Run after step 1 so new stations get thresholds |
| 3. Download ASOS precipitation | `python3 scripts/15_download_precipitation.py` | 1–3 hrs | Resumable. Requires USGS index from step 1. |
| 4. Build river network | `python3 scripts/16_build_river_network.py` | 30–60 min | Resumable. Requires USGS index from step 1. |
| 5. Download boundaries | `python3 scripts/17_download_boundaries.py` | 5–20 min | Counties, ZIPs, FEMA zones, streams. |
| 6. Rebuild ML dataset | `python3 scripts/12_build_forecast_dataset.py` | 30–60 min | Will be much larger after all data is in |
| 7. Train model | `python3 scripts/13_train_forecast_model.py` | 20–45 min | Close everything else first |

### ❌ Not done yet — Model + App Phase

| What | Why | Priority |
|------|-----|----------|
| Add precipitation features to dataset builder | Script 12 currently only uses gage height | **After step 3** |
| Add upstream lag features to dataset builder | Script 12 needs to join upstream gauge readings | **After step 4** |
| SHAP explainability in API | Script exists in _v1_archive | Medium |
| Model performance validation | Backtest vs Harvey 2017, Memorial Day 2015 | High |
| Dallas County EM pitch deck | After model is solid | Low for now |
| Production deployment | Cloud hosting (after local works well) | Future |

---

## 8. Environment and Dependencies

**Python:** macOS system Python 3 via Miniconda base environment
**Key packages:** pandas, pyarrow, xgboost, scikit-learn, fastapi, uvicorn, joblib, requests, pydantic (v2)
**Node:** npm, CRA (create-react-app), React 18, Leaflet, recharts

**Start commands:**
```bash
# API (port 8001)
cd ~/Downloads/Flashflood\ Spread\ \(CNN\)
python3 scripts/14_forecast_api.py

# Dashboard (port 3000) — from web/ directory
cd ~/Downloads/Flashflood\ Spread\ \(CNN\)/web
npm install ajv@^8 --legacy-peer-deps  # only needed first time
npm start
```

---

## 9. What Comes Next (Roadmap)

**Phase 1 — Model (immediate):**
Train `forecast_model_xgb.pkl` to completion. Validate against known TX flood events
(Harvey 2017, Memorial Day 2015, Halloween 2013 floods). Target: F1 > 0.82 on HIGH/CRITICAL.

**Phase 2 — Data quality (weeks 1–2):**
- Add MRMS QPE (Multi-Radar Multi-Sensor quantitative precipitation) as features
- Add upstream gauge pairs (if station A spikes, downstream B will flood in ~Xh)
- Expand from 54 to 200+ stations covering all major TX river basins
- Backfill 5 years of history (currently 3 years)

**Phase 3 — Model improvement (weeks 2–3):**
- LSTM layer on top of XGBoost for temporal sequence modeling
- Hybrid ensemble: XGBoost + LSTM weighted by recent performance
- Per-basin model tuning (Hill Country behaves differently than coastal plains)
- SHAP integration into API `/live/` response for explainability

**Phase 4 — Dashboard (week 3–4):**
- County choropleth polygons (Texas county GeoJSON overlay)
- Real-time updating map (WebSocket or polling every 5 min)
- SHAP waterfall chart in forecast panel
- Mobile-responsive layout
- Embed-ready widget for county EM websites

**Phase 5 — Pitch (week 4+):**
- Backtest report: model vs. actual NWS alerts on 5 major TX flood events
- Dallas County demo: live data, station map, alert simulation
- One-pager for Dallas County Emergency Management

---

## 10. How to Work With Aadi

- **Be patient.** Aadi is doing SAT prep simultaneously. Long waits between messages are normal.
- **Do one thing at a time.** Never run multiple heavy processes simultaneously — the MacBook Air only has 16GB RAM and it will run out of memory.
- **Backend before frontend.** Do not improve the dashboard until the model is solid.
- **Always run scripts with NONAME plugged in.** The data symlinks break without it.
- **Never use random train/test splits.** Temporal leakage is the cardinal sin of this project.
- **Communicate clearly about what will take a long time** before starting it.
- **Prefer running scripts directly** (`python3 scripts/13_train_forecast_model.py`) over .command files when in Claude Code — .command files were for the Cowork GUI workflow.
- **Check memory before running training.** Close Chrome, VS Code if possible. Training needs ~4–6GB RAM.

---

*Last updated: June 30, 2026. Data architecture expanded by Claude Code.*
