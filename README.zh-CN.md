# 异构加速器控制面

2026-12-11 维护状态：客户端任务已排空，宿主机两个 Runtime 副本数为 0，三台 VM 已正常关机。当前等待管理员重启宿主机并开启 BIOS `Support Smmu`；显卡仍由宿主机原生驱动持有，物理直通尚未验收。完整状态见 [维护回执](docs/bios-maintenance-preparation.json)。以下启动命令供维护完成后使用。

当前 KVM 演示在无卡 VM 内运行客户端、编译容器、Docker、K3s 和 Controller，通过配置的 TCP / HTTP 地址使用持卡机器的 Runtime。`start-vm-demo.sh client` 通过 SSH 在 VM 中执行；宿主机终端负责显示。`server` 在持卡机器直接只读观察，不访问 VM 任务或同步结果。

```bash
bash start-vm-demo.sh client
bash start-vm-demo.sh server
```

Client：1 Home、2 Logs、3 Jobs、4 Environment；Server：1 Home、2 Logs、3 Environment。Logs 中 S 切分类，R 切 Key/Raw，L 切中文/英文/双语。应用源码任务每次重新编译、重新执行，内容相同才复用运行镜像。默认保留活动 Demo 和各后端最近一份结果，调度场景成组保留；正式验收显式归档。

当前启动、服务、测试和清理命令见 [V4 现场手册](docs/V4_RUNTIME_GUIDE.zh-CN.md)，按键见 [终端指南](TERMINAL_GUIDE.md)，实际验收范围见 [V4 验收报告](docs/v4-validation.zh-CN.md)。配置、迁移和重装见 [部署与迁移手册](deploy/vm-local/README.md)，前一轮迁移专项记录见 [迁移重构验收](docs/portable-deployment-validation.zh-CN.md)。

| 重要内容 | 入口 |
| --- | --- |
| V4 重构要求与界面、编译、保留规则 | [V4 规范](docs/Accelerator_Platform_Refactor_V4.md)、[调度刷新验收](docs/scheduling-refresh-validation.zh-CN.md) |
| 地址配置、排空、重装与 VM 冷迁移 | [客户端部署手册](deploy/vm-local/README.md)、[宿主机操作说明](deploy/vm-lab/README.md) |
| CoreX / MLU 服务 VM 的驱动、SDK、算法和 Docker | [服务端操作说明](deploy/remote-server/README.md)、[准备验收](docs/remote-server-vms-preparation.zh-CN.md) |
| SMMU、显卡分组与重启交接 | [GPU 直通评估](docs/gpu-passthrough-assessment.json)、[当前维护回执](docs/bios-maintenance-preparation.json) |

Git 仅保存源码、测试、配置示例和整理后的验收记录。VM 磁盘、Docker 镜像归档、SDK、凭据以及本机地址和 PCI 绑定配置保留在本地，不随提交发布。

以下内容保留 V2/V3 原有单机演示和数值验收背景；当前 KVM 操作以上述 V4 手册为准。

<!-- Historical V2/V3 acceptance background follows. -->

> 目标地址统一从 `targets.local.json` 生成，支持单后端及多个兼容 Endpoint；KVM / SSH 与平台运行分开配置。现有 VM 的历史部署记录见 [VM 部署与测试说明](docs/Ubuntu_VM_Local_Platform_Demo_20261210.md)。
>
> 原有单机多窗口入口仍为 `./start-demo.sh`。Enter 查看运行说明，Y 明确确认后才提交。两端配置见 [DEMO_RUNBOOK.md](DEMO_RUNBOOK.md)，V3 计算验收见 [DEMO_VALIDATION_REPORT.md](DEMO_VALIDATION_REPORT.md)。

# 单机多窗口真实演示 / Same-host multi-window demonstration

本轮以 `docs/Accelerator_System_Demo_Implementation_Plan_v2.md` 为验收契约。每个后端使用本机实际设备，通过多个终端窗口模拟客户端、持卡服务器和平台观察角色；应用计算真实执行在设备上。`Same-host isolated TCP` 不表示第二台物理服务器，也不表示多卡协同算法。

保留原有唯一 Accelerator Controller、Provider、Allocator、Lease 和 Runtime 注入路径。新增代码集中在 `demo/`；两个 Runtime 只补充真实 native launch/sync/module 事件。没有额外调度器、远端 Agent 或 Web 前端。

完整现场步骤见 [DEMO_RUNBOOK.md](DEMO_RUNBOOK.md)。本轮结果及范围以 [DEMO_VALIDATION_REPORT.md](DEMO_VALIDATION_REPORT.md) 和 `DEMO_VALIDATION_SUMMARY.json` 为准；失败尝试也保留在 `results/`，不计入最终通过数。

`./start-demo.sh` 保留原单机入口。方向键选择应用与设备，Enter 查看规模和排队说明，Y 确认提交，Q 退出。当前页面和按键见 [TERMINAL_GUIDE.md](TERMINAL_GUIDE.md)。

## 已配置主机直接使用

```bash
cd accelerator-control-plane
./demo.sh preflight
./demo.sh start                    # 幂等检查和 attach 现有 Managed 系统
./demo.sh                         # 打开全屏终端工作台
```

普通终端可分别打开客户端与持卡端：

```bash
./demo.sh
./demo.sh observe corex --source direct
```

以下入口使用同一界面；也可仅开客户端和一个 Observer 两个窗口：

```bash
./demo.sh interactive
./demo.sh observe corex --source direct
./demo.sh observe mlu --source direct
./demo.sh monitor
```

统一设备列表使用 `./demo.sh devices`。`Capacity/Available` 汇总同一控制面下的 Endpoint，下面分别列出后端、注册型号、设备 ID 和各自状态；窗口数量不增加容量。当前每后端一个设备，空闲时各可用 1，合计可用 2。这是两类匹配资源的统计总数，不表示 CUDA 任务能直接在 MLU 上运行。

全屏工作台在主页直接用左右选择卡、上下选择演示，Enter 运行，规模和模式使用固定演示默认值。`interactive --plain` 保留 `use corex|mlu|both` 命令方式；普通命令仍可显式使用 `run ... --backend corex|mlu|both`。Managed 由唯一控制面分配设备，具体结果看 Lease。无 K3s 的独立入口使用 `interactive --mode standalone` 和 `devices --source direct`，此时可用/预留为 N/A。

默认读取生成的 `bin/demo/config.local.json`；没有该文件时读取 `demo/config.example.json`。配置不包含 kubeconfig/token。`--config`、`--context`、`--namespace`、`--lang both|zh|en`、`--plain`、`--no-color`、`--out`、`--timeout` 可放在子命令前或后。默认双语；原始 API 名、错误码、JSON keys 和 `--raw` 日志保持原文。

## 从源码准备 / Preparation

构建和 CPU reference 生成应在正式演示前完成。兼容 `COREX_ROOT`、`MLU_ROOT`、`COREX`、`NEUWARE_HOME`；不需要修改控制面的调度逻辑。

```bash
bash demo/bootstrap.sh             # 准备阶段联网安装固定版本依赖
# 离线包包含 get-pip.py 和 wheels 时：
bash demo/bootstrap.sh --offline

export COREX_ROOT=/path/to/x-remote-runtime
export MLU_ROOT=/path/to/mlu-remote-runtime
bash demo/build.sh --export --import-k3s
```

Python 依赖锁定在 `demo/requirements.lock`。镜像复用已存在的 Ubuntu/client 基础镜像，构建步骤 `--network=none`；SDK/Driver 只位于 Native 环境及 server 镜像。客户端业务镜像没有设备映射和厂商 SDK。原生 SDK 的合法动态依赖由既有 Runtime 镜像构建脚本收集，不把 SDK 放进业务或 CLI 镜像。

CoreX server 沿用既有 K3s server 的 privileged 实验权限：本轮原生探针确认仅映射设备时 `cuInit=1001`，沿用原权限后为 0。该权限只用于持卡 server；无卡业务和 CLI 始终不使用 privileged。MLU Docker server 使用四个必要设备映射即可。

`--import-k3s` 是显式宿主机导入操作：复用已有短期 node-import Pod 方式，仅映射本轮只读镜像归档、K3s 二进制和 containerd socket，不使用 privileged、全宿主机挂载或 Kubernetes token。普通 CLI/业务容器没有 socket。部署权限与日常 TUI 权限分离。

新配置环境可先从既有平台注册值生成本机 loopback 转发配置：

```bash
./demo.sh --config demo/config.example.json configure \
  --out-config bin/demo/config.local.json
./demo.sh preflight
```

转发实际注册的计算/观察端口，避免在宿主机假设集群 DNS 可解析；CoreX 保留 StatefulSet DNS，MLU 保留 Recreate Deployment。已有健康系统只 attach。已有转发时继续使用其生成的配置，不重复占用端口。部署/升级仍使用现有 `scripts/prepare-k3s-validation.py` 及演示包记录的回滚信息。

## 两种执行模式 / Execution modes

```bash
./demo.sh run api --backend both --mode standalone
./demo.sh run transformer --backend corex --mode standalone --size medium
./demo.sh run image --backend mlu --mode managed --size large
./demo.sh run kmeans --backend both --mode managed --size large
```

`run` 默认 Managed。Managed 只提交 AcceleratorWorkload，由控制面决定 Remote/Local、Claim、Lease、Pod 和库注入；拒绝 `--endpoint`。Standalone 使用配置中的显式计算和观察地址，也可分别传 `--endpoint host:port --observer-url http://host:port`，不创建平台 Lease。`--backend both` 需要两个独立配置，不接受一个覆盖地址冒充两后端。

Standalone 的 Docker 启动在授权的宿主机薄 launcher 中完成。非特权 CLI 镜像可以观察和执行 Managed 流程，不挂 Docker socket；要运行 Standalone 请从宿主机 `demo.sh` 调用同一代码。

每次运行打印唯一 run ID、证据目录和日志命令。每个后端分别执行、分别判定；默认串行使用单卡。正式计算之外的两秒 `Session observation hold` 会明确标注，目的是让短任务的真实 Session 可被观察，不代表持续 GPU/NPU 计算。

以下摘自本轮受限 CLI 容器的真实终端记录 `docs/evidence/demo-v2-20261209/cli-unified-interactive-managed.log`，并非每次启动固定打印的状态：

```text
[INFO] 已选后端 / Selected backend: corex
[INFO] 任务状态 / Workload: demo-1209055918-corex-d6c585 Succeeded selectedMode=Remote
[PASS] 独立数值验证 / Independent Numerical Validation: elements=86 mismatch=0 maxAbsError=0
[PASS] 最终结果 / Final Result: demo-1209055918-corex-d6c585
```

同次交互随后选择 MLU 并完成 `demo-1209055948-mlu-9b8ae9`；两个目录均保留独立数值、服务端执行及 Lease/Claim 回收证据。

## 独立检查与实时日志 / Inspection and logs

```bash
./demo.sh inspect local
./demo.sh inspect remote --backend corex --source direct
./demo.sh inspect remote --source platform
./demo.sh inspect platform
./demo.sh observe all --source direct --once --plain
./demo.sh observe corex --source direct --out results/observer-capture
./demo.sh monitor --plain

./demo.sh logs workload <workload-name> --tail 60 --follow
./demo.sh logs runtime corex --source platform --tail 100
./demo.sh logs runtime corex --source direct --tail 100 --follow
./demo.sh logs controller --tail 100
./demo.sh logs file results/<run-id>/stdout.log --follow --raw
./demo.sh logs file results/<run-id>/execution/server.log --grep native_launch
./demo.sh events <workload-name>
./demo.sh describe endpoint corex-remote-server
```

`inspect local` 区分当前宿主机设备、真实 Native probe 与远程 shim；Native probe 清除远程绑定并使用明确的原生 SDK 路径。每次实际业务容器另行保存 `/dev`、挂载、UID、ELF 库解析、应用哈希及去掉远程替换后的 Native 失败原因。宿主机有卡不表示业务容器能使用本地卡，也不表示 Kubernetes 有匹配的本地可分配资源。

Direct Observer 只读现有 `/v1/observation`。没有平台账本时 Reserved/Available 为 N/A；健康、容量、Session、cleanupErrors 与数值正确性分开。`windows` 的宿主机薄脚本把已授权的真实 Runtime 日志流保存为文件，同一 Observer CLI 读取它，累计实际成功 launch、同步及 module 事件。计数范围是该日志源开始后的已观察事件，不是 Runtime 生命周期总量；accepted 不等于异步计算完成。

平台 CRD 的 `available`/`reserved` 是 `omitempty` 整数；在有效新鲜控制面观察中省略代表零。`activeSessions` 是指针，缺失保持 Unknown。观察失败、过期、权限拒绝显示 Unknown/STALE，不显示空闲。日志 EOF、Pod 尚未创建、等待、替换和错误退出分别报告；不自动修改代理或重启 K3s。

全屏界面只有三页：`1` 主页、`2/L` 本机日志、`3` 远端启动说明；方向键选择，`Esc` 返回，`Q` 退出。`--plain` 保留普通文本流；重定向不输出控制字符。退出 Monitor/Observer 不取消后台任务。

## 实验与产物 / Experiments and artifacts

| 实验 | 固定规模 | 正确性与实际产物 |
|---|---|---|
| API | 复用 Runtime/Driver 行为程序 | `api_cases.json`、逐 case 原始日志、真实调用 API 集合、预期错误与数据断言 |
| Transformer | S/H/L/Decode：128/256/1/8；512/512/2/32；1024/1024/4/128 | FP32 RMSNorm、QKV/RoPE、causal attention、O/residual、RMSNorm/SwiGLU/FFN；Prefill、每个 Decode 输出、各层 KV Cache、热图与阶段 CSV |
| Image | 64²、512²、1024² | Gaussian/差分/Sobel/阈值/开运算/分块统计在设备；CPU 连通域及框图；PGM/PNG、mask/overlay、`regions.csv`、`detection.json`、真值 IoU |
| K-Means | N/D/K：10,000/8/8；1,000,000/16/16；5,000,000/32/32 | 设备统计/标准化、最近中心、局部归约/全局中心更新、真实收敛、最终重新分配；全量 labels、平方距离、中心、count、损失曲线和异常候选 |

Transformer 是确定性随机权重的手写 Decoder Block 数值实验，不是文本生成或预训练模型推理。Smoke 做逐阶段及逐步 Cache 检查；Medium/Large 全量比较最终 Prefill、所有 Decode 输出及完整 Cache。设备权重/中间量留在设备，Kernel 之间直接依赖，不以 Host 计算替代链路。

K-Means 原始维度始终完整参与计算，图只显示最多 4,000 个明确抽样点的特征 1、2。空簇保留旧中心；平局选最小 ID；零方差特征归零。最终 labels 对最终 centers 重新计算。异常分数明确为标准化空间的平方欧氏距离，阈值为其 nearest-rank 99 分位数；不是设备故障诊断。收敛未达标时如实输出 `MAX_ITERATIONS`。

独立 CPU reference 使用 NumPy float64，逐个算子边界转 FP32；图像另复用系统 G++ 的独立 CPU 实现。Transformer 容差预定 `2e-4 + 2e-4*abs(ref)`；K-Means 中心/统计/距离为 `2e-3 + 2e-3*abs(ref)`，标签全量严格一致；图像复用原容差。没有性能比较或吞吐率指标。

API manifest 说明实际可运行前提和源文件哈希。计数是实际执行的唯一公共 API 调用；台账统计独立生成，不拿 IMPLEMENTED 行数冒充现场通过。源资产包含少量明确记录的适配：不要求异步拷贝完成前的哨兵仍未变化；CoreX 原生 SDK 对 NULL function 的错误码与原测试预期不一致，该可选边界探针保留失败证据，默认集合保留合法 invalid-device/sticky-error 与所有数值断言。

CoreX 时钟属性记录实测值并验证为正，不把可变化的 1500/1600 MHz 当固定硬件先验。API 通过只说明 manifest 中选定的行为，不覆盖某些台账仍限制的属性/参数范围。最终 API 覆盖数和每种模式的差异均由真实调用统计。

## 结果导出、离线复核和清理

```bash
./demo.sh results <run-id>
./demo.sh results <run-id> --export ./export
./demo.sh verify <run-id>           # 按当时验收时间复核，不拿历史快照当今天健康
./demo.sh stop                    # 保留共享系统、任务和证据
./demo.sh stop --cleanup-run <run-id> --confirm
```

每个运行目录包含 manifest/哈希、stdout/stderr、数值 verification、真实应用产物、执行前中后 Observation、server-events、原始 server.log、客户端隔离和身份。Managed 另存真实 Workload/Pod/Lease/Endpoint、事件、controller 日志和 Claim 清理。

Managed 使用独立 PVC；任务终结后创建不带设备、只读挂载的短期 collector 导出，不能依赖已终结 worker 的 exec/cp。成功导出才清理 collector，PVC 默认保留。Standalone 将本轮目录直接挂载 `/results`。清理需先通过离线复核并核对实时资源 UID，只删除对应运行资源，不删除其他 namespace、CRD、server 或活跃 Lease，不执行 Docker prune。

## 完整预验收 / Full acceptance

以下命令会真实运行完整矩阵，不是播放历史结果；按顺序执行，避免与其他同后端任务混跑。

```bash
./demo.sh test matrix --backend both
./demo.sh test scheduling --backend both     # P01–P06，真实 Kernel + 明示 Session Hold
./demo.sh test standalone --backend both --allow-disruption
./demo.sh test local                        # 无匹配 Device Plugin 时真实记录 P07 SKIP
make verify
go test -race ./...
KUBEBUILDER_ASSETS=/path/to/envtest/assets make envtest
bin/demo/venv/bin/python -m unittest demo.test_demo -v
python3 -m unittest discover -s examples/remote-real-smoke -p 'test_*.py'
bin/demo/venv/bin/python -m demo.regress_operators  # 旧算子三档 Native/Remote 回归
```

独立 Docker server 测试显式进入空闲维护窗口，仅缩容目标后端原 K3s server，验证无控制面计算依赖的 Docker server、无卡客户端及无 kubeconfig Direct CLI，最后恢复原副本和本轮转发。它不会替换唯一 Controller。P08 停服恢复是另外的可选维护测试，使用既有 `examples/remote-real-smoke/k3s_suite.py`，不在普通演示中自动执行。

没有第二台物理机时，跨物理主机资格单独标注 BLOCKED；没有本地 Device Plugin 时 P07 SKIP，不能把合成资源或宿主机物理卡当 Local 调度通过。

## 离线交付 / Offline delivery

完整包位于 `dist/demo-v2-20261209/`：`images.tar`、`sources.tar.gz`、`evidence-and-native-tools.tar.gz`、`DELIVERY_MANIFEST.json`、`images.json`、`repositories.json`、`SHA256SUMS` 和 `OFFLINE_README.txt`。先校验 `sha256sum -c SHA256SUMS`，再按离线说明加载镜像、解包代码及证据；凭据另外提供。归档同时保留最终镜像与本轮通过证据实际引用的镜像版本，不能只依赖可变 tag。
