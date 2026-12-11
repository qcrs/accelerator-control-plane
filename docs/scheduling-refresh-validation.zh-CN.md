# 调度排队展示与重复执行补验

日期：2026-12-10。本次修复基于现有 V4 KVM 部署；详细身份、采样、源码 SHA 和镜像身份见 [补验 JSON](scheduling-refresh-validation.json)，操作见 [现场手册](V4_RUNTIME_GUIDE.zh-CN.md)。

原界面会从调度场景切换到第一个成员 A。A 结束后仍显示 A，B 的排队与自动接续不明显；场景的多成员 summary 也被通用旧矩阵过滤逻辑跳过。第一次运行的真实 A/B/C 证据均为 PASS，但页面无法清楚表达整轮过程。

现在主页保留本轮 Scene ID，统一列出 A/B/C。顶部明确显示各后端“运行 / 排队”数量；编译、等待控制器评估、已评估 Pending、运行、收集/校验、数值 PASS 分开显示。B 必须具有当前 generation 对应的 Unschedulable 决定，且没有 Pod/Allocation，才显示真实排队。A 的 UID 对应 Lease Released、B 的实际 worker 启动后立即记录接续，无须等整轮校验结束。页面保留观测时间；断连显示 STALE。

第二次 Enter → Y 创建新 Scene ID 和新的 A/B/C Run ID，重新编译、重新计算；上一轮 PASS 不作为新一轮结果。退出重开时恢复活动场景，准备阶段尚未创建 Workload 的情况也有回归覆盖。Jobs 仍可选择单个成员查看独立日志。

## 两轮真实验证

使用同一个客户端进程（PID 413671），通过工作台原有 Enter/Y 路径连续发起两轮。使用原 Demo 规模：CoreX K-Means 8 批、CoreX Transformer Large 2 批、MLU Image 16 批；未添加 sleep 或人为占用。

| 轮次 | Scene ID | 持续观测采样 | A worker 结束 | B worker 自动启动 | 结果 |
| --- | --- | --- | --- | --- | --- |
| 1 | `scene-corex-7b9db6541811` | 174 次 | 12:31:08 UTC | 12:31:16 UTC | A/B/C 数值 PASS，Lease Released |
| 2 | `scene-corex-bc23f313b23a` | 196 次 | 12:36:08 UTC | 12:36:18 UTC | A/B/C 数值 PASS，Lease Released |

每轮都实际观察到 B 的 Pending、无冲突 Pod/Allocation、唯一 Claim、B Running，以及整轮完成前可见的 handoff；第二轮的 Scene ID 和三个 Run ID 均不同，显示没有沿用旧结果。

80×24 和 145×38 布局均保存了真实运行截图文本。第二轮排队期间，另开真实 SSH PTY，确认自动恢复当前 Scene ID，显示 B 等待 A、顶部排队数量 1；切换 Logs/Home、Q 退出后后台场景继续，最终 PASS。状态采样、接续证明和数值校验摘要位于宿主机 `bin/demo/scheduling-refresh-validation/two-rounds-evidence.tar.gz`；旧日常场景按原保留规则回收，当前只保留最新完整场景。

软件验证：141 项 Demo 回归通过，其中针对终端、身份和调度的 48 项通过；包含同一界面连续运行、准备期间重开、运行期间重开、拒绝被替换 UID、真实 worker 时间和租约释放等检查。Go 控制器、Runtime 协议与业务算法未修改，本次没有重跑无关的完整算法矩阵。

当前镜像为 `vm-local-9be72620a94a`，两个 Controller 副本就绪，Runtime 活动会话及清理错误均为 0。清理本轮无标签构建中间层后，将四份旧正式 worker 证据逐文件校验后转存宿主机 `dist/ubuntu-client-vm-20261210/local-platform/archives/v4/v4-formal-worker-evidence.tar.gz`，VM 归档索引更新了外部位置，保留的日常场景不变；VM 可用空间约 6.15 GiB。原 Go Controller 二进制 SHA 与基线一致。

更新后的离线包目录为宿主机 `dist/ubuntu-client-vm-20261210/local-platform/release/v4-queue-refresh/`，逐文件校验和构建身份见该目录 `PACKAGE_ACCEPTANCE.json`。原 `release/v4/` 是前一轮基线交付，保留其原始身份。跨物理机迁移与新机完整重装仍需目标环境验收。
