# 两台远端服务器 VM 安装与验收

日期：2026-12-10。两台新 VM 已实际启动并完成安装验收。后续 SMMU 维护准备和关机状态见 [当前维护回执](bios-maintenance-preparation.json)。详细身份、驱动、镜像 ID、编译命令、数值和资源数据见 [验收 JSON](remote-server-vms-preparation.json)；管理与激活步骤见 [操作说明](../deploy/remote-server/README.md)。

| 项目 | CoreX VM | MLU VM |
| --- | --- | --- |
| 主机名 | accelerator-corex-server-vm | accelerator-mlu-server-vm |
| 虚拟化 | KVM 已实测启用 | KVM 已实测启用 |
| 配置 | 8 vCPU / 16 GiB / 120 GiB | 8 vCPU / 16 GiB / 120 GiB |
| 实际内核 | 5.15.0-203-generic | 5.15.0-203-generic |
| SDK | 完整 CoreX 4.4.0 | 完整 Neuware 3.5.2 |
| 驱动 | CoreX 4.4.0，来宾内核构建安装 PASS | MLU 5.10.35，来宾内核构建安装 PASS |
| Docker | 29.1.3，仅 Runtime + SDK Builder 两个镜像 | 29.1.3，仅 Runtime + SDK Builder 两个镜像 |
| 安装验收时状态 | WAITING_FOR_DEVICE | WAITING_FOR_DEVICE |
| VM 内可用磁盘 | 约 97.4 GiB | 约 107.1 GiB |
| 宿主机镜像实际占用 | 约 18.94 GiB | 约 9.65 GiB |

两台均从签名校验过的 Ubuntu ARM64 原始云镜像创建独立磁盘，无外部 backing file。MAC、SSH 密钥和 machine-id 各不相同，与原客户端 VM 的 machine-id 也不同。没有复制客户端 K3s 身份，没有在服务器 VM 安装另一套分配控制面，也没有改动现有客户端目标或宿主机持卡服务；最终检查两种现有硬件 Runtime 均 Healthy。

## 驱动提取与真实构建

MLU 的 ARM 麒麟 RPM 已按归档提取，没有在 Ubuntu 执行 RPM 安装脚本。从原源码到本机 Ubuntu 版本涉及 Kbuild、Makefile、dkms.conf 和六个其他源码/脚本，共九个文件；补丁已在干净的提取源码上重新应用，逐文件 SHA256 与本机修改版一致。固件与匹配的 cnmon 一并迁入。随后在 MLU VM 内真实执行 DKMS build/install，vermagic 与实际内核 5.15.0-203-generic 一致。

CoreX 迁入本机匹配的 DKMS 源码、原 ARM 安装包，以及从原包提取的六份固件。CoreX VM 内同样完成真实 DKMS build/install 和 vermagic 校验。两端没有把宿主机 5.15.0-185 的已编译内核模块当作新 VM 驱动。

VM 内原生 libcuda/libcndrv 已实际加载成功。当前没有设备透传，驱动的构建安装通过不代表真实设备加载、内存访问或 Kernel 执行已验收。

## 算法、Docker 与界面

Image、Operators、Transformer、K-Means、Hold 已在各自新 VM 内重新编译。CoreX 完成 17 条 CPU、设备代码和 Native/Remote 链接命令；MLU 完成 7 条 CPU/设备编译命令。新生成的五类 Native 程序不依赖宿主机 `/home/lvtong` 的动态库路径。API 探针为明确保留的已构建资产。

两台分别执行 CPU Image Smoke（24,580 项）和 Operators Smoke（26,857 项），共四个案例均 PASS、0 mismatch。两台各自在 Docker SDK Builder 中实际运行 GCC 和对应 SDK 编译器，证明 Docker 容器能启动并使用已导入编译环境；这些验证没有运行 GPU Kernel。

服务 VM 镜像已按职责精简：CoreX 仅保留 `corex-remote-server` 与 `corex-sdk-builder`，MLU 仅保留 `mlu-remote-server` 与 `mlu-sdk-builder`。之前各自附带的客户端、演示任务、自定义任务及两个公共基础镜像标签已从服务 VM 删除。SDK Builder 自带继承的 Python / C++ 基础层，完整 SDK、驱动与算法资产仍保留。离线镜像归档也改为只含对应的两个镜像，安装器会拒绝旧七镜像归档。

精简后，两端使用保留的 SDK Builder 离线重新编译 Image 的 CPU 与对应设备版本，并在容器中运行 CPU Image Smoke；没有为这些检查挂载加速卡。Runtime 镜像的程序和动态库依赖通过检查。另实测 `--network host` 容器与 VM 的网络命名空间相同，能看到 VM 当前的虚拟网卡；物理网卡或加速卡透传仍待真实硬件验收。

原客户端 VM 已通过宿主机配置的两个 NAT 转发分别访问到 CoreX/MLU VM。测试使用明确标注 `VM_NETWORK_PROBE_ONLY` 的一次性探针，结束后退出；不把该网络测试称为 Native Runtime 或加速器计算验证。

两台的实际 SSH PTY 中打开 Server Console，显示正确 VM 主机名、SERVER 角色、SSH display、设备节点 0；切换 Home/Logs/Environment、切换日志分类/Key/Raw/语言并退出均通过，无 Traceback。

## 服务状态与后续步骤

安装验收时 Docker 服务已启用并运行，Runtime 路径监听器启用并等待。设备条件不足时 Runtime 保持未启动，真实 HTTP/TCP Runtime 端口不会假报健康；`serverctl.py status` 明确返回 WAITING_FOR_DEVICE。维护期间 VM 会正常关机，以当前维护回执为准。

宿主机查看两台状态：

```bash
cd /home/lvtong/vGPU/vGPU/accelerator-control-plane
python3 deploy/vm-lab/prepare_servers.py status
```

进入某台 VM 后打开只读服务端界面：

```bash
ACCELERATOR_VM_CONFIG="$PWD/dist/vm-servers/corex/vm-config.json" python3 deploy/vm-lab/vmctl.py ssh
# 以下在 VM 内执行：
python3 /opt/accelerator-server/source/deploy/remote-server/serverctl.py console
```

MLU 将配置路径中的 corex 换成 mlu。设备实际可见后，按操作说明执行 activate-driver，再验收真实 Native 算法、HTTP 健康和跨 VM TCP 计算，最后接入当前唯一分配控制面。硬件透传、跨物理主机运行和完整 VM 冷迁移启动均尚未实测。

已保留完整 SDK、驱动源码/补丁/固件、离线依赖、镜像归档、算法源码及参考。最新离线安装材料包位于宿主机 `dist/vm-servers/<backend>/server-payload.tar.gz`，实际大小与 SHA256 见同目录 `PREPARATION.json`；它们是安装材料，完整 VM 冷导出应在停机后使用现有 transfer.py。
