# 客户端部署、配置与迁移

本目录实现 V4 中的部署解耦、源码准备与迁移部分。平台运行在兼容 Linux 系统内，KVM 只是提供这个系统的一种方式。客户端拥有自己的 Docker / K3s；持卡端提供 TCP 计算和 HTTP Observation。两者可以位于不同机器。

```mermaid
flowchart LR
  V[可选的 KVM / SSH 管理配置] --> C[Linux 客户端：Docker + K3s]
  T[targets.local.json] --> G[配置生成与 ABI 校验]
  I[既有镜像 / SDK 清单] --> G
  G --> C
  C -->|配置的 TCP / HTTP 地址| S[持卡服务器 Runtime + 原生驱动]
  O[服务器只读 Observer] --> S
```

| 输入或状态 | 用途 | 修改方式 |
| --- | --- | --- |
| 安装根目录的 `targets.local.json`，缺省使用包内 `targets.json` | Provider / Pool / Endpoint、客户端实际可达地址、Observation 端口 | 修改这一份目标清单，然后 `platform.sh configure --apply` |
| 已有 `demo/config.vm-local.template.json`、镜像 inventory / SDK inventory | 镜像、SDK Builder、固定运行 Base 和应用资产 | 交付构建时更新；不在这里另维护 IP |
| 宿主机 `vm-config.json` | QEMU、相对磁盘路径、SSH、VM 内安装目录、可选 API 转发端口 | 用 `ACCELERATOR_VM_CONFIG` 或 `ACCELERATOR_LAB_ROOT` 选择 |
| `bin/demo/config.vm-local.json`、`targets.json.active` | 从上述输入生成的本机运行配置 | 自动生成；不另手改地址 |
| `installation.json` | 本机服务、数据目录、Socket 和节点名的安装记录 | 安装生成；不随离线重装包传播 |

目标清单沿用已有 Kubernetes `List` schema，示例资源见 [CoreX](../../config/samples/corex-remote.yaml) 和 [MLU](../../config/samples/mlu-remote.yaml)。交付清单只包含 Provider、Pool、Endpoint，不包含示例 Workload。Endpoint 的 `spec.address` 使用客户端实际可达的 `host:port`，IPv6 使用 `[address]:port`；HTTP 由该主机地址及 `spec.parameters.observationPort` 生成。当前 Runtime 的观察服务与计算服务使用相同主机，可使用不同端口。容器内部监听地址与客户端可达地址可能不同，端口转发由部署环境提供。

可仅配置 CoreX、仅配置 MLU，或配置分布于多台服务器的多个兼容 Endpoint。每个后端当前对应一套 SDK / client ABI；配置生成会检查 Provider、池引用、Endpoint selector、Runtime version 和 client 镜像，并给兼容池添加实际 placement selector 使用的标签。一个后端出现不兼容 ABI 时明确拒绝混用；应使用独立构建配置。Managed 选择的是兼容池，不能将首个预检候选称为已固定的物理卡。离线目标显示 Unknown，其他健康目标可以继续运行。

## 安装与修改地址

离线安装包解压到新目录，在目标系统中执行：

```bash
cp targets.json targets.local.json
# 编辑 targets.local.json，设置这台客户端实际可达的 Runtime 地址与端口。
bash source/deploy/vm-local/install.sh --check
bash source/deploy/vm-local/install.sh
cd source
bash deploy/vm-local/platform.sh
```

当前工具包面向 Linux ARM64 / Ubuntu 22.04；迁移前需要确认目标 CPU 架构、KVM 支持及工具依赖。无卡客户端不安装设备驱动。持卡机器须单独准备与真实硬件匹配的原生驱动、SDK、Runtime server 镜像及端口；这些安装脚本不会自动安装驱动或重启持卡服务。跨 CPU 架构和跨物理机计算仍需目标环境实测。

安装路径从脚本位置推导，可用 `ACCELERATOR_PLATFORM_ROOT` 指定。以下可选环境变量在首次安装时指定，并写入本机安装记录：`ACCELERATOR_NODE_NAME`、`ACCELERATOR_DOCKER_SOCKET`、`ACCELERATOR_DOCKER_DATA_DIR`、`ACCELERATOR_K3S_DATA_DIR`、`ACCELERATOR_CLUSTER_CIDR`、`ACCELERATOR_SERVICE_CIDR`、`ACCELERATOR_CLUSTER_DNS`。修改服务路径需要重新执行目标系统的 bootstrap；不能在运行中只移动安装目录，因为 systemd 必须引用该系统内的可执行文件路径。

已有安装仅修改远端地址时，不必重建控制面或镜像：

```bash
bash deploy/vm-local/platform.sh configure --check
bash deploy/vm-local/platform.sh configure --apply
```

修改或移除已被活动 Lease 使用的 Endpoint 会被拒绝。先完成或取消自己提交的任务，再修改地址。移除的旧 Endpoint / Pool 会停止接受新分配，保留资源记录以便检查；不会自动删除历史任务和证据。

## 编译和运行

```bash
bash deploy/vm-local/platform.sh run-source image --backend corex --size smoke
bash deploy/vm-local/platform.sh run-source image --backend mlu --mode standalone --size smoke
bash deploy/vm-local/platform.sh run image --backend corex --size smoke --verification job --reuse-image
```

新安装中的 TUI 和 `run` 默认与 `run-source` 共用：读取真实目标状态 → 确定兼容组（尚无 Lease）→ 无卡 SDK 容器编译 → 校验二进制 → 固定 Base 上构建或按内容复用镜像 → 校验 containerd 镜像身份 → 正式提交。目标健康但忙碌时 Managed 可以编译并排队；目标未知或离线时默认停止，显式 `--wait-for-target` 才允许准备镜像后等待平台重新评估。Standalone 要求目标健康、空闲，没有平台 Lease 保证。

每次源码任务生成独立配置与 Run ID；后续构建不会改变已提交任务的镜像引用。相同运行资产复用内容标签；变化的源码如果生成相同二进制，也可以复用镜像，但编译命令仍实际执行。运行资产包括固定 Base ID、client ID、ABI、二进制及入口 / profile 文件。每个后端单独加编译锁，短暂镜像导入及元数据更新使用共享锁。`api` 明示使用已有探针。

## Client / Server 入口

宿主机配置示例见 [vm-config.example.json](../vm-lab/vm-config.example.json)。所有相对路径相对于选中的 VM 配置文件，而非原开发机工作目录。

```bash
export ACCELERATOR_VM_CONFIG=/srv/accelerator/client/vm-config.json
./start-vm-demo.sh client

# 在持卡机器上选择其本机 Runtime 访问配置；不需要 VM、VM API 或结果同步。
export ACCELERATOR_SERVER_CONFIG=/srv/accelerator/config.server.local.json
./start-vm-demo.sh server

# 只有显式 connect 才在宿主机建立访问 VM K3s API 的 SSH 转发。
./start-vm-demo.sh connect
# 结果默认留在客户端；按需导出。
./start-vm-demo.sh sync
```

Server 默认 `observe all --source direct`，配置形状沿用 `demo/config.example.json`，只保留本机要观察的服务。客户端可达地址、本机可达地址和容器监听地址是不同的访问视图，不会根据 NAT 网关推测宿主机的端口。`serverLogFile` 是可选本机原生日志来源；未配置时不能宣称获得了原生执行日志。非 TTY 使用 `server observe all --source direct --once --plain`。

## 排空、退出部署与重装

```bash
bash deploy/vm-local/platform.sh status
bash deploy/vm-local/platform.sh drain --dry-run
bash deploy/vm-local/platform.sh drain --execute --timeout 300
bash deploy/vm-local/platform.sh uncordon --execute
bash deploy/vm-local/platform.sh uninstall --dry-run
bash deploy/vm-local/platform.sh uninstall --execute --timeout 300
```

排空将本安装的池设为不可调度，保持已绑定 Endpoint 的连接不变，等待任务、Lease、Claim 和结果收集 Pod 结束。待调度任务需要由提交者取消；排空不会强制删除任务。超时后服务和活动任务保留，池维持不可调度，可用 `uncordon` 恢复。卸载前验证 systemd unit 的安装归属，只停止并移除本安装的两个客户端服务，保留 Docker / K3s 数据、结果、凭据和 VM 磁盘；不操作持卡端驱动或 Runtime。重新安装恢复服务后，可显式 `uncordon`。

## 两种打包方式

**新系统重装（推荐用于独立新部署）**：在现有 VM 内运行 `source/deploy/vm-local/package.py --out /path/release`。包内含源码、工具、镜像及文件校验，排除本机凭据、运行配置、日志及 VM 身份；工具 / 库的链接在打包时展开。目标系统重新生成 Kubernetes 身份和本机安装记录。

**现有 VM 冷迁移（保持同一个部署身份）**：在宿主机操作，先排空并正常关闭 VM，再导出：

```bash
python3 deploy/vm-lab/transfer.py export --out /srv/transfer/client-vm --dry-run
python3 deploy/vm-lab/vmctl.py stop
python3 deploy/vm-lab/transfer.py export --out /srv/transfer/client-vm
```

将整个导出目录传到 CPU 架构相同且具备 KVM / QEMU 的目标宿主机，原有 SSH 私钥通过单独的受控方式提供：

```bash
python3 deploy/vm-lab/transfer.py import /srv/transfer/client-vm \
  --out /srv/accelerator/client --ssh-key /secure/client-key --dry-run
python3 deploy/vm-lab/transfer.py import /srv/transfer/client-vm \
  --out /srv/accelerator/client --ssh-key /secure/client-key
export ACCELERATOR_LAB_ROOT=/srv/accelerator/client
python3 deploy/vm-lab/vmctl.py start
```

导出将所有系统盘和附加盘转换为不依赖 backing file 的 qcow2，携带固件和启动介质并记录 SHA256；不携带原宿主机的 PID、QMP、QEMU 安装路径、known_hosts 或 SSH 私钥。VM 盘中仍有原系统的 Kubernetes / SSH 身份和凭据，所以这是同一部署的搬迁，不是独立克隆；源 VM 必须保持关闭，迁移包按含凭据的数据保管。启动后在 VM 中修改目标清单并 `configure --apply`，在目标宿主机重新配置本机 Observer。不要同时让旧、新控制面分配同一物理设备。
