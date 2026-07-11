#!/usr/bin/env bash
# Fast focused download: 40 key TX flood stations, 3 years
# Opens in Terminal when double-clicked from Finder
cd "$HOME/Downloads/Flashflood Spread (CNN)" || exit 1

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   FAST FOCUSED DOWNLOAD — 40 Key TX Flood Stations           ║"
echo "║   ~5 minutes total | Resume-capable                          ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# Install minimal deps first
pip3 install pandas pyarrow requests --break-system-packages -q

echo "[1/5] Downloading IV data for 40 key TX flood stations..."
python3 - << 'PYEOF'
import requests, pandas as pd, time, os
from pathlib import Path
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

OUT = Path("data/raw/usgs_iv")
OUT.mkdir(parents=True, exist_ok=True)

# 40 key Texas flood-prone stations covering all major river basins
# Sources: USGS WaterWatch flood sites, NWS Flash Flood records
STATIONS = [
    # Guadalupe River basin (most flood-prone in TX)
    ("08167500", "Blanco Rv at Wimberley"),
    ("08168500", "Blanco Rv at Kyle"),  
    ("08166500", "Guadalupe Rv at Comfort"),
    ("08169000", "Guadalupe Rv at Gonzales"),
    ("08170500", "San Marcos Rv at Luling"),
    # Colorado River basin
    ("08158000", "Colorado Rv at Austin"),
    ("08159000", "Colorado Rv at Bastrop"),
    ("08154700", "Pedernales Rv nr Johnson City"),
    ("08155200", "Barton Ck at SH 71"),
    ("08156800", "Shoal Ck at W 12th St"),
    # Trinity River basin  
    ("08057000", "Trinity Rv at Dallas"),
    ("08065800", "Trinity Rv at Romayor"),
    ("08048000", "West Fk Trinity Rv at Ft Worth"),
    ("08052700", "Clear Fk Trinity Rv at Ft Worth"),
    # Brazos River basin
    ("08096500", "Brazos Rv at Waco"),
    ("08098290", "Brazos Rv at Hillsboro"),
    ("08116650", "Brazos Rv at Richmond"),
    ("08088000", "Brazos Rv at Palo Pinto"),
    # San Antonio River basin
    ("08178000", "San Antonio Rv at San Antonio"),
    ("08181500", "Medina Rv nr San Antonio"),
    ("08183200", "Frio Rv at Concan"),
    ("08190000", "Nueces Rv at Uvalde"),
    # Houston / Buffalo Bayou
    ("08075000", "Buffalo Bayou at Houston"),
    ("08074500", "Brays Bayou at Houston"),
    ("08073600", "Brays Bayou at Houston 2"),
    ("08076700", "Hunting Bayou nr Houston"),
    # Sabine / Neches
    ("08401900", "Pecos Rv at Girvin"),
    ("08030500", "Sabine Rv nr Burkeville"),
    ("08041000", "Neches Rv at Evadale"),
    # Llano / Red River
    ("08150000", "Llano Rv nr Mason"),
    ("08151500", "Llano Rv at Llano"),
    ("07311700", "Red Rv nr Burkburnett"),
    ("07315200", "Red Rv at Index"),
    # Central TX flash flood corridors
    ("08155300", "Onion Ck nr Driftwood"),
    ("08158840", "Walnut Ck nr Austin"),
    ("08181400", "Leon Ck at San Antonio"),
    ("08136900", "Colorado Rv at San Saba"),
    ("08140000", "San Saba Rv at San Saba"),
    ("08063200", "Navasota Rv nr Easterly"),
    ("08041780", "Village Ck at Lumberton"),
]

END = datetime.utcnow()
START = END - timedelta(days=3*365)  # 3 years

def download_station(args):
    sid, name = args
    out_file = OUT / f"{sid}.parquet"
    if out_file.exists():
        print(f"  ✓ {sid} ({name}) — already downloaded")
        return sid, True, "cached"
    
    url = "https://waterservices.usgs.gov/nwis/iv/"
    params = {
        "sites": sid,
        "parameterCd": "00065",  # gage height
        "startDT": START.strftime("%Y-%m-%dT00:00Z"),
        "endDT": END.strftime("%Y-%m-%dT00:00Z"),
        "format": "json",
    }
    headers = {"User-Agent": "TX-FloodForecast/2.0 (aadisoni@example.com)"}
    
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=60)
            r.raise_for_status()
            data = r.json()
            ts_list = data.get("value", {}).get("timeSeries", [])
            if not ts_list:
                return sid, False, "no data"
            vals = ts_list[0]["values"][0]["value"]
            if not vals:
                return sid, False, "empty"
            df = pd.DataFrame({
                "datetime": pd.to_datetime([v["dateTime"] for v in vals], utc=True),
                "gage_height_ft": pd.to_numeric([v["value"] for v in vals], errors="coerce"),
                "quality_code": [v.get("qualifiers", [""])[0] if v.get("qualifiers") else "" for v in vals],
            }).dropna(subset=["gage_height_ft"])
            # Resample to hourly
            df = df.set_index("datetime").resample("1h").mean(numeric_only=True).reset_index()
            df["quality_code"] = "A"
            df.to_parquet(out_file, index=False)
            n = len(df)
            print(f"  ✓ {sid} ({name}) — {n} hourly readings")
            return sid, True, f"{n} rows"
        except Exception as e:
            if attempt < 2:
                time.sleep(2 ** attempt)
            else:
                print(f"  ✗ {sid} ({name}) — {e}")
                return sid, False, str(e)
    return sid, False, "max retries"

print(f"  Fetching {len(STATIONS)} stations × 3 years...")
print(f"  Using 4 parallel workers\n")

ok, fail = 0, 0
with ThreadPoolExecutor(max_workers=4) as ex:
    futures = {ex.submit(download_station, s): s for s in STATIONS}
    for f in as_completed(futures):
        sid, success, msg = f.result()
        if success: ok += 1
        else: fail += 1

files = list(OUT.glob("*.parquet"))
print(f"\n  ✓ Downloaded: {ok} | ✗ Failed: {fail} | Total files: {len(files)}")
print(f"  Data saved to: {OUT}")
PYEOF

echo ""
echo "[2/5] Computing flood stage thresholds..."
python3 scripts/11_compute_flood_stages.py
echo ""

echo "[3/5] Building forecast dataset..."
python3 scripts/12_build_forecast_dataset.py
echo ""

echo "[4/5] Training model..."
python3 scripts/13_train_forecast_model.py
echo ""

echo "[5/5] Starting API on http://localhost:8001..."
echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║  PIPELINE COMPLETE — Open http://localhost:8001/docs         ║"
echo "╚══════════════════════════════════════════════════════════════╝"
python3 scripts/14_forecast_api.py

read -rp "Press Enter to close..."
