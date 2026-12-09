# V3 实际验收证据

`acceptance-index.json` 是根目录 V3 报告的输入，所有条目指向本轮真实运行。`baseline.json` 记录三个仓库的实际 HEAD/远端 HEAD、原有工作树、SDK/Driver 与工具版本；两个 Runtime 的原有修改继续复用，本轮未另行扩展 Runtime API。

- 原档位矩阵：CoreX `final-matrix/` 中对应 30 组；MLU `final-matrix-mlu-2g-complete/` 为同配置 29 组加完整 Smoke 重跑。原始 29/30 扫描及失败均保留。
- Demo：`demo-corex-summary.json` 与 `demo-mlu-2g-summary.json`，共 12 组。每批产物和独立数值检查在对应 `results/<run-id>/artifacts/batches/`。
- `calibration.json`：逐批 compute_started 到同步完成的原始区间与求和，包含必要 RPC/读回及程序内检查，排除排队、上传、启动和事后独立校验。区间和不代表连续设备占用。CoreX 部分任务未达到 30 秒体验目标，无人为等待补足。
- `complete-competition/`：CoreX 与 MLU 两次完整 A/B 竞争。CoreX 恢复脚本沿用实际仍在执行的 A，并真实提交 B，未重写原失败。MLU 通过最终公开 `test scheduling-demo` 入口完成。
- `heterogeneous-live/`、`occupation-release/`、`custom-jobs-verified/`、`terminal-cancel/`、`recovery-cli/`：真实异构重叠、外部占用、无 DEMO_EVENT 通用任务、双 Client 退出/恢复/取消、CLI 重新采集。
- `terminals/release/`：最终镜像和同版本宿主机 CLI 的三个真实 PTY，ANSI 原文、timing 与宽窄页面。`terminal-cancel/` 保存真实提交和取消过程；`final-layout/` 是实际结果与实时资源通过相同 TerminalApp 生成的 80×24 快照。
- `independent-docker-verified/`：逐卡停止原空闲 K3s Runtime、启动独立 Docker Server、真实 Medium 计算、Direct 无 kubeconfig 观察、停止自建服务并恢复 K3s。未在一张卡上叠加独占 Server。
- `final-state/`：最终新鲜 Endpoint、HTTP、原生工具、全命名空间 Workload/Lease/Claim 与服务快照。完成任务及输出 PVC 保留，活跃任务和占用已归零。

失败证据包括 1 GiB MLU 会话预算拒绝、短 Smoke 漏采活跃帧、首次自定义 CoreX 缺少 netns 环境、PodInitializing 日志读取、取消列表刷新竞争和旧汇总数组导致 Results 退出。均按实际原因修复后重新执行；未把退出码、数值验证、观测或回收混成同一状态。原型矩阵在镜像更新前主动中断，未计入最终通过数。`release-initial/` 为发现旧汇总兼容问题时的真实失败 PTY，后续最终版本另存 `release/`。

本轮是单台 ARM64 持卡主机上的 **Same-host isolated TCP**，多窗口和无卡容器模拟两端。真实跨物理主机、匹配 Device Plugin 的 LocalOnly、任意框架、完整模型和性能基准不在已通过范围。配置和启动使用相对工作目录；证据中的绝对地址是当时主机身份与结果路径，不作为迁移后启动目录。凭据不进入交付归档。
