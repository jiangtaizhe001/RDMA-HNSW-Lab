#!/usr/bin/env python3
"""Ten-scale G=32 prototype expansion-budget threshold scan for M=32 (mmap only).

Protocol is identical to `g32_threshold_midpoint_v2` (see docs/prefix-g32-efsearch-plan.md):
on-demand bracket + integer bisection + measured midpoint, widths 3/3/3/4/4/4/5/5/5/6.
The only changes are M=32 (L0 capacity 64, so G=32 is an intermediate granularity)
and a separate output/data root so no M=16 artefact is overwritten.

Base/query vectors are reused from the previously verified M=16 provenance chain
(hash-checked, prefix-checked); ground truth is recomputed here with the exact
float64 BLAS path and additionally cross-checked against the archived M=16 GT.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from compute_gt import exact_gt, read_fvecs
from run_prefix_g32_10k import heartbeat, now, process_identity
from run_prefix_g32_efsearch import COARSE, ROOT, digest, publish, write_fvecs
from run_prefix_g32_medium import MediumBatch, WIDTHS

SIZES = (1000, 2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000, 1000000)
OUTPUT = ROOT / "out/prefix_g32_efsearch_M32"
DATA_ROOT = ROOT / "data/prefix_g32_efsearch_M32"
STATUS_ROOT = ROOT / "out/real_data_rdma/status"
PROTOCOL = "g32_threshold_midpoint_v2_M32"
GATE_GRANULARITIES = (1, 2, 4, 8, 16, 32, 48, 64)

REFERENCE_10K = ROOT / "data/prefix_g32_efsearch_v2/campaign_20261107T063740+0000_n10000_v2"
REFERENCE_1M = ROOT / "data/prefix_g32_efsearch_v2/campaign_20261107T130146Z_0fec83fcc0a5_n1000000"
REFERENCE_ARCHIVE = ROOT / "out/prefix_g32_efsearch/campaign_20261108T074015Z_7a775a42f3c5_all_analysis"

HEADER_BYTES = 64
DRIVER_SCRIPT = "scripts/run_prefix_threshold_m32.py"


def read_index_header(path):
    """Parse the fixed 64-byte on-disk IndexHeader (little endian)."""
    with Path(path).open("rb") as stream:
        head = stream.read(HEADER_BYTES)
    if len(head) != HEADER_BYTES or head[:8] != b"RHNSW001":
        raise ValueError(f"invalid index header: {path}")
    version, dim, nodes_M, max_level, entrypoint = struct.unpack("<IIIII", head[8:28])
    node_count, generation, offsets_begin, records_begin = struct.unpack("<QQQQ", head[32:64])
    return dict(version=version, dim=dim, M=nodes_M, max_level=max_level, entrypoint=entrypoint,
                node_count=node_count, generation=generation,
                offsets_begin=offsets_begin, records_begin=records_begin)


def run_logged(command, log, timeout):
    with Path(log).open("a") as stream:
        stream.write(json.dumps([str(item) for item in command]) + "\n")
        stream.flush()
        process = subprocess.Popen([str(item) for item in command], stdin=subprocess.DEVNULL,
                                   stdout=stream, stderr=stream)
        publish(Path(log).with_suffix(".process.json"),
                dict(process_identity(process.pid), command=[str(item) for item in command], started_at=now()))
        try:
            code = process.wait(timeout=timeout)
        except BaseException:
            process.kill()
            process.wait()
            raise
    if code:
        raise RuntimeError(f"command failed with exit {code}: {command[0]}")
    return code


class ThresholdM32(MediumBatch):
    M = 32
    GRANULARITY = 32
    DATA_ROOT = DATA_ROOT
    TIMEOUT_FACTOR = 0  # no per-point wall-clock cap: the scan runs until evidence is complete
    ALLOW_FALLBACKS = True

    def __init__(self, campaign, sizes=SIZES):
        super().__init__(campaign, sizes=sizes)
        self.status.update(protocol_version=PROTOCOL, M=self.M, G=self.GRANULARITY,
                           full_experiment_complete=False)
        self.reference = None
        self.reference_manifest = None

    # ------------------------------------------------------------------ prepare
    def reference_provenance(self):
        ten_k = json.loads((REFERENCE_10K / "prepared.json").read_text())
        one_m = json.loads((REFERENCE_1M / "prepared1000000.json").read_text())
        for name in ("base100000.fvecs", "queries.fvecs", "gt10000.u32", "pilot.fvecs"):
            if digest(REFERENCE_10K / name) != ten_k["hashes"][name]:
                raise ValueError(f"reference 10K input changed: {name}")
        for name in ("base1000000.fvecs", "gt1000000.u32"):
            if digest(REFERENCE_1M / name) != one_m["hashes"][name]:
                raise ValueError(f"reference 1M input changed: {name}")
        if digest(REFERENCE_1M / "queries.fvecs") != ten_k["hashes"]["queries.fvecs"]:
            raise ValueError("reference query file differs between 10K and 1M provenance")
        return dict(
            ten_k=dict(path=str(REFERENCE_10K / "prepared.json"),
                       sha256=digest(REFERENCE_10K / "prepared.json")),
            one_m=dict(path=str(REFERENCE_1M / "prepared1000000.json"),
                       sha256=digest(REFERENCE_1M / "prepared1000000.json")),
            archive=dict(path=str(REFERENCE_ARCHIVE / "manifest.json"),
                         sha256=digest(REFERENCE_ARCHIVE / "manifest.json"))
            if (REFERENCE_ARCHIVE / "manifest.json").exists() else None,
            base_sha256=one_m["hashes"]["base1000000.fvecs"],
            queries_sha256=ten_k["hashes"]["queries.fvecs"],
            gt_10k_sha256=ten_k["hashes"]["gt10000.u32"],
            gt_1m_sha256=one_m["hashes"]["gt1000000.u32"],
            generator_files={name: sha for name, sha in ten_k["identity"]["files"].items()
                             if name.startswith("build/")})

    def prepare(self):
        self.source.mkdir(parents=True, exist_ok=True)
        provenance = self.reference_provenance()
        base = read_fvecs(REFERENCE_1M / "base1000000.fvecs")
        base100k = read_fvecs(REFERENCE_10K / "base100000.fvecs")
        queries = read_fvecs(REFERENCE_1M / "queries.fvecs")
        if base.shape != (1000000, 128) or queries.shape != (1000, 128):
            raise ValueError("reference base/query shape mismatch")
        if not np.array_equal(base[:100000], base100k):
            raise ValueError("1M base does not reproduce the verified 100K prefix")
        if np.max(np.abs(base)) > 1 or np.max(np.abs(queries)) > 1:
            raise ValueError("synthetic vectors outside [-1,1]")

        files = ("scripts/run_prefix_threshold_m32.py", "scripts/run_prefix_g32_medium.py",
                 "scripts/run_prefix_g32_10k.py", "scripts/run_prefix_g32_efsearch.py",
                 "scripts/compute_gt.py", "build/hnsw_build", "build/baseline1_experiment",
                 "build/check_prefix_index")
        self.identity = dict(protocol_version=PROTOCOL, search_semantics="prototype_expansion_budget",
                             semantics="prototype_expansion_budget", scope=list(self.sizes),
                             stopping_widths={str(key): value for key, value in WIDTHS.items()},
                             G=self.GRANULARITY, k=10, queries=1000, transport="mmap",
                             cache_capacity=100000, warmup=0, base_seed=42, query_seed=45,
                             build_seed=42, M=self.M, ef_construction=200,
                             experiment_kind="threshold_scan_m32", reference=provenance,
                             files={name: digest(ROOT / name) for name in files})
        preparation = self.campaign / "preparation.json"
        if preparation.exists():
            saved = json.loads(preparation.read_text())["identity"]
            comparable = lambda identity: {key: value for key, value in identity.items() if key != "files"}
            dependencies = lambda identity: {name: sha for name, sha in identity["files"].items()
                                             if name != DRIVER_SCRIPT}
            if comparable(saved) != comparable(self.identity):
                raise ValueError("preparation identity changed; cannot resume")
            if dependencies(saved) != dependencies(self.identity):
                raise ValueError("preparation dependency changed; cannot resume")
            if saved != self.identity:
                # Only this driver's own bytes changed: keep the stored identity so run keys stay stable.
                publish(self.campaign / "identity_note.json",
                        dict(state="driver_script_edited", at=now(),
                             stored_driver_sha256=saved["files"].get(DRIVER_SCRIPT),
                             current_driver_sha256=self.identity["files"].get(DRIVER_SCRIPT),
                             note="driver-only edit ignored for resume; all other identities identical"))
                self.identity = saved
        publish(preparation, dict(identity=self.identity, started_at=now(), data=str(self.source),
                                  memory=Path("/proc/meminfo").read_text(),
                                  disk_free_bytes=shutil.disk_usage(self.campaign).free))

        for name in ("queries.fvecs", "pilot.fvecs"):
            destination = self.source / name
            if not destination.exists():
                shutil.copyfile(REFERENCE_10K / name, destination)
        if digest(self.source / "queries.fvecs") != provenance["queries_sha256"]:
            raise ValueError("copied queries hash mismatch")
        if (digest(self.source / "pilot.fvecs") != digest(REFERENCE_10K / "pilot.fvecs") or
                not np.array_equal(read_fvecs(self.source / "pilot.fvecs"), queries[:20])):
            raise ValueError("pilot queries mismatch")

        checks = {}
        for size in self.sizes:
            self.update(current=dict(N=size, ef=None, purpose="prepare"))
            base_path = self.source / f"base{size}.fvecs"
            if size == 1000000:
                if not base_path.exists():
                    os.link(REFERENCE_1M / "base1000000.fvecs", base_path)
                if digest(base_path) != provenance["base_sha256"]:
                    raise ValueError("hardlinked 1M base hash mismatch")
            else:
                write_fvecs(base_path, base[:size])
            if not np.array_equal(read_fvecs(base_path), base[:size]):
                raise ValueError("base prefix mismatch")
            index = self.source / f"index{size}.bin"
            marker = self.source / f"prepared{size}.json"
            if marker.exists():
                saved = json.loads(marker.read_text())
                if saved["identity"] != self.identity:
                    raise ValueError("prepared identity mismatch")
                for name, sha in saved["hashes"].items():
                    if digest(self.source / name) != sha:
                        raise ValueError(f"prepared input changed: {name}")
            else:
                command = [str(ROOT / "build/hnsw_build"), "--input", str(base_path),
                           "--dim", "128", "--M", str(self.M), "--ef-construction", "200",
                           "--seed", "42", "--output", str(index)]
                run_logged(command, self.campaign / f"build{size}.log", None)
                header = read_index_header(index)
                if header["version"] != 1 or header["dim"] != 128 or header["M"] != self.M:
                    raise ValueError(f"index header mismatch at N={size}: {header}")
                if header["node_count"] != size or header["offsets_begin"] != HEADER_BYTES:
                    raise ValueError(f"index node count/layout mismatch at N={size}: {header}")
                gate = subprocess.run([str(ROOT / "build/check_prefix_index"), "--index", str(index),
                                       "--gs", ",".join(map(str, GATE_GRANULARITIES))],
                                      capture_output=True, text=True)
                if gate.returncode or "mismatches=0" not in gate.stdout:
                    raise ValueError(f"granularity gate failed at N={size}: {gate.stdout}{gate.stderr}")
                gt, checked = exact_gt(base[:size], queries)
                gt.tofile(self.source / f"gt{size}.u32")
                gt[:20].tofile(self.source / f"pilot_gt{size}.u32")
                checked["index_header"] = header
                checked["gate"] = gate.stdout.strip().splitlines()[-1]
                names = (f"base{size}.fvecs", f"index{size}.bin", f"gt{size}.u32",
                         f"pilot_gt{size}.u32")
                saved = dict(identity=self.identity,
                             hashes={name: digest(self.source / name) for name in names},
                             gt_checks=checked, build_command=command)
                publish(marker, saved)
            gt = np.fromfile(self.source / f"gt{size}.u32", dtype="<u4").reshape(1000, 10)
            if (self.source / f"gt{size}.u32").stat().st_size != 40000 or np.any(gt >= size):
                raise ValueError(f"invalid GT at N={size}")
            if (self.source / f"pilot_gt{size}.u32").read_bytes() != gt[:20].tobytes():
                raise ValueError(f"pilot GT mismatch at N={size}")
            reference_gt = {10000: (REFERENCE_10K / "gt10000.u32", provenance["gt_10k_sha256"]),
                            1000000: (REFERENCE_1M / "gt1000000.u32", provenance["gt_1m_sha256"])}.get(size)
            if reference_gt is not None:
                path, sha = reference_gt
                if digest(path) != sha:
                    raise ValueError(f"reference GT changed at N={size}")
                if not np.array_equal(gt, np.fromfile(path, dtype="<u4").reshape(1000, 10)):
                    raise ValueError(f"recomputed GT differs from archived M=16 GT at N={size}")
            checks[str(size)] = saved["gt_checks"]
            print(f"{now()} prepared N={size} M={self.M} G={self.GRANULARITY} "
                  f"header/gate/GT verified", flush=True)

        names = ["queries.fvecs", "pilot.fvecs"] + [
            f"{prefix}{size}.{extension}" for size in self.sizes
            for prefix, extension in (("base", "fvecs"), ("index", "bin"), ("gt", "u32"),
                                      ("pilot_gt", "u32"))]
        self.inputs = {name: digest(self.source / name) for name in names}
        manifest = dict(identity=self.identity, data=str(self.source), inputs=self.inputs,
                        input_paths={name: str(self.source / name) for name in names},
                        gt_checks=checks, python=sys.version.split()[0], numpy=np.__version__,
                        memory=Path("/proc/meminfo").read_text(),
                        disk_free_bytes=shutil.disk_usage(self.campaign).free)
        manifest_path = self.campaign / "manifest.json"
        if manifest_path.exists():
            previous = json.loads(manifest_path.read_text())
            if previous["inputs"] != self.inputs or previous["identity"] != self.identity:
                raise ValueError("resume inputs/identity changed")
        else:
            publish(manifest_path, manifest)
        print(f"{now()} inputs locked: {len(self.inputs)} files, base sha256 "
              f"{provenance['base_sha256'][:16]}", flush=True)


def control(campaign, sizes):
    if campaign.parent != OUTPUT:
        raise ValueError("campaign must reside under the M=32 output root")
    campaign.mkdir(parents=True, exist_ok=True)
    lock = (campaign / "controller.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    STATUS_ROOT.mkdir(parents=True, exist_ok=True)
    serial = (STATUS_ROOT / "lock").open("a")
    try:
        fcntl.flock(serial, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise RuntimeError(f"another campaign holds {STATUS_ROOT/'lock'}; single-host serial required")
    batch = ThresholdM32(campaign, sizes)
    batch.update()
    publish(campaign / "controller.json", dict(process_identity(os.getpid()), started_at=now(),
                                               command=[sys.executable, *sys.argv]))
    monitor = subprocess.Popen([sys.executable, __file__, "--heartbeat", str(campaign),
                                "--parent", str(os.getpid())], stdin=subprocess.DEVNULL)

    def interrupt(signum, frame):
        raise InterruptedError(f"signal {signum}")

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    code, reason = 0, f"N={sizes} M=32 G=32 threshold scan completed"
    try:
        batch.scan()
        (campaign / "SCAN_FAILED.json").unlink(missing_ok=True)
        publish(campaign / "SCAN_DONE.json", dict(exit_code=0, scope=list(sizes), protocol=PROTOCOL,
                                                  finished_at=now()))
        publish(STATUS_ROOT / "m32_threshold_done.json",
                dict(campaign=str(campaign), protocol=PROTOCOL, scope=list(sizes), finished_at=now()))
    except BaseException as error:
        code, reason = 1, repr(error)
        batch.update(state="interrupted" if isinstance(error, InterruptedError) else "failed",
                     error=reason)
        publish(campaign / "SCAN_FAILED.json", dict(exit_code=code, reason=reason, finished_at=now()))
        raise
    finally:
        monitor.terminate()
        monitor.wait()
        publish(campaign / "exit.json", dict(exit_code=code, reason=reason, finished_at=now()))
        serial.close()
        lock.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--campaign", type=Path)
    parser.add_argument("--heartbeat", type=Path)
    parser.add_argument("--parent", type=int)
    parser.add_argument("--sizes", type=int, nargs="+", choices=SIZES, default=list(SIZES))
    args = parser.parse_args()
    sizes = tuple(sorted(set(args.sizes)))
    if args.heartbeat:
        heartbeat(args.heartbeat, args.parent)
    elif args.launch:
        campaign = (args.campaign or OUTPUT / ("campaign_" +
                    datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" +
                    digest(__file__)[:12] + "_M32_g32_" + "_".join(f"n{size}" for size in sizes))).resolve()
        if campaign.parent != OUTPUT:
            raise ValueError("campaign must reside under the M=32 output root")
        campaign.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(campaign).free < 10 * 1024 ** 3:
            raise RuntimeError("less than 10 GiB free disk space")
        with (campaign / "controller.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (campaign / "controller.log").open("a") as stream:
            process = subprocess.Popen(
                ["setsid", "nohup", sys.executable, str(Path(__file__).resolve()), "--campaign",
                 str(campaign), "--sizes", *map(str, sizes)],
                stdin=subprocess.DEVNULL, stdout=stream, stderr=stream, start_new_session=True)
        for _ in range(400):
            marker = campaign / "controller.json"
            if marker.exists():
                record = json.loads(marker.read_text())
                try:
                    fields = Path(f"/proc/{record['pid']}/stat").read_text().rsplit(")", 1)[1].split()
                except FileNotFoundError:
                    raise RuntimeError(f"controller exited during startup; see {campaign/'controller.log'}")
                if fields[0] != "Z" and str(record["starttime"]) == fields[19]:
                    print(json.dumps(dict(campaign=str(campaign), pid=record["pid"], protocol=PROTOCOL,
                                          sizes=list(sizes), M=32, granularity=32,
                                          log=str(campaign / "controller.log"),
                                          status=str(campaign / "status.json"),
                                          message="Background threshold scan started; per-point ETA after pilot calibration."),
                                     indent=2))
                    return 0
            time.sleep(0.05)
        raise RuntimeError("controller startup not confirmed")
    elif args.campaign:
        control(args.campaign.resolve(), sizes)
    else:
        parser.error("use --launch or --campaign")
    return 0


if __name__ == "__main__":
    sys.exit(main())
