"""
The runtime bundle (scripts/27) — the set of files the API needs to serve
forecasts without the external drive.

Verified end-to-end on 2026-09-20 by unmounting NO NAME entirely: the API,
pointed at a bundle, still served a full 6-hour live forecast for all 800
stations. What these tests protect is the bundle's *completeness check*, so
a bundle that silently lacks the model or has a corrupt backtest file is
caught here rather than at a demo.
"""

import json
from importlib import import_module

import pytest

bundle_mod = import_module("27_export_runtime_bundle")

REQUIRED = [rel for _, rel, required in bundle_mod.FILES if required]


def make_bundle(root, omit=(), backtest_text=None):
    for _, rel, _ in bundle_mod.FILES:
        if rel in omit:
            continue
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith("flood_stages.csv"):
            p.write_text("station_id,source\n08057000,nws\n08158030,calibrated\n")
        elif rel.endswith("backtest_results.json"):
            p.write_text(backtest_text if backtest_text is not None else json.dumps(
                {"by_threshold_source": {"nws": {"1": {"HIGH": {"f1": 0.87}}}}}))
        elif rel.endswith(".json"):
            p.write_text("{}")
        else:
            p.write_bytes(b"stub")
    return root


def test_complete_bundle_passes(tmp_path, capsys):
    assert bundle_mod.check(make_bundle(tmp_path)) == 0
    assert "complete" in capsys.readouterr().out


@pytest.mark.parametrize("missing", REQUIRED)
def test_missing_required_file_fails(tmp_path, missing, capsys):
    # The model bundle and the flood stages are the two things without which
    # the API loads but serves nothing useful — it prints a warning and
    # reports model_loaded: false rather than refusing to start, so a bundle
    # missing one is easy to deploy without noticing.
    assert bundle_mod.check(make_bundle(tmp_path, omit=[missing])) == 1
    out = capsys.readouterr().out
    assert missing in out and "MISSING" in out


def test_optional_files_are_reported_but_not_fatal(tmp_path, capsys):
    optional = [rel for _, rel, required in bundle_mod.FILES if not required]
    assert bundle_mod.check(make_bundle(tmp_path, omit=optional)) == 0
    out = capsys.readouterr().out
    for rel in optional:
        assert rel in out
    # each optional file states what degrades without it
    assert "fall back to null" in out or "renders nothing" in out


def test_corrupt_backtest_is_caught(tmp_path, capsys):
    assert bundle_mod.check(make_bundle(tmp_path, backtest_text="{ truncated")) == 1
    assert "not valid JSON" in capsys.readouterr().out


def test_bundle_file_list_covers_every_api_runtime_path():
    """
    scripts/14 resolves every runtime path through DATA_DIR / MODELS_DIR. If
    it learns to read a new one, the bundle has to carry it too — otherwise
    the export is quietly incomplete and only fails once the drive is gone.
    """
    api = import_module("14_forecast_api")
    bundled = {rel for _, rel, _ in bundle_mod.FILES}
    for attr in ("STAGES_FILE", "ASOS_MAP_FILE", "UPSTREAM_FILE"):
        path = getattr(api, attr)
        rel = "data/" + str(path).split("data/", 1)[-1] if "data/" in str(path) else str(path)
        assert rel in bundled, f"{attr} ({path}) is read at runtime but not exported by scripts/27"
