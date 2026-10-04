"""
scripts/46 — the confidence correction for the class-weighted classifier.

Pinned: the correction formula's endpoints, and that the ~40-minute scoring
pass survives the external drive dropping out mid-run (it did, twice, before
the pass learned to checkpoint to local disk).
"""

from importlib import import_module
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest

calib = import_module("46_confidence_calibration")

FIXTURE_BUNDLE = Path(__file__).parent / "fixtures/fixture_models/forecast_model_xgb.pkl"
CUTOFF = pd.Timestamp("2024-01-01")


def test_alpha_endpoints():
    q = np.array([[0.1, 0.1, 0.2, 0.4, 0.2]])
    m = np.array([1.0, 0.01, 0.01, 0.001, 0.0005])
    assert np.allclose(calib.partial(q, m, 0.0), q)                  # raw model
    full = calib.partial(q, m, 1.0)
    assert np.allclose(full, (q * m) / (q * m).sum())                # full prior shift
    assert full[0, 3] < q[0, 3]


def test_correction_multiplier_is_training_frequency():
    m = calib.correction_from_counts(np.array([900, 50, 30, 15, 5]))
    assert m[0] == 1.0 and np.all(np.diff(m) <= 0)
    assert np.isclose(m[4], 5 / 900)


def _write_dataset(dir_, bundle, n_stations=4, rows=60):
    rng = np.random.default_rng(0)
    for s in range(n_stations):
        t = pd.date_range(CUTOFF + pd.Timedelta(hours=1), periods=rows, freq="h")
        df = pd.DataFrame(rng.normal(size=(rows, len(bundle["feature_cols"]))),
                          columns=bundle["feature_cols"])
        df.insert(0, "datetime", t)
        for h in calib.HORIZONS:
            df[f"target_severity_{h}h"] = rng.integers(0, 5, rows).astype(float)
        df.to_parquet(dir_ / f"0800000{s}.parquet")


def test_scoring_pass_resumes_after_the_drive_drops(tmp_path, monkeypatch):
    bundle = joblib.load(FIXTURE_BUNDLE)
    data = tmp_path / "forecast_dataset"
    data.mkdir()
    _write_dataset(data, bundle)
    monkeypatch.setattr(calib, "DATASET_DIR", data)
    monkeypatch.setattr(calib, "LOCAL_CACHE", tmp_path / "cache_a")

    clean = calib.score_calls("fixture", FIXTURE_BUNDLE, bundle, CUTOFF, None)

    # Second run, fresh cache: the "drive" vanishes on the third station read.
    monkeypatch.setattr(calib, "LOCAL_CACHE", tmp_path / "cache_b")
    real_read, calls = pd.read_parquet, {"n": 0}
    away = tmp_path / "unplugged"

    def flaky(path, *a, **k):
        calls["n"] += 1
        if calls["n"] == 3:
            data.rename(away)
            raise FileNotFoundError(path)
        return real_read(path, *a, **k)

    monkeypatch.setattr(calib.pd, "read_parquet", flaky)
    with pytest.raises(SystemExit):
        calib.score_calls("fixture", FIXTURE_BUNDLE, bundle, CUTOFF, None)
    partials = list((tmp_path / "cache_b").glob("*.partial.npz"))
    assert len(partials) == 1, "progress must be saved locally before exiting"
    assert len(np.load(partials[0])["done"]) == 2

    # Replug and re-run: resumes, and lands on exactly the uninterrupted result.
    away.rename(data)
    monkeypatch.setattr(calib.pd, "read_parquet", real_read)
    resumed = calib.score_calls("fixture", FIXTURE_BUNDLE, bundle, CUTOFF, None)
    for h in calib.HORIZONS:
        for k in ("t", "y", "c", "q"):
            a, b = clean[h][k], resumed[h][k]
            assert len(a) == len(b)
            assert np.allclose(np.sort(a, axis=0), np.sort(b, axis=0))
    assert not partials[0].exists(), "a completed pass must clear its partial checkpoint"
