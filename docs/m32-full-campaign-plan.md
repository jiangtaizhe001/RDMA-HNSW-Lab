# M=32 全链路复现计划（efsearch 二分 → 真实数据 / 1M → 混合与并发）

状态：**流水线已跑完，预注册验收未全部通过**（2026-12-02）。实际覆盖、结果与偏差见
[m32-full-campaign-report.md](m32-full-campaign-report.md)；B1 阈值与图见
[m32-threshold-report.md](m32-threshold-report.md)。下文保留原计划口径。参照对象是 M=16 的两条主证据链：
[prefix-g32-efsearch-plan.md](prefix-g32-efsearch-plan.md)（十规模 efsearch 二分）与
[real-data-rdma-improvement-plan.md](real-data-rdma-improvement-plan.md)（P0–P4 真实数据矩阵）。
M=32 已有的前置结论见 [m32-granularity-report.md](m32-granularity-report.md) 与
[per-visit-overhead-report.md](per-visit-overhead-report.md)。

## 1. 目标与边界

把 M=16 的整条证据链在 M=32 上重跑一遍，不改变搜索语义、读取策略实现或 C++ 源码：

1. **二分 efsearch**：合成数据十规模（G=32）的 0.95/0.99 阈值扫描 + 真实数据 SIFT/GIST
   三规模的预算校准，全部沿用"按需括区间 + 整数二分 + 中点实测"口径。
2. **真实数据 1M 验证**：SIFT/GIST × 100K/1M × 0.95/0.99 的真实 RDMA 静态矩阵。
3. **多次混合实验**：SIFT 100K/1M，erase/upsert，100 次更新/轮，5 次独立重复，
   外加一次**独立会话重跑**用于量化会话级（跨天）稳定性。
4. **并发实验**：SIFT 100K/1M × 客户端 1/2/4/8 × 5 组，共同测量窗口 + Jain 公平性。

边界（与 M=16 一致）：

- 搜索语义固定 `prototype_expansion_budget`，efsearch 是扩展节点预算，不与 hnswlib ef 混同。
- 只修改 `scripts/` 下的实验/分析脚本与 `docs/`；不修改 C++、头文件、测试、CMake。
- 不覆盖任何历史索引、原始结果或报告；M=32 与 M=16 结果**不得混入同一张对比表**。
- 单机 IB loopback（`mlx5_0`，100 Gb）为主；跨机验证不在本轮范围内。

## 2. 为什么 M=32 不是"重复一遍"而是"换几何后的复检"

| | M=16（L0 cap 32） | M=32（L0 cap 64） |
| --- | --- | --- |
| L0 平均 degree | 19.75 | 25.32（100K）/ 29.44（1M） |
| 中间粒度是否存在 | 否（G=16 → 32 即 capacity） | 是（G=32/48） |
| 等 recall 的 ef（SIFT 0.95） | 36（100K）/ 60（1M） | 29（100K）/ 42（1M） |
| 策略层读占 transport 读 | 5.1 %（100K） | 3.7 %（100K） |

所以 M=32 的预注册预期是"**同类机制、更小的上限**"：1M、cache 1000、0.95 档已有
G48 比 B3 快 2.5 %（CI [0.963, 0.980]）的证据，本轮要检验的是它在
**0.99 档、GIST、混合、并发、会话重复**下是否仍然成立。收益上限仍由
$(1-\text{hit})\times\varphi\times\alpha/T$ 约束，$\varphi$ 更低 → **不要预期超过 3.5 %**。

## 3. 研究问题

- **Q1（阈值）** 同一图族在 M=32 下 0.95/0.99 的 efsearch 阈值如何随 N 变化？相对 M=16
  的下降幅度是否与 `ef∝1/平均度数` 一致？
- **Q2（静态）** M=32 上 G32/G48 相对 B3 的收益在 0.99 档与 GIST 上是否仍落在
  −1 %~−3.5 %，且 CI 不含 1？
- **Q3（缓存）** 效应是否只在低命中率格出现（cache 1000 vs 100000）？即机制是否
  由缓存覆盖率而非缓存条数决定？
- **Q4（混合）** 100 次更新/轮后，各策略 recall 是否保持（检查点 0/25/50/75/100），
  查询 QPS 是否与静态无差别，B3 缓存命中退化幅度是否与 M=16 同量级？
- **Q5（并发）** 1→8 客户端下聚合 QPS、p99 与 Jain 如何变化；策略方向是否在 4 个
  客户端档位一致（状态稳健的组内配对）？
- **Q6（重复性）** 同一混合格在两个独立会话间是否复现同一方向与量级？即 M=16 中
  `cpu_governor=powersave` 引入的 12–19 % 双峰是否仍污染结论。

## 4. 预注册假设与判定门

| 编号 | 假设 | 判定 |
| --- | --- | --- |
| H1 传输无关性 | 同一格内所有配置的 recall / `transport_read_ops` / `requested_bytes` / `wasted_bytes` 逐项一致（策略只影响邻居读取） | 不成立则整格作废并先排错 |
| H2 容量饱和 | `G64` 的 `read_ops`/客户字节与 `B1` 逐位相同（L0 cap=64） | 不成立说明 capacity 逻辑未按 M 生效，停止该轮 |
| H3 阈值缩放 | M=32 的 0.95 预算 ≤ M=16 的 0.95 预算（同数据同规模） | 反向则记录为异常并检查索引/查询/GT 哈希 |
| H4 静态收益 | 1M、cache 1000、0.95 档 G48 相对 B3 的配对比值落在 −0.97~−0.99 且 CI 不含 1 | 支持（已有证据，本轮复现确认） |
| H5 0.99 档 | 1M、0.99、cache 1000：G48 或 G32 与 B3 的 CI 不含 1，方向为负 | 不成立 → 记录"0.99 档未检出"，不得外推 0.95 结论 |
| H6 GIST | GIST 1M、0.95、cache 1000：G48 的邻居字节 ≤ B1 的 85 %，延迟不劣于 B1 的 +1 % | 不成立 → GIST 与 SIFT 分离报告 |
| H7 混合 | 检查点 recall 相对 c0 变化 ≤ ±0.002（所有配置）；混合查询 QPS 相对同配置静态的配对比值 CI 含 1 | 不成立则更新开销改变查询路径，单列 |
| H8 并发 | 策略方向在 c=1/2/4/8 四个档位一致；Jain ≥ 0.99；聚合 QPS 相对 c=1 提升 ≥ 4× | 不成立则该策略只报静态 |
| H9 会话重复 | 会话 A/B 的同一混合格方向一致且点估计差 ≤ 2×CI 宽 | 不成立 → 结论降级为"会话相关"，只报组内配对 |

负结果（H5/H6 不成立）同样是有效交付：说明 M=16 的 1M 收益不能推广到 0.99 档或高维数据。

## 5. 阶段 A：资产准备（索引、校验、真值）

### 5.1 需要新建的 M=32 索引

| 数据集 | 规模 | 现有 M=32 索引 | 动作 |
| --- | --- | --- | --- |
| SIFT | 10K | 无 | 新建（秒级） |
| SIFT | 100K | `index_n100000_M32_seed42.bin` | 复用 |
| SIFT | 1M | `index_n1000000_M32_seed42.bin` | 复用 |
| SIFT | 1M | seed 43 / 44 | **新建**（P4） |
| GIST | 10K / 100K / 1M | 无 | **新建**（1M 约 2.6 GB→M=32 约 6.5 GB） |
| 合成 | 10 规模 | 无 | **新建**（阈值扫描） |

统一构图参数：`M=32`，`ef_construction=200`，`seed=42`（P4 另加 43/44）。

```bash
./build/hnsw_build --input data/real/gist/gist_base_n1000000.fvecs --dim 960 \
  --M 32 --ef-construction 200 --seed 42 \
  --output data/real/gist/index_n1000000_M32_seed42.bin
```

### 5.2 门禁（任何一条不过就停止后续阶段）

1. **头一致性**：`IndexHeader` 前 20 字节（magic 8 + version u32 + dim u32 + M u32）
   解析出 `M==32`、`dim` 与数据集一致、`node_count==N`；与构图命令 manifest 交叉核对。
   现有 M=16 索引用于验证解析器正确性。
2. **G 容量**：`./build/check_prefix_index --index IDX --gs 1,2,4,8,16,32,48,64` →
   `mismatches=0`（M=16 已证明代码无硬编码 32，本轮对每个新索引重复）。
3. **输入哈希**：base/query/GT/索引 SHA-256 写入 manifest；实验前后索引哈希不变。
4. **合成阈值扫描的 GT 复用**：只有"生成器 seed=42、逐记录与 1M base 前缀一致"核验通过，
   才允许复用 M=16 已有的 base/query/GT；否则重算。查询仍为 seed=45 的同一 1000 条。
5. **资源**：空闲磁盘 ≥ 200 GB（当前 1.2 TB）、可用内存 ≥ 64 GB；单机串行执行，
   不允许两个 campaign 同时跑（`out/real_data_rdma/status/lock`）。

## 6. 阶段 B：efsearch 二分

### 6.1 B1 合成十规模（复现 prefix-g32-efsearch）

完全沿用 M=16 协议，只把 M 由 16 改为 32，G 固定 32（M=32 上 G=32 是**中间点**而非
capacity，这是本轮与 M=16 最重要的差别）：

| 项 | 值 |
| --- | --- |
| N | 1000 / 2000 / 5000 / 10000 / 20000 / 50000 / 100000 / 200000 / 500000 / 1000000 |
| 数据 | 合成均匀 128 维 L2，base seed=42，构图 seed=42，M=32，efC=200 |
| 查询 | seed=45，1000 条，十规模共用同序文件；k=10 |
| 策略 | `quantized_prefix`，G=32 |
| 传输 | mmap，`cache_capacity=100000`，`warmup=0` |
| 目标 | 0.95、0.99 |
| 停止宽度 | 3/3/3/4/4/4/5/5/5/6（与 N 一一对应，整数映射，不用浮点 log10） |
| 中点 | `floor((L+R)/2)`，中点必须实测；中点不保证达标，达标参考为 R |
| 重复 | 每点 1 次；两目标共享已完成点 |
| 扩展（可选） | G=48 在 N=100000/1000000 上补同一协议，用于"中间粒度更宽"的对照 |

需要先改造 `scripts/run_prefix_g32_efsearch.py`（当前在 3 处硬编码 `M=16`、
`dataset=synthetic`），新增 `--M 32`、`--granularity 32`、独立 `--out-root` 与
`protocol_version=g32_threshold_midpoint_v2_M32`。产物根目录
`out/prefix_g32_efsearch_M32/`，输入 `data/prefix_g32_efsearch_M32/`，不覆盖旧 campaign。

成本：正式点约 270 个 + pilot 40 个；M=16 客户端总耗时 35 800 s，M=32 预计
**约 11–13 h**（单次扩展预算的操作数略高），构图另约 25 min。必须后台 `setsid nohup`。

### 6.2 B2 真实数据预算校准（mmap）

每个数据集/规模独立校准；**R 取实测达标上端点，不取中点**：

| 格 | 索引 | 校准集/质量集 |
| --- | --- | --- |
| SIFT 100K / 1M | M32 seed42 | 1000 / 1000 条 |
| GIST 100K / 1M | M32 seed42 | 250 / 250 条（官方仅 1000 查询的三分拆分） |

- 复用已有 `sift/n100000_M32/calibration.json`（R=29）与
  `sift/n1000000_M32/calibration_topup.json`（ef 41→42，`eval_split_reused`）**只有**
  在索引哈希、二进制的身份完全一致时；0.99 档必须新测，写入
  `calibration_m32_q95q99.json`，**不得覆盖**旧 `calibration.json`。
- GIST 质量集只有 250 条时 recall 离散步长 0.0004、0.99 档标准误约 0.002；因此对
  GIST 的 0.99 档预注册"缓冲规则"：R = 校准集 recall ≥ 0.992 的最小 ef，质量集只做事后
  复核、不 top-up 超过 3 档；不满足则整格标 `blocked`，不写成达标比较。
- top-up 阶梯与 M=16 一致（R+1/2/5/10/20/35/50 %），写入 `*_topup.json` 并标
  `eval_split_reused`。

示例（SIFT 100K）：

```bash
python3 scripts/calibrate_recall_budget.py --dataset sift --n 100000 \
  --index data/real/sift/index_n100000_M32_seed42.bin \
  --queries data/real/sift/sift_query_calibration.fvecs \
  --gt data/real/sift/sift_gt_n100000_calibration_k10.u32 \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n100000_quality_k10.u32 \
  --targets 0.95,0.99 --transport mmap --cache-capacity 100000 \
  --out out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json
```

成本：SIFT 两规模 < 0.5 h；GIST 100K 约 1 h；GIST 1M 0.99 档每点约 250×(0.13–1.3) s，
预计 2–3 h；合计 **约 4–5 h**。

**B 阶段出口条件**：十规模二十目标均有合法区间/中点证据（或 ef=N 未达标证据）；
四个真实格各有 `state=found` 的预算；否则不得进入 C。

## 7. 阶段 C：真实静态矩阵（P1）

### 7.1 主配置集（7 个，与 M=16 的 7 配置一一对应）

| M=16 | M=32 | 角色 |
| --- | --- | --- |
| B1 | B1 | 固定读取参照 |
| B2 | B2 | 每次访问多一次往返的最坏锚点 |
| B3 | B3 | 长度缓存参照（主比较基线） |
| G1、G4 | G16 | 低于典型 degree 的前缀 |
| G16、G32 | G32 | 中间粒度下沿 |
| — | **G48** | 中间粒度上沿（M=32 的主假设点） |
| G32（=capacity） | **G64**（=capacity） | 退化锚点，READ/q 应等于 B1 |

G1/G2/G4/G8 放进阶段 D 的阶梯扫描，主矩阵保持 7 配置以控制成本。

### 7.2 矩阵

| 项 | 值 |
| --- | --- |
| 格 | SIFT/GIST × 100K/1M × 0.95/0.99 |
| 缓存 | cache **1000**（5 次/格）与 cache **100000**（3 次/格） |
| 传输 | 真实 RDMA，loopback `mlx5_0`，`--rdma-connection ib` |
| 窗口 | 冷 1000 + 预热 2000 + 计时 ≥60 s，`--window-margin 1.15` |
| 统计 | 同轮内配对比值 vs B3 + 10 000 次 bootstrap 95 % 区间；顺序按轮次轮转 |
| 质量门 | 独立质量划分；同格内所有配置 recall 逐位一致（H1） |
| 降级（预注册） | GIST 1M/0.99 只跑 `B1,B3,G48`，3 次/格；cache 100000 只补 SIFT 与 GIST 100K。其余格全量 |

命令模板（SIFT 100K，cache 1000）：

```bash
python3 scripts/run_real_rdma_campaign.py \
  --campaign sift_n100000_M32_static_c1000 --dataset sift --n 100000 \
  --index data/real/sift/index_n100000_M32_seed42.bin \
  --timing-queries data/real/sift/sift_query_timing.fvecs \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n100000_quality_k10.u32 \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json \
  --targets 0.95,0.99 --phases quality,static \
  --configs B1,B2,B3,G16,G32,G48,G64 \
  --reps 5 --caches 1000 --min-seconds 60 --window-margin 1.15 \
  --run-timeout-s 7200
```

> 注意：`--phases` 中的 `quality` 决定计时查询条数，必须先跑；`--caches` 用于
> static/capacity，`--cache` 是默认/质量门容量。GIST 每轮用 `--port` 与 SIFT 分开，
> 避免残留服务端。

### 7.3 缓存容量扫描（与 P1 同一协议）

| 活动 | 格 | 缓存 | 重复 |
| --- | --- | --- | --- |
| `sift_n100000_M32_capacity` | 0.95 | 1000 / 10000 / 100000 / 200000 | 5 |
| `sift_n1000000_M32_capacity` | 0.95 | 1000000（配置 B1/B3/G32/G48） | 5 |

用途：回答 Q3——"决定机制有没有空间的是缓存覆盖率，不是缓存条数"。

成本：cache 1000 全量约 **24 h**（GIST 1M/0.99 占 10 h）；cache 100000 约 **8 h**；
容量扫描 **3.6 h**。合计 **约 30 h**。

## 8. 阶段 D：粒度阶梯（SIFT 100K 主，GIST 100K 辅）

| 项 | 值 |
| --- | --- |
| 配置 | `B3,G1,G2,G4,G8,G16,G32,G48,G64` |
| 目标 | SIFT 100K：0.95 + 0.99；GIST 100K：0.95 |
| 缓存 | 1000 |
| 重复 | 5 次 |
| 判据 | 浪费率随 G 单调；G32/G48 在 (邻居字节/q, p50) 平面非支配；G64==B1 对照 |

成本：约 **4.8 h**。产物复用 `analyze_real_rdma.py`，Pareto 图用待写的
`scripts/plot_granularity_pareto.py`。

## 9. 阶段 E：混合实验（多次重复 + 会话复跑 + 检查点）

### 9.1 主混合矩阵

| 规模 | 配置 | ops | r | 重复 | 更新数 |
| --- | --- | --- | --- | --- | --- |
| SIFT 100K | 全部 7 | erase, upsert | 0.1 / 0.3 / 0.5 | 5 | 100/轮 |
| SIFT 1M | B1,B3,G32,G48 | erase, upsert | 0.1 / 0.3 / 0.5 | 3 | 100/轮 |

- `r` 只是**更新间隔密度标签**，不是比例敏感性实验（更新成本 6.2 s/次 @1M，
  整份索引重写，见主报告偏差 D1）。
- 每轮从同一初始索引副本开始，校验哈希；更新日志固定为
  `data/real/sift/updates/sift_updates_n{100000,1000000}_k100.fvecs`。
- 报告查询延迟、更新延迟、含更新的整轮吞吐，三者分开。

```bash
python3 scripts/run_real_rdma_campaign.py \
  --campaign sift_n100000_M32_mixed --dataset sift --n 100000 \
  --index data/real/sift/index_n100000_M32_seed42.bin \
  --timing-queries data/real/sift/sift_query_timing.fvecs \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n100000_quality_k10.u32 \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json \
  --targets 0.95 --phases quality,mixed \
  --configs B1,B2,B3,G16,G32,G48,G64 \
  --updates data/real/sift/updates/sift_updates_n100000_k100.fvecs \
  --updates-count 100 --mix-ops erase,upsert --mix-ratios 0.1,0.3,0.5 \
  --reps 5 --cache 1000 --min-seconds 60 --window-margin 1.15
```

### 9.2 会话重复（Q6 / H9）

`--campaign sift_n100000_M32_mixed_s2`：**与 9.1 的 100K 格完全相同的身份**，在不同
日期/不同机器负载时段重跑一次（仍 5 次/格），仅比较会话间点估计与方向。若两会话方向
不一致，结论降级为"会话相关"，只保留组内配对结论。

### 9.3 检查点质量（0/25/50/75/100 % 更新）

| 规模 | 配置 | ops | counts | 重复 |
| --- | --- | --- | --- | --- |
| SIFT 100K | 全部 7 | erase, upsert | 0,25,50,75,100 | 2 |
| SIFT 1M | B1,B3,G32,G48 | erase, upsert | 0,50,100 | 2 |

GT 复用 `data/real/sift/checkpoint_gt_n{100000,1000000}/`（**与 M 无关**，只依赖活跃
ID 与向量），核验 `checkpoint_states_*.json` 哈希后使用。

```bash
python3 scripts/run_real_rdma_campaign.py \
  --campaign sift_n100000_M32_checkpoints --dataset sift --n 100000 \
  --index data/real/sift/index_n100000_M32_seed42.bin \
  --timing-queries data/real/sift/sift_query_timing.fvecs \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n100000_quality_k10.u32 \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json \
  --targets 0.95 --phases quality,checkpoints \
  --configs B1,B2,B3,G16,G32,G48,G64 \
  --updates data/real/sift/updates/sift_updates_n100000_k100.fvecs \
  --checkpoint-counts 0,25,50,75,100 \
  --checkpoint-gt-dir data/real/sift/checkpoint_gt_n100000 \
  --checkpoint-reps 2 --cache 1000
```

成本：主混合 **约 32 h**（100K 8.5 h + 1M 15 h + 会话 2 8.5 h），检查点 **约 7 h**
（1M 只做 3 个 counts/4 配置）。合计 **约 39 h**。

## 10. 阶段 F：并发实验（P3）

| 项 | 值 |
| --- | --- |
| 格 | SIFT 100K/1M × 0.95 |
| 客户端 | 1 / 2 / 4 / 8（缓存互不共享，查询分片互不重叠） |
| 配置 | 7 个 |
| 重复 | 5 组/格 |
| 协议 | 屏障同步启动、共同窗口 = 最慢客户端墙钟；服务端每轮重启 |
| 指标 | 聚合 QPS、p50/p95/p99（池化，不平均客户端 p99）、Jain、重叠校验 |
| 服务端 | `--ib-device mlx5_0`，`--port` 与静态活动错开 |

```bash
python3 scripts/run_real_rdma_campaign.py \
  --campaign sift_n100000_M32_concurrency --dataset sift --n 100000 \
  --index data/real/sift/index_n100000_M32_seed42.bin \
  --timing-queries data/real/sift/sift_query_timing.fvecs \
  --quality-queries data/real/sift/sift_query_quality.fvecs \
  --quality-gt data/real/sift/sift_gt_n100000_quality_k10.u32 \
  --calibration out/real_data_rdma/sift/n100000_M32/calibration_m32_q95q99.json \
  --targets 0.95 --phases quality,concurrency \
  --configs B1,B2,B3,G16,G32,G48,G64 \
  --clients 1,2,4,8 --reps 5 --cache 1000 \
  --min-seconds 60 --window-margin 1.15
```

成本：100K 约 5 h，1M 约 9–10 h（M=32 索引注册更慢），合计 **约 15 h**。

## 11. 阶段 G：构图种子稳健性（P4）

- SIFT 1M、0.95、配置 `B1,B3,G32,G48`、种子 42/43/44、每种子 5 次、cache 1000。
- seed 42 直接复用阶段 C 的对应单元（身份完全一致时不重复计数）；43/44 需新建索引
  并各自校准 0.95 预算（mmap，写 `sift/n1000000_M32_seed{43,44}/calibration.json`）。
- 判据：三种子方向一致（相对 B3 的比值均 <1 或 CI 均含 1），不把种子当重复混算方差。

成本：2 次 1M 构图（约 26 min）+ 2 次校准（约 20 min）+ 40 轮（约 1 h）≈ **1.5 h**；
存储 +2.7 GB。

## 12. 统计与判定协议

1. **重复单位**：一次独立运行（服务端重启）。轮内上万条相关查询不是独立样本。
2. **主比较**：同轮配对比值 `latency_mean(config)/latency_mean(B3)`；10 000 次 bootstrap
   95 % 区间；固定种子。
3. **状态双峰**：沿用 M=16 的两级判定——配置内离散 >5 % 的格输出 `state_split.csv`，
   只报中位数与宽区间，不做策略结论；`machine_facts()` 记录 governor/THP。
4. **多重比较**：G32/G48 同时作结论时用 Holm 校正，或明确降级为描述性区间。
5. **不混表**：M=32 与 M=16 只做归一化对照（相对 B3 的比值、邻居字节为 B1 的百分比），
   并列而非合并；任何"跨 M 平均"都不允许。
6. **recall 门**：同格内所有配置逐位一致（H1），否则该格作废；质量集未达标即写作未达标，
   不用 top-up 后的质量集冒充未见测试集。
7. **账本恒等式**：`read_ops == prefix_reads + fallbacks`、`transport_read_ops` 与 mmap
   逐项相等的抽查（每格至少 1 次 mmap 对照）。

## 13. 脚本改造清单（已完成，2026-12-02）

下表为**计划时的要求**；实际落地情况与验收证据见
[m32-pipeline-run-log.md](m32-pipeline-run-log.md)。共享代码只增加了向后兼容参数
（`M`、`granularity`、`allow_fallbacks`、`TIMEOUT_FACTOR`），M=16 默认行为未变。

| 脚本 | 改动 | 验收 |
| --- | --- | --- |
| `scripts/run_prefix_g32_efsearch.py` | 新增 `--M`、`--granularity`、`--out-root`、`--index-dir`；删除 3 处 `M=16` 硬编码（第 68/108/163 行附近）；`protocol_version` 加 `_M32` | 用 M=16 历史 campaign 复跑一个 N 验证不回归；M=32 单点 smoke |
| `scripts/experiment_harness.py` | 新增 `read_index_header()`（magic/version/dim/M/node_count，小端定长解析）；`RunSpec.key()` 增加 `M` 与索引头哈希 | 对 M16/M32 现有索引解析结果与实际构图命令一致 |
| `scripts/run_real_rdma_campaign.py` | 新增 `--M`（默认从索引头推断）；`identity` 记录 `M`、断言 `header.M == --M`；campaign 名强制含 `M32`；`--cache` 与 `--caches` 的默认值写入 manifest | 现有 M=16 campaign 用相同参数重跑 `manifest.json` 差异仅为新增字段 |
| `scripts/analyze_real_rdma.py` | 表头与 CSV 增加 `M`；比较组内断言 M 相同；输出 `state_split.csv`（已有）+ `M` 列 | 对一个历史活动跑分析，除新增列外输出一致 |
| `scripts/summarize_real_rdma_campaigns.py` | 按 M 分组标题，禁止跨 M 合并行 | 现有 23 活动全部仍可解析 |
| `scripts/plot_granularity_pareto.py` | 新建：邻居字节/q vs p50，标注 M=32 | 用 M=16 阶梯活动复现报告图 |
| `scripts/run_m32_pipeline.sh` | 新建：阶段编排、锁、marker（`out/real_data_rdma/status/`）、pilot、`setsid nohup`、失败即停 | 10K smoke 全链通 |
| `scripts/compare_granularity_across_M.py` | 新建：只输出归一化对照（相对 B3 比值、字节占比），不合并延迟绝对值 | 对 M=16/M=32 100K 活动出表 |

## 14. 产物目录

```text
out/prefix_g32_efsearch_M32/                 # B1 合成阈值扫描（新协议 campaign）
out/real_data_rdma/
  sift/n{100000,1000000}_M32/calibration_m32_q95q99.json
  gist/n{100000,1000000}_M32/calibration_m32_q95q99.json
  sift_n100000_M32_static_c1000/   sift_n100000_M32_static_c100000/
  sift_n1000000_M32_static_c1000/  sift_n1000000_M32_static_c100000/
  gist_n100000_M32_static_c1000/   gist_n100000_M32_static_c100000/
  gist_n1000000_M32_static_c1000/  gist_n1000000_M32_static_c100000/
  sift_n100000_M32_capacity/       sift_n1000000_M32_capacity/
  sift_n100000_M32_ladder/         gist_n100000_M32_ladder/
  sift_n100000_M32_mixed/          sift_n100000_M32_mixed_s2/
  sift_n1000000_M32_mixed/
  sift_n100000_M32_checkpoints/    sift_n1000000_M32_checkpoints/
  sift_n100000_M32_concurrency/    sift_n1000000_M32_concurrency/
  sift_n1000000_M32_seed43/        sift_n1000000_M32_seed44/
docs/m32-full-campaign-report.md   # 最终报告（执行后写）
```

## 15. 成本与排期

| 阶段 | 内容 | 估计机时 |
| --- | --- | --- |
| A | 构图 + 校验（GIST 1M M32 约 55 min；SIFT 种子 43/44） | 2 h |
| B1 | 合成十规模 G=32 阈值扫描 | 12 h |
| B2 | 真实四格预算校准（0.95+0.99） | 5 h |
| C | 静态 cache 1000 | 24 h |
| C | 静态 cache 100000（SIFT 全 + GIST 100K + GIST 1M/0.95） | 8 h |
| C | 缓存容量扫描 | 3.6 h |
| D | 粒度阶梯 | 4.8 h |
| E | 混合（100K 5 次 + 1M 3 次 + 会话 2） | 32 h |
| E | 检查点质量 | 7 h |
| F | 并发 100K/1M | 15 h |
| G | 构图种子 43/44 | 1.5 h |
| — | smoke、失败重跑、分析（≈15 %） | 17 h |
| **合计** | | **≈132 h ≈ 5.5 天连续机时** |

Tier 2（可选，Tier 1 全部 0 失败后启动）：GIST 1M/0.99 全 7 配置 × 5、GIST 1M 0.99 的
cache 100000、G=48 的合成阈值扫描，约 **+30 h**。

执行方式：与 M=16 一致，`setsid nohup bash scripts/run_m32_pipeline.sh ... &`，每阶段
结束自动 `analyze_real_rdma.py` + marker；单点 watchdog 2 h（GIST 1M/0.99 单轮约 40 min，
留足余量）。

## 16. 风险与降级预案

| 编号 | 风险 | 处理 |
| --- | --- | --- |
| R1 | `cpu_governor=powersave` → 12–19 % 双峰（M=16 已发生 3 个格） | 先尝试申请 `performance`（需 root）；无权限则轮转顺序 + 组内配对 + `state_split.csv`，会话复跑（9.2）量化 |
| R2 | GIST 1M/0.99 单轮 ~40 min，全量 7 配置 × 5 × 2 缓存 > 30 h | 预注册降级：只跑 B1/B3/G48，cache 1000，3 次；不写"全量完成" |
| R3 | GIST 质量集仅 250 条，0.99 判定噪声大 | 缓冲规则（0.992）+ 只报事后复核；必要时把该格标 `blocked` 而非"达标" |
| R4 | M=32 1M 索引 6.5 GB，注册内存与 RSS 上升 | 串行执行、每轮重启服务端；预检 RSS/磁盘；不对并发与静态同时跑 |
| R5 | 混合更新成本（1M 6.2 s/次）使 r 扫描不可行 | 沿用"固定 100 次/轮"，r 仅作密度标签，与主报告口径一致 |
| R6 | 合成阈值扫描 GT 复用错误 | 逐记录核验 base 前缀与 seed=45 查询哈希；不过则重算 GT |
| R7 | 脚本改造破坏 M=16 可复现性 | 改完后用 M=16 历史单元做回归（同参数、同哈希），差异只允许新增字段 |
| R8 | 长任务中断 | resume key 含二进制/索引/查询/GT 哈希与 M；`SCAN_*_DONE`/`completed.json` 双标记，禁止把部分完成当全量 |

## 17. 验收标准

- B1：十规模二十目标都有合法区间/中点证据（或 ef=N 未达标证据）。
- B2：四个真实格各有 `state=found` 的预算，质量集 recall 实测并记录（达标或未达标）。
- C：8 个静态活动（4 格 × 2 缓存）全部 0 失败、计时窗口 ≥60 s；同格 recall 逐位一致。
- D：G1→G64 阶梯 5 次/点，浪费率单调、G64==B1、Pareto 图产出。
- E：混合 210 + 72 轮、会话 2 的 210 轮、检查点全部完成；检查点 recall 与 c0 差 ≤0.002。
- F：2 个并发活动 × 4 档 × 5 组，重叠校验通过、Jain ≥0.99。
- G：三种子方向一致或明确写作不一致。
- 报告：`docs/m32-full-campaign-report.md`，含 M=32 与 M=16 的**归一化**对照（不混表）、
  失败/降级清单、偏差登记，以及"收益上限 ≤3.5 %"的实测核验。

## 18. 复现顺序（摘要）

```text
A 构图与门禁 → B2 真实校准（先做，C 需要）→ B1 合成阈值扫描（后台，可与 C 串行排队）
→ C 静态（cache 1000 → cache 100000 → capacity）
→ D 阶梯 → E 混合 → E 会话 2 → E 检查点 → F 并发 → G 种子
→ 每阶段 analyze → 汇总 summarize → 最终报告
```

所有命令统一从仓库根目录执行，campaign 名强制以 `_M32_` 标识；执行前锁文件
`out/real_data_rdma/status/lock` 保证单机串行。
