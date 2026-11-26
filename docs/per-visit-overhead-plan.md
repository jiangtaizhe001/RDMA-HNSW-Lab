# 每次节点访问开销的来源定位计划（Profile）

状态：**已完成**（2026-11-23）。结果见 [per-visit-overhead-report.md](per-visit-overhead-report.md)：
假设 H1–H3 全部未成立，实际结论是"策略层读只占传输操作的 4.6–5.1 %，节点记录读占 95 %"。
本计划的 §1 定量前提（"每次访问 35 µs"）已被证伪，保留原文以记录推导过程。

## 1. 为什么做这件事

策略对比的上限已经被现有数据钉死。以 SIFT 100K / 0.95 / cache 1000 为例：

| 配置 | reads/q | p50 |
| --- | --- | --- |
| B1 | 45.74 | 1909 µs |
| B2（每次访问两次读，最坏情况） | 91.48 | 1981 µs（+3.8 %） |
| B3 | 83.06 | 1978 µs |
| G16 | 71.90 | 1968 µs |

由此得到两个可以直接反推的量：

- 边际读成本 $\alpha = (1981-1909)/45.74 = 1.58\ \mu s/\text{op}$，与 `read_latency_bench` 的
  1.7–2.2 µs 一致；
- 收益上限 $\Delta ops_{max}\cdot\alpha/T = 45.7\times1.8/1909 = 4.3\%$。

而"访问一次"的平均成本约 42 µs（SIFT dim 128）到 87 µs（GIST dim 960）。用两点分离
$C=C_0+c\cdot dim$ 得 $C_0\approx 35\ \mu s$、$c\approx 0.055\ \mu s/\text{dim}$：
**约 35 µs 与向量维度无关**。这就是为什么降维、调 ef、调缓存都无法放大策略差异。

## 2. 待证伪假设

| 编号 | 假设 | 证伪方式 |
| --- | --- | --- |
| H1 | 35 µs 是客户端软件开销，不在 verbs/内核路径 | mmap 与 rdma 两后端跑同一格，p50 相差 <10 % 即成立 |
| H2 | 主要落在 `QueryEngine`/策略层的分配、解码、堆与缓存查找 | `perf report` 的 flat 占比中，verbs（`ibv_poll_cq`/`ibv_post_send`）远小于 1/3 |
| H3 | 把它压到 ≤3 µs 可把读占比从 4 % 提到 >30 %，从而使读取策略差异从 3.4 % 放大到 >20 % | 用实测的 $C_0'$ 重算 $\Delta ops\cdot\alpha/(\Delta ops\cdot\alpha+C_0')$，与现有 ops 数据相乘 |

H1 是最关键的：若 35 µs 里有一半在 verbs 或轮询上，说明此前的微基准与端到端测量有矛盾，
应先修测量而不是修实现。

## 3. 方法

### P0 可复现场景

- 索引 `data/real/sift/index_n1000000_M16_seed42.bin`，ef 142（0.99 档），k=10；
- 单线程、`--transport rdma`、本机 loopback `mlx5_0`，存储端常驻；
- 计时窗口用既有 `sift_query_timing.fvecs`，先跑 B1 与 B3 各一次，记录 p50 与 reads/q；
- 复跑一致性要求：同配置两次 p50 差 <2 %，否则先排查机器状态（报告 §9）。

### P1 决定性对照：mmap vs rdma

同一索引、同一 ef、同一查询集，分别用 `--transport mmap` 与 `--transport rdma` 跑 B1。
**判定**：若两个 p50 相差 <10 %，则 35 µs 与网络无关（H1 成立），后续只需在本机优化软件。

### P2 采样

```bash
perf record -F 999 -g -- ./build/baseline1_experiment --transport rdma ... --read-strategy baseline1
perf report --stdio --percent-limit 0.5
perf stat -d -- ./build/baseline1_experiment ...      # IPC / cache / branch
```

关注点（按预期收益排序）：`operator new`/`malloc`、`memcpy`、`std::vector` 扩容、
`unordered_map`/`map` 查找（长度缓存）、`QueryEngine::search` 内的堆操作、
距离计算内层循环、`ReadMetrics` 的原子量。

### P3 归因消融（每项 <3 min）

| 消融 | 目的 |
| --- | --- |
| 同一格换 `--read-strategy baseline1` / `cached_length` | 区分"缓存查找"与"传输"的成本 |
| `--cache-capacity 0` | 去掉缓存路径，看 35 µs 是否变化 |
| `--warmup 0` vs 2000 | 排除预热期页错误与首次分配 |
| `perf stat` 看 IPC 与 LLC-miss | 若 IPC 很低且 miss 高，说明是内存/缓存问题而非算力 |

### 明确不做

- 不修改任何读取策略或搜索流程（不得为了好看改动被测对象）；
- 不重跑策略矩阵，不跨机；
- 不做维度扫描作为"让往返变贵"的手段（H1 已预测 $C_0$ 与维度无关，扫描只会在 35 µs 的地板上打转）。

## 4. 判定门与后续动作

| 观测 | 结论 | 后续 |
| --- | --- | --- |
| >50 % 落在分配器 / `memcpy` / 容器扩容 | 原型实现问题 | 列出可削减项与预估收益，再决定是否改 |
| >50 % 落在 `QueryEngine` 的堆与距离计算 | 算法/数据结构问题 | 评估 SIMD/批量距离、扁平堆，或计算下推 |
| 显著落在 `ibv_poll_cq` / `ibv_post_send` | 与微基准矛盾 | 先复核测量方法，不急于优化 |
| mmap 与 rdma 差 >25 % | 网络确实是重要项 | 重新评估跨机实验的优先级 |

## 5. 产物

- `out/profiling/per_visit/`：`perf.data`、`report.txt`、`stat.txt`、两次基线 summary 与 manifest；
- `docs/per-visit-overhead-report.md`：归因表 + 可削减项 + 对策略结论的量化影响；
- 若 H3 成立，报告 README/§11 需更新一行："读策略收益上限由客户端每次访问开销决定，而非网络"。

## 6. 时间盒

P0 ≈ 5 min（1M 索引注册 + 两次运行），P1 ≈ 6 min，P2 ≈ 4 min，P3 ≈ 10 min，合计 <30 min。
