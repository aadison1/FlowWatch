"""
What the model forecast at Kerrville and Comfort while the 4 July 2025 flood
came down the Guadalupe, next to the upstream readings it could see.

The source for the Kerr County diagnosis in docs/historical_event_validation.md
and the pitch ("Hunt at 25.9 ft, rising 17.9 ft in 3 h; the model forecast
Kerrville at 5.4 ft three hours out"). Uses exactly scripts/34's pipeline:
the same dataset build, scaler and predict_height. Needs the drive.

    python3 scripts/62_kerr_forecast_trace.py > logs/62_kerr_forecast_trace.log
"""
import sys
from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
r34 = import_module("34_replay_alerts")


def main():
    bundle = joblib.load(r34.MODELS_DIR / "forecast_model_xgb.pkl")
    stages_lookup, meta_lookup, precip_map_df, upstream_pairs = r34.backtest.load_context()
    train = r34.backtest.train_mod
    for ev in r34.UNSEEN_EVENTS:
        if "Hunt" in ev["name"]:
            continue                  # the top gauge: nothing upstream to read
        sid = ev["station_id"]
        lid = sid.lstrip("0")
        meta = dict(meta_lookup.get(lid, {}))
        meta["station_id"] = sid
        df = r34.build_mod.process_station(
            sid, meta, stages_lookup.get(lid, {}), sample_fraction=1.0,
            precip_map_df=precip_map_df, upstream_pairs=upstream_pairs,
            stages_lookup=stages_lookup)
        df["datetime"] = pd.to_datetime(df["datetime"])
        if df["datetime"].dt.tz is not None:
            df["datetime"] = df["datetime"].dt.tz_convert("UTC").dt.tz_localize(None)
        w = df[(df.datetime >= "2025-07-04 07:00")
               & (df.datetime <= "2025-07-04 15:00")].reset_index(drop=True)
        X = bundle["scaler"].transform(w[bundle["feature_cols"]].fillna(0).to_numpy(np.float32))
        now_h = w["current_height"].to_numpy()
        extra = train.height_extra(bundle, w, sid)
        f = {h: train.predict_height(bundle, "reg", h, X, now_h, extra=extra)
             for h in range(1, 7)}
        print(f"\n{ev['name']} — UTC; upstream slots as training laid them out "
              f"(scripts/51; a slot equal to 'now' is the own-height fallback)")
        print(" time    now | up1 ft/rise3h | up2 ft/rise3h | up3 ft/rise3h |"
              "   +1h   +2h   +3h   +4h   +5h   +6h")
        for i, row in w.iterrows():
            ups = "  ".join(f"{row[f'up{k}_height']:5.1f}/{row[f'up{k}_rate_3h']:5.1f}"
                            for k in (1, 2, 3))
            print(f" {row.datetime:%H:%M}  {now_h[i]:5.1f} | {ups} | "
                  + " ".join(f"{f[h][i]:5.1f}" for h in range(1, 7)))


if __name__ == "__main__":
    main()
