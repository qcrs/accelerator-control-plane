# Ubuntu VM 本地平台验收摘要

本目录只保存小型 JSON 摘要。虚拟磁盘、容器镜像、SDK 归档、CPU 参考数据、终端原始日志及访问凭据保留在本地，不随 Git 提交。

- `sdk-validation-summary.json`：两种 SDK 的无卡编译、两项业务数值校验、VM KVM 状态，以及宿主机服务与驱动保持一致的核验。
- `source-task-validation.json`：只编译所选应用、生成运行镜像、按快照提交、远端计算、程序摘要匹配及租约释放的实测记录。
- `source-bundle-verification.json`：含源码任务入口的离线包大小、SHA256、包内文件核验及凭据排除结果。此记录不是目标新机器的安装验收。

当前拓扑为同一物理宿主机上的 Ubuntu ARM64 KVM VM，本地运行 K3s、Controller、平台工作台及任务 Pod，宿主机两张卡通过原有 Runtime 提供 TCP 计算。它没有验收物理跨机部署或 PCI 整卡直通，也没有解决宿主机 SMMU 配置问题。

当前工作：把“源码编译 → 业务镜像 → 平台调度 → 远端实体卡计算 → 日志 / 数值校验 / 资源回收”这条链路做实并保存。已接入的源码任务是 image、kmeans、transformer；完整厂商 SDK、任意源码自动接入、干净机器重装和整卡直通仍属于后续范围。

操作入口见 [部署说明](../../Ubuntu_VM_Local_Platform_Demo_20261210.md)。
