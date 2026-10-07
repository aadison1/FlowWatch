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
from pathlib import Path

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

    # Discovered rather than listed. The previous version named three
    # attributes by hand and so was subject to exactly the drift it exists to
    # catch: HORIZON_FILE was added to the API in 2026-09 and this test would
    # have stayed green with it missing from the bundle, which presents as
    # every gauge silently reporting horizon UNKNOWN in production.
    WRITE_ONLY = {
        # a cache the API writes and can rebuild; not a runtime input
        "STATEWIDE_CACHE_FILE",
    }
    checked = []
    for attr in dir(api):
        if not attr.endswith("_FILE") or attr in WRITE_ONLY:
            continue
        path = getattr(api, attr)
        if not isinstance(path, Path):
            continue
        s = str(path)
        if "data/" not in s and "models/" not in s:
            continue
        key = "data/" if "data/" in s else "models/"
        rel = key + s.split(key, 1)[-1]
        checked.append(attr)
        assert rel in bundled, (
            f"{attr} ({path}) is read at runtime but not exported by scripts/27 — "
            f"the bundle would be quietly incomplete and only fail once the "
            f"drive is gone")
    assert len(checked) >= 4, f"expected to discover several runtime paths, got {checked}"


# ── post-retrain sequence (scripts/43) ────────────────────────────

def test_post_retrain_covers_every_artefact_that_goes_stale():
    """
    A retrain invalidates the backtests, the episode metrics, the county
    numbers, the per-gauge horizon profile the API caps confidence from, and
    the runtime bundle. Missing one of those means the docs, or the served
    forecasts, silently describe the old model.
    """
    seq = import_module("43_post_retrain")
    ids = {s[0] for s in seq.STEPS}
    for needed in ("20", "18", "28", "29", "30", "32", "46", "50", "51", "27"):
        assert needed in ids, f"post-retrain sequence is missing scripts/{needed}"


def test_post_retrain_runs_the_bundle_export_last():
    """
    scripts/32 writes the horizon profile the bundle has to carry, so
    exporting before it runs ships a bundle without the new one.
    """
    seq = import_module("43_post_retrain")
    order = [s[0] for s in seq.STEPS]
    assert order.index("32") < order.index("27")
    assert order.index("50") < order.index("27") and order.index("51") < order.index("27")
    assert order.index("46") < order.index("27"), (
        "scripts/46 writes the confidence correction into the bundle; "
        "exporting first ships a bundle that overstates its confidence")
    assert order.index("46") in [order.index(s) for s in seq.BUNDLE_WRITERS]
    assert order.index("29") < order.index("30"), (
        "scripts/30 reads the interval cache scripts/29 writes")


def test_post_retrain_keys_its_checkpoint_to_the_model():
    """
    Resuming is only safe if a NEW model invalidates the whole sequence —
    otherwise a half-finished run from the previous bundle gets treated as
    done and the stale artefacts survive.
    """
    from pathlib import Path
    src = Path("scripts/43_post_retrain.py").read_text()
    assert "model_fingerprint" in src
    assert 'state.get("model") != fp' in src


def test_bundle_export_expands_home_when_run_without_a_shell(tmp_path, monkeypatch):
    """
    scripts/43 invokes the export as a subprocess argv, so no shell expands
    "~". The first v7 export wrote 169 MB into a directory literally named
    "~" inside the repo. The export has to expand it itself.
    """
    exp = import_module("27_export_runtime_bundle")
    seen = {}
    monkeypatch.setattr(exp, "export", lambda dest: seen.setdefault("dest", dest) and 0)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("sys.argv", ["27", "~/flowwatch-runtime"])
    exp.main()
    assert "~" not in str(seen["dest"])
    assert str(seen["dest"]).startswith(str(tmp_path))


def test_a_bundle_rewrite_reruns_every_later_step(tmp_path, monkeypatch):
    """
    2026-10-07: an export run by hand was carried over as done, step 46 then
    rewrote the bundle, and the runtime bundle shipped September's backtest.
    """
    import json
    seq = import_module("43_post_retrain")
    ran = []
    fingerprints = iter(["v8", "v8-rewritten", "v8-rewritten", "v8-rewritten"])
    monkeypatch.setattr(seq, "CHECKPOINT", tmp_path / "state.json")
    monkeypatch.setattr(seq, "STEPS", [("46", "calib", ["46.py"], 1), ("27", "export", ["27.py"], 1)])
    monkeypatch.setattr(seq, "BUNDLE_WRITERS", {"46"})
    monkeypatch.setattr(seq, "storage_ok", lambda: True)
    monkeypatch.setattr(seq, "model_fingerprint", lambda: next(fingerprints))

    class Done:
        returncode = 0
    monkeypatch.setattr(seq.subprocess, "run", lambda argv, **k: ran.append(argv[-1]) or Done())
    monkeypatch.chdir(tmp_path)
    (tmp_path / "state.json").write_text(json.dumps({"model": "v8", "done": {"27": {}}}))
    monkeypatch.setattr("sys.argv", ["43"])
    assert seq.main() == 0
    assert ran == ["46.py", "27.py"], "the export must re-run after the bundle is rewritten"
