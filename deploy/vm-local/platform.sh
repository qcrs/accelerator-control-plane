#!/usr/bin/env bash
set -euo pipefail
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
platform_root=$(cd -- "$source_root/.." && pwd)
cd "$source_root"
export PATH="$platform_root/tools/bin:$platform_root/tools/go/bin:$PATH"
export LD_LIBRARY_PATH="$platform_root/tools/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export DOCKER_HOST=unix:///run/accelerator-build-docker.sock
export KUBECONFIG="$platform_root/credentials/demo-operator.json"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2
export TERM=${TERM:-xterm-256color}
if [[ "$TERM" == dumb ]]; then export TERM=xterm-256color; fi
if [[ ${1:-} == build-workloads ]]; then
  shift
  exec "$source_root/bin/demo/venv/bin/python" deploy/vm-local/build_workloads.py "$@"
fi
if [[ ${1:-} == run-source ]]; then
  shift
  "$source_root/bin/demo/venv/bin/python" deploy/vm-local/refresh.py
  exec "$source_root/bin/demo/venv/bin/python" deploy/vm-local/run_source.py "$@"
fi
"$source_root/bin/demo/venv/bin/python" deploy/vm-local/refresh.py
if (( $# == 0 )); then set -- interactive --mode managed; fi
exec "$source_root/bin/demo/venv/bin/python" -m demo.cli --config bin/demo/config.vm-local.json --lang zh "$@"
