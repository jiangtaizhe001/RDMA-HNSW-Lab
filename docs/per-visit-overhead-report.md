# 每次节点访问开销的来源定位报告

状态：P0–P3 完成。**本次测量推翻了此前"传输只占 4–6 %"的推算**，原因是用错了指标
（策略层 `read_ops` 而非 `transport_read_ops`）。计划：[per-visit-overhead-plan.md](per-visit-overhead-plan.md)。

## 1. 结论摘要

1. **查询是"读延迟受限"，不是带宽受限，也不是 CPU 受限。** SIFT 1M/0.99 每查询发出
   **3 495 次** RDMA READ、搬运 **1.81 MB**；SIFT 100K/0.95 为 902 次、464 KB。
2. **单次往返 ≈ 2.2 µs，与 `read_latency_bench` 的 1.7–2.2 µs 一致。** 100K 上 rdma 与 mmap
   的 p50 差 1 106 µs / 902 op = **1.23 µs/op 是纯网络+verbs 增量**，占查询时间的 57 %。
3. **读取策略只控制其中 4.6–5.1 % 的操作**：策略层 `layer_reads` 为 162（1M）与 45.7（100K），
   其余 95 % 是 `QueryEngine` 读的节点记录（header + 512 B 向量）。这就是"中间粒度无优势"的
   真正原因——杠杆不在读策略上。
4. **邻居数据只占流量的 1.1 %**（`neighbor_share=0.0111`）。"过读 slot 造成带宽浪费"这一前提
   在本原型里可忽略：成本是**操作数**，不是字节。
5. IO 深度恒为 1（`post → 忙等 poll → memcpy`），所以 3 495 次往返完全串行，这才是主瓶颈。

## 2. 测量（2026-11-23，本机 loopback `mlx5_0` 100 Gb IB）

| 量 | SIFT 100K / 0.95 / ef 36 | SIFT 1M / 0.99 / ef 142 |
| --- | --- | --- |
| 查询数（含 warmup） | 10 000（2 000） | 1 200（200） |
| `layer_reads` / query（策略层） | 45.73 | 162.02 |
| `transport_read_ops` / query | **901.9** | **3 495.3** |
| 其中节点记录读（推算） | 856 | 3 333 |
| `transport_read_bytes` / query | 464 KB | 1.81 MB |
| 邻居字节占比 `neighbor_share` | 1.17 % | 1.11 % |
| p50（RDMA） | 1 952.7 µs | 7 964.4 µs |
| p50（mmap，同索引同查询） | **847.1 µs** | — |
| 每 op 传输成本 | 2.17 µs（=1953/902） | 2.28 µs |
| 链路利用率 | 238 MB/s ≈ 1.9 % | 229 MB/s ≈ 1.8 % |

mmap 与 RDMA 的 `transport_read_ops`、`transport_read_bytes`、`requested_bytes`、
`waste_ratio` **逐项完全相同**（7 215 386 ops / 3 714 651 268 B），差异只在时间——这同时
验证了"传输无关性"（计划 H1）。

## 3. 假设核验

| 假设 | 结果 |
| --- | --- |
| H1 35 µs 是客户端软件开销、不在 verbs 路径 | **证伪**。mmap 只快 1 106 µs，其余 847 µs 中 ~415 µs 仍是本地读（0.46 µs × 902），计算约 430 µs。网络+verbs 增量占 57 % |
| H2 开销落在 `QueryEngine` 的分配/解码/堆 | **不成立**。计算只占 ~22 %；此前"35 µs/次访问"是把 `p50 / layer_reads` 当成了每次访问成本，而每次访问实际对应 ~19 次传输操作 |
| H3 压掉计算开销可放大策略差异 | **不成立**。计算只占 22 %，即使归零，策略可影响的仍是 5 % 的操作 |
| 新增 H4：策略层读不是 transport 读 | **成立**，且是本次最重要的发现 |

## 4. 对"怎样让少读一次往返值钱"的回答

收益 $=\Delta ops \cdot \alpha / T$，其中：

- $\alpha \approx 2.2\ \mu s$ 已经很高（占单 op 成本的全部）；
- $\Delta ops$ 的上限由**策略层操作数**决定：162（1M）/ 45.7（100K），只占 transport ops 的 4.6 %/5.1 %；
- 因此策略侧收益上限 ≈ $45.7 \times 2.2 / 1953 = 5.1\%$（100K），与实测 3.4 % 同量级。

要让这个比值变大，只能改变"策略层操作数 / transport 操作数"这个比例，有三条路：

1. **减少或缓存节点记录读**（占 95 %）：同一查询内按节点去重、跨查询做热点节点缓存、
   或在读邻居时顺带预取邻居记录。这是唯一能把 95 % 的盘子缩小、让 5 % 变重要的方向。
2. **提高 IO 深度**（批量/异步）：3 495 次串行往返压成约 100 批次，查询从 8 ms 降到 ~1 ms。
   但注意这与方向 1 相反——往返一旦被重叠，"少一次往返"立刻贬值。
3. **减少访问节点数**（更小的 ef / 更好的索引）：同比缩小分子分母，不改变比例。

## 5. 偏差登记

- **无 perf**：`perf` 未安装，`perf_event_paranoid = 3`，无 sudo，`valgrind`/`gdb` 也缺失。
  P2 的采样改为"transport 计数器 + mmap/rdma 差分"，未做函数级归因。结论不依赖函数级归因
  （问题已定位到"哪一类读占多数"），但若要继续优化 `QueryEngine`，需要先解决工具权限。
- 1M 格使用 200 条 warmup（正式协议为冷 1000 + 预热 2000），只用于操作数统计与 A/B，
  **绝对 p50 不与报告 §4.2 比较**。
- 1M 上本次 B3 相对 B1 的 p50 差为 +11.7 %，高于正式战役的 +3.6 %，属预热窗口不同；
  计数差异（+104.6 策略层读/query）与正式战役（+125.5）同量级。

## 6. 复现

```bash
./build/storage_server --index data/real/sift/index_n100000_M16_seed42.bin \
  --transport rdma --rdma-connection ib --bind 127.0.0.1 --port 18615

./build/baseline1_experiment --transport rdma --index data/real/sift/index_n100000_M16_seed42.bin \
  --queries data/real/sift/sift_query_timing.fvecs --warmup 2000 --ef-search 36 --k 10 \
  --dataset sift --label prof_rdma_B1 --read-strategy baseline1 --cache-capacity 100000 \
  --workload query --host 127.0.0.1 --port 18615 --ib-device mlx5_0 --ib-port 1 \
  --rdma-connection ib --out out/profiling/per_visit/rdma_B1_pq.csv \
  --summary-out out/profiling/per_visit/rdma_B1_summary.csv
```

对照跑把 `--transport` 换成 `mmap` 并去掉 `--host/--port/--ib-*`。产物在
`out/profiling/per_visit/`。
