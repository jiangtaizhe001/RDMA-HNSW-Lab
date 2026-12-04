#!/usr/bin/env python3
"""Plot N versus efsearch (and ef/N) for the M=32 G=32 scan against the M=16 reference.

Both series come from verified `analysis/thresholds.csv` files: M=32 from the
M=32 campaign, M=16 from the archived ten-scale analysis. Markers are midpoint
estimates, error bars are the measured (L, R] brackets; midpoints are not
guaranteed to meet the recall target.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from run_prefix_g32_efsearch import ROOT, digest, publish

OUTPUT = ROOT / "out/prefix_g32_efsearch_M32"
REFERENCE = ROOT / "out/prefix_g32_efsearch/campaign_20261108T074015Z_7a775a42f3c5_all_analysis"
STYLE = {("M=16", 0.95): dict(color="#8a8a8a", marker="s", linestyle="--"),
         ("M=16", 0.99): dict(color="#5a5a5a", marker="s", linestyle="--"),
         ("M=32", 0.95): dict(color="#007f86", marker="o", linestyle="-"),
         ("M=32", 0.99): dict(color="#bd3f35", marker="o", linestyle="-")}


def load_campaign(requested):
    if requested:
        return Path(requested).resolve()
    found = sorted(path.parent for path in OUTPUT.glob("campaign_*/ANALYSIS_DONE.json"))
    if len(found) != 1:
        raise ValueError(f"expected exactly one analysed campaign, found {found}")
    return found[0]


def read_thresholds(path, label, expected_sizes):
    with Path(path).open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    points = {}
    for row in rows:
        target, size = round(float(row["target"]), 2), int(row["N"])
        if target not in (0.95, 0.99):
            continue
        estimate, left, right = int(row["estimate"]), int(row["L"]), int(row["R"])
        if not 0 < left < estimate <= right:
            raise ValueError(f"{label}: illegal bracket at N={size} target={target}")
        points.setdefault(target, {})[size] = dict(estimate=estimate, low=estimate - left,
                                                  high=right - estimate)
    for target in (0.95, 0.99):
        if sorted(points.get(target, {})) != sorted(expected_sizes):
            raise ValueError(f"{label}: unexpected sizes for target {target}: "
                             f"{sorted(points.get(target, {}))}")
    return points


def draw(axis, series, value_of, ylabel, annotate, errors=True):
    for (label, target), points in sorted(series.items()):
        style = STYLE[(label, target)]
        sizes = sorted(points)
        values = [value_of(points[size], size) for size in sizes]
        bars = None
        if errors:
            bars = [[points[size]["low"] for size in sizes],
                    [points[size]["high"] for size in sizes]]
        axis.errorbar(sizes, values, yerr=bars, capsize=3, linewidth=1.7,
                      markersize=5, label=f"{label} target {target:.2f}", **style)
        if annotate and label == "M=32":
            for size, value in zip(sizes, values):
                axis.annotate(f"{value:,.0f}", (size, value), xytext=(0, 8),
                              textcoords="offset points", ha="center", fontsize=7.5,
                              color=style["color"])
    axis.set(xscale="log", yscale="log", xlabel="index size N (log)", ylabel=ylabel)
    axis.grid(which="major", alpha=0.25)
    axis.grid(which="minor", alpha=0.08)
    axis.set_xticks([1000, 2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000, 1000000],
                    ["1K", "2K", "5K", "10K", "20K", "50K", "100K", "200K", "500K", "1M"])
    axis.margins(x=0.06, y=0.18)


def budget(point, size):
    return point["estimate"]


def per_n(point, size):
    return point["estimate"] / size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path)
    parser.add_argument("--reference", type=Path, default=REFERENCE)
    args = parser.parse_args()
    campaign = load_campaign(args.campaign)
    analysis = campaign / "analysis"
    summary = json.loads((campaign / "analysis.json").read_text())
    source = analysis / "thresholds.csv"
    if summary.get("state") != "complete" or digest(source) != summary["outputs"]["analysis/thresholds.csv"]:
        raise ValueError("M=32 thresholds are not the verified analysis output")
    reference_source = Path(args.reference).resolve() / "analysis/thresholds.csv"
    if not reference_source.exists():
        raise ValueError(f"missing M=16 reference: {reference_source}")

    sizes = tuple(summary["scales"])
    series = {}
    for label, path in (("M=32", source), ("M=16", reference_source)):
        for target, points in read_thresholds(path, label, sizes).items():
            series[(label, target)] = points

    figures = analysis / "figures"
    figures.mkdir(exist_ok=True)
    outputs = {}
    for name, value_of, ylabel, annotate in (
            ("n_efsearch", budget, "efsearch midpoint estimate (expansion budget, log)", True),
            ("n_efsearch_over_N", per_n, "estimate / N (log)", False)):
        figure, axes = plt.subplots(1, 2, figsize=(13, 5.6), sharey=name == "n_efsearch")
        for axis, target in zip(axes, (0.95, 0.99)):
            subset = {(label, target): points for (label, point_target), points in series.items()
                      if point_target == target}
            draw(axis, subset, value_of, ylabel, annotate, errors=name == "n_efsearch")
            axis.set_title(f"recall@10 target {target:.2f}")
            axis.legend(loc="upper left", fontsize=9)
        figure.suptitle("G=32: index size versus efsearch (M=32 vs M=16, mmap, prototype budget)",
                        fontsize=12)
        figure.text(0.5, 0.02, "markers: measured midpoint estimates; bars: measured (L, R] brackets; "
                              "labels: M=32 midpoints (M=16 values in the table); midpoint is not guaranteed to pass",
                    ha="center", fontsize=8.5)
        figure.tight_layout(rect=(0, 0.04, 1, 0.95))
        path = figures / f"{name}.png"
        figure.savefig(path, dpi=200)
        plt.close(figure)
        outputs[f"analysis/figures/{name}.png"] = digest(path)

    publish(analysis / "figures/figures.json",
            dict(source=str(source), source_sha256=digest(source),
                 reference=str(reference_source), reference_sha256=digest(reference_source),
                 images={name: sha for name, sha in outputs.items()},
                 semantics="prototype_expansion_budget", axis_scales="log-log",
                 note="Midpoint estimates with measured brackets; not pilot-derived thresholds."))
    for name, sha in outputs.items():
        print(f"{campaign / name}  sha256={sha[:16]}")


if __name__ == "__main__":
    main()
