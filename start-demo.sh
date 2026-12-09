#!/usr/bin/env bash
set -euo pipefail

demo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$demo_root"
export DEMO_CONFIG=${DEMO_CONFIG:-bin/demo/config.local.json}

role=${1:-client}
if (( $# )); then shift; fi
prepare_terminal() {
    if [[ ! -t 0 || ! -t 1 ]]; then
      printf '请在普通交互终端运行 ./start-demo.sh；SSH 连接请分配终端（ssh -t）。\n' >&2
      exit 1
    fi
    export TERM=${TERM:-xterm-256color}
    if [[ "$TERM" == dumb ]]; then export TERM=xterm-256color; fi
}
case "$role" in
  client|server|observer)
    prepare_terminal
    export KUBECONFIG=${DEMO_KUBECONFIG:-bin/demo/credentials-v3/demo-operator.json}
    printf '打开统一工作台：选择应用 → Enter 查看运行说明 → Y 确认提交。两端使用同一入口。\n'
    exec ./demo-docker.sh --lang zh interactive --mode managed "$@"
    ;;
  standalone)
    prepare_terminal
    printf '打开 Standalone 工作台：Enter 查看运行说明，Y 确认；Q 退出。\n'
    exec ./demo.sh --config "$DEMO_CONFIG" --lang zh interactive --mode standalone "$@"
    ;;
  -h|--help|help)
    printf '%s\n' \
      './start-demo.sh              客户端和服务端都打开相同工作台' \
      './start-demo.sh standalone   直接 TCP 执行模式（宿主机入口）' \
      '方向键选择应用和设备，Enter 查看说明，Y 确认运行，Q 退出。' \
      '原 client / server / observer 参数均兼容为同一个工作台。'
    ;;
  *)
    printf '未知入口：%s；运行 ./start-demo.sh --help 查看用法。\n' "$role" >&2
    exit 2
    ;;
esac
