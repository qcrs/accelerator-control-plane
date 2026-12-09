# V3 终端操作

客户端和服务端都运行 `./start-demo.sh`，打开同一个工作台。当前同机模拟环境中，两个窗口读取同一控制面的运行记录和同一结果目录；不是一个窗口操作、另一个窗口只能看日志。默认中文，CLI 容器继续保持无设备、无 SDK、无 Docker Socket。

启动后：↑↓ 选择上方应用，←→ 选择设备，P 切换规模。Enter 打开运行说明，核对设备、实际规模、批数及是否需要排队；只有按 Y 才提交一次。Esc 返回修改，连续回车不会重复创建任务。取消已有运行也需要 C 后按 Y 确认。

`./start-demo.sh standalone` 使用同一个工作台走直接 TCP 执行模式。`DEMO_CONFIG` 指定配置，`DEMO_KUBECONFIG` 指定受限 kubeconfig；默认使用本轮配置。原 client/server/observer 参数兼容为统一工作台。底层独立 Direct 只读观察命令 `demo.sh observe` 保留作高级诊断，不是日常运行必需的第二套界面。

页面是 1 工作台、2 运行记录、3 详细日志、4 设备、5 结果。主页没有任务侧栏：上方选择下一次要运行的应用，下方集中展示当前运行、真实进度、排队原因、校验结果、输出位置和服务端执行摘要。默认 Demo 为大任务，Smoke 可用于快速体验；API 不人为延长。

执行流程默认只显示一行真实状态；D 展开或收起具体证据。主页不显示原始日志或完整调度对象。

2 运行记录用来切换已提交或历史运行，不是再次选择计算应用；Enter 打开所选运行，R 恢复产物采集。只改变上方待提交的应用不会清空当前结果。Q 关闭窗口不删除已提交任务。

Logs 按当前选择追踪应用 Pod UID、Runtime 时间窗口、Controller 或调度事件。S 切换来源，F 跟随/暂停，↑↓ 滚动，/ 筛选，+/- tail，E 导出。Runtime 无任务身份 handshake，显示 aggregate 范围；Observer 的日志历史与本窗口增量分列，Direct 账本为 N/A。

普通 TTY、Docker TTY、中英文 `--lang zh|en|both` 和 `--plain` 均可使用；窄屏折叠任务菜单。实际地址、三窗口隔离、两模式、YAML 提交及产物说明见 [DEMO_RUNBOOK.md](DEMO_RUNBOOK.md)，验收记录见 [DEMO_VALIDATION_REPORT.md](DEMO_VALIDATION_REPORT.md)。
