# M=32 分级粒度可行性实验计划

状态：**计划（未执行）**。本文件定义协议、预注册假设与判定门；数据来自
[per-visit-overhead-report.md](per-visit-overhead-report.md) 与 2026-11-23 的补充测量。

## 1. 为什么要换 M

M=16 时"中间粒度折中"在几何上没有解，这不是实现问题。逐层统计（从偏移表精确解析）：

| | M=16（L0 cap 32） | M=32（L0 cap 64） |
| --- | --- | --- |
| L0 平均 degree | 19.75 | 25.32 |
| L0 degree ≤16 的比例 | **32.1 %** | 25.2 % |
| L0 degree ≤32 的比例 | 100 %（= cap，退化为全读） | **76.5 %** |
| L0 degree ≤48 的比例 | 100 % | **94.2 %** |
| 上层平均 degree（cap） | 12.40（16） | 16.47（32） |

即：M=16 只有 G=16（覆盖 32 %）与 G=32（= capacity）两个选项；M=32 才第一次出现
`典型 degree ≤ G < capacity` 的中间点（G=32/48）。

代价也已量出（1000 条质量查询，mmap）：

| | recall | p50 | transport ops/q |
| --- | --- | --- | --- |
| M=16 ef 36 | 0.9562 | 813 µs | 903 |
| M=32 ef 28 | 0.9480 | 764 µs | 927 |
| M=32 ef 32 | 0.9624 | 884 µs | 1 042 |

等 recall（≈0.956，M=32 约需 ef 30–31）时 M=32 只贵约 2 % 延迟、9 % 操作数，因此本实验
不是"用性能换实验空间"，而是近似等价的设置替换。

预期收益上限仍受 $\varphi$ 约束：M=32 上 $\varphi=\text{层读}/\text{传输读}=43/1156=3.7\%$，
比 M=16 的 5.1 % 更低，所以**不要预期超过 3 %**。

## 2. 研究问题

- **Q1** M=32 上 G=32/48 相对 B3 是否落在预注册区间（−2 % ~ −3 %）？
- **Q2** G=32/48 是否在 (邻居字节/查询, p50) 平面上成为相对 B1/B3 的非支配点？
- **Q3** 效应是否随缓存命中率变化（cache 1000 vs 100 000）？即机制是否只在 miss 高时有效？

## 3. 预注册假设与判定门

| 编号 | 假设 | 判定 |
| --- | --- | --- |
| H1 | 传输无关性：mmap 与 RDMA 的 `read_ops`/`requested_bytes`/`wasted_bytes`/`recall` 逐项相等 | 不成立则整轮作废 |
| H2 | cache 1000 下，G48 的额外 fallback ≤ 2 op/query（覆盖 94.2 %），G32 ≤ 8 op/query（覆盖 76.5 %） | 与实测 fallback 差 >2 倍需解释 |
| H3 | 相对 B3 的收益上限 = $(1-\text{hit})\times\text{层读}\times\alpha/T \approx 2.8\%$ | 实测落在 −2 %~−3 % 且 CI 不含 1 → 支持 |
| H4 | G48 延迟与 B1 差距 <1 %，邻居字节为 B1 的 75 %；G32 为 50 % | 支持则"中间粒度折中"成立 |
| H5 | 若 G32/G48 的区间含 1 或方向为正 | 记为**负结果**：机制在本规模不可测，$\varphi$ 上限比预测更低。同样有效 |

## 4. 实验矩阵

| 项 | 值 |
| --- | --- |
| 数据/规模 | SIFT，100 000 条 base |
| 索引 | `data/real/sift/index_n100000_M32_seed42.bin`（M=32，ef_construction 200，seed 42，已构建） |
| 目标 | recall 0.95（重新校准，ef 约 30–31） |
| 配置 | `B1,B2,B3,G16,G32,G48` |
| 缓存容量 | **1000（5 次/格）** 与 100 000（3 次/格） |
| 传输 | `rdma`，本机 loopback `mlx5_0`，`--rdma-connection ib` |
| 窗口 | 冷 1000 + 预热 2000 + 计时 ≥60 s，`--window-margin 1.15` |
| 统计 | 相对 B3 的配对比值 + 10 000 次 bootstrap 95 % 区间；配置顺序按轮次轮转 |

保留 `B2` 作为"每次访问多一次往返"的锚点（它给出本格可达到的最坏情况），便于把
G 的位置放在 B1 与 B2 之间判断。

## 5. 校准

只在**校准划分**上选 ef，质量划分只做事后复核：

```bash
python3 scripts/calibrate_recall_budget.py --dataset sift --n 100000 \
  --index data/real/sift/index_n100000_M32_seed42.bin \
  --queries data/real/sift/sift_query_calibration.fvecs \
  --gt data/real/sift/sift_gt_n100000_calibration_k10.u32 \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n100000_quality_k10.u32 \
  --targets 0.95 --transport mmap \
  --out out/real_data_rdma/sift/n100000_M32/calibration.json
```

若质量划分不达标，按主报告口径**记录而不做 top-up**（top-up 会让 `eval_split_reused`
为真，本条与之区分）。

## 6. 统计与判据

- 效应量级只有 2–3 %，而 M=16 战役的噪声下限约 1 %；因此 cache 1000 用 5 次，
  并依赖配对（同一轮内比较）而非跨轮绝对延迟。
- 只比较同 M 内的比值。**M=32 与 M=16 的结果不得混入同一张表**，M=16 仍是主结论。

## 7. 产物

- `out/real_data_rdma/sift_n100000_m32_granularity/`（manifest、逐查询 CSV、analysis）
- `docs/m32-granularity-report.md`
- Pareto 图（bytes/query vs p50），脚本 `scripts/plot_granularity_pareto.py`（待写）
- 若 H4 成立：README 与主报告 §4.4 增加一句"在 M=32 上中间粒度首次成为非支配点（100K，
  cache 1000），但绝对收益 ≤3 %"

## 8. 成本

| 项 | 估计 |
| --- | --- |
| 构图 | 38 s（已完成） |
| 单轮计时 | ≈80 s（60 s × 1.15 + 预热） |
| runs | 6 配置 × 5 次（cache 1000）+ 6 配置 × 3 次（cache 100000）= 48 |
| 合计 | **≈70 min**（含每次重启服务端） |

## 9. 偏差与风险

| 编号 | 风险 | 处理 |
| --- | --- | --- |
| R1 | `cpu_governor=powersave`，M=16 的 1M 格出现过 12–19 % 双峰 | 同格内轮转顺序 + 配对 bootstrap；出现双峰按 §9 口径降级 |
| R2 | cache 1000 时 B3 冷启动占比大 | 保持既有协议（冷 1000 + 预热 2000），不缩短 |
| R3 | G 的上限受 capacity 约束（64） | 已验证 `check_prefix_index --gs …,48,64` 通过，mismatches=0 |
| R4 | 跨机未做 | 本实验只用 loopback，跨机另案（[cross-host-rdma-plan.md](cross-host-rdma-plan.md)） |

## 10. 复现

```bash
# 1) 校准（见 §5）
# 2) 主矩阵
python3 scripts/run_real_rdma_campaign.py \
  --campaign sift_n100000_m32_granularity --dataset sift --n 100000 \
  --index data/real/sift/index_n100000_M32_seed42.bin \
  --timing-queries data/real/sift/sift_query_timing.fvecs \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n100000_quality_k10.u32 \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration.json \
  --phases quality,static --targets 0.95 \
  --configs B1,B2,B3,G16,G32,G48 --reps 5 --caches 1000 --cache 1000 \
  --min-seconds 60 --window-margin 1.15

python3 scripts/run_real_rdma_campaign.py \
  --campaign sift_n100000_m32_granularity_c100000 --dataset sift --n 100000 \
  --index data/real/sift/index_n100000_M32_seed42.bin \
  --timing-queries data/real/sift/sift_query_timing.fvecs \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n100000_quality_k10.u32 \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration.json \
  --phases quality,static --targets 0.95 \
  --configs B1,B2,B3,G16,G32,G48 --reps 3 --caches 100000 --cache 100000 \
  --min-seconds 60 --window-margin 1.15

python3 scripts/analyze_real_rdma.py out/real_data_rdma/sift_n100000_m32_granularity
python3 scripts/analyze_real_rdma.py out/real_data_rdma/sift_n100000_m32_granularity_c100000
```
