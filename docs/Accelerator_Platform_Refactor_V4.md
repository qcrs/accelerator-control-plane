# 异构加速器平台 V4：架构收敛与双端演示重构

**实施规范 / Implementation & Acceptance Plan**

适用仓库：`accelerator-control-plane`、`x-remote-runtime`、`mlu-remote-runtime`

版本：V4 · 2026-12-10

> 本文作为本轮完整开发 Goal。基于现有 KVM、Docker、K3s、Remote Runtime 和 V3 工作台进行增量重构，不再叠加一套独立演示系统。与 V2/V3 冲突的演示、构建、日志及保留规则以本文为准；已有 Runtime 兼容性和正确性验收继续有效。本文中的界面、命令和新增能力为实施要求，不是已完成的结果。

> 当前实现与现有 KVM 的真实验收见 [V4 实测报告](v4-validation.zh-CN.md)；启动、服务、CLI、日志和清理命令见 [V4 现场手册](V4_RUNTIME_GUIDE.zh-CN.md)。跨物理主机、完整 VM 冷迁移启动和新机器重装仍须在目标环境验收，不计入本机通过范围。
> 调度排队展示和同一客户端连续两轮执行的后续修复见 [调度补验报告](scheduling-refresh-validation.zh-CN.md)。

## 1. 目标与范围

展示的核心是我们自己实现的服务和系统架构，而非算法本身、历史任务管理或性能数据。观众应该从两个终端看到以下完整链路：

1. 客户端检测本机和已注册远端资源，明确选择哪种设备、哪套兼容的编译环境。
2. 在无卡 KVM VM 的 Docker 构建容器中真实编译本次业务源码，准备对应运行镜像。
3. 统一控制面接收 Workload，进行实际资源选择、独占预留、Lease 管理、Runtime 注入及 Pod 启动。
4. 持卡服务器收到实际 HTTP 观察请求、TCP 计算连接，并调用原生设备 API 和 Kernel。
5. CoreX 和 MLU 可以独立并行运行；同一独占 Endpoint 被占用时，其他任务等待，由控制器接续调度。
6. 本地收到真实计算结果、完成独立数值验证，远端会话和设备资源正确清理。

### 1.1 本轮必须保留

- 当前真实 KVM VM 隔离环境、VM 自己的 Docker 构建环境、K3s 和唯一的演示控制面。
- CoreX / MLU Remote Runtime 现有 ABI、协议、客户端注入、服务端原生执行和 Observation。
- API、Transformer（Prefill-like / Decode-like / KV Cache）、图像缺陷检测、K-Means 四类既有负载及调度验收。
- Managed / Standalone 两种运行模式；通用已构建镜像 Workload 提交入口保留，但不占据首页主要面积。
- 既有严格独立验收和正式证据归档，不因终端简化降低验证标准。

### 1.2 本轮不做

不引入 Web 前端、数据库、第二套演示调度器、额外常驻 Agent、分布式算法、完整模型推理、性能测试、独立 Transfer 实验、复杂图片/表格渲染、无关 API 扩展。不要增加历史管理页面和复杂交互表单。不要为了演示写死假数据或不断加入补丁式入口。

## 2. 当前实现与重构入口

审查基线为本轮讨论时 `accelerator-control-plane` 的 `b6c8a5cf27851987a05cebffba5e0e9491d65911` 附近实现；执行前以三个仓库实际 HEAD 为准。主要问题及建议修改位置：

| 当前问题 | 现有位置 | 重构方向 |
|---|---|---|
| 宿主机默认打开客户端工作台 | `deploy/vm-local/hostctl.py`、`deploy/vm-lab/platformctl.py` | 服务端默认启动只读 Observer，而非 `interactive --mode managed` |
| 现场编译与 TUI 提交分离 | `deploy/vm-local/run_source.py`、`platform.sh`、`demo/terminal.py` | 复用同一个源码任务入口，终端默认真实编译 |
| 单应用镜像继承上一个镜像 | `deploy/vm-local/build_workloads.py` | 固定运行基础镜像，按内容复用，取消链式继承 |
| 双卡固定配置、固定健康检查 | `deploy/vm-local/deploy.py`、`install.sh`、`hostctl.py`、`demo/system.py` | 从注册目标与兼容性清单动态生成资源及镜像配置 |
| 任务页面、日志来源与结果重复 | `demo/terminal.py`、`demo/jobs.py`、`demo/ui.py`、`demo/event_log.py` | 同一状态快照，不同角色渲染，关键日志/原始日志切换 |
| 每 3 秒同步所有 VM 历史结果 | `deploy/vm-lab/platformctl.py` 的 `server()` / `sync_results()` | 默认停止全量同步；客户端保留结果，按需导出 |
| 调度演示已有真实计算，但限制单个固定 Endpoint | `demo/scheduling_demo.py`、`demo/scenarios.py` | 依据所选兼容池组织 A/B/C 实验，保留真实竞争验证 |
| Demo 参数较大且各后端不一致 | `demo/profiles.json`、`container_entry.py` | 按真实计算观察窗口校准，不盲目加批次 |

现有 `PlacementPolicy.poolSelector` 可以用于限定兼容资源池。不要假定已有任意 Endpoint pinning 字段；需要精准指定某张卡时，优先使用仅含该目标的已配置独占池及现有选择条件。若无法精确约束，应在 UI 明确显示选择的是兼容设备类型/池而非具体物理卡。不得在不验证实际选择条件的情况下声称已经固定了目标。

## 3. 目标部署架构

```mermaid
flowchart LR
  subgraph VM[客户端 KVM VM — 无设备透传]
    UI[Client Console] --> INV[资源预检 / 目标确定]
    INV --> B[Docker SDK Builder]
    B --> I[应用产物 / 运行镜像]
    I --> CP[VM K3s Control Plane]
    CP --> L[Lease / Claim]
    L --> P[Workload Pod / Remote Client]
    P --> R[结果导出 / CPU 校验]
  end
  subgraph H[持卡端：可为同一或不同物理服务器]
    S1[CoreX Runtime Server] --> G[CoreX GPU]
    S2[MLU Runtime Server] --> N[MLU NPU]
    O[Server Console] -. 只读本机观测 .-> S1
    O -. 只读本机观测 .-> S2
  end
  CP -. HTTP Observation .-> S1
  CP -. HTTP Observation .-> S2
  P <-->|TCP| S1
  P <-->|TCP| S2
```

- 当前实验：VM `accelerator-client-vm` 与持卡宿主机 `server310p` 位于同一物理主机，但拥有独立操作系统、Docker/K3s、网络边界；VM 不透传 GPU/NPU，不使用宿主机 Docker Socket。只称为同物理主机的独立 VM TCP 远程执行，未经实测不称为跨物理主机验收。
- 未来：客户端可部署在其他兼容 Linux 主机；CoreX 和 MLU 可分别位于不同服务器。不要把 KVM 启动脚本、端口转发、地址或宿主机路径当作平台核心依赖。
- VM 的控制面是本轮唯一分配权威；宿主机历史控制面如为保留 Runtime 部署而存在，不能与 VM 控制面同时为同一设备分配任务。不同集群 Lease 账本不共享。
- Client / Server 复用公共 TUI 组件、日志格式和配置解析；Server 不需要访问 VM Kubernetes API 或同步 VM 结果才能展示本机设备和原生服务。

## 4. 关键执行顺序：先确定目标，再编译，再正式调度

本节是最高优先级，替代 V3 中“先编译再查看设备”的表述。

### 4.1 区分设备预选和正式租约

用户说的“选卡之后才编译”，首先意味着确定本次应用的**目标后端、设备兼容类型、SDK/ABI 及候选资源池**。CoreX 与 MLU 的源码入口、编译器和运行库不能混用。

推荐保持已有控制器生命周期：编译之前执行真实资源预检，给出目标选择计划，但不提前占用设备；镜像准备完成之后提交 Workload，由控制面执行正式选择和独占预留。编译期间资源可能变化，所以提交后必须重新评估，不能将预检结果当成已经获得 Lease。

```text
用户选择任务 / 指定设备或 Auto（只在应用支持的后端中选择）
    ↓
读取本地容量、已注册远端 Endpoint、最新健康与会话状态
    ↓
确定目标后端 + 兼容池 + SDK/ABI + 源码入口（预选，不占卡）
    ↓
按需准备匹配的 Builder / Client / Runtime Base 镜像
    ↓
在 VM Docker 中真实编译本次源码 → 校验产物 → 准备运行镜像
    ↓
确保镜像已导入 VM containerd → 提交 AcceleratorWorkload
    ↓
Controller 再次检测候选资源 → 正式选卡 → Claim / Lease
    ├─ 资源忙：Pending，等待；不启动 Pod，不重复编译
    └─ 资源可用：Bound → Runtime 注入 → Pod 启动
                                      ↓
                             TCP → 远端原生计算
                                      ↓
                      任务退出 / Lease 回收 / 导出 / 数值校验
```

`Auto` 有两种语义，不要混淆：终端的自动后端选择（可选，必须从应用支持的后端中选定）与控制面的 `placement.mode=Auto`（本地优先，再尝试兼容远端）。默认让用户明确选择 CoreX / MLU，避免引入复杂的跨厂商编译规划。若之后要支持自动后端选择，选定后必须锁定编译兼容组；控制器只能在兼容组内分配，不能静默把 CoreX 程序发给 MLU。

- 目标已经忙，但健康且兼容：仍可编译和准备镜像，随后提交排队。正式调度等待不触发重复编译。
- 目标不可达或未注册：明确报告 Unknown/Unavailable/未配置。可以选择其他兼容资源或退出；如果显式允许等待，清楚说明只是等待可用资源，不能报告已选定可用物理卡。
- 预选目标和实际分配目标不同：仅允许同 ABI 兼容池内的选择，并展示实际 Endpoint；若要求特定卡，使用独立池约束，否则应拒绝该精准指定。
- 编译、链接、镜像准备失败：不提交旧镜像，不创建本次 Workload/Lease，不执行旧程序；保留本次失败日志。
- 如果控制面已经存在兼容的镜像型业务任务接口，继续保留；该入口的 Compile 阶段显示 `REUSED / N/A`，不能伪装成现场编译。
- 这里不要求在编译前由 Controller 创建正式 Lease。若坚持“先正式占卡再编译”，需重新设计构建期资源租约和失败回收，会增加无效占用，本轮不采用。

### 4.2 两种执行模式

| 阶段 | Managed（默认演示） | Standalone |
|---|---|---|
| 预检 | 本地资源 + 注册 Endpoint/Pool + 观察状态 | 显式目标 + 直接 Observation |
| 编译/镜像 | 同一套本地构建链 | 同一套本地构建链 |
| 启动 | Workload → Controller → Lease/Claim → Pod | 独立运行容器，显式 Remote Runtime 地址 |
| 执行 | VM Pod 中 Host 逻辑，远端设备 Kernel | VM 容器中 Host 逻辑，远端设备 Kernel |
| 资源回收 | Controller 自己的 Lease + Runtime cleanup | Runtime cleanup；不伪造 Lease |
| 结果 | 独立校验、路径 | 独立校验、路径 |

Standalone 不参与平台账本，允许作为受控的外部占用实验；不在 Managed 任务已经占用目标时直接强行连接。当前系统只能通过观察检测未登记会话，不能承诺对任意第三方进程的强制独占。两种模式都以真实运行而非模拟状态为准。

## 5. 环境检测与可移植部署

### 5.1 分清三个数据层

| 数据层 | 检测内容 | 来源 |
|---|---|---|
| 物理设备 | 本机有哪些真实设备、型号、数量、显存、驱动 | PCI/设备节点/厂商原生工具，按实际能力获取 |
| Runtime 服务 | 哪个服务在运行、实际地址、健康、活动 Session、cleanupErrors | 配置、进程或容器、HTTP `/v1/observation`、原生日志 |
| 平台可调度资源 | 可用、预留、候选池、等待任务 | K8s Node allocatable、Provider、Pool、Endpoint、Lease/Claim |

不能用替换后的 `cudaGetDeviceCount` / `cnrtGetDeviceCount` 证明客户端物理有卡；它可能返回远端设备。分别显示 VM 设备节点、原生库/访问探针、Kubernetes 可调度资源。无法采集时显示 Unknown，不显示虚构的 0。服务端设备显存及利用率只在原生工具确实支持时显示；本轮不进行性能测试。

物理卡存在不等于 Runtime 已部署；Runtime 健康不等于可调度；Session 数不等于物理卡所有进程占用数，也不等于 Lease 数。

### 5.2 配置收敛

复用 `targets.local.json` 与现有 Provider/Pool/Endpoint 资源定义。不要同时增加多份 YAML、JSON 和硬编码字典维护相同信息。建议最终只保留一个部署目标清单和一个镜像/ABI 清单，运行配置由它们生成；下例为逻辑示意，实际字段沿用已有 schema 或进行明确的兼容迁移。

```yaml
targets:
  - id: corex-a
    backend: corex
    host: <actual-host>
    computePort: <configured-port>
    observationPort: <configured-port>
    pool: <compatible-pool>
    abiProfile: corex-arm64-4.4
  - id: mlu-b
    backend: mlu
    host: <actual-host>
    computePort: <configured-port>
    observationPort: <configured-port>
    pool: <compatible-pool>
    abiProfile: mlu-arm64-neuware-3.5
```

- 目标可只有 CoreX、只有 MLU、同机双后端、分布于不同主机、同后端多个已注册 Endpoint。删除 `len(endpoints)==2`、固定要求双后端 Healthy、固定主机名/端口和数组位置等假设。
- 平台只查询配置或已注册的服务地址，不扫描任意网络；远端本机自动检测硬件，生成/校验可注册的目标信息。缺少匹配驱动/SDK 时明确不可用，不自动安装驱动或启动不兼容镜像。
- 地址来自目标配置及实际 Service/转发映射。当前 VM 示例：CoreX `10.0.2.2:64151` TCP、`64152` HTTP；MLU `10.0.2.2:64251` TCP、`64252` HTTP。这些仅是当前实验配置，迁移时不得写死。区分容器监听端口、Service 端口、客户端可达地址和宿主机本机访问地址。
- 任一未启用后端不应影响另一个后端启动。已配置但离线的目标显示原因，其他健康目标仍可运行。原有观察有效期和保守分配规则不变。
- 迁移到其他机器需校验 CPU 架构、编译器/SDK、Runtime 协议及设备兼容性；本轮不承诺任意 x86/ARM 混合执行或任意厂商支持。

### 5.3 镜像按需导入

| 类型 | 导入位置与条件 |
|---|---|
| Controller / CLI | VM；版本匹配已存在则复用 |
| SDK Builder | VM Docker；只有对应后端需要编译时才导入 |
| Runtime Client / 固定业务 Base | VM；选中后端需要时准备，运行镜像导入 VM containerd |
| Runtime Server | 持卡端；实际设备、驱动及镜像 ABI 匹配时准备 |
| 本次应用镜像 | VM；按本次编译产物内容决定是否需要新镜像/导入 |

镜像包清单需要提供角色、后端、架构、版本、镜像 ID/digest 与归档校验信息。Docker 已有镜像不代表 K3s containerd 已有该镜像；分别检查。缺失时按需导入，已有且内容一致则直接复用。无需重复生成或导入大归档。原有离线交付包和 SDK 基础资产保留。

无卡 VM 仍然可能需要 CoreX 和 MLU 两套 Builder/Client，因为编译目标来自远端资源而非 VM 本地 PCI 检测。

## 6. 真实编译与镜像复用

### 6.1 统一源码任务入口

以 `run_source.py` 和 `build_workloads.py` 为基础重构，不再新增并行的编译实现。TUI、CLI、调度场景共享同一个源码任务准备函数：`preflight → resolve target → prepare images → compile → prepare runtime image → submit/execute`（函数名由开发者按现有代码决定）。

- 默认演示：选择任务、目标、规模，确认一次即可执行真实编译。必须在终端看到真实 clang++（CoreX SDK）或 cncc（MLU SDK）命令、退出码与产物校验；构建容器不透传卡、不挂宿主机 Docker Socket。
- 只编译本次应用和所选后端。修改源码或头文件后应运行新的编译结果。不重新编译整个控制面、SDK、Remote Runtime 或全部示例。
- API 现有探针如继续复用，明确显示 `已有探针 / Prebuilt API probes`。若现场编译 API，接入既有探针构建机制并核验实际产物；不要求扩充底层 API。
- `--reuse-image` 可用于快速调试或通用镜像任务，显式显示复用；演示源码任务默认仍真实编译。普通算法参数变化不必强制重建 SDK 或应用镜像。

### 6.2 不重复构建镜像：编译与镜像是两个动作

每轮现场执行编译器，不代表每轮必须创建不同镜像。源码不变、编译产物相同，可以复用完全匹配的运行镜像。禁止为了让界面出现 Build 而重复打包相同内容。

```text
真实编译 → 获得新编译产物 → 计算运行资产内容指纹
    ├─ 完全匹配的运行镜像已存在：复用镜像（Image Reused）
    └─ 不匹配：从固定 Runtime Base 创建本次应用层（Image Built）
                  ↓
       containerd 已有匹配 ID？是：复用；否：导入
                  ↓
       固定本次任务镜像引用及应用 SHA256 → 提交
```

内容指纹至少覆盖运行 Base 镜像身份、客户端运行库身份、后端/ABI、应用二进制与实际运行资产（如入口脚本、必需参考或配置）以及镜像构建定义。记录源码/头文件、编译器版本、命令与产物摘要作为证据。不要仅用应用名称或标签判断可复用。

- 每个后端使用稳定、固定的运行 Base；禁止 `FROM 上一次生成的业务镜像` 连续叠层。
- 最小改动方案：从固定已有 base 加入本次编译产物；若入口仍要求其他程序，则由固定基础资产提供，不从上一任务镜像继承。保留其他应用的正确版本，不用全量重编来解决单应用构建。
- 本次任务使用不可变镜像身份或唯一内容标签及校验；后续构建不得覆盖正在运行/排队任务的镜像引用。配置快照按 Run ID 隔离，不共享可变 `backends[backend].image` 作为任务真相。
- 两后端编译准备和执行相互独立。对共享 Docker/containerd 的短时导入操作可用既有锁；不要在整个编译/远端计算过程中持有全局锁阻塞另一后端执行。
- 实际执行程序摘要与本次编译产物一致；不可将旧二进制或旧结果当作新计算。构建后失败仍须保留本次错误和可诊断信息。

## 7. 客户端主页：展示平台流程，而不是实现细节清单

使用现有 Rich TUI，保留 `Home / Logs / Jobs / Environment` 四页；结果摘要直接在 Home。完整文件路径可展开或复制，图片、复杂表格、CSV 原文不在终端渲染。

### 7.1 宽屏布局示意（非真实运行数据）

```text
 异构计算平台 / CLIENT                     VM: accelerator-client-vm | Managed
 本地设备: 无直接访问       控制面: Ready       COREX ● Running   MLU ● Running
 ───────────────────────────────────────────────────────────────────────────
 当前观察: [COREX] MLU       任务: Transformer-A (Running)    [切换任务]
 选择新任务: API / Transformer / Image / K-Means / Scheduling / Custom
 目标: CoreX · compatible pool       规模: Demo       编译: Fresh
 ┌──────────────── 平台执行流程 / Pipeline ──────────────┬── 当前资源 / Resources ─┐
 │ ✓ 任务接收与资源检测   Local=0, CoreX healthy         │ CoreX  Reserved 1      │
 │ ✓ 确定目标与编译环境   clang++ / CoreX SDK            │ Session 1 · Pending 1  │
 │ ✓ 源码编译            Fresh compilation succeeded    │ MLU    Reserved 1      │
 │ ✓ 镜像准备            Reused · containerd ready      │ Session 1 · Pending 0  │
 │ ✓ 平台提交            Workload accepted              ├── 当前结果 / Result ──┤
 │ ✓ 调度与租约           Remote · Lease Bound          │ Prefill: completed     │
 │ ✓ Runtime 注入与启动  Pod ready                      │ Decode: 64/128         │
 │ ▶ 远端计算            已观察真实同步事件              │ Verification: Pending  │
 │ ○ 回收 / 导出 / 校验                                  │ Output: Pending export │
 └───────────────────────────────────────────────────────┴────────────────────────┘
 最近事件: 已收到远端同步完成事件 / Native synchronization observed
 1 Home   2 Logs   3 Jobs   4 Environment   ←→ 设备   Enter 运行   H Help   Q Quit
```

- 窄屏使用垂直布局，避免大片空白、高饱和蓝底和横向截断。顶部始终显示两后端/已注册目标的运行概览；当前选中的任务流程才是主体。采用终端背景、少量边框、青色选中、绿色完成、黄色等待、红色失败。支持中文字符宽度和窗口变化。
- 不把历史已完成任务默认选为当前新任务；新提交配置和正在观察的任务必须分开。开始构建前先生成 Run ID，首页从预检阶段就可观察该任务，不等 Workload UID 创建后才显示。
- 不重复在主页、Jobs、Results 三处堆完整历史。主页只显示一个当前任务和其他后端简要状态，Jobs 查看当前活动及最近结果。
- 任务进度显示真实 batch、iteration、prefill/decode step 等完成计数；等待资源和编译中不显示虚构百分比。结果字段只展示实际采集的规模、结果数量、验证状态、产物位置等少量关键值。

### 7.2 每个阶段的证据来源

| 阶段 | 完成的真实依据 |
|---|---|
| 用户提交 | Run ID、实际输入参数、目标需求 |
| 预检与目标确定 | 本地容量快照、目标观察时间、兼容计划 |
| 编译 | 真实编译命令、退出码、产物 SHA256 |
| 镜像 | Docker 实际构建/复用、containerd 导入/复用校验 |
| 平台接收 | Workload UID（Standalone 为 N/A） |
| 正式调度 | Workload Decision/Conditions，实际选择目标或 Unschedulable |
| 租约 | 实际 Lease/Claim 绑定归属、目标（Standalone 为 N/A） |
| 注入启动 | 实际 Pod / RuntimeReady / worker 状态；Pod Ready 不等于设备执行成功 |
| 远端计算 | 应用事件、服务端原生 launch/sync 事件；标明关联范围 |
| 完成 | 程序退出、自己 Lease/Claim 释放、结果导出、独立校验各自独立状态 |

注意最后一阶段可能先释放 Lease，再导出和校验。按事实展示，不要求强行串成错误顺序。失败时仍可回收；`Pod Succeeded` 不等于数值验证 PASS。未捕获的短暂阶段显示 Not observed，不补造时间或成功状态。

## 8. 服务端主页：展示 Runtime 服务与实际设备执行

`start-vm-demo.sh server` 默认改为真正的 Server/Observer 角色（只读、直接观测）。复用现有 `observe` 实现，不再启动客户端任务提交工作台，不默认建立 VM 结果同步线程。平台来源查看可以保留为显式可选诊断方式，不作为 Server 首页依赖。

```text
 远端计算服务 / SERVER                         Host: <actual-host> | Direct
 本机硬件检测: CoreX MR-V100 · MLU370-S4 (仅展示实际存在设备)
 ─────────────────────────────────────────────────────────────────────────
 [COREX] MLU       设备健康: Healthy    Native Driver: Ready
 Compute TCP: <listen / reachable address>     Observation HTTP: <address>
 ┌────────────────── 服务状态 / Service ──────────────────────────────────┐
 │ 当前活动会话: 1       原生 Launch: +248       Sync Events: +36          │
 │ 最近 HTTP 观察: <time>          最近连接: <time>                       │
 │ 资源清理异常: 0       计数范围: 本次观察窗口 / Runtime instance         │
 └────────────────────────────────────────────────────────────────────────┘
 ┌────────────────── 原生执行过程 / Activity ─────────────────────────────┐
 │ HTTP       接收观察请求 / Observation received                         │
 │ TCP        客户端计算连接 / Client connected                           │
 │ SESSION    会话初始化 / Session initialized                             │
 │ MODULE     设备代码加载 / Native module loaded                          │
 │ KERNEL     原生 Launch 已接受 / Native launch accepted                   │
 │ SYNC       原生同步完成 / Native sync completed                          │
 │ CLEANUP    等待会话回收 / Cleanup pending                                 │
 └────────────────────────────────────────────────────────────────────────┘
 1 Home    2 Logs    3 Environment    ←→ 切换本机服务    Q Quit
```

- 同机两种卡同时运行时，两种服务概览均可见，各自日志和计数独立。若物理服务器只安装 MLU，界面只有实际检测/配置的 MLU 服务；另一台机器运行自己的 Server Console 即可。
- 不显示 VM 编译记录、Lease 详情、应用结果或任务提交选项。若需查平台分配状态，回 Client 端或显式开启平台诊断视图。
- 优先直接读取本地 Runtime Observation、容器/原生日志和厂商设备工具。实际 HTTP 请求若尚未记录，增加小范围结构化 Observation 事件（请求到达、响应状态、时间、来源在可获取时记录）；保持已有 observation schema 兼容，不改计算协议。
- Observer 自己轮询也会产生 HTTP 请求，必须通过可识别的来源/标识或实际证据区分 Controller probe 与本机 Observer probe；不能识别时标为 `Source unknown`，不把所有请求归因于调度器。统计限于服务实例/观察窗口，避免历史重读重复计数。
- Launch accepted 与 sync completed 分开显示；同步事件不等于精确完成 Kernel 数。结果返回、资源释放仅在有对应真实证据时显示。无原生数据时显示 Unknown/N/A。

## 9. 关键日志：分类、双语和原始证据

### 9.1 Client 日志分类

默认 `Key / 关键日志` 展示当前任务的关键事件，主要为 Platform 和 Application，同时包括本次 Build 的少量结果。允许直接切换分类，不默认打印几千条 memcpy/pointer 日志。

| 来源 | 默认关键输出 | 原始来源 |
|---|---|---|
| Build | 选卡、SDK、编译命令/成功、产物摘要、镜像构建或复用/导入 | 编译器 stdout/stderr、Docker、containerd |
| Platform | 本地/远端检测、健康/会话、候选决策、等待原因、Lease/Claim、注入、Pod、回收 | Controller logs、K8s Events、Workload Conditions、Lease、Observation |
| Application | 参数、阶段、批次/迭代、有效结果、数值验证及文件地址 | worker 应用 stdout/stderr、`DEMO_EVENT`、验证器、summary |
| Runtime | TCP 连接、Module、Launch、Sync、释放的关键摘要 | Remote Client trace 或可获得的服务端日志（分别标注） |

Server 日志分类：Observation / Session / Execution / Cleanup，默认关键事件；Raw 显示原生服务端日志。没有远端原生日志访问时，Client 的 Runtime 视图显示未配置/不可用，不影响应用和 Controller 日志。

### 9.2 语言和原始日志是两个独立选择

- `Key`：真实事件翻译为简明中文或双语，保留事件名称和关键值。
- `Raw`：按当前日志来源查看未经改写的真实采集输出（原英文、厂商术语或程序原文）。如果某个关键事件是从 CRD 状态提取的，则详情提供对应原始 JSON / Condition / Event，而非编造一条原始日志。
- `ZH / EN / BI`：切换 UI 及关键日志说明语言；默认 BI 或中文+关键术语，Raw 不翻译。
- 建议快捷键：`S` 来源、`R` Key/Raw、`L` 语言、`F` 跟随/暂停、`↑↓` 滚动、`/` 过滤、`E` 导出。统一帮助栏；避免同一页面按键冲突。

示例（格式说明，真实运行时填实际值）：

```text
[PRECHECK]  本地无匹配资源 / No matching local resource
[SELECT]    预选 CoreX 兼容池 / Target build profile: <actual>
[COMPILE]   <actual compiler command or log reference>
[IMAGE]     运行镜像已复用 / Image reused: <actual identity>
[SUBMIT]    AcceleratorWorkload accepted: <actual name>
[OBSERVE]   CoreX Healthy, Sessions=<actual>, age=<actual>
[POLICY]    Remote selected / <actual decision reason>
[LEASE]     Bound / <actual endpoint>
[EXEC]      Batch <completed>/<total>, native sync observed
[RELEASE]   Own Lease released
[VERIFY]    <actual numerical outcome>
[OUTPUT]    <actual client path>
```

### 9.3 数据组织和关联

优先复用 `DEMO_EVENT`、`DEMO_PLATFORM`、`DEMO_SERVER_EVENT` 和已有 `event_log.py`，补齐构建及控制器关键事件即可。建议统一一个轻量事件模型，字段包括时间、source、backend、endpoint、runId、workloadUID（可用时）、类型、状态、真实字段及证据位置。不要另写一个数据库/日志服务或一套平行状态机。

- 首页和 Key Logs 消费同一事实来源；关键日志可以合并连续重复事件（例如多次同步计数变化），不丢失失败、等待、资源释放等重要状态。Raw 日志按本次演示保留。
- 客户端应用日志按 Workload/Pod UID 关联；编译前按 Run ID；待分配阶段按请求的兼容组；分配后按实际 Endpoint/Lease。异步采集结果须绑定当前选择上下文，切换后旧响应不得覆盖新视图。
- 服务端目前没有严格的 Workload/Session 身份握手，日志只能按实例、连接、会话及时间窗口关联；没有充分证据时明确 `aggregate / unattributed`。不为演示伪造每任务 Kernel 归属，也不要求本轮扩展计算协议。
- Controller 周期性观察不等于每次提交都会发起一个独立 HTTP 请求；使用真实观察时间、控制器选卡和预留时状态检查证据，不能按固定流程播放假日志。

## 10. 双后端并行与调度演示

### 10.1 任务选择与并发模型

CoreX / MLU 不是全局运行模式。用户切换设备只改变观察/下一次提交对象，不会影响已在执行的其他任务。Client 顶部持续显示各目标的 Active/Pending/Available 摘要。

两级选择：设备/Endpoint → 本轮任务。未分配的任务按请求兼容池展示；已分配任务以实际 Endpoint + Workload UID 定位。Run ID 在编译前生成，后续绑定 UID。每个后端独立保存当前选择任务、日志来源、滚动位置、构建配置和结果。Jobs 页面允许多任务提交、查看、取消；保留通用 YAML/镜像任务 CLI，不需要扩展复杂编辑器。

### 10.2 正式调度演示：真实计算 A/B/C

将 `scheduling-demo` 作为最重要的平台演示，而非一个小加法 Kernel 或固定 sleep。复用 `demo/scheduling_demo.py`、已有验证与 Controller，不写新的调度器。

```text
检测两个后端及目标池
   ↓
A: 选择 CoreX → 真实编译 K-Means → 镜像准备 → 提交
   ↓ 等待 A 的 Lease Bound 且观察到真实计算事件
B: 同一 CoreX 独占池 → 真实编译 Transformer → 镜像准备 → 提交
   ↓ B Pending（资源占用；尚无业务 Pod、未获得冲突 Lease/Claim）
C: 选择 MLU → 真实编译 Image → 镜像准备 → 提交
   ↓ C 与 A 或 B 的实际计算窗口重叠，证明双后端独立并发
A: 计算结束，释放自己的 Lease/Claim
   ↓ 控制器实际选择 B，B 建立连接并计算（不是终端手工重提）
B/C: 完成独立验证和资源回收；保存本轮三项结果
```

A/B 应限定到同一个独占 Endpoint 的兼容池，避免 B 被自动分配到另一张空闲卡而无法展示等待。单一兼容 Endpoint 的情况下可以直接使用既有配置；多个目标时通过已存在的独立池选择能力实现。若目标不可精确约束，明确报告场景前提不足，不作假。

- 为避免 A 在 B 编译期间结束，A 使用经过校准的更长实际计算配置；也允许在同一演示中先完成 A/B/C 的真实编译，再按上述顺序提交（主页明确显示 B/C 镜像已准备）。用户选定目标必须在各自编译之前。不要让 B 预占 A 的卡，也不要在 B 排队时持续重新编译。
- 验收必须捕获 B 真实 Pending/Unschedulable、等待期间无冲突资源分配、A 自身资源释放、B 自动获得资源，及 C 真实计算重叠证据。未观察到竞争或并行则调大真实任务并重跑，不能仅凭两个 Pod 同时 Running 判定成功。
- 单后端环境：运行 A/B 竞争，C 明确 SKIP（无第二后端）。另一后端离线不导致全部实验失败。
- B 开始运行时，A 的独立 CPU 校验可能仍在进行；这正好展示计算与校验生命周期分离。不要求整个 Endpoint 在每个任务结束后都出现全局空闲；普通并发任务只检查自己的 Lease/Claim 释放，最后所有任务结束才验证全局清理。

### 10.3 外部占用与 Standalone 验证

保留原小 Kernel + Hold 用于专门的外部会话验收，且明确显示 `SESSION HOLD / 会话保持`，不作为设备持续计算。独立客户端在目标空闲时建立真实 Session → 等待 Controller 观察到 UntrackedSessions → 提交 Managed 任务并观察禁止分配 → 外部会话结束 → Managed 自动接续。现有协议没有全局第三方互斥保证，不扩大结论。

## 11. 计算任务：规模适当、持续时间真实

保留现有实现，不增加算法。当前 CoreX K-Means Demo 已存在 500 万样本、32 维、256 中心、48 批等配置，不能盲目继续扩大。以设备实际计算阶段为观察目标，CoreX/MLU 各自校准。

| 负载 | 建议 | 主要显示 |
|---|---|---|
| API | 保持正常速度，不人为拖长 | 实际用例数、通过/失败/跳过、结果 |
| Transformer | 既有完整 Block、多层、KV Cache；多轮真实计算 | Prefill 层、Decode step、KV 长度、误差 |
| K-Means | 既有百万级/更大数据、多组真实输入；保留正常收敛 | 样本数、批次、迭代、停止原因、损失 |
| Image | 不同输入的批量缺陷检测 | 已处理张数、检测区域数、校验、产物路径 |
| Scheduling A | 更长真实计算用于 B 编译和排队观察 | 真实 batch/同步事件及等待状态 |

建议常规 Demo 设备计算窗口约 45–90 秒；调度场景 A 可根据实际编译耗时延长到约 1–3 分钟，或提前准备 B 镜像。只是校准目标，不是性能承诺。保留现有 Smoke/Medium/Large 等 CLI 参数的兼容性，TUI 默认 Demo，快速检查选 Smoke。不得用 sleep、假进度、重复播放日志、故意低效 Kernel 延长任务。编译、排队、设备计算、导出和 CPU 校验分别显示，不能将校验时间当成远端仍在计算。

若真实运行窗口受硬件、VM 内存、磁盘、协议或 SDK 限制，选用合理的较小单批、更多不同批次，保留实际测量及限制；不要突破资源预算或降低正确性要求。完整输出保留文件，首页只显示少量数值和地址。

## 12. 任务、日志、镜像和临时目录清理

目标：演示模式只保留活动任务和每个兼容目标的最近完成演示；正式验收资产与用户通用业务任务不在默认清理范围。不要为了省空间删除仍被引用的内容。

### 12.1 单一结果归属

保留现有 `results/<run-id>/` 作为真实产物路径，避免再复制一套完整目录。用轻量索引/原子更新指针展示 active/latest（不要求物理移动目录）。例如：

```text
results/
  <active-run-id>/       # 本次任务日志、真实输出
  <latest-run-id>/       # 最近完成的任务
  <scenario-run-id>/     # 调度 A/B/C 成组引用其真实目录
  latest-index.json      # 目标/后端 → 最新结果路径，原子更新
```

- 按 Endpoint 或未绑定时兼容组组织活动任务与最近结果。双后端并行互不覆盖；同一调度场景 A/B/C 成组保留，不能删掉组内先完成任务。
- 最近一次失败也保留其诊断信息；可将 `latestAttempt` 与 `latestVerified` 区分，避免失败覆盖唯一可用成功结果。最多保留必要的这两类，下一次替换后及时回收旧目录。
- VM 为应用结果唯一权威来源。宿主机不再每 3 秒 rsync 全部历史；按需 `export-latest` 或显式导出指定演示组，路径标明宿主机/VM。远端自身只保留本机观察窗口和轮转日志。
- 正式验收证据放到独立归档，显式 archive 后不纳入演示清理。默认不保留无限量的 snapshot、环境记录、重复 build evidence、日志副本。

### 12.2 清理时机与边界

| 时机 | 行为 |
|---|---|
| 启动工作台 | 读取实际活动任务，检查并清理上轮已完成且不再保留的 Demo 产物 |
| 提交新任务 | 清理遗留的、已确认终态且未引用的临时资源；不删除上一轮可用结果，直到新结果完成 |
| 镜像准备完成 | 删除本次临时构建 context、容器、中间文件；保留必要编译证据与镜像引用 |
| 任务完成/取消 | 等实际 Controller 自己的 Lease/Claim 回收，导出与校验结束后更新 latest，再清理旧 Demo |
| 手动 reset/clean | 先列出将删除的 Demo 所有对象；有活动任务时保留或由用户明确取消后等待回收 |

清理对象包括旧 Demo Workload、Pod、Collector、已释放 Lease、PVC、临时构建目录、过期配置快照、无引用任务镜像，以及已经确认可删除的旧宿主机结果副本/同步目录（如历史 `results-host`）。使用现有 Demo 标签、UID、命名空间和运行所有权确认范围。删除 Workload 走正常 finalizer；等待导出完成后才删 PVC；不要手工移除活跃 Claim 或绕过 finalizer。

镜像删除必须同时考虑 Docker 和 containerd 的活动/排队 Pod、编译任务与基础镜像引用。只删除明确属于本系统且不再引用的临时内容标签；基础 SDK、Runtime、Controller、CLI 和离线交付包继续保留。不能用 `docker system prune -a`、全局 containerd prune、删除所有 Kubernetes 资源、删除 VM 磁盘或删除整个宿主机日志目录。对历史遗留文件先生成迁移/清理清单，无法确认归属的内容不自动删除。

不要额外开发复杂 GC 服务。利用现有任务结束、启动及手动清理入口执行小范围、幂等的清理即可。多任务并发时清理不得影响其他目标。清理结果提供简短真实摘要，详细路径放日志。

## 13. 页面与命令收敛

| 页面 | Client | Server |
|---|---|---|
| Home | 预选 → 编译 → 镜像 → 调度/Lease → 执行 → 结果 | 本机设备、服务端口、HTTP/TCP、Session、Kernel、Sync、Cleanup |
| Logs | Build/Platform/Application/Runtime，Key/Raw，语言切换 | Observation/Session/Execution/Cleanup，Key/Raw，语言切换 |
| Jobs | 活动、等待、最近任务、取消 | 无 |
| Environment | VM/本地资源、Docker/SDK、镜像、K3s、远端目标 | 本机 OS/硬件、原生驱动、Runtime、监听端口与数据来源 |

保留当前实际入口，避免多层脚本分支。以下为建议最终兼容入口，具体参数与现有 CLI 协调，不要求新增同义命令：

```bash
# 在物理宿主机打开 VM 客户端终端（现有入口）
./start-vm-demo.sh client

# 在持卡宿主机打开直接只读观察端（修正当前默认行为）
./start-vm-demo.sh server

# 在 VM 内直接打开本地工作台（现有入口）
bash deploy/vm-local/platform.sh

# 在 VM 内源码任务（现有入口，重构后增加前置目标确定与镜像复用）
bash deploy/vm-local/platform.sh run-source transformer --backend corex --size demo
bash deploy/vm-local/platform.sh run-source image --backend mlu --size demo

# 统一入口下保留 Standalone、Managed 和通用 Workload 提交
# 以下为待集成/核对的接口示例
bash deploy/vm-local/platform.sh run-source kmeans --backend corex --mode standalone --size demo
bash deploy/vm-local/platform.sh test scheduling-demo --backend both
bash deploy/vm-local/platform.sh inspect local
bash deploy/vm-local/platform.sh inspect remote
bash deploy/vm-local/platform.sh export-latest
bash deploy/vm-local/platform.sh clean --dry-run
```

实际 TUI 中选择应用、目标和规模后一次确认即可启动，无需退出 TUI 执行另一条命令。主机迁移时使用部署配置，不依赖上述当前目录和 VM 命名。Server 启动输出本机真实设备、服务地址、TCP/HTTP 用途；Client 启动输出本地资源、已注册远端目标及控制面健康。日志应支持非 TTY 文本输出，便于验收与自动化。

## 14. 实施顺序与精简原则

| 批次 | 主要工作 | 交付 |
|---|---|---|
| P0-A | 审查并收敛入口、角色、目标配置 | 一个源码任务编排入口，Client/Server 真实角色，动态目标 |
| P0-B | 预选、编译、镜像复用 | 编译前确定 ABI，固定 Base，任务引用隔离，按需导入 |
| P0-C | 统一状态/日志 | 真实关键事件、原始来源、双语、按后端与任务切换 |
| P0-D | 双端主页与环境 | 清晰布局、双端职责、真实服务探测与执行 |
| P0-E | 调度与并行 | A/B/C 真实竞争与并发，Standalone 外部占用验收 |
| P0-F | 清理与迁移 | active/latest、临时镜像/资源回收、单后端及可配置拓扑 |
| P0-G | 真机回归 | 两后端完整链路、时长校准、演示手册、验收证据 |

不需要每完成一批就停下来请求确认。开发时先验证现有入口及测试，能复用的直接复用；只有发现现有实现确实缺少必要语义时才做小范围修改。删除已被新路径替代的重复脚本、无引用配置、旧页面和全量镜像同步逻辑（保留必要兼容入口或明确迁移说明）。不要为同一事实保存多份持久状态，不新增无关抽象和防御性框架。底层两个 Remote Runtime 仅在真实观察日志缺口需要时做兼容增强。

## 15. 验收矩阵（必须以真实证据为准）

| ID | 验收场景 | 通过标准 |
|---|---|---|
| V01 | 无卡 VM / 本地与远端检测 | VM 无直接设备访问；实际持卡端设备、驱动、服务状态可见；区分物理/Runtime/K8s |
| V02 | 目标先于编译 | 两后端分别记录预检/兼容计划时间早于实际编译；编译命令和 SDK 匹配 |
| V03 | 现场编译与运行一致 | 应用实际 SHA256 与本次产物一致，真实计算与独立验证通过 |
| V04 | 编译失败 | 无本次 Workload/Lease，未回退到旧镜像；错误真实可查 |
| V05 | 重复执行与镜像复用 | 内容相同则复用；变更产物才创建新应用镜像；无链式继承、无重复导入，仍重新计算 |
| V06 | 预选后资源变化 | 控制器重新评估，目标忙时 Pending，不沿用旧可用状态；无需重编 |
| V07 | Managed / Standalone | 两种真实执行，Standalone 无伪造 Lease；正确性与清理通过 |
| V08 | 同目标竞争 | A 真计算时 B Pending 无冲突分配；A 释放后 B 自动执行 |
| V09 | CoreX/MLU 并行 | 两后端真实计算活动窗口重叠，各自 Lease/结果；切换不影响运行 |
| V10 | 外部占用 | 真实外部 Session，观察到未登记占用，平台禁止新分配，释放后恢复 |
| V11 | 客户端主页 | 实际阶段、等待原因、结果地址，编译/镜像复用/Lease/校验区分正确 |
| V12 | 服务端主页 | Server 只读，真实本机硬件、端口、HTTP 与 TCP/Kernel/Sync 事件；不依赖 VM 结果同步 |
| V13 | 日志与切换 | Build/Platform/Application/Runtime 与服务端分类；Key/Raw、ZH/EN/BI；真实原始证据可追溯，无跨任务串日志 |
| V14 | 结果与保留 | 双后端各自最近结果，场景组完整，输出地址真实；导出/验证未结束不删 PVC |
| V15 | 清理回归 | 连续多轮后旧 Demo 资源、临时目录、无引用镜像及时清理；活动任务与基础镜像不受影响 |
| V16 | 单后端与目标配置 | 仅 CoreX、仅 MLU 的配置均可独立启动；离线目标不会阻断健康目标 |
| V17 | 多服务器配置 | 不写死主机/IP/端口/后端数；可验证不同地址/同后端多个 Endpoint 配置；物理跨机需真实环境，否则标记未验收 |
| V18 | 计算实验 | API、Transformer、Image、K-Means 保持原有 CPU/Native/Remote 验证，Demo 窗口校准实际完成 |
| V19 | 退出与重开 | TUI 退出不取消受管任务；重新打开可找回活动任务和最新结果，不重复提交或堆积历史 |

至少保留真实编译日志、选卡计划、镜像身份、Workload/Pod/Lease 证据、应用和服务端关键日志、数值校验摘要、最终清理状态。环境或硬件不满足的测试标为 BLOCKED/SKIP，注明原因。不得将模拟 UI 截图、单元测试、Pod Succeeded 或活动会话单独当成真机计算通过。不要在正式验收前删除唯一证据；正式证据独立归档。

## 16. 最终交付与现场演示顺序

交付：三个仓库必要的增量代码和测试、统一启动方式、配置与镜像清单、简化后的工作台、双端日志与结果、清理说明、实际验收报告、简短现场手册。报告说明哪些能力已验证、哪些仍受实际环境限制，注明实际运行规模及观察窗口，不进行性能对比。

现场顺序建议：

1. Client / Server 分别打开 Environment，展示无卡 VM、独立 Docker SDK、持卡端真实设备和 Runtime 地址。
2. Client 选择 CoreX Transformer，展示先选目标、现场编译、镜像复用或准备、平台调度与 Lease；Server 同时显示 HTTP/TCP/原生执行。
3. 切换到 MLU 提交图像或 K-Means，展示两个后端实际并行，切换日志而不影响任务。
4. 执行调度演示 A/B/C，展示同一目标竞争、B 等待、另一目标并行以及释放后自动接续。
5. 切换 Client Platform/Application Key Logs，再切 Raw；在 Server 切换 Observation/Execution 日志，说明服务协议与真实执行证据。
6. 查看结果摘要、独立验证和实际输出路径；显示任务自身资源回收及最终空闲状态。下一次演示启动时只保留必要的最近结果。

---

## 附录：本轮开发 Goal Prompt

以 `Accelerator_Platform_Refactor_V4.md` 为完整 Goal，审查三个仓库最新实现及当前 KVM VM 部署，进行增量重构。重点实现先检测并确定目标后端/兼容池再真实编译、固定基础镜像及内容匹配复用、正式 Workload 调度与 Lease、Client/Server 不同角色主页、按后端和任务切换的真实关键/原始日志、CoreX/MLU 并行及 A/B/C 真实调度演示、动态目标与按需镜像导入、活动与最近任务保留及及时清理。保留已有正确性验证、Standalone/Managed 和 Docker/K3s；不要增加新调度器、Web、数据库、Agent 或无关功能。尽量复用现有代码并删除已替代的重复路径。持续推进全部 P0 及真机验收，遇环境阻塞保留证据并继续其他任务。最终交付代码、镜像/配置、双端演示手册及真实验收报告。
