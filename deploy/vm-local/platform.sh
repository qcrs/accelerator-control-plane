#!/usr/bin/env bash
set -euo pipefail
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
platform_root=${ACCELERATOR_PLATFORM_ROOT:-$(cd -- "$source_root/.." && pwd)}
export ACCELERATOR_PLATFORM_ROOT="$platform_root"
cd "$source_root"
export PATH="$platform_root/tools/bin:$platform_root/tools/go/bin:$PATH"
export LD_LIBRARY_PATH="$platform_root/tools/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export DOCKER_HOST="unix://$(python3 deploy/vm-local/installation.py --value dockerSocket)"
export KUBECONFIG="$platform_root/credentials/demo-operator.json"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2
export TERM=${TERM:-xterm-256color}
if [[ "$TERM" == dumb ]]; then export TERM=xterm-256color; fi
refresh_credentials() {
  local requested_mode=managed requested_source='' previous='' argument
  for argument in "$@"; do
    if [[ "$previous" == --mode ]]; then requested_mode=$argument; fi
    if [[ "$previous" == --source ]]; then requested_source=$argument; fi
    case "$argument" in
      --mode=*) requested_mode=${argument#--mode=} ;;
      --source=*) requested_source=${argument#--source=} ;;
    esac
    previous=$argument
  done
  if [[ "$requested_mode" == standalone || "$requested_source" == direct ]]; then return; fi
  if [[ ${1:-} == inspect && ${2:-} == local ]]; then return; fi
  if [[ ${1:-} == observe && "$requested_source" != platform ]]; then return; fi
  "$source_root/bin/demo/venv/bin/python" deploy/vm-local/refresh.py
}
if [[ ${1:-} == configure ]]; then
  shift
  exec python3 deploy/vm-local/configure.py "$@"
fi
if [[ ${1:-} == drain || ${1:-} == uncordon || ${1:-} == uninstall || ${1:-} == status ]]; then
  exec python3 deploy/vm-local/lifecycle.py "$@"
fi
if [[ ${1:-} == build-workloads ]]; then
  shift
  exec "$source_root/bin/demo/venv/bin/python" deploy/vm-local/build_workloads.py "$@"
fi
if [[ ${1:-} == run-source ]]; then
  shift
  refresh_credentials "$@"
  exec "$source_root/bin/demo/venv/bin/python" deploy/vm-local/run_source.py "$@"
fi
refresh_credentials "$@"
if (( $# == 0 )); then set -- interactive --mode managed; fi
exec "$source_root/bin/demo/venv/bin/python" -m demo.cli --config bin/demo/config.vm-local.json --lang zh "$@"
