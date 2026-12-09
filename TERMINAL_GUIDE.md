# V3 终端操作

从仓库根目录运行 `./demo.sh` 打开 Client；持卡宿主机运行 `./demo.sh observe all --source direct`。两者是同一个 TerminalApp，角色与 Managed/Standalone 执行方式独立。

Client 的页面是 Home、Jobs、Logs、Resources、Results（1–5）；Observer 是 Home、Logs、Resources（1–3）。H 帮助、Q 退出；↑↓ 选择、←→ 后端、M 模式、P 档位、Enter 提交。默认 Demo 使用实测规模，API 正常执行 Smoke。

首页突出实际平台流程、真实批次进度、数值结果与可访问输出路径；只选另一个待提交任务会保留当前运行结果。Jobs 可选择本 namespace 当前及历史任务，C 取消选中 UID，R 恢复产物采集。关闭终端不删除任务。

Logs 按当前选择追踪应用 Pod UID、Runtime 时间窗口、Controller 或调度事件。S 切换来源，F 跟随/暂停，↑↓ 滚动，/ 筛选，+/- tail，E 导出。Runtime 无任务身份 handshake，显示 aggregate 范围；Observer 的日志历史与本窗口增量分列，Direct 账本为 N/A。

普通 TTY、Docker TTY、中英文 `--lang zh|en|both` 和 `--plain` 均可使用；窄屏折叠任务菜单。实际地址、三窗口隔离、两模式、YAML 提交及产物说明见 [DEMO_RUNBOOK.md](DEMO_RUNBOOK.md)，验收记录见 [DEMO_VALIDATION_REPORT.md](DEMO_VALIDATION_REPORT.md)。
