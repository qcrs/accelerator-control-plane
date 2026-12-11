#!/usr/bin/env bash
set -euo pipefail
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
platform_root=${ACCELERATOR_PLATFORM_ROOT:-$(cd -- "$source_root/.." && pwd)}
export ACCELERATOR_PLATFORM_ROOT="$platform_root"
cd "$platform_root"
sha256sum -c SHA256SUMS
if [[ ${1:-} == --check ]]; then
  python3 "$source_root/deploy/vm-local/configure.py" --check
  exit 0
fi
python3 "$source_root/deploy/vm-local/configure.py"
cd "$source_root"
bash demo/bootstrap.sh --offline
bash deploy/vm-local/bootstrap.sh
if [[ ${1:-} == --rebuild ]]; then
  bin/demo/venv/bin/python deploy/vm-local/build.py
  if [[ -f "$platform_root/images/sdk-builder-images.tar.gz" ]]; then
    bin/demo/venv/bin/python deploy/vm-local/build_workloads.py
  fi
fi
bin/demo/venv/bin/python deploy/vm-local/deploy.py
printf 'Platform ready. Open: bash source/deploy/vm-local/platform.sh\n'
