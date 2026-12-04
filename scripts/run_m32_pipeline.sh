#!/usr/bin/env bash
# M=32 full campaign pipeline (docs/m32-full-campaign-plan.md).
#
#   A  资产准备：复用已验证的 SIFT M32 索引，新建 GIST M32 索引，头/容量/哈希门禁
#   B2 真实数据预算校准：SIFT 0.99 新测并与已有 0.95 合并；GIST 0.95+0.99(0.992 缓冲)
#   C  真实静态矩阵（cache 1000 -> cache 100000 -> capacity）
#   D  粒度阶梯（SIFT 100K 主，GIST 100K 辅）
#   E  混合（100K 5 次 / 1M 3 次 / 会话 2）+ 检查点质量
#   F  并发（1/2/4/8 客户端）
#   G  构图种子 43/44（SIFT 1M）
#
# 协议约束：严格串行（全局 flock）、每步幂等（`out/real_data_rdma/status/*.done`）、
# 失败即停（`must`）、**任何步骤都不设墙钟上限**（`--run-timeout-s 0`，无 timeout 命令）。
# 所有已有资产先做哈希身份校验再复用，绝不覆盖历史产物。
set -uo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"; cd "$root"
out="$root/out/real_data_rdma"
logs="$out/logs_m32"
status="$out/status"
mkdir -p "$logs" "$status"
PY="${PY:-python3}"
REPS="${REPS:-5}"
UPDATES="${UPDATES:-100}"
SMOKE="${SMOKE:-1}"

say() { echo "[$(date -Is)] $*"; }
die() { say "ABORT: $*"; exit 1; }

# Single-host serial gate, shared with the M=16 pipelines and the B1 scan.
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
    rm -f "$status/$name.failed"
    say "DONE $name"
    return 0
  fi
  echo "failed rc=$rc seconds=$(( $(date +%s) - started )) $(date -Is)" >"$status/$name.failed"
  say "FAILED $name rc=$rc (see $logs/$name.log)"
  return "$rc"
}

must() { step "$@" || die "step '$1' failed"; }

completed_runs() { find "$1/runs" -name completed.json 2>/dev/null | wc -l; }

# ---------------------------------------------------------------- helpers ---
verify_header() { # idx n dim
  PYTHONPATH=scripts "$PY" - "$1" "$2" "$3" <<'PY'
import json, sys
from run_prefix_threshold_m32 import read_index_header
idx, n, dim = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
header = read_index_header(idx)
assert header["M"] == 32, header
assert header["dim"] == dim, header
assert header["node_count"] == n, header
assert header["offsets_begin"] == 64, header
print(json.dumps(header))
PY
}

build_index_impl() { # ds n seed
  local ds=$1 n=$2 seed=$3
  local dim=128; [[ $ds == gist ]] && dim=960
  local base="data/real/$ds/${ds}_base_n${n}.fvecs"
  local idx="data/real/$ds/index_n${n}_M32_seed${seed}.bin"
  [[ -f $base ]] || { echo "missing base vectors: $base"; return 1; }
  if [[ -f $idx ]]; then
    echo "reuse existing index $idx (header/gate re-verified, not rebuilt)"
  else
    build/hnsw_build --input "$base" --dim "$dim" --M 32 --ef-construction 200 \
      --seed "$seed" --output "$idx" || return 1
  fi
  verify_header "$idx" "$n" "$dim" || return 1
  local gate
  gate=$(build/check_prefix_index --index "$idx" --gs 1,2,4,8,16,32,48,64) || return 1
  echo "$gate"
  [[ $gate == *mismatches=0* ]] || { echo "granularity gate failed"; return 1; }
  PYTHONPATH=scripts "$PY" - "$idx" "$status/m32_index_${ds}_n${n}_seed${seed}.json" <<'PY'
import hashlib, json, sys
from pathlib import Path
from run_prefix_threshold_m32 import read_index_header
idx, path = Path(sys.argv[1]), Path(sys.argv[2])
with idx.open("rb") as stream:
    sha = hashlib.file_digest(stream, "sha256").hexdigest()
path.write_text(json.dumps(dict(index=str(idx), sha256=sha,
                                header=read_index_header(idx)), indent=1) + "\n")
print(f"sha256={sha}")
PY
}

calibrate() { # ds n targets outdir [index]
  local ds=$1 n=$2 targets=$3 outdir=$4
  local idx=${5:-data/real/$ds/index_n${n}_M32_seed42.bin}
  "$PY" scripts/calibrate_recall_budget.py \
    --dataset "$ds" --n "$n" --index "$idx" \
    --queries "data/real/$ds/${ds}_query_calibration.fvecs" \
    --gt "data/real/$ds/${ds}_gt_n${n}_calibration_k10.u32" \
    --quality-queries "data/real/$ds/${ds}_query_quality.fvecs" \
    --quality-gt "data/real/$ds/${ds}_gt_n${n}_quality_k10.u32" \
    --targets "$targets" --transport mmap --cache-capacity 100000 --out "$outdir"
}

merge() { "$PY" scripts/merge_m32_calibration.py "$@"; }

best_calibration() { # dir -> calibration_topup.json when the ladder ran, else calibration.json
  if [[ -f "$1/calibration_topup.json" ]]; then echo "$1/calibration_topup.json";
  else echo "$1/calibration.json"; fi
}

topup_if_needed() { # ds n dir targets [index]
  local ds=$1 n=$2 dir=$3 targets=$4
  local idx=${5:-data/real/$ds/index_n${n}_M32_seed42.bin}
  local cal="$dir/calibration.json"
  [[ -f $cal ]] || { echo "missing calibration: $cal"; return 1; }
  local miss
  miss=$(PYTHONPATH=scripts "$PY" - "$cal" "$targets" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
missing = []
for token in sys.argv[2].split(","):
    entry = data["targets"].get(f"{float(token):.2f}") or {}
    recall = (entry.get("quality") or {}).get("recall")
    if recall is None or recall < float(token):
        missing.append(token)
print(",".join(missing))
PY
) || return 1
  if [[ -z $miss ]]; then echo "quality split passes for targets $targets; no top-up"; return 0; fi
  echo "quality split misses on $miss; running the pre-registered ladder (eval split reused)"
  "$PY" scripts/calibrate_recall_budget.py --dataset "$ds" --n "$n" --index "$idx" \
    --queries "data/real/$ds/${ds}_query_calibration.fvecs" \
    --gt "data/real/$ds/${ds}_gt_n${n}_calibration_k10.u32" \
    --quality-queries "data/real/$ds/${ds}_query_quality.fvecs" \
    --quality-gt "data/real/$ds/${ds}_gt_n${n}_quality_k10.u32" \
    --targets "$miss" --transport mmap --cache-capacity 100000 --out "$dir" --top-up \
    --calibration "$cal" --topup-out "$dir/calibration_topup.json"
}

calibration_file() { # ds n -> verified combined calibration json
  local ds=$1 n=$2
  echo "$out/$ds/n${n}_M32/calibration_m32_q95q99.json"
}

campaign() { # name ds n index [extra args...]
  local name=$1 ds=$2 n=$3 idx=$4; shift 4
  local port=18515; [[ $ds == gist ]] && port=18525
  local dir="$out/$name"
  must "$name" "$PY" scripts/run_real_rdma_campaign.py \
    --campaign "$name" --dataset "$ds" --n "$n" --index "$idx" \
    --timing-queries "data/real/$ds/${ds}_query_timing.fvecs" \
    --quality-queries "data/real/$ds/${ds}_query_quality.fvecs" \
    --quality-gt "data/real/$ds/${ds}_gt_n${n}_quality_k10.u32" \
    --port "$port" --min-seconds 60 --window-margin 1.15 --run-timeout-s 0 "$@"
  echo "completed_runs=$(completed_runs "$dir")" >"$status/$name.count"
  step "analyze_$name" "$PY" scripts/analyze_real_rdma.py "$dir"
}

say "m32 pipeline start pid=$$ root=$root"

# ============================================================ A 资产准备 ===
if [[ $SMOKE == 1 ]]; then
  must m32_smoke_index_gist_n10000 build_index_impl gist 10000 42
  must m32_smoke_calibrate_gist_n10000 calibrate gist 10000 0.95 "$out/gist/n10000_M32"
  campaign gist_n10000_M32_smoke gist 10000 data/real/gist/index_n10000_M32_seed42.bin \
    --calibration "$out/gist/n10000_M32/calibration.json" --phases quality,static \
    --targets 0.95 --configs B1,B3,G32,G48 --reps 1 --cache 1000 --caches 1000
fi

must m32_index_sift_n100000 build_index_impl sift 100000 42
must m32_index_sift_n1000000 build_index_impl sift 1000000 42
must m32_index_gist_n100000 build_index_impl gist 100000 42
must m32_index_gist_n1000000 build_index_impl gist 1000000 42

SIFT100K=data/real/sift/index_n100000_M32_seed42.bin
SIFT1M=data/real/sift/index_n1000000_M32_seed42.bin
GIST100K=data/real/gist/index_n100000_M32_seed42.bin
GIST1M=data/real/gist/index_n1000000_M32_seed42.bin

# ====================================================== B2 预算校准 =======
# SIFT: 复用已验证的 0.95（100K: calibration.json R=29；1M: calibration_topup.json R=42），
# 只新测 0.99，再合并成 calibration_m32_q95q99.json（旧文件不动）。
if [[ ! -f "$out/sift/n100000_M32/q99/calibration.json" ]]; then
  must m32_calib_sift_n100000_q99 calibrate sift 100000 0.99 "$out/sift/n100000_M32/q99"
fi
must m32_topup_sift_n100000 topup_if_needed sift 100000 "$out/sift/n100000_M32/q99" 0.99
must m32_merge_sift_n100000 merge --index "$SIFT100K" \
  --out "$out/sift/n100000_M32/calibration_m32_q95q99.json" \
  --carry "0.95=$out/sift/n100000_M32/calibration.json" \
  --use "0.99=$(best_calibration "$out/sift/n100000_M32/q99")" \
  --note "0.95 reused from calibration.json (plan 6.2); 0.99 newly measured, top-up ladder applied only if its quality split missed"

if [[ ! -f "$out/sift/n1000000_M32/q99/calibration.json" ]]; then
  must m32_calib_sift_n1000000_q99 calibrate sift 1000000 0.99 "$out/sift/n1000000_M32/q99"
fi
must m32_topup_sift_n1000000 topup_if_needed sift 1000000 "$out/sift/n1000000_M32/q99" 0.99
must m32_merge_sift_n1000000 merge --index "$SIFT1M" \
  --out "$out/sift/n1000000_M32/calibration_m32_q95q99.json" \
  --carry "0.95=$out/sift/n1000000_M32/calibration_topup.json" \
  --use "0.99=$(best_calibration "$out/sift/n1000000_M32/q99")" \
  --note "0.95 reused from calibration_topup.json (R=42, passed both splits); 0.99 newly measured, top-up ladder applied only if its quality split missed"

# GIST: 无历史校准，两档新测；0.99 采用预注册缓冲规则（校准集 >=0.992），写入时映射为 0.99。
if [[ ! -f "$out/gist/n100000_M32/calibration.json" ]]; then
  must m32_calib_gist_n100000 calibrate gist 100000 0.95,0.992 "$out/gist/n100000_M32"
fi
must m32_topup_gist_n100000 topup_if_needed gist 100000 "$out/gist/n100000_M32" 0.95,0.992
must m32_merge_gist_n100000 merge --index "$GIST100K" \
  --out "$out/gist/n100000_M32/calibration_m32_q95q99.json" \
  --use "0.95=$(best_calibration "$out/gist/n100000_M32")" \
  --use "0.99=$(best_calibration "$out/gist/n100000_M32"):0.992" \
  --note "GIST 0.99 uses the pre-registered 0.992 buffer rule (quality split only 250 queries)"

if [[ ! -f "$out/gist/n1000000_M32/calibration.json" ]]; then
  must m32_calib_gist_n1000000 calibrate gist 1000000 0.95,0.992 "$out/gist/n1000000_M32"
fi
must m32_topup_gist_n1000000 topup_if_needed gist 1000000 "$out/gist/n1000000_M32" 0.95,0.992
must m32_merge_gist_n1000000 merge --index "$GIST1M" \
  --out "$out/gist/n1000000_M32/calibration_m32_q95q99.json" \
  --use "0.95=$(best_calibration "$out/gist/n1000000_M32")" \
  --use "0.99=$(best_calibration "$out/gist/n1000000_M32"):0.992" \
  --note "GIST 0.99 uses the pre-registered 0.992 buffer rule (quality split only 250 queries)"

# B 阶段出口：四个真实格都必须有 state=found 的 0.95 与 0.99 预算，否则不得进入 C。
for cell in "sift 100000" "sift 1000000" "gist 100000" "gist 1000000"; do
  set -- $cell
  merged=$(calibration_file "$1" "$2")
  [[ -f $merged ]] || die "missing merged calibration: $merged"
  PYTHONPATH=scripts "$PY" - "$merged" <<'PY'
import json, sys
path = sys.argv[1]
data = json.load(open(path))
for target in ("0.95", "0.99"):
    entry = data["targets"][target]
    assert entry["state"] == "found" and int(entry["R"]) > 0, (path, target, entry["state"])
    print(f"{path}: target {target} R={entry['R']} quality_recall="
          f"{(entry.get('quality') or {}).get('recall')}")
PY
  [[ $? -eq 0 ]] || die "calibration gate failed: $merged"
done

# ================================================== C 真实静态矩阵 =======
CONFIGS7=B1,B2,B3,G16,G32,G48,G64

campaign sift_n100000_M32_static_c1000 sift 100000 "$SIFT100K" \
  --calibration "$(calibration_file sift 100000)" --phases quality,static \
  --targets 0.95,0.99 --configs "$CONFIGS7" --reps "$REPS" --cache 1000 --caches 1000
campaign sift_n1000000_M32_static_c1000 sift 1000000 "$SIFT1M" \
  --calibration "$(calibration_file sift 1000000)" --phases quality,static \
  --targets 0.95,0.99 --configs "$CONFIGS7" --reps "$REPS" --cache 1000 --caches 1000
campaign gist_n100000_M32_static_c1000 gist 100000 "$GIST100K" \
  --calibration "$(calibration_file gist 100000)" --phases quality,static \
  --targets 0.95,0.99 --configs "$CONFIGS7" --reps "$REPS" --cache 1000 --caches 1000
# 预注册降级：GIST 1M/0.99 只跑 B1,B3,G48，3 次/格（风险 R2）。
campaign gist_n1000000_M32_static_c1000 gist 1000000 "$GIST1M" \
  --calibration "$(calibration_file gist 1000000)" --phases quality,static \
  --targets 0.95 --configs "$CONFIGS7" --reps "$REPS" --cache 1000 --caches 1000
campaign gist_n1000000_M32_static_q99_c1000 gist 1000000 "$GIST1M" \
  --calibration "$(calibration_file gist 1000000)" --phases quality,static \
  --targets 0.99 --configs B1,B3,G48 --reps 3 --cache 1000 --caches 1000

campaign sift_n100000_M32_static_c100000 sift 100000 "$SIFT100K" \
  --calibration "$(calibration_file sift 100000)" --phases quality,static \
  --targets 0.95,0.99 --configs "$CONFIGS7" --reps 3 --cache 100000 --caches 100000
campaign sift_n1000000_M32_static_c100000 sift 1000000 "$SIFT1M" \
  --calibration "$(calibration_file sift 1000000)" --phases quality,static \
  --targets 0.95,0.99 --configs "$CONFIGS7" --reps 3 --cache 100000 --caches 100000
campaign gist_n100000_M32_static_c100000 gist 100000 "$GIST100K" \
  --calibration "$(calibration_file gist 100000)" --phases quality,static \
  --targets 0.95,0.99 --configs "$CONFIGS7" --reps 3 --cache 100000 --caches 100000
campaign gist_n1000000_M32_static_c100000 gist 1000000 "$GIST1M" \
  --calibration "$(calibration_file gist 1000000)" --phases quality,static \
  --targets 0.95 --configs "$CONFIGS7" --reps 3 --cache 100000 --caches 100000

campaign sift_n100000_M32_capacity sift 100000 "$SIFT100K" \
  --calibration "$(calibration_file sift 100000)" --phases quality,capacity \
  --targets 0.95 --configs "$CONFIGS7" --reps "$REPS" --cache 1000 \
  --caches 1000,10000,100000,200000
campaign sift_n1000000_M32_capacity sift 1000000 "$SIFT1M" \
  --calibration "$(calibration_file sift 1000000)" --phases quality,capacity \
  --targets 0.95 --configs B1,B3,G32,G48 --reps "$REPS" --cache 1000000 --caches 1000000

# ====================================================== D 粒度阶梯 =======
LADDER=B3,G1,G2,G4,G8,G16,G32,G48,G64
campaign sift_n100000_M32_ladder sift 100000 "$SIFT100K" \
  --calibration "$(calibration_file sift 100000)" --phases quality,static \
  --targets 0.95,0.99 --configs "$LADDER" --reps "$REPS" --cache 1000 --caches 1000
campaign gist_n100000_M32_ladder gist 100000 "$GIST100K" \
  --calibration "$(calibration_file gist 100000)" --phases quality,static \
  --targets 0.95 --configs "$LADDER" --reps "$REPS" --cache 1000 --caches 1000

# ======================================================== E 混合实验 ======
UPD100K=data/real/sift/updates/sift_updates_n100000_k100.fvecs
UPD1M=data/real/sift/updates/sift_updates_n1000000_k100.fvecs

campaign sift_n100000_M32_mixed sift 100000 "$SIFT100K" \
  --calibration "$(calibration_file sift 100000)" --phases quality,mixed \
  --targets 0.95 --configs "$CONFIGS7" --reps "$REPS" --cache 1000 \
  --updates "$UPD100K" --updates-count "$UPDATES" --mix-ops erase,upsert \
  --mix-ratios 0.1,0.3,0.5
campaign sift_n1000000_M32_mixed sift 1000000 "$SIFT1M" \
  --calibration "$(calibration_file sift 1000000)" --phases quality,mixed \
  --targets 0.95 --configs B1,B3,G32,G48 --reps 3 --cache 1000 \
  --updates "$UPD1M" --updates-count "$UPDATES" --mix-ops erase,upsert \
  --mix-ratios 0.1,0.3,0.5
# 会话 2：与 100K 混合格完全相同的身份，在不同时段重跑一次（Q6/H9）。
campaign sift_n100000_M32_mixed_s2 sift 100000 "$SIFT100K" \
  --calibration "$(calibration_file sift 100000)" --phases quality,mixed \
  --targets 0.95 --configs "$CONFIGS7" --reps "$REPS" --cache 1000 \
  --updates "$UPD100K" --updates-count "$UPDATES" --mix-ops erase,upsert \
  --mix-ratios 0.1,0.3,0.5

campaign sift_n100000_M32_checkpoints sift 100000 "$SIFT100K" \
  --calibration "$(calibration_file sift 100000)" --phases quality,checkpoints \
  --targets 0.95 --configs "$CONFIGS7" --cache 1000 \
  --updates "$UPD100K" --updates-count "$UPDATES" \
  --checkpoint-counts 0,25,50,75,100 --checkpoint-reps 2 \
  --checkpoint-gt-dir data/real/sift/checkpoint_gt_n100000
campaign sift_n1000000_M32_checkpoints sift 1000000 "$SIFT1M" \
  --calibration "$(calibration_file sift 1000000)" --phases quality,checkpoints \
  --targets 0.95 --configs B1,B3,G32,G48 --cache 1000 \
  --updates "$UPD1M" --updates-count "$UPDATES" \
  --checkpoint-counts 0,50,100 --checkpoint-reps 2 \
  --checkpoint-gt-dir data/real/sift/checkpoint_gt_n1000000

# ======================================================== F 并发实验 ======
campaign sift_n100000_M32_concurrency sift 100000 "$SIFT100K" \
  --calibration "$(calibration_file sift 100000)" --phases quality,concurrency \
  --targets 0.95 --configs "$CONFIGS7" --clients 1,2,4,8 --reps "$REPS" --cache 1000
campaign sift_n1000000_M32_concurrency sift 1000000 "$SIFT1M" \
  --calibration "$(calibration_file sift 1000000)" --phases quality,concurrency \
  --targets 0.95 --configs "$CONFIGS7" --clients 1,2,4,8 --reps "$REPS" --cache 1000

# ================================================== G 构图种子稳健性 ======
for seed in 43 44; do
  idx="data/real/sift/index_n1000000_M32_seed${seed}.bin"
  must "m32_index_sift_n1000000_seed${seed}" build_index_impl sift 1000000 "$seed"
  if [[ ! -f "$out/sift/n1000000_M32_seed${seed}/calibration.json" ]]; then
    must "m32_calib_sift_n1000000_seed${seed}" calibrate sift 1000000 0.95 \
      "$out/sift/n1000000_M32_seed${seed}" "$idx"
  fi
  must "m32_topup_sift_n1000000_seed${seed}" topup_if_needed sift 1000000 \
    "$out/sift/n1000000_M32_seed${seed}" 0.95 "$idx"
  campaign "sift_n1000000_M32_seed${seed}" sift 1000000 "$idx" \
    --calibration "$(best_calibration "$out/sift/n1000000_M32_seed${seed}")" \
    --phases quality,static --targets 0.95 --configs B1,B3,G32,G48 \
    --reps "$REPS" --cache 1000 --caches 1000
done

# ============================================================ 收尾 ========
"$PY" scripts/summarize_real_rdma_campaigns.py >"$logs/m32_summary.log" 2>&1 || true
echo "ok $(date -Is)" >"$status/m32_pipeline.done"
say "m32 pipeline complete"
