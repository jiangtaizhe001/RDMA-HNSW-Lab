#!/usr/bin/env bash
# Repair the 12 bimodal cells by re-running them with CPU/NUMA pinning.
#
# Cause (docs/m32-bimodality-repair-plan.md): the harness never pinned server or
# client, so runs landed on either socket. The NIC is local to node 0
# (`local_cpulist=0-17,36-53`); a remote client costs ~17.5% latency, a remote
# server ~3.5%. Every campaign here passes `--pin-cpus auto`, which resolves the
# HCA-local CPU list and asserts both processes' affinity.
#
# New campaign names (`*_pinned`) keep every original artefact untouched. Steps
# are idempotent (`status/*.done`), strictly serial (global flock) and have no
# wall-clock cap (`--run-timeout-s 0`).
set -uo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"; cd "$root"
out="$root/out/real_data_rdma"
logs="$out/logs_m32"
status="$out/status"
mkdir -p "$logs" "$status"
PY="${PY:-python3}"
REPS="${REPS:-5}"

say() { echo "[$(date -Is)] $*"; }
die() { say "ABORT: $*"; exit 1; }

exec 9>"$status/lock"
flock -n 9 || die "another campaign holds $status/lock"

step() {
  local name="$1"; shift
  if [[ -f "$status/$name.done" ]]; then say "skip $name (done)"; return 0; fi
  say "START $name"
  local started; started=$(date +%s)
  "$@" >>"$logs/$name.log" 2>&1
  local rc=$?
  if [[ $rc -eq 0 ]]; then
    echo "ok seconds=$(( $(date +%s) - started )) $(date -Is)" >"$status/$name.done"
    rm -f "$status/$name.failed"; say "DONE $name"; return 0
  fi
  echo "failed rc=$rc seconds=$(( $(date +%s) - started )) $(date -Is)" >"$status/$name.failed"
  say "FAILED $name rc=$rc (see $logs/$name.log)"
  return "$rc"
}
must() { step "$@" || die "step '$1' failed"; }

campaign() { # name ds n index [extra...]
  local name=$1 ds=$2 n=$3 idx=$4; shift 4
  local port=18515; [[ $ds == gist ]] && port=18525
  must "$name" "$PY" scripts/run_real_rdma_campaign.py \
    --campaign "$name" --dataset "$ds" --n "$n" --index "$idx" \
    --timing-queries "data/real/$ds/${ds}_query_timing.fvecs" \
    --quality-queries "data/real/$ds/${ds}_query_quality.fvecs" \
    --quality-gt "data/real/$ds/${ds}_gt_n${n}_quality_k10.u32" \
    --port "$port" --pin-cpus auto --min-seconds 60 --window-margin 1.15 \
    --run-timeout-s 0 "$@"
  step "analyze_$name" "$PY" scripts/analyze_real_rdma.py "$out/$name"
}

SIFT100K=data/real/sift/index_n100000_M32_seed42.bin
SIFT1M=data/real/sift/index_n1000000_M32_seed42.bin
GIST100K=data/real/gist/index_n100000_M32_seed42.bin
GIST1M=data/real/gist/index_n1000000_M32_seed42.bin
C7=B1,B2,B3,G16,G32,G48,G64
C4=B1,B3,G32,G48
UPD100K=data/real/sift/updates/sift_updates_n100000_k100.fvecs
UPD1M=data/real/sift/updates/sift_updates_n1000000_k100.fvecs

say "pinned repair start pid=$$ cpu_set=$(cat /sys/class/infiniband/mlx5_0/device/local_cpulist)"

campaign sift_n100000_M32_static_q99_c1000_pinned sift 100000 "$SIFT100K" \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json \
  --phases quality,static --targets 0.99 --configs "$C7" --reps "$REPS" \
  --cache 1000 --caches 1000

campaign sift_n100000_M32_static_c100000_q95_pinned sift 100000 "$SIFT100K" \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json \
  --phases quality,static --targets 0.95 --configs "$C7" --reps 3 \
  --cache 100000 --caches 100000

campaign sift_n1000000_M32_static_q95_c1000_pinned sift 1000000 "$SIFT1M" \
  --calibration out/real_data_rdma/sift/n1000000_M32/calibration_m32_q95q99.json \
  --phases quality,static --targets 0.95 --configs "$C7" --reps "$REPS" \
  --cache 1000 --caches 1000

campaign gist_n100000_M32_static_c1000_pinned gist 100000 "$GIST100K" \
  --calibration out/real_data_rdma/gist/n100000_M32/calibration_m32_q95q99.json \
  --phases quality,static --targets 0.95,0.99 --configs "$C7" --reps "$REPS" \
  --cache 1000 --caches 1000

campaign gist_n1000000_M32_static_c100000_q95_pinned gist 1000000 "$GIST1M" \
  --calibration out/real_data_rdma/gist/n1000000_M32/calibration_m32_q95q99.json \
  --phases quality,static --targets 0.95 --configs "$C7" --reps 3 \
  --cache 100000 --caches 100000

campaign gist_n1000000_M32_static_q99_c1000_pinned gist 1000000 "$GIST1M" \
  --calibration out/real_data_rdma/gist/n1000000_M32/calibration_m32_q95q99.json \
  --phases quality,static --targets 0.99 --configs B1,B3,G48 --reps 3 \
  --cache 1000 --caches 1000

campaign sift_n100000_M32_capacity_c10000_pinned sift 100000 "$SIFT100K" \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json \
  --phases quality,capacity --targets 0.95 --configs "$C7" --reps "$REPS" \
  --cache 10000 --caches 10000

campaign sift_n1000000_M32_mixed_upsert03_pinned sift 1000000 "$SIFT1M" \
  --calibration out/real_data_rdma/sift/n1000000_M32/calibration_m32_q95q99.json \
  --phases quality,mixed --targets 0.95 --configs "$C4" --reps 3 --cache 1000 \
  --updates "$UPD1M" --updates-count 100 --mix-ops upsert --mix-ratios 0.3

campaign sift_n100000_M32_mixed_s2_erase_pinned sift 100000 "$SIFT100K" \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json \
  --phases quality,mixed --targets 0.95 --configs "$C7" --reps "$REPS" --cache 1000 \
  --updates "$UPD100K" --updates-count 100 --mix-ops erase --mix-ratios 0.1,0.3

campaign sift_n100000_M32_mixed_s2_upsert03_pinned sift 100000 "$SIFT100K" \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json \
  --phases quality,mixed --targets 0.95 --configs "$C7" --reps "$REPS" --cache 1000 \
  --updates "$UPD100K" --updates-count 100 --mix-ops upsert --mix-ratios 0.3

echo "ok $(date -Is)" >"$status/m32_repair_pinned.done"
say "pinned repair complete"
