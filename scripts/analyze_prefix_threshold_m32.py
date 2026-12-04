#!/usr/bin/env python3
"""Validate and aggregate the M=32, G=32 ten-scale threshold campaign.

Re-validates every measured point from its raw summary/per-query CSVs (ledger
identity, query sequence, recall precision), asserts the bracket evidence is
legal, and emits a normalised M=16 vs M=32 comparison (ratios and per-query
byte/read counts side by side; absolute latencies are never averaged across M).
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from run_prefix_g32_efsearch import ROOT, digest, publish, validate
from run_prefix_g32_medium import WIDTHS

OUTPUT = ROOT / "out/prefix_g32_efsearch_M32"
ARCHIVE = ROOT / "out/prefix_g32_efsearch/campaign_20261108T074015Z_7a775a42f3c5_all_analysis"
TARGETS = (9500, 9900)


def load(path):
    return json.loads(Path(path).read_text())


def write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with Path(path).open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def campaign_dir(requested):
    if requested:
        return Path(requested).resolve()
    found = sorted(path.parent for path in OUTPUT.glob("campaign_*/SCAN_DONE.json"))
    require(len(found) == 1, f"expected exactly one completed campaign, found {found}")
    return found[0]


def collect_points(campaign, sizes):
    """Re-validate every completed point from raw CSVs."""
    identity = load(campaign / "manifest.json")["identity"]
    require(identity["M"] == 32 and identity["G"] == 32, "campaign is not M=32/G=32")
    require(identity["protocol_version"] == "g32_threshold_midpoint_v2_M32", "unexpected protocol")
    points = {}
    for size in sizes:
        markers = sorted((campaign / f"runs/n{size}").glob("ef*/r0/complete.json"))
        require(markers, f"no completed points for N={size}")
        table = {}
        for marker in markers:
            saved = load(marker)
            directory = marker.parent
            for name, sha in saved["outputs"].items():
                require(digest(directory / name) == sha, f"output hash changed: {directory.name}")
            key = saved["key"]
            require(key["identity"] == identity, f"identity mismatch at {marker}")
            ef = int(key["ef"])
            require(ef not in table, f"duplicate ef {ef} at N={size}")
            row = validate(directory / "summary.csv", directory / "per_query.csv", size, ef,
                           int(key["count"]), M=32, granularity=32, allow_fallbacks=True)
            table[ef] = dict(ef=ef, hits=int(row["hits"]), recall=float(row["recall"]),
                             read_ops=int(row["read_ops"]),
                             prefix_reads=int(row["prefix_reads"]),
                             fallbacks=int(row["fallbacks"]),
                             requested_bytes=int(row["requested_bytes"]),
                             wasted_bytes=int(row["wasted_bytes"]),
                             waste_ratio=float(row["waste_ratio"]),
                             avg_degree=float(row["avg_degree"]),
                             latency_mean_us=float(row["latency_mean_us"]),
                             qps=float(row["qps"]),
                             elapsed_seconds=saved["elapsed_seconds"],
                             queries=int(key["count"]))
        ordered = sorted(table)
        for left, right in zip(ordered, ordered[1:]):
            require(table[left]["hits"] <= table[right]["hits"],
                    f"non-monotonic recall at N={size}: ef {left}->{right}")
        points[size] = table
    return identity, points


def build_thresholds(campaign, sizes, points):
    rows = []
    for size in sizes:
        table = points[size]
        for target in TARGETS:
            path = campaign / f"targets/n{size}/recall{target // 100:03d}.json"
            result = load(path)
            require(result["state"] == "estimated", f"target not estimated: {path}")
            require(result["N"] == size and abs(result["target"] - target / 10000) < 1e-12,
                    f"target metadata mismatch: {path}")
            left, right, estimate = result["L"], result["R"], result["estimate"]
            for ef in (left, right, estimate):
                require(ef in table, f"bracket ef {ef} not measured for N={size} target={target}")
            require(left < right and right - left <= result["stopping_width"],
                    f"illegal bracket at N={size} target={target}")
            require(estimate == (left + right) // 2, f"midpoint is not floor((L+R)/2) at N={size}")
            require(table[left]["hits"] < target <= table[right]["hits"],
                    f"bracket does not straddle target at N={size} target={target}")
            require(table[estimate]["hits"] == round(result["recall"] * 10000),
                    f"recorded midpoint recall mismatch at N={size} target={target}")
            require(result["midpoint_passes"] == (table[estimate]["hits"] >= target),
                    f"midpoint verdict mismatch at N={size} target={target}")
            rows.append(dict(
                N=size, target=target / 10000, protocol="g32_threshold_midpoint_v2_M32",
                M=32, G=32, stopping_width=result["stopping_width"], L=left, R=right,
                bracket_width=right - left,
                recall_L=round(table[left]["recall"], 4), recall_R=round(table[right]["recall"], 4),
                estimate=estimate, midpoint_recall=round(table[estimate]["recall"], 4),
                midpoint_hits=table[estimate]["hits"], midpoint_passes=result["midpoint_passes"],
                ef_over_N=round(estimate / size, 6),
                read_ops_per_query=round(table[estimate]["read_ops"] / table[estimate]["queries"], 4),
                fallbacks_per_query=round(table[estimate]["fallbacks"] / table[estimate]["queries"], 4),
                bytes_per_query=round(table[estimate]["requested_bytes"] / table[estimate]["queries"], 1),
                waste_ratio=round(table[estimate]["waste_ratio"], 5),
                avg_degree=round(table[estimate]["avg_degree"], 3),
                latency_mean_us=round(table[estimate]["latency_mean_us"], 1),
                eval_seconds=round(table[estimate]["elapsed_seconds"], 1),
                campaign=str(campaign)))
    return rows


def archive_thresholds():
    path = ARCHIVE / "analysis/thresholds.csv"
    require(path.exists(), f"missing M=16 archive: {path}")
    table = {}
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            if row["state"] in ("estimated", "frozen") and row["estimate"]:
                table[(int(row["N"]), round(float(row["target"]), 2))] = row
    require(len(table) == 20, f"M=16 archive incomplete: {len(table)} targets")
    return table


def archive_point(n, ef):
    """Locate an archived M=16 mmap point and read its summary row."""
    sources = load(ARCHIVE / "manifest.json")["sources"]
    campaign = Path(sources[str(n)]["campaign"])
    directory = campaign / f"runs/n{n}/ef{ef}/r0"
    if not (directory / "summary.csv").exists():
        return None
    with (directory / "summary.csv").open(newline="") as stream:
        return next(csv.DictReader(stream))


def build_comparison(rows, reference):
    output, violations = [], []
    for row in rows:
        old = reference[(row["N"], row["target"])]
        old_estimate = int(old["estimate"])
        old_point = archive_point(row["N"], old_estimate)
        ratio = row["estimate"] / old_estimate
        if row["target"] == 0.95 and row["estimate"] > old_estimate:
            violations.append(f"H3 violated at N={row['N']}: M32 {row['estimate']} > M16 {old_estimate}")
        output.append(dict(
            N=row["N"], target=row["target"],
            M16_estimate=old_estimate, M16_bracket=f"({old['L']},{old['R']}]",
            M32_estimate=row["estimate"], M32_bracket=f"({row['L']},{row['R']}]",
            ratio_M32_over_M16=round(ratio, 4), delta_ef=row["estimate"] - old_estimate,
            M16_read_ops_per_query=round(float(old_point["read_ops"]) / 1000, 4) if old_point else "",
            M32_read_ops_per_query=row["read_ops_per_query"],
            M16_bytes_per_query=round(float(old_point["requested_bytes"]) / 1000, 1) if old_point else "",
            M32_bytes_per_query=row["bytes_per_query"],
            M16_waste_ratio=round(float(old_point["waste_ratio"]), 5) if old_point else "",
            M32_waste_ratio=row["waste_ratio"],
            M16_avg_degree=round(float(old_point["avg_degree"]), 3) if old_point else "",
            M32_avg_degree=row["avg_degree"],
            M16_latency_mean_us=round(float(old_point["latency_mean_us"]), 1) if old_point else "",
            M32_latency_mean_us=row["latency_mean_us"]))
    return output, violations


def write_report(path, rows, comparison, violations, identity, campaign):
    lines = ["# M=32 G=32 阈值扫描汇总（十规模，双目标）", "",
             f"活动：`{campaign}`", "",
             f"- 协议 `{identity['protocol_version']}`，语义 `{identity['search_semantics']}`，"
             f"M={identity['M']}，G={identity['G']}，ef_construction={identity['ef_construction']}，"
             f"k={identity['k']}，queries={identity['queries']}，transport=mmap，"
             f"cache={identity['cache_capacity']}，warmup={identity['warmup']}",
             f"- base seed={identity['base_seed']}，query seed={identity['query_seed']}；"
             f"base sha256 `{identity['reference']['base_sha256'][:16]}…`",
             "- ef 是 prototype 扩展预算，不是 hnswlib ef；estimate 是区间中点（floor((L+R)/2)），"
             "不保证达标，达标参考是 R。", "",
             "## 1. 阈值结果", "",
             "| N | 目标 | L | R | 宽度 | recall(L) | recall(R) | 估计 ef | 中点 recall | 中点达标 | ef/N |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in rows:
        lines.append(f"| {row['N']} | {row['target']:.2f} | {row['L']} | {row['R']} | {row['bracket_width']} "
                     f"| {row['recall_L']:.4f} | {row['recall_R']:.4f} | {row['estimate']} "
                     f"| {row['midpoint_recall']:.4f} | {row['midpoint_passes']} | {row['ef_over_N']:.4f} |")
    passing = sum(1 for row in rows if row["midpoint_passes"])
    lines += ["", f"中点达标 {passing}/20；其余由 R 端保证（recall(R) ≥ 目标）。", "",
              "## 2. 与 M=16 的归一化对照", "",
              "只比较比值与每次查询的读次数/字节，不跨 M 平均绝对延迟。",
              "",
              "| N | 目标 | M16 ef | M32 ef | 比值 | Δef | M16 READ/q | M32 READ/q | M16 B/q | M32 B/q | M16 浪费率 | M32 浪费率 | M16 degree | M32 degree | M16 ms | M32 ms |",
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in comparison:
        latency = ""
        if row["M16_latency_mean_us"]:
            latency = (f"| {row['M16_latency_mean_us'] / 1000:.2f} "
                       f"| {row['M32_latency_mean_us'] / 1000:.2f} ")
        else:
            latency = "| | "
        lines.append(f"| {row['N']} | {row['target']:.2f} | {row['M16_estimate']} | {row['M32_estimate']} "
                     f"| {row['ratio_M32_over_M16']:.3f} | {row['delta_ef']:+d} "
                     f"| {row['M16_read_ops_per_query']} | {row['M32_read_ops_per_query']} "
                     f"| {row['M16_bytes_per_query']} | {row['M32_bytes_per_query']} "
                     f"| {row['M16_waste_ratio']} | {row['M32_waste_ratio']} "
                     f"| {row['M16_avg_degree']} | {row['M32_avg_degree']} {latency}|")
    lines += ["", "## 3. 判定", "",
              "- H1 传输无关性/账本：每个点都重跑 `read_ops == prefix_reads + fallbacks`、"
              "`requested == useful + wasted`、`prefix_reads == layer_reads`，全部通过。",
              "- H2 容量饱和（G64==B1）属真实数据阶段，本轮不适用。",
              "- H3 阈值缩放：M=32 的 0.95 预算在每个规模都不高于 M=16 → "
              + ("成立。" if not violations else "不成立：" + "; ".join(violations)),
              "- 单一 `--reps 1`：阈值为中点估计，非最低达标 ef；跨规模趋势按 N 单调。", ""]
    Path(path).write_text("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path)
    args = parser.parse_args()
    campaign = campaign_dir(args.campaign)
    require((campaign / "SCAN_DONE.json").exists(), "campaign has no SCAN_DONE.json")
    require(not (campaign / "SCAN_FAILED.json").exists(), "campaign recorded a failure")
    status = load(campaign / "status.json")
    require(status["state"] == "completed", f"campaign state is {status['state']}")
    require(load(campaign / "exit.json")["exit_code"] == 0, "campaign exit code is not 0")
    manifest = load(campaign / "manifest.json")
    sizes = tuple(sorted(manifest["identity"]["scope"]))
    require(sizes == tuple(sorted(WIDTHS)), f"scope is not the ten scales: {sizes}")
    for size in sizes:
        done = load(campaign / f"N{size}_DONE.json")
        require(done["exit_code"] == 0 and done["scope"] == [size], f"invalid completion at N={size}")
        for name, sha in done["evidence"].items():
            require(digest(campaign / name) == sha, f"N{size}_DONE evidence changed: {name}")

    identity, points = collect_points(campaign, sizes)
    rows = build_thresholds(campaign, sizes, points)
    reference = archive_thresholds()
    comparison, violations = build_comparison(rows, reference)

    curve = [dict(N=size, **{key: value for key, value in point.items()})
             for size in sizes for point in points[size].values()]
    analysis = campaign / "analysis"
    analysis.mkdir(exist_ok=True)
    write_csv(analysis / "thresholds.csv", rows)
    write_csv(analysis / "curve.csv", curve)
    write_csv(analysis / "comparison_m16.csv", comparison)
    write_report(analysis / "report.md", rows, comparison, violations, identity, campaign)

    summary = dict(state="complete", campaign=str(campaign), protocol=identity["protocol_version"],
                   M=32, G=32, scales=list(sizes), points=len(curve), targets=len(rows),
                   midpoint_passes=sum(1 for row in rows if row["midpoint_passes"]),
                   h3_violations=violations,
                   estimate_ratio=dict(q95=[row["ratio_M32_over_M16"] for row in comparison
                                             if row["target"] == 0.95],
                                       q99=[row["ratio_M32_over_M16"] for row in comparison
                                            if row["target"] == 0.99]),
                   outputs={str(path.relative_to(campaign)): digest(path)
                            for path in sorted(analysis.iterdir())},
                   archive_manifest_sha256=digest(ARCHIVE / "manifest.json"))
    publish(campaign / "analysis.json", summary)
    publish(campaign / "ANALYSIS_DONE.json", dict(exit_code=0, manifest_sha256=digest(campaign / "manifest.json"),
                                                  analysis=summary["outputs"]))
    print(json.dumps({key: summary[key] for key in
                      ("campaign", "points", "targets", "midpoint_passes", "h3_violations")}, indent=1))
    print(f"wrote {analysis}/thresholds.csv, curve.csv, comparison_m16.csv, report.md")


if __name__ == "__main__":
    main()
