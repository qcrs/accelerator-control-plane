#!/usr/bin/env bash
set -euo pipefail
demo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$demo_root"
python3 -m venv --without-pip bin/demo/venv
if [[ ${1:-} == --offline ]]; then
  bin/demo/venv/bin/python bin/demo/get-pip.py --no-index --find-links bin/demo/wheels
  bin/demo/venv/bin/pip install --no-index --find-links bin/demo/wheels -r demo/requirements.lock
else
  curl --fail --silent --show-error https://bootstrap.pypa.io/get-pip.py -o bin/demo/get-pip.py
  bin/demo/venv/bin/python bin/demo/get-pip.py
  bin/demo/venv/bin/pip install -r demo/requirements.lock
fi
