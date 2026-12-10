# Ubuntu VM 平台双窗口演示

> 此文记录早期“VM 仅运行客户端”的部署。当前已改为 VM 本地 K3s、Controller、镜像构建和任务 Pod，使用 [当前完整部署与操作说明](Ubuntu_VM_Local_Platform_Demo_20261210.md)。

这套部署让 Ubuntu 22.04 VM 运行现有平台工作台，经 K3s API 提交 `AcceleratorWorkload`，由现有 Controller 完成选择、Lease、Runtime 注入和资源回收。两个原生 Runtime 和 CoreX MR-V100 / MLU370-S4 实体卡仍在宿主机。当前 VM 是平台操作客户端；计算 Pod 由宿主机现有 K3s 节点执行，VM 没有加入为计算节点。这是同一物理宿主机上的 VM 隔离演示。

本次任务使用独立命名空间 `accelerator-vm-demo`，复用原有镜像和控制面，不修改原 `accelerator-demo-v3` 任务。VM 只接收该演示命名空间的操作凭据与必要的只读平台权限。K3s API 通过 VM NAT 网关访问，保留 CA 校验并使用宿主机原证书的服务器名；没有禁用 TLS 校验或新开宿主机监听端口。

## 打开两个终端

两个终端都先进入宿主机上的项目目录。

终端 A：脚本直接登录 VM，打开平台工作台，无需另外运行 `vmctl.py ssh`。

```bash
cd /home/lvtong/vGPU/vGPU/accelerator-control-plane
./start-vm-demo.sh client
```

终端 B：在宿主机打开同一平台工作台，连接相同命名空间，自动同步 VM 导出的结果。

```bash
cd /home/lvtong/vGPU/vGPU/accelerator-control-plane
./start-vm-demo.sh server
```

终端 A 顶部主机名为 `accelerator-client-vm`；终端 B 为 `server310p`。两端均应显示 Managed、Controller 正常，以及 CoreX / MLU 两类设备。

## 提交和观察任务

1. 终端 B 按 `2` 打开运行记录，查看任务状态和 Lease。
2. 终端 A 用上下键选择聚类分析、Transformer、图像检测或 API 校验，用左右键选择 CoreX / MLU。
3. 首次可用 `P` 将规模切到 Smoke 或 Medium。初始 Demo 是较大的真实计算任务；API 使用 Smoke。
4. 在终端 A 按 Enter 查看运行说明，再按 `Y` 提交一次受管任务。
5. 终端 B 的运行记录会出现同一个 run ID。上下选择该记录，Enter 打开，`D` 展开执行流程，`3` 查看详细日志，`S` 切换日志来源。
6. 执行结束后检查任务 Succeeded、数值校验 PASS、资源 Released。`5` 查看结果记录。终端 B 的结果由 VM 单向同步，约每 3 秒一次；导出和校验可能晚于 Pod 执行结束。
7. 换另一张卡提交下一条任务。在终端 B 再按 `2` 选择新记录；工作台会保留当前选中的任务，不自动覆盖已有结果。

调度演示可在应用列表选择“调度演示”，选择后端，Enter 后 Y。它提交真实的计算任务 A 和等待任务 B，观察同一后端的排队与自动接续。两张异构卡对应不同兼容后端，不作为一个可互换的同类双卡池。此入口执行真实 Demo 规模，不使用人为等待来伪造计算。

`Q` 退出工作台，不停止 VM、Controller、Runtime 或已提交的受管任务。重新打开后可从运行记录继续查看。窗口 B 用于观察；建议在窗口 A 提交任务。

## 部署文件与证据

- 入口：`start-vm-demo.sh`。
- VM 工作台：`/home/ubuntu/accelerator-platform/platform.sh`。
- 本次部署、RBAC 清单、预检与验收：`dist/ubuntu-client-vm-20261210/platform/`。
- VM 结果：`/home/ubuntu/accelerator-platform/results/<run-id>/`。
- 宿主机结果镜像：`dist/ubuntu-client-vm-20261210/platform/results-host/<run-id>/`。
- 验收汇总：`dist/ubuntu-client-vm-20261210/platform/validation-summary.json`。

命令行入口也使用同一平台与任务实现。例如：

```bash
./start-vm-demo.sh client run image --backend mlu --mode managed --size medium --verification job
./start-vm-demo.sh client jobs
./start-vm-demo.sh server monitor all --source platform --once --plain
```

Runtime Kernel/Session 日志是后端汇总窗口；本次任务的严格关联依据为 Workload UID、Pod UID、Lease owner 与任务产物。只有平台调度、数值校验和资源回收均有实际证据时才报告通过。
