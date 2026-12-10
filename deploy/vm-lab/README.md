# Ubuntu VM 宿主机脚本

这里保存 VM 生命周期、准备和验收脚本的源码。运行状态、下载文件、密钥、固件变量和磁盘仍在仓库忽略的 `dist/ubuntu-client-vm-20261210/`，不会随 Git 提交。原 `dist/` 中的历史脚本留在本机以兼容之前的命令。

在项目根目录查看现有 VM，或进入其 Shell：

```bash
python3 deploy/vm-lab/vmctl.py status
python3 deploy/vm-lab/vmctl.py ssh
```

VM 已停止且具备本次进程的 KVM 权限时，可执行 `vmctl.py start`。本机已有 scoped KVM 授权流程；不要以 root 运行 QEMU。`prepare_vm.py` 创建 40 GiB Ubuntu ARM64 测试盘及 cloud-init 配置，并使用 Ubuntu 签名清单校验下载；正在运行的 VM 会拒绝重新准备。它依赖 `scripts/vm-smoke/prepare.py` 提供的目录内 QEMU 文件。

`setup_client.py`、`validate_vm.py`、`platformctl.py` 和 `verify_platform_workbenches.py` 保留早期“VM 仅作客户端”的准备及验收流程。当前“VM 本地控制面”入口为 `deploy/vm-local/hostctl.py` 和 `start-vm-demo.sh`，只复用这里的 SSH、VM 状态及结果同步辅助函数。

`verify_vm_local.py` 是当前本地平台的双工作台验收脚本，会实际提交任务。其余采集与 KVM smoke 脚本在 `scripts/host-audit/`、`scripts/vm-smoke/`。本次提交保存源码与精简验收记录，不包含运行这些流程所需的大镜像、SDK 归档或现场凭据。

完整操作及验收范围见 [Ubuntu VM 本地平台说明](../../docs/Ubuntu_VM_Local_Platform_Demo_20261210.md)。新机器上的完整安装仍需另行验收。
