# 无卡 KVM smoke 脚本

保存最初三台无设备测试 VM 的准备、网络与 KVM 验收源码。下载的 QEMU、内核、initramfs、启动配置和运行日志保存在 `dist/vm-safe-smoke-20261210/`，源码目录不保存这些产物。

`prepare.py` 将 Ubuntu QEMU 包下载、校验并解压到测试目录，不向宿主机安装软件包。`run_smoke.py` 启动无实体卡、无宿主机文件系统挂载的测试进程；`run_scoped_kvm.py` 使用当前进程的 KVM 权限；`kvm_wait.py` 保留早期等待授权及 ioctl 诊断流程。

历史软件模拟与 Ubuntu 5.15 KVM 验收均已完成。KVM 使用的内核和模块需按现场 `boot-config.json` 匹配；默认下载路径不是历史内核的固定版本。当前日常业务演示使用独立的 Ubuntu VM，见 [本地平台说明](../../docs/Ubuntu_VM_Local_Platform_Demo_20261210.md)。
