# V4 终端操作

在宿主机分别运行 `bash start-vm-demo.sh client` 和 `bash start-vm-demo.sh server`。Client 经 SSH 在无卡 VM 内执行，Server 在持卡端本机执行。页首显示真实主机、执行入口和设备节点数。进入 VM 后也可以直接运行 `bash deploy/vm-local/platform.sh`，不需要宿主机终端代开。

| 角色 | 页面 |
| --- | --- |
| Client | 1 主页 Home、2 日志 Logs、3 任务 Jobs、4 环境 Environment |
| Server | 1 主页 Home、2 日志 Logs、3 环境 Environment |

Home 中 ←→ 切换后端；Client 的 ↑↓ 选择下一次运行的应用，P 选择规模，M 选择 Managed/Standalone。Enter 查看说明，Y 提交一次，Esc 返回。页面将下一次提交配置与当前 Run ID 分开，切换应用不会替换当前结果。D 在空间允许时展开阶段证据。每次源码任务重新编译和计算；镜像是否复用显示真实 Built/Reused 结果。API 探针明示为 Prebuilt。

主页流程来自本次编译事件、Workload/Pod/Lease、应用同步与独立校验。未捕获的阶段显示 Not observed；Pod Succeeded 不表示数值验证 PASS。宽屏同时显示资源与结果，窄屏保留阶段及结果路径。

Logs 中显示所有可选分类：

| Client | Server |
| --- | --- |
| Build 编译 | Observation 观察 |
| Platform 平台 | Session 会话 |
| Application 应用 | Execution 执行 |
| Runtime 运行时 | Cleanup 回收 |

S 循环切换分类；R 切 Key/Raw；L 循环切换 ZH/EN/BI。这三个选择相互独立，Raw 保持真实原文。F 跟随/暂停，↑↓ 滚动，`/` 筛选，`+/-` 调整读取行数，E 导出本窗口的原文、关键日志和来源。←→ 切后端会恢复各自的任务、日志分类、视图和滚动位置。

Application 按 Workload/Pod UID 读取。Client Runtime 没有配置远端原生日志访问时明确显示不可用。Server 的计数和原生日志属于服务实例与本次观察窗口；Launch Accepted 与 Sync Completed 分开，不声称已关联到某一个 Workload。

Jobs 只显示活动 Demo、每后端最近结果及保留场景组；通用自定义业务不自动清理。↑↓ 选择已有任务，Enter 回主页，C 后 Y 取消指定 UID，R 恢复尚未完成的产物采集。Environment 显示当前执行系统和配置地址，可 ↑↓ 滚动。

Q 退出界面，已经提交的 Managed 任务继续执行。重新打开会恢复活动任务；旧完成记录放在最近结果区，不自动当成本次新运行。启动工作台、新源码任务和任务完成都会检查保留规则，等待 Lease/Claim、Collector 和导出结束后才清理。正式验收须显式 archive，与日常 Demo 分开。

启动 VM、启动服务、CLI 测试与配置见 [V4 现场手册](docs/V4_RUNTIME_GUIDE.zh-CN.md)，验证范围见 [V4 实测报告](docs/v4-validation.zh-CN.md)。
