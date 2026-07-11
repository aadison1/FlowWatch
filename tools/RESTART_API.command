#!/usr/bin/env bash
# Kills any API on port 8001 and restarts it fresh with the trained model
# Run this after BUILD_AND_TRAIN.command completes
exec 2>&1
set +e

PROJECT="$HOME/Downloads/Flashflood Spread (CNN)"
cd "$PROJECT" || { echo "ERROR: Could not cd"; read -rp "Press Enter to close..."; exit 1; }

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   RESTART FORECAST API — Load Trained Model                  ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# Check model exists
if [ ! -f "models/forecast_model_xgb.pkl" ]; then
    echo "✗ Model not found at models/forecast_model_xgb.pkl"
    echo "  Run BUILD_AND_TRAIN.command first."
    read -rp "Press Enter to close..."
    exit 1
fi

MODEL_SIZE=$(python3 -c "import os; print(f'{os.path.getsize(\"models/forecast_model_xgb.pkl\")/1e6:.1f} MB')" 2>/dev/null)
echo "✓ Model found: $MODEL_SIZE"

# Kill existing API on port 8001
echo ""
echo "Stopping existing API on port 8001..."
OLD_PID=$(lsof -ti:8001 2>/dev/null)
if [ -n "$OLD_PID" ]; then
    kill -TERM $OLD_PID 2>/dev/null
    sleep 2
    echo "  Stopped PID $OLD_PID"
else
    echo "  (No existing API running on 8001)"
fi

echo ""
echo "Starting Texas Flood Forecast API v2..."
echo "  Docs:    http://localhost:8001/docs"
echo "  Health:  http://localhost:8001/health"
echo "  Live:    http://localhost:8001/live/08158000"
echo "  Alerts:  http://localhost:8001/alerts/dallas"
echo ""

python3 scripts/14_forecast_api.py

read -rp "Press Enter to close..."
