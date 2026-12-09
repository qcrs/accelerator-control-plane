# V3 双端演示操作手册

本轮环境为 ARM64 主机 `server310p`，同一台机器上的独立无卡 Client Docker/Pod，通过 TCP 使用 CoreX MR-V100 与 MLU370-S4。多个终端模拟客户端和持卡端；拓扑明确为 **Same-host isolated TCP**。控制面沿用现有 K3s Controller，未部署第二套 Controller/Agent。真实跨物理主机与 Device Plugin LocalOnly 不在本轮已验证范围。

以下命令从仓库根目录执行，配置和数据使用相对目录。`bin/demo/config.v3.json` 是本轮配置；`bin/demo/config.local.json` 在交付时指向同一套配置。换机器时重新 `configure`，不要重放记录中的 PID、Node UID 或原主机路径。镜像版本与实际结果以 `DEMO_VALIDATION_SUMMARY.json` 和交付清单为准。

## 启动与三个窗口

直接使用普通终端：

```bash
./start-demo.sh             # 窗口 A：直接打开 Client，默认 Managed
./start-demo.sh observer    # 窗口 B：另开普通终端运行，观察持卡端
./start-demo.sh             # 窗口 C：需要第二个 Client 时再开普通终端运行
```

方向键选设备和任务，Enter 提交，Q 退出。Standalone 使用 `./start-demo.sh standalone`。脚本自动定位仓库、读取本机配置并为 Docker Client 选择受限凭据，不创建控制面或 Runtime Server。

以下命令用于查看现有部署和详细入口：

```bash
./demo.sh --config bin/demo/config.v3.json start --mode managed
./demo.sh --config bin/demo/config.v3.json servers
./demo.sh --config bin/demo/config.v3.json windows
```

`start` 连接已有服务，打印实际主机、模式、Controller 状态、计算和观察入口。`configure` 会复用已连通的配置入口，显式配置新端口时才创建 loopback 转发。独立 Docker Server 的启动仍要求设备空闲和明确的端口，不应在同一物理卡上叠加独占 Server。

| 窗口 | 本轮实际命令 | 用途 |
|---|---|---|
| A：Client | `KUBECONFIG=bin/demo/credentials-v3/demo-operator.json DEMO_CONFIG=bin/demo/config.v3.json ./demo-docker.sh interactive --mode managed` | 无卡、无 SDK、无 Docker Socket 的普通 CLI 容器；提交和查看任务 |
| B：Observer | `./demo.sh --config bin/demo/config.v3.json observe all --source direct` | 持卡宿主机真实 HTTP、ixsmi/cnmon、只读 Runtime 日志 |
| C：第二 Client | `KUBECONFIG=bin/demo/credentials-v3/demo-operator.json DEMO_CONFIG=bin/demo/config.v3.json ./demo-docker.sh interactive --mode managed` | 同一 CLI 的另一个独立窗口，查看已有任务、提交竞争任务 |

Host Client 可使用 `./demo.sh --config bin/demo/config.v3.json interactive`。Standalone 从 Host Client 启动；CLI 容器没有 Docker Socket，其提示会引导使用宿主机入口。Platform Observer 使用 `demo-monitor.json` 只读凭据：

```bash
KUBECONFIG=bin/demo/credentials-v3/demo-monitor.json DEMO_CONFIG=bin/demo/config.v3.json ./demo-docker.sh observe all --source platform
```

Direct 不需要 kubeconfig，也不调用 Kubernetes CLI。Runtime 日志文件由已授权的宿主机 `kubectl logs --follow` 导出，Observer 只读取该文件；它不在后台回退为 Platform。CLI 容器看不到厂商工具时显示 Unknown，持卡宿主机 Observer 提供实际物理设备活动。

## 地址、来源与容器隔离

| 后端 | Client Standalone TCP | Direct HTTP | K3s 中的计算服务 |
|---|---|---|---|
| CoreX | `127.0.0.1:61051` | `http://127.0.0.1:61052/v1/observation` | `corex-remote-server.accelerator-system.svc:50051`；Endpoint 的实际地址为准 |
| MLU | `127.0.0.1:62051` | `http://127.0.0.1:62052/v1/observation` | `mlu-remote-server.accelerator-system.svc:50051` |

计算端口是 TCP，观察端口是 HTTP；Service 内部观察端口为 `50052`。这些 loopback 发布入口仅供本机，不能当作另一台主机可访问的地址。资源页同时列出注册 Service、实际 Client TCP 和 Observation URL。Pod IP、Service DNS、宿主机发布端口的作用域分开显示。

本轮 namespace 为 `accelerator-demo-v3`；共享 Runtime 位于 `accelerator-system`。MLU Demo 的已测设备分配约 1.3 GiB，使用已有 `MLU_REMOTE_SESSION_DEVICE_BYTES=2147483648`（2 GiB）会话限额，总设备限额仍为原 8 GiB。原 1 GiB 拒绝记录保留；部署只在空闲时以现有 Recreate 策略更新。补丁为 `demo/mlu-demo-budget.patch.json`；独立 Docker launcher 从配置 `serverEnv` 读取相同值。新任务使用自己的 PVC、Pod、Lease 和 run ID。Client 不挂载设备/SDK；Managed 由 Controller 注入实际目标，拒绝 `--endpoint` 覆盖。Standalone 显式读取配置地址，不创建平台 Workload/Lease/Claim，并在启动前检查 Runtime 空闲；此检查不是平台原子预留。

## 页面与任务

Client：`1 Home`、`2 Jobs`、`3 Logs`、`4 Resources`、`5 Results`；Observer：`1 Home`、`2 Logs`、`3 Resources`。`H` 帮助，`Q` 退出观察。上下选择任务，左右选择后端，`M` 切换执行模式，`P` 切换 Smoke/Medium/Large/Demo，Enter 提交。API 正常执行 Smoke，不人为延长。

首页流程来自 Workload UID、Conditions、Decision、Pod UID、Lease 和应用事件。未观测到的阶段显示 Not observed；Kernel submitted 与 Sync completed 分开。Session 活跃、Pod Running、执行成功、数值通过和资源释放是不同状态。当前结果保留到显式切换任务，改变待提交任务不会清空上一次结果。

Jobs 上下选择任何本 namespace 已有任务，Enter 回首页，`C` 只取消所选 UID，`R` 恢复采集已完成 Managed 任务的产物。退出 TUI 不删除 Workload；宿主机后台收集继续。Docker 内后台收集尚未完成时 wrapper 会保留会话容器并打印真实 reopen/stop 命令。

Logs：`S` 切换 Application/Runtime/Controller/Scheduler Events/Launcher；上下滚动，`F` 暂停/恢复跟随，`/` 输入关键词，`+/-` 修改 tail，`E` 导出原始日志。应用日志按 Pod UID 读取；事件按 Workload/Pod UID 过滤；Runtime 没有 run-ID handshake，明确标为 aggregate source window，不归给某个任务。Pending 没有 Pod 时展示实际 Unschedulable 原因。

Observer 同时显示两后端，左右切换设备。历史日志尾部计数与本观察窗口增量分开；轮转重开窗口，launch accepted 与 sync completed 分列。Direct 的 Reserved/Available 始终 N/A。

## Demo 规模与两种执行方式

规模统一放在 `demo/profiles.json`，运行前打印完整 plan。参考文件预先生成，现场不编译、不下载。所有批次保存在独立子目录并逐批验证；默认无 observation hold。

| 任务 | CoreX Demo | MLU Demo |
|---|---|---|
| Transformer | 2 轮 Large：S=1024 H=1024 Heads=16 FFN=4096 L=4 Decode=128 | 8 轮 Medium：S=512 H=512 Heads=8 FFN=2048 L=2 Decode=32 |
| K-Means | 48 批，每批 5,000,000×32、K=256、最多 50 次；8 组确定性数据循环 6 轮 | 3 批，每批相同规模，3 个不同种子 |
| Image | 48 张不同的 2048² 合成缺陷图 | 24 张不同的 1024² 合成缺陷图 |

Transformer 每轮重建进程、状态和 Cache，明确重复相同固定输入。K-Means 正常提前收敛，不强制跑满；重复数据轮次依然完整计算、保存与校验，不把第一轮 PASS 套用到后续。图像变化位置、形状、尺寸和噪声；标签来自合成 fixture，只用于合成数据评估。图片数量不超过 48，不下载模型或宣称真实工业识别。

```bash
# 严格独占验收：现有默认语义保留，要求初始空闲、完整服务器证据和最终恢复。
./demo.sh --config bin/demo/config.v3.json run transformer --backend corex --mode managed --size demo
./demo.sh --config bin/demo/config.v3.json run kmeans --backend corex --mode standalone --size demo
./demo.sh --config bin/demo/config.v3.json run image --backend mlu --mode managed --size demo

# 普通任务：允许 Managed 在端点繁忙时提交，独立校验自己的数值与回收。
./demo.sh --config bin/demo/config.v3.json run kmeans --backend corex --size demo --verification job
./demo.sh --config bin/demo/config.v3.json run transformer --backend corex --size demo --verification job
```

普通任务不等待整个 Endpoint 归零；上一任务 Lease Released 后，下一任务可能已经占用。普通任务 PASS 的 scope 与 isolated acceptance 分开记录。Standalone 共用相同业务镜像、输入和 CPU reference；差别仅为显式 TCP 与受管注入。

计算可观察时间由应用 compute_started、真实同步点、服务端 launch/sync 和 Observation 共同记录，排除启动、排队、上传及事后 CPU 校验。区间仍包含 RPC 和必要读回，不是纯 Kernel 用时或性能基准。实际数值和范围见验收报告。

## 通用任务与真实竞争

```bash
./demo.sh --config bin/demo/config.v3.json template --backend corex --image corex-custom-compute:demo-v3-20261209 --name custom-compute --file demo/jobs/custom.json
./demo.sh --config bin/demo/config.v3.json submit demo/jobs/corex-vector.json
./demo.sh --config bin/demo/config.v3.json jobs
./demo.sh --config bin/demo/config.v3.json test scheduling-demo --backend both
```

模板是一个现有 AcceleratorWorkload，包含镜像、command/args、设备请求、placement、env/volumes；按实际应用修改 `/app/compute`。提交入口仅接受单个本 namespace Workload，不批量 apply 任意资源。示例自定义镜像直接执行兼容 Runtime 的向量数值程序，不使用 DEMO_EVENT，也不依赖 demo summary 约定；平台只根据 Pod/Lease/退出状态判断执行，Numerical Verification 为 N/A（未配置校验器）。输出文件只按用户声明的卷/annotation 契约获取，不自动抓取任意主机目录。

Docker Client 的 YAML 目录是 `/inputs`，只读映射自宿主机 `demo/jobs`（可用 `DEMO_INPUTS` 指定）。在 TUI 选 Custom Job 后输入 `/inputs/corex-vector.json`，或用 `./demo-docker.sh submit /inputs/corex-vector.json`。

`test scheduling-demo` 先确认只有一个同后端候选 Endpoint，A 真实计算活跃后提交 B，保存 B Selected=False/Unschedulable、无 Pod 的证据；A 正常退出后 B 自动接续。`--backend both` 还提交另一后端的独立图像任务并记录重叠。没有观察到真实竞争会失败，不补造 Pending。旧 `test platform` 的小 Kernel + Hold 机制验收保留，标注 Session alive / compute completed。

取消和恢复时使用 `jobs` 打印的真实名称/UID：

```bash
./demo.sh --config bin/demo/config.v3.json describe workload "$JOB"
./demo.sh --config bin/demo/config.v3.json logs workload "$JOB" --follow
./demo.sh --config bin/demo/config.v3.json cancel "$JOB" --uid "$UID"
./demo.sh --config bin/demo/config.v3.json resume "$RUN_ID"
```

取消使用 Kubernetes UID precondition，Controller finalizer 只回收该任务资源。不得直接改 Lease status。外部占用保留：`./demo.sh --config bin/demo/config.v3.json test occupation --backend both`，它验证实际 Standalone 会话、UntrackedSessions、Managed 等待及恢复。

## 输出、异常与清理

默认宿主机结果为仓库下 `results/`。每次输出都显示 `host:/实际路径/run-id`，在 SSH 服务器执行时就是该服务器的文件。Docker 内 `/results` 是映射路径，优先显示宿主机映射；K3s PVC 的 `/results` 在 collector 导出前显示 Pending export，失败保留实际错误和 `resume` 命令。

```bash
./demo.sh --config bin/demo/config.v3.json results "$RUN_ID"
./demo.sh --config bin/demo/config.v3.json results "$RUN_ID" --export exported-results
./demo.sh --config bin/demo/config.v3.json verify "$RUN_ID"
```

`summary.json/txt`、`manifest.json`、`artifacts/verification.json`、`execution/`、`platform/` 分别保存真实结果、输入/二进制/镜像哈希、独立数值校验、Runtime 记录和 CRD 状态。Demo 每批在 `artifacts/batches/001/` 等目录；全量 labels/distances/cache/PGM/CSV 留文件，终端只显示摘要。只为代表批次生成已有预览，不开发终端图片或复杂表格渲染。

无日志、EOF、Pod 替换、权限拒绝、观察过期、数值失败都不能变成 PASS。Direct URL 不通先检查当前配置的 loopback 转发与对应真实服务；日志缺失检查 `serverLogFile` 与宿主机只读采集进程。重新运行 `configure` 不会重启共享 Runtime。资源页区分物理设备、容器可见权限与 K8s allocatable；没有 Device Plugin 的 LocalOnly 仍不能调度。

`Q` 只退出终端。`./demo.sh stop` 保留共享服务。完成证据导出后，`./demo.sh stop --cleanup-run "$RUN_ID" --confirm` 仅清理已独立复核的指定运行。独立 Docker Server 的维护切换使用原 `test standalone --allow-disruption`，先核对整个验收环境空闲，再停止该卡 K3s Runtime、验证独立服务，最后恢复；不会叠加两个独占服务。

## 镜像与离线交付

交付目录为 `dist/demo-v3-20261209/`：镜像、完整三仓库源码、配置、原始证据、预生成参考、Native 工具、SHA256 清单及离线说明。凭据单独保存，不进入交付包。已有管理员 kubeconfig 下创建/确认 namespace 后应用 `demo/rbac-v3.yaml`，以 `kubectl -n accelerator-demo-v3 create token demo-operator --duration=24h` 或 `demo-monitor` 取得临时凭据，结合当前 cluster 的 CA/server 生成自包含 kubeconfig；不要把管理员凭据交给 Observer。机器现有配置位于 `bin/demo/credentials-v3/`，到期后重新签发。依次校验 SHA256、`docker load -i images.tar`、解包源码和工具，按 OFFLINE_README 操作。K3s 导入沿用 `demo.lifecycle.import_images`；重建可使用 `./demo.sh build --export --import-k3s`，依赖本轮记录的厂商 SDK/Driver。

在已有管理员上下文中，以下命令生成两个受限、自包含的临时 kubeconfig；Token 直接写入权限为 0600 的文件，不打印到终端。只复制 cluster 连接信息，不复制管理员 user：

```bash
kubectl create namespace accelerator-demo-v3 --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f demo/rbac-v3.yaml
bin/demo/venv/bin/python - <<'PY'
import json, os, subprocess
from pathlib import Path
cluster = json.loads(subprocess.check_output(['kubectl','config','view','--minify','--flatten','--raw','-o','json']))['clusters'][0]['cluster']
directory = Path('bin/demo/credentials-v3'); directory.mkdir(parents=True, exist_ok=True)
for role in ('demo-operator','demo-monitor'):
    token = subprocess.check_output(['kubectl','-n','accelerator-demo-v3','create','token',role,'--duration=24h'], text=True).strip()
    config = dict(apiVersion='v1', kind='Config', clusters=[dict(name='demo',cluster=cluster)], users=[dict(name=role,user=dict(token=token))], contexts=[dict(name='demo',context=dict(cluster='demo',user=role,namespace='accelerator-demo-v3'))], **{'current-context':'demo'})
    path = directory/(role+'.json')
    with os.fdopen(os.open(path, os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o600), 'w') as target: json.dump(config,target)
    path.chmod(0o600)
PY
```

新机器解包后的配置生成与已有单节点 K3s 镜像导入：

```bash
./demo.sh --config bin/demo/config.portable.json configure --out-config bin/demo/config.v3.json
cp bin/demo/config.v3.json bin/demo/config.local.json
bin/demo/venv/bin/python - <<'PY'
from pathlib import Path
from demo.system import System
from demo.lifecycle import import_images
import_images(System('bin/demo/config.v3.json'), Path('dist/demo-v3-20261209/images.tar').resolve(), Path('bin/demo/import-v3'))
PY
```

镜像归档可从交付目录放到上述相对位置。若是新部署，先按仓库现有 `config/samples/*-remote-server.yaml`、Provider/Pool/Endpoint 与 Controller 部署流程建立唯一控制面；不要把本机记录的 Pod IP/UID 当作新环境配置。MLU 大任务限额补丁只在该卡所有任务空闲时执行：`kubectl -n accelerator-system patch deployment mlu-remote-server --type=strategic --patch-file demo/mlu-demo-budget.patch.json`，再等待 rollout ready。完整原始资源快照见本轮 `final-state/`。

V2 原档位完整回归使用 `./demo.sh --config bin/demo/config.v3.json test matrix --backend both`；本轮 Demo、双端交互、通用任务、取消/恢复及异常另在验收报告 T01–T17 列明。可选的跨物理主机、真实 LocalOnly 或未支持框架不扩大为已验收。
