# 三页演示终端 / Three-page demo console

```bash
./demo.sh
```

只需在主页选择**卡和任务**，按 Enter 启动。规模和模式已经设好，不再进入配置向导。

![主页](docs/evidence/simple-terminal-20261209/home.png)

| 页面 | 操作 |
|---|---|
| `1` 主页 | 左右换卡，上下选择演示，Enter 启动；右侧直接看可用、占用、等待和释放 |
| `2` 本机日志 | 当前任务的本机日志；上下滚动，F 跟随末尾。业务输出由本机采集，任务完成后显示完整 stdout |
| `3` 远端说明 | 所选卡的节点地址、SSH、远端观察端和 Docker 启动命令 |

`Esc` 返回主页，`Q` 退出界面。当前任务仍在后台运行。Monitor 是只读入口。

## 默认的“平台占用演示”

打开后直接按 Enter：真实运行小 Kernel 并保持 A 的真实会话，再提交 B。控制面确认 B 无资源可分配、没有计算 Pod；保持这个已确认状态 8 秒方便展示，然后释放 A，让 B 接续并校验资源回收。

主页显示 A 占用、B 等待、A 释放、B 完成四个实际事件。状态来自 Workload、Lease、Endpoint 和 Runtime；保持会话不表示持续 GPU 计算。使用原有 Controller、原子 Claim 和 P04 验收逻辑，没有新增调度器。

其他四个计算任务直接运行固定档位：API 为标准集合；Transformer 为 Medium；图像为 1024²；K-Means 为 100 万样本。默认 Managed，Standalone 和完整档位仍保留在普通 CLI 命令中，演示界面不再要求逐项选择。

## 客户端与远端

客户端普通终端运行 `./demo.sh`。在实际持卡节点打开另一个普通终端：

```bash
./demo.sh observe corex --source direct
# 或
./demo.sh observe mlu --source direct
```

当前本机配置的观察入口是 CoreX `127.0.0.1:61052`、MLU `127.0.0.1:62052`。多节点时看第 3 页的实际节点和对应命令；有受限 kubeconfig 可用 `observe --source platform --endpoint-name <name>`。不使用 K8s API 时明确传入该节点可达的 `--observer-url` 和可选 `--log-file`。原生工具仅描述执行观察端的主机。

## Docker

镜像已装好现有依赖，宿主机 launcher 只需 Python 3 标准库与 Docker：

```bash
export KUBECONFIG=/path/to/restricted-operator.json
./demo-docker.sh
```

镜像为 `accelerator-demo-cli:simple-20261209-r2`；配置默认 `bin/demo/config.local.json`，可用 `DEMO_CONFIG` 和 `DEMO_CLI_IMAGE` 指定。容器没有设备、SDK、Docker Socket 或 privileged，只读挂载受限凭据/配置/明确日志，可写挂载结果。

退出时若任务未结束，会保留该 CLI 会话容器并打印重新进入和完成后停止的命令；否则自动清理工具容器。共享 Runtime、Controller 和 PVC 不受界面退出影响。

## 响应与证据

查询在界面内的单个后台读取线程执行，节点信息缓存 30 秒，动态状态每约 2 秒读取；键盘线程不等待网络。空闲时不反复重画整屏。读取失败仍显示 Unknown/STALE。

当前单 Node 的真实占用/等待/释放与页面切换记录：`docs/evidence/simple-terminal-20261209/`。多节点关联仅做软件测试，没有跨物理主机硬件验收声明。
