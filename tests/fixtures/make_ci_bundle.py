#!/usr/bin/env python3
"""
A complete-but-tiny runtime bundle from the test fixtures, for building and
booting the real container image in CI.

The Dockerfile copies runtime_bundle/ (the ~170 MB model and data the API
serves from — never in git, and it needs the external drive to export).
CI has neither, so the image had never been built anywhere: the one
untested step between this repo and a host. This assembles a bundle that
passes scripts/27's completeness check from the synthetic fixture model and
stages, plus header-only versions of the per-station tables, so CI can build
the image, start it, and check it serves.

Usage (from the repo root):
  python3 tests/fixtures/make_ci_bundle.py runtime_bundle
"""

import shutil
import sys
from pathlib import Path

FIX = Path(__file__).parent

STUB_CSVS = {
    "data/raw/station_static_features.csv":
        "station_id,hist_p10,hist_p25,hist_p50,hist_p75,hist_p90,hist_mean,hist_std,"
        "drainage_area_sq_mi,log_drain_area,elevation_ft\n",
    "data/raw/upstream_training_layout.csv":
        "station_id,slot,upstream_id,travel_h,frac_fallback,layout_check\n",
    "data/raw/datum_offsets.csv":
        "station_id,offset_ft,status,serve_shifted\n",
    "data/raw/usgs_series_map.csv":
        "station_id,time_series_id,status,n_common,match_frac,flagged_primary,n_series,latitude,longitude\n",
}


def main(dest: str) -> int:
    out = Path(dest)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(FIX / "fixture_models", out / "models")
    shutil.copytree(FIX / "fixture_data", out / "data")
    for rel, header in STUB_CSVS.items():
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.write_text(header)
    print(f"✓ CI bundle at {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "runtime_bundle"))
