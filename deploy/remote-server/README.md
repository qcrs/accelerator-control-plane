# CoreX / MLU 远端服务器 VM

当前两台均已安装并验证，详见 [实际验收报告](../../docs/remote-server-vms-preparation.zh-CN.md)。

显卡直通和 BIOS 维护准备见 [宿主机操作说明](../vm-lab/README.md)及 [维护回执](../../docs/bios-maintenance-preparation.json)。维护时三台 VM 正常关机；Runtime 宿主机副本数降为零，显卡仍归原生驱动。VM 启动器不会自动解绑、绑定或复位显卡。显卡需求与目标宿主机本地绑定分开保存，冷迁移不携带旧机器的 PCI 地址。

两台 VM 使用独立的 Ubuntu ARM64 系统、SSH 密钥、cloud-init 身份、MAC 和可直接搬迁的 qcow2 磁盘。默认每台 8 vCPU、16 GiB 内存、120 GiB 磁盘。它们仅安装各自的原生 SDK、驱动源码、Docker、算法与 Runtime；不启动另一个 Kubernetes 分配控制面。

| 角色 | VM 名称 | 宿主机 SSH 端口 | 宿主机 TCP / HTTP 转发 |
| --- | --- | --- | --- |
| CoreX | accelerator-corex-server-vm | 2223 | 65151 / 65152 |
| MLU | accelerator-mlu-server-vm | 2224 | 65251 / 65252 |

这些值是当前实例配置。修改 `dist/vm-servers/<backend>/vm-config.json` 的 `tcpForwards` 改宿主机转发，修改 VM 内 `/opt/accelerator-server/server.json` 改服务监听。更换物理服务器后，客户端使用目标机可达地址更新 `targets.local.json`。默认没有设备透传，也没有宿主机目录共享；当前正在使用的客户端 VM 和宿主机 Runtime 保持原有配置。

## 材料与驱动

- CoreX：完整 `/usr/local/corex-4.4.0`、原 ARM `.run`、已安装的 DKMS 源码；从原安装包解出的六份固件。
- MLU：完整 `/usr/local/neuware-3.5.2`、原 ARM 麒麟 RPM、提取后的源码、固件和 `cnmon`；本机 Ubuntu 适配涉及九个文件，补丁已在干净原版上重新应用并校验。
- 两端：各自的 Runtime 与 SDK Builder 两个 Docker 镜像，149 个离线依赖包，算法源码、CPU/Native/Remote 编译产物及数值参考。覆盖 Image、Operators、Transformer、K-Means、Hold 和已构建 API 探针。

### 镜像职责

| VM | Runtime 服务镜像 | Docker 编译环境 |
| --- | --- | --- |
| CoreX | `corex-remote-server:<配置版本>` | `corex-sdk-builder:4.4.0-arm64` |
| MLU | `mlu-remote-server:<配置版本>` | `mlu-sdk-builder:3.5.2-arm64` |

Runtime 接收客户端的远程设备调用；SDK Builder 用于在 Docker 中编译算法。纯运行服务只需要前者，此处保留后者以满足离线编译需求。SDK Builder 已继承 Python 和 C++ 编译基础层，不需要再单独导入这两个基础镜像标签。客户端、演示任务和自定义任务镜像属于客户端任务侧，不导入远端服务 VM。原生算法可直接使用 VM 中保留的完整 SDK 编译、运行。

镜像归档每次准备都会按这两个镜像重新生成；安装器同时核对清单和归档标签，拒绝将旧的七镜像归档配上新清单重新导入。

### VM 设备与容器

物理网卡透传到 VM 并由来宾驱动正常识别后，Runtime 容器通过 `--network host` 使用 VM 的网卡和 IP。这里的 host 指运行 Docker 的 VM。当前服务 Docker 关闭了默认 bridge/NAT，Runtime 已明确使用 host 网络。

CoreX / MLU 加速卡则需要先由 VM 内核驱动识别，生成真实设备节点并通过原生 SDK 初始化。随后 `serverctl.py foreground` 会将实际 `/dev/iluvatar*` 或 `/dev/cambricon*` 字符设备逐个通过 `--device` 传入 Runtime 容器，并只读挂载匹配 SDK；容器共享 VM 内核，不需要再进行一次 PCI 透传。目前只完成软件准备，尚未验证真实硬件透传和容器计算。

不把宿主机编译好的 `.ko` 当作新内核驱动。安装会在来宾当前内核上执行 DKMS build/install，并检查 vermagic；构建失败会保留日志并明确报错。MLU 的麒麟包只作为源码/固件来源，不直接在 Ubuntu 执行 RPM 安装脚本。

## 启动与安装

在项目根目录操作；需要宿主机 KVM 权限，QEMU 以普通用户运行。例如：

```bash
ACCELERATOR_VM_CONFIG="$PWD/dist/vm-servers/corex/vm-config.json" python3 deploy/vm-lab/vmctl.py start
ACCELERATOR_VM_CONFIG="$PWD/dist/vm-servers/mlu/vm-config.json" python3 deploy/vm-lab/vmctl.py start
python3 deploy/vm-lab/prepare_servers.py install --backend corex
python3 deploy/vm-lab/prepare_servers.py install --backend mlu
python3 deploy/vm-lab/prepare_servers.py status
```

安装器会先核对 SSH 主机名、等待 cloud-init 完成，再导入并验证材料。SHA256、镜像 ID、磁盘独立性及引导配置位于每台 VM 目录的 `PREPARATION.json`、`PAYLOAD_CHECK.json` 和公共 `boot-preparation-check.json`。实际开机/安装以验收报告为准；文件准备和驱动编译不代表原生设备计算已验收。

进入 CoreX VM 的 Shell：

```bash
ACCELERATOR_VM_CONFIG="$PWD/dist/vm-servers/corex/vm-config.json" python3 deploy/vm-lab/vmctl.py ssh
```

以下命令在对应 VM 内执行：

```bash
python3 /opt/accelerator-server/source/deploy/remote-server/serverctl.py status
python3 /opt/accelerator-server/source/deploy/remote-server/serverctl.py console
sudo python3 /opt/accelerator-server/source/deploy/remote-server/serverctl.py build-algorithms
```

## 设备可见后的激活

没有设备时，状态应是 `WAITING_FOR_DEVICE`，Docker 可以正常工作，Runtime 服务因设备条件不足保持未启动，路径监听器等待真实设备节点。不模拟设备、不转发到宿主机假装本机有卡，不将新 VM 注册为健康可调度 Endpoint。

完成实际设备透传或迁移到持卡机器、确认设备归属后，在该 VM 执行：

```bash
sudo python3 /opt/accelerator-server/source/deploy/remote-server/serverctl.py activate-driver
python3 /opt/accelerator-server/source/deploy/remote-server/serverctl.py status
curl http://127.0.0.1:50052/v1/observation
```

设备可用后可先执行本机 Image Smoke；两台分别使用对应命令，输出目录选一个新的目录：

```bash
# CoreX VM 内：
/opt/accelerator-server/algorithms/build/image-corex-native --size 64 --seed 42 --out "$HOME/image-native-smoke"
# MLU VM 内：
/opt/accelerator-server/algorithms/build/image-mlu --size 64 --seed 42 --out "$HOME/image-native-smoke"
```

检查程序退出码、输出中的数值 PASS 和 `metrics.json`，随后再做完整独立数值校验；无卡时不能将这些 Native 命令作为成功测试。

还需通过真实设备、Native 算法、远程 TCP 计算和独立数值校验，再接入当前唯一分配控制面。迁移使用 `deploy/vm-lab/transfer.py` 正常关机后导出；导出保留角色和转发配置，SSH 私钥单独保管。驱动加载、硬件透传和跨物理机原生计算不能用文件准备或编译成功代替验收。
