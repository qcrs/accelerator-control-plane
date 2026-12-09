# 图像检测与真实 LLM 算子实验

两组新写的普通应用，经 CUDA Runtime / CNRT 的编译器注册与通用 kernel launch 执行。
服务端从空业务模块目录启动，由客户端上传编译后的 kernel。应用没有调用预置业务算子。

## 2026-12-09 实测结果

| 后端 | Native | 独立 TCP Remote | 独立 G++ 复核 |
| --- | --- | --- | --- |
| CoreX MR-V100 | 6/6 | 6/6 | PASS |
| MLU370-S4 | 6/6 | 6/6 | PASS |

共 24 次设备执行，另有 6 次独立 CPU 运行。复核 35,883,144 个导出张量元素，最大绝对
误差为 `2.6226043701171875e-6`；图像产物与独立 CPU 逐字节一致。各后端 Native 与
Remote 的原始张量、图像和主要 CSV 逐字节一致，最终 activeSessions=0、cleanupErrors=0。
1024² 合成工件检出 3 个区域，前景 24,661 像素，与合成真值的 mask IoU 为 0.958801；
这个识别效果仅对应本组可控样本。

[独立审计](../../docs/evidence/compute-suite-20261209/audit.json)、
[执行记录](../../docs/evidence/compute-suite-20261209/execution-results.json)、
[交付摘要](../../dist/compute-suite-20261209/summary.json)、
[图像四联图](../../dist/compute-suite-20261209/corex/image-large/inspection_labeled.png)、
[注意力热图](../../dist/compute-suite-20261209/corex/operators-large/attention_head0.png)、
[算子张量图](../../dist/compute-suite-20261209/corex/operators-large/operator_tensors.png)。
`dist/compute-suite-20261209/` 保留两个后端的大档结果，以及独立 CPU 对照张量与图像。

## 图像任务

输入是一对同尺寸、已对齐的灰度图：参考工件和待检工件。程序执行：

1. 两幅图的 3×3 Gaussian 与绝对差分。
2. 待检图的 Sobel 边缘提取。
3. 差分阈值分割。
4. 3×3 腐蚀、膨胀，组成形态学开运算。
5. 32×32 分块前景计数。
6. CPU 连通域、面积统计与缺陷框绘制。

前五项共六次设备 kernel launch；连通域和标注在 CPU 上执行。各设备阶段与独立参考逐像素
精确比较。默认输入是带噪声、斑块、圆斑和划痕的可控合成工件，带有真值掩码。
程序接受外部 8-bit P5 PGM 图像，`--input` 和 `--reference` 必须同时提供。

三档尺寸为 64²、512²、1024²。大档每次核对 6,292,480 个阶段值，输出：

- `input.png`、`reference.png`、`difference.png`、`edges.png`。
- `mask.png`、`overlay.png`、`regions.csv`、`detection.json`。
- `inspection_labeled.png`：带标签的输入、差分、掩码、检测框四联图。
- `stage_checks.csv`、`metrics.json`。

这是参考图差分检测，不是神经网络目标检测或通用语义识别。外部实拍图需要事先对齐。

## LLM 算子任务

按公开数学定义独立实现 FP32 前向算子，输入为可复现的测试张量和矩阵，不加载预训练权重。

| 算子/计算链 | 验证内容 |
| --- | --- |
| RMSNorm | 平方均值、epsilon=1e-5、缩放系数；包含全零行 |
| LayerNorm | 均值、总体方差、epsilon、gamma/beta；包含常量行 |
| SiLU | `x * sigmoid(x)` |
| GEMM → SwiGLU → GEMM | 实际门控/上投影、非线性门控和下投影，设备中间结果直接串联 |
| RoPE | 每个 head 内相邻维度成对旋转；cos/sin 表由 CPU 准备，旋转在设备执行 |
| 因果多头 Attention | RoPE(Q/K) → `QKᵀ/sqrt(head_dim)` → causal mask → stable Softmax → `P*V` |
| 极端输入 Softmax | 33×513 logits，幅值至 1000，检查减最大值后的稳定计算 |

注意力 dropout=0，heads 的维度布局为 `[batch, heads, sequence, head_dim]`。
没有使用简化除法替代 Softmax、线性缩放替代归一化，或模拟 Attention。
实现是直接、未专门优化的 kernel，不宣称 FlashAttention 性能或完整框架兼容性。

| 规模 | 归一化矩阵 | FFN 第一个 GEMM | Attention Q/K/V |
| --- | --- | --- | --- |
| smoke | 17×64 | 17×32 乘 32×128 | 1×2×17×16 |
| medium | 1024×512 | 128×128 乘 128×512 | 1×4×128×32 |
| large | 2048×1024 | 256×128 乘 128×512 | 2×4×256×32 |

大档单个归一化输入含 2,097,152 个元素，注意力概率含 524,288 个元素；每次程序执行
12 次 kernel launch，核对 7,787,041 个阶段/约束值。验收使用逐元素绝对+相对容差，
另检查概率行和为 1、未来位置概率严格为 0。

产物包括九份 `.f32` 张量、`tensor_shapes.json`、`attention_head0.csv`、
`attention_head0.png`、`operator_tensors.png`、`stage_checks.csv` 与 `metrics.json`。
热图直接来自返回的概率/张量；原始 FP32 数据同时保留。注意力图颜色使用
`clamp(probability * sequence / 3, 0, 1)`；张量四联图分别按抽样最大绝对值缩放显示，
红为正、蓝为负，不用于定量比较不同算子的幅值。

定义来源：
[RMSNorm](https://docs.pytorch.org/docs/2.15/generated/torch.nn.RMSNorm.html)、
[LayerNorm](https://docs.pytorch.org/docs/2.15/generated/torch.nn.LayerNorm.html)、
[SiLU](https://docs.pytorch.org/docs/2.15/generated/torch.nn.functional.silu.html)、
[SDPA](https://docs.pytorch.org/docs/2.15/generated/torch.nn.functional.scaled_dot_product_attention.html)、
[RoFormer](https://arxiv.org/html/2104.09864v5)、
[GLU Variants Improve Transformer](https://arxiv.org/abs/2002.05202)。

## 验证方式

CPU 版本由系统 G++ 独立编译。先运行 Native 和真正独立进程的 TCP Remote，再运行
`audit.py`，把全部导出的设备张量与系统 G++ 版本逐元素比较，并核对 Native/Remote 的
原始产物是否逐字节一致。最终误差采用这个独立复核，应用内的参考检查作为另一层记录。
厂商编译器产生的应用内参考也受其浮点编译行为影响，不能只凭其显示 0 就断言全程无误差。

Remote 客户端在私有 user/mount namespace 中隐藏 `/dev` 和两套厂商 SDK，保留宿主
网络，与有卡的独立服务端通过 TCP 通信。服务端观察与逐会话日志确认结束后 Session=0、
cleanupErrors=0。只启动并终止本次测试的临时服务端。

当前范围是同一 ARM 物理主机上的原生/远程功能与结果验证，尚未覆盖第二物理客户端、
本应用的 K3s Pod、预训练模型或性能资格认证。

## 复现

从控制面仓库根目录执行，选择新的输出目录：

```bash
export COREX_ROOT=/home/lvtong/corex-remote-runtime
export MLU_ROOT=/home/lvtong/mlu-remote-runtime
export OUT_DIR=/tmp/compute-new/runtime
bash scripts/build-remote-validation.sh

python3 examples/compute-suite/build.py \
  --out /tmp/compute-new/build --corex-lib /tmp/compute-new/runtime/corex-lib

python3 examples/compute-suite/verify.py \
  --backend cpu --level large --build /tmp/compute-new/build \
  --runtime-artifacts /tmp/compute-new/runtime --out /tmp/compute-new/cpu

python3 examples/compute-suite/verify.py \
  --backend both --level large --build /tmp/compute-new/build \
  --runtime-artifacts /tmp/compute-new/runtime --out /tmp/compute-new/hardware

python3 examples/compute-suite/audit.py \
  --hardware /tmp/compute-new/hardware --cpu /tmp/compute-new/cpu \
  --out /tmp/compute-new/audit.json

python3 examples/compute-suite/presentation.py /tmp/compute-new/hardware
```

`--backend` 可选择 cpu/corex/mlu/both；`--level` 可选择 smoke/medium/large。
large 包含前两档，共 24 次设备执行。每个 `--out` 必须不存在，失败现场保留。
图像编码、张量读取和绘图只用 Python 标准库，无需 PyTorch、NumPy、Pillow 或 Matplotlib。
Native/Remote 测试需要宿主设备权限与 user/mount namespace 支持。

单独处理自己的图像：

```bash
mkdir -p /tmp/inspection-output
MLU_REMOTE_HOST=SERVER_IP MLU_REMOTE_PORT=50051 \
LD_LIBRARY_PATH=/home/lvtong/mlu-remote-runtime/build/shim:/home/lvtong/mlu-remote-runtime/build \
  /tmp/compute-new/build/image-mlu \
  --input workpiece.pgm --reference reference.pgm --out /tmp/inspection-output
python3 examples/compute-suite/render.py /tmp/inspection-output
python3 examples/compute-suite/presentation.py /tmp/inspection-output
```
