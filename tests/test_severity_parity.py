"""
The Python and JavaScript severity ladders must agree exactly.

`web/src/utils/interpolateSeverity.js` carries a hand-written port of
`scripts/14_forecast_api.py`'s `height_to_severity_code()`. CLAUDE.md says it
"must still match the API's" — and nothing checked that, in a project whose
own history includes the map contradicting the forecast panel on the same
screen for 238 station-hours because these two drifted apart.

They had in fact already diverged when this test was written: Python used
truthiness (`if major and ...`) and JS a null check (`major_stage != null`),
so a stage of exactly 0.0 was honoured by one and skipped by the other. No
station has a 0.0 stage, so nothing was visibly wrong — which is precisely how
this class of bug waits.

Runs the real JS through node rather than re-describing it in Python, because
a test that reimplements the thing it is checking checks nothing.
"""

import json
import shutil
import subprocess
from importlib import import_module
from pathlib import Path

import pytest

api = import_module("14_forecast_api")

JS_FILE = Path(__file__).parent.parent / "web" / "src" / "utils" / "interpolateSeverity.js"

# Boundaries, gaps, zero and negative stages, missing levels, NaN-ish inputs.
CASES = [
    ({"action_stage": 5, "minor_stage": 10, "moderate_stage": 15, "major_stage": 20},
     [-3, 0, 4.999, 5, 5.001, 9.999, 10, 14.999, 15, 19.999, 20, 100]),
    # a gauge whose datum sits at zero — the case the two disagreed on
    ({"action_stage": 0, "minor_stage": 2, "moderate_stage": 4, "major_stage": 6},
     [-1, -0.001, 0, 0.001, 1.9, 2, 5.9, 6, 7]),
    # partial ladders: some gauges genuinely lack upper stages
    ({"action_stage": 5, "minor_stage": None, "moderate_stage": 15, "major_stage": None},
     [4, 5, 14, 15, 30]),
    ({"action_stage": None, "minor_stage": None, "moderate_stage": None, "major_stage": None},
     [0, 10, 1000]),
    # near-degenerate thresholds, as on 07295400 (0.02 ft apart)
    ({"action_stage": 1.00, "minor_stage": 1.01, "moderate_stage": 1.02, "major_stage": 1.03},
     [0.999, 1.0, 1.015, 1.03, 1.04]),
    # negative datum, which exists on tidal gauges elsewhere
    ({"action_stage": -2, "minor_stage": -1, "moderate_stage": 0, "major_stage": 1},
     [-3, -2, -1.5, 0, 0.5, 1, 2]),
]


def js_results():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    # Strip the ESM import so the file can be evaluated standalone; the
    # function under test does not use it.
    src = JS_FILE.read_text()
    src = "\n".join(l for l in src.splitlines() if not l.startswith("import "))
    src = src.replace("export function", "function")
    payload = json.dumps([{"stages": s, "heights": h} for s, h in CASES])
    script = f"""
{src}
const cases = {payload};
const out = cases.map(c => c.heights.map(h => heightToSeverityCode(h, c.stages)));
console.log(JSON.stringify(out));
"""
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        pytest.fail(f"node failed: {r.stderr[:400]}")
    return json.loads(r.stdout)


def test_python_and_javascript_agree_on_every_case():
    js = js_results()
    for (stages, heights), js_row in zip(CASES, js):
        py_row = [api.height_to_severity_code(h, stages) for h in heights]
        assert py_row == js_row, (
            f"ladders disagree for stages={stages}\n"
            f"  heights: {heights}\n  python:  {py_row}\n  js:      {js_row}"
        )


def test_a_zero_stage_is_honoured_by_both():
    """The specific divergence this test was written to catch."""
    stages = {"action_stage": 0, "minor_stage": 2, "moderate_stage": 4, "major_stage": 6}
    assert api.height_to_severity_code(0.0, stages) == 1
    assert api.height_to_severity_code(-0.5, stages) == 0


def test_the_js_port_still_exists_where_claude_md_says_it_does():
    assert JS_FILE.exists()
    assert "heightToSeverityCode" in JS_FILE.read_text()
