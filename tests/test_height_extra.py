"""
Upstream-relative height inputs (scripts/61): a bundle that needs them must
get them everywhere it is read, and bundles without them must not change.
"""
import ast
import sys
from importlib import import_module
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
tm = import_module("13_train_forecast_model")


class Echo:
    """A stand-in height model that returns its input's last column."""
    def predict(self, X):
        return np.asarray(X)[:, -1]


def test_relative_inputs_read_upstream_against_its_own_stages():
    frame = pd.DataFrame({"up1_height": [20.0, 35.0], "up1_rate_3h": [0.0, 15.0],
                          "up1_has_data": [1.0, 1.0],
                          "up2_height": [5.0, 5.0], "up2_rate_3h": [1.0, 1.0],
                          "up2_has_data": [0.0, 0.0]})
    # slot 1: action 20, moderate 30 (10 ft band); slot 2 no data; slot 3 unstaged
    out = tm.upstream_relative_inputs(frame, [[20.0, 30.0], [1.0, 2.0], None])
    assert out.shape == (2, 6)
    np.testing.assert_allclose(out[:, 0], [-1.0, 0.5])      # (h - moderate) / band
    np.testing.assert_allclose(out[:, 1], [0.0, 1.5])       # rise / band
    assert not out[:, 2:].any()                             # no data / no stages -> 0


def test_a_bundle_without_extras_is_unchanged():
    b = {"horizon_models_reg": {1: Echo()}, "height_target": "delta"}
    assert tm.height_extra(b, pd.DataFrame({"x": [1]}), "08057000") is None
    got = tm.predict_height(b, "reg", 1, np.array([[0.5]]), [10.0])
    assert got.tolist() == [10.5]


def test_a_bundle_with_extras_refuses_to_forecast_without_them():
    b = {"horizon_models_reg": {1: Echo()}, "height_target": "delta",
         "height_extra_inputs": tm.UPSTREAM_REL_INPUTS,
         "upstream_rel_stages": {"8057000": [[20.0, 30.0], None, None]}}
    with pytest.raises(ValueError):
        tm.predict_height(b, "reg", 1, np.array([[0.5]]), [10.0])
    frame = {"up1_height": 35.0, "up1_rate_3h": 15.0, "up1_has_data": 1.0}
    xe = tm.height_extra(b, frame, "08057000")              # padded id still found
    got = tm.predict_height(b, "reg", 1, np.array([[0.5]]), [10.0], extra=xe)
    assert got.tolist() == [10.0]                           # last input col (slot 3 rise = 0) + current


def test_every_offline_height_read_passes_the_extras():
    """A missed call site would raise on a v9 bundle mid-run (or worse, if
    someone 'fixed' the raise). Every call outside scripts/13 must pass extra=."""
    missing = []
    for f in sorted(SCRIPTS.glob("*.py")):
        if f.name.startswith(("13_", "14_")):
            continue
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "predict_height":
                if not any(k.arg == "extra" for k in node.keywords):
                    missing.append(f"{f.name}:{node.lineno}")
    assert not missing, missing
