#!/usr/bin/env python3
"""Diagnostic probe: locate the cause of the bimodal latency plateaus.

The state split has the same read counts and request bytes on both plateaus, so
it is machine state, not strategy. This probe repeats one fixed configuration
(RDMA loopback, prefix strategy, cache 1000) under three placements:

  free   -- no affinity, like the campaign
  node0  -- server and client pinned to the CPUs local to the NIC (0-17,36-53)
  node1  -- pinned to the other socket (18-35,54-71)

It samples `scaling_cur_freq` for every CPU during the run and records the last
CPU used by the server and client. Correlating latency with placement and with
frequency separates NUMA locality from DVFS. Outputs JSON + a summary table.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import threading
import time
from pathlib import Path

from experiment_harness import RunSpec, Server, build_command, validate_run

ROOT = Path(__file__).resolve().parents[1]
MODES = {"free": None, "node0": list(range(0, 18)) + list(range(36, 54)),
         "node1": list(range(18, 36)) + list(range(54, 72))}
CPUS = sorted(path.parent.name[3:] for path in Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq"))


def freq_snapshot():
    values = []
    for cpu in CPUS:
        try:
            values.append(int(Path(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_cur_freq").read_text()))
        except (FileNotFoundError, ValueError):
            continue
    return values


def last_cpu(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(fields[36])
    except (FileNotFoundError, IndexError):
        return -1


def run_one(index, queries, gt, ef, cache, mode, rep, out_root):
    port = 18600 + rep
    out = out_root / f"{mode}_r{rep}"
    out.mkdir(parents=True, exist_ok=True)
    spec = RunSpec(index=index, queries=queries, out_dir=out / "run",
                   label=f"probe_{mode}_r{rep}", strategy="prefix", prefix_granularity=32,
                   ef_search=ef, cache_capacity=cache, k=10, dataset="sift",
                   warmup=3000, gt=gt, port=port)
    cpus = MODES[mode]
    with Server(index, out / "server.log", port=port) as server:
        if cpus:
            os.sched_setaffinity(server.process.pid, cpus)
        allowed = sorted(os.sched_getaffinity(server.process.pid))
        (out / "run").mkdir(parents=True, exist_ok=True)
        command = build_command(spec, out / "run/per_query.csv", out / "run/summary.csv")
        started = time.monotonic()
        client = subprocess.Popen(command, stdout=(out / "client.log").open("w"),
                                  stderr=subprocess.STDOUT)
        if cpus:
            os.sched_setaffinity(client.pid, cpus)
        samples, server_cpus, client_cpus = [], [], []
        while client.poll() is None:
            samples.extend(freq_snapshot())
            server_cpus.append(last_cpu(server.process.pid))
            client_cpus.append(last_cpu(client.pid))
            time.sleep(0.1)
        elapsed = time.monotonic() - started
        if client.returncode:
            raise RuntimeError(f"client failed: {out}/client.log")
        row = validate_run(out / "run/summary.csv", out / "run/per_query.csv", spec, None)
        record = dict(mode=mode, rep=rep, mean_us=float(row["latency_mean_us"]),
                      p50_us=float(row["latency_p50_us"]), qps=float(row["qps"]),
                      reads=float(row["read_ops"]) / int(row["queries"]),
                      bytes=float(row["requested_bytes"]) / int(row["queries"]),
                      elapsed_s=round(elapsed, 2), affinity=allowed,
                      server_cpus=sorted(set(server_cpus)), client_cpus=sorted(set(client_cpus)),
                      freq_mean_mhz=round(statistics.mean(samples) / 1000, 1) if samples else None,
                      freq_p10_mhz=round(sorted(samples)[len(samples) // 10] / 1000, 1) if samples else None,
                      server_ready_s=round(server.ready_seconds, 1))
        (out / "record.json").write_text(json.dumps(record, indent=2) + "\n")
        return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, default=ROOT / "data/real/sift/index_n1000000_M32_seed42.bin")
    parser.add_argument("--queries", type=Path, default=ROOT / "data/real/sift/sift_query_timing.fvecs")
    parser.add_argument("--gt", type=Path, default=ROOT / "data/real/sift/sift_gt_n1000000_quality_k10.u32")
    parser.add_argument("--ef", type=int, default=42)
    parser.add_argument("--cache", type=int, default=1000)
    parser.add_argument("--reps", type=int, default=2)
    parser.add_argument("--free-reps", type=int, default=3)
    parser.add_argument("--out", type=Path, default=ROOT / "out/real_data_rdma/m32_state_probe")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    records = []
    for mode in ("free", "node0", "node1"):
        reps = args.free_reps if mode == "free" else args.reps
        for rep in range(1, reps + 1):
            record = run_one(args.index, args.queries, args.gt, args.ef, args.cache,
                             mode, rep, args.out / f"ef{args.ef}")
            records.append(record)
            print(json.dumps(record, ensure_ascii=False), flush=True)
    summary = args.out / f"ef{args.ef}" / "summary.json"
    summary.write_text(json.dumps(dict(ef=args.ef, cache=args.cache, records=records), indent=2) + "\n")
    print(f"\n{'mode':6s} {'mean µs':>8s} {'p50 µs':>8s} {'READ/q':>7s} {'freq MHz':>9s} {'server CPU':>12s}")
    for record in sorted(records, key=lambda item: (item["mode"], item["rep"])):
        cpus = record["server_cpus"]
        print(f"{record['mode']:6s} {record['mean_us']:8.0f} {record['p50_us']:8.0f} "
              f"{record['reads']:7.2f} {str(record['freq_mean_mhz']):>9s} "
              f"{str(cpus[0]) if cpus else '—':>6s} ({len(cpus)} cpu)")
    print(f"summary: {summary}")


if __name__ == "__main__":
    main()
