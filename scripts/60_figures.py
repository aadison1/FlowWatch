#!/usr/bin/env python3
"""
The three result figures, straight from the files the pipeline writes.

  1. warning_vs_false_alarms  what an emergency manager receives: floods
                              warned >= 1 h ahead against false alarm rate,
                              for each paging threshold, the old rule, and NWS
  2. probability_calibration  does a stated "25% chance" come true 25% of
                              the time
  3. height_error_by_horizon  height forecast error against persistence

Each PNG ships with a CSV of exactly what it plots (the table view). Colours
are the dataviz reference palette's first three categorical slots, validated
all-pairs; every figure carries a legend, and aqua (under 3:1 on the light
surface) is never the only cue — points are labelled or the CSV has the values. Regenerate after scripts/43 so the figures never drift from
the numbers in the docs.

Usage:
  python3 scripts/60_figures.py        # needs the drive (reads data/, models/)
Output:
  docs/figures/*.png, docs/figures/*.csv
"""

import csv
import json
from pathlib import Path

import joblib
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

OUT = Path("docs/figures")
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
S1, S2, S3 = "#2a78d6", "#eb6834", "#1baf7a"       # blue, orange, aqua


def style(ax, title, xlabel, ylabel):
    ax.set_facecolor(SURFACE)
    ax.figure.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=9)
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.set_title(title, loc="left", fontsize=12, color=INK, fontweight="bold", pad=12)
    ax.set_xlabel(xlabel, color=INK2, fontsize=9)
    ax.set_ylabel(ylabel, color=INK2, fontsize=9)


def write_csv(name, header, rows):
    with open(OUT / f"{name}.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def fig_warning_vs_false_alarms():
    stream = json.loads(Path("data/combined_stream_live.json").read_text())["combined"]
    nws = json.loads(Path("data/nws_false_alarm_rate.json").read_text())
    nws_far = nws["false_alarm_rate"]["moderate"]["tol1h"]["hourly"]["far"]
    nws_before = nws["detection"]["moderate"]["warning_at_level"]["pod_before_onset"]
    # the shipped stream: forecast probability plus the upstream flood-wave
    # watch (on since 2026-10-10, §5q); older records lack the suffix
    # since 2026-10-14 also the reliable-horizon gate (§5t)
    sfx = next((s for s in ("rhupf6", "upf6") if f"live_prob20{s}_floor25" in stream), "")
    dial = [(k, stream[f"live_prob{k}{sfx}_floor25"]) for k in (20, 30, 50)]
    old = stream["live_floor25"]

    fig, ax = plt.subplots(figsize=(7.2, 4.6), dpi=200)
    xs = [100 * r["far"] for _, r in dial]
    ys = [100 * r["warned_1h_before"] for _, r in dial]
    ax.plot(xs, ys, color=S1, linewidth=2, marker="o", markersize=8, zorder=3,
            markeredgecolor=SURFACE, markeredgewidth=2, label="This system with instant data, by paging threshold")
    for (k, r), x, y in zip(dial, xs, ys):
        ax.annotate(f"page at {k}% chance\n(median lead {r['median_lead_h']:.0f} h)",
                    (x, y), textcoords="offset points", xytext=(4, -30), fontsize=8, color=INK)
    # (The pre-v8 severity rule is in the CSV; off the chart since the live
    # dial took its place — it was retired on 2026-10-07.)
    # The live system, at the default threshold: every unseen flood's readings
    # through the live code with today's data delay (scripts/78, docs §5x);
    # scripts/73's estimate (§5u) only if that has not been run
    live = None
    for name, get in (("data/live_path_operation.json", lambda d: d),
                      ("data/usgs_latency.json", lambda d: d["live_operation"])):
        try:
            live = get(json.loads(Path(name).read_text()))
            break
        except (FileNotFoundError, KeyError, json.JSONDecodeError):
            continue
    if live:
        lx, ly = 100 * dial[0][1]["far"], 100 * live["central"]["warned_1h_before"]
        est = live.get("false_alarm_rate_estimate")        # live false pages (scripts/79-80)
        if isinstance(live.get("false_alarm_rate"), (int, float)):    # measured (scripts/82)
            lx, est = 100 * live["false_alarm_rate"], None
        if est:
            lx = 50 * (est[0] + est[1])
            ax.errorbar([lx], [ly], xerr=[[lx - 100 * est[0]], [100 * est[1] - lx]], color=S1,
                        capsize=4, linewidth=1.5, zorder=2)
        ax.plot([lx], [ly], marker="o", markersize=8, color=S1, markerfacecolor=SURFACE,
                markeredgewidth=2, linestyle="none", zorder=3,
                label="This system live, default (real readings, today's data delay)")
        ax.annotate(f"live, page at 20%\n(median lead {live['central']['median_lead_h']:g} h)",
                    (lx, ly), textcoords="offset points", xytext=(10, -24), fontsize=8, color=INK)
        # The live dial (scripts/80 --taus): same hold, thresholds 30% and 50%
        try:
            lh = json.loads(Path("data/live_paging_hold.json").read_text())["results"]
            pts = [(lx, ly)]
            for k, lab, off, ha in (("15/tau0.3", "30%", (10, -18), "left"), ("15/tau0.5", "50%", (-10, -4), "right")):
                r = lh[k]
                e = r["estimated_live_far"]
                px, py = 50 * (e["by_stretch_count"] + e["by_hour"]), 100 * r["warned_1h_before"]
                pts.append((px, py))
                ax.annotate(f"live, {lab}\n(median lead {r['median_lead_h']:g} h)", (px, py),
                            textcoords="offset points", xytext=off, ha=ha, fontsize=8, color=INK)
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=S1, linestyle="--", linewidth=1.5,
                    marker="o", markerfacecolor=SURFACE, markeredgewidth=2, markersize=6, zorder=2,
                    label="This system live, by paging threshold")
        except (FileNotFoundError, KeyError, json.JSONDecodeError):
            pass
    ax.plot([100 * nws_far], [100 * nws_before], marker="D", markersize=8, color=S3,
            markeredgecolor=SURFACE, markeredgewidth=2, linestyle="none", zorder=3,
            label="NWS river Flood Warnings")
    ax.annotate("NWS river Flood Warnings\n(warned before onset, any lead;\nmedian lead 11.8 h)",
                (100 * nws_far, 100 * nws_before), textcoords="offset points",
                xytext=(10, -40), fontsize=8, color=INK)
    ax.legend(loc="upper left", fontsize=8, frameon=False, labelcolor=INK)
    style(ax, "Floods warned ahead against false alarms — backtest, live, and NWS",
          "False alarm rate (% of alerts not followed by moderate flooding)",
          "Floods warned ahead (%)")
    ax.set_xlim(0, 70)
    ax.set_ylim(55, 100)
    fig.text(0.01, 0.01, "Unseen time 2023-11-17 → 2026-07; 336 official gauges; 304 floods. "
             "Backtest scripts/47; live scripts/78-82; NWS scripts/44.",
             fontsize=7, color=INK2)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(OUT / "warning_vs_false_alarms.png")
    plt.close(fig)
    # the live 30%/50% points as plotted (estimated: the midpoint of scripts/80's two scalings)
    live_dial_rows = []
    try:
        lh_ = json.loads(Path("data/live_paging_hold.json").read_text())["results"]
        for k, lab in (("15/tau0.3", "30%"), ("15/tau0.5", "50%")):
            r = lh_[k]; e = r["estimated_live_far"]
            live_dial_rows.append([f"page at {lab} chance, live (estimated false alarm rate)",
                                   round((e["by_stretch_count"] + e["by_hour"]) / 2, 4),
                                   round(r["warned_1h_before"], 4), ">= 1 h before onset, live",
                                   r["median_lead_h"]])
    except (FileNotFoundError, KeyError, json.JSONDecodeError):
        pass
    write_csv("warning_vs_false_alarms",
              ["system", "false_alarm_rate", "floods_warned_ahead", "warned_definition",
               "median_lead_h"],
              [[f"page at {k}% chance" + ({"rhupf6": " + upstream wave, reliable-horizon gate", "upf6": " + upstream wave"}.get(sfx, "")), round(r["far"], 4), round(r["warned_1h_before"], 4),
                ">= 1 h before onset", r["median_lead_h"]] for k, r in dial]
              # the live point's false alarm rate as plotted (measured, scripts/82),
              # not the backtest's — the CSV said 47.31% beside a 47.5% point
              + ([["page at 20% chance, live (after USGS data delay)", round(lx / 100, 4),
                   round(live["central"]["warned_1h_before"], 4), ">= 1 h before onset, live",
                   live["central"]["median_lead_h"]]] if live else [])
              + live_dial_rows
              + [["old rule (severity)", round(old["far"], 4), round(old["warned_1h_before"], 4),
                  ">= 1 h before onset", old["median_lead_h"]],
                 ["NWS FL.W moderate+", round(nws_far, 4), round(nws_before, 4),
                  "before onset, any lead", 11.8]])


def fig_probability_calibration():
    cal = json.loads(Path("data/height_confidence_calibration.json").read_text())["exceedance_moderate"]
    fig, ax = plt.subplots(figsize=(5.6, 5.0), dpi=200)
    ax.plot([0, 1], [0, 1], color=INK2, linewidth=1, linestyle="--", zorder=1)
    ax.annotate("perfectly calibrated", (0.62, 0.58), rotation=42, fontsize=8, color=INK2)
    rows_out = []
    for color, h in ((S1, 1), (S2, 3), (S3, 6)):
        pts = [r for r in cal[f"official T+{h}h"] if r["n"] >= 50 and 0.05 <= r["stated"] <= 0.95]
        xs, ys = [r["stated"] for r in pts], [r["observed"] for r in pts]
        ax.plot(xs, ys, color=color, linewidth=2, marker="o", markersize=7,
                markeredgecolor=SURFACE, markeredgewidth=2, zorder=3, label=f"{h} hour{'s' if h > 1 else ''} ahead")
        rows_out += [[f"T+{h}h", round(r["stated"], 4), round(r["observed"], 4), r["n"]] for r in pts]
    ax.legend(loc="upper left", fontsize=8, frameon=False, labelcolor=INK)
    style(ax, "Stated flood chances come true that often",
          "Stated chance of reaching moderate flood stage", "Observed frequency")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    fig.text(0.01, 0.01, "Unseen time, official-stage gauges. scripts/58.", fontsize=7, color=INK2)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(OUT / "probability_calibration.png")
    plt.close(fig)
    write_csv("probability_calibration", ["horizon", "stated", "observed", "n"], rows_out)


def fig_height_error_by_horizon():
    ev = joblib.load("models/forecast_model_xgb.pkl")["height_models_eval"]
    hs = sorted(ev)
    # Whatever model versions the bundle recorded (v7/v8, and v9 once built),
    # newest first; the newest is drawn in the first palette slot.
    versions = sorted({k[4:] for k in ev[hs[0]] if k.startswith("mae_v")},
                      key=lambda v: int(v[1:]), reverse=True)
    what = {"v7": "forecast the height", "v8": "forecasts the change",
            "v9": "change + upstream vs its stages"}
    palette = [S1, S2, S3, INK2]
    series = [(f"{v}: {what.get(v, '')}".rstrip(": "), palette[i], [ev[h][f"mae_{v}"] for h in hs])
              for i, v in enumerate(versions[:3])]
    series.append(("persistence: no change", palette[len(series)], [ev[h]["mae_persistence"] for h in hs]))
    newest = versions[0]
    fig, ax = plt.subplots(figsize=(6.4, 4.2), dpi=200)
    for label, color, ys in series:
        ax.plot(hs, ys, color=color, linewidth=2, marker="o", markersize=7,
                markeredgecolor=SURFACE, markeredgewidth=2, label=label)
        ax.annotate(label, (hs[-1], ys[-1]), textcoords="offset points", xytext=(8, -3),
                    fontsize=8, color=INK)
    style(ax, f"{newest} height error beats persistence at every horizon",
          "Hours ahead", "Mean absolute error (ft)")
    ax.legend(loc="upper left", fontsize=8, frameon=False, labelcolor=INK)
    ax.set_xticks(hs)
    ax.set_xticklabels([f"T+{h}h" for h in hs])
    ax.set_xlim(0.7, 6 + 2.6)
    ax.set_ylim(0, None)
    fig.text(0.01, 0.01, "Held-out 20% (after the training cutoff). scripts/56.", fontsize=7, color=INK2)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(OUT / "height_error_by_horizon.png")
    plt.close(fig)
    write_csv("height_error_by_horizon",
              ["horizon_h"] + [f"{v}_mae_ft" for v in versions] + ["persistence_mae_ft"],
              [[h] + [round(ev[h][f"mae_{v}"], 4) for v in versions]
               + [round(ev[h]["mae_persistence"], 4)] for h in hs])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    fig_warning_vs_false_alarms()
    fig_probability_calibration()
    fig_height_error_by_horizon()
    for p in sorted(OUT.glob("*")):
        print(f"  ✓ {p}  ({p.stat().st_size / 1e3:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
