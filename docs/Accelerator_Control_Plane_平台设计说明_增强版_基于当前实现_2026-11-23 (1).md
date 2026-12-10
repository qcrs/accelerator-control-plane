# Accelerator Control Plane 平台设计说明

> 项目：`qcrs/accelerator-control-plane`
> 内容以当前代码、镜像、部署样例和 K3s 验收结果为准。

## 1. 平台要解决的问题

用户提交一个 `AcceleratorWorkload`，只描述需要 GPU/NPU、资源数量、运行镜像和放置模式。平台负责完成资源选择、占用、Pod 创建、远程运行时连接和资源回收。

当前支持三种放置模式：

- `LocalOnly`：只使用 Kubernetes 节点上的本地设备。
- `RemoteOnly`：只使用远端 Runtime Endpoint。
- `Auto`：优先选择 Local，Local 无可用容量或约束不满足时选择 Remote。

当前 CoreX 和 MLU 的 Remote 模式均采用 `ExclusiveEndpoint`。一次 Remote Workload 独占一个 Endpoint 及其对外公布的设备集合。控制面负责生命周期，CoreX RPC、MLU CNRT/CNDrv RPC 和 Kernel 执行属于运行时数据面。

## 2. 总体架构

```mermaid
flowchart LR
    U[用户提交 Workload] --> C[Workload Controller]
    C --> D[Inventory + Policy<br/>盘点与选择]
    D --> L[AcceleratorLease<br/>保存本次分配]
    L --> A[Allocator<br/>Local 预留 / Remote Claim]
    A --> P[Provider<br/>生成 RuntimePlan]
    P --> Q[Pod Injector]
    Q --> W[Workload Pod]

    W --> K[Kubernetes Scheduler / Kubelet / Device Plugin]
    W --> X[CoreX Server Endpoint]
    W --> M[MLU Server Endpoint]

    O[Endpoint Observation<br/>Health / Sessions / Capacity] --> D
    W --> R[Release + Finalizer]
    L --> R
```

组件职责集中在以下链路：

| 组件 | 作用 |
| --- | --- |
| `AcceleratorProvider` | 声明 Driver、设备类型、运行库和支持的分配模式 |
| `AcceleratorPool` | 组织 Local 或 Remote 资源，并定义选择范围 |
| `AcceleratorEndpoint` | 保存远端地址、设备列表和 Runtime 观察状态 |
| Inventory | 汇总 Node、Pod、Endpoint、Pool、Provider 和 Lease，生成候选资源 |
| Policy | 按 `local-first-fit/v1` 和 Workload 模式选出一个候选 |
| `AcceleratorLease` | 保存 Provider、Pool、目标、Binding、阶段和回收状态 |
| Allocator | 预留、绑定、释放本地资源或 Remote Endpoint Claim |
| Provider | 把 Binding 转成环境变量、运行库、Volume 和 Init Container |
| Controller | 驱动整个生命周期，处理 Ready、终态、Fallback 和清理 |

### 远程资源可用性的统一判断

新 Remote Workload 只有在以下信息同时满足时才能绑定：

```text
Endpoint 配置有效
  -> Runtime 可达且 Health=Healthy
  -> Confidence=Observed 且 ObservedAt 新鲜
  -> ActiveSessions=0
  -> Lease Reserved=0
  -> Endpoint Claim 创建成功
  -> Claim 后再次观察通过
```

各字段来自不同事实源：

- `ActiveSessions` 来自 CoreX/MLU Runtime observation，反映远端服务报告的活动会话。
- `Reserved` 来自平台 `AcceleratorLease`，反映控制面已有预留。
- Claim 是 Kubernetes API Server 中的原子 Endpoint 所有权。
- `Available` 是 Endpoint Controller 根据配置、观察和 Lease 汇总出的候选状态。

观察失败或信息过期时，Endpoint 显示 Unknown/NotReady，`Available` 保持为 0，新的 Remote Workload 进入等待或不可调度路径。

## 3. 一个具体的完整流程

下面以“本地没有可用 GPU，Auto 任务切换到 CoreX 远端 GPU”为例。MLU 流程使用同一条控制链，只替换 Provider、镜像、环境变量和 Runtime Endpoint。

### 输入

Workload 使用：

```yaml
spec:
  request:
    deviceType: GPU
    count: 1
  placement:
    mode: Auto
  podTemplate:
    image: corex-workload:arm64-observed-v1
```

集群中存在：

- Local Pool，但节点没有满足请求的可用 GPU。
- Remote Pool，匹配 `corex-remote`。
- CoreX Endpoint，地址为稳定 StatefulSet DNS：

```text
corex-remote-server-0.corex-remote-server.accelerator-system.svc.cluster.local:50051
```

### 执行顺序

1. **Controller 校验 Workload**
   检查设备类型、数量、Provider、Pool、Pod 模板和放置模式。

2. **Inventory 生成候选**
   读取 Node、Pod、Endpoint、Pool、Provider 和 Lease。Local 候选因容量或节点约束被排除，CoreX Endpoint 进入候选集合。

3. **Policy 选择 Remote**
   `local-first-fit/v1` 按 `Auto` 顺序先看 Local，再选择满足健康、Session、容量和 Claim 条件的 CoreX Endpoint。选择结果写入 Workload Status 的 Decision。

4. **创建 Pending Lease**
   Lease 保存 Workload generation、Driver、Provider、Pool、目标 Endpoint 和分配尝试编号，随后进入 `Reserving` 流程。

5. **RemoteAllocator 竞争 Claim**
   通过 Kubernetes `coordination.k8s.io/v1 Lease` 创建 Endpoint Claim。多个 Workload 同时竞争时，API Server 只允许一个创建成功。

6. **Claim 后再次观察**
   Allocator 从 API Server 重新读取 Endpoint，执行 CoreX Runtime probe，确认 `Health=Healthy`、`Confidence=Observed`、`ActiveSessions=0`、容量匹配且观察时间新鲜。检查通过后生成不可变的 BoundEndpoint 快照。

7. **绑定平台 Lease**
   Controller 将 Endpoint 地址、设备集合和 Runtime 快照写入 `AcceleratorLease`，Lease 进入 `Bound`，Workload 进入 `Starting`。

8. **生成 RuntimePlan 并创建 Pod**
   CoreX Provider 注入：

   ```text
   COREX_REMOTE_HOST
   COREX_REMOTE_PORT
   LD_LIBRARY_PATH
   ```

   Runtime Init Container 将 CoreX 客户端运行库复制到 EmptyDir，应用容器以只读 VolumeMount 使用。Pod 目标仍是远端 Endpoint，应用容器不需要本地 GPU 设备。

9. **观察 Pod 启动和执行**
   Pod 首次 Ready 后，Workload 记录 `ReadyObserved=true` 并进入 Running。短任务可能在 Controller 观察到 Ready 前完成，Controller 先处理 Pod 终态，再判断是否属于启动失败。应用数值日志和退出码共同决定测试结果。

10. **任务结束并释放**
    Workload 进入 `Succeeded` 或 `Failed` 后，Lease 进入 `Releasing`。Controller 校验 Claim 的 HolderIdentity、UID 和 ResourceVersion，确认持有者后删除 Claim，Lease 进入 `Released` 并移除 finalizer。Endpoint 重新观察后，`Reserved` 回到 0，Session 和 Available 状态同步更新。

### 流程中的切换点

| 时点 | 条件 | 结果 |
| --- | --- | --- |
| 选择阶段 | Local 满足请求 | 使用 Local，Remote 不参与本次分配 |
| 选择阶段 | Local 无容量或约束不满足，Remote 可用 | 选择 Remote |
| 选择阶段 | Remote Unknown、Session 大于 0 或 Claim 被占用 | Workload 等待，不创建远程 Pod |
| 首次 Ready 前 | 远程启动、镜像、Init Container 或调度失败 | 可按启动错误触发有限 Fallback，释放当前预留后重新选择 |
| 首次 Ready 后 | 服务中断或 Pod 运行失败 | 保留已观察到的运行结果，执行释放，不重放同一 Workload |

## 4. 镜像和运行库交付

当前 ARM64 K3s 验证包包含七个镜像，分别承担控制面、远端服务、客户端运行库和数值 Workload：

| 镜像 | 用途 |
| --- | --- |
| `accelerator-control-plane:arm64-correctness-20261119-v2` | Controller、Inventory、Policy、Allocator、Provider |
| `corex-remote-server:arm64-observed-v4` | 有 GPU 节点上的 CoreX 服务端 |
| `mlu-remote-server:arm64-observed-v4` | 有 NPU 节点上的 MLU 服务端 |
| `corex-remote-client:arm64-observed-v1` | CoreX 客户端运行库来源 |
| `corex-workload:arm64-observed-v1` | CoreX 数值任务 |
| `mlu-remote-client:arm64-observed-v1` | MLU 客户端运行库来源 |
| `mlu-workload:arm64-observed-v1` | MLU 数值任务 |

交付入口：

```text
scripts/build-remote-images.py
scripts/build-remote-validation.sh
scripts/prepare-k3s-validation.py
dist/k3s-correctness-20261119-v2/images.tar
dist/k3s-correctness-20261119-v2/SHA256SUMS
```

镜像检查覆盖 ARM64/Linux 元数据、manifest/config digest、ELF 动态依赖和运行库文件。MLU 镜像额外检查 `vector_add.fatbin`、`vector_add.manifest` 和 `libcnbin.so`。

CoreX 与 MLU Provider 都使用“客户端镜像 + Runtime Init Container + 共享只读运行库目录”的交付方式。差异集中在运行时配置：

```text
CoreX: COREX_REMOTE_HOST / COREX_REMOTE_PORT / LD_LIBRARY_PATH
MLU:   MLU_REMOTE_HOST / MLU_REMOTE_PORT / LD_PRELOAD / LD_LIBRARY_PATH
```

CoreX 使用稳定 StatefulSet DNS，Provider 保留 DNS 名称，客户端通过 `getaddrinfo()` 解析。服务端 Pod IP 变化后，客户端继续连接当前 Pod。MLU 的 `LD_PRELOAD` 加载 `libcnrt.so` 和 `libcndrv.so` Shim，CNRT/CNDrv RPC 和 BANG Kernel 执行由 MLU Runtime 负责。

## 5. 状态、故障和当前验证

Workload 生命周期为：

```text
Pending -> Reserving -> Starting -> Running -> Succeeded
                                             \-> Failed
```

Lease 生命周期为：

```text
Pending -> Reserved -> Bound -> Releasing -> Released
                 \-> Failed / Expired
```

Controller 重启通过已有 Workload、Lease、Pod 和 Claim 恢复分配。Claim 竞争失败方不会删除胜者的 Claim。释放结果无法确认时保留 Lease finalizer，下一次 Reconcile 继续处理。Remote Endpoint 物理设备身份、Runtime Session 和配置容量由观察路径持续校验。

`ReadyObserved` 是启动 Fallback 的边界。首次 Ready 前的调度、镜像、Runtime Init Container 和远程连接失败可以触发有限回退。首次 Ready 后的故障进入运行中失败和释放流程，避免同一任务并行重放。

当前 K3s 正确性矩阵为 `13/13 PASS`，覆盖 CoreX/MLU Auto、Endpoint 独占竞争、服务中断恢复、Ready 后故障不重放、运行中删除、Controller 重启、CoreX 稳定 DNS 和 ClusterIP/Service NAT 数值链路。独立审计记录了 11 个数值成功 Workload、2 个 Ready 后预期失败场景、2 个运行中删除场景，Workload、Lease 和 Endpoint Claim 均完成终态清理。

验证入口：

- 控制器：`internal/controller/workload_controller.go` 及 `workload_selection.go`、`workload_reservation.go`、`workload_pod.go`、`workload_release.go`
- 策略：`internal/policy/local_first.go`
- Claim：`internal/allocation/kubernetes_claims.go`、`internal/allocation/remote.go`
- 观察：`internal/controller/endpoint_observation.go`、`internal/provider/observation/http.go`
- Provider：`internal/provider/corex/provider.go`、`internal/provider/mlu/provider.go`
- 验收证据：`docs/k3s-validation-report.zh-CN.md`、`docs/evidence/correctness-review-20261119/`
- CoreX 网络：`docs/corex-kubernetes-networking.md`

当前验证使用一台 ARM64 K3s 主机，Remote Server 需要真实 GPU/NPU。Client 和 Workload Pod 通过远程运行库执行，平台已经验证控制流、镜像交付、Runtime 连接、数值任务和回收行为。多节点并发和更大规模资源隔离需要在实际集群继续验证。
