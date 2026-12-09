# 三页终端验收记录

这里版本管理轻量结果索引、真实界面快照和软件测试日志。全部状态和 PASS 来自本轮实际执行。

- `platform-flow.json`：CoreX 主机终端的真实 A 占用、B 等待、释放接续及页面切换。
- `docker-platform.json`：MLU 非特权 CLI 容器在 B 等待时退出界面，后台验收继续完成。
- `application-flow.json`：主页一键运行 CoreX API，切换本机日志。
- `read-cost.json`：CLI 读取路径的实际查询次数；不是加速器性能对比。
- `software-tests-complete.log`、`container-tests-final.log`：源码与最终镜像各 52 项软件测试通过。
- `package-verification.json`：离线归档 SHA256、镜像身份和解包后数值证据复核。
- `home.png`、`platform-waiting.png`：实时或记录的真实平台数据渲染，后者明确对应已保存的占用/等待快照。

原始 ANSI、完整状态轨迹、数值数组、早期失败尝试与镜像不加入 Git；它们保留在本机 `results/`、其他本轮 evidence 目录及 `dist/demo-v2-20261209/` 离线包中。JSON 中的绝对路径指向验收时的原始目录，不表示在新主机重放了计算。

完整矩阵及环境边界见仓库根目录 `DEMO_VALIDATION_REPORT.md` 和 `DEMO_VALIDATION_SUMMARY.json`。复现入口是 `demo.sh`、`demo-docker.sh`，操作说明见 `TERMINAL_GUIDE.md`。
