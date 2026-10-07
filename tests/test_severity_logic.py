"""
Pure-function tests for the severity/threshold logic in
scripts/14_forecast_api.py. These are the functions a subtle bug in would
be worst — they decide what color a station shows on the map and what
alert level fires — and they were never covered by any automated test
before this suite (this whole session found several real bugs by hand
that a test like this would have caught immediately: the leakage-fraction
mismatch, the checkpoint drive-dependency crash, etc.).
"""


def test_height_to_severity_code_boundaries(api_module):
    stages = {"action_stage": 5.0, "minor_stage": 10.0, "moderate_stage": 15.0, "major_stage": 20.0}
    f = api_module.height_to_severity_code

    assert f(0.0, stages) == 0     # NONE — below action
    assert f(4.99, stages) == 0    # just below action
    assert f(5.0, stages) == 1     # exactly at action -> LOW
    assert f(9.99, stages) == 1
    assert f(10.0, stages) == 2    # exactly at minor -> MODERATE
    assert f(14.99, stages) == 2
    assert f(15.0, stages) == 3    # exactly at moderate -> HIGH
    assert f(19.99, stages) == 3
    assert f(20.0, stages) == 4    # exactly at major -> CRITICAL
    assert f(100.0, stages) == 4   # far above major -> still CRITICAL, not an error


def test_height_to_severity_code_missing_thresholds_defaults_to_none(api_module):
    # A station with no thresholds at all (all None/missing) must never
    # crash and must never silently read as anything but NONE — the
    # alternative (e.g. raising, or defaulting to CRITICAL) would be far
    # worse for a tool people make safety decisions from.
    f = api_module.height_to_severity_code
    assert f(9999.0, {}) == 0
    assert f(9999.0, {"action_stage": None, "minor_stage": None,
                       "moderate_stage": None, "major_stage": None}) == 0


def test_height_to_severity_code_partial_thresholds(api_module):
    # A station missing its major_stage (e.g. NWS never published one)
    # should still correctly classify against whichever thresholds it DOES
    # have, rather than crashing or silently capping at a lower class.
    f = api_module.height_to_severity_code
    stages = {"action_stage": 5.0, "minor_stage": 10.0, "moderate_stage": 15.0, "major_stage": None}
    assert f(3.0, stages) == 0
    assert f(6.0, stages) == 1
    assert f(11.0, stages) == 2
    assert f(16.0, stages) == 3   # above moderate, no major to compare against -> HIGH, not CRITICAL


def test_alert_level_mapping(api_module):
    f = api_module.alert_level
    assert f("NONE") == "NORMAL"
    assert f("LOW") == "WATCH"
    assert f("MODERATE") == "WARNING"
    assert f("HIGH") == "WARNING"
    assert f("CRITICAL") == "EMERGENCY"


def test_region_flags_coastal(api_module):
    flags = api_module._assign_region_flags(28.0, -97.0)
    assert flags["coastal_flag"] == 1
    assert flags["hill_country_flag"] == 0


def test_region_flags_hill_country(api_module):
    flags = api_module._assign_region_flags(30.5, -99.0)
    assert flags["coastal_flag"] == 0
    assert flags["hill_country_flag"] == 1


def test_region_flags_neither(api_module):
    # Dallas — not coastal (lat > 29.5), not Hill Country (lon outside range)
    flags = api_module._assign_region_flags(32.78, -96.80)
    assert flags["coastal_flag"] == 0
    assert flags["hill_country_flag"] == 0


def test_region_flags_match_training_pipeline_exactly(api_module):
    # scripts/14's CLAUDE.md-documented invariant: these flags MUST match
    # scripts/12's dataset-building logic bit-for-bit, or the live API
    # would be feeding the model features it was never trained to expect.
    # Encodes the exact boundary values from CLAUDE.md section 6.
    f = api_module._assign_region_flags
    assert f(29.49, -99.0)["coastal_flag"] == 1     # just under 29.5
    assert f(29.5, -99.0)["coastal_flag"] == 0       # boundary itself is NOT coastal
    assert f(29.5, -99.0)["hill_country_flag"] == 1  # boundary itself IS hill country
    assert f(31.5, -99.0)["hill_country_flag"] == 1  # upper boundary inclusive
    assert f(31.51, -99.0)["hill_country_flag"] == 0
    assert f(30.0, -100.0)["hill_country_flag"] == 1  # lower lon boundary inclusive
    assert f(30.0, -98.0)["hill_country_flag"] == 1   # upper lon boundary inclusive
    assert f(30.0, -100.01)["hill_country_flag"] == 0
    assert f(30.0, -97.99)["hill_country_flag"] == 0


# ── class weighting (scripts/13) ──────────────────────────────────

def test_inverse_frequency_weights_equalise_class_mass():
    """
    CRITICAL is ~0.4% of rows. Unweighted, the fit optimises log-loss over
    the 99% of hours where nothing happens — measured on official gauges,
    that lands at CRITICAL precision 0.969 / recall 0.552 at T+6h, which is
    the wrong side of "over-warning is recoverable, under-warning is not".
    """
    import numpy as np
    from importlib import import_module
    train = import_module("13_train_forecast_model")

    y = np.array([0] * 9960 + [1] * 20 + [2] * 10 + [3] * 7 + [4] * 3)
    w = train.inverse_frequency_weights(y)
    mass = [float(w[y == c].sum()) for c in range(5)]
    assert all(abs(m - mass[0]) < 1e-3 for m in mass), mass
    # and the rare class is weighted far above the common one
    assert w[y == 4][0] > w[y == 0][0] * 100


def test_weights_handle_a_missing_class():
    """Not every horizon/station slice contains all five severities."""
    import numpy as np
    from importlib import import_module
    train = import_module("13_train_forecast_model")

    y = np.array([0] * 100 + [3] * 4)          # no 1, 2 or 4 at all
    w = train.inverse_frequency_weights(y)
    assert len(w) == len(y)
    assert abs(float(w[y == 0].sum()) - float(w[y == 3].sum())) < 1e-3


def test_both_classifier_fits_are_weighted():
    """
    The walk-forward CV fit and the final fit must use the same weighting, or
    CV reports numbers the shipped model will not reproduce.
    """
    from pathlib import Path
    src = Path("scripts/13_train_forecast_model.py").read_text()
    assert src.count("sample_weight=inverse_frequency_weights") == 2, (
        "both fold_cls.fit and cls.fit must pass class weights")


def test_storage_guard_fires_when_the_drive_is_gone(tmp_path, monkeypatch):
    """
    data/ and models/ are symlinks to an external disk that has disconnected
    mid-run twice. When it does, training does not crash — it blocks on dead
    I/O at 0% CPU and 200KB RSS, indistinguishable from a long training step.
    One such run held that state for five hours and lost everything.
    """
    from importlib import import_module
    import pytest as _pytest
    train = import_module("13_train_forecast_model")

    monkeypatch.setattr(train, "DATASET_FILE", tmp_path / "not-there")
    with _pytest.raises(RuntimeError) as exc:
        train.assert_storage_present("unit test")
    msg = str(exc.value)
    assert "disconnected" in msg
    assert "resume" in msg          # must point at the checkpoints


def test_storage_guard_passes_when_paths_exist(tmp_path, monkeypatch):
    from importlib import import_module
    train = import_module("13_train_forecast_model")
    monkeypatch.setattr(train, "DATASET_FILE", tmp_path)
    monkeypatch.setattr(train, "MODELS_DIR", tmp_path)
    train.assert_storage_present("unit test")      # must not raise


def test_cv_phase_is_checkpointed():
    """
    The per-horizon checkpoint only starts AFTER walk-forward CV, and CV is
    where every loss has actually happened — five SIGKILLs historically, plus
    a five-hour drive disconnection with .local_checkpoints/ still empty.
    """
    from pathlib import Path
    src = Path("scripts/13_train_forecast_model.py").read_text()
    assert "forecast_cv.checkpoint.pkl" in src
    assert "CV already checkpointed, skipping" in src
    assert src.count("atomic_dump(cv_metrics, cv_checkpoint_path)") == 1


# ─── Confidence under class weighting (scripts/46) ──────────────────────────

Q = [0.1, 0.1, 0.2, 0.4, 0.2]
M = [1.0, 0.01, 0.01, 0.001, 0.0005]


def test_unweighted_bundle_probabilities_pass_through(api_module, monkeypatch):
    import numpy as np
    monkeypatch.setattr(api_module, "BUNDLE", {"horizon_models_cls": {}})
    q = np.array(Q)
    for code in range(5):
        assert api_module.reported_probability(q, 1, code) == q[code]


def test_prior_correction_deflates_rare_class_confidence(api_module, monkeypatch):
    import numpy as np
    corr = {"multiplier": {1: M}, "alpha": {1: {"high": 0.5, "low": 0.5}}}
    monkeypatch.setattr(api_module, "BUNDLE", {"class_prior_correction": corr})
    q = np.array(Q)
    assert api_module.reported_probability(q, 1, 3) < q[3]
    assert api_module.reported_probability(q, 1, 4) < q[4]
    assert api_module.reported_probability(q, 1, 0) > q[0]
    # a horizon with no fitted correction is read raw rather than guessed at
    assert api_module.reported_probability(q, 6, 3) == q[3]


def test_the_exponent_follows_the_reported_class(api_module, monkeypatch):
    """HIGH+ and LOW/MODERATE calls are distorted differently, so each uses its own."""
    import numpy as np
    corr = {"multiplier": {1: M}, "alpha": {1: {"high": 0.0, "low": 1.0}}}
    monkeypatch.setattr(api_module, "BUNDLE", {"class_prior_correction": corr})
    q = np.array(Q)
    assert abs(api_module.reported_probability(q, 1, 3) - q[3]) < 1e-12   # alpha 0 = raw
    assert api_module.reported_probability(q, 1, 2) < q[2]                # alpha 1 = full shift


# ─── Height models trained on change-in-height (v8, scripts/56) ─────────────

def test_delta_bundle_adds_the_current_height_back(api_module, monkeypatch):
    import numpy as np

    class Fixed:
        def predict(self, X):
            return np.array([0.4])

    monkeypatch.setattr(api_module, "BUNDLE", {"height_target": "delta"})
    assert api_module._bundle_height(Fixed(), None, 12.0) == 12.4
    monkeypatch.setattr(api_module, "BUNDLE", {})          # v7 and earlier: absolute
    assert api_module._bundle_height(Fixed(), None, 12.0) == 0.4


def test_offline_scripts_and_api_agree_on_delta_bundles(api_module):
    import numpy as np
    from importlib import import_module
    train = import_module("13_train_forecast_model")

    class Fixed:
        def predict(self, X):
            return np.array([0.4, -0.2])

    b = {"height_target": "delta", "horizon_models_reg": {1: Fixed()}}
    assert np.allclose(train.predict_height(b, "reg", 1, None, [12.0, 5.0]), [12.4, 4.8])


def test_a_failed_checkpoint_write_leaves_the_previous_one_intact(tmp_path, monkeypatch):
    """ENOSPC mid-dump truncated v8's only checkpoint on 2026-10-07."""
    import joblib
    from importlib import import_module
    train = import_module("13_train_forecast_model")
    ckpt = tmp_path / "c.pkl"
    train.atomic_dump({"h": 1}, ckpt)

    def full_disk(obj, path, *a, **k):
        open(path, "wb").write(b"partial")
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(train.joblib, "dump", full_disk)
    try:
        train.atomic_dump({"h": 2}, ckpt)
    except OSError:
        pass
    monkeypatch.undo()
    assert joblib.load(ckpt) == {"h": 1}


def test_every_script_that_predicts_height_can_reach_the_helper():
    """
    scripts/18 called train_mod.predict_height() without importing train_mod;
    importing the module succeeded, so the gap only surfaced as a NameError
    halfway through the v8 post-retrain run. Resolve every reference here.
    """
    import re
    from importlib import import_module
    from pathlib import Path
    scripts = Path(__file__).parent.parent / "scripts"
    for f in sorted(scripts.glob("[0-9]*.py")):
        refs = set(re.findall(r"\b((?:\w+\.)?train_mod)\.predict_height", f.read_text()))
        if not refs:
            continue
        mod = import_module(f.stem)
        for ref in refs:
            obj = mod
            for part in ref.split("."):
                assert hasattr(obj, part), f"{f.name}: {ref} is not defined at module level"
                obj = getattr(obj, part)
            assert hasattr(obj, "predict_height"), f"{f.name}: {ref} has no predict_height"
