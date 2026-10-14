"""
scripts/47's rule names are the keys every published alert number is stored
under (data/combined_stream_live.json -> /health, figures, pitch). Pin what
each suffix means so a key can never silently change meaning.
"""
from importlib import import_module

gs = import_module("47_gated_alert_stream")


def test_shipped_rule_parses_to_its_three_parts():
    rule = "prob20rhupf6"                      # the dispatcher default since 2026-10-14
    assert gs.base_rule(rule) == "prob20rh"
    assert gs.split_gate(gs.base_rule(rule)) == ("prob20", True)
    assert gs.up_rate_floor(rule) == 6.0


def test_ungated_rules_keep_their_old_meaning():
    assert gs.split_gate(gs.base_rule("prob20upf6")) == ("prob20", False)
    assert gs.up_rate_floor("prob20") is None
    assert gs.split_gate("shipped") == ("shipped", False)
