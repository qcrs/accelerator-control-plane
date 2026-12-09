# 演示操作手册 / Demo runbook

## 拓扑和准备边界

当前展示入口为 [全屏终端工作台](TERMINAL_GUIDE.md)：`./demo.sh` 打开客户端，持卡节点运行 `./demo.sh observe ...`。主页直接选卡与任务，平台占用/等待/释放同时可见；第 2 页本机日志，第 3 页远端入口；以下验收主线仍可使用普通命令执行。

本轮实际拓扑是单台 ARM64 主机 `server310p`，CoreX 和 MLU 各使用其真实设备。多个终端窗口模拟角色；无卡业务 Docker/Pod 与持卡 Runtime 是不同进程、不同容器，通过真实 TCP Remote Runtime 计算。禁止把这些窗口称为多台物理服务器。

正式演示不下载、不编译。先检查生成的镜像清单、离线归档 SHA256、源码/二进制、输入和 CPU reference 哈希。实际版本/数值以验收报告和 run manifest 为准。既有 Controller 保持原部署和 leader election；两个 replicas 仍是同一个控制面。

```bash
cd accelerator-control-plane
./demo.sh preflight --plain
./demo.sh start
./demo.sh
```

用两个普通终端分别打开客户端与观察端即可；下表列出可选角色。`windows` 仅打印普通终端启动指引。原先 tmux 记录作为历史验收证据保留。

| 终端 | 在哪里运行 | 命令 | 真实来源 |
|---|---|---|---|
| A | 客户端宿主机，本轮与 server 同机 | `./demo.sh interactive` | CLI 提交、真实应用日志、数值验证、Workload/Lease/Pod |
| B-CoreX | 实际持卡宿主机 | `./demo.sh observe corex --source direct` | Observation、宿主机 ixsmi、已授权只读 Runtime 日志文件 |
| B-MLU | 实际持卡宿主机 | `./demo.sh observe mlu --source direct` | Observation、cnmon、同一日志机制 |
| C | 控制端 | `./demo.sh monitor` | Kubernetes 真实 Endpoint、Pod、Lease、Workload、Events |

Direct 模式本身不访问 Kubernetes。共用 K3s server 的日志由宿主机 `kubectl logs --follow` 只读采集后交给同一 CLI，不创建远端 Agent；独立 Docker server 使用对应 Docker logs。原生工具/日志不可访问时标 Unknown，不能补造状态。

本机已配置的入口如下，均绑定 loopback，不代表另一物理主机。集群内实际地址由 Endpoint 和 Lease 读取，保留 CoreX StatefulSet DNS 与 MLU Service。

| 后端 | Standalone 客户端 TCP 入口 | Direct Observation | 实际转发 |
|---|---|---|---|
| CoreX | `127.0.0.1:61051` | `http://127.0.0.1:61052/v1/observation` | CoreX Service `50051/50052` |
| MLU | `127.0.0.1:62051` | `http://127.0.0.1:62052/v1/observation` | MLU Service `50051/50052` |

独立 Docker 维护验收另用 CoreX `63051/63052`、MLU `64051/64052`，结束后恢复上述 K3s 转发。配置文件路径是 `bin/demo/config.local.json`；日志源路径和本轮转发进程 ID 由脚本写入，换主机后应重新生成。

## 1. 独立检测 / Independent inspection

终端 A：

```bash
./demo.sh inspect local
./demo.sh inspect remote --backend corex --source platform
./demo.sh inspect remote --backend mlu --source direct
./demo.sh inspect platform
./demo.sh devices --plain
```

统一设备列表的第一行是当前视图的总容量、总可用、预留与会话数；下面每行是一个 Endpoint。当前 CoreX 与 MLU 各一个注册设备，空闲时各可用 1、合计可用 2；开更多窗口不会增加容量。型号/设备 ID 是注册声明，实际厂商工具另显示原生事实。`interactive` 可输入 `use corex`、`use mlu` 或 `use both`，再运行 `run api` 或 `run kmeans --size medium`，Managed 依旧通过统一控制面分配。

解释三个不同事实：宿主机安装了设备；普通客户端容器没有设备/SDK、真正 Native probe 失败；Kubernetes Node 没有匹配 Device Plugin 可分配资源，Auto 因而选择 Remote。不能用被 shim 拦截的远程设备枚举作本地 Native 正例。

终端 B：保持 Observer 打开。Native launch accepted 与 sync completed 分开显示；事件计数范围从对应日志源开始，不宣称服务器历史总量。Direct 的 Reserved/Available 为 N/A，不从 Session=0 推导平台可分配。

## 2. Standalone 原生对照与真实远程计算

Native 基线已在完整矩阵预验收。现场 `inspect local` 可重新看到清除远程绑定后的 Native 正例；业务容器每次重新执行 Native 负例并保存真实失败原因。

终端 A 执行：

```bash
./demo.sh run api --backend both --mode standalone
./demo.sh run transformer --backend corex --mode standalone --size medium
./demo.sh run kmeans --backend mlu --mode standalone --size medium
```

记录打印的 run ID。`logs file results/<id>/stdout.log --follow` 查看真实 Prefill/Decode/聚类阶段。终端 B 观察 Session 从 0 到实际活动值、module/launch/sync 和最终归零；两个后端独立执行，不是一个跨卡算法。短任务明确的两秒 Session Hold 发生在 Kernel 同步之后，不宣称是持续计算。

Standalone 不创建 Workload/Lease/Claim。若复用 K3s 中的 server，只是复用部署，计算请求不经过控制面调度。配置中的 loopback 转发是本机可信入口，不是跨物理主机地址。

## 3. Managed 业务链路

```bash
./demo.sh run api --backend both
./demo.sh run transformer --backend corex --size medium
./demo.sh run image --backend mlu --size large
./demo.sh run kmeans --backend both --size large
```

终端 C 展示 `selectedMode=Remote`、Workload phase、实际 Pod phase 和 Lease phase。A 的最终 PASS 要等应用 exit=0、独立数值通过、正确 UID、Released、无 Claim、完成后的新鲜观察和日志导出全部满足。Pod Running/Ready 不是计算通过。

实际产物：

- Transformer：`attention_head0.png`、`prefill.f32`、所有 `decode.f32` 输出、每层 `cache-L*-k/v.f32`、`stage_checks.csv`、`kv_cache_checks.csv`、形状和层日志。
- 图像：input/reference/difference/edges/mask/overlay PNG、`inspection_labeled.png`、`regions.csv`、`detection.json`；CPU 做连通域和渲染。
- K-Means：全量 `labels.i32`、`distances.f32`、`centroids.csv`、`cluster_counts.csv`、`convergence.csv/png`、抽样聚类图和异常候选 CSV。二维图不是计算输入规模；原始 N/D/K 写入 metrics。

图像可直接用系统查看器打开导出的 PNG。终结 worker 不再可 exec；collector 从本轮 PVC 只读导出，成功导出后才清理自身。

## 4. 竞争、外部占用与释放

```bash
./demo.sh test scheduling --backend both
```

这个序列真实执行 P01–P06：先看两个 Endpoint 和无本地匹配资源；两个异构持有任务有真实运行重叠；每个后端 A 已建立 Session 并完成小 Kernel 后才创建 B，B 的真实 Selected=False/Unschedulable、无 Pod 和唯一 Claim 被保存。A 退出后 B 才获配，两个结果均复核。

P05 另起无 Lease 的 Standalone 持有客户端。先等控制面真正出现 `UntrackedSessions`，再创建等待任务，确认已评估不可调度且无 Pod。外部客户端正常退出、Session 清零后，等待任务继续，最终核对 Lease Released、无 Claim、新鲜观察恢复。原始 Endpoint 状态可能省略整数零字段；这是现有 CRD 的 `omitempty` 编码，不是缺失的 Session 值。

Source logs 和实际状态快照在该 `acceptance-scheduling-*` 目录。持有测试始终注明 `Session Hold`，不是持续 GPU 计算演示。

## 5. 真正独立的 Docker server

仅在独占维护窗口执行，先检查所有 namespace 活跃 Workload/Lease 和 Claim。当前单卡上的 K3s Runtime 未停止前，不重复启动同后端 server。

自动维护窗口及恢复：

```bash
./demo.sh test standalone --backend both --allow-disruption
```

它保存原部署与 replicas，只停止目标后端 Runtime，启动只映射实际设备的 Docker server，用同一业务镜像执行 K-Means smoke，另在没有 kubeconfig/socket/设备的 CLI 容器中做 Direct Observer，确认清理后恢复原 K3s server。Controller 全程保留。维护期间旧转发和 Observer 可能显示 STALE，恢复后重新运行 B 窗口命令。

在没有控制面的独立持卡主机，先由设备所有者确认无现有 Runtime/原生作业，再执行：

```bash
./demo.sh start --mode standalone --backend mlu \
  --compute-port 64051 --observation-port 64052 \
  --confirm-device-free --out-config bin/demo/mlu-standalone.json
./demo.sh --config bin/demo/mlu-standalone.json inspect remote --backend mlu --source direct
./demo.sh --config bin/demo/mlu-standalone.json run kmeans --backend mlu --mode standalone
./demo.sh --config bin/demo/mlu-standalone.json stop --server mlu --confirm
```

这个独立启动入口不调用 K8s，不自动停掉任何共享服务。`--confirm-device-free` 是操作者对单卡部署前提的显式确认。安全停止要求真实 Session=0、无 cleanup error 和本轮 Docker 所有权；默认保留容器日志。

## 6. 日志与诊断 / Logs and diagnosis

| 现象 | 查看来源 |
|---|---|
| Pending/无 Pod | `describe workload`、`events`、C 的真实 Selected condition、Endpoint/Lease/Claim |
| 初始化/注入失败 | Pod conditions/initContainer statuses、Pod events、controller 日志 |
| Session 活跃但无计算证明 | 原始 server.log 中 native launch/sync；不能以连接成功判 PASS |
| 数值错误 | `stderr.log`、`stage_checks.csv`、`verification.json`、当前输入/reference manifest |
| 日志 EOF/403 | `logs ... --raw`、实际 Pod UID、原有 `scripts/diagnose-k3s-log-channel.py`；不自动改代理 |
| Direct Unknown | 核对实际观察地址、转发日志/进程及持卡主机 Runtime 日志；不连接计算口伪造探针 Session |
| Session/Claim 未清理 | 保存 after Snapshot、Lease/Claim、server cleanup 原文；结果不能 PASS |

Raw 日志不翻译、不篡改；双语解释附加在已知状态/事件旁。无法确认的错误保持原文及来源。`--level` 仅适用于真实 level 字段；当前 Runtime 没有该字段时使用 `--grep`。

## 7. 导出、结束和回滚

```bash
./demo.sh results <run-id> --export ./export
./demo.sh verify <run-id>
./demo.sh stop
# 已导出并通过复核，才按本轮 ID 清理：
./demo.sh stop --cleanup-run <run-id> --confirm
```

`q`/Ctrl-C 结束 Observer/Monitor 订阅，不删除任务。Managed 退出观察后可用 Workload/run ID 恢复查看；Standalone 的 Docker 客户端进程与观察进程是不同生命周期，取消应由宿主机针对具体 Docker 名称执行，保留退出和清理证据。

不执行全局 prune、namespace/CRD 删除、他人 server 停止或活跃 Lease 强制删除。镜像导入不重启 Controller。Runtime 升级前后的真实部署记录位于 `docs/evidence/demo-v2-20261209/runtime-upgrade/`；需要回滚时先核对空闲，再用其中原 image/replicas 通过现有部署脚本恢复，避免用旧完整对象覆盖新的 resourceVersion/status。

## 8. 跨物理主机时的差异

终端 B 必须登录实际持卡主机运行同一 CLI。计算和观察配置改为授权私网地址，分别确认 client/server 主机身份、Node UID 和实际连接来源；不能把 127.0.0.1 转发称为跨物理主机。当前没有第二台物理主机，报告只验收同机隔离 TCP；未来物理双机资格需要重新采集身份、路由和相同矩阵证据。

## 9. CLI 容器与权限

`demo/rbac.yaml` 提供 monitor/operator 分离的受限 ServiceAccount：monitor 只读；operator 额外仅能在演示 namespace 创建/删除 Workload、PVC、collector，以及 collector 所需 exec。部署升级/镜像导入权限由宿主机单独提供。凭据由运维提供，禁止把完整 kubeconfig/token 打进镜像或终端。

CLI Docker 使用只读受限 kubeconfig、只读配置、可写结果目录；本机 API 为 127.0.0.1 时可用 host networking。配置 `results=/results`，reference 默认随 CLI 镜像提供。没有 `/dev`、SDK、Docker socket 或 privileged。持卡主机的 native 工具在宿主机运行，不能把 CLI 容器里不可见的主机状态填成健康。

宿主机生成的 `serverLogFile` 是宿主机路径。CLI 容器未挂载该文件时，应在其专用配置中删除 `serverLogFile`/`runtimeLogPid`，让 Managed 的同一采集代码使用明确的平台日志来源；若用于 Direct，另将已授权日志只读挂载后改为容器内路径。不要把不可达宿主机路径冒充容器可读文件。

## 10. 提前完整验收

`test matrix --backend both` 执行 60 个 Native/Standalone/Managed 组合；`test scheduling` 和 `test standalone --allow-disruption` 分别补调度及真正独立部署。报告生成器拒绝缺行、失败或证据不完整的集合。详细执行矩阵、误差、图片、原始数据及失败保留范围见机器可读总结和验收报告。

离线交付位置：`dist/demo-v2-20261209/`。先在该目录执行 `sha256sum -c SHA256SUMS`，再按 `OFFLINE_README.txt` 解包。`images.json` 区分实际 manifest/config digest；`repositories.json` 保留三个 HEAD 和当前差异，基线工作树另存原始 evidence。恢复后的每次运行仍生成新证据，旧结果不冒充重放计算。受限 kubeconfig 不在交付包中。

当前 Docker 29 的 `docker image inspect .Id` 对这些镜像返回 manifest digest。最终 `images.json` 将其写为 `dockerImageID`，另从实际导出的 config 字节计算 `configDigest`，并保留 `descriptor`、`manifestDigest` 和真实 Pod `imageID` 对应关系。早期构建清单中名为 `configDigest` 的字段实际记录的是 Docker Image ID；原始文件保留，镜像身份以最终交付清单的明确字段为准。
