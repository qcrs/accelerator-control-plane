#!/usr/bin/env bash
set -euo pipefail
demo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$demo_root"
if [[ -x "$demo_root/bin/demo/venv/bin/python" ]]; then
  exec "$demo_root/bin/demo/venv/bin/python" -m demo.cli "$@"
fi
exec python3 -m demo.cli "$@"
