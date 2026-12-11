# V4 现有 KVM 双端实测报告

日期：2026-12-10。本页记录 12:02 UTC 前的基线验收；后续队列显示与重复执行修复见 [调度补验报告](scheduling-refresh-validation.zh-CN.md)。当前 KVM 范围内，四页客户端、三页只读 Server、日志选项、源码执行链路、真实 A/B/C 调度和日常自动清理已落地并实测。本文不将同物理主机 VM 测试称为跨物理主机验收。启动命令见 [现场手册](V4_RUNTIME_GUIDE.zh-CN.md)，详细身份、时间、SHA256、数值和回收数据见 [验收 JSON](v4-validation.json)。

## 当前部署

- Client：`accelerator-client-vm` 内自己的 Docker、K3s、两个 Controller 副本和任务 Pod。实际客户端设备节点为 0，应用容器检查显示无原生 SDK、无硬件设备，原生负向探针未成功。
- `start-vm-demo.sh client` 在宿主机发起 SSH，在 VM 执行。页首和 Environment 显示真实 hostname、PID、Source root 与 SSH display；宿主机终端承担输入输出。
- Server：`server310p` 直接观察本机 CoreX/MLU 服务和设备，不读取 VM 任务，不同步 VM 结果。宿主机旧控制器在确认无活动 Workload/Lease/Claim 后从 2 副本缩为 0，保留配置和历史；VM 是当前唯一分配入口。
- 两种 Runtime 均已更新到本轮编译镜像：CoreX `arm64-v4-716b10e45770`，MLU `arm64-v4-edd080f9663f`，各 1 个就绪实例。原计算协议和 observation JSON schema 保持兼容，新增真实 HTTP 请求/响应日志；来源明确标记为 controller、server-console、client 或 unknown。
- 最终 VM Controller/CLI 使用 `vm-local-4a12978236a1`，Controller 就绪 2/2；节点 Ready，Memory/Disk/PID Pressure 均为 False。VM 根盘约 9.27 GiB 可用。

## 主要通过项

| 要求 | 实测与边界 |
| --- | --- |
| V01 本地/远端检测 | 实际 VM 无直接设备访问；持卡端厂商工具、HTTP 与 K8s 资源分别展示，Direct 账本 N/A |
| V02–V03 先确定目标再编译 | 两后端 Run ID 在编译前生成；真实目标计划、SDK、命令、产物 SHA、Pod 内程序 SHA、数值校验均有记录 |
| V04 编译失败 | 在隔离源码副本中加入明确编译错误，真实编译器返回 1，无本次 Workload/Lease、无旧程序回退；原应用源码未修改 |
| V05 复用 | CoreX 早期连续两轮观察到重新编译后镜像与 containerd Reused；MLU 固定编译中间文件名后，连续 Managed/Standalone 的实际二进制 SHA 一致并 Reused。字节变化时仍真实重建 |
| V06–V09 竞争与并行 | A/B/C 先分别真实编译；B 在 A 占用后被控制器重新评估为 Pending，无 Pod/Allocation；A 释放后 B 自动执行；C 与 CoreX 的应用计算及有效会话窗口重叠，三者独立数值验证通过 |
| V10 外部占用 | CoreX、MLU 均实测真实外部 Session、UntrackedSessions、禁止新分配、释放后自动恢复；这项使用明确标注的控制探针，不作为大任务算法展示 |
| V11–V13 页面与日志 | Client 四页，Server 三页；日志分类直接可见，S/R/L 分别切分类、Key/Raw、ZH/EN/BI；真实 SSH/本机 PTY 中切页、切后端、切日志并退出均通过 |
| V14–V15 保留与清理 | 连续源码运行后只保留各后端最近完成结果；活动组中已完成 C 仍被保留；完整场景导出/归档通过；旧任务、Pod/PVC 和无引用内容镜像按所有权清理 |
| V16–V17 配置 | 单后端、多兼容 Endpoint、不同地址/端口、IPv6 和离线目标隔离有软件验证；物理多服务器未实测 |
| V18 计算实验 | 本轮真实执行 CoreX K-Means/Transformer、MLU Image、两端 API 探针，以及两端 Image Smoke；原 CPU/Native/Remote 正确性契约保留。没有重跑全部历史尺寸与模式矩阵 |
| V19 退出重开 | 在 A 计算、B 排队期间打开真实双端 TUI、切换日志后 Q 退出；任务继续，重新读取能找到活动任务；不自动把已完成历史作为新运行 |

Server 的 Key 日志使用真实结构化事件，也识别既有 native session/cleanup 文本。MLU 的“断开后开始清理”只表示开始；不会把它写成清理完成。Launch Accepted、Sync Completed、数值 PASS 分开。服务端事件属于实例/观察窗口的 aggregate 数据，没有新增 Workload 身份握手，不伪造每个 Kernel 的任务归属。

## 真实调度场景

场景：`scene-scheduling-demo-20261210t105419-36f5`。现已正式归档到 VM 安装根目录 `archives/`，同组全部成员保留。

| 成员 | 应用与规模 | 独立校验 | 资源 |
| --- | --- | --- | --- |
| A · CoreX | K-Means，5,000,000×32、K=256、最多 50 次迭代，8 个真实批次 | 80,066,048 项，0 mismatch | 自身 Lease/Claim 已释放 |
| B · CoreX | Transformer Large，S=1024、H=1024、4 层、Decode=128，2 个批次 | 21,233,664 项，0 mismatch | 真 Pending 后自动接续，自身资源释放 |
| C · MLU | Image，1024×1024，16 个批次 | 100,679,680 项，0 mismatch | 独立后端并行，自身资源释放 |

保存了 `B-pending.json`、`heterogeneous-overlap.json`、`handoff.json` 和每个任务的 Build/Workload/Pod/Lease/输出。重叠证据包含真实应用计算事件和活动 Session，不以两个 Pod 同时 Running 作为通过条件；不声称采集了单个物理 Kernel 的硬件级时间线。

原 CoreX 48 批 K-Means 的应用执行约 13 分钟，包含大量数据传输，不适合作为现场默认。根据实测改为 8 批，MLU Image 改为 16 批；没有 sleep、假进度或放慢 Kernel。原 48 批输出也用固定的旧计划重新验证了 480,396,288 项，0 mismatch，原 manifest 仍有效，证明改默认配置不改变既有任务的验证计划。

## 最新日常结果和服务端更新验证

宿主机 Runtime 更新后，再次真实运行两后端 Managed Image Smoke，并运行 MLU Standalone Smoke，全部 PASS；每个检查 24,580 项，0 mismatch，容器实际程序 SHA 匹配本次编译。MLU 重复编译产物 SHA 为 `e97a3569c10d87649d7aad68fac3eb363296ea879944148c7c54253fe854de14`，重复任务镜像 Reused。

日常 `source/results/` 最终保留：

- CoreX：`source-1b851d87060748f48c821e511ad9fea0-corex`，Managed，Lease Released。
- MLU：`source-80fd86d3f0e242519b2778aa41269696-mlu`，Standalone，会话已回收，无平台 Lease。

活动 Workload、Lease、Pod/Collector 和 Claim 为 0。保留 1 个已完成 Managed Workload/Pod/PVC/Released Lease，对应 CoreX 最近结果；MLU 最近结果为已停止的独立容器。两种 Runtime 的 `activeSessions=0`、`cleanupErrors=0`、Healthy。

更新后的真实服务日志已捕获 HTTP 请求/200 响应、Native module/launch/sync。日志快照中的 CoreX 为 6 个 accepted launch、9 个 sync，MLU 为 12 个 accepted launch、46 个 sync；这些是指定采集日志中的实际计数，不是永久累计值或性能指标。原始日志及其 SHA 在宿主机 `bin/demo/v4-validation/` 与验收 JSON 中。

## 清理与故障回归

启动、新提交、结束均使用同一套清理入口。正式业务和归档不进入默认 Demo 清理；先核对 UID、命名空间、Lease/Claim、Pod/Collector、导出，再删除。相同兼容后端保留最近完成结果，场景整体保留；没有全局 Docker/containerd prune。

本轮删除了两处旧 `results-host` 的 24 个旧副本/启动目录，清理旧 VM 演示资源和 6 个无引用旧构建工作区；被正式报告引用的旧证据已移至 `archives/legacy-build-evidence/`，映射更新到迁移验收 JSON。新的构建证据直接位于每次 Run ID 的 `build/`，不再为同一次运行复制多套 snapshot。

收尾时还按实际引用删除了本项目 8 个旧 CLI 镜像版本及本轮 Controller 日志所记录的无标签构建中间层；保留当前版本、SDK 和运行 Base，没有全局 prune。两份大体积正式证据转存宿主机 `dist/ubuntu-client-vm-20261210/local-platform/archives/v4/`：`demo-1210080105-corex-410b45.tar.gz` 的完整 SHA256 为 `00d513631847b8cb0fab7e91176dba9c35adff936d890c0eff50d13dbfdfdbc1`；失败轮 A 的 `demo-corex-a-f5f11dc789c7.tar.gz` 已逐文件核对原 manifest，完整 SHA256 为 `06d8127606dd5e793132fc9fd68231cf5fd657c5edd9ef38a7276ffc93ffc5aa`。只有验证成功后才删除 VM 内相应副本；归档索引同步记录外部存储位置。磁盘压力解除后，27 个属于本 Deployment 的终态 Controller Pod 已按 UID 条件清理，当前两个副本均就绪。

一次旧规模场景确实失败：VM 磁盘压力导致 Kubelet 回收了 B 排队镜像，B 随后 Evicted。该轮保留为 FAIL，没有计入通过。修复包含：核对 SHA 后删除宿主机已有副本的 VM 旧安装包、压缩既有正式证据、缩短默认批数、启动前检查节点资源压力，并给当前控制面/CLI、客户端 Runtime 及受管准备镜像设置经 CRI 确认的 pinned 标记。Kubelet 会遵守该标记，但手工 `ctr` prune 不受该标记约束，因此本项目仍只按已确认的引用逐个删除。[containerd 维护者说明](https://github.com/containerd/containerd/discussions/12156)

随后完整 A/B/C 重跑通过。还修复了 Collector 尚在退出导致 latest 延迟、被驱逐的 worker 无日志时无法导出诊断、旧控制器 Pod 导致日志读取失败时阻断产物收集的问题。导出失败仍保留 PVC 供 resume；只在实际导出完成后标记可清理。

## 验证命令与交付

软件验证：132 项 Demo/Terminal/配置/保留测试、15 项 VM 部署/源码测试、5 项宿主机适配/迁移测试、4 项实际 C HTTP 解析测试通过；`go test ./...`、shell 语法和 `git diff --check` 通过。

```bash
bin/demo/venv/bin/python -m unittest discover -s demo -t . -p 'test_*.py'
python3 -m unittest discover -s deploy/vm-local -p 'test_*.py'
python3 -m unittest discover -s deploy/vm-lab -p 'test_*.py'
python3 -m unittest discover -s examples/remote-real-smoke -p 'test_observation_http_native.py'
go test ./...
```

本轮离线交付目录为宿主机 `dist/ubuntu-client-vm-20261210/local-platform/release/v4/`：客户端安装包、独立宿主机 Runtime 镜像包、清单和 SHA256。客户端包通过流式传输生成，避免在 VM 再存一份完整大包；逐文件校验和凭据排除记录为该目录的 `PACKAGE_ACCEPTANCE.json`。交付目录中的清单为最终包身份，不使用历史 V3 包代替本轮源码。

## 尚需目标环境验收

跨物理主机 TCP/HTTP 执行、完整 VM 冷迁移后的目的机启动、新机器全量安装/卸载/重装、其他 CPU 架构或新驱动/SDK 组合仍未实测。当前仅对 Linux ARM64 工具包和现有同物理主机 KVM 作上述通过声明；不能将配置测试或小型 qcow2 测试替代这些验收。
