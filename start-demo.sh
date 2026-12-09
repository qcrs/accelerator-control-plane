#!/usr/bin/env bash
set -euo pipefail

demo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$demo_root"
export DEMO_CONFIG=${DEMO_CONFIG:-bin/demo/config.local.json}

role=${1:-client}
if (( $# )); then shift; fi
case "$role" in
  client)
    export KUBECONFIG=${DEMO_KUBECONFIG:-bin/demo/credentials-v3/demo-operator.json}
    printf '打开客户端：方向键选设备和任务，Enter 提交，Q 退出。\n'
    exec ./demo-docker.sh interactive --mode managed "$@"
    ;;
  observer)
    printf '打开持卡端观察：真实设备、Runtime 会话和日志；Q 退出。\n'
    exec ./demo.sh --config "$DEMO_CONFIG" observe all --source direct "$@"
    ;;
  standalone)
    printf '打开 Standalone 客户端：直接连接已配置的 Runtime；Q 退出。\n'
    exec ./demo.sh --config "$DEMO_CONFIG" interactive --mode standalone "$@"
    ;;
  -h|--help|help)
    printf '%s\n' \
      './start-demo.sh              当前终端打开 Client（默认 Managed）' \
      './start-demo.sh observer     另一个普通终端打开持卡端 Observer' \
      './start-demo.sh standalone   当前终端打开 Standalone Client' \
      '方向键选择，Enter 提交，1–5 切页，Q 退出。'
    ;;
  *)
    printf '未知入口：%s；运行 ./start-demo.sh --help 查看用法。\n' "$role" >&2
    exit 2
    ;;
esac
