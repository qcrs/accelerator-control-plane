#!/usr/bin/env python3
"""Read-only export of cached K3s system images for the separate Ubuntu VM."""
import datetime
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'dist/ubuntu-client-vm-20261210/local-platform-assets'

if os.geteuid() != 0:
    raise SystemExit('The host containerd socket is root-only; run this read-only export with sudo.')
OUT.mkdir(parents=True, exist_ok=True)
archive = OUT / 'k3s-system-images.tar'
if archive.exists():
    raise SystemExit('An export already exists; retaining it: ' + str(archive))
prefix = ['/usr/local/bin/k3s', 'ctr', '--namespace', 'k8s.io']
listed = subprocess.run(prefix + ['images', 'list', '-q'], text=True, capture_output=True, check=True).stdout
pattern = r'^(?:docker\.io/)?rancher/(?:mirrored-pause|local-path-provisioner|mirrored-coredns-coredns|mirrored-library-busybox):'
images = sorted({line for line in listed.splitlines() if re.match(pattern, line)})
for required in ['mirrored-pause', 'local-path-provisioner', 'mirrored-coredns-coredns', 'mirrored-library-busybox']:
    if not any('/' + required + ':' in image for image in images):
        raise SystemExit('Required cached system image missing: ' + required + '; no changes made.')
print('Exporting only cached system images:', *images, sep='\n', flush=True)
temporary = archive.with_suffix('.tar.partial')
result = subprocess.run(prefix + ['images', 'export', '--local', '--skip-manifest-json',
                                 '--platform', 'linux/arm64', str(temporary), *images])
if result.returncode:
    raise SystemExit('The cached image content is incomplete. Partial output retained for diagnosis; '
                     'no host cache was changed. Use scripts/fetch-vm-system-images.py as an unprivileged fallback.')
temporary.chmod(0o644)
temporary.replace(archive)
metadata = {'createdAt': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'architecture': 'linux/arm64', 'images': images,
            'scope': 'Read-only image export; no running service, device, Pod or image changed'}
path = OUT / 'k3s-system-images.json'
path.write_text(json.dumps(metadata, indent=2) + '\n')
path.chmod(0o644)
print('Ready:', archive, archive.stat().st_size, 'bytes')
