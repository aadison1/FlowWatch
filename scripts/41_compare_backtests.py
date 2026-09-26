#!/usr/bin/env python3
"""
Compare two model bundles scored on the SAME dataset.

After a threshold change the labels move, so each model's own historical
backtest is measured against a different ground truth — comparing those
compares the labels, not the models. `scripts/20 --model` scores an older
bundle against the current dataset; this reads two such results and prints
the difference.

Breaks the comparison out by threshold source, because that is the whole
point: official NWS stages are unchanged by a fallback-threshold rebuild, so
the `nws` rows are a clean like-for-like test of the model itself, while the
`calibrated` rows are scored against labels that deliberately moved.

Usage:
  python3 scripts/41_compare_backtests.py OLD.json NEW.json [--labels v5 v6]
"""

import argparse
import json
import sys
from pathlib import Path

# Training-run variance, not sampling noise. The seeded ablation in
# scripts/39 measured ~0.015 on HIGH F1 over 900k rows; the full model sees
# 6.1M, so its variance should be smaller, but nothing here has measured it
# directly. Treat anything under this as "no evidence of a difference"
# rather than as a result.
NOISE = 0.010


def flat(results: dict):
    """(source, horizon, class) -> f1, from scripts/20's by_threshold_source."""
    out = {}
    for src, horizons in (results.get("by_threshold_source") or {}).items():
        for hz, row in horizons.items():
            if not isinstance(row, dict):
                continue
            out[(src, hz, "macro")] = row.get("macro_f1")
            for cls in ("HIGH", "CRITICAL"):
                c = row.get(cls) or {}
                out[(src, hz, cls)] = c.get("f1")
                out[(src, hz, cls + "_n")] = c.get("support")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("old")
    ap.add_argument("new")
    ap.add_argument("--labels", nargs=2, default=["old", "new"])
    ap.add_argument("--sources", nargs="*", default=["nws", "calibrated", "calibrated_recent"])
    ap.add_argument("--horizons", nargs="*", default=["1", "3", "6"])
    args = ap.parse_args()

    a, b = json.loads(Path(args.old).read_text()), json.loads(Path(args.new).read_text())
    fa, fb = flat(a), flat(b)
    la, lb = args.labels

    print("=" * 78)
    print(f"BACKTEST COMPARISON — {la} vs {lb}, scored on the same dataset")
    print("=" * 78)
    print(f"  rows: {a.get('n_rows_evaluated'):,} vs {b.get('n_rows_evaluated'):,}"
          if a.get("n_rows_evaluated") else "")
    print(f"  anything under {NOISE:+.3f} is treated as no evidence of a difference\n")

    verdicts = {}
    for src in args.sources:
        rows = [(hz, cls) for hz in args.horizons for cls in ("macro", "HIGH", "CRITICAL")
                if fa.get((src, hz, cls)) is not None and fb.get((src, hz, cls)) is not None]
        if not rows:
            continue
        clean = src == "nws"
        print(f"  {src}{'   (unchanged labels — the like-for-like test)' if clean else '   (labels moved; not like-for-like)'}")
        print(f"    {'horizon':>8s} {'class':10s} {'n':>8s} {la:>8s} {lb:>8s} {'delta':>8s}  verdict")
        wins = losses = 0
        for hz, cls in rows:
            x, y = fa[(src, hz, cls)], fb[(src, hz, cls)]
            n = fa.get((src, hz, cls + "_n")) or ""
            d = y - x
            v = "better" if d > NOISE else "worse" if d < -NOISE else "no evidence"
            if clean and cls != "macro":
                wins += d > NOISE
                losses += d < -NOISE
            print(f"    {'T+' + hz + 'h':>8s} {cls:10s} {str(n):>8s} {x:8.4f} {y:8.4f} "
                  f"{d:+8.4f}  {v}")
        if clean:
            verdicts[src] = (wins, losses)
        print()

    if "nws" in verdicts:
        w, l = verdicts["nws"]
        print("=" * 78)
        if w == 0 and l == 0:
            print(f"  On official-stage gauges the two models are indistinguishable.")
            print(f"  Prefer {lb} only if something OTHER than these metrics justifies it —")
            print(f"  better-grounded labels, an honest feature, internal consistency —")
            print(f"  and say so plainly rather than claiming an improvement.")
        elif w > l:
            print(f"  {lb} is better on {w} of {w + l} decided comparisons.")
        else:
            print(f"  {lb} is WORSE on {l} of {w + l} decided comparisons. Revert.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
