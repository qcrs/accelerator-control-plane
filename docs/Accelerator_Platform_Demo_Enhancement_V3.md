# 异构加速器平台：任务执行与终端可观测性增强实施方案 V3

> 交付对象：Codex 等开发 AI。本文为下一轮增量开发规范，不是已完成报告。以现有 `accelerator-control-plane` 的 `demo/` 实现为基础，保留 V2 已明确的计算、容器化、双端观测和真实验收要求。本轮重点为任务组织、运行时间、终端信息设计及通用任务提交；如 V2 与本文的展示方式或多任务验收规则冲突，以本文为准。

## 1. 最终目标与范围

将当前固定实验启动器升级为一个轻量、可实际提交任务的异构加速器控制台。现场使用同一套 CLI，在客户端与持卡服务器分别打开普通终端：客户端显示资源选择、调度执行流程和结果摘要；持卡服务器显示本机物理设备、远端 Runtime 会话、真实计算活动及日志。只部署一个控制面，不增加新的远端 Controller、Agent、Web 前端或数据库。

重点目标：

1. 任务有足够的真实计算规模，现场能够看到持续计算、进度变化以及远端设备活动；不靠人为降低计算效率或无意义 sleep 实现。
2. 首页以平台流程为中心：资源检测 → 调度决策 → 预留 → 启动/注入 → 连接与计算 → 完成/回收。运行结果与校验状态单独展示；原始日志放到日志页。
3. 同一程序提供 Client 与 Observer 两种终端角色，自动读取配置中的真实主机、端口、资源和日志来源。Observer 不需要第二个控制面；Direct 观察模式不依赖 Kubernetes API。
4. 保留 Standalone 和 Managed 两种计算执行模式，支持同一目标 Runtime 的两种访问路径（在网络与部署条件允许时），并支持通用用户任务。
5. 所有图像、复杂表格、完整 Tensor、统计图、长报告均保留文件产物；终端只显示必要数值、简洁摘要和实际可访问的输出地址。不开发终端图片渲染器。
6. 保留真实 API、Transformer、图像检测、K-Means 以及平台调度测试。不新增独立 Transfer、分布式计算、CNN/完整模型推理、性能测试、Web UI 或无关 Runtime API 扩展。

## 2. 基线审查及现有实现复用

/home/lvtong/vGPU/vGPU/accelerator-control-plane
/home/lvtong/corex-remote-runtime
/home/lvtong/mlu-remote-runtime

编写本文时查阅的控制面 main 树为 `856473faf61b048fb335d5beec791fc30bc299d0`；CoreX master 树 `db248c720a34fdc68fdd21af67c72f5221c7b9b7`；MLU master 树 `1eb07a9679e8d9a2cc8d4cb0512e40796914ddce`。开发时重新记录实际 HEAD、分支及 SDK/Driver/镜像版本，不强制回退。以下是源码观察，不是本次真机实测结论。

| 现有文件 | 当前能力 / 本轮问题 |
|---|---|
| `demo/terminal.py` | 已有 Rich 三页 TUI、异步读取及按键处理；首页空白较多，固定 profile，仅允许一个终端任务运行，日志聚焦最后一次提交 |
| `demo/ui.py`、`demo/system.py` | 已有真实资源快照、Direct/Platform observation、物理设备活动、拓扑与服务信息；复用采集逻辑 |
| `demo/profiles.json` | Smoke/Medium/Large；Transformer TUI 默认 Medium，K-Means Medium，Image Large（单张 1024²），API Smoke |
| `demo/transformer.h`、`demo/math_kernels.h` | 已有多层 Transformer、Prefill-like/Decode-like、KV Cache 与数值参考；优先增加规模及连续轮次 |
| `demo/kmeans.h` | 已有标准化、距离计算、归约、收敛、数值输出；输入可快速收敛，`shift <= 1e-8` 提前停止 |
| `examples/compute-suite/image_app.h` | 已有图像流水线；扩展为批量不同输入，保留真实产物与 CPU 验证 |
| `demo/device.h`、`demo/hold.h` | 已有真实 Kernel、同步与观察保持机制；保持机制不能视为持续计算 |
| `demo/runner.py`、`demo/verification.py` | 现有严格独占验收、PVC/collector、原生事件与数值证据；不能直接作为所有普通并发任务的 runner |
| `demo/scenarios.py` | 已有竞争、外部占用、异构等场景；`test platform` 现为小 Kernel + 8 秒展示等待，保留作机制验收 |
| `demo/event_log.py` | 已解析 DEMO_SERVER_EVENT 的 launch/sync/module；计数属于所读日志来源窗口，不自动归属特定任务 |
| `demo/cli.py`、`demo-docker.sh`、`demo.sh`、`demo/lifecycle.py` | 已有 Docker CLI、部署、两模式、日志、观察、结果命令，优先兼容 |
| `api/v1alpha1/acceleratorworkload_types.go`、`internal/controller/workload_selection.go` 等 | 已有通用 PodTemplate、Inventory/Policy、Decision/Conditions、Lease/Claim 与生命周期；不重新实现调度器 |

实施前运行已有构建、单测及代表性 smoke，确认当前演示工具和持卡环境正常。实际任务耗时应分别在 CoreX 和 MLU 上测定；截图和静态代码不足以证明耗时或利用率。先读当前实现再修改，不机械地按本文新建重复模块。

## 3. 双端总体结构与两种执行模式

```mermaid
flowchart LR
  subgraph A[客户端 / Client Host]
    T[Terminal A: Client Console]
    S[Standalone Client Container]
  end
  subgraph C[唯一 K3s Control Plane]
    K[Kubernetes API + Controller]
    W[Managed Workload Pod]
    K -->|选择、Lease、Runtime 注入| W
  end
  subgraph B[持卡服务器 / Accelerator Host]
    G[CoreX Runtime Server + GPU]
    M[MLU Runtime Server + MLU]
    O[Terminal B: Observer Console]
    O -.->|本机设备工具、日志、HTTP| G
    O -.->|本机设备工具、日志、HTTP| M
  end
  T -->|Managed 提交| K
  T -->|Standalone 启动| S
  S -->|TCP| G
  S -->|TCP| M
  W -->|TCP| G
  W -->|TCP| M
  K -.->|Observation| G
  K -.->|Observation| M
```

### 3.1 同一套 CLI，两种终端角色

复用 `demo/terminal.py` 的 TerminalApp、键盘处理、Rich 样式、数据采集和日志查看，按 role 选择内容。避免编写两套独立 TUI，也不要让远端终端拥有提交任务、修改 Lease、停止其他任务的默认权限。

- Client：设备/模式/任务选择，平台执行流程、任务进度、结果、日志和通用任务管理。
- Observer：设备原生状态、Runtime 服务地址、活跃 Session、原生执行事件、日志和观测来源。可以在同一持卡主机上切换 CoreX/MLU 或显示全部资源；若设备分属多台主机，在对应主机各打开 Observer 即可。
- 角色与执行模式独立。Client 的 Managed/Standalone 是计算路径；Observer 的 Platform/Direct 是数据来源，不是执行模式。
- Direct 应能在没有 kubeconfig、没有控制面、甚至没有 Kubernetes CLI 的主机使用。对于 K3s 内 Runtime，Direct 需要实际可达的观察地址及本机可读的真实日志来源（现有容器日志、专门导出的日志文件或经授权的本地容器运行时日志）；不可默默回退为平台数据。
- Platform Observer 使用只读 kubeconfig 读取 Endpoint、Lease、Pod 和日志；无法直接读取物理设备活动时显示 Unknown/N/A。

### 3.2 两种计算模式

| 模式 | 执行路径 | 平台账本 |
|---|---|---|
| Standalone | Client Docker/非受管执行容器 → 显式指定 TCP Runtime 地址 → 持卡服务器 | 不创建 AcceleratorWorkload/Lease/Claim |
| Managed | AcceleratorWorkload → 控制面选择与预留 → Pod/Runtime 注入 → 持卡服务器 | 使用现有 Workload/Lease/Claim |

内置计算实验应复用同一业务程序、相同输入及参考文件。Managed 不允许从终端强行覆盖控制面选中的 TCP 地址。Standalone 使用已配置、可达的真实地址。两种模式不要求重复启动两个 Server；如果同一个服务端已经可达，直接共用。不要为同一物理卡同时启动未协调的多个独占 Runtime 服务。

当现有 K3s Service 只在集群内部可达时，可以复用既有端口发布/转发方案，明确绑定地址、生命周期与作用域；不自动开放所有宿主机端口，不使用未经配置的外部地址。若现场只具备同一物理服务器的容器隔离 TCP 试验，则明确标注 Same-host isolated TCP，而不是 Cross-host。真实跨主机环境到位时，再验收客户端与持卡节点身份、网络路径与设备隔离。

### 3.3 启动与实际端口

保留现有 `demo.sh start` / `demo-docker.sh` / `configure` / `servers` / `inspect`。先读取真实现行配置，不重复部署已经正常工作的服务。建议启动后打印一次中英文说明：

```text
异构加速器管理平台 / Accelerator Control Plane
客户端 / Client: <hostname>    模式 / Mode: Managed
控制面 / Controller: <Ready / actual status>
本地可调度资源 / Local allocatable: <actual>
远端 / Remote: CoreX <node> | MLU <node>
计算地址 / Compute: <actual host:port, TCP>
观察地址 / Observation: <actual URL, HTTP>
当前拓扑 / Topology: <same-host / cross-host / unknown>

远端观测 / Open observer on accelerator host:
  <实际可用的启动命令；配置文件已定位时提供完整命令>
```

端口的说明以当前配置为准：样例 K3s Service 的计算/观察端口为 50051/TCP、50052/HTTP（`GET /v1/observation`），Controller 样例 metrics/health 为 8080/8081，K3s API 常见默认 6443。当前 configure 支持自定义发布端口，截图中的 61052 等属于部署实例，不是全局固定端口。分别显示 Pod/Service/宿主机发布地址及可达范围，不能把容器地址误当成客户端可访问地址。观察接口仅在可信网络使用。

## 4. 终端首页设计（最重要的交付）

不沿用两个大面积空白面板。首页只承担当前运行状态与解释，不显示大段日志、全量表格、复杂图表或图片。保留 Rich；按实际终端宽高动态布局。默认宽终端使用紧凑左侧任务选择 + 主要执行流程 + 资源摘要；窄终端按上下顺序折叠，避免截断关键状态。

### 4.1 客户端首页示意

下图为排版示例，所有数字、阶段和时间必须来自实际事件。

```text
 ACCELERATOR CONTROL PLANE · 异构加速器管理平台
 Client: client01    Mode: Managed    Controller: Ready
 Local GPU/NPU: 0/0    Remote: 2    Free: 1    Reserved: 1    Pending: 1
 ─────────────────────────────────────────────────────────────────────────
 任务 / TASKS                 执行链路 / EXECUTION PIPELINE
 > K-Means                    ✓ 16:20:01 接收任务 / Submitted
   Transformer                ✓ 16:20:01 本地资源 / No matching local
   Image Inspection           ✓ 16:20:02 远端状态 / CoreX healthy
   API Validation             ✓ 16:20:02 选择设备 / Remote selected
   Scheduling                 ✓ 16:20:03 资源预留 / Lease bound
   Custom Job                 ✓ 16:20:04 启动容器 / Runtime injected
                              ● 16:20:05 设备计算 / Executing
 Backend: CoreX               ○          验证与回收 / Verify & release
 Profile: Demo
 ─────────────────────────────────────────────────────────────────────────
 资源 / RESOURCES
 CoreX MR-V100  Healthy | Session 1 | Reserved 1 | Available 0
 MLU370-S4      Healthy | Session 0 | Reserved 0 | Available 1
 任务 / JOBS: A Running · B Pending (resource reserved)
 ─────────────────────────────────────────────────────────────────────────
 当前任务 / CURRENT RUN: kmeans-<id>
 Batch 2/4  | Iteration 12/30 | Samples 1,000,000 | K 16
 [============------------]  已完成真实批次 / Completed batches 1/4
 最近事件 / Latest: 同步完成 / Sync completed · <actual timestamp>
 结果 / RESULT: Running · Numerical verification: Pending
 输出 / Output: <actual client-accessible result directory or Pending export>
 ─────────────────────────────────────────────────────────────────────────
 1 Home  2 Jobs  3 Logs  4 Resources  5 Results  H Help  Q Quit
 ↑↓ Select · ←→ Backend · M Mode · P Profile · Enter Submit
```

设计要求：

- 顶栏明确 Client/Observer、当前主机、Managed/Standalone、健康状态、更新时间。Standalone 无平台数据时用 N/A，不显示假的 Controller Ready 或 Lease。
- 菜单占有限区域，主页主视觉为调度与执行链路。任务完成后保留最后一次真实结果、路径及完成时间；选择新任务不会自动清空历史结果。
- 资源只需两三行简洁列表：后端、设备型号、Health、Session、Reserved、Available、Observation 新鲜度。详细地址/型号来源/端口等放 Resources。即使终端很宽也不拉出无意义空白区。
- 当前任务显示执行规模、批次/层/迭代的真实进度。未知总工作量时显示阶段、实际完成数量或不定进度，不计算假的百分比。K-Means 提前收敛是正常成功，不显示未完成。
- 首页突出结果：执行结束、退出码、数值验证是否通过、资源是否释放；保留少量关键数值即可。图像与 CSV 等仅显示路径，不在终端绘制。
- 首页最近关键事件限制 3–6 条，完整原始日志进入 Logs。运行中、等待、失败原因清晰可见；避免统一显示 Running。
- 配色克制：青色用于选中/标题，绿色用于已确认成功，黄色用于等待/未知，红色用于真实错误，灰色用于未开始。颜色不是唯一信息，必须同时有文字。
- 默认中英文双语。保留 `--lang zh|en|both` 和 `--plain`，普通终端和 Docker TTY 都可使用。中文宽度按显示列计算，不能错位。窄屏优先保证任务名、状态、进度、结果和退出提示。

### 4.2 执行链路必须有真实证据

不要把界面流程做成按时间自动播放的动画。将实际控制器状态、Pod、Lease、Observation、运行事件映射为页面状态。

| 阶段 | 数据来源与显示规则 |
|---|---|
| Submitted | Workload UID 或 Standalone 实际进程/容器创建结果 |
| Local inspection | Node/Inventory/Decision 的实际结果；没有候选明细时显示现有证据支持的信息，不补造 |
| Remote observation | Endpoint status、observedAt、Reason、Confidence；只有真实 RPC/HTTP 记录时才显示本次主动查询 |
| Waiting / Selected | Workload Conditions、Decision、SelectedMode、真实候选失败原因；重复 Pending 不增加伪进度 |
| Reserved / Bound | Lease/Claim 与 Workload 对应关系；区分 Lease Reserved 和 Bound |
| Starting | Pod phase、worker 状态、注入计划或已注入证据，区分计划与实际 |
| Executing | Application DEMO_EVENT 与服务器 native_launch/native_sync、Session；仅 Session 活跃不能证明 Kernel 完成 |
| Workload completed | 实际 Pod exit/Workload phase；不等于数值正确 |
| Verification | 读取独立校验产物/summary；自定义任务没有校验器时显示 N/A 或 Not configured |
| Released | 本任务 Lease Released/Claim 不再归属本任务；整张 Endpoint 不一定已经空闲（下一任务可能接续） |

验证、产物收集和资源释放可以并行或先后发生，不硬编码必须先验证再释放。流程展示允许分支；未观测到的短暂阶段显示 Unknown/Not observed，不能事后编造具体时间。对于 Standalone，平台调度和 Lease 阶段显示 N/A，改为显式目标地址 → 启动客户端 → TCP 连接 → 计算/校验/会话清理。对于 Managed Local，不显示远端连接和远端 Kernel。

### 4.3 远端 Observer 首页示意

```text
 REMOTE EXECUTION OBSERVER · 远端设备观测
 Host: <actual accelerator host>    Source: Direct    Updated: <time>
 ──────────────────────────────────────────────────────────────────
 CoreX MR-V100  Healthy              MLU370-S4  Healthy
 Compute: <address>                  Compute: <address>
 Observe: <URL>                      Observe: <URL>
 Session: 1  CleanupErrors: 0        Session: 0  CleanupErrors: 0
 Native launch accepted: <delta>     Native launch accepted: <delta>
 Sync events: <delta>                Sync events: <delta>
 ──────────────────────────────────────────────────────────────────
 选中设备 / SELECTED DEVICE: CoreX
 物理设备活动 / Native Device Activity: <real tool output summary>
 最近执行 / EXECUTION: <timestamp> native_launch accepted
                         <timestamp> native_sync completed
 会话 / SESSION: <actual ID if supplied; otherwise Unknown>
 日志来源 / Log source: <actual file or container>
 观测范围 / Scope: <source/window, aggregate or per-session>
 ──────────────────────────────────────────────────────────────────
 1 Home  2 Logs  3 Resources  H Help  Q Quit   ←→ Switch device
```

同一终端实例可以切换 CoreX/MLU 或同时展示两个后端。直接观测时，不虚构平台 Lease/Available；Platform 模式可另显示真实账本，但应注明来源。原生工具如果能够提供真实显存或利用率，可用一行数据显示即时活动；不要求生成性能图、采样对比或吞吐指标。工具缺失/无权限时显示 Unknown，并保留实际错误。统计 launch 与 sync 的含义不可混淆，历史累积数和本观察窗口增量要区分；日志轮转后记录新窗口，避免将旧任务日志当作当前执行。

## 5. 任务持续时间及真实计算增强

### 5.1 原则与目标

现有任务太快的原因可能包括 TUI 固定中档、单张图像、K-Means 快速收敛、小 Kernel 保持会话等。先在目标设备上执行真实任务，确定计算阶段的持续时间，而不是把镜像启动、等待调度、CPU 校验或文件传输时间计作设备计算。

目标：默认 Demo profile 下，较复杂任务有约 **30–90 秒可观察的真实计算窗口**，竞争演示中 A、B 应有足够时间观察交接。此为交互体验目标，不是性能 SLA，不发布性能测试数据，不保证两设备同样长。API 不强行延长。若硬件限制无法达到目标，给出真实执行时间范围与原因，选择可行配置，不伪造或隐藏。

保留 Smoke/Medium/Large，新增 Demo（或在现有 Large 上配置 repeats/batches 的等价机制），允许分别为 CoreX 和 MLU 配置经过实测的批次数。不要在 C++/Python/TUI 多处重复定义规模；使用现有 profiles、参数和参考生成器形成一致配置。运行前打印实际规模与重复次数，支持显式选择。建议初始尝试下表，最终值以真机校准结果为准。

| 任务 | 初始 Demo 规模建议 | 持续方式 |
|---|---|---|
| API | 现有代表性行为测试全集（按已支持能力） | 正常速度执行，结果留屏；不插入 sleep |
| Transformer | 已有 Large：S=1024、H=1024、Heads=16、FFN=4096、L=4、Decode=128 | 先尝试 2–4 个完整计算轮次，必要时验证更大 S/L/Decode |
| K-Means | 100万–500万样本、16–32维、16–32类、最大30–50轮 | 先尝试 3–8 组不同数据/初始化，正常收敛 |
| Image | 1024² 图像，64 张起步，可调整为 32–256 张 | 不同图像逐批处理、实时汇总 |
| Scheduling | A=真实 K-Means 或 Transformer，B=同后端真实任务，C=另一后端可选 | A 活跃后提交 B，观察 Pending 与接续；无需固定 sleep |

禁止为延时编造迭代次数、重复打印日志、故意使用低效实现、无意义运行 Kernel 或默认会话空等。既有 `hold` 和 `DEMO_OBSERVATION_HOLD_SECONDS` 可用于明确标注的机制验收或可选暂停，但正式计算 Demo 默认不使用；若实际使用必须显示 HOLD / Session alive, compute completed，和计算时间分开。

### 5.2 Transformer

保持当前手写 Transformer 计算链路、固定权重和 CPU 参考，继续包含 Prefill-like 与 Decode-like KV Cache；不新增 Tokenizer、LM Head 或完整模型推理。已有实现应复用，不再重写一个模型执行器。

- 每轮包括真实 Hidden States、QKV、RoPE、Attention、FFN、Residual、KV Cache 计算；多轮之间重置 Cache/状态或按明确的任务定义连续使用，不能越界或使用上一轮脏数据。
- 优先使用已有已验收 Large 配置，利用多轮计算延长观察窗口。更大序列/层数需同步更新 profile、内存估算、参考数据生成、数值容差、构建和实际硬件验证。
- 权重可复用，输入采用固定不同种子并保证参考对应；如果重复同一输入也需真实执行并声明 repeats。中间 Tensor 继续保留设备端，避免仅为了显示进度额外大量 D2H。
- 进度事件：轮次、Prefill 层、Decode step/层、Cache 长度、已提交 Kernel 数、已完成同步点。已有 `decode_layer` 不自动等于完成同步；需要在已有 sync/读回之后发出明确完成事件或标注 submitted。
- 验证：所有轮次都检查最终输出与独立参考，并核查预期的 KV Cache 内容/布局；可沿用分阶段验证策略。输出各轮次摘要、误差、Cache 长度、实际次数、结果文件目录。不要只验证第一轮然后默认其余 PASS。

### 5.3 K-Means

保留当前标准化、迭代聚类、归约、异常评分和 CPU 参考逻辑。当前合成数据规则比较明显，快速收敛属正常行为；不关闭收敛判断。

- 用不同种子、不同中心/簇方差和适度重叠的数据组，保持确定性与可复核参考。异常数据标签用于算法评估，不宣称真实工业故障识别。
- 每个批次都真实计算标准化、聚类、归约及最终分类；设备内存可逐批复用，避免把所有批次同时驻留导致不必要的 OOM。
- 每轮输出 inertia、center shift、已完成迭代、收敛原因；每批次输出样本数、分组计数、实际迭代数和数值验证。
- 首页：Batch i/n、当前 iteration、samples、clusters、converged / max iterations。全量 labels、centroids、convergence.csv、PNG 及异常结果继续保存，不绘制到终端。

### 5.4 Image 与 API

Image 使用一批不同的输入/参考图像，变化缺陷位置、大小、形状和噪声；复用滤波、差分、Sobel、阈值、形态学、CPU 连通区域处理。每张/每批都走实际 Kernel 与独立验证，累计通过数、失败数、缺陷数量。可只保留代表性预览图片及完整可复核数据，避免产物无限增长。没有真实标签的输入不显示虚假 IoU。首页只显示 processed/total、regions、verification 和输出地址。

API 复用已存在的两 Runtime 代表性行为测试。以实际测试用例为单位记录 PASS/FAIL/SKIP、调用覆盖和失败原因，不把未执行 API 算作通过，不强求后端都支持 Graph 等不同能力。主页面保持结果摘要，完整 API 列表和日志保存到文件。

### 5.5 规模校准和资源预算

在两后端各跑 Smoke → Demo，确认真实计算持续、多次进度与服务端活动可观察；逐步调节真实批次数，保证任务总时限、PVC 容量、CPU reference 体积、容器内存和设备内存满足要求。当前 runner 的 2Gi PVC、4Gi worker memory、3600s activeDeadline 等设置是基线而非不可更改常量；若扩大任务导致不足，应按真实产物/内存需求配置，避免无意义全局放大。参考数据提前生成，现场不编译。验收保存时间戳、配置、同步证据和结果，不产出性能基准报告。

## 6. 从演示启动器到通用任务执行入口

控制面已支持 `AcceleratorWorkload.spec.podTemplate`，无需新增调度 API、数据库或独立任务队列。TUI 与 CLI 是现有 Kubernetes API 的客户端。支持两类任务：

- Demo Task：内置 API/Transformer/Image/K-Means/调度实验，使用统一镜像、参考和校验器。
- Custom Job：由用户提供兼容目标 Runtime 的容器镜像、command/args、设备需求、placement、必要环境与卷。优先实现 YAML 提交与模板生成，TUI 可输入文件路径或选择已有模板。无需开发复杂表单编辑器。

建议最小接口（具体兼容现有 argparse 结构）：

```bash
./demo.sh submit workload.yaml
./demo.sh jobs
./demo.sh describe workload <name>
./demo.sh logs workload <name> --follow
./demo.sh cancel <name>
./demo.sh results <run-id>
```

通用任务模板：

```yaml
apiVersion: accelerator.qcrs.io/v1alpha1
kind: AcceleratorWorkload
metadata:
  name: custom-compute
spec:
  accelerator:
    deviceType: GPU
    vendor: iluvatar
    count: 1
    containerName: worker
  placement:
    mode: Auto
    order: [Local, Remote]
  podTemplate:
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      containers:
        - name: worker
          image: compatible-compute-app:v1
          command: ["/app/compute"]
```

镜像必须与设备厂商、架构、编译器 ABI、已支持 API 兼容，不承诺任意 PyTorch/CNN/LLM 或 Docker 镜像都可远程运行。通用任务第一阶段只要求 Managed，Standalone 继续提供已有内置应用的独立运行；如支持自定义 Standalone，需显式配置运行库与地址，不应改变 Managed 安全边界。

普通任务的成功条件是实际 Workload/Pod 状态、退出码和本任务资源释放。若用户没有提供数值校验器，必须显示 Numerical Verification: N/A (not configured)，不要求输出 DEMO_EVENT 或 summary.json；未知进度允许按阶段显示。运行失败保留真实错误。取消时通过控制面已有生命周期删除/回收机制，只作用于指定命名空间、UID 的任务，不直接修改 Lease status 或强制释放其他任务。

## 7. 多任务与调度演示：重要的语义调整

现有 TUI `submit()` 拒绝在上一个任务未结束时提交；现有 `Execution.run()` 部分前后检查假设独占且 Endpoint 初始空闲、最终归零。仅删除 TUI 判断会导致 runner 预检/验收冲突，必须同时调整执行组织。

### 7.1 分离普通执行与独占验收

- 普通提交（Job execution）：允许目标繁忙时提交 Managed，真实 Pending 由控制面决定；根据 Workload UID、Pod UID 和 Lease 追踪本任务，不等待整个 Endpoint 归零，也不将其他任务 Session/Kernel 当成本任务。
- 严格独占验收（Isolated verification）：保留当前 `run`/`test matrix` 的独占检查、完整 server evidence、数值与资源归零判定。可以新增 `--verification isolated|job` 或独立入口，但不要静默弱化已有脚本验收。TUI 的日常提交选择普通执行，单独验收明确选择 isolated。
- 内置任务在普通执行下仍验证自己的数值结果，并记录执行和本任务回收；缺少严格服务器身份关联时明确标注 evidence scope，不等同于原隔离验收 PASS。
- Standalone 不受平台原子 Lease 保护。普通演示主动检查目标空闲，外部占用场景显式受控。不能宣称外部客户端被平台原子拒绝，也不允许无意干扰其他运行任务。

### 7.2 任务列表和可恢复观察

保留后台采集及启动子进程机制，改为按 run ID/Workload UID 记录状态和选择当前任务，不能总是 `children[-1]`。从 Kubernetes 查询当前及近期历史任务，切换终端/退出 TUI 后仍能重新观察受管任务；不要因关闭观察窗口就删除 Workload。无需新数据库，使用 CRD 状态与本地结果目录。若已有 runner/collector 负责收集结果，应明确退出终端后的生命周期、恢复采集方式及日志路径。

### 7.3 正式调度演示

1. 终端 A、B 启动并确认目标端点健康且空闲，本地无匹配可调度资源时明确显示。
2. Managed 提交真实计算 A（CoreX K-Means Demo），观察选择、Lease、注入、远端计算与实际进度。
3. A 获得资源且确认 Session/计算活跃后，提交同后端 B（Transformer Demo）。B 应进入 Pending；独占竞争场景明确限制同一个候选 Endpoint，不能误分配另一块资源。显示真实 Unschedulable 原因和无 Pod 证据。
4. 可提交另一后端 C（MLU Image），展示独立任务同时运行，不称分布式计算。
5. A 正常退出，本任务 Lease/Claim 释放，B 自动接续。同一 Endpoint 可能直接转为 B 占用，不强行要求中间出现 Available=1 或 Session=0 的采样帧。
6. B/C 完成，最终在无其他任务的验收环境下观察新鲜状态恢复、无残留资源，查看全部数值结果与路径。

真实计算 A 如果提前结束，本次竞争没有被观察到，则调整经过验证的 repeats 后重跑，不显示伪 Pending。现有小 Kernel + Hold 的 `test platform` 机制测试保留；可新增 `test scheduling-demo` 或明确选项，用于真实计算演示。外部 Standalone 占用 → 平台检测 UntrackedSessions → Managed 等待 → 释放后继续的场景保留，使用真实运行记录。外部会话数与平台 Lease 不一一对应；没有 identity handshake 时只做受控窗口关联。

## 8. 页面、操作、日志与输出地址

客户端最多五个主要页面。Observer 复用相同 UI 组件，但只保留 Home/Logs/Resources 和 Help，不展示不适用的任务提交功能。

| 页面 | 主要内容与操作 |
|---|---|
| Home | 任务选择、执行流程、当前任务真实进度、少量结果与输出路径 |
| Jobs | 运行/等待/完成/失败；选择任务、查看详情、取消指定任务、切换观察 |
| Logs | 当前所选任务的应用、Runtime、Controller、调度事件；不限定当前终端提交的任务 |
| Resources | 本地物理与可调度资源、远端 Endpoint、服务地址、端口、健康、Session、Lease、观察来源与新鲜度 |
| Results | 任务历史、实际执行状态、独立验证摘要、输出目录、主要报告文件；不渲染结果图片或完整数据表 |

可复用现有 `1/2/3` 页面机制调整导航，保留现有命令行接口。建议按键 `1–5` 切换、方向键选择、Enter 确认、M 切换执行模式、P 选择 profile、F 跟随日志、H 帮助、Q 退出。Observer 上禁用不适用操作，给出简明提示。退出界面不停止共享服务或他人的计算。

### 8.1 智能日志查看

不引入 AI 日志分析服务。使用已有结构化事件、真实状态和简洁的规则生成双语说明即可。

- 按来源区分 Application / Runtime / Controller / Scheduler Events / Launcher。切换任务时按 UID、Pod 引用和时间窗重新读取日志，不混入另一任务。
- 日志支持实时 follow、上下滚动、暂停滚动、按关键字筛选、指定 tail、查看原始内容、导出真实日志文件。原生日志英文原文保留；双语只用于事件解释和 UI 字段。
- Pending 没有 Pod 时显示实际调度原因和等待状态，而不是报成日志读取失败。日志通道不可用、EOF、Pod 已更换、权限不足分别显示，不虚构日志。
- 退出 Logs 返回首页时保留当前任务选择和进度；后台采集不阻塞输入或绘制。避免每次刷新重新读完整巨量文件，复用 `EventLog` 增量解析和现有 Reader。
- 首页关键事件从实际 `DEMO_EVENT`、`DEMO_PLATFORM`、`DEMO_SERVER_EVENT`、CRD Conditions 等归一化提取。支持事件时间、来源、run ID（若有）、阶段、状态。不要在 CLI 里重新执行资源选择，不将控制面推测变成已发生事件。

### 8.2 结果展示约定

各实验正常完成后，在 Home 与 Results 展示不超过几行的摘要。图片、Attention Heatmap、聚类图、完整 API 表格、Tensor、CSV、混淆类统计均不必嵌入 TUI。根据真实产物显示文件地址即可。示例：

```text
完成 / Completed: transformer-<run-id>
执行 / Execution: Succeeded | Exit code: 0
验证 / Verification: PASS | Max absolute error: <actual>
计算 / Computation: <actual batches, layers, cache length>
回收 / Resource release: Lease Released
输出目录 / Output directory: /actual/client/results/<run-id>/
报告 / Report: /actual/client/results/<run-id>/summary.json
详细结果 / Artifacts: /actual/client/results/<run-id>/artifacts/
```

每类任务只需关键值：API 的通过/失败/跳过数量；Transformer 的轮次、层数、Cache 长度与误差；K-Means 的样本数、实际收敛轮次、最终损失；Image 的处理数量、缺陷区域统计与验证状态；通用任务的退出码及用户声明的产物路径。所有未生成指标显示 N/A，不编造。

路径必须真实、明确归属主机、且使用者能够访问。Docker/K3s 容器内 `/results` 不等同于客户端宿主机路径；PVC 中的文件在导出完成前标记 `Pending export`，导出失败则显示实际错误及重新获取方式。Docker CLI 映射目录时同时记录宿主机和容器路径，界面优先显示宿主机可访问路径。如果 CLI 在 SSH 服务器上，明确 `host:/absolute/path`，不要让用户误以为 Windows 本地已有文件。可提供 `results <run-id> --export <dir>`，不为此新增 HTTP 文件服务。

保留现有 evidence/summary/manifest 体系；每个 run 独立结果目录，批次产物使用子目录或唯一文件名，禁止覆盖前一轮证据。通用任务的文件获取依据用户已配置的卷或输出契约；无产物时显示 Not configured，不自动读取任意宿主机文件。

## 9. 统一 CLI 与容器化交付

以现有 `demo.sh` / `demo-docker.sh` 为入口，不另外建立一套启动器。现有命令应兼容，以下新增参数/命令属于目标接口，允许使用等价实现并在演示手册中统一。

```bash
# 本地客户端：启动或连接现有平台，检查资源
./demo.sh start --mode managed
./demo.sh inspect local
./demo.sh inspect platform
./demo.sh servers
./demo.sh interactive --mode managed

# 远端持卡主机：同一套 CLI，加载该主机实际配置
./demo.sh observe all --source direct
# 或指定后端；URL、日志地址读取本机配置
./demo.sh observe corex --source direct
./demo.sh observe mlu --source direct

# 若持卡节点使用 Platform observer（需要受限只读 kubeconfig）
./demo.sh observe all --source platform

# 两种计算模式；Standalone 由配置解析直接地址，Managed 不覆盖调度地址
./demo.sh run transformer --backend corex --mode managed --size demo
./demo.sh run kmeans --backend corex --mode standalone --size demo
./demo.sh run image --backend mlu --mode managed --size demo

# 日常提交与严格验收的区分，具体参数按实现统一
./demo.sh submit workload.yaml
./demo.sh jobs
./demo.sh logs workload <name> --follow
./demo.sh results <run-id>
./demo.sh test scheduling-demo --backend corex
./demo.sh test occupation --backend mlu
```

容器交付继续使用既有 CLI/Workload/Server/Client 镜像及 K3s 导入流程。客户端 CLI 容器不需要物理设备访问或 Docker Socket；Standalone 复用已有授权宿主机 launcher。Observer 优先运行于持卡主机，可使用现有 CLI 镜像或同版本宿主机 CLI；如容器无法读原生工具/日志，提供已有宿主机命令或只读数据源映射，不赋予无关特权。Direct 观察不要求挂载 kubeconfig。Platform 模式使用受限权限。共享服务不得因进入/退出 TUI 自动重启。

实际启动说明必须可直接操作，不再仅给出 `ssh <ip>`、`/path/to/runtime.log` 等未解析占位内容。缺少配置时显示具体缺项、配置命令和原因。远端本机启动命令需与服务实际部署类型（Docker、K3s）一致；Observer 若使用 Pod 日志，需要明确取得本机真实日志的方式。各模式中的真实运行地址和端口都需列出。

## 10. 验收标准与测试矩阵

保留现有 V2 严格验收与回归，不将旧证据替代本次运行。所有新增功能应有单元测试、构建测试、容器/K3s 测试和真实硬件证据。至少完成如下场景：

| 编号 | 场景 | 通过条件 |
|---|---|---|
| T01 | 两端启动 | 同一 CLI 版本，Client/Observer 角色正确，真实主机/端口、设备信息与来源一致；不重复启动 Controller |
| T02 | Direct 独立观察 | 不依赖 kubeconfig；实际 HTTP/设备/日志可观测；缺失时明确 Unknown，不假造平台 Available |
| T03 | API | 两后端代表性 API 行为校验，统计与真实执行一致，结果保留 |
| T04 | Transformer Demo | 两后端真实多轮计算、Prefill/Decode-like/KV 校验；进度可观察；无默认 hold 冒充计算 |
| T05 | K-Means Demo | 两后端真实不同批次、正常收敛、逐批数值校验及最终产物 |
| T06 | Image Demo | 两后端批量不同图片，实际处理、数值校验和结果地址有效 |
| T07 | Standalone / Managed 对照 | 同一业务计算分别真实执行，输入与参考可复核；Standalone 不建 Lease；Managed 真实分配与注入 |
| T08 | 本地无匹配设备 | 物理设备、容器访问权限、K8s allocatable 分开；Auto 真实选择 Remote；不误用 shim 的 DeviceCount |
| T09 | 多任务竞争 | A 真正计算期间 B 同 Endpoint Pending 无 Pod；A 释放后 B 接续；两者结果正确 |
| T10 | 异构独立并行 | CoreX/MLU 两任务各自真实执行，互不混淆状态和产物 |
| T11 | 外部占用 | Standalone 建立实际会话、平台观察未登记会话并阻止新分配，释放后恢复 |
| T12 | 通用任务 | 使用非内置 DEMO_EVENT 约定的真实兼容计算镜像提交，验证 Pod/Lease/退出状态，数值无校验器时 N/A |
| T13 | 任务恢复/取消 | 重新进入控制台可追踪已有任务；取消指定 Pending/Running 任务后仅清理其资源；他人任务不受影响 |
| T14 | 日志与结果 | 选择不同任务查看正确 UID 对应日志，跟随/筛选/导出工作；产物路径真实可访问，失败有明确说明 |
| T15 | 终端交互 | 常见宽/窄终端和 Docker TTY 运行；中英文正确显示；页面不冻结；任务结束仍保留结果 |
| T16 | 真实观察与异常 | 观察中断、过期、日志缺失、计算失败或校验失败均不显示 PASS；不同来源状态分开 |
| T17 | 最终清理 | 本任务资源正确回收；所有隔离验收任务结束且无其他任务时，新鲜 Endpoint 显示资源恢复、无泄漏 |

校准任务持续时间时，保存实际开始/同步/结束事件与观察快照，确认远端活动在计算阶段真实发生。目标是让演示者能看到连续真实进度，不要求固定秒数；若某一后端完成得较快，通过调节经过验收的批次数解决，不以空等时间充数。观察快照周期与任务规模须匹配。必须有至少一个实际可观察的竞争完整流程；仅通过静态 mock 不算通过。

验收报告必须区分：已完成且真机通过、已完成但仅静态/单元测试、环境阻塞、未实施。真实跨主机、本地 Device Plugin LocalOnly、未支持 API、完整模型推理等未获得证据时明确标注范围，不扩大结论。

## 11. 开发实施顺序与交付

建议一次完成本轮目标，不要把每个小步骤拆成多次确认。优先处理当前用户现场体验和平台执行正确性。

| 阶段 | 修改重点 | 完成标准 |
|---|---|---|
| A | 审查 `demo/`、配置、V2 证据与当前运行环境 | 记录实际基线，确认可复用部分及阻塞 |
| B | 调整 profiles、真实批次、进度与产物 | 三种计算 Demo 在两后端可观察且验证正确，API 原有测试不回退 |
| C | 普通任务路径、通用 YAML 提交、任务生命周期 | 支持多任务提交/等待/选择/取消，与严格验收模式分离 |
| D | 本地 Home、Jobs、Logs、Resources、Results | 首页流程清晰、结果留存、日志独立、无大图表及假数据 |
| E | 同一 TUI 的 Observer role、配置与启动 | 在持卡主机直接观察真实设备和 Runtime，两后端可切换，独立于控制面 |
| F | Docker/K3s 回归与现场脚本 | 双模式、真实竞争、外部占用、通用任务及清理验收，交付可重复启动的环境 |

主要改动放在 `accelerator-control-plane/demo/`。确实缺少必要的原生事件才调整 Runtime 的轻量观测代码，优先使用现有补丁机制和真实日志。不要重写控制器、另起任务状态数据库或为演示而引入过度抽象。已有实现保持清晰，改动与需求直接对应。

最终提交：

- 完整实现、单测、构建与容器化脚本；保留原有运行方式兼容性。
- 经过真机校准的 Demo profiles，明确两后端实际任务规模与可观察性，不输出性能排名或基准测试。
- `DEMO_RUNBOOK.md`：客户端和持卡主机分别执行什么命令、实际配置与端口、两模式、主页与日志操作、如何查看产物、如何进行真实计算竞争、异常如何处理。
- 至少一组真实双端现场截图或终端录制证据、原始日志、CRD/Observation 快照、数值校验文件及验收报告；截图只用于验收记录，不要求集成到终端界面。
- 最终交付报告：逐项 PASS/FAIL/SKIP/BLOCKED、阻塞证据、未验收边界及改动说明，记录三个仓库和镜像版本。

## 12. 给开发 AI 的执行指令

以本文件 `Accelerator_Platform_Demo_Enhancement_V3.md` 为本轮完整 Goal，结合原 V2 实施规范和三个仓库的最新代码。复用当前 demo、CLI、Runtime、控制面与容器化实现，不推翻重做。重点完成真实长任务、主页流程及结果摘要、本地与远端共用 CLI 的双端显示、Standalone/Managed 双执行模式、通用任务提交和多任务调度、智能日志及真实输出地址。不要增加图片/复杂表格终端渲染，不增加性能测试、额外调度器、Web 前端或无关算法。

按照文档完成开发、构建、测试和真实硬件验收，所有结果及日志必须真实。优先一次推进完整目标，遇到硬件或环境阻塞时保留证据并继续其他独立工作。最终交付代码、镜像、配置、双端启动手册和验收报告。
