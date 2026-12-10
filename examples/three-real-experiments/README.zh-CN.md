# 三组真机实验

三条脚本各自独立运行，验证 CoreX Runtime、MLU Runtime 和 Accelerator Control Plane。实验使用当前 K3s 中实际运行的 GPU/NPU Server Pod；Docker Client 没有设备映射，通过 TCP 访问 Pod，数值结果和服务端日志来自真实 Kernel 执行。

```bash
./examples/three-real-experiments/01_corex_remote.sh
./examples/three-real-experiments/02_mlu_remote.sh
./examples/three-real-experiments/03_platform_e2e.sh --driver corex
```

CoreX 和 MLU Runtime 实验先核对 Server Pod 的设备挂载、镜像和 Endpoint 的健康/Session/Claim 状态，再启动没有设备映射的 Docker Client，经 Kubernetes `port-forward` 访问 Server Pod。CoreX 用真实数据连接验证 Session；MLU 调用 Runtime `connect` 和设备枚举后保持真实 Context。活动 Session 出现时，平台应将 Endpoint 标为不可分配；断开后等待新鲜观察恢复，再运行数值 Kernel。CoreX 执行 `driver_add`，MLU 执行 BANG `vector_add`；两者都检查数值 PASS 行、退出码、镜像摘要、Server 侧真实 Session/清理日志和资源回收。MLU 只验证远程链路，不比较加载模式。MLU Session 探针从 `MLU_REMOTE_RUNTIME_ROOT` 指定的源码工作区编译，默认读取 `/home/lvtong/mlu-remote-runtime`。

平台实验在单卡 K3s 中创建独立 Namespace，提交两个 `Auto` Workload。它先确认节点未向 Kubernetes 公布本地 GPU/NPU、远端 Endpoint 可占用；Workload A 取得独占 Claim 并运行时，Workload B 应保持等待且没有 Pod。A 释放后 B 执行。脚本检查 `selectedMode=Remote`、RuntimePlan 环境变量、镜像摘要、两次数值日志、退出码、执行窗口、Lease/Claim 释放和 Endpoint 再次可分配。可用 `--driver mlu` 单独验证 MLU 控制链路。

平台默认使用 `dist/k3s-correctness-20261119-v2/` 校验当前控制器和 Server 镜像。如果集群已更新，先准备匹配当前镜像的 Bundle，再传入 `--bundle /path/to/bundle`。脚本不安装镜像、不重部署或缩放 Server，也不修改现有 Workload。

运行结束后，每个证据目录包含 `console.log`、`REPORT_SUMMARY.txt` 和可直接用于报告的 `REPORT_SUMMARY.png`，以及 Workload/Pod/Lease/Endpoint JSON、客户端计算日志、服务端 Session 日志和清理记录。任何断言失败都会返回非零状态并保存失败原因，不生成 PASS 摘要。

若目标目录已存在，可指定一个全新的目录：

```bash
./examples/three-real-experiments/03_platform_e2e.sh \
  --evidence dist/three-real-experiments/platform-corex-demo
```
