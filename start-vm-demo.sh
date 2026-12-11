#!/usr/bin/env bash
set -euo pipefail
demo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if (( $# == 0 )); then set -- client; fi
exec python3 "$demo_root/deploy/vm-local/hostctl.py" "$@"
