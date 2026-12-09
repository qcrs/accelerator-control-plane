#!/usr/bin/env bash
set -euo pipefail
demo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$demo_root"
export COREX_ROOT=${COREX_ROOT:-"$HOME/corex-remote-runtime"}
export MLU_ROOT=${MLU_ROOT:-"$HOME/mlu-remote-runtime"}
export OUT_DIR="$demo_root/bin/demo/runtime"
export OPENBLAS_NUM_THREADS=${OPENBLAS_NUM_THREADS:-16}
python_cmd=${DEMO_PYTHON:-"$demo_root/bin/demo/venv/bin/python"}
mkdir -p bin/demo/build
bash scripts/build-remote-validation.sh
python3 examples/compute-suite/build.py --out bin/demo/build --apps image operators transformer kmeans hold --corex-lib "$OUT_DIR/corex-lib"
"$python_cmd" -m demo.api --out bin/demo/build --corex-lib "$OUT_DIR/corex-lib"
for backend in corex mlu; do
  if [[ $backend == corex ]]; then
    gcc -O2 -I"${COREX:-/usr/local/corex-4.4.0}/include" demo/probe.c -L"${COREX:-/usr/local/corex-4.4.0}/lib64" -Wl,-rpath,"${COREX:-/usr/local/corex-4.4.0}/lib64" -lcudart -o bin/demo/build/probe-corex
  else
    gcc -O2 -DDEMO_MLU -I"${NEUWARE_HOME:-/usr/local/neuware}/include" demo/probe.c -L"${NEUWARE_HOME:-/usr/local/neuware}/lib64" -Wl,-rpath,"${NEUWARE_HOME:-/usr/local/neuware}/lib64" -lcnrt -o bin/demo/build/probe-mlu
  fi
done
for app in transformer kmeans; do
  for size in smoke medium large; do
    if [[ ! -s bin/demo/references/$app-$size/manifest.json ]]; then
      "$python_cmd" -m demo.reference "$app" --size "$size" --out "bin/demo/references/$app-$size"
    fi
  done
done
"$python_cmd" -m demo.prepare_profiles
"$python_cmd" -m demo.build_images --out bin/demo/delivery "$@"
