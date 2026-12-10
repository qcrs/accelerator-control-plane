#!/usr/bin/env bash
set -euo pipefail
demo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if (( $# == 0 )); then set -- client; fi
if [[ -f "$demo_root/dist/ubuntu-client-vm-20261210/local-platform/ready.json" ]]; then
  exec /usr/bin/python3 "$demo_root/deploy/vm-local/hostctl.py" "$@"
fi
exec /usr/bin/python3 "$demo_root/deploy/vm-lab/platformctl.py" "$@"
