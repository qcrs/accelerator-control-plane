# 普通应用：点云最近邻与距离分级

这是为演示新写的应用，不调用 `mlu_remote_*`、preset operator 或项目私有计算 API。
客户端编译三个业务 kernel，由现有 Runtime 的编译器注册、模块上传和通用 launch
路径交给服务端执行；两个 Runtime 仓库的业务代码没有为此应用修改。

输入是地图点云和查询点，输出每个查询点的最近邻索引、距离平方、距离分级和三类总数。
三个 kernel 分别执行精确最近邻搜索、距离分级、汇总。计算复杂度为 O(地图点数 × 查询点数)，
不是优化后的空间索引。半径内标为 danger，半径到两倍半径标为 warning，其余为 clear。
这是计算算法验证，不是完整机器人避障系统。

`pointcloud_app.h` 包含应用、kernel 和独立 CPU double 精度参考实现；`.cu` 和 `.mlu`
只选择各自的公开 Runtime API。CPU 版本由系统 G++ 单独编译，明确报告
`CPU_REFERENCE_ONLY`，不会冒称设备执行。

## 本次实际结果

2026-12-09，在同一 ARM 物理主机上的真实 MR-V100 / MLU370-S4 上执行：

| 后端 | Native | 独立 TCP Remote | 最大绝对误差 |
| --- | --- | --- | --- |
| MLU | 4/4 | 4/4 | 0 |
| CoreX | 4/4 | 4/4 | 0 |

另有 4 个 CPU 参考场景和非有限半径拒绝检查。四组数据分别是：

- 可手算的 CSV：4 个地图点、4 个查询点，包含等距最近邻和分级边界。
- seed=42：1,024 个地图点、257 个查询点，半径 0.5。
- seed=97：2,048 个地图点、513 个查询点，半径 1。
- 小边界：17 个地图点、1 个查询点。

每个后端的 Native/Remote 输出 CSV 完全一致，也与独立 G++ CPU 参考版本的 CSV 一致。
MLU 在 Native 和 Remote 模式使用同一个 executable；CoreX 从同一个编译对象分别链接
原生 cudart 和 Remote Runtime。构建命令、源码/二进制哈希均有记录。

远程客户端在私有 user/mount namespace 中隐藏 `/dev` 和两套厂商 SDK，保留宿主网络，
通过真实 TCP 连接独立服务端。服务端从空业务模块目录启动，服务端二进制不包含本应用
kernel；CoreX 日志明确记录启动 modules/kernels=0、模块上传及三个通用 kernel launch。
服务端观察在测试后确认 healthy、activeSessions=0、cleanupErrors=0，逐会话清理日志完整。
MLU 最终 drain 后退出 0；CoreX listener 在 worker 清理和 session 归零后由脚本发送
SIGTERM 结束，父进程退出状态 -15 是这个停止方式的结果。

这是同机隔离的原生/远程功能验证。尚未完成本应用的第二物理主机、K3s Pod、
采集点云数据、优化或性能验证。随机输入是数值测试数据，不是实采传感器数据。

归档证据：[独立结果核对](../../docs/evidence/pointcloud-20261209/audit.json)、
[MLU](../../docs/evidence/pointcloud-20261209/mlu/results.json)、
[CoreX](../../docs/evidence/pointcloud-20261209/corex/results.json)。

## 构建与复现

从控制面仓库根目录执行，使用新的输出目录。复现需要匹配的 ARM SDK；设备只用于
Native 和服务端执行，编译不访问设备。不重建或替换既有 Runtime 的 build/dist 目录。

```bash
export COREX_ROOT=/home/lvtong/corex-remote-runtime
export MLU_ROOT=/home/lvtong/mlu-remote-runtime
export OUT_DIR=/tmp/pointcloud-new/runtime
bash scripts/build-remote-validation.sh

python3 examples/pointcloud/build.py \
  --out /tmp/pointcloud-new \
  --corex-lib /tmp/pointcloud-new/runtime/corex-lib

python3 examples/pointcloud/verify.py \
  --backend cpu --build /tmp/pointcloud-new \
  --out /tmp/pointcloud-new/cpu

python3 examples/pointcloud/verify.py \
  --backend mlu --build /tmp/pointcloud-new \
  --runtime-artifacts /tmp/pointcloud-new/runtime \
  --out /tmp/pointcloud-new/mlu

python3 examples/pointcloud/verify.py \
  --backend corex --build /tmp/pointcloud-new \
  --runtime-artifacts /tmp/pointcloud-new/runtime \
  --out /tmp/pointcloud-new/corex
```

验证脚本只停止自己启动的临时服务端，不部署或修改 K3s，不连接或停止已有服务端。
它需要真实设备访问和 user/mount namespace 权限。每个 `--out` 必须不存在；失败日志
同样保留。输出时间包含不同的初始化工作，不用于 Native/Remote 性能比较。

已有外部服务时可使用 `--remote-only --host ADDRESS --port PORT`，此模式不启动或停止
服务端，也不执行 Native 对照；需要另外记录实际物理拓扑和服务端清理证据。

## 换成自己的输入

CSV 每行三个有限坐标 `x,y,z`，允许 `#` 注释，不含列名。两份输入同时提供：

```bash
/tmp/pointcloud-new/pointcloud-cpu \
  --map map.csv --query-file trajectory.csv --radius 0.5 --output reference.csv

MLU_REMOTE_HOST=SERVER_IP MLU_REMOTE_PORT=50051 \
LD_LIBRARY_PATH=/home/lvtong/mlu-remote-runtime/build/shim:/home/lvtong/mlu-remote-runtime/build \
  /tmp/pointcloud-new/pointcloud-mlu \
  --map map.csv --query-file trajectory.csv --radius 0.5 --output result.csv
```

无文件时用 `--points`、`--queries`、`--seed`、`--radius` 改变输入。每个设备输出都检查：
有限距离、索引范围、选中点的真实距离、与 double 参考最小距离的误差、分级和总数。
距离容差为 `1e-5 * max(1, reference_distance_squared)`；容差内的等距最近邻允许不同索引。

## 后续平台演示接入

下一步把客户端 executable、输入数据与系统 C++ 运行库依赖打包到 workload 镜像，
Remote Runtime 仍由 Provider/init container 注入。随后验证两 GPU 任务竞争同一
CoreX Endpoint、一 MLU 任务并行，以及完成/删除后的 Lease、Claim、session 清理。
该阶段尚未执行，不计入上表结果。
