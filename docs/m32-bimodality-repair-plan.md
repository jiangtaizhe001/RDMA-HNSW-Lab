# 双峰数据修复计划（NUMA 绑核重跑）

状态：**已完成（2026-12-03 10:56 UTC，总 24.4 h，0 失败）**。起因：`docs/m32-full-campaign-report.md` §12 的诊断实验证明，
19–22 % 的双峰不是策略或调频，而是服务端/客户端被调度到**非网卡本地 NUMA 节点**：
`mlx5_0` 的 `local_cpulist=0-17,36-53`（node 0），而 `experiment_harness.py` 从未绑定 CPU。
2×2 交叉（SIFT 1M、ef 42、cache 1 000）：s0c0 3 601 µs、s0c1 4 232 µs（+17.5 %）、
s1c0 3 725 µs（+3.5 %）、s1c1 4 350 µs（+20.8 %）；两组采样频率同为 1 116–1 163 MHz。

## 1. 目标与不变量

1. 给 harness 增加**可选** CPU 绑核：服务端与客户端都绑定到网卡本地 CPU 集，
   启动后回读 `sched_getaffinity` 断言生效，并写入每次运行的 `meta.json`。
2. 用绑核**重跑**被 `state_split.csv` 标记的 12 个格，产出新活动 `*_pinned`。
3. 原活动、原索引、原校准文件一律**不修改、不覆盖**；报告对受影响格改用 pinned 结果，
   并显式标注来源。
4. 绑核开关默认 `off`，M=16 历史活动与既有 M=32 活动身份不变（`RunSpec.key()` 仅在设置
   绑核时才加入该字段）。

## 2. 代码改动

| 文件 | 改动 |
| --- | --- |
| `scripts/experiment_harness.py` | `Server(..., cpus=None)`：spawn 后 `sched_setaffinity` 并回读；`RunSpec.cpus` 参与 `key()`（未设置时不参与）；`run_driver` 用 `preexec_fn` 绑定客户端，`meta.json` 记录请求集与实际集 |
| `scripts/run_real_rdma_campaign.py` | 新增 `--pin-cpus off|auto|<list>`；`auto` 从 `/sys/class/infiniband/<dev>/device/local_cpulist` 解析；`identity`/`manifest.json`/`status.json` 记录；`run_server` 与 `make_spec` 传递 |
| `scripts/probe_m32_bimodality.py` | 增加 `--campaign-like` 冒烟：用 campaign 路径（含 pin）跑 1 次，回读 affinity |
| `scripts/run_m32_pinned_repair.sh` | 新建：串行跑 10 个修复活动，`.done` 标记、全局锁、无墙钟上限、失败即停 |
| `scripts/summarize_m32_campaigns.py` | 新增 `REPAIR` 映射：受影响格用 pinned 活动替换，报告中标注 `*_pinned` |

## 3. 受影响格与修复活动

12 个格（`analysis/state_split.csv` 的 `state_dominated=True`）。按"整格全配置重跑"处理，
保证同格内仍是同一批配置与重复数：

| # | 原活动 / 格 | 修复活动（新目录） | 配置/重复 | 估计 |
| --- | --- | --- | --- | --- |
| 1 | `sift_n100000_M32_static_c1000` / 0.99 | `sift_n100000_M32_static_q99_c1000_pinned` | 7×5 | 0.9 h |
| 2 | `sift_n100000_M32_static_c100000` / 0.95 | `sift_n100000_M32_static_c100000_q95_pinned` | 7×3 | 0.5 h |
| 3 | `sift_n1000000_M32_static_c1000` / 0.95 | `sift_n1000000_M32_static_q95_c1000_pinned` | 7×5 | 1.1 h |
| 4 | `gist_n100000_M32_static_c1000` / 0.95+0.99 | `gist_n100000_M32_static_c1000_pinned` | 7×2×5 | 5.1 h |
| 5 | `gist_n1000000_M32_static_c100000` / 0.95 | `gist_n1000000_M32_static_c100000_q95_pinned` | 7×3 | 2.7 h |
| 6 | `gist_n1000000_M32_static_q99_c1000` / 0.99 | `gist_n1000000_M32_static_q99_c1000_pinned` | 3×3 | 4.4 h |
| 7 | `sift_n100000_M32_capacity` / c10000 | `sift_n100000_M32_capacity_c10000_pinned` | 7×5 | 0.8 h |
| 8 | `sift_n1000000_M32_mixed` / upsert 0.3 | `sift_n1000000_M32_mixed_upsert03_pinned` | 4×3 | 2.9 h |
| 9 | `sift_n100000_M32_mixed_s2` / erase 0.1、0.3 | `sift_n100000_M32_mixed_s2_erase_pinned` | 7×2×5 | 2.9 h |
| 10 | `sift_n100000_M32_mixed_s2` / upsert 0.3 | `sift_n100000_M32_mixed_s2_upsert03_pinned` | 7×5 | 1.4 h |

成本依据是原活动的实测耗时（如 GIST 100K/c1000 264 s/轮、GIST 1M/0.99 1 764 s/轮、
SIFT 1M 混合 869 s/轮）。合计 **≈22.6 h**，加分析与重绘约 23 h。

## 4. 执行顺序

1. 改代码 → 单元级验证：`RunSpec.key()` 在未设 `cpus` 时与历史一致（对一条既有活动的
   `completed.json` 重算 key 比对）。
2. 绑核冒烟：1M/ef42，`--pin-cpus auto` 跑 2 次，要求 affinity 落在 0-17,36-53 且延迟
   3.6 ms 档；同时跑 2 次 free，确认仍可复现分档。
3. `setsid nohup bash scripts/run_m32_pinned_repair.sh` 后台串行执行 10 个活动（无墙钟上限）。
4. 每个活动后自动 `analyze_real_rdma.py`；全部完成后重跑报告生成器。
5. 验收：10 个 pinned 活动的 `state_split.csv` 无 `state_dominated=True`，且同格
   G/B 比值方向与原结论一致或差异可解释（绑核只改延迟水平，不改读次数与字节）。

## 5. 验收门

- 每次 pinned 运行的 `meta.json` 里 `cpus` 与 `affinity` 均为 node 0 子集；若不同，该轮作废并重跑。
- pinned 活动 `analysis/state_split.csv` 全为 `state_dominated=False`；若某格仍分裂，
  记录为"绑核未消除，另有原因"，不强行并入结论。
- 报告只替换受影响格的数据，未受影响格保持原样；每张替换表标注 `pinned` 来源与运行日期。
- 不删除、不覆盖任何原始活动与 `summary_all.md` 历史行。

## 6. 回滚

全部写入新目录 `out/real_data_rdma/*_pinned/` 与新标记 `status/m32_repair_pinned.done`；
删除这些目录即可回到修复前状态，报告由 `scripts/summarize_m32_campaigns.py` 的
`REPAIR` 映射控制是否引用 pinned 数据。

## 7. 执行结果（2026-12-03）

10 个活动全部完成，0 failed / 0 pending；**每个活动的 100 % 运行都带 `meta.cpus`**，
且 `state_split.csv` 全部为空（分析器只在检出双峰时才写行）——即 12 个格全部恢复单档。

| 活动 | 运行数 | 双峰行 | 活动 | 运行数 | 双峰行 |
| --- | --- | --- | --- | --- | --- |
| sift 100K static q99 c1000 | 42 | 0 | gist 100K static c1000 | 84 | 0 |
| sift 100K static c100000 q95 | 28 | 0 | gist 1M static c100000 q95 | 28 | 0 |
| sift 1M static q95 c1000 | 42 | 0 | gist 1M static q99 c1000 | 12 | 0 |
| sift 100K capacity c10000 | 42 | 0 | sift 1M mixed upsert0.3 | 16 | 0 |
| sift 100K mixed s2 erase | 77 | 0 | sift 100K mixed s2 upsert0.3 | 42 | 0 |

效果示例（同一配置、同一预算、只改放置）：SIFT 100K/0.99/c1000 的 B1 从原慢档
4 5xx µs 降到 3 573 µs，B3 3 679 µs；SIFT 1M/0.95/c1000 的 G32/B3 从 −15.4 %
（双峰伪值）回到 −2.0 % [CI 不含 1]。报告 §4.1 中这些格已换成 pinned 数据并标 †。
