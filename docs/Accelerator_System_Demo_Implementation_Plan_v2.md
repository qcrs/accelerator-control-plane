# 国产异构加速器远程运行与调度系统：演示实现与验收方案

> 交付对象：负责实现的开发 AI（Codex 等）及项目维护者。本文是实施规范，不是已完成报告。目标是在现有三个仓库基础上，完成可重复执行、可现场展示、可独立验收的一套演示系统。优先复用已有实现，不重构核心控制面，不引入额外的计算框架。

## 1. 目标与最终范围

整个演示围绕一条主线：用户提交计算需求，控制面观察本地与远端资源，选择匹配设备，预留资源，注入 Remote Runtime，启动计算容器，返回真实计算结果，最后释放资源。

**最终演示形态：一个统一控制面、两类远端 Runtime Server、一套 CLI 工具、本地与远端各一个独立终端、两种计算执行模式。** 本地终端用于检查客户端环境、提交任务、展示调度及数值结果；远端终端在实际持卡服务器上运行，独立展示厂商设备状态、Runtime 连接、Kernel 执行和资源清理。支持 Standalone（不经控制面调度）和 Managed（经过控制面调度）两种模式，复用同一业务计算应用。远端观测无需另起 Controller、Agent 或 Web 服务。

| 编号 | 实验 | 实施内容 | 优先级 |
|---|---|---|---|
| E1 | API 功能验证 / API Functional Validation | 筛选现有 Runtime、Driver 行为测试，中英文展示 | P0 |
| E2 | Transformer 计算链路 / Transformer Computation | 增强并行 Kernel，完整多层 Block，Prefill-like/Decode-like KV Cache | P0 |
| E3 | 图像缺陷检测 / Image Inspection | 复用现有真实图像流水线，完善输入、结果和容器化 | P0 |
| E4 | 大规模 K-Means 数据分析 / K-Means Data Analysis | 标准化、聚类、归约、收敛、异常评分和可视化 | P0 |
| E5 | 平台资源调度 / Resource Scheduling | 资源观察、无本地设备、选择、竞争、外部会话占用、释放 | P0 |
| E6 | 演示交付 / Demo Delivery | 统一容器镜像、启动脚本、本地/远端双终端、独立检测、双执行模式、日志和报告 | P0 |

明确不做：独立大规模 Transfer 实验、带宽/延迟/吞吐率/性能对比、CNN/完整模型推理、PyTorch/vLLM/SGLang 适配、分布式算法、跨设备 Collective、模型切分、Web 前端、运行中迁移和新虚拟化机制。内存传输、TCP 通信、同步等仍需在 API 测试和实际计算应用中验证，不另设实验。

## 2. 现有仓库与事实基线

三个仓库：

- [mlu-remote-runtime](https://github.com/qcrs/mlu-remote-runtime)：CNRT/CNDrv Shim、BANG C 编译器注册、远端 Module/Kernel 执行、API 台账与行为测试。
- [x-remote-runtime](https://github.com/qcrs/x-remote-runtime)：CoreX CUDA Runtime/Driver、CRX9/V3 TCP、普通 CUDA-style Kernel、SDK 打包、API 台账和测试。
- [accelerator-control-plane](https://github.com/qcrs/accelerator-control-plane)：Kubernetes CRD、Provider/Allocator、LocalFirst、Lease、Runtime 注入、健康/会话观察、真实 K3s 验收及计算应用。

主要开发与交付放在 `accelerator-control-plane`。两个 Runtime 仓库仅在复用行为测试、补充必要的轻量服务端执行观测、发现确实阻塞任务的 Runtime 缺陷或必要构建适配时修改；不要在控制面中重复实现 RPC 或绕过既有 API。保留已有改动和证据，不覆盖用户未提交文件。

### 2.1 必读代码与资料

| 仓库内路径（控制面，除非注明） | 用途 |
|---|---|
| `cmd/manager/main.go`、`internal/provider/{corex,mlu,local}/` | 当前 Adapter 注册与 RuntimePlan |
| `internal/controller/endpoint_observation.go`、`internal/provider/observation/` | 真实远端健康及会话状态 |
| `api/v1alpha1/*_types.go`、`internal/contracts/`、`internal/allocation/`、`internal/inventory/` | 实际字段、状态机、原子独占、容量计算 |
| `config/samples/{corex,mlu}-remote.yaml`、`config/samples/{corex,mlu}-remote-server.yaml` | 真实服务地址、设备、镜像注入和 Workload 样例 |
| `config/default/`、`config/manager/manager.yaml`、`Dockerfile` | 控制面容器及 K3s 部署 |
| `runtime/images/Dockerfile.{client,server,workload}`、`runtime/patches/` | Runtime 镜像、观察补丁和依赖闭包 |
| `scripts/build-remote-validation.sh`、`scripts/build-remote-images.py`、`scripts/prepare-k3s-validation.py` | 构建、离线打包、部署与回滚 |
| `examples/remote-real-smoke/{run.sh,verify.py,k3s_suite.py}` | 实际 K3s 生命周期及严格 PASS 判定 |
| `examples/compute-suite/{common.h,operators_app.h,image_app.h,build.py,verify.py,audit.py,presentation.py}` | 现有真实计算、CPU 参考和产物生成 |
| `docs/remote-observation-and-validation.zh-CN.md`、`docs/k3s-validation-report.zh-CN.md` | 观察语义、现有真实验收范围 |
| `docs/platform-correctness-review.zh-CN.md` | 更新后的平台正确性验收 |
| `mlu-remote-runtime/compat/api-ledger.csv`、`compat/behavior-coverage.csv`、`workloads/README.md` | MLU API 及 Workload 证据 |
| `x-remote-runtime/compat/cuda-api-ledger.csv`、`docs/PROJECT_STATE.md`、`docs/REAL_WORKLOAD_COMPATIBILITY.md` | CoreX API、Driver、原生前提、当前运行限制 |

开发开始时记录三个仓库的 HEAD、工作树状态、SDK/Driver/CPU 架构、镜像版本、实际集群版本与目标设备。若 README 与代码或最新证据冲突，优先以当前实现、台账和真实实验为准，不继承旧统计数字。

已知参考基线：2026-12-09 `examples/compute-suite` 记录 CoreX/MLU 共 24 次设备执行、35,883,144 个独立 CPU 复核元素、最大绝对误差约 2.623e-6，Native/Remote 原始产物逐字节一致。该实验是在同一 ARM 物理主机上独立 TCP、客户端隐藏设备和 SDK 的验证，尚非这批应用的 K3s Pod 验收。2026-11-19 K3s 有 13/13 场景通过记录，包含两后端 Auto、独占竞争、停服恢复及资源回收。以上仅作为历史证据，不能冒充本轮结果。若 CoreX 原生 Context 等当前环境出现异常，先做 Native 前提诊断，不得跳过真实硬件验证而报 PASS。

## 3. 总体结构与容器部署

```mermaid
flowchart LR
    subgraph Client[本地客户端 / Client Host]
      A[终端 A：检查、提交、结果]
      S[Standalone 无卡业务容器]
    end
    subgraph CP[唯一控制面 / K3s]
      K[Kubernetes API]
      C[Accelerator Controller]
      I[Node / Pool / Endpoint / Lease]
      W[Managed 无卡 Workload Pod]
      K --> C
      C --> I
      C -->|Lease + Runtime Injection| W
    end
    subgraph Remote[远端持卡服务器 / Accelerator Host]
      G[CoreX Runtime Server / GPU]
      N[MLU Runtime Server / NPU]
      B[终端 B：独立设备与 Runtime 观测]
      B -.->|HTTP observation / 日志 / 原生监控| G
      B -.->|HTTP observation / 日志 / 原生监控| N
    end
    A -->|Managed| K
    A -->|Standalone| S
    W -->|TCP RPC| G
    W -->|TCP RPC| N
    S -->|TCP RPC| G
    S -->|TCP RPC| N
    C -.->|HTTP observation| G
    C -.->|HTTP observation| N
    W --> R[数值结果与证据]
    S --> R
    R --> A
```

图中两类设备分别为匹配的任务提供计算资源，不表示单个业务跨设备联合计算。控制面所在节点、客户端所在节点、远端服务器所在节点可相同或不同，必须打印实际拓扑。

保留现有 K3s 调度架构。Docker 用于构建、打包、分发镜像；Managed 模式由 K3s/containerd 管理业务任务。Standalone 模式允许直接运行 Docker 业务客户端或不受控制面管理的客户端 Pod，手工选择远端地址。不要用 Docker Compose 另起一套调度器；正常 Managed 任务不能绕过 AcceleratorWorkload。CLI/Monitor 可作为独立工具镜像，通过受限 kubeconfig 访问 K3s API；宿主机薄脚本负责需要宿主机权限的镜像导入和部署操作。Direct Observer 使用同一 CLI 代码但不要求 kubeconfig。

### 3.1 镜像职责

| 镜像 | 内容 | 权限与约束 |
|---|---|---|
| `accelerator-control-plane` | 现有 Controller | 现有 RBAC/leader election |
| `corex-remote-server` | CoreX RPC server、必要厂商库 | 仅服务端访问对应设备 |
| `mlu-remote-server` | MLU RPC server、必要厂商库 | 仅服务端访问对应设备 |
| `corex-remote-client` | CoreX client 库 | 复用现有 init-volume 注入 |
| `mlu-remote-client` | MLU client/shim 库 | 复用现有 init-volume 注入 |
| `corex-demo-workloads` | API、Transformer、Image、K-Means | 无设备挂载、无原生 SDK/Driver 依赖 |
| `mlu-demo-workloads` | 同上，CNCC/BANG 版本 | 同上 |
| `accelerator-demo-cli` | Python、Rich、K8s API 客户端或 kubectl、日志/产物工具 | 非特权、只需受限 API 凭证，不挂 docker.sock |

上表是镜像角色，不要求重建已验收的前五类镜像。优先复用经过版本核验的现有构建路径。后端业务镜像包含编译产物、固定数据和必要的 CPU reference 或校验元数据；Native 对照可由原生环境独立执行，不要求远端业务容器携带原生 SDK。Managed 工作负载不自行写入受管远端地址、LD_PRELOAD 等变量，由 Provider 注入；Standalone 由显式 launcher 注入同一套匹配的 client 库与地址，业务源码不处理模式分支。使用确定版本/镜像 digest，记录 Docker manifest/config digest 与 K3s 实际镜像身份的对应关系。

CoreX 继续使用 StatefulSet 稳定 DNS；MLU 继续使用 Recreate Deployment 避免同一独占设备出现两个 Runtime server。保留现有实验环境设备 hostPath/privileged 配置，不扩大权限，不声称生产级隔离。

### 3.2 端口、协议与启动说明

| 组件 | 当前样例端口 | 协议/用途 | 展示要求 |
|---|---|---|---|
| CoreX Runtime | 50051 | TCP，CRX9/V3 计算 RPC | 显示实际 Endpoint 地址和数据端口 |
| CoreX Observation | 50052 | HTTP GET `/v1/observation` | 显示管理端口、观察状态、更新时间 |
| MLU Runtime | 50051 | TCP，MLU Remote 计算 RPC | 同上 |
| MLU Observation | 50052 | HTTP GET `/v1/observation` | 同上 |
| Controller Metrics | 8080 | 当前 manager metrics 配置 | 仅说明服务作用，不做性能测试，不改变认证配置 |
| Controller Health | 8081 | HTTP `/healthz`、`/readyz` | 检查 Controller 进程/就绪状态 |
| K3s API | 实际 kubeconfig `server` 地址（常见 6443） | HTTPS，资源与任务管理 | 读取实际配置，不硬编码或输出凭据 |

CoreX 与 MLU 在不同 Pod/Service 网络地址上可以使用同一端口。若在同一宿主机直接启动两个非隔离进程，必须指定不冲突的监听端口，并同步修改客户端与 Endpoint 配置；不要随意修改现有 K3s Service。端口 50051/50052 取自当前样例，不应硬编码为所有部署环境必然如此。Runtime 环境变量：`COREX_REMOTE_BIND`、`COREX_REMOTE_PORT`、`COREX_REMOTE_OBSERVATION_PORT`，以及相应的 `MLU_REMOTE_*`；客户端地址/端口与 Provider 当前注入规范保持一致。

现有 CoreX Endpoint 地址为 `corex-remote-server-0.corex-remote-server.accelerator-system.svc.cluster.local:50051`；MLU 为 `mlu-remote-server.accelerator-system.svc:50051`。现场展示必须读取实时配置，不输出 kubeconfig token、密码、证书或完整敏感环境变量。计算与观察端口均限可信实验网络，不公开暴露。无需额外 Web 服务或前端端口。

### 3.3 双执行模式与部署边界（P0）

| 项目 | Standalone / 独立远程执行 | Managed / 平台调度执行 |
|---|---|---|
| 应用 | 同一源码、输入、权重、后端编译产物 | 同左；优先复用同一业务镜像/二进制 |
| 启动 | Docker 客户端或非受管 Pod；显式 endpoint 与 client runtime | AcceleratorWorkload；控制面选择目标并注入 runtime |
| Kubernetes 依赖 | 客户端及计算流程不需要 K8s API；若复用 K3s server 则服务部署依赖 K3s | 需要 K3s API、Controller、Provider、Pool、Endpoint |
| 地址选择 | 配置或 `--endpoint` 明确指定 | 由 Controller 和 Lease 决定，不接受手工覆盖 |
| 资源所有权 | 不创建 AcceleratorLease/平台 Claim | 原子 Claim + Lease + 实际 Pod |
| 验收 | 客户端执行、真实服务端证据、数值对照、Session 清理 | 上述证据加 Workload/Pod/Lease/Claim/调度条件 |
| 结果 | 宿主机挂载结果目录或已验证的 artifact 路径 | PVC/collector 或现有 artifact 路径 |

优先部署拓扑：保留现有 K3s 中 CoreX StatefulSet 与 MLU Deployment；两个模式复用同一个已启动的 Runtime Server 实例。Standalone 客户端可通过同一可信网络中可达的服务地址连接；若客户端为非集群 Docker 容器且集群 DNS/ClusterIP 不可达，采用已配置的私网地址或显式端口转发。不要在客户端硬编码 Pod IP、假定集群内部 DNS 可由外部宿主机解析，或为了演示使用不受限制的公网 NodePort。单机可显式使用绑定 loopback 的端口转发，两个后端分别使用不冲突的端口；计算与观察地址分别校验。记录转发映射并关闭本轮自建转发。真实两台物理主机时使用明确授权且可达的私网地址；不得把本机转发称为跨物理主机通信。

另外提供真正不依赖控制面的独立部署入口：在持卡宿主机以现有 server 镜像启动 Runtime（或复用已运行的 Docker server），配置计算和观察端口，在无设备客户端以对应业务镜像运行 Standalone 应用。直接观察 CLI 仅需服务地址和可选的本地原生设备监控/日志访问。若同一物理设备已有 K3s server 占用，不重复创建第二个 server；仅在明确授权的隔离实验窗口切换部署，先检查所有会话/Lease/Claim，使用已有停止/恢复流程。默认不自动停止现有服务。独立 Docker server 的必要设备映射沿用现有实验清单；业务客户端和 CLI 均无设备挂载、无 privileged。两模式可分别使用同一设备顺序验证；平台外占用场景 P05 则有意在同一个受观察的 Runtime 实例上重叠测试，禁止对其他实际业务干扰。

### 3.4 双终端现场部署

- **终端 A：客户端机器上的控制与应用终端（Client / Control Terminal）**。运行 `demo.sh interactive` 或 `monitor`，支持本地检测、Managed/Standalone 选择、提交应用、查看调度原因、数值及产物、日志打印。Standalone 不要求 Kubernetes 凭据。
- **终端 B：实际持卡机器上的远端观测终端（Server / Observer Terminal）**。通过 SSH 或物理终端登录设备所在主机，运行 `demo.sh observe ... --source direct`；可通过当前服务的本地可达观察地址与日志来源、厂商工具显示真实设备活动。两个终端可以同时打开，无需 tmux。只有同一物理主机时明确标记 `Same-host isolated TCP`；有第二物理主机并完成连接及身份核验时才标记 `Physical two-host`。若 CoreX 和 MLU 分布在不同持卡机器，终端 B 可按后端切换或分别打开，不要求统一物理服务器。
- 远端观察 CLI 与 Controller 共用现有 Observation 协议，不创建新的调度器、资源账本或后台 Agent。`--source platform` 从 K8s 获取 Endpoint、Lease、server Pod 日志，适合控制端；`--source direct` 直接观察 Runtime 及持卡主机，不需要 K8s API，适合独立部署。若 server 在 K3s 且 direct 无本地日志权限/路由，使用明确的本地 Service 转发或平台日志作为独立标注的数据来源，不冒充 direct 采集成功。

## 4. E1：API 功能验证

### 4.1 测试策略

每后端从现有已实现接口选择约 30–50 个公共 API、20–30 个行为用例（目标范围，不人为凑数）。Runtime 和 Driver 分开归类；必须包含设备查询、内存、同步、Kernel、生命周期等核心类别。复用现有测试的真实调用逻辑，不另写大量重复接口。输出实际测试用例数、实际覆盖的唯一 API 数及功能族数；不把台账 IMPLEMENTED 数量当成现场通过数。

| 功能族 | 应执行的行为 | 必须验证的结果 |
|---|---|---|
| Device / Context | 枚举、属性、上下文创建切换销毁 | 真实远端设备属性、正确上下文和资源回收 |
| Memory | Alloc、Free、Memset | 内容正确、边界/偏移正确 |
| Copy | H2D、D2H、D2D，代表性异步拷贝 | 比较输入输出字节/元素，完成点正确 |
| Module / Kernel | 编译器注册或 Driver Module load、Launch | 普通 Kernel 输出正确，不调用预置业务算子 |
| Stream / Queue | 创建、多次提交、销毁 | 有依赖的计算顺序正确 |
| Event / Notifier | record/wait/sync | 跨队列依赖真实成立 |
| Graph | 支持范围内构图/回放 | 更换输入后多次输出正确 |
| Lifecycle | 重复分配、销毁、断开连接 | 无未确认清理错误 |
| Error | 合法的负例，如无效参数或过期 Handle | 预期错误码，不崩溃，不影响后续有效操作 |

维护 `api_cases.yaml` 或等价简单 manifest：case ID、backend、API 名、测试入口、支持前提、期望结果、超时、证据来源。核心必测项不得因为失败而自动 SKIP；选测项确实存在原生/SDK 限制时必须有理由、原始错误和台账依据。Native 与 Remote 对照采用相同输入与语义；同一 executable 仅在当前 ABI/动态链接条件允许时使用。禁止将危险或尚未确认的 API 放入默认现场集合。

### 4.2 双语输出

```text
=== API 功能测试 / API Functional Validation ===
设备后端 / Backend: CoreX MR-V100
执行方式 / Execution: Remote TCP
[PASS] 设备查询 / Device Query
[PASS] 内存分配与拷贝 / Allocation and Copy
[PASS] Kernel 执行 / Kernel Execution
[PASS] 异步队列和事件 / Stream and Event
[PASS] 计算图回放 / Graph Replay
[PASS] 资源清理 / Resource Cleanup
覆盖接口 / Unique APIs: <实际值>
测试用例 / Cases: <实际值>  PASS: <n>  FAIL: <n>  SKIP: <n>
最终结果 / Final Result: <由真实判定产生>
```

完整 API 统计另从两个仓库当前 ledger 自动生成，保留准确的原始状态与分母，区分公共 API、Driver、私有 ABI hooks 和项目扩展。不可静态填入旧 README 数字。

## 5. E2：增强 Transformer 计算链路

### 5.1 实现范围与名称

这是手写标准 Transformer Decoder Block 的数值计算实验，不是预训练模型推理。使用确定性随机权重、测试 Hidden States 和标准 MHA/RMSNorm/RoPE/SwiGLU；不引入 Tokenizer、Embedding、LM Head、Sampling、文本生成或框架兼容性承诺。允许多个完整 Block 串联，增加 KV Cache 的 Prefill-like 和 Decode-like 流程。

现有 `operators_app.h` 有真实算子，但 CoreX 多为直接逐元素/逐行计算，MLU 通用 launch 当前固定四个 Block task，且大量阶段同步 D2H 检查。要改善实际并行计算结构及端到端数据依赖，不只扩大循环次数。保留原算子 suite 作为回归，不破坏已提交证据。

### 5.2 完整计算图

```text
X [B,S,H]
  -> RMSNorm
  -> Q/K/V Projection (GEMM)
  -> split heads, RoPE(Q,K)
  -> causal attention: scaled QK^T -> mask -> stable softmax -> PV
  -> concatenate heads -> O Projection -> residual add
  -> RMSNorm
  -> Gate Projection + Up Projection
  -> SiLU(Gate) * Up
  -> Down Projection -> residual add
  -> X_next [B,S,H] -> next block
```

权重和中间 Tensor 保存在远端设备；上一 Kernel 输出直接作为下一 Kernel 输入。正式连续模式仅在输入、输出和明确的观测/验证边界同步回传；允许 debug/validate 模式单独做逐阶段检查，不要将两种执行模式混淆。权重每层独立、固定 seed、合理缩放以避免数值溢出。LayerNorm、独立 Softmax 等仍保留在旧算子回归中，不强制塞入 RMSNorm Transformer 结构。

### 5.3 Kernel 实现要求

- CoreX：适度使用 tiled GEMM、线程块/共享内存、并行归约及合理 grid-stride，使用已支持的编译器与 Runtime/Driver 语义。
- MLU：根据 MLU370、CNCC 和现有支持的 task/向量能力，使用实际并行 task 切分、分块、可用 BANG 向量指令或局部缓冲；不能直接照搬 CUDA warp 模型，不强行使用未验证的硬件特性。
- GEMM、RMSNorm、Softmax、Attention 要有真实计算与边界检查；处理非整齐尺寸、零行、稳定 Softmax、mask 和有限值。不得将数学算子替换为近似常数/伪运算。
- 不追求峰值性能，不引入 FlashAttention、复杂融合、厂商库兼容扩展或新 RPC。若协议单次拷贝受限，应用内部按已验证上限分块上传权重/输入，属于正常应用实现，不设单独 Transfer 实验。

### 5.4 计算规模（建议目标，不是已验证结果）

| 参数 | Smoke | Medium | Large（正式目标） | XL（可选） |
|---|---:|---:|---:|---:|
| Batch | 1 | 1 | 1 | 1 |
| Prefill Sequence | 128 | 512 | 1024 | 2048 |
| Hidden Size | 256 | 512 | 1024 | 2048 |
| Heads | 4 | 8 | 16 | 32 |
| Head Dim | 64 | 64 | 64 | 64 |
| FFN Intermediate | 1024 | 2048 | 4096 | 8192 |
| Layers | 1 | 2 | 4 | 4 |
| Decode-like steps | 8 | 32 | 128 | 128 |
| Precision | FP32 | FP32 | FP32 | FP32 |

Large 的主要矩阵权重参数数目为 `4*(4H²+3HI)=67,108,864`（H=1024、I=4096），FP32 权重 256 MiB；不含 norm 权重、激活及 Runtime 开销。单层显式 Attention Score 为 16×1024²，64 MiB。按完整稠密 S² Attention 估算，4 层主要矩阵计算约 154.6 GFLOPs（仅理论任务规模，不是性能指标；如实现跳过上三角，则实际运算量不同）。Large 优先真机验收；XL 仅在显存、协议、原生 Kernel 能力均确认且不影响稳定性时进行，非交付门槛。不得静默将目标降档；如果 Large 受阻，要保留原因及实际完成档位。

### 5.5 KV Cache 流程

每层独立分配 K/V Cache，布局例如 `[B, heads, capacity, head_dim]`，明确实际 stride 和偏移。Prefill 将 K/V 写入前 S 个位置；随后逐步输入确定性的单 Token Hidden State，完成该层的 QKV 投影、RoPE（位置 S+t）、K/V append、对有效历史长度的 Attention、残差及 FFN。当前步输出进入下一层；下一步 Hidden State 由固定输入提供，不做自回归采样。

验证 Cache 长度增长、旧位置保持不变、偏移及边界、无未来位置访问、多层 Cache 互不混用；用独立 CPU reference 验证 prefill、每个或选定 decode checkpoint 及最终输出。至少 Smoke 做逐阶段与全步骤校验，Medium/Large 应对完整最终输出及所有 decode step 的实际输出进行比较（可提前生成独立参考文件）。若采用部分诊断采样，明确采样范围，不冒称全部中间 Tensor 均已校验。

### 5.6 正确性与产物

参考结果由独立 CPU 实现（系统 G++ 或 CPU BLAS）生成，不通过远端 device kernel 生成基准。Native 与 Remote 使用相同输入、权重、seed、shape、版本；校验输入哈希及参考哈希。检查 NaN/Inf、Shape、元素级 `abs(actual-ref) <= atol + rtol*abs(ref)`、Softmax 行和、causal mask、Cache 内容及有效长度。容差根据 FP32 数值累积预先确定并记录，不为通过测试而放宽；失败保留实际误差和位置。不要强制不同厂商 FP32 浮点结果逐字节一致。

正式输出：每层完成状态、当前实际尺寸、Kernel launch 数（实际计数）、KV Cache 长度、最大误差、mismatch 数、最终结果、释放状态；生成 `metrics.json`、`stage_checks.csv`、`tensor_shapes.json`、`attention_head0.png`、`layer_summary.csv`、`kv_cache_checks.csv`、最终张量及必要参考信息。热图由真实 Attention 概率或实际抽样矩阵生成。不得输出 token/s 或其他性能指标。

## 6. E3：图像缺陷检测

直接复用 `examples/compute-suite`，保持已验证的参考图差分方案。输入是已对齐的参考工件图和待检工件图（支持现有 P5 PGM）；正式流程：读取 → Gaussian → 差分与 Sobel → 阈值 → 形态学开运算 → 分块统计 → CPU 连通域与缺陷框绘制。明确 CPU 执行连通域和渲染，不能宣称全部在设备端完成。

保留 Smoke 64²、Medium 512²、Large 1024²；正式至少支持现有 1024²。批量 16/32 张及外部实拍图作为增强项，采用逐图/受控批量处理，不为批量而改动算法。合成工件用固定真值计算 IoU；外部图无标注时显示 `N/A`。输出实际缺陷数、面积、位置、前景数、图像尺寸、逐阶段正确性及总结果。保留 `input/reference/difference/edges/mask/overlay/inspection_labeled.png`、`regions.csv`、`detection.json`、`stage_checks.csv` 和 `metrics.json`。如复用当前程序先执行真实设备结果生成，再由现有 Python 渲染工具产生图片。禁止直接复制历史图片作为本轮计算结果。

## 7. E4：K-Means 大规模数据分析

### 7.1 业务流程

场景：模拟设备传感器数据（温度、电流、电压、振动等），识别不同运行状态并标记高距离样本。真实算法，确定性合成数据；可接受 CSV 输入作为增强项。异常评分仅表示与所属中心的距离偏离，不等于真实设备故障诊断。

```text
Host 读取/生成固定数据，检查 shape 和有限值
  -> 上传数据到远端设备
  -> 特征统计（mean/std）及标准化
  -> 固定 seed / 固定初始中心（两后端完全相同）
  -> 迭代：最近中心分配 -> 局部 sum/count -> 全局归约
          -> 新中心 -> inertia / 中心变化 -> 收敛判断
  -> 最终中心重新分配，生成 labels 与距离/异常评分
  -> 回传结果，独立 CPU 检查，输出图像和统计
```

数据长期留在远端；每轮可回传少量收敛指标或由 Host 做控制，不回传全部数据再计算中心。使用分块/融合距离与 argmin，不分配巨大 N×K×D 张量；以分组局部 sum/count 加全局归约实现，不要求依赖未验证的 atomic 功能。空簇处理固定策略（例如保留上一轮中心），平局采用最小 cluster ID；零方差特征标准化为零或采用明确 epsilon。最后根据最终中心重新计算 assignment 和 inertia，避免输出上一轮 labels。

### 7.2 规模与验收

| 参数 | Smoke | Medium（基础演示） | Large（正式目标） |
|---|---:|---:|---:|
| 样本 N | 10,000 | 1,000,000 | 5,000,000 |
| 维度 D | 8 | 16 | 32 |
| 聚类 K | 8 | 16 | 32 |
| 最大迭代次数 | 20 | 30 | 50 |
| FP32 原始数据 | 0.31 MiB | 61.04 MiB | 610.35 MiB |

预先规定中心变化阈值、最大迭代次数和停止规则。达到最大轮次且未收敛时显示 `MAX_ITERATIONS`，不得打印假 `CONVERGED`。CPU 参考使用相同数据与初始中心；Smoke 对全部元素/labels 做完整验证；Medium/Large 优先提前计算完整参考，若实际只采用独立抽样核验则标记范围并额外验证全量 count、有限值、全局 inertia 等不变量，不能将采样宣称为完整独立对照。允许中心标签匹配或处理近等距样本的明确规则；报告中心误差、匹配后 label 一致率、inertia 偏差，检查 count 之和=N，及损失非增（允许预先约定的浮点容差）。

异常评分使用标准化空间中到最终所属中心的距离，阈值如固定分位数（说明方法）；合成异常有标签才计算 precision/recall，否则只报告异常候选。可视化用固定抽样最多数千点或明确 PCA 投影，报告原始高维计算仍在设备上。输出 `clusters_before.png`、`clusters_after.png`、`convergence.png/csv`、`centroids.csv`、`cluster_counts.csv`、`anomalies.csv`、完整标签/距离文件、`metrics.json`。禁止用二维展示样本代替百万级计算。

```text
=== 大规模聚类分析 / Large-scale K-Means Analysis ===
样本数 / Samples: 1000000   维度 / Dimensions: 16
聚类数 / Clusters: 16      最大轮次 / Max iterations: 30
[PASS] 特征标准化 / Feature Standardization
迭代 / Iteration     损失 / Inertia     中心变化 / Shift
01                   <实际值>           <实际值>
...
停止原因 / Stop Reason: <实际值>
已分配样本 / Assigned Samples: <实际值>
异常候选 / Anomaly Candidates: <实际值>
数值验证 / Numerical Validation: <实际值>
```

## 8. E5：平台调度与资源占用演示

本部分优先复用 `examples/remote-real-smoke/k3s_suite.py`、`verify.py`、现有 Controller 与 Observation。不需要重写调度算法，也不因演示添加第二套资源账本。

### 8.1 状态与事实来源

| 展示数据 | 来源 | 含义与约束 |
|---|---|---|
| 本地容量 | Node `status.allocatable`、Pod requests、Lease、Pool | 可分配的 Kubernetes 扩展资源，不等于宿主机是否物理安装设备 |
| 远端声明容量 | Endpoint `spec.devices`、`status.capacity.total` | 已注册 Endpoint 的设备容量，不是网络扫描发现的设备 |
| 健康 | `status.health`、Ready condition、`observedAt`、`confidence` | 远端观测是否可信与健康；过期/缺失显示 Unknown |
| 活动会话 | `status.activeSessions` | Runtime 的活动会话计数，缺失不是 0；不等于任务数 |
| 已预留 | `status.reserved` | 非终结 Lease 数；与 `status.capacity.reserved` 的设备数量区分 |
| 可分配 | `status.available` | 控制面计算的当前可调度设备数，Unknown/Busy 时不可显示可用 |
| 决策 | Workload `status.selectedMode`、`decision`、`conditions` | 真实选择与原因，不在 TUI 重新推导调度结论 |
| 任务状态 | Workload `status.phase`、Pod phase/conditions | 展示两个状态，避免 Pod Ready 就被标为计算成功 |
| 所有权与释放 | AcceleratorLease `status.phase`、`spec.targets`、协调 Lease | 实际预留与独占；原子 Claim 是平台内排他最终依据 |
| 调度历史 | Kubernetes Events、Workload fallback history | 显示真实 reason/message、关联 UID、事件时间 |

当前 Observation 服务端协议：`GET /v1/observation`，返回 `schemaVersion,driver,healthy,capacity,activeSessions,cleanupErrors`。该接口与计算端口分离，不创建数据 Session。控制面已有约 15 秒刷新、约 60 秒过期判断（开发时核实常量）。TUI 读取 CRD 为主，可按需执行只读 live probe，明确区分其时间/来源；不得用直接探测结果覆盖控制面账本，不每秒重复触发设备枚举。

### 8.2 正式场景矩阵

| ID | 操作 | 预期与通过条件 |
|---|---|---|
| P01 资源观察 | 启动平台、注册两个 Remote Endpoint | Provider/Pool/Endpoint 配置有效；Controller Ready；真实观察 Healthy、容量匹配、session/reserved/available 如实显示 |
| P02 无本地设备 | 提交 CoreX、MLU Auto Workload | 无匹配本地可分配资源，选择 Remote；客户端无设备挂载、无原生 SDK/Driver；真实 Kernel 正确；Lease 释放 |
| P03 异构独立调度 | 一个 CoreX 任务和一个 MLU 任务 | 分别分配匹配后端，两个不同 Endpoint 可以同时执行；两者数值通过并释放 |
| P04 独占竞争 | A 已实际获得 CoreX Endpoint 并建立 Session，再提交 B（同一匹配 Endpoint） | B Pending、未启动计算 Pod；原子 Claim 唯一；A 释放且真实 Session 清零后 B 获得资源，最终均正确 |
| P05 平台外占用 | 独立客户端直接连接目标 Runtime，保持真实 Session；再提交平台任务 | 没有对应活动 Lease，但 activeSessions>0，观察出现 UntrackedSessions/一致性异常，available=0，新任务不被分配；外部会话退出后可重新调度 |
| P06 最终回收 | 所有本轮任务终结 | 本轮 Lease Released（正常完成）、无本轮残留 Claim、各自新鲜观察 session=0、reserved=0、available 恢复、无未确认 cleanup 错误 |
| P07 本地优先（条件项） | 具有真实本地 Device Plugin/匹配资源时提交 Auto | 本地空闲时 Local；本地容量被合法分配耗尽、远端可用时 Remote；禁止宣称运行中迁移 |
| P08 服务恢复（可选维护场景） | 仅在独占实验环境显式停掉测试 Runtime、提交新任务再恢复 | Unknown/不可分配期间 Pending；恢复后同一等待任务正确执行；不自动重放已经 Ready 的失败任务 |

P01–P06 是 P0，另见 8.5 的 P09 双终端执行证明（P0）。P07 无真实本地环境时标记 `SKIP: no matching local Device Plugin resource`，可以另做合成资源契约测试，但不能把模拟当物理设备验收。P08 不纳入默认演示；复用既有 disruption 验收脚本，必须显式开关并检查集群无其他活动任务。

### 8.3 推荐现场主线：三个任务

```text
起始：CoreX Free=1，MLU Free=1，本地匹配可分配资源=0
A = K-Means (CoreX)  -> Auto -> Remote -> Running
B = Transformer (CoreX) -> Auto -> Pending (同一 Endpoint 忙)
C = Image Inspection (MLU) -> Auto -> Remote -> Running
A 完成 -> Lease A Released -> Session 清零 -> B 分配并计算
全部完成 -> 结果验证 -> 所有资源回收
```

编排脚本应等待真实状态而不是固定 sleep 猜测完成。A 先达到 Bound/实际 Session 活跃和可观测计算阶段，再提交 B；C 在 A 活跃期间提交并记录真实重叠窗口。若正常计算太短无法稳定观察竞争，使用现有生命周期 smoke 中经过验证的持有型任务，明确打印 `Session Hold / 会话持有测试`，或采用真实重复计算且可控退出；不可伪造设备使用率、Session 或运行进度。不把单纯保持会话宣称为持续 GPU 计算。

P05 使用 Standalone launcher 作为明确的平台外直连实验（可用 Docker 无卡客户端或独立隔离 Pod）：它显式指定远端地址与 client 库，记录来源、进程退出与会话清理；所有 Managed Workload 仍由 Provider 注入。该场景仅在目标 Endpoint 无他人任务时进行，避免干扰其他客户端。观测只能发现目标 Runtime 上未登记活动 Session，不能检测全部物理 GPU/NPU 原生进程；原子 Claim 也不保证阻止平台外客户端抢入。

### 8.4 启动阶段输出系统原理

平台启动时不只显示 `Ready`，应清楚解释每个组件的作用、实际状态和服务地址。这些输出必须对应真实启动/检查结果；失败项给出原因及建议查看的日志入口。

```text
============================================================
国产异构加速器管理平台 / Accelerator Control Plane
============================================================
[01] 环境检查 / Environment Preflight
     Host architecture: <actual>   K3s: <actual>
     Context: <actual>   Namespace: <actual>
     CoreX / MLU device and driver prerequisites: <actual>

[02] 镜像与部署 / Images and Deployment
     Controller: <actual image tag/digest>
     CoreX server/client: <actual versions>
     MLU server/client: <actual versions>
     Workload images: <actual versions>

[03] 控制面 / Control Plane
     Kubernetes API: <kubeconfig server address>
     Controller replicas Ready: <actual>/<desired>
     Health probe: HTTP :8081 /healthz, /readyz
     管理资源、任务与 Lease / Manage resources, workloads and leases

[04] 远端运行时 / Remote Runtime
     CoreX: <actual endpoint address>
       计算端口 / RPC: TCP <actual port>
       观察端口 / Observation: HTTP <actual port>/v1/observation
     MLU: <actual endpoint address>
       计算端口 / RPC: TCP <actual port>
       观察端口 / Observation: HTTP <actual port>/v1/observation
     计算调用与状态探测分离 / Separate compute and observation channels

[05] 资源监测 / Resource Observation
     Local capacity: <actual matching pools/capacity>
     DEVICE        HEALTH    SESSIONS    RESERVED    AVAILABLE
     CoreX         <real>    <real>      <real>       <real>
     MLU           <real>    <real>      <real>       <real>
     观察更新与过期规则 / Refresh and freshness: <actual config>

[06] 调度规则 / Scheduling Policy
     Auto: 优先本地、再选匹配远端 / Local first, then eligible remote
     Remote: 独占 Endpoint / Exclusive endpoint allocation
     Unknown or occupied: 禁止新分配 / No new allocation
     Workload completion: Lease release and session cleanup

系统状态 / System Status: <READY | NOT READY | DEGRADED>
[07] 演示入口 / Demonstration Entrypoints
     本地控制终端 / Client terminal: ./demo.sh interactive
     远端观察终端 / Server terminal: ./demo.sh observe all --source direct
     独立执行 / Standalone: explicit runtime endpoint, no allocation Lease
     平台执行 / Managed: AcceleratorWorkload + Lease + Runtime Injection
     拓扑 / Topology: <actual client/server host or node identities>
     本地检测 / Local inspection: ./demo.sh inspect local
     远端检测 / Remote inspection: ./demo.sh inspect remote

下一步 / Next: ./demo.sh monitor | ./demo.sh run api --backend both --mode managed
============================================================
```

应区分 `System Ready`（本次配置所需基础组件健康）与某设备 `Available=0`（可能只是正常占用）。已运行任务时不重启系统、不重新导入覆盖正在用的镜像；启动入口应支持只读检查及幂等 attach。

### 8.5 独立检测与远端执行证据（P0）

新增只读检测命令 `inspect local|remote|platform|all`。无须先提交计算任务即可执行；需要在实际业务容器内做的探针可以通过专用无卡诊断容器完成，明确它是 preflight 环境，不等于已运行任务的容器证据。每次实际计算还需采集对应业务容器自身的环境证明。

| 检测对象 | 事实来源与要求 |
|---|---|
| 客户端/服务端身份 | 主机名、节点名/UID（可用时）、CPU 架构、容器/Pod 身份、实际连接地址；通过运维配置与真实节点信息确认是否不同物理主机 |
| 客户端宿主机物理设备 | 在该宿主机运行厂商工具、检查设备节点及驱动；仅能取得 Pod 信息时标记宿主机状态 Unknown |
| 客户端容器设备访问 | 实际 `/dev` 与挂载、设备权限、原生库解析及小型 Native probe；有设备节点不等于有访问权限 |
| 原生与远程库 | 检查实际动态库绑定及启动环境，区分 Native/Remote；不把已被 shim 拦截的 `cudaGetDeviceCount`/`cnrtGetDeviceCount` 当成本地设备探针 |
| 本地调度容量 | K8s Node Capacity/Allocatable、Pool、Pod/Lease 与控制面计算；Standalone 无 K8s 时 N/A；不等同于物理设备数量 |
| 远端设备 | 远端原生工具、Runtime 原生枚举、Endpoint 声明分开呈现；型号/显存注明来源，不用静态配置冒充实时设备查询 |
| 远端连接 | 实际计算端口配置、Observation 管理端口、网络可达性；只读预检不连接计算端口创建数据 Session，实际计算证明来自真实调用 |
| 平台状态 | Controller Ready、Provider/Pool Ready、Endpoint Configured/Ready 与 observation freshness、Workload、Lease、注入状态 |

`inspect remote` 支持 `--source platform|direct`，`inspect local` 在当前执行主机探测（另可指定诊断容器/Pod），`inspect all` 聚合可用信息并标明缺失。Direct 只报告 runtime busy/idle/unknown（活动 Session 与健康）；若未读取平台账本，Reserved/Available 显示 `N/A / 未读取平台账本`，不得断言资源可调度。观察失败或缺少权限显示 Unknown；无厂商工具显示 Not available，不默认判定无卡。Native probe 应与 remote client loader 环境隔离，只在专用无卡诊断环境和真实原生基线中使用，禁止影响他人设备任务。

示例（字段均来自实际探测，非固定日志）：

```text
=== 本地环境检测 / Local Environment Inspection ===
客户端身份 / Client Host: <actual host / node / architecture>
宿主机物理设备 / Host Devices: <actual or Unknown>
业务容器设备访问 / Container Device Access: <actual>
原生运行库 / Native Runtime: <actual>
远程运行库 / Remote Runtime: <actual>
原生探针 / Native Probe: <actual result and reason>
本地可调度资源 / Local Schedulable: <actual or N/A>
=== 远端资源检测 / Remote Resource Inspection ===
服务端身份 / Server Host: <actual>
设备 / Device: <actual, source>
计算地址 / Compute Endpoint: <actual TCP address>
观察地址 / Observation URL: <actual HTTP URL>
健康 / Health: <actual>    会话 / Sessions: <actual>
资源预留 / Reserved: <actual or N/A>
可调度 / Available: <actual or N/A>
观察时间 / Observed At: <actual>
清理错误 / Cleanup Errors: <actual>
```

新增现场证明场景 P09（两后端必测）：

1. 终端 A 输出客户端宿主机与无设备业务容器的区别；终端 B 输出持卡主机身份、原生设备及 Runtime 健康，采集执行前快照。
2. 在相同无卡隔离条件下执行真正 Native probe，关闭远程库替换；预期不能执行设备计算，保留准确失败原因（缺库/缺设备/无权限等），不以预设返回码模拟。原生有卡基线另作正例。
3. Standalone 启动代表性 API/K-Means 任务；终端 A 展示直接地址、进度、独立数值验证；终端 B 展示真实 Session、Module/Kernel/同步证据和设备活动，完成后 Session 清零。Standalone 不创建或伪造 Lease。
4. Managed 用相同应用与输入提交 Auto；本地无匹配可分配容量时选 Remote，记录真实 Lease/Claim/注入、服务端执行和数值结果。
5. 执行 P04：A 已获得资源且 Session 活跃时提交 B；观察 B 等待，A 正常退出后 B 接续；执行 P05：先由 Standalone 持有目标会话（不创建 Lease），待 Controller 观察到 UntrackedSessions 后提交 Managed 任务，确认无新分配；外部会话退出并完成清理后再获资源。两个场景独立执行，避免混淆占用来源。
6. 两终端同时显示最终状态：应用数值验证、实际服务端清理、Managed Lease/Claim 释放及新鲜观察恢复；输出可复核的前/中/后证据。终端 B 不应仅重复客户端 stdout。

P09 不要求人工同时盯住每一帧，脚本需保留时间戳及状态迁移证据。远端执行至少具备实际 server 侧原生成功提交/同步记录或等价真实 kernel 执行证据、客户端正确结果和拓扑证明；只有 Session=1 不能证明已运行 Kernel。没有第二物理主机时，P09 的隔离 TCP 路径仍应实测，物理跨主机资格单独标注 BLOCKED/SKIP（环境原因），不得宣称完成跨主机验收。

## 9. E6：交互式终端（TUI）与智能日志展示

### 9.1 目标

使用 Python Rich Live/Table/Layout 和普通键盘交互，或在确有必要时采用 Textual（需在交付镜像固定依赖）。默认推荐 Rich 加简单命令菜单，不引入 Web 前端、独立后台服务、数据库、tmux 或自定义调度逻辑。所谓智能化是自动发现对应 Workload/Lease/Pod、关联事件与日志、解释状态原因、显示真实进度及给出下一步诊断入口，不是增加 LLM Agent。

本地终端支持两个交互入口（与 Standalone/Managed 计算执行模式、Platform/Direct 观察数据源相互独立）：

- `monitor`：实时只读总览；可键盘选择任务/Endpoint，切换详情/日志页面。
- `interactive`：可提交预置实验、选择后端与规模、查看结果、打印日志；涉及取消任务、停服、清理的操作需明确确认。所有执行调用既有统一 CLI，UI 不直接复制调度逻辑。

宽屏可以显示资源和任务并列、下方事件及计算摘要；窄屏自动切换纵向布局或纯文本。保留 `--plain`、`--lang zh|en|both`（默认 both）、`--no-color`，支持 SSH、非 TTY、重定向和日志存档。进度不能采用预设动画；无真实进度字段时显示实际阶段或 `Running / 运行中`。

### 9.2 主屏布局示意（实际数据由 API 和应用提供）

```text
╭─ 异构加速器管理平台 / Accelerator Control Plane ───────────────────╮
│ Cluster: <context>   Controller: Ready   Updated: <timestamp>       │
│ Remote: 2  Available: 1  Sessions: 1  Local schedulable: 0           │
├─ 资源 / Resources ─────────────────────────────────────────────────┤
│ DEVICE       HEALTH    SESSIONS  LEASES  FREE   OBS AGE              │
│ MR-V100      Healthy   1         1       0      <actual>             │
│ MLU370-S4    Healthy   0         0       1      <actual>             │
├─ 任务 / Workloads ─────────────────────────────────────────────────┤
│ TASK          REQUEST   SELECTED  WORKLOAD    POD        LEASE       │
│ kmeans-a      CoreX     Remote    Running     Running    Bound       │
│ transformer-b CoreX     -         Pending     -          -           │
├─ 所选任务 / Selected Workload ─────────────────────────────────────┤
│ K-Means: Iteration <completed>/<limit> | Samples <actual>            │
│ Endpoint: <actual DNS:port> | Runtime: <actual version>               │
│ Numerical checks: <actual status> | Artifacts: <actual path>         │
├─ 事件 / Events ────────────────────────────────────────────────────┤
│ <time> [Allocation] 任务 A 获得资源 / Endpoint reserved              │
│ <time> [Waiting] 任务 B 等待匹配资源 / Waiting for resources          │
├────────────────────────────────────────────────────────────────────┤
│ ↑↓ Select  Enter Details  l Logs  e Events  r Refresh  h Help  q Quit│
╰────────────────────────────────────────────────────────────────────╯
```

上图只是布局示意，不在程序中写死设备、任务或状态。Workload phase 与 Pod phase 以实际 enum 为准。终端不显示误导性的“全局 GPU 使用率”，也不显示未经测量的百分比。可显示实际已完成层、迭代、图片数量等业务计数。

### 9.3 日志查看与自动关联

| 功能 | 用户操作（建议） | 实现要求 |
|---|---|---|
| 任务日志 | `logs workload <name> --follow` / `l` | 根据 Workload `status.podRef` 定位 Pod，显示 worker stdout/stderr，支持 tail、时间戳、跟随 |
| Runtime 日志 | `logs runtime corex|mlu --follow` | 从实际 server workload/labels 定位 Pod，明确日志所属服务端；不把聚合 server 日志当成某任务专属日志 |
| Controller 日志 | `logs controller --follow` | 显示 Pod/副本名；必要时查看多个副本，保留 leader/来源标识 |
| Runtime init 日志 | `logs workload <name> --container <name>` | 可选显示注入 init container 的日志，故障时显示 Pod conditions/events |
| 调度事件 | `events <workload>` / `e` | 按真实资源 UID/关联引用筛选 Workload、Lease、Pod 等事件，原始 reason/message 保留 |
| 状态详情 | `describe workload|endpoint <name>` / Enter | 显示调度选择、候选或实际失败原因、Lease target、Endpoint 地址/状态、镜像与 Pod 信息 |
| 导出 | `logs ... --output <file>` | 保存完整原始日志及来源信息，支持打印到普通终端，不仅能在 TUI 看 |
| 结果获取 | `results <run-id>` | 列出实际生成的文件、校验结果，提供导出到宿主机的命令 |

日志支持 `--tail N`、`--follow`、`--since`、`--level`（只有真实结构化 level 才过滤）、`--grep`、`--raw`。`--raw` 必须保留原始日志，不翻译或篡改；终端双语模式可为已知 event reason/case ID 添加中文解释。对无法识别的原始英文错误直接展示，并标记来源，不能自动推断不存在的故障原因。支持从 TUI 切回普通日志流，停止 follow 后恢复主界面；退出终端只结束日志订阅，不取消计算任务。

日志采集不得静默丢失：区分 `Pod not created`、`Container waiting`、`No logs yet`、`Log channel unavailable`、`Pod replaced`。Pod 重建时标注新 UID；可按需重新关联。watch/stream 断开后有限重连，保留最后有效快照并标记 `STALE`；不将 API 不可达显示为全部资源空闲。保留真实 EOF/超时错误，参考既有 K3s 日志通道诊断，不自动改代理或重启 K3s。

### 9.4 解释性状态提示

只根据实际 condition/reason、观测数据生成对应说明；没有证据时显示 `原因未确认 / Reason unconfirmed`。

| 实际情况 | 双语提示 |
|---|---|
| 本地无匹配资源且 selectedMode=Remote | 未发现可分配的匹配本地资源，已选择远端 / No matching local capacity; remote selected |
| 平台 Lease 占用且无可用匹配 Endpoint | 远端资源已预留，任务等待 / Endpoint reserved; workload waiting |
| `UntrackedSessions` | 发现未登记的远端会话，暂停新分配 / Untracked runtime session; allocation blocked |
| Observation Unknown/过期 | 远端状态未确认，禁止新分配 / Remote observation unavailable or stale |
| Bound Lease 但 session 未确认 | 已预留，远端会话尚未确认 / Reserved; session not confirmed |
| Pod 启动或注入失败 | 显示实际 reason、init 日志入口和 Pod events，不伪造重试原因 |
| 数值通过且 Lease 尚未释放 | 计算完成，等待资源回收 / Computation complete; awaiting release |
| 完整验收通过 | 计算正确、任务终结、资源释放 / Verified, completed, released |

### 9.5 TUI 数据与结构化应用日志

优先采用现有 K8s API；可使用 Python Kubernetes client 或受控 `kubectl get -o json` 实现，两者择一，避免同时维护两套。资源按 1–3 秒刷新或使用 watch，事件有限缓存，日志单独订阅；不要在 UI 刷新循环直接调用原生 Runtime 设备 API。API 请求设超时，不重度轮询、不重复启动大量 subprocess。所有列表使用 namespace+UID 等唯一身份关联。

计算应用在既有可读日志外输出带固定前缀的 JSON Lines，如 `DEMO_EVENT { ... }`，避免解析自由文本推断进度。

```json
{"schemaVersion":1,"runId":"<actual>","backend":"corex","experiment":"kmeans","stage":"iteration","completed":12,"total":30,"status":"running","inertia":0.0}
```

上例字段值仅说明格式，实际 `completed`、`inertia` 由程序测得。建议 `run_start`、`stage_start`、`stage_complete`、`iteration`、`verification`、`artifact`、`run_end`；阶段 PASS 必须在相关操作和数值检查完成后产生，未执行验证显示未验证。应用最终数值判定不由 UI 决定。支持 `metrics.json` 与最终标记交叉核验，避免日志某行含 PASS 就判定整个实验通过。

### 9.6 远端观察终端与执行事件（P0）

终端 B 是实际服务端观测工具，不是第二个控制面。使用同一套 CLI 及 Rich 展示组件，提供 `observe corex|mlu|all --source direct|platform`，支持 `--once`、`--plain`、`--follow`、日志 tail/grep/raw/export 及时间戳；支持 SSH 和普通 TTY。默认 direct 在持卡主机执行，读取只读 Observation、本地原生监控、明确配置的本地日志源（现有文件、Docker logs 或有授权的容器日志入口）。非特权 CLI 镜像不挂载 Docker Socket；如果需要宿主机 Docker 日志或原生工具，宿主机薄脚本在已有授权下采集并传递，不新增常驻服务或给业务 Pod 增权。

| 字段或事件 | 事实来源与实现约束 |
|---|---|
| 主机、设备、运行库版本 | 宿主机原生工具、真实服务端启动信息、镜像标识；注明静态声明与实时观测 |
| 物理设备活动 | 厂商管理工具（MLU 可核验 `cnmon`，CoreX 以当前 SDK 实际工具为准）；可选真实显存占用/利用率快照，仅用于活动观测，不作性能测试；不可用显示 N/A |
| Runtime Health/Capacity | 现有 `/v1/observation`，带实际时间、错误和 freshness；不得把设备枚举健康当 kernel 成功 |
| ActiveSessions / CleanupErrors | 现有 Observation 字段，0 与 Unknown 严格区分 |
| Session ID / Peer | 现有服务端 session/worker 日志；若缺必要字段，添加轻量 server 日志，使用实际会话标识，不泄露凭据 |
| Module / Kernel | 从真实 module load 与 native launch 路径采集；区分 received、native launch accepted、sync succeeded、failed |
| Kernel Launch Count | 若现有日志不足，新增真实累加计数，在成功 native launch 后增加 accepted，失败单列；不得将异步提交计作完成 |
| Allocated Bytes | 以真实成功分配/释放和现有资源表为依据，可显示 per-session live bytes；若只有逻辑请求量需明确命名；不与厂商全卡显存混用 |
| Cleanup | 实际释放、会话关闭及错误；以服务端清理语义和新鲜 Observation 复核 |

优先复用已有真实日志与资源计量。若缺少远端执行证据，仅在相关 Runtime 的现有 native dispatch、同步、会话资源生命周期路径增加必要的结构化事件/计数，不引入新的计算 API、不改计算 wire protocol、不改变观察 v1 必需字段及 Controller 调度语义。计数以真实 session/worker 为作用域；CoreX 多进程 worker 不能直接用父进程未共享变量冒充聚合统计。可以采用 worker/session 的日志汇总，没法可靠汇总的字段显示 N/A。保持观测只读、低频；不为 UI 每秒触发 native 枚举。终端仅输出阶段与计数摘要，详细日志可按需打印，避免 1000 次 launch 打满屏幕。

示例：两个真实终端的同步展示（以下是格式示意，不是实测）

```text
终端 A / Client & Control                  终端 B / Server Observer
Host: <actual client>                       Host: <actual accelerator host>
Local direct device access: <actual>        Native Device: <actual>
Mode: Managed | Standalone                  RPC / Observation: <actual>
Workload: <name or N/A>                      Health: <actual>
Lease: <phase or N/A>                        Active Sessions: <actual>
Endpoint: <actual>                          Session ID: <actual or N/A>
[RUN] K-Means Iteration <i>/<max>             [CONNECT] <actual peer/session>
[WAIT] <actual reason>                       [MODULE] <actual module event>
[PASS] Numerical Validation                 [LAUNCH] accepted=<actual>
[PASS] Lease Released (Managed only)         [SYNC] <actual status>
[RESULT] <actual artifact path>              [CLEANUP] <actual status>
```

在 Managed 独占实验中通过真实目标 Endpoint、前/中/后快照、session 日志、任务/Pod/Lease UID 与时间窗口关联双方证据；Standalone 使用 run ID、输入哈希、目标地址和客户端日志。客户端 run ID 不自动成为服务端 session ID；没有身份握手不得声称严格一一绑定。观察到外部 Session 也不能原子阻止平台外客户端在探测后接入，不追加新准入协议。本轮仅在可信独占实验条件中做关联；检测并非所有 Native 进程的全局设备占用。远端原生监控/日志/Observation 不可用时明确标注缺失，不用客户端进度填充。任何新增事件必须有真实运行正反例测试，不能改变原有 API 数值和生命周期行为。

## 10. 统一 CLI、文件与部署流程

### 10.1 推荐目录结构

```text
examples/system-demo/
├── README.zh-CN.md
├── demo.sh                       # 宿主机薄启动入口
├── demo.yaml                     # 命名空间、镜像、profiles 等参数
├── Dockerfile.cli
├── requirements.txt              # 固定版本，离线可复现
├── cli/                          # 一个 CLI 入口
│   ├── main.py
│   ├── cluster.py                # K8s 访问与状态快照
│   ├── monitor.py                # Rich TUI
│   ├── logs.py                   # 统一日志与事件
│   ├── inspect.py                # 本地 / 远端 / 平台只读探测
│   ├── observe.py                # 服务端 direct / platform 观察
│   ├── runner.py                 # standalone / managed 复用应用入口
│   ├── scenarios.py              # 复用现有生命周期测试
│   └── report.py                 # 结果与证据汇总
├── manifests/                    # Workload 模板、受限 RBAC、artifact 配置
├── api/                          # 代表性用例 manifest/adapter
├── workloads/
│   ├── transformer/              # CoreX/MLU/CPU reference，共享算法定义
│   └── kmeans/                   # CoreX/MLU/CPU reference，共享算法定义
├── scripts/                      # build/export/import/preflight 等薄封装
└── tests/                        # CLI/TUI/结果判定测试
```

现有 `examples/compute-suite` 保留并复用，不复制整个图像源码；`examples/remote-real-smoke` 保留并复用，不复制控制面验收。目录是建议，可按仓库已有约定调整；不要求为每个函数单独建模块。

### 10.2 建议命令接口

以下均为待实现的公开演示命令，不是当前仓库已经存在的入口。统一在 `examples/system-demo` 下执行。

```bash
./demo.sh build                         # 编译应用、构建镜像（提前准备）
./demo.sh preflight                     # 只读检查环境与集群
./demo.sh start                         # 部署/连接已有组件，打印双语启动说明
./demo.sh status                        # 一次性资源/端口/任务快照
./demo.sh monitor                       # 实时终端总览
./demo.sh interactive                   # 本地交互式菜单，选择执行模式
./demo.sh inspect local                 # 当前客户端宿主机及诊断容器
./demo.sh inspect remote --source platform
./demo.sh inspect platform              # Controller / Provider / Pool / Endpoint
./demo.sh inspect all                   # 聚合检查，明确缺失来源
# 在实际远端持卡服务器另开一个终端：
./demo.sh observe corex --source direct # 实际配置的观察地址及本机日志/设备
./demo.sh observe mlu --source direct
./demo.sh observe all --source direct
./demo.sh observe all --source platform # 控制端使用 K8s 数据源
./demo.sh run kmeans --backend corex --size medium --mode standalone --endpoint <reachable-compute-address>
./demo.sh run kmeans --backend corex --size medium --mode managed
# 真正无控制面依赖的 Docker Runtime（仅在无冲突、授权环境）：
./demo.sh start --mode standalone       # 持卡主机：复用/启动独立 server
./demo.sh test execution-proof          # P09 两模式及远端证据
./demo.sh run api --backend both
./demo.sh run transformer --backend corex --size large
./demo.sh run transformer --backend mlu --size large
./demo.sh run image --backend both --size large
./demo.sh run kmeans --backend both --size medium
./demo.sh test scheduling               # P01–P04、P06
./demo.sh test occupation               # P05
./demo.sh test local                    # P07，有真实资源才执行
./demo.sh test recovery                 # P08，显式确认且仅独占环境
./demo.sh logs workload <name> --follow
./demo.sh logs runtime corex --tail 100
./demo.sh logs controller --tail 100
./demo.sh events <workload>
./demo.sh describe endpoint <name>
./demo.sh results <run-id> --export ./results
./demo.sh verify <run-id>               # 离线复核保存的证据
./demo.sh stop                          # 停止本次工具/自有演示资源，默认保留系统
```

`run --mode managed|standalone` 默认 managed；Standalone 的目标必须显式来自配置/参数，`--backend both` 必须分别配置两个可达 Endpoint，不能复用错误地址；Managed 拒绝 `--endpoint` 覆盖。`start` 默认 managed attach/deploy；`start --mode standalone` 仅用于持卡主机上的独立 Docker server，不自动部署 K3s。`observe --source direct` 支持配置或显式观察地址，区别于计算地址，`--source platform` 需要受限 K8s 权限。`--backend both` 对每个后端独立执行并分别判断；除明确并行演示外可串行，避免资源冲突；它不代表跨设备协同算法。全局参数建议 `--context`、`--namespace`、`--lang both|zh|en`、`--plain`、`--out`、`--timeout`。配置文件不得包含密钥或写死用户真实目录。路径、镜像 tag、K3s 访问方式均从配置读取；保留当前 `COREX_ROOT`/`MLU_ROOT` 兼容方式。

### 10.3 启动、安全与容器运行细节

1. `build`：检查源码状态、ARM64 ABI 与厂商 SDK；复用现有 Runtime 构建、镜像和证据脚本。所有编译提前完成，正式演示不下载依赖或现场编译。生成镜像清单与哈希、可选 OCI tar/离线包。
2. `preflight`：只读核验宿主机设备、厂商运行环境、Docker 与 K3s/containerd、实际 context/Node UID、CRD、磁盘、日志 API、镜像、存储和服务状态。先确认是否存在运行任务和残留 Claim，不自动修复、重启或删除资源。
3. `start`：默认 attach 已有正确且健康的部署；需要新部署/升级时显示计划，并使用现有部署/回滚机制和明确选项，避免替换正在使用的 Controller/Server。Docker 镜像按实际 K3s image store 或 registry 进行导入；验证真实 Pod image digest。创建独立演示 namespace（如 `accelerator-demo`）和唯一 run ID。
4. `monitor`/`interactive`：建议 Docker 运行 CLI 容器，挂载只读 kubeconfig 与可写宿主机结果目录，按实际 API endpoint 配置网络（Linux 本机 kubeconfig 指向 127.0.0.1 时可用 host networking，或改用可达且证书正确的地址）。涉及凭据的配置由运维提供；不把宿主机完整 kubeconfig、token 打进镜像或输出。不挂载 `/dev`、SDK、Docker Socket；不使用 privileged。也可在 K3s 中以受限 ServiceAccount 部署工具，若选此方案无需同时维护 Docker CLI 的第二套实现。
5. RBAC：Monitor 仅需 get/list/watch 相关 CRD、Node/Pod/Event/Lease 和 pods/log 读取；操作 CLI 只额外允许演示 namespace 的 Workload/辅助产物资源所需权限。部署升级/故障操作使用独立宿主机授权，不把管理员权限分配给常驻 TUI。实际 RBAC 按代码最小化，日志中隐藏敏感值。
6. `run --mode managed`：仅通过 AcceleratorWorkload 提交受管任务；运行结束读取引用的真实 Pod/Lease/Endpoint、应用结果。`run --mode standalone`：直接以无卡 Docker 客户端/非受管 Pod 执行同一应用，显式注入匹配 client runtime 与地址，读取退出码、结果与真实服务端证据，不创建平台 Lease。若为 Docker，使用现有授权的宿主机 launcher 执行，CLI 本身不挂 Docker Socket。Standalone 结果挂载到本轮专属宿主机目录。用户退出观察 CLI 不等于删除任务，可通过 run ID 恢复观察；直接运行的进程生命周期和取消操作应单独说明。
7. `stop`：默认仅停止本轮 CLI/Monitor/Observer，并保留已部署共享系统；Standalone 专属 server/端口转发通过显式的本轮清理命令停止，先确认无活跃会话、仅处理本轮所有资源；显式 `--cleanup-run <id>` 才删除本轮自有演示资源（需先导出证据并确认运行任务）；如需卸载自有部署，独立命令、明确所有权与确认。不执行全局 Docker prune、不删除其他命名空间、CRD、现有 server 或活跃 Lease。

### 10.4 结果文件如何从容器取回

不能依赖已终结的 worker Pod 还能 `kubectl exec/cp`，也不能只把结果写在容器 `/tmp` 后删除。默认采用每次运行独立目录的演示 PVC，工作负载挂载 `/results/<run-id>` 或 PVC 子路径，任务完成后用不带设备的短期 collector Pod 只读挂载并打包导出，成功导出后才允许清理。实际 StorageClass、访问模式与节点条件由 preflight 检查；单节点实验可用现有 local-path StorageClass（仅在存在时），不引入新的存储服务。若已有可靠 artifact 交付机制则直接复用，无需重复实现 PVC 方案。

Standalone 直接 Docker 执行优先使用宿主机本轮目录挂载 `/results`，不需要 K8s PVC 或 collector；非受管 Pod 使用现有 artifact 机制。Collector 不通过 Remote Runtime、不获得加速器、不占用 Lease；不接受路径穿越或任意宿主机文件访问。图像/张量及报告通过 CLI 导出到宿主机 `./results`，可直接用系统图像查看器打开。避免将大 Tensor base64 打到终端日志中。

## 11. 中英文与报告约定

默认双语：中文描述在前，英文专业名称及原始字段保留；PASS/FAIL/SKIP/WAIT/INFO 统一。原始 API 名、错误码、condition reason、JSON keys 保持英文。终端不输出用户不需要的冗长 debug 数据；详细模式或 `--raw` 可展开。下表作为核心字典。

| 中文 | English |
|---|---|
| 环境检查 | Environment Preflight |
| 本地检测 | Local Inspection |
| 远端检测 | Remote Inspection |
| 平台检测 | Control Plane Inspection |
| 客户端终端 | Client Terminal |
| 服务端观测终端 | Server Observer Terminal |
| 独立远程执行 | Standalone Execution |
| 平台调度执行 | Managed Execution |
| 原生设备探针 | Native Device Probe |
| 本地设备访问 | Local Device Access |
| Kernel 已提交 | Kernel Launch Accepted |
| 同步完成 | Synchronization Completed |
| 控制面 | Control Plane |
| 远端运行时 | Remote Runtime |
| 计算端口 | Compute RPC Port |
| 观察端口 | Observation Port |
| 资源监测 | Resource Observation |
| 可用设备 | Available Devices |
| 已预留资源 | Reserved Resources |
| 活动会话 | Active Sessions |
| 未登记会话 | Untracked Sessions |
| 调度决策 | Scheduling Decision |
| 等待资源 | Waiting for Resources |
| 数值验证 | Numerical Validation |
| 资源回收 | Resource Cleanup |
| 最终结果 | Final Result |

每次执行生成唯一 evidence 目录，不覆盖历史运行。

```text
results/<run-id>/
├── manifest.json               # Git SHA、镜像身份、配置、seed、设备、运行范围
├── stdout.log / stderr.log     # 原始应用输出
├── summary.txt                 # 双语摘要
├── metrics.json                # 业务规模、正确性、阶段计数，无性能指标
├── verification.csv/json       # CPU/Native/Remote 数值及覆盖范围
├── execution/                 # 两模式均保存；前/中/后真实证据
│   ├── topology.json          # 客户端/服务端实际身份、网络路径、物理拓扑边界
│   ├── local-inspection.json  # 宿主机、实际容器、原生/远程绑定和 probe
│   ├── remote-before.json
│   ├── remote-active.json
│   ├── remote-after.json
│   ├── server-events.jsonl     # 实际 session/module/launch/sync/cleanup 事件或原始等价日志
│   ├── server.log
│   ├── device-observation.log  # 原生设备监控（不可用时保留原因）
│   └── observer-summary.json   # 来源、时间窗口、缺失项及关联范围
├── platform/                  # Managed 专属；Standalone 标记 N/A
│   ├── workload.json
│   ├── pod.json
│   ├── lease.json
│   ├── endpoint-before.json
│   ├── endpoint-active.json
│   ├── endpoint-after.json
│   ├── events.json/log
│   ├── controller.log
│   └── runtime.log
└── artifacts/                  # 实际图片、张量、聚类/检测结果等
```

采集时间和 observation freshness 必须保留，离线复核依据当时的验收时间，而不是将历史观察当成当前设备健康。日志/快照应过滤凭据。`summary` 区分 `PASS`（完整达标）、`FAIL`（实际失败）、`BLOCKED`（原生环境或依赖阻塞）、`SKIP`（非必选且有原因）、`PARTIAL`（如只完成较小档位或仅抽样验证）；不能用 SKIP/BLOCKED/历史成功掩盖本轮 P0 未完成。进程 exit code 统一非零表示请求的必需验收未通过。

## 12. 严格验收与测试矩阵

### 12.1 每个计算任务的端到端通过条件（全部满足）

1. 真实计算：编译后的普通 CUDA-style/BANG C 应用调用实际公共 API 与自定义 Kernel，不使用预置业务 RPC、Host 替代或 mock device。Native 基线和 Remote 比对按同一输入、权重、参考版本执行。
2. 业务数值正确：实际应用成功标记、结构化指标和独立参考结果一致，误差/不变量在约定范围内；必需产物存在、非空、与本次输入关联。
3. 执行路径正确：Managed 要求 Workload Succeeded，引用的 Pod/Lease/Endpoint 和 UID 对应，worker exit=0；Auto 的 selectedMode 符合实际容量，Runtime 注入按 Provider 计划进行。Standalone 要求实际无卡客户端进程 exit=0、显式地址与实际服务端一致、没有该任务的 AcceleratorLease/Claim；不要求存在 Workload 对象。
4. 远端证据：客户端不挂物理设备和原生 SDK；记录真实容器设备权限、库绑定、连接目标和服务端身份。服务端实际 native launch/sync 或等价真实执行证据、Session/清理日志及客户端数值结果共同支持远端执行事实；不得把一次 Pod 启动、连接成功或 Session 活跃当数值通过。
5. 清理正确：Managed 正常完成 Lease Released、本轮 Claim 释放，Endpoint 新鲜观察确认 activeSessions=0、reserved=0、available 恢复；Standalone 要求真实 Session 清零、无未确认清理错误，独立部署无平台账本时 reserved/available 为 N/A。在 P05 共用平台场景另验证 UntrackedSessions 消失及重新可调度。上述归零条件针对无其他任务的独占实验环境。
6. 记录完整：日志 API 正常、原始日志和结果文件可导出复核；缺失证据、超时、日志 EOF、错误引用、无法确认清理均不能判 PASS。

### 12.2 最小执行矩阵

| 实验 | CoreX Native | CoreX 独立 Remote | CoreX K3s Remote | MLU Native | MLU 独立 Remote | MLU K3s Remote |
|---|---|---|---|---|---|---|
| API 代表性用例 | 必测 | 必测 | 代表性集合 | 必测 | 必测 | 代表性集合 |
| Transformer Smoke | 必测 | 必测 | 必测 | 必测 | 必测 | 必测 |
| Transformer Medium/Large | 必测 | 必测 | 必测 | 必测 | 必测 | 必测 |
| Image Large | 必测 | 必测 | 必测 | 必测 | 必测 | 必测 |
| K-Means Smoke/Medium/Large | 必测 | 必测 | 必测 | 必测 | 必测 | 必测 |
| 平台场景 P01–P06 | — | P05 直连支持 | 必测 | — | P05 直连支持 | 必测 |
| P09 双终端执行证明 | 有卡正例 / 无卡负例 | 必测 | 必测 | 有卡正例 / 无卡负例 | 必测 | 必测 |
| 独立 Docker server + Direct Observer（无控制面依赖） | — | 代表性 API 或 K-Means smoke 必测 | — | — | 代表性 API 或 K-Means smoke 必测 | — |

可复用与本轮完全相同的源码/二进制/输入/参考及环境证据，必须明示复用的范围与哈希；新增或改变行为的部分必须重新验证。正式现场可以使用预先验收的 Medium/代表性 Large；完整矩阵提前跑完。当前没有第二台物理机或真实本地 Device Plugin 时，明确环境边界；同一宿主机的独立 Pod/TCP 是远程数据面验证，不是跨物理主机验收。CoreX 与 MLU 均需通过自己的真实设备，不能互相代替。

### 12.3 软件回归测试

- 保留现有 `make verify`、`go test -race ./...`、envtest（环境可用时）；不允许为演示放宽状态机、资源记账或 API 验收。
- CLI/TUI 单测覆盖状态映射、Unknown/缺字段、中文/英文、narrow/plain 模式、watch 断开、日志 EOF、Pod 未创建/替换、错误退出、产物路径、证据缺失、权限拒绝；新增两种执行模式参数约束、direct 无 K8s 时的正常工作、没有账本时 N/A、真实 Native probe 与 remote shim 区分、跨主机/同机标签、launch accepted 与 sync completed 区分及观察失败不显示空闲的测试。mock 仅用于软件单测，不能出现在正式硬件演示数据源。
- 验收工具必须有反例：exit=0 但无数值证据、假 PASS、mismatch>0、Lease 未释放、Observation 过期、错误 UID、缺产物、session 未归零、实际计算低于 profile，均不能被误判为 PASS。
- 全部软件测试与硬件结果分别汇总，不把静态测试通过当硬件计算通过。不输出性能对比结论。

## 13. 建议 AI 执行阶段（完整目标，一次推进）

| 阶段 | 工作内容 | 通过门槛 |
|---|---|---|
| A 基线 | 审查三仓库、SDK/Driver、集群、镜像、现有测试；确定复用入口 | 基线清单、已知限制、无破坏性改动 |
| B 计算 | API 集合；增强 Transformer；K-Means；整理 Image | 独立 CPU/Native/Remote 数值与原始产物，Smoke→Medium→Large |
| C 容器化 | 两后端 demo 镜像、固定依赖、Standalone launcher、Managed Workload、artifact 交付、CLI 容器 | 两种执行路径真实计算与数值/镜像/清理闭环，独立 Docker server 代表性验证 |
| D 展示 | `demo.sh`、双语启动、双终端、独立检测、Direct/Platform Observer、交互式日志/事件/详情、结果导出 | 本地和持卡服务端各自真实观测，可查看/打印日志；异常不误报 |
| E 调度与交付 | P01–P06 + P09，完整回归，统一证据及离线交付包 | 两模式、双终端、真实远端执行、正常调度、竞争、外部占用、释放全部有真实证据；README 可复现 |

不要每完成一个小步骤就停下来要求用户批准。按上述完整目标推进；遇到环境缺失、权限限制或原生厂商接口阻塞，先记录并继续完成其他独立任务，最终诚实汇总未完成原因。部署/停服等有破坏风险的操作遵守现有仓库和环境权限边界，不自动执行未经允许的集群级变更。严禁通过删除失败证据、缩减必测项、伪造日志或改变 PASS 定义收口。

## 14. 最终交付清单

- 可审查源码与构建脚本：统一演示入口、API 集合、增强 Transformer、K-Means、图像复用、本地及远端 TUI、独立检测、两模式 runner、日志/报告、容器配置。
- 版本化镜像或离线镜像包：镜像角色、依赖、导入/启动、校验清单及回滚说明。
- `README.zh-CN.md`：从启动到每个实验、如何查看日志与结果、如何停止/清理，附真实终端输出示例和实际产物说明。
- `DEMO_RUNBOOK.md`：分别列出客户端机器终端 A 与实际持卡机器终端 B 的启动方式、配置、观测地址及日志来源；现场顺序（Preflight → 启动 → 双终端检测 → Standalone 原生对照与远程执行 → Managed API/Transformer/Image/K-Means → 调度竞争 → Standalone 外部占用 → 回收 → 导出）。另列独立 Docker server 的启动与安全停止步骤、同机与跨主机两种拓扑说明、故障时查看哪个日志。不要求现场调试或编译。
- `DEMO_VALIDATION_REPORT.md` 与机器可读 summary：每个后端/档位/执行方式的真实状态、数值结果、资源清理、日志与产物链接、仍受阻项。
- 全部本轮 evidence 和必要图片；历史证据保留。报告明确区分实际执行、历史证据复用和建议目标。

## 15. 给开发 AI 的执行指令

将本文作为本轮完整目标和验收契约。先阅读指定仓库中的最新代码与证据，然后在现有架构上实施。优先复用现有 Runtime API、Provider/Allocator、K3s 生命周期验证、图像算法及构建脚本。保持实现精简、可维护，不做与演示无关的重构和过度防御性编程。新增计算必须真正运行在 CoreX/MLU 上，所有终端状态和 PASS 必须来自真实观测及验收结果。完成实现、软件测试、硬件可执行验证、Docker/K3s 部署验证（在授权与环境允许范围内）、双语终端及交付文档，并给出完整差异与未完成项。没有权限或硬件时，不要声称相关验收已完成。

最终要达到的效果：用户从统一入口启动系统，在客户端机器终端 A 和实际持卡服务器终端 B 分别运行同一套 CLI；A 展示本地检测、执行模式、任务提交、调度和数值结果，B 独立展示物理设备、Runtime 健康、真实 Kernel/Session 和资源清理。两模式复用相同应用，Standalone 不依赖控制面调度，Managed 通过唯一控制面完成选择、Lease 与注入；通过 Native 无卡负例、真实远程执行、竞争和外部占用形成可复核证据。整个过程不依赖 Web 前端、不涉及性能测试或完整模型推理，也不新增独立 Transfer/分布式算法实验。
