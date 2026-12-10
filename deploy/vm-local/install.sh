#!/usr/bin/env bash
set -euo pipefail
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
platform_root=$(cd -- "$source_root/.." && pwd)
cd "$platform_root"
sha256sum -c SHA256SUMS
if [[ ${1:-} == --check ]]; then exit 0; fi
python3 - <<'PY'
import json
from pathlib import Path
root=Path.cwd();source=root/'source'
cfg=json.loads((source/'demo/config.vm-local.template.json').read_text())
targets=json.loads((root/('targets.local.json' if (root/'targets.local.json').is_file() else 'targets.json')).read_text())
(root/'targets.json.active').write_text(json.dumps(targets,indent=2)+'\n')
for item in targets['items']:
 if item['kind']!='AcceleratorEndpoint':continue
 backend=item['spec']['runtime']['driver'].removesuffix('-remote')
 spec=item['spec'];entry=cfg['backends'][backend];host=spec['address'].rsplit(':',1)[0]
 entry.update(endpointName=item['metadata']['name'],computeEndpoint=spec['address'],observationURL='http://'+host+':'+spec['parameters']['observationPort'],runtimeExternal=True)
 if not (root/'credentials/remote-runtime-reader.json').is_file():entry.pop('runtimeKubeconfig',None)
path=source/'bin/demo/config.vm-local.json';path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(cfg,indent=2)+'\n')
PY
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
