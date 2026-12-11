# Ubuntu VM 本地平台、双卡任务与离线交付

> 此页保留前一轮部署与测试记录。当前启动、日志选项、页面和自动清理见 [V4 现场手册](V4_RUNTIME_GUIDE.zh-CN.md) 与 [V4 实测报告](v4-validation.zh-CN.md)。迁移、排空和重装见 [部署与迁移说明](../deploy/vm-local/README.md)；这里的主机名、目录和端口均是现场实例。旧任务目录和宿主机结果副本已按 V4 规则清理，正式证据独立归档。

当前 VM 自己运行 K3s、两份 Controller、平台工作台和受管任务 Pod。Controller 源码在 VM 中使用 Go 构建镜像与 vendor 依赖离线编译；Controller 与 CLI 镜像也在 VM 中构建。两张实体卡及原有 Runtime 保留在宿主机，通过 TCP 提供计算，HTTP 提供健康与会话观察。这个拓扑仍是同一物理宿主机上的独立 VM，不是物理跨机验收，也不需要把实体卡交给 VM。

| 组件 | 当前运行位置 / 行为 |
| --- | --- |
| Go 工具链、离线依赖、源代码 | VM `/home/ubuntu/accelerator-platform-local/` |
| 镜像构建引擎 | VM 自己的 Docker；没有使用宿主机 Docker Socket |
| CoreX / Neuware 编译环境 | VM Docker 内的独立 SDK 构建镜像；共用 GCC 11 层，编译时无卡、无网络 |
| K3s、CRD、Controller、Lease / Claim | VM 自己的集群；Controller 两副本 |
| Managed 计算 Pod、产物 Collector | VM 节点 `accelerator-client-vm` |
| CoreX / MLU 原生驱动及 Runtime | 宿主机 `server310p` 原有部署 |
| 宿主机 Server 终端 | 默认只读直连本机 Runtime；显式 `connect` 才建立 VM API 诊断转发 |

VM 的 Pod / Service 网段使用 `10.52.0.0/16` / `10.53.0.0/16`，与原宿主机集群区分。持卡端沿用原宿主机 K3s 的 Runtime 服务与专用端口转发。本轮没有替换宿主机的 Controller、驱动、Runtime 或卡绑定。

## 打开平台

两个宿主机终端分别运行：

```bash
cd /home/lvtong/vGPU/vGPU/accelerator-control-plane
./start-vm-demo.sh client
```

```bash
cd /home/lvtong/vGPU/vGPU/accelerator-control-plane
./start-vm-demo.sh server
```

第一个在 VM 中运行客户端工作台，任务执行节点应为 `accelerator-client-vm`；第二个在宿主机直接观察 Runtime。Server 不依赖 VM 控制面和 VM 结果，结果仅在显式 `sync` 时导出。

直接在 VM 内，也可以完全使用 VM 本地源码启动，不依赖宿主机项目目录：

```bash
cd /home/ubuntu/accelerator-platform-local/source
bash deploy/vm-local/platform.sh
```

## 卡、任务和日志的选择

- 左右键在所有主要页面切换 CoreX / MLU。每张卡分别记住当前运行、待提交应用、规模、模式和日志来源。
- 上下键选择应用；`P` 改规模，首次建议 Medium；Enter 查看说明，`Y` 提交一次。两张卡可以各自提交不同任务。
- `2` 显示当前卡的运行记录；Enter 查看已有任务，不会重新提交。切换卡不会覆盖另一张卡的运行和结果。
- `3` 查看当前卡、当前 run ID 的日志。应用日志绑定 Workload / Pod UID；`S` 切换 Application、Runtime、Controller、Events、Launcher。
- 切换卡、任务或日志来源后，旧异步响应不能覆盖新视图；旧日志错误也不会挂到另一张卡下面。
- Runtime 日志按所选任务的真实目标选择后端，使用持卡端只读凭据。它仍是后端汇总时间窗口，不宣称每条 Native Session 都与一个 run ID 严格绑定。
- `5` 查看当前卡的结果。`Q` 退出界面，受管任务继续执行。

## 首页流程与构建记录

`B` 展示实际构建和部署记录：VM 本地 Go 编译、Controller / CLI 镜像构建、CoreX / MLU 业务源码编译与镜像构建、导入 containerd、部署 Controller、远端健康检测。构建记录与任务执行分开；任务使用已经构建好的业务镜像，不显示虚构的“每次正在编译”。

首页 `D` 展开以下阶段，每一步显示实际状态与证据：

1. 任务与镜像准备：应用、规模、模式、实际镜像。
2. 远端检测：Controller 使用 `HTTP GET /v1/observation`，结果写入 `Endpoint.status`，包含健康、容量、会话、清理错误及观察时间。这是健康观察，不代表计算已经通过。
3. 平台接收、容量决策与选卡 / 排队：来自 Workload UID、Decision 和 Conditions。
4. 租约：实际 Lease 阶段、归属 UID、目标 Endpoint；由控制面进行独占预留。
5. 注入与启动：真实 Pod、客户端运行库和控制面选择的 TCP 目标；Pod 创建不等于 TCP 计算成功。
6. 计算与输出：应用的真实计算 / 同步事件；按 `3` 查看该 Pod 输出。
7. 资源回收：该任务自己的 Lease / Claim 释放。当前实现通常先释放卡，再导出和校验产物。
8. 导出与校验：只读 Collector 导出到 VM 结果目录，再执行独立 CPU 参考 / 输出不变量校验。Pod Succeeded 与最终数值 PASS 分开显示。

运行记录按后端分开保存。短暂阶段没有被观察到时显示“未观测”，不补造阶段成功或时间。

## 构建与镜像范围

构建镜像提供 SDK 和编译器，任务源码在使用该镜像创建的容器中编译。编译产物包含主机可执行程序及设备内核代码，随后被放入业务运行镜像。新应用通常只需要编译该应用并构建应用镜像层，不需要重新构建 SDK 镜像、Go Controller 或整个 VM。普通任务每次都会重新计算，复用可执行程序不代表复用旧计算结果。

| 操作 | 编译行为 |
| --- | --- |
| V4 配置下的工作台 Enter / Y 或 `platform.sh run ...` | 源码业务任务先预检并确定兼容目标，再实际编译；API 明示使用已有探针 |
| `platform.sh run-source ...` | 同一套预检、编译及内容匹配镜像流程；`run --reuse-image` 可显式复用已有程序 |
| `platform.sh build-workloads --backends corex --apps image` | 只编译 CoreX 图像应用、构建 / 导入镜像，不提交计算任务 |
| `platform.sh build-workloads` | 批量重建两类后端的 5 个现有示例，用于构建环境验收或批量交付 |

例如，在 VM 中先编译再测试一个任务：

```bash
cd /home/ubuntu/accelerator-platform-local/source
bash deploy/vm-local/platform.sh run-source image --backend corex --size medium
```

另一次使用 MLU：

```bash
bash deploy/vm-local/platform.sh run-source kmeans --backend mlu --size medium
```

终端会先显示 `SOURCE_TARGET_PLAN`，再显示 `COMPILE_COMMAND`（真实 clang++ / g++ 或 cncc 调用）、`SOURCE_TASK_IMAGE`（本次镜像与程序摘要）及正常的 Workload / Lease / Pod / 校验阶段。默认使用 Managed 和独立任务数值校验。编译失败时不会提交旧程序；编译阶段不占实体卡 Lease，镜像身份校验成功后才提交。未选中的应用保留固定 Base 中的版本，程序摘要从实际 Base 采集；本次提交使用独立配置快照固定镜像，不受后续默认镜像切换影响。

`run-source` 当前支持 `image`、`kmeans`、`transformer`；`--backend both` 会为两类卡分别编译所选程序，再分别运行。源码修改需在 VM 本地源码目录进行：`image` 的 `.cu` / `.mlu` 在 `examples/compute-suite/`，`kmeans`、`transformer` 在 `demo/`，共享头文件变化也会进入源码摘要。源码不变时重复编译可能得到相同二进制 SHA256，这不代表没有执行编译器。

全新的任意程序仍需要登记源码、编译方式、启动参数及输出校验，当前不是通用源码上传平台。`api` 使用已有探针，不能通过 `run-source` 宣称已经重编。BANG C 是编程语言，MLU 的编译入口是 `cncc`；CoreX 使用当前 SDK 的 `clang++ -x ivcore`。构建记录页面 `B` 按最近更新时间显示，宿主机工作台会随结果同步刷新这些记录。

在 VM 的 `source` 目录运行：

```bash
bin/demo/venv/bin/python deploy/vm-local/build.py
bin/demo/venv/bin/python deploy/vm-local/deploy.py
```

Controller 使用 `Dockerfile.offline`，Go 构建禁用网络并使用 vendor。构建摘要保存在 VM 根目录 `build-summary.json`，详细记录在 `evidence/`。

业务源码也可以在 VM 内离线编译。在 VM 的 `source` 目录运行：

```bash
# 批量重建两类卡；可用 --backends 和 --apps 选择范围。
bash deploy/vm-local/platform.sh build-workloads
```

该命令默认编译 `image`、`operators`、`transformer`、`kmeans`、`hold`；指定 `--apps` 时只编译所选程序。它生成新的业务运行镜像并直接导入 VM containerd。全部导入成功后才更新工作台配置中的镜像与程序 SHA256。重开工作台后提交任务即使用新镜像；按 `B` 可查看真实构建记录。详细命令、源码摘要、工具版本和日志在 VM `evidence/workload-build-<timestamp>/`，最新摘要为 `workload-build-summary.json`。

| 镜像 / 环境 | 用途 | 是否需要实体卡 |
| --- | --- | --- |
| CoreX SDK 构建镜像 | CoreX 4.4.0 编译器、必要头文件和链接库、GCC 11 | 本次 5 个程序纯编译不需要 |
| Neuware SDK 构建镜像 | 本机匹配的 Neuware 3.5.2 / CNCC、必要头文件和链接库、GCC 11 | 本次 5 个程序纯编译不需要 |
| 业务运行镜像 | 新编译程序、远程客户端库、CPU 校验参考；不含编译 SDK | VM 不需要卡，计算经 TCP 交给持卡 Runtime |
| 持卡 Runtime | 原生驱动与 SDK 上的实际设备计算 | 需要匹配的实体卡与驱动 |

构建容器使用只读源码、独立输出目录、无网络和普通 UID，没有透传 GPU/NPU。构建镜像仅导入 Docker，避免在 K3s 再存一份；VM 裸机 `/usr/local` 不重复安装整套 SDK。运行镜像与构建镜像分开是正常做法，参见 [Docker 多阶段构建说明](https://docs.docker.com/build/building/multi-stage/)。此前迁入的业务镜像只有运行环境，欠缺的是配套业务 SDK 构建镜像。

这里的 SDK 是经过现有业务编译验证的精简范围，省略无关 DNN / BLAS / NCCL、调试器和 MLIR 开发套件，不能宣称提供所有厂商开发功能。远程客户端库、API 探针和持卡 Runtime 沿用已验收产物，未由上述命令重新编译。原生可执行文件只做编译 / 链接验证，不在无卡 VM 执行原生计算。

需要测试编译后的任务时：

```bash
bash deploy/vm-local/platform.sh run kmeans --backend corex --mode managed --size medium --verification job
bash deploy/vm-local/platform.sh run image --backend mlu --mode managed --size medium --verification job
```

这两条命令实际提交任务到 VM 控制面，由远端实体卡计算；不是无卡编译测试。数值校验、Pod 镜像 / 程序摘要、租约释放等证据写入各自 `results/<run-id>/`。另一个工作台可以同时观察。

## 空间安排

保留原 40 GiB VM 系统盘，不启用额外 96 GiB 磁盘。宿主机两套完整 SDK 约 10.4 GB，本次没有整套复制；两个构建环境共用 GCC 层，合并导出归档约 303 MB。归档大小不等于解压后的磁盘占用，实际余量用 VM 内 `df -h /` 查看。

此前 VM 约 30 GB 占用主要是 Docker 构建镜像存储、K3s 运行镜像存储及离线归档并存。SDK 构建镜像只进 Docker；构建后的业务镜像流式导入 K3s，避免再生成一份大 tar。新完整交付包流式输出到宿主机，避免在 VM 再存一份完整发行包。本轮保留已有缓存及历史交付文件，没有全局清理。

## 离线包与迁移

当前支持按任务编译的新交付文件名为 `accelerator-platform-arm64-ubuntu22.04-sdk-source.tar.gz`，附 SHA256 和包内 `PACKAGE_MANIFEST.json` / `SHA256SUMS`。包内包含源码、vendor、Go 工具链、Docker / K3s 工具、GCC 与两类 SDK 构建镜像、业务 / Client / Runtime 镜像、本地构建的 Controller / CLI 与业务镜像、CPU 校验参考和安装脚本。旧的无 SDK 包及仅支持批量编译的 `-sdk.tar.gz` 包仍保留。

不包含当前 VM 的 K3s 数据目录、管理员 kubeconfig、操作 token、SSH 私钥或 iBMC 凭据。目标机器生成自己的控制面身份与 CLI 凭据。K3s 系统镜像的处理方式参考官方 [离线安装说明](https://docs.k3s.io/installation/airgap)。

在新的 Linux ARM64 / Ubuntu 22.04 目标目录解压后：

```bash
bash source/deploy/vm-local/install.sh --check > bundle-check.log
cp targets.json targets.local.json
# 在 targets.local.json 配置目标持卡主机实际可达的 TCP / HTTP 地址。
bash source/deploy/vm-local/install.sh
bash source/deploy/vm-local/platform.sh
```

`install.sh --rebuild` 可用包内源码和镜像离线重建 Controller / CLI 及上述 5 类业务应用。远端原生日志需要另行提供只读的 `credentials/remote-runtime-reader.json`；没有该凭据时，任务及本地平台日志仍可运行，远端原生日志明确显示未配置。

当前控制与任务链路已在这台 VM 实测；另一台干净机器上的完整重装需在目标环境进一步验收。原宿主机控制面仍保留，两个集群的 Lease 账本不共享。本轮统一从 VM 控制面提交任务，避免另一套控制面同时分配同一张实体卡。

## SDK 补齐后的实测结果

两套构建容器均已在无设备、禁用网络的条件下编译 5 个业务程序。以下任务使用这次 VM 编译产物制作的新镜像；运行程序 SHA256 与编译记录逐一匹配。

| 后端 / 应用 | Run ID | 独立数值校验 | 租约 |
| --- | --- | --- | --- |
| CoreX / KMeans Medium | `demo-1210072300-corex-2e6ba7` | 2,000,288 个元素，差异 0，PASS | Released |
| MLU / Image Medium | `demo-1210072313-mlu-553f10` | 1,573,120 个元素，差异 0，PASS | Released |

两项任务 Pod 均位于 `accelerator-client-vm`，本地设备列表为空，业务运行镜像不含 SDK。VM 裸系统也没有复制厂商 SDK；SDK 只在构建容器中。原宿主机 Controller / Runtime 的 Pod UID、镜像与重启次数保持一致，实体卡驱动绑定保持一致。

按任务源码入口又进行了两项独立验收：

| 只编译 / 运行的应用 | Run ID | 数值校验 | 租约 |
| --- | --- | --- | --- |
| CoreX / Image Smoke | `demo-1210073901-corex-ce13ce` | 24,580 个元素，差异 0，PASS | Released |
| MLU / KMeans Smoke | `demo-1210073948-mlu-4ae0bf` | 20,080 个元素，差异 0，PASS | Released |

已核验编译命令仅涉及选定应用；实际运行程序 SHA256 与本次编译产物一致，两类运行镜像内全部 5 个程序仍与配置摘要匹配，其他应用没有被替换回旧版本。新增的“编译失败不能提交旧程序”等边界测试 2 项通过，终端相关测试 33 项通过。

完整包约 4 GB，包内文件通过 SHA256 核验，没有当前 VM 的 SSH 私钥或 Kubernetes 访问凭据。新包直接存放在宿主机；VM `release/` 中仍保留之前无 SDK 的历史包。未扩盘，实时余量以 VM 内 `df -h /` 为准。

## 本轮证据位置

- 宿主机汇总：`dist/ubuntu-client-vm-20261210/local-platform/validation-summary.json`。
- 实际双工作台记录：同目录 `evidence/` 和 `ui-acceptance.log`。
- 宿主机结果：同目录 `results-host/<run-id>/`。
- VM 结果：`/home/ubuntu/accelerator-platform-local/source/results/<run-id>/`。
- VM 构建 / 部署 / CLI 镜像验证记录：`/home/ubuntu/accelerator-platform-local/evidence/`。
- SDK 补齐验收汇总：`dist/ubuntu-client-vm-20261210/sdk-build/validation-summary.json`。
- SDK 构建公开日志：同目录 `vm-evidence/`；不包含二进制构建树。
- 新包校验：同目录 `bundle-verification.json`。
- 按任务源码编译验收：同目录 `source-task-validation.json`、`source-task-corex.log`、`source-task-mlu.log`。
- VM 历史无 SDK 交付包：`/home/ubuntu/accelerator-platform-local/release/`。
- 宿主机本次按源码任务交付包：`dist/ubuntu-client-vm-20261210/local-platform/release/accelerator-platform-arm64-ubuntu22.04-sdk-source.tar.gz`，对应 `SDK_SOURCE_SHA256SUMS`；校验结果为 `sdk-build/source-bundle-verification.json`。
