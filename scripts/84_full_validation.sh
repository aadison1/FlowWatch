#!/bin/sh
# Full re-validation of the shipped system on the current code: every
# published number regenerated from scratch, in order, one heavy step at a
# time (8 GB machine). Model-side steps read the drive; live-path steps run
# the live code from the runtime bundle against archived USGS readings.
# Each step logs to logs/84_<step>.log; a summary line per step goes to
# logs/84_full_validation.log. Snapshot the outputs first if you want to
# compare (data/validation_baseline_<date>/).
#
#   nohup caffeinate -i sh scripts/84_full_validation.sh > logs/84_driver.log 2>&1 &
cd "$(dirname "$0")/.." || exit 1
B="${FLOWWATCH_BUNDLE:-$HOME/flowwatch-runtime}"
SUM=logs/84_full_validation.log
: > "$SUM"
step() {        # step NAME bundle|drive CMD...
  name=$1; where=$2; shift 2
  t0=$(date +%s)
  if [ "$where" = bundle ]; then
    FLOODWATCH_DATA_DIR="$B/data" FLOODWATCH_MODELS_DIR="$B/models" "$@" > "logs/84_$name.log" 2>&1
  else
    "$@" > "logs/84_$name.log" 2>&1
  fi
  rc=$?
  echo "$(date '+%m-%d %H:%M') $name rc=$rc $(( $(date +%s) - t0 ))s" >> "$SUM"
}
step pytest   drive  python3 -m pytest tests/ -q
step holdout  drive  python3 scripts/45_holdout_compare.py models/forecast_model_xgb.pkl --labels live
step calib    drive  python3 scripts/58_height_confidence_calibration.py
step skill    drive  python3 scripts/54_gauge_skill.py
step stream   drive  python3 scripts/47_gated_alert_stream.py --bundle live=models/forecast_model_xgb.pkl \
                     --rules prob20rhupf6,prob30rhupf6,prob50rhupf6,prob20upf6,prob30upf6,prob50upf6,prob20,prob30,prob50,shipped \
                     --combined --floors 25 --persist 1 --stations-from data/nws_false_alarm_rate.json \
                     --out data/combined_stream_live.json
step dallas   drive  python3 scripts/70_reliable_horizon_gate.py --dallas
step events   drive  python3 scripts/78_live_path_flood_replay.py events
step floods   bundle python3 scripts/78_live_path_flood_replay.py replay
step kerr     bundle python3 scripts/76_live_path_kerr_replay.py
step fwin     drive  python3 scripts/79_live_path_false_alarms.py windows
step false    bundle python3 scripts/79_live_path_false_alarms.py replay
step hold     bundle python3 scripts/80_live_paging_hold.py --holds 15 --clear-polls 8 --taus 0.2,0.3,0.5
step hold_dal bundle python3 scripts/80_live_paging_hold.py --holds 15 --clear-polls 8 --dallas
step farwin   drive  python3 scripts/82_live_far_full.py windows
step far      bundle python3 scripts/82_live_far_full.py replay
step publish  drive  python3 scripts/78_live_path_flood_replay.py publish
echo "$(date '+%m-%d %H:%M') done" >> "$SUM"
