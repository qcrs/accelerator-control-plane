# 演示验收报告 / Demonstration Validation Report

本报告由 `python -m demo.report` 从完整实测目录生成；表中 PASS 均经过离线证据复核。

**验收范围：同一 ARM64 物理主机、多个真实终端窗口、独立无卡容器和真实 TCP Runtime。不是跨物理主机验收。**

## 完整执行矩阵 / Full execution matrix

60 个必测组合均有本轮真实通过证据：完整扫描中的 57 个未改变计算组合，加上 CoreX API 的 Native/Standalone/Managed 三条路径重新执行。原始单次扫描为 59/60；动态时钟固定值断言失败的原记录未修改。这里只替换该 API 家族的验收引用，没有降低计算档位或数值容差。复用的计算二进制、输入、参考和 Runtime 相同，具体哈希及原始/重验目录保存在机器可读 summary 中。

| 后端 / Backend | 实验 / Experiment | 档位 / Profile | Native | Standalone | Managed |
|---|---|---|---|---|---|
| corex | api | smoke | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/api-clock-validation-20261209T053355/corex-native-api-smoke) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053355-corex-fdcc30) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053416-corex-619eb0) |
| corex | transformer | smoke | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/corex-native-transformer-smoke) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052016-corex-0ead68) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052311-corex-e5e2fc) |
| corex | transformer | medium | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/corex-native-transformer-medium) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052024-corex-933d05) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052330-corex-54f1c7) |
| corex | transformer | large | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/corex-native-transformer-large) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052035-corex-cd90ce) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052350-corex-de6fae) |
| corex | image | smoke | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/corex-native-image-smoke) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052115-corex-b42b6a) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052431-corex-443ffd) |
| corex | image | medium | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/corex-native-image-medium) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052120-corex-92a040) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052447-corex-c436ad) |
| corex | image | large | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/corex-native-image-large) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052126-corex-706e20) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052504-corex-f53cee) |
| corex | kmeans | smoke | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/corex-native-kmeans-smoke) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052133-corex-e5eeee) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052521-corex-f9ab8b) |
| corex | kmeans | medium | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/corex-native-kmeans-medium) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052137-corex-5ef184) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052537-corex-73ef03) |
| corex | kmeans | large | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/corex-native-kmeans-large) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052145-corex-fd9a82) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052555-corex-5e4a01) |
| mlu | api | smoke | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-api-smoke) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052814-mlu-d1c7c8) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053053-mlu-c04fb8) |
| mlu | transformer | smoke | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-transformer-smoke) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052829-mlu-bf47f7) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053119-mlu-f9db2a) |
| mlu | transformer | medium | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-transformer-medium) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052834-mlu-4a8100) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053134-mlu-52e59c) |
| mlu | transformer | large | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-transformer-large) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209052844-mlu-af4a04) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053154-mlu-75f7d1) |
| mlu | image | smoke | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-image-smoke) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053006-mlu-036134) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053325-mlu-96ba8f) |
| mlu | image | medium | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-image-medium) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053011-mlu-7555dc) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053342-mlu-107b2b) |
| mlu | image | large | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-image-large) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053018-mlu-b6ef19) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053358-mlu-61f971) |
| mlu | kmeans | smoke | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-kmeans-smoke) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053028-mlu-6a17ae) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053420-mlu-5ed0e7) |
| mlu | kmeans | medium | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-kmeans-medium) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053033-mlu-09327f) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053434-mlu-6a68f5) |
| mlu | kmeans | large | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-matrix-20261209T051945-3246/mlu-native-kmeans-large) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053038-mlu-4b314a) | [PASS](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/demo-1209053450-mlu-561446) |

## API 实测覆盖 / Executed API coverage

计数来自真实调用跟踪。编译器隐式注册 hooks 不冒充公共 API；每个源程序保留自己的数值/行为断言。

| Backend | Mode | Executable cases | Observed unique public APIs |
|---|---|---:|---:|
| corex | native | 7 | 62 |
| corex | standalone | 7 | 63 |
| corex | managed | 7 | 63 |
| mlu | native | 6 | 75 |
| mlu | standalone | 6 | 75 |
| mlu | managed | 6 | 75 |

## 数值与资源 / Numerical results and resource lifecycle

本轮计算复核元素（含三种执行方式及重复档位，不是唯一数据量）：192,153,336；最大记录绝对误差 0.00357055664。不同实验使用各自预先规定的容差，没有性能对比结论。

Transformer 完整校验 Prefill 输出、所有 Decode 步输出、各层完整最终 K/V Cache；Smoke 额外逐阶段及每步 Cache 校验。K-Means 全量标签、距离、中心、统计量与独立 CPU 参考比对；全量 count=N、有限值、最终 inertia 和损失非增另行检查。图像每个设备阶段保留独立 CPU 对照，连通域/渲染属于 CPU 后处理。

所有 Remote 行均保存实际客户端无设备/无 SDK、Native 负例、计算地址、服务端身份、native launch/sync、前中后 Session 及清理证据。Managed 还保存 Workload/Pod/Lease UID、实际注入、Released、无残留 Claim 和完成后的新鲜 Endpoint 观察。

## 调度和独立部署 / Scheduling and independent deployment

- P01–P06：[acceptance-scheduling-20261209T050206-e71c](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-scheduling-20261209T050206-e71c)。包含真实异构任务重叠、唯一 Claim 竞争、已评估 Unschedulable 的等待任务、无平台 Lease 的外部会话及 UntrackedSessions、释放后重新分配。
- 无控制面计算依赖的 Docker server + Direct CLI：[acceptance-standalone-20261209T051548-0f51](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/acceptance-standalone-20261209T051548-0f51)。两后端均实测；单卡维护窗口先确认空闲、停止对应 K3s server，完成后恢复原副本及端口转发。
- P09 初轮双终端历史记录：tmux 会话 `accelerator-demo-v2-20261209`；原始终端与 Observer 数据位于 [/home/lvtong/vGPU/vGPU/accelerator-control-plane/docs/evidence/demo-v2-20261209](/home/lvtong/vGPU/vGPU/accelerator-control-plane/docs/evidence/demo-v2-20261209)。Session Hold 明示为已完成 Kernel 后的会话持有，未冒充持续设备计算。

## 软件回归 / Software regression

`make verify`、`go test -race ./...`、真实 envtest、既有 Python 验证测试及 CLI/证据反例测试的原始日志分别保存，不与硬件结果混算。

## 环境边界及失败证据 / Boundaries and retained failures

缺少第二台物理主机：跨物理主机资格 BLOCKED。没有匹配的本地 Device Plugin 可分配资源：P07 SKIP。P08 是非默认可选停服场景。二者均未冒充本轮 P0 计算通过。

早期失败包含归约语义、异步上传顺序、causal mask 精确零、镜像 manifest 权限和事后日志轮转；原始日志、结果和失败矩阵保留。最终结果只计入修正后本报告列出的完整执行。历史成功未替代本轮必测项。

机器可读明细：`DEMO_VALIDATION_SUMMARY.json`。启动、清理、离线镜像身份和复现步骤见 `README.zh-CN.md`、`DEMO_RUNBOOK.md`。初轮 P09 的 tmux 记录保留为历史证据；当前入口是独立全屏终端工作台，见 `TERMINAL_GUIDE.md`。

## 保留算子回归 / Retained operator regression

旧 `operators_app.h` 的两后端 Smoke/Medium/Large Native + Standalone 共 12/12 通过；9 个已输出张量另与系统 G++ CPU reference 全量比较，其余阶段保留程序内 CPU 检查。原始目录：[operator-regression-20261209T053912](/home/lvtong/vGPU/vGPU/accelerator-control-plane/results/operator-regression-20261209T053912)。

## 统一资源视图与离线交付 / Unified inventory and offline delivery

`devices` 与 Monitor 汇总同一控制面下的各 Endpoint；单个 Endpoint 可用 1 与全平台合计不同。`interactive` 中 `use corex|mlu|both` 选择后端，后续 `run` 使用该选择，Managed 的实际分配仍由现有 Controller 完成。注册型号/设备 ID 与实时可用状态分别标注来源；任一观察过期时汇总可用为 Unknown，不根据窗口数量增加容量。

最终 CLI 镜像、业务/Runtime/Controller 镜像及验收时使用的版本由 `dist/demo-v2-20261209/images.json` 列出。离线源码、镜像、原始证据和 SHA256 校验清单见 `dist/demo-v2-20261209/DELIVERY_MANIFEST.json`；解包说明见同目录 `OFFLINE_README.txt`。凭据单独提供，未打包。

最终软件及受限 CLI 容器执行记录：`docs/evidence/demo-v2-20261209/software-summary.json`。

最终实时资源快照与回收复核：`docs/evidence/demo-v2-20261209/final-state/summary.json`。

## 源码审查范围 / Source review

- `demo/`、`demo.sh`：API 资产清单、真实计算、两种执行模式、统一双语终端、环境检测、日志/证据校验和离线交付。
- `examples/compute-suite/build.py`、`common.h`：复用构建并加入新应用；修复实测 CNCC 最大误差归约问题，短任务观测持有明确标注。图像算法和既有算子保留。
- 两个 Runtime 的既有 server 文件：仅在真实 module/launch/sync 路径补轻量事件；沿用现有协议、Shim、资源生命周期和控制面。
- 三个仓库的基线 HEAD、原工作树差异和最终完整差异分别见 `docs/evidence/demo-v2-20261209/baseline/repositories.json`、`source-provenance.json` 与交付包 `repositories.json`；验收目录保留当时提交前工作树的来源哈希，原有改动在基线中单独记录。

## 全屏终端升级 / Terminal application

当前 `./demo.sh` 直接打开工作台；支持菜单提交、任务/日志切换、节点与启动命令页。`observe` 使用同一界面展示服务端，`demo-docker.sh` 使用非特权工具容器；未添加运行依赖。

首版终端实测：两个独立 PTY 的 CoreX Managed API 完整操作流、MLU Managed K-Means Medium（1,000,000 样本）操作流，以及 Docker 界面退出后后台验收继续并完成的 CoreX API。当时源码和 CLI 镜像通过 49 项软件测试。原始过程、结果和真实快照位于 `docs/evidence/terminal-ui-20261209/`；当前简化入口见下节及 `TERMINAL_GUIDE.md`。

多节点 Pod/Service/Node 映射已做软件测试；当前真实环境仍只有一台 Node，未扩大跨物理主机验收声明。

## 当前三页简化终端 / Current simplified console

当前只保留主页、本机日志、远端说明三页。主页选卡和任务后直接启动，演示档位已固定；同屏显示统一控制面的可用、占用、等待与回收。默认平台演示复用真实 P04 验收，让 A 持有会话、B 被控制面判定等待，释放后 B 接续。

CoreX 主机终端与 MLU 非特权 Docker 终端两条真实平台演示均通过；Docker 界面在 B 等待时退出后，后台验收继续并完成。另实测 CoreX API 的一键运行及本机日志。当前源码与最终镜像均通过 52 项软件测试。

网络读取移到界面内单个后台线程；节点信息缓存 30 秒，常规动态刷新使用 2 次 kubectl 调用。真实占用期间页面切换实测约 4–7 ms，仅为本机 CLI 响应检查，不是加速器性能比较。原始执行、状态快照、查询成本与日志见 `docs/evidence/simple-terminal-20261209/`。
