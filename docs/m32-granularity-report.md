# M=32 分级粒度实验结果（SIFT 100K / 1M，0.95 档）

状态：完成。计划：[m32-granularity-plan.md](m32-granularity-plan.md)。全部运行 0 失败、0 短窗口：
100K 36 + 24 轮，1M 36 + 24 轮。前置测量：[per-visit-overhead-report.md](per-visit-overhead-report.md)。

## 1. 结论摘要

1. **M=32 上中间粒度第一次真正成立。** 1M、cache 1000：G48 比 B3 快 **2.5 %**
   （CI [0.963, 0.980]），邻居字节 9 439 B/q，**只有 B1 的 78 %**；G32 快 1.8 %、字节为 B1 的 63 %。
2. **G48 在 1M 上与 B1 的延迟不可区分**（0.975 vs 0.975，均值 3 587 µs vs 3 609 µs），
   但每查询少读 2.6 KB 邻居数据 —— 这是 M=16 全部矩阵中从未出现的形态。
3. **收益量级仍由 $\varphi$ 封顶**：G16 −1.0 %、G32 −1.8 %、G48 −2.5 %、B1 −2.5 %，
   与预注册的 −2 %~−3 % 一致，没有超过 3 % 的意外。
4. **几何条件是决定性的**。M=16 时 L0 只有 32 槽、G=16 覆盖 32.1 % 的层，下一档 G=32 等于
   capacity；M=32 时 G=32/48 覆盖 63.9 %/89.6 %（1M）与 76.5 %/94.2 %（100K）。
5. **fallback 预测与实测吻合**（1M：B3 +43.7、G48 +6.5、G32 +19.8、G16 +39.1 次/查询，
   模型预测 43.7/4.6/15.8/36.5）——机制完全按设计工作，只是盘子小。
6. **cache 的"大"要看覆盖率**：100K 上 cache 100 000 = 全部节点（命中 0.979），机制无空间；
   1M 上同样 100 000 条只覆盖 10 %（命中 0.327），效应依然在。

## 2. 协议

| 项 | 值 |
| --- | --- |
| 索引 | `index_n100000_M32_seed42.bin`（120 MB）、`index_n1000000_M32_seed42.bin`（1.33 GB），M=32、efC=200、seed 42 |
| 目标 | recall 0.95；100K ef 29，1M ef 42（top-up，见 §4） |
| 配置 | B1、B2、B3、G16、G32、G48 |
| 缓存 | 1 000（5 次/格）与 100 000（3 次/格） |
| 传输 | 真实 RDMA，本机 loopback `mlx5_0`（100 Gb IB），`--rdma-connection ib` |
| 窗口 | 冷 1 000 + 预热 2 000 + 计时 ≥60 s（余量 1.15）；100K 每轮 37 000 条，1M 每轮 23 000 条 |
| 统计 | 相对 B3 的配对比值 + 10 000 次 bootstrap 95 % 区间；同轮内比较 |
| 质量 | 四个格内所有配置 recall 逐位相同（100K 0.9522，1M 0.9525） |

## 3. 索引与度数分布

| | M=16 / 100K | **M=32 / 100K** | **M=32 / 1M** |
| --- | --- | --- | --- |
| L0 capacity | 32 | 64 | 64 |
| L0 avg degree | 19.75 | 25.32 | 29.44 |
| L0 ≤16 | 32.1 % | 25.2 % | 16.4 % |
| L0 ≤32 | 100 %（=cap） | 76.5 % | 63.9 % |
| L0 ≤48 | 100 % | 94.2 % | 89.6 % |
| 上层 avg（cap） | 12.40（16） | 16.47（32） | 19.83（32） |
| 平均 degree（驱动口径） | 19.05（1M） | 26.15 | — |
| 文件大小 | 94.8 MB / 1.084 GB | 120 MB | 1.33 GB |
| 等 recall 所需 ef | 36 / 60 | **29** | **42** |

`check_prefix_index --gs 1,2,4,8,16,32,48,64` → `mismatches=0`（两个 M=32 索引），
说明 G 超过 capacity 时饱和行为正确，代码中没有硬编码 32。

## 4. 校准

| 规模 | 校准结果 | 质量集 recall |
| --- | --- | --- |
| 100K | R=29（校准集 0.9500） | 0.9522 ✅ |
| 1M | R=41 → 质量集 0.9492 ✗；top-up 阶梯 41/42/43 后取 **R=42** | 0.9525 ✅ |

1M 的 top-up 写入 `out/real_data_rdma/sift/n1000000_M32/calibration_topup.json`，
标注 `eval_split_reused: true`，原始 `calibration.json` 未覆盖——与主报告 §4 口径一致。
1M/0.95 在 M=32 下只需 ef 42（M=16 为 60），同 recall 下更省。

## 5. 结果

### 5.1 SIFT 100K（ef 29）

| 配置 | READ/q | 邻居 B/q | 浪费率 | 命中 | p50 µs | mean µs | 均值比 vs B3 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| B1 | 36.00 | 8 464 | 0.544 | — | 2 028 | 1 999 | 0.970 [0.807, 0.975] |
| B2 | 72.00 | 3 857 | 0.000 | — | 2 090 | 2 062 | 1.000 [0.842, 1.016] |
| B3 | 64.09 | 3 857 | 0.000 | 0.220 | 2 089 | 2 059 | — |
| G16 | 59.06 | 4 168 | 0.075 | 0.220 | 2 091 | 2 062 | 0.999 [0.874, 1.006] |
| **G32** | 44.77 | 5 231 | 0.263 | 0.220 | 2 064 | 2 035 | **0.987 [0.891, 0.993]** |
| **G48** | 38.48 | 6 691 | 0.424 | 0.220 | 2 051 | 2 022 | **0.979 [0.880, 0.986]** |

该格存在前两轮的预热抬升（只影响需要读 header / 维护缓存的 5 个配置，B1 离散 1.0 %），
稳定态 r3–r5 的轮内比值：B1 0.970/0.973/0.975、G48 0.979/0.983/0.986、G32 0.987/0.993/0.990。
5 次的 bootstrap 区间因此偏宽，见 §7 D1。

### 5.2 SIFT 1M（ef 42）

| 配置 | READ/q | 邻居 B/q | 浪费率 | 命中 | p50 µs | mean µs | 均值比 vs B3 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| B1 | 50.58 | 12 053 | 0.466 | — | 3 691 | 3 609 | 0.975 [0.970, 0.992] |
| B2 | 100.16 | 6 436 | 0.000 | — | 3 749 | 3 667 | 0.995 [0.987, 1.007] |
| B3 | 94.31 | 6 436 | 0.000 | 0.136 | 3 764 | 3 684 | — |
| G16 | 89.68 | 6 661 | 0.034 | 0.136 | 3 727 | 3 646 | 0.990 [0.977, 0.997] |
| G32 | 70.38 | 7 616 | 0.155 | 0.136 | 3 692 | 3 608 | 0.982 [0.966, 0.986] |
| **G48** | 57.10 | 9 439 | 0.318 | 0.136 | **3 667** | **3 587** | **0.975 [0.963, 0.980]** |

该格没有状态分裂：各配置 5 轮的 p50 离散 0.9–2.0 %，轮内比值 5 轮同向
（G48：0.978/0.970/0.977/0.975/0.962）。

### 5.3 对照：cache 100 000

| 规模/配置 | READ/q | p50 µs | 均值比 vs B3 |
| --- | --- | --- | --- |
| 100K B3 | 36.77 | 2 040 | — |
| 100K G32 / G48 | 36.17 / 36.04 | 2 048 / 2 047 | 1.004 / 1.003 |
| 1M B3 | 84.64 | 3 804 | — |
| 1M G32 / G48 | 66.01 / 55.54 | 3 741 / 3 704 | 0.981 / 0.973 |

100K 的 cache 100 000 覆盖全部节点（命中 0.979）→ 差异被抹平；1M 同样 100 000 条只覆盖
10 %（命中 0.327）→ 效应保留。**决定机制有没有空间的是缓存覆盖率，不是缓存条数。**

## 6. Pareto 位置（1M，cache 1000）

| 配置 | 邻居 B/q | p50 µs | 相对 B1 字节 | 相对 B3 延迟 |
| --- | --- | --- | --- | --- |
| B3 | 6 436 | 3 764 | 53 % | — |
| G16 | 6 661 | 3 727 | 55 % | −1.0 % |
| **G32** | 7 616 | 3 692 | 63 % | −1.9 % |
| **G48** | 9 439 | 3 667 | 78 % | −2.6 % |
| B1 | 12 053 | 3 691 | 100 % | −2.0 % |

G32 与 G48 严格位于 B1 与 B3 之间且**都不被支配**；G48 与 B1 延迟相同而字节少 22 %，
是本轮唯一的"同延迟、更少流量"点。100K 上形态相同（G48 延迟 +1.1 %、字节为 B1 的 79 %）。

## 7. 假设核验与偏差登记

| 假设 | 结果 |
| --- | --- |
| H1 传输无关性 | 成立：四个格内所有配置 recall 逐位相同（0.9522 / 0.9525） |
| H2 fallback 覆盖 | 成立：1M 实测 +43.7/+6.5/+19.8/+39.1 vs 模型 +43.7/+4.6/+15.8/+36.5 |
| H3 收益量级 −2~−3 % | 成立：G48 −2.1 %（100K）/ −2.5 %（1M） |
| H4 中间粒度非支配 | 成立，且 1M 上 G48 与 B1 同延迟、字节少 22 % |
| H5 负结果 | 不成立 |

**偏差**

1. **D1 100K 主格的前两轮预热**：r1/r2 中 5 个"要读 header / 维护缓存"的配置抬升
   10–22 %，B1 平稳（离散 1.0 %）。r3–r5 三轮互差 ≤0.5 %。结论以稳定态为准；
   5 次 bootstrap 区间被拉宽，故 G32/G48 的下界（0.891/0.880）不可当作可信下界。
   **1M 格没有这个问题**（离散 ≤2.6 %）。
2. **D2 1M 的 top-up**：ef 41 → 42，质量集 recall 0.9492 → 0.9525，`eval_split_reused: true`。
3. **D3 与 M=16 结果不同表**：M=16（主报告 §4）仍是主结论；本报告只回答"几何条件放开后
   机制是否成立"。
4. **D4 未覆盖**：0.99 档、GIST、混合与并发、跨机。

## 8. 复现

```bash
# 建索引
./build/hnsw_build --input data/real/sift/sift_base_n100000.fvecs --dim 128 --M 32 \
  --ef-construction 200 --seed 42 --output data/real/sift/index_n100000_M32_seed42.bin
./build/hnsw_build --input data/real/sift/sift_base_n1000000.fvecs --dim 128 --M 32 \
  --ef-construction 200 --seed 42 --output data/real/sift/index_n1000000_M32_seed42.bin

# 校准（1M 用 --calibration …/calibration_topup.json）
python3 scripts/calibrate_recall_budget.py --dataset sift --n 100000 \
  --index data/real/sift/index_n100000_M32_seed42.bin \
  --queries data/real/sift/sift_query_calibration.fvecs \
  --gt data/real/sift/sift_gt_n100000_calibration_k10.u32 \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n100000_quality_k10.u32 \
  --targets 0.95 --transport mmap --out out/real_data_rdma/sift/n100000_M32

# 主矩阵（以 1M 为例；100K 把 n/index/gt 换掉即可）
python3 scripts/run_real_rdma_campaign.py \
  --campaign sift_n1000000_m32_granularity --dataset sift --n 1000000 \
  --index data/real/sift/index_n1000000_M32_seed42.bin \
  --timing-queries data/real/sift/sift_query_timing.fvecs \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n1000000_quality_k10.u32 \
  --calibration out/real_data_rdma/sift/n1000000_M32/calibration_topup.json \
  --phases quality,static --targets 0.95 \
  --configs B1,B2,B3,G16,G32,G48 --reps 5 --caches 1000 --cache 1000 \
  --min-seconds 60 --window-margin 1.15
```

产物：`out/real_data_rdma/{sift_n100000_m32_granularity,sift_n100000_m32_granularity_c100000,
sift_n1000000_m32_granularity,sift_n1000000_m32_granularity_c100000}/`，
日志 `out/real_data_rdma/m32_granularity{,_1m}.log`。
