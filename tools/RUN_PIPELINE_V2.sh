#!/usr/bin/env bash
# ============================================================
# TEXAS FLOOD FORECAST PIPELINE v2
# 6-hour multi-class severity forecast from USGS IV gauge data
#
# Architecture:
#   - USGS IV continuous time-series (not just annual peaks)
#   - NWS AHPS flood stages → 5-class severity labels
#   - XGBoost multi-output regression + classification
#   - LSTM (auto-enabled on MPS/CUDA)
#   - FastAPI + React web dashboard
#
# Run from the project root:
#   cd ~/Downloads/"Flashflood Spread (CNN)"
#   bash RUN_PIPELINE_V2.sh
#
# First run: 30-60 min (USGS IV download for 300+ stations)
# Subsequent runs: ~5 min (resumes from existing data)
# ============================================================

set -e
cd "$HOME/Downloads/Flashflood Spread (CNN)"
trap 'echo ""; echo "✗ Step failed. See output above."; exit 1' ERR

echo ""
echo "============================================================"
echo " TEXAS FLOOD FORECAST PIPELINE  v2"
echo " 6-Hour Forecast | 5-Class Severity | XGBoost + LSTM"
echo " Confidence Intervals | NWS Stage Thresholds | React Dashboard"
echo "============================================================"
echo ""

# ── Step 0: Dependencies ──────────────────────────────────────
echo "[0/6] Installing dependencies..."

pip3 install pandas numpy pyarrow requests scikit-learn scipy \
             matplotlib seaborn fastapi "uvicorn[standard]" \
             joblib shap --break-system-packages -q

if ! brew list libomp &>/dev/null 2>&1; then
    brew install libomp --quiet 2>/dev/null || true
fi
pip3 install xgboost --break-system-packages -q || true

python3 -c "import torch" 2>/dev/null || {
    pip3 install torch --break-system-packages -q || true
}

echo "  ✓ Dependencies ready"
echo ""

# ── Step 1: Download USGS IV time-series data ─────────────────
echo "[1/6] Downloading USGS IV gauge data (resumes if partially done)..."
echo "      This fetches 5 years of hourly gage height for all active TX gauges."
echo "      First run: 30-60 min | Subsequent: seconds (uses cached files)"
echo ""

# Check if we have at least some stations already
IV_COUNT=$(ls data/raw/usgs_iv/*.parquet 2>/dev/null | wc -l | tr -d ' ')
if [ "$IV_COUNT" -gt "50" ]; then
    echo "  ✓ Found $IV_COUNT station files already downloaded (skipping full download)"
    echo "    To re-download: rm -rf data/raw/usgs_iv/ && bash RUN_PIPELINE_V2.sh"
else
    python3 scripts/10_download_iv_data.py
fi
echo ""

# ── Step 2: Compute flood stage thresholds ────────────────────
echo "[2/6] Computing flood severity thresholds (NWS AHPS + quantile fallback)..."
if [ ! -f "data/raw/flood_stages.csv" ]; then
    python3 scripts/11_compute_flood_stages.py
else
    echo "  ✓ Flood stages already computed (skip)"
fi
echo ""

# ── Step 3: Build forecast training dataset ───────────────────
echo "[3/6] Building sliding-window forecast dataset (48h lookback → 6h forecast)..."
if [ ! -f "data/processed/forecast_dataset.parquet" ]; then
    python3 scripts/12_build_forecast_dataset.py
else
    echo "  ✓ Forecast dataset already built (skip)"
    python3 -c "
import pandas as pd
df = pd.read_parquet('data/processed/forecast_dataset.parquet')
print(f'  Dataset: {len(df):,} samples | {df[\"station_id\"].nunique()} stations')
print(f'  Date range: {df[\"datetime\"].min().date()} → {df[\"datetime\"].max().date()}')
" 2>/dev/null || true
fi
echo ""

# ── Step 4: Train forecast model ──────────────────────────────
echo "[4/6] Training 6-hour forecast model (XGBoost + LSTM)..."
if [ ! -f "models/forecast_model_xgb.pkl" ]; then
    python3 scripts/13_train_forecast_model.py
else
    echo "  ✓ Forecast model already trained (skip)"
    python3 -c "
import json
s = json.load(open('models/forecast_training_summary.json'))
print(f'  Model:    {s[\"best_model\"]}')
print(f'  MAE:      {s[\"mean_height_mae_ft\"]:.3f}ft (avg across horizons)')
print(f'  F1:       {s[\"mean_severity_f1\"]:.3f} (severity classification)')
print(f'  LSTM:     {\"Yes\" if s[\"lstm_trained\"] else \"No (GPU required)\"}')
" 2>/dev/null || true
fi
echo ""

# ── Step 5: Start forecast API ────────────────────────────────
echo "[5/6] Starting forecast API on http://localhost:8001 ..."
echo "      Press Ctrl+C to stop the API and continue to web setup."
echo ""

# Run API in background so we can continue
python3 scripts/14_forecast_api.py &
API_PID=$!
sleep 2

# Quick health check
if curl -sf http://localhost:8001/health > /dev/null 2>&1; then
    echo "  ✓ API running (PID $API_PID)"
else
    echo "  ⚠  API may still be starting up — check http://localhost:8001/health"
fi
echo ""

# ── Step 6: Setup web dashboard ───────────────────────────────
echo "[6/6] Setting up React dashboard..."

if [ ! -d "web/node_modules" ]; then
    echo "  Installing npm packages (first time: 2-3 min)..."
    cd web
    npm install --legacy-peer-deps --silent
    cd ..
    echo "  ✓ npm packages installed"
else
    echo "  ✓ node_modules already present (skip)"
fi

echo ""
echo "============================================================"
echo " PIPELINE COMPLETE"
echo "============================================================"
echo ""
echo "  Forecast API:   http://localhost:8001"
echo "  API Docs:       http://localhost:8001/docs"
echo "  Live example:   http://localhost:8001/live/08158000"
echo ""
echo "  To start the web dashboard:"
echo "    cd web && npm start"
echo "    Then open: http://localhost:3000"
echo ""
echo "  To stop the background API:  kill $API_PID"
echo ""

if [ -f "models/forecast_training_summary.json" ]; then
    python3 -c "
import json
s = json.load(open('models/forecast_training_summary.json'))
print(f'  Model performance:')
print(f'    Height prediction MAE:  {s[\"mean_height_mae_ft\"]:.3f}ft')
print(f'    Severity F1-macro:      {s[\"mean_severity_f1\"]:.3f}')
print(f'    LSTM trained:           {\"Yes\" if s[\"lstm_trained\"] else \"No — run on Mac with MPS\"}')
print()
print(f'  Per-horizon MAE:')
for k, v in s.get(\"per_horizon\", {}).items():
    bar = '█' * int(v[\"mae\"] * 4)
    print(f'    {k}: {v[\"mae\"]:.3f}ft {bar}')
" 2>/dev/null || true
fi

echo ""
