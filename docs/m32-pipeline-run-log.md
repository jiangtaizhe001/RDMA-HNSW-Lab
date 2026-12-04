# M=32 全流程运行记录（串行后台，2026-11-28 起）

对应 [m32-full-campaign-plan.md](m32-full-campaign-plan.md)。本文件记录**实际执行方式**与
对计划的偏离，供最终报告引用。

## 1. 驱动方式

- 单一脚本 `scripts/run_m32_pipeline.sh`，`setsid nohup` 后台串行执行
  A → B2 → C（c1000 / c100000 / capacity）→ D → E（mixed 100K / 1M / 会话2 / checkpoints）
  → F（concurrency）→ G（种子 43/44）。
- 全局串行锁：`out/real_data_rdma/status/lock`（`flock -n`；与 M=16 流水线、B1 阈值扫描共用）。
- 幂等：每个步骤成功后写 `out/real_data_rdma/status/<name>.done`，失败写 `.failed`；
  重跑同一命令会跳过已完成步骤。`must` 包装器保证**失败即停**。
- **无任何墙钟上限**：活动命令统一 `--run-timeout-s 0`（该参数为 0 时 `subprocess` 的
  `timeout=None`），构图、校准、分析均不使用 `timeout` 命令。
- 日志：`out/real_data_rdma/logs_m32/<step>.log`；流水线总日志
  `out/real_data_rdma/logs_m32/pipeline.log`。

## 2. 资产复用矩阵（尽量不重建、不覆盖）

| 资产 | 处理 | 依据 |
| --- | --- | --- |
| SIFT 100K / 1M M=32 索引 | **复用**，仅重跑头解析 + `check_prefix_index` 门禁 | sha256 `cebaf761…` / `843b7f42…` 与既有校准记录的 `identity.inputs.index` 一致 |
| SIFT 0.95 预算 | **复用** `n100000_M32/calibration.json`（R=29）与 `n1000000_M32/calibration_topup.json`（R=42，已通过两个划分） | 二进制身份 `baseline1_experiment=d0c698e5…` 与当前 `build/` 一致 |
| SIFT 0.99 预算 | **新测**（`*/q99/calibration.json`），不覆盖旧 `calibration.json` | 计划 §6.2 |
| GIST M=32 索引 | **新建**（无历史）；10K/100K/1M，M=32/efC=200/seed42 | 计划 §5.1 |
| GIST 查询划分与 GT | **复用**（与 M 无关） | `prepare_real_dataset.py` 产物 + SHA256SUMS |
| 更新日志 / 检查点 GT | **复用**（与 M 无关） | `data/real/sift/updates/*_k100.fvecs`、`checkpoint_gt_n{100000,1000000}/` |
| B1 十规模阈值 | **复用**已完成结果 | `docs/m32-threshold-report.md` |

合并产物 `out/real_data_rdma/{sift,gist}/n*_M32/calibration_m32_q95q99.json` 由
`scripts/merge_m32_calibration.py` 生成：逐条校验索引 sha256，记录每条来源文件的哈希与
`eval_split_reused` 标记，源文件保持只读不覆盖。

## 3. 对计划的偏离（预注册范围内的执行细化）

1. **top-up 自动化**：新测预算若在独立质量划分上未达标，脚本自动调用预注册阶梯
   （`--top-up`，R+1/2/5/10/20/35/50 %），结果写 `calibration_topup.json` 并标
   `eval_split_reused`；合并时优先采用 top-up 结果。已通过质量划分的目标不受影响。
2. **GIST 0.99 缓冲规则**：校准目标为 0.992，合并时映射到 `0.99` 键，质量集只做事后复核
   （计划 §6.2 / 风险 R3）。若 0.992 仍未达标，top-up 阶梯会自动抬高并如实记录。
3. **GIST 1M/0.99 降级执行**：单独活动 `gist_n1000000_M32_static_q99_c1000`，只跑
   `B1,B3,G48`、3 次（风险 R2）。`gist_n1000000_M32_static_c1000` 只跑 0.95 档。
4. **冒烟**：`SMOKE=1`（默认）先跑 GIST 10K 全链（构图 → 校准 → 2 配置 × 1 次），
   用于在 ~10 min 内验证 RDMA 服务端/客户端、质量门与账本；可用 `SMOKE=0` 跳过。

## 4. 阶段与产物

| 阶段 | 步骤前缀（`status/*.done`） | 产物目录 |
| --- | --- | --- |
| A | `m32_index_*` | `data/real/{sift,gist}/index_n*_M32_seed*.bin` + `status/m32_index_*.json` |
| B2 | `m32_calib_*`、`m32_topup_*`、`m32_merge_*` | `out/real_data_rdma/{ds}/n*_M32/` |
| C | `sift_*/gist_*_M32_static_*`、`*_capacity` | `out/real_data_rdma/<campaign>/` |
| D | `*_M32_ladder` | 同上 |
| E | `*_M32_mixed`、`*_mixed_s2`、`*_M32_checkpoints` | 同上 |
| F | `*_M32_concurrency` | 同上 |
| G | `m32_index_sift_n1000000_seed{43,44}`、`sift_n1000000_M32_seed{43,44}` | 同上 |

每个活动结束后自动执行 `analyze_real_rdma.py <campaign>`（失败不阻塞后续，单独记
`analyze_<campaign>.failed`），全部结束时执行 `summarize_real_rdma_campaigns.py` 并写
`status/m32_pipeline.done`。

## 5. 查看与恢复

```bash
tail -f out/real_data_rdma/logs_m32/pipeline.log            # 阶段级进度
ls out/real_data_rdma/status/*.done                          # 已完成步骤
ls out/real_data_rdma/status/*.failed                        # 失败步骤
find out/real_data_rdma/<campaign>/runs -name completed.json | wc -l   # 单元进度
```

恢复：直接重跑 `scripts/run_m32_pipeline.sh`（不加 `--force`），已完成步骤自动跳过；
活动内部由 `completed.json` 续跑。

## 6. 双峰修复轮（2026-12-02 → 12-03）

原活动有 12 个格被分析器标为状态双峰。根因是服务端/客户端未绑定 CPU，随机落到
非网卡本地 NUMA 节点（详见 `docs/m32-bimodality-repair-plan.md` 与报告 §12）。修复轮：

- 驱动 `scripts/run_m32_pinned_repair.sh`，全部活动加 `--pin-cpus auto`
  （`mlx5_0` 的 `local_cpulist=0-17,36-53`），服务端与客户端同集并断言。
- 10 个 `*_pinned` 活动、413 次运行，24.4 h，0 失败；每次运行的 `meta.json` 均带 `cpus`。
- 结果：10 个活动的 `analysis/state_split.csv` 全为空（分析器只写检出的双峰行）→
  12 个格全部恢复单档；报告相应格改用 pinned 数据并标 †。
- 汇总：`python3 scripts/summarize_m32_campaigns.py`（`REPAIR` 映射 + 完整性门禁）。
