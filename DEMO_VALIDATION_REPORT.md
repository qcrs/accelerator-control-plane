# V3 演示验收报告

本报告由 `python -m demo.report --v3` 从本轮原始证据生成。普通任务、严格独占验收、数值状态和资源回收分开记录。

**总体：PASS。拓扑：Same-host isolated TCP，多窗口模拟两端；未宣称跨物理主机。**

本轮新增 Client 五页、Observer 三页、真实批次与结果留存、YAML 提交、按 UID 取消/恢复、普通并发与严格验收分离、可访问输出映射、分来源日志跟随/暂停/筛选/导出。计算默认无 Hold；旧平台 Hold 机制测试明确单独保留。

## T01–T17

| 编号 | 场景 | 结果 | 证据与说明 |
|---|---|---|---|
| T01 | 两端同版本启动 | PASS | 最终镜像与持卡主机共享 CLI；三个独立 PTY、真实地址和唯一逻辑控制面；[session.json](docs/evidence/demo-v3-20261209/terminals/release/session.json), [images.json](docs/evidence/demo-v3-20261209/images.json), [source-provenance.json](docs/evidence/demo-v3-20261209/source-provenance.json), [cli-version-identity.json](docs/evidence/demo-v3-20261209/cli-version-identity.json), [configure-idempotent.json](docs/evidence/demo-v3-20261209/configure-idempotent.json) |
| T02 | Direct 独立观察 | PASS | 无 kubeconfig 且 PATH 无 kubectl；真实 HTTP/日志，物理工具缺失为 Unknown；宿主机工具另有原始输出；[summary.json](docs/evidence/demo-v3-20261209/direct-no-kubectl/summary.json), [corex-physical.json](docs/evidence/demo-v3-20261209/final-state/corex-physical.json), [mlu-physical.json](docs/evidence/demo-v3-20261209/final-state/mlu-physical.json) |
| T03 | API | PASS | 两后端 Native/Standalone/Managed 共 6 组完整行为检查；未延长 API；[summary.json](docs/evidence/demo-v3-20261209/final-matrix/acceptance-matrix-20261209T092906-fc02/summary.json), [summary.json](docs/evidence/demo-v3-20261209/final-matrix-mlu-2g-complete/summary.json) |
| T04 | Transformer Demo | PASS | 两后端两模式多轮，逐批 Prefill/Decode/KV 独立全量验证，Hold=0；时长是目标并非 SLA；[demo-corex-summary.json](docs/evidence/demo-v3-20261209/demo-corex-summary.json), [demo-mlu-2g-summary.json](docs/evidence/demo-v3-20261209/demo-mlu-2g-summary.json), [calibration.json](docs/evidence/demo-v3-20261209/calibration.json) |
| T05 | K-Means Demo | PASS | N=5M D=32 K=256；CoreX 48 批 8 数据集循环，MLU 3 批；正常提前收敛并逐批校验；[demo-complete-summary.json](docs/evidence/demo-v3-20261209/demo-complete-summary.json), [calibration.json](docs/evidence/demo-v3-20261209/calibration.json) |
| T06 | Image Demo | PASS | CoreX 48×2048² / MLU 24×1024² 不同合成缺陷图，逐批数值与文件校验；[demo-complete-summary.json](docs/evidence/demo-v3-20261209/demo-complete-summary.json), [calibration.json](docs/evidence/demo-v3-20261209/calibration.json) |
| T07 | 双模式对照 | PASS | 同业务二进制及参考；Standalone 无账本，Managed 注入及 UID 对应；另有独立 Docker Server 完整验收；[application-reuse.json](docs/evidence/demo-v3-20261209/application-reuse.json), [summary.json](docs/evidence/demo-v3-20261209/independent-docker-verified/acceptance-standalone-20261209T104225-1b0f/summary.json) |
| T08 | 无匹配本地设备 | PASS | Client 不挂设备/SDK/Socket；K8s allocatable 与原生物理探测分开，Auto 真实选择 Remote；[client-A-page-4.txt](docs/evidence/demo-v3-20261209/terminals/release/client-A-page-4.txt), [nodes.json](docs/evidence/demo-v3-20261209/final-state/nodes.json), [summary.json](docs/evidence/demo-v3-20261209/final-matrix/acceptance-matrix-20261209T092906-fc02/summary.json) |
| T09 | 多任务竞争 | PASS | 两个后端各完成真实 A 活跃、B Pending 无 Pod、A 释放后 B 自动接续、数值及自身回收；[summary.json](docs/evidence/demo-v3-20261209/complete-competition/summary.json), [B-pending.json](docs/evidence/demo-v3-20261209/live-competition/B-pending.json), [summary.json](docs/evidence/demo-v3-20261209/mlu-scheduling-release/acceptance-scheduling-demo-20261209T102342-83fb/summary.json) |
| T10 | 异构独立并行 | PASS | 真实 CoreX/MLU 同时 Running、有 Session 和应用同步事件；任务与输出分离；[summary.json](docs/evidence/demo-v3-20261209/heterogeneous-live/summary.json) |
| T11 | 外部会话占用 | PASS | 真实 Standalone Session → UntrackedSessions → Managed 等待无 Pod → 释放恢复；[summary.json](docs/evidence/demo-v3-20261209/occupation-release/acceptance-occupation-20261209T102238-7463/summary.json) |
| T12 | 通用任务 | PASS | 两后端无 DEMO_EVENT 兼容镜像真实计算，退出 0/Lease Released；平台数值状态 N/A；[summary.json](docs/evidence/demo-v3-20261209/custom-jobs-verified/summary.json), [resume-cli.log](docs/evidence/demo-v3-20261209/custom-jobs-verified/resume-cli.log) |
| T13 | 恢复与取消 | PASS | 两个 Client 实际提交、Q 后继续、重新进入恢复；Pending/Running UID 取消及无关 MLU 保留；[summary.json](docs/evidence/demo-v3-20261209/terminal-cancel/summary.json), [summary.json](docs/evidence/demo-v3-20261209/pending-cancel/summary.json), [summary.json](docs/evidence/demo-v3-20261209/recovery-cli/summary.json) |
| T14 | 日志与结果 | PASS | 实际 Pod UID 日志跟随/暂停/筛选/原文导出，结果逐文件 hash 相同；已完成任务重新采集；[log-export.json](docs/evidence/demo-v3-20261209/terminal-cancel/log-export.json), [logs-results.json](docs/evidence/demo-v3-20261209/logs-results.json), [application-follow.log](docs/evidence/demo-v3-20261209/custom-jobs-verified/application-follow.log) |
| T15 | 宽窄终端与 Docker TTY | PASS | 最终版本 132×42/80×24 PTY、中英双语与英文；取消结果和完整换行输出地址可见；[session.json](docs/evidence/demo-v3-20261209/terminals/release/session.json), [summary.json](docs/evidence/demo-v3-20261209/final-layout/summary.json), [summary.json](docs/evidence/demo-v3-20261209/terminal-cancel/summary.json) |
| T16 | 真实失败与异常 | PASS | 真实 URL 拒绝、日志缺失、1GiB 分配拒绝、短任务漏采和 custom 首次失败全部保留；无数值假 PASS；[summary.json](docs/evidence/demo-v3-20261209/negative-observation/summary.json), [summary.json](docs/evidence/demo-v3-20261209/mlu-device-budget/summary.json), [summary.json](docs/evidence/demo-v3-20261209/final-matrix-mlu-2g-complete/summary.json), [demo-mlu-summary.json](docs/evidence/demo-v3-20261209/demo-mlu-summary.json) |
| T17 | 最终回收 | PASS | 全命名空间无活跃 Workload/Lease/Claim，双 Runtime 新鲜、S0/R0/A1、cleanupErrors=0；[summary.json](docs/evidence/demo-v3-20261209/final-state/summary.json) |

## 计算与档位

V2 规定的两个后端 × Native/Standalone/Managed 共 60/60 组合重新执行；最终 Demo 两后端、两模式、三种计算共 12/12 组合另行执行。每个远程隔离运行都重新通过 `verify_run`，没有用历史成功替代新行为。

| 后端 | 模式 | Demo | 结果 | 产物 |
|---|---|---|---|---|
| corex | standalone | transformer | PASS | [demo-1209093418-corex-065220](results/demo-1209093418-corex-065220) |
| corex | standalone | kmeans | PASS | [demo-1209093509-corex-bd258a](results/demo-1209093509-corex-bd258a) |
| corex | standalone | image | PASS | [demo-1209094421-corex-2c53e7](results/demo-1209094421-corex-2c53e7) |
| corex | managed | transformer | PASS | [demo-1209094728-corex-74ba1b](results/demo-1209094728-corex-74ba1b) |
| corex | managed | kmeans | PASS | [demo-1209094809-corex-60b173](results/demo-1209094809-corex-60b173) |
| corex | managed | image | PASS | [demo-1209095505-corex-8a3c11](results/demo-1209095505-corex-8a3c11) |
| mlu | standalone | transformer | PASS | [demo-1209095729-mlu-6c77e9](results/demo-1209095729-mlu-6c77e9) |
| mlu | standalone | kmeans | PASS | [demo-1209095818-mlu-417236](results/demo-1209095818-mlu-417236) |
| mlu | standalone | image | PASS | [demo-1209095933-mlu-02c990](results/demo-1209095933-mlu-02c990) |
| mlu | managed | transformer | PASS | [demo-1209100110-mlu-53ee1a](results/demo-1209100110-mlu-53ee1a) |
| mlu | managed | kmeans | PASS | [demo-1209100159-mlu-161065](results/demo-1209100159-mlu-161065) |
| mlu | managed | image | PASS | [demo-1209100312-mlu-bd5e03](results/demo-1209100312-mlu-bd5e03) |

规模及参考统一见 `demo/profiles.json` 与每次 `request.json/manifest.json/batches.json`。CoreX 聚类使用 8 组确定性数据循环 6 轮，48 批均真实重新计算并全量复核；MLU 使用 3 个不同批次。提前收敛如实记录。Transformer 重建 Cache；所有轮次检查输出与 KV。图像为不同合成缺陷输入，完整 PGM/CSV/数值结果留文件，代表批次提供已有预览。

计算区间来自 compute_started 到已完成同步，并与原生 launch/sync、观察快照对应。该区间包含必要 RPC/读回及程序内检查，排除排队、上传、容器启动和事后独立 CPU 校验。下表为逐批区间之和，不代表连续占用；批次之间存在输入传输和检查间隔，不计作计算。它用于现场可观察性，不是纯内核耗时或性能基准。

| 后端 | 模式 | 任务 | 批次数 | 实际计算与同步区间之和（秒） |
|---|---|---|---|---|
| corex | standalone | transformer | 2 | 34.29 |
| corex | standalone | kmeans | 48 | 51.05 |
| corex | standalone | image | 48 | 27.97 |
| corex | managed | transformer | 2 | 14.44 |
| corex | managed | kmeans | 48 | 39.5 |
| corex | managed | image | 48 | 6.72 |
| mlu | standalone | transformer | 8 | 43.02 |
| mlu | standalone | kmeans | 3 | 53.06 |
| mlu | standalone | image | 24 | 76.0 |
| mlu | managed | transformer | 8 | 35.99 |
| mlu | managed | kmeans | 3 | 52.37 |
| mlu | managed | image | 24 | 72.53 |

30–90 秒是交互目标，未作为固定时长承诺：CoreX Managed Transformer 约 14 秒、图像约 7 秒，Standalone 图像约 28 秒。本轮保持最多 48 张和已验证图像规模，没有用等待补足；较长的聚类任务用于完整竞争演示。其余具体批间时间和原始事件见 calibration.json。

MLU 最终矩阵由同配置的 29 个成功组合加完整重跑的 1 个 Smoke 组合组成；原始 29/30 扫描保留。独立 Docker 验收使用 Medium 以获得可采样的真实会话；此前短 Smoke 数值通过但未采到活跃观察帧，仍保留为严格验收失败。全部是本轮重新执行的结果。最终 workload 镜像仅补充旧 Hold 入口兼容性，计算应用、输入和参考哈希与完整矩阵/Demo 一致；镜像 ID 按各次 manifest 保留并随包导出。

## 状态、隔离与输出

普通 Managed 任务按自己的 Workload/Pod/Lease UID、exit 和回收判定，不要求整个 Endpoint 归零。严格验收仍核对完整 Runtime 证据和无其他任务时的恢复。Runtime 没有 run-ID handshake，普通任务日志标注 aggregate scope，不把其他 Session 或 Kernel 算到本任务。

Client 不挂设备、SDK 或 Docker Socket；Observer 使用只读数据源。容器内部 /results 与宿主机路径分别记录，PVC 导出前为 Pending export；SSH 下显示实际主机路径。启动配置与文档采用相对仓库路径，内部 /opt 与 /results 是容器契约。

## 环境边界

| 边界 | 状态 | 原因 |
|---|---|---|
| 真实跨物理主机 | BLOCKED | 仅一台持卡主机；本轮验收为同机容器隔离 TCP，多窗口模拟两端 |
| Device Plugin LocalOnly | SKIP | 当前节点无匹配 K8s allocatable；保留既有 LocalOnly 语义，Auto 实测 Remote |
| 30–90 秒连续计算目标 | PARTIAL | 记录逐批真实计算区间之和和间隔；部分 CoreX Managed 任务较快，未用等待补足 |
| 完整模型/任意框架/分布式与性能基准 | OUT OF SCOPE | 按 V3 不实施 |

原始失败、原型矩阵中断与校准尝试保留在 `docs/evidence/demo-v3-20261209/`。最终通过仅引用上面的固定镜像和完整结果集合。三个仓库远端 HEAD、工作树、SDK/Driver/K3s 版本来自 baseline.json；两 Runtime 复用既有实现，本轮主要修改 demo 和图像应用。

启动、三窗口、通用任务、两模式、日志与结果获取：`DEMO_RUNBOOK.md`。完整代码/镜像/配置/预生成参考/证据/校验清单：`dist/demo-v3-20261209/`。凭据不打包。
