# 统一工作台与误提交修复

本次根据用户反馈调整默认入口，不修改业务计算、Runtime、控制器或调度算法。客户端和服务端都用 `./start-demo.sh`，原 client/server/observer 脚本参数兼容为同一个工作台；高级 Direct 只读诊断仍保留。

查到 CoreX 连续提交了一批相同图像任务，单卡上有任务执行，其他任务真实 Pending；调度演示要求初始空闲，因此返回 `fresh idle corex`。旧界面没有明确确认、排队提示和角色说明，容易反复提交。用户明确要求清理后，按 UID 取消了当时仍活动的 13 个任务，历史结果文件保留。`cleanup-requests.json` 和 `after-cleanup.json` 保存请求与实际 0 会话/0 预留/可用 1 的观察。

默认页现在没有任务侧栏和原始日志。Enter 显示实际设备、规模、批数及排队说明，Y 才提交一次；取消也要求明确确认。流程默认收成一行，D 展开细节；2 查看已有运行，3 按需查看详细日志。运行中不显示无意义的退出码 Unknown，完成后显示真实退出码、数值状态与文件地址。

`verify_shared_console.py` 用两个普通 PTY 实际启动同一个工作台，验证连续 8 次 Enter 不产生 Workload，Y 后只生成 1 个真实 MLU Transformer Demo 运行。两边追踪同一个 UID、显示同一份结果，独立数值校验 PASS：`demo-1209120324-mlu-8f15dd`，UID `5441be34-9895-45fb-bf7e-2888f3676010`。详见 `shared-console-summary.json`，原始终端记录和阶段快照保存在本目录。

最终默认镜像为 `accelerator-demo-cli:demo-v3-unified-20261209`，已更新两个现行本机配置。`presentation-source-identity.json` 核对最终镜像与宿主机源码哈希，并用同一真实结果复核 132×42、80×24 的展示及持久化同步事件。最终宿主机和隔离 CLI 容器均通过 92 项软件测试；此记录不会把先前版本的 PTY 或硬件执行冒充为不同代码版本的新计算。

本次仍为同机隔离 TCP 模拟两端，共用控制面及映射结果目录；未增加第二套控制面，也未宣称已完成跨物理主机文件共享验证。测试后无活动演示 Workload，两 Runtime 会话为 0、cleanupErrors 为 0。旧窗口需要 Q 退出后重开才能使用新镜像。
