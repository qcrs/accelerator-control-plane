# Ubuntu VM 宿主机脚本

新增的两台原生远端服务器准备流程见 [CoreX / MLU 服务器 VM](../remote-server/README.md)。它们各自携带完整 SDK、驱动源码、Docker 和算法，不启动第二套分配控制面。

V4 日常入口使用 [可配置部署与迁移流程](../vm-local/README.md)。`ACCELERATOR_VM_CONFIG` 可直接选择任意位置的 VM 配置；也可用 `ACCELERATOR_LAB_ROOT` 指定目录。磁盘、固件、工具及 SSH 文件的相对路径按配置文件目录解析。新目录默认 `dist/vm-lab/`；只有未指定配置且本机存在旧实验目录时，才兼容查找下述带日期目录。配置字段示例见 [vm-config.example.json](vm-config.example.json)。

`transfer.py export/import` 提供已停止 VM 的独立磁盘搬迁，SHA256 校验及旧宿主机路径剥离。它不自动停止正在运行的 VM，且不将迁移当作新身份克隆。Server Observer 默认不访问 VM API，不同步 VM 结果；`sync` 是显式操作。

显卡整卡直通使用两层配置：`vm-config.json` 的 `pciDevices` 声明逻辑设备 ID、厂商、设备和 PCI class；`pciBindings` 指向目标宿主机自己的 JSON，内容形如 `{"schemaVersion":1,"devices":{"accelerator":{"bdf":"0000:81:00.0"}}}`。PCI 地址仅作为当前安装示例，换机器必须重新发现。冷导出保留设备能力要求，剥离本地绑定文件、组号和设备状态；目标端必须重新配置绑定。保留旧 SSH 身份，源 VM 与迁移后的 VM 不同时运行。

`vmctl.py plan` 为只读预检。启动器核对设备身份、完整 PF、真实 IOMMU 分组、组内其他设备、`vfio-pci` 归属、组占用、设备访问权限和锁内存额度；任何失败都会阻止启动。脚本不加载模块、不写 PCI sysfs、不解绑、不绑定、不复位显卡。`vmctl.py start` 只挂载已由管理员显式交给 VFIO 的设备。需要离线维护时，必须明确使用 `vmctl.py start --without-devices`；不存在自动退回无卡启动的行为。

宿主机维护使用 `maintenance.py --profile <本机维护配置> prepare` 查看计划，添加 `--execute` 才会排空客户端、停止所选宿主机 Runtime、正常关闭三台 VM、只读检查冷磁盘并写入待用配置。它保留一次修改前的 VM 配置，记录原 Runtime 副本数和准备回执；不重启宿主机，不修改 BIOS，不操作显卡绑定。所有参数来自本机 profile，不随 VM 导出。

当前实例的只读状态和重启后检查命令：

```bash
python3 deploy/vm-lab/maintenance.py --profile dist/vm-servers/maintenance.local.json status
python3 deploy/vm-lab/maintenance.py --profile dist/vm-servers/maintenance.local.json check-after-reboot
```

后者只比较启动标识、读取 SMMU 和显卡实际分组；即使检查通过，也不会绑定显卡或启动 VM。准备完成后由管理员在维护窗口进入 BIOS，设置 `Advanced > MISC Config > Support Smmu = Enabled` 并保存启动。真实分组、设备复位、来宾驱动和计算必须在之后验收，不能把代码测试算作硬件直通成功。

这里保存 VM 生命周期、准备和验收脚本的源码。运行状态、下载文件、密钥、固件变量和磁盘仍在仓库忽略的 `dist/ubuntu-client-vm-20261210/`，不会随 Git 提交。原 `dist/` 中的历史脚本留在本机以兼容之前的命令。

在项目根目录查看现有 VM，或进入其 Shell：

```bash
python3 deploy/vm-lab/vmctl.py status
python3 deploy/vm-lab/vmctl.py ssh
```

VM 已停止且具备本次进程的 KVM 权限时，可执行 `vmctl.py start`。本机已有 scoped KVM 授权流程；不要以 root 运行 QEMU。`prepare_vm.py` 创建 40 GiB Ubuntu ARM64 测试盘及 cloud-init 配置，并使用 Ubuntu 签名清单校验下载；正在运行的 VM 会拒绝重新准备。它依赖 `scripts/vm-smoke/prepare.py` 提供的目录内 QEMU 文件。

`setup_client.py`、`validate_vm.py`、`platformctl.py` 和 `verify_platform_workbenches.py` 保留早期“VM 仅作客户端”的准备及验收流程。当前入口为 `deploy/vm-local/hostctl.py` 和 `start-vm-demo.sh`；确实需要旧模式时显式运行 `platformctl.py client`，或在 VM 配置中设置 `legacyClientOnly: true`，不再通过缺失宿主机 ready 文件推测部署模式。

`verify_vm_local.py` 是当前本地平台的双工作台验收脚本，会实际提交任务。其余采集与 KVM smoke 脚本在 `scripts/host-audit/`、`scripts/vm-smoke/`。本次提交保存源码与精简验收记录，不包含运行这些流程所需的大镜像、SDK 归档或现场凭据。

完整操作及验收范围见 [Ubuntu VM 本地平台说明](../../docs/Ubuntu_VM_Local_Platform_Demo_20261210.md)。新机器上的完整安装仍需另行验收。
