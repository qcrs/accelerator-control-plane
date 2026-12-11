# V4 部署解耦与迁移重构验收

日期：2026-12-10。基线：`b6c8a5c`。本次聚焦 KVM 与平台分离、目标地址配置、源码准备和迁移 / 重装入口；不把这些结果等同于 V4 全部界面、日志、调度场景及历史保留矩阵完成。操作说明见 [部署与迁移手册](../deploy/vm-local/README.md)，实际运行摘要、身份及原始日志 SHA256 见 [验收数据](portable-deployment-validation.json)。

## 已落地的边界

- 平台读取一个 Provider / Pool / Endpoint 目标清单，生成客户端连接与实际 `poolSelector`；没有 KVM 地址、固定双后端数量或固定节点名称要求。Endpoint 连接被活动 Lease 使用时，重配置会拒绝改址或移除。
- QEMU / SSH 配置属于宿主机适配层，路径相对于选中的 `vm-config.json`。旧日期目录仅作为现有环境的兼容查找位置。
- Server 默认直接读取本机 Runtime Observation。使用不存在的 VM 配置文件启动真实 Server 观察，两后端仍显示 Healthy，未读取 VM API 或同步 VM 结果。
- 源码任务先读取实际资源状态和兼容组，再运行 SDK 编译器。运行镜像以固定 Base、客户端镜像、ABI、实际二进制和入口 / profile 内容生成指纹；每次任务独立固定配置、Run ID 与镜像引用。
- Docker / containerd 独立检查。现场 Docker 归档导入会产生配置序列化归一化后的不同 ID，因此同时记录两端 ID，并验证全部文件系统层 DiffID、CPU 架构、OS 和有效 OCI config；不能只凭标签或指纹声明导入成功。
- Standalone 源码任务仅使用 Docker，不刷新平台凭据或导入 K3s。Managed 继续使用已有 Controller 和 Lease / Claim，没有新调度器。
- 离线重装包排除运行配置、凭据和 VM 状态，展开工具库的文件链接。冷迁移导出展平 backing chain；SSH 私钥单独提供，原宿主机 QEMU 路径、PID / QMP 状态不进入导入配置。
- 排空按池停止新分配，等待活动任务 / Lease / Claim / Collector。卸载默认只显示计划，执行时校验本安装的 systemd 标记，并保留数据和持卡端驱动 / Runtime。

## 软件及文件格式验证

| 验证 | 结果与边界 |
| --- | --- |
| Python 回归 | 130 项通过：Demo / Terminal / 配置 111 项，VM 内部署与源码流程 14 项，宿主机适配与迁移 5 项 |
| Go | `go test ./...` 通过；控制器分配、注入、租约和观察回归保持通过 |
| Shell / Python 语法 | 新旧部署入口检查通过 |
| 配置 | CoreX-only、MLU-only、不同地址 / 端口、同后端多个 Endpoint、IPv6、ABI 不匹配、离线目标独立显示均有软件验证；多服务器部分属于配置验证 |
| 离线安装包 | 用临时小型包实际生成归档，检查每项 SHA256、重复文件、绝对库链接展开，以及运行配置 / 凭据排除；未重新生成整套大镜像交付包 |
| qcow2 | 用真实 `qemu-img` 建立基础盘与 overlay，写入测试数据后导出、比较内容，断开原基础盘再检查导出盘，通过；属于小型磁盘格式实测，未关闭现有 VM |
| 生命周期 | dry-run 不修改资源；活动 Lease 阻止改址；排空超时保留活动任务和服务；没有在使用中的 VM 执行真实卸载 |

可复现的软件命令：

```bash
bin/demo/venv/bin/python -m unittest demo.test_demo demo.test_v3 demo.test_terminal demo.test_deployment
bin/demo/venv/bin/python -m unittest discover -s deploy/vm-local -p 'test_*.py'
bin/demo/venv/bin/python -m unittest discover -s deploy/vm-lab -p 'test_*.py'
go test ./...
```

## 现有 KVM 的真实计算

拓扑仍是同一物理宿主机的独立无卡 VM，经 TCP 使用宿主机 CoreX / MLU；客户端编译容器不透传设备，也没有宿主机 Docker Socket。所有行均使用 `image / smoke`，实际大小 `64 × 64`。独立数值校验为任务范围验证，不声称每个 Kernel 已与具体 Workload 做原生会话身份关联。

| Run ID | 路径 | 镜像 / containerd | 独立校验 | 回收 |
| --- | --- | --- | --- | --- |
| `source-578c8fcc22cb440498384b1c5058a040-corex` | CoreX Managed | Built / Imported | 24,580 项，0 mismatch | Lease Released，所属 Claim 0 |
| `source-69fe1770858542eba23fd04bbd80bd09-mlu` | MLU Managed | Built / Imported | 24,580 项，0 mismatch | Lease Released，所属 Claim 0 |
| `source-dd71ecb767ef4fdb8320970baff9771f-corex` | CoreX 再编译与再执行 | Reused / Reused | 24,580 项，0 mismatch | Lease Released，所属 Claim 0 |
| `source-b60dbc869f1f4f86b78cc14e2cb7cfe7-mlu` | MLU Standalone | Built / N/A | 24,580 项，0 mismatch | Session cleanup；无平台 Lease |

每次实际执行程序 SHA256 均与本次编译产物匹配，客户端设备列表为空、原生 SDK 不存在、原生负向探针未成功。重复执行行实际运行了编译器，随后复用内容匹配的已有镜像与 containerd 资产。编译器可能生成不同字节的产物，只有内容匹配才会复用。

初次尝试暴露了 K3s CRI 工具隐式读取默认数据目录的问题，修复后又识别出 Docker / containerd 配置归一化的 ID 差异；失败尝试均停在提交前，没有运行旧镜像。这些日志也保留在宿主机 `bin/demo/portability-v4-validation/`，没有计入上述通过行。

成功结果先通过导出文件校验，再清理本次 Workload / PVC 或 Standalone 容器。该次专项验收结束时活动任务 / Lease / Claim 列表为空，两后端 `activeSessions=0`、`cleanupErrors=0`、`healthy=true`。2026-12-10 的后续 V4 清理将这四份正式结果迁至 VM `archives/<run-id>/`，旧构建证据迁至 `archives/legacy-build-evidence/`；映射已更新到验收 JSON。普通旧 Demo 和宿主机结果副本不再保留。当前状态见 [V4 实测报告](v4-validation.zh-CN.md)。

## 尚需目标环境验收

跨物理主机的 TCP / HTTP 可达性、真实设备 / 驱动 / SDK 匹配、新机器全量离线安装、完整 VM 冷迁移后的启动，以及真实 systemd 卸载 / 重装，均未在第二台机器验证。当前 SDK 与工具包仍限定既有 Linux ARM64 环境。新设备型号或新的 SDK / 协议组合需要独立兼容验收。

V4 的完整双端视觉与关键日志重构、A/B/C 大任务竞争与并行窗口、所有应用规模，以及 active/latest 自动保留矩阵，不在本次迁移专项通过声明内；原有相应验收仍须保留并在后续完整 V4 验收中重新核对。
