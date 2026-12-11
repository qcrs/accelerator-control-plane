# V4 当前环境启动与测试

本页用于当前 KVM 部署。主机名、目录和端口属于现场实例；迁移时通过 VM 配置与 `targets.local.json` 修改，平台源码无需替换 IP。完整开发要求见 [V4 规范](Accelerator_Platform_Refactor_V4.md)，实测与未验收项见 [验收报告](v4-validation.zh-CN.md)。

2026-12-11 维护交接：三台 VM 已正常关机，客户端池已排空，宿主机两个 Runtime 均为 0 副本。当前应先由管理员开启 BIOS `Support Smmu` 并重启，再执行下方只读检查；日常启动与恢复命令在维护完成后使用。实际状态以 [维护回执](bios-maintenance-preparation.json) 为准。

```bash
python3 deploy/vm-lab/maintenance.py --profile dist/vm-servers/maintenance.local.json check-after-reboot
```

该命令不会绑定或复位显卡，也不会启动 VM。显卡带卡启动及数值计算须在真实 IOMMU 分组和设备归属检查后单独验收。

## 1. 启动 VM 和客户端服务

在宿主机执行：

```bash
cd /home/lvtong/vGPU/vGPU/accelerator-control-plane
python3 deploy/vm-lab/vmctl.py status
python3 deploy/vm-lab/vmctl.py start
```

已经运行的 VM 不会重复启动。若当前用户尚不能访问 `/dev/kvm`，在有 sudo 权限的宿主机终端执行：

```bash
sudo -u lvtong -g kvm -- python3 deploy/vm-lab/vmctl.py start
```

VM 内两个服务通常随开机启动；需要手动启动或检查时：

```bash
python3 deploy/vm-lab/vmctl.py ssh sudo systemctl start accelerator-build-docker.service accelerator-vm-k3s.service
python3 deploy/vm-lab/vmctl.py ssh systemctl is-active accelerator-build-docker.service accelerator-vm-k3s.service
```

`vmctl.py` 使用所选 `vm-config.json` 中的 SSH 参数，无需在命令中写死 VM IP。可用 `ACCELERATOR_VM_CONFIG` 指定其他 VM 配置。

## 2. 打开两个界面

宿主机终端 A：

```bash
bash start-vm-demo.sh client
```

页首应为 `CLIENT`，主机为 `accelerator-client-vm`，入口为 `SSH display`，设备节点为 0。宿主机在显示 VM 终端；编译容器、K3s 和任务 Pod 都在 VM 内。

宿主机终端 B：

```bash
bash start-vm-demo.sh server
```

页首应为 `SERVER`，主机为 `server310p`，平台账本为 N/A。它直接观察本机服务与设备，不需要 VM API，也不显示 VM 任务或结果。

也可以进入 VM 后直接启动客户端：

```bash
python3 deploy/vm-lab/vmctl.py ssh
# 以下在 VM 内执行：
cd /home/ubuntu/accelerator-platform-local/source
bash deploy/vm-local/platform.sh
```

代码更新后请 Q 退出原界面并重新打开；已启动的 Python 进程不会自动换成新界面。Q 不取消已提交的 Managed 任务。

## 3. 页面与日志选项

Client 是 `1 Home / 2 Logs / 3 Jobs / 4 Environment`；Server 是 `1 Home / 2 Logs / 3 Environment`。在 Logs 页，所有分类直接列在上方：

- Client：Build、Platform、Application、Runtime。
- Server：Observation、Session、Execution、Cleanup。
- S 切分类，R 切 Key/Raw，L 切 ZH/EN/BI；F 跟随，↑↓ 滚动，`/` 过滤，E 导出。语言、分类、Key/Raw 分开选择。

Home 中 ←→ 切后端，Client 的 ↑↓ 选应用，P 切规模，M 切模式，Enter 查看说明，Y 提交。默认 Demo，快速测试可按一次 P 切到 Smoke。上方是下一次运行配置，下方是当前 Run ID 的真实流程。宽屏会同时显示资源和结果。

选择“调度演示”时，主页固定显示本轮 Scene ID 和 A/B/C 三个成员，不再只跟随 A。顶部“运行 / 排队”显示当前任务数量；成员行分别显示真实准备/编译、等待评估、Pending、运行、导出/校验和数值 PASS。只有控制器已对当前 generation 作出 Unschedulable 决定且 B 无 Pod/Allocation 时，才显示 B 已实际排队。A 的 UID 对应 Lease 已 Released、B 的实际 worker 已启动后，会立即显示接续时间，不必等整轮结束。观测时间持续更新；连接中断时显示 STALE。

第一轮显示整轮 PASS 后，再次 Enter → Y 会创建全新的 Scene ID，重新编译并运行。A 结束时 B 仍可能在运行，需看三成员及整轮结果。`3 Jobs` 可选择场景或单个成员查看日志；在准备或运行期间退出、重开客户端，会恢复活动场景。

## 4. CLI 真计算测试

以下从宿主机执行，命令实际经 SSH 在 VM 内运行：

```bash
# 两后端先确定兼容目标，再各自重新编译、Managed 调度和独立数值验证。
bash start-vm-demo.sh client run-source image --backend both --size smoke

# 单后端直接 TCP 模式；要求目标空闲，不创建平台 Lease。
bash start-vm-demo.sh client run-source image --backend mlu --mode standalone --size smoke

# 真实 A/B 竞争，另一个健康后端运行 C；先真实编译 A/B/C 再开始竞争。
bash start-vm-demo.sh client test scheduling-demo --backend both

# 优先让 MLU 承担 A/B 竞争，CoreX 承担 C（工作台会传入所选后端）。
bash start-vm-demo.sh client test scheduling-demo --backend both --primary-backend mlu

# 通用已交付 API 探针，明示 Prebuilt。
bash start-vm-demo.sh client run api --backend corex --verification job

# 客户端自己的任务列表与部署状态。
bash start-vm-demo.sh client jobs
bash start-vm-demo.sh client status

# 持卡端直接读取实际健康/Session；非 TTY 可用于脚本。
bash start-vm-demo.sh server observe all --source direct --once --plain
```

源码任务应出现 `Run ID`、`target_preselected`、`compile_started`、实际 `compiler_command`、`compile_completed`、`image_prepared`、`containerd_ready`，之后才提交 Workload。编译每次执行；运行资产内容匹配时镜像与 containerd 可以显示 Reused。编译失败会停止，不回退到旧程序。MLU 使用 cncc 的固定中间文件名选项，避免随机临时名称改变二进制身份；编译成功后删除中间文件，保留实际命令和诊断。

成功应同时看到 `Numerical verification: PASS`、实际检查元素数和本任务资源释放。`image/smoke` 为 64×64，检查 24,580 个元素；Pod Succeeded 本身不作为正确性结论。Demo 场景的实际规模与批数写入 request、plan、batches；编译、数据传输、设备计算与 CPU 校验分别记录，不承诺性能。

## 5. 结果与清理

VM `source/results/` 是日常结果唯一目录，每个 Run ID 包含 Build、Platform、Application、实际输出及校验。默认保留所有活动 Demo 和各后端最近一份完成结果；A/B/C 作为一组保留。正式验收位于 VM 安装根目录的 `archives/`，部分较大的历史证据经校验转存宿主机 `dist/ubuntu-client-vm-20261210/local-platform/archives/v4/`，不在日常 Jobs 中。通用自定义业务不自动删除。

启动工作台、新源码任务和任务结束都会执行清理。先确认真实终态、Workload UID、自己的 Lease/Claim、Collector 退出和导出完成，再删除旧 Workload、Pod、PVC、结果目录和无引用的临时内容镜像。不会全局 prune，不删除 SDK、运行 Base、驱动或 VM 磁盘。

```bash
# 查看当前计划。
bash start-vm-demo.sh client clean --dry-run
# 立即执行同一套保留规则。
bash start-vm-demo.sh client clean --execute
# 正式归档指定已完成 Run ID；指定 scene ID 会包含全部成员。
bash start-vm-demo.sh client archive <run-id-or-scene-id>
# 在 VM 内按需导出最近结果；场景会完整打包。
bash start-vm-demo.sh client export-latest --destination /home/ubuntu/latest-demo.tar.gz
```

`results/latest-index.json` 是从实际结果与资源导出的活动/最近索引，`.last-clean.json` 记录清理明细。旧的两处宿主机 `results-host` 已迁移清理；默认入口不会持续同步历史。

## 6. 持卡服务与改址

现有 Runtime 是宿主机 K3s 中的 `statefulset/corex-remote-server` 和 `deployment/mlu-remote-server`。检查：

```bash
kubectl get statefulset/corex-remote-server deployment/mlu-remote-server -n accelerator-system
```

如果这两个已安装的服务被缩容为 0，可恢复到原单副本配置：

```bash
kubectl scale statefulset/corex-remote-server -n accelerator-system --replicas=1
kubectl scale deployment/mlu-remote-server -n accelerator-system --replicas=1
kubectl rollout status statefulset/corex-remote-server -n accelerator-system
kubectl rollout status deployment/mlu-remote-server -n accelerator-system
```

当前 KVM NAT 通过现场专用端口转发访问服务；Runtime Pod 重启后需重新连接其转发，不能把旧转发 PID 作为健康依据。跨机器部署改为客户端可直接访问的服务器地址，转发不属于平台依赖。安装驱动、替换服务镜像和跨物理机验证另见 [部署手册](../deploy/vm-local/README.md)；Server Console 只是观察入口。

上述演示验收时，宿主机旧 `accelerator-manager` 已排空并缩为 0，保留配置和历史；VM 内的两个控制器副本承担分配，两种宿主机 Runtime 各运行一个服务实例。当前已为 BIOS 维护停止三台 VM 和两个 Runtime。恢复演示或切换控制面前应先核对维护回执，避免两个独立 Lease 账本同时分配同一张卡。

在 VM 中修改安装根目录 `targets.local.json` 后应用：

```bash
bash deploy/vm-local/platform.sh configure --check
bash deploy/vm-local/platform.sh configure --apply
```

活动 Lease 使用的 Endpoint 不允许直接改址；先完成任务或排空。迁移、排空、卸载、重新安装均使用同一部署手册的现有入口。
