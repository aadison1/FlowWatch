#!/usr/bin/env bash
# Build dataset + train model (API already running separately)
# Opens in Terminal when double-clicked from Finder
exec 2>&1
set +e

PROJECT="$HOME/Downloads/Flashflood Spread (CNN)"
cd "$PROJECT" || { echo "ERROR: Could not cd to $PROJECT"; read -rp "Press Enter to close..."; exit 1; }

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   BUILD DATASET + TRAIN MODEL — Texas Flood Forecast v2      ║"
echo "║   Timezone bug fixed — should complete in ~30 min            ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
echo "Started: $(date)"
echo ""

echo "[1/2] Building sliding-window forecast dataset..."
echo "      45+ stations × 3 years × 6 horizons = ~1.3M samples"
echo "      This takes ~15-20 minutes on first run."
echo ""
python3 scripts/12_build_forecast_dataset.py
DS_EXIT=$?

echo ""
if [ $DS_EXIT -ne 0 ]; then
    echo "✗ Script 12 failed (exit $DS_EXIT). Check output above."
    read -rp "Press Enter to close..."
    exit 1
fi

# Quick sanity check
python3 -c "
import pandas as pd
from pathlib import Path
f = Path('data/processed/forecast_dataset.parquet')
if f.exists():
    df = pd.read_parquet(f)
    print(f'  ✓ Dataset: {len(df):,} rows, {df[\"station_id\"].nunique()} stations')
    print(f'  ✓ Features: {len([c for c in df.columns if not c.startswith(\"target_\") and c not in [\"station_id\",\"datetime\"]])} columns')
    print(f'  ✓ Targets: {len([c for c in df.columns if c.startswith(\"target_\")])} columns')
    sev = df['target_severity_1h'].value_counts().sort_index()
    names = {0:'NONE',1:'LOW',2:'MODERATE',3:'HIGH',4:'CRITICAL'}
    for k,v in sev.items():
        if not (k!=k):  # skip nan
            print(f'    {names.get(int(k),str(k)):10s}: {v:>8,}')
else:
    print('  ✗ Dataset file missing!')
    exit(1)
" 2>/dev/null

echo ""
echo "[2/2] Training XGBoost + LSTM multi-output model..."
echo "      Walk-forward CV, 6 horizons, 5 severity classes"
echo "      MPS (Apple Silicon GPU) auto-enabled for LSTM"
echo ""
python3 scripts/13_train_forecast_model.py
MODEL_EXIT=$?

echo ""
if [ $MODEL_EXIT -ne 0 ]; then
    echo "✗ Script 13 failed (exit $MODEL_EXIT). Check output above."
    read -rp "Press Enter to close..."
    exit 1
fi

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   ✓ TRAINING COMPLETE                                        ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
echo "Model saved to: models/forecast_model_xgb.pkl"
echo "API is already running at: http://localhost:8001"
echo ""
echo "NOTE: The API loaded at startup without a model."
echo "      Restart it to pick up the new model:"
echo "      → Kill the FAST_DOWNLOAD.command terminal"
echo "      → Re-open FAST_DOWNLOAD.command and run:"
echo "        python3 scripts/14_forecast_api.py"
echo ""
echo "Finished: $(date)"
echo ""

# Quick model check
python3 -c "
from pathlib import Path
import json
m = Path('models/forecast_model_xgb.pkl')
s = Path('models/forecast_training_summary.json')
if m.exists():
    print(f'  ✓ Model: {m.stat().st_size/1e6:.1f} MB')
if s.exists():
    d = json.loads(s.read_text())
    print(f'  ✓ Summary: {s}')
    for k,v in d.items():
        if isinstance(v, (int,float,str)):
            print(f'    {k}: {v}')
" 2>/dev/null

echo ""
read -rp "Press Enter to close..."
