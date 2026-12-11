#!/usr/bin/env python3
"""Stage existing ARM64 build tools and reviewed images for the Ubuntu VM."""
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'deploy/vm-lab'))
from settings import LAB, guest_root
from vmctl import config, ssh_args
ASSETS = LAB / 'local-platform-assets'
PAYLOAD = ASSETS / 'payload'


def main():
    (PAYLOAD / 'tools/bin').mkdir(parents=True, exist_ok=True)
    (PAYLOAD / 'tools/lib').mkdir(exist_ok=True)
    images = PAYLOAD / 'images'
    images.mkdir(exist_ok=True)
    paths = ['/usr/bin/docker', '/usr/bin/dockerd', '/usr/bin/containerd',
             '/usr/bin/containerd-shim-runc-v2', '/usr/sbin/runc',
             '/usr/bin/docker-proxy', '/usr/bin/docker-init', '/usr/local/bin/k3s']
    libraries = {}
    for name in paths:
        source = Path(name).resolve()
        shutil.copy2(source, PAYLOAD / 'tools/bin' / Path(name).name)
        text = subprocess.run(['ldd', source], capture_output=True, text=True).stdout
        for lib, path in re.findall(r'^\s*(\S+) => (/\S+)', text, re.M):
            libraries[lib] = path
    for name, path in libraries.items():
        shutil.copy2(path, PAYLOAD / 'tools/lib' / name)
    sdk = subprocess.run(['go', 'env', 'GOROOT'], check=True, capture_output=True, text=True).stdout.strip()
    shutil.copytree(sdk, PAYLOAD / 'tools/go', dirs_exist_ok=True, ignore=shutil.ignore_patterns('test', '.git'))
    shutil.copytree(ASSETS / 'vendor', PAYLOAD / 'vendor', dirs_exist_ok=True)
    shutil.copy2(ASSETS / 'k3s-system-images-complete.tar', images / 'k3s-system-images.tar')
    cfg = json.loads((ROOT / 'bin/demo/config.v3.json').read_text())
    tags = ['golang:1.26.5-bookworm', 'gcr.io/distroless/static-debian12:nonroot',
            'ubuntu:22.04', 'accelerator-demo-python:v2']
    for backend in cfg['backends'].values():
        tags.extend(backend[key] for key in ['image', 'clientImage', 'serverImage', 'customImage'])
    archive = images / 'platform-images.tar'
    if not archive.exists():
        print('Exporting existing build, workload, client and Runtime images', flush=True)
        subprocess.run(['docker', 'save', '-o', str(archive), *tags], check=True)
    inventories = []
    for tag in tags:
        item = json.loads(subprocess.run(['docker', 'image', 'inspect', tag], capture_output=True, text=True, check=True).stdout)[0]
        inventories.append({'tag': tag, 'imageID': item['Id'], 'architecture': item['Architecture'], 'size': item['Size']})
    (PAYLOAD / 'image-inventory.json').write_text(json.dumps(inventories, indent=2) + '\n')
    package = ASSETS / 'vm-local-assets.tar.gz'
    print('Packing offline tools and images', flush=True)
    with tarfile.open(package, 'w:gz', compresslevel=1) as tar:
        for p in PAYLOAD.iterdir():
            tar.add(p, arcname=p.name)
    target = guest_root()
    subprocess.run(ssh_args(config()) + ['mkdir -p ' + shlex.quote(target)], check=True)
    print('Copying assets into the VM', package.stat().st_size, 'bytes', flush=True)
    with package.open('rb') as data:
        subprocess.run(ssh_args(config()) + ['tar -xzf - -C ' + shlex.quote(target)], stdin=data, check=True, timeout=600)
    print('VM offline tools, source dependencies and images ready', flush=True)


if __name__ == '__main__':
    main()
