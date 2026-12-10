#!/usr/bin/env python3
"""Prepare one full Ubuntu ARM64 client VM without installing host packages."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import shutil
import socket
import subprocess
import urllib.request
import uuid

LAB = Path(__file__).resolve().parents[2] / 'dist/ubuntu-client-vm-20261210'
OLD = LAB.parent / 'vm-safe-smoke-20261210'
QEMU_ROOT = OLD / 'qemu-root'
TOOLS = LAB / 'tools-root'
DOWNLOADS = LAB / 'downloads'
BASE_URL = 'https://cloud-images.ubuntu.com/jammy/current/'

from vmctl import running, state
if running(state()):
    raise SystemExit('VM is already running; retain its disk, firmware variables and cloud-init seed.')
for directory in [LAB, TOOLS, DOWNLOADS, LAB/'logs', LAB/'cloud-init']:
    directory.mkdir(parents=True, exist_ok=True)

def run(args, **kwargs):
    return subprocess.run(args, text=True, capture_output=True, check=True, **kwargs)

def fetch(url, path, expected=None):
    if path.exists() and (expected is None or hashlib.sha256(path.read_bytes()).hexdigest() == expected):
        return
    partial = path.with_name(path.name + '.part')
    h = hashlib.sha256()
    count = 0
    next_log = 64 * 1024 * 1024
    with urllib.request.urlopen(url, timeout=60) as response, partial.open('wb') as output:
        while chunk := response.read(4 * 1024 * 1024):
            output.write(chunk)
            h.update(chunk)
            count += len(chunk)
            if count >= next_log:
                print('Downloaded', path.name, count // (1024 * 1024), 'MiB', flush=True)
                next_log += 64 * 1024 * 1024
    if expected and h.hexdigest() != expected:
        raise RuntimeError('SHA256 mismatch: ' + path.name)
    partial.replace(path)
    print('Downloaded and checked', path.name, count, 'bytes', flush=True)

queue = ['qemu-utils', 'qemu-efi-aarch64', 'genisoimage']
seen = set()
packages = []
while queue:
    package = queue.pop(0)
    if package in seen:
        continue
    seen.add(package)
    installed = subprocess.run(['dpkg-query', '-W', '-f=${db:Status-Status}', package], text=True, capture_output=True)
    if installed.stdout == 'installed':
        continue
    fields = {}
    for line in run(['apt-cache', 'show', '--no-all-versions', package]).stdout.split('\n\n', 1)[0].splitlines():
        if not line.startswith(' ') and ': ' in line:
            key, value = line.split(': ', 1)
            fields[key] = value
    item = {key: fields[key] for key in ['Package', 'Version', 'Filename', 'SHA256', 'Size']}
    item['path'] = str(DOWNLOADS / Path(item['Filename']).name)
    old = OLD / 'downloads' / Path(item['Filename']).name
    if old.exists() and hashlib.sha256(old.read_bytes()).hexdigest() == item['SHA256']:
        shutil.copy2(old, item['path'])
    packages.append(item)
    for line in run(['apt-cache', 'depends', '--important', package]).stdout.splitlines():
        if line.lstrip().startswith(('Depends:', 'PreDepends:')):
            dependency = line.split(':', 1)[1].strip()
            if not dependency.startswith('<'):
                queue.append(dependency)
(LAB / 'package-manifest.json').write_text(json.dumps(packages, indent=2) + '\n')
with ThreadPoolExecutor(max_workers=4) as pool:
    list(pool.map(lambda row: fetch('https://ports.ubuntu.com/ubuntu-ports/' + row['Filename'], Path(row['path']), row['SHA256']), packages))
for item in packages:
    run(['dpkg-deb', '--extract', item['path'], str(TOOLS)])

for name in ['SHA256SUMS', 'SHA256SUMS.gpg', 'jammy-server-cloudimg-arm64.manifest']:
    fetch(BASE_URL + name, DOWNLOADS / name)
signature = run(['/usr/bin/gpgv', '--keyring', '/usr/share/keyrings/ubuntu-cloudimage-keyring.gpg',
                 str(DOWNLOADS / 'SHA256SUMS.gpg'), str(DOWNLOADS / 'SHA256SUMS')])
(LAB / 'logs/image-signature.log').write_text(signature.stdout + signature.stderr)
filename = 'jammy-server-cloudimg-arm64.img'
expected = None
for line in (DOWNLOADS / 'SHA256SUMS').read_text().splitlines():
    digest, name = line.split(maxsplit=1)
    if name.lstrip('*').removeprefix('./') == filename:
        expected = digest
        break
if not expected:
    raise RuntimeError('ARM64 cloud image is absent from the signed checksum manifest')
image = DOWNLOADS / filename
fetch(BASE_URL + filename, image, expected)
image.chmod(0o444)
(LAB / 'cloud-image-source.json').write_text(json.dumps({'url': BASE_URL + filename, 'sha256': expected,
    'signatureVerified': True, 'keyring': '/usr/share/keyrings/ubuntu-cloudimage-keyring.gpg',
    'bytes': image.stat().st_size}, indent=2) + '\n')

env = os.environ.copy()
env['LD_LIBRARY_PATH'] = ':'.join(str(root / sub) for root in [TOOLS, QEMU_ROOT]
                                 for sub in ['usr/lib/aarch64-linux-gnu', 'lib/aarch64-linux-gnu'])
qemu_img = TOOLS / 'usr/bin/qemu-img'
iso_tool = TOOLS / 'usr/bin/genisoimage'
info = json.loads(run([str(qemu_img), 'info', '--output=json', str(image)], env=env).stdout)
if info['format'] != 'qcow2':
    raise RuntimeError('Expected a qcow2 Ubuntu cloud image')
(LAB / 'base-image-info.json').write_text(json.dumps(info, indent=2) + '\n')
disk = LAB / 'ubuntu-client.qcow2'
if not disk.exists():
    run([str(qemu_img), 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', str(image), str(disk), '40G'], env=env)

key = LAB / 'ssh-client-key'
if not key.exists():
    run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'ubuntu-client-vm-lab', '-f', str(key)])
key.chmod(0o600)
public_key = key.with_name(key.name + '.pub').read_text().strip()
seed = LAB / 'cloud-init'
user_data = '\n'.join(['#cloud-config', 'hostname: accelerator-client-vm', 'manage_etc_hosts: true',
    'users:', '  - name: ubuntu', '    groups: [sudo]', '    shell: /bin/bash',
    '    sudo: ALL=(ALL) NOPASSWD:ALL', '    lock_passwd: true', '    ssh_authorized_keys:',
    '      - ' + public_key, 'ssh_pwauth: false', 'disable_root: true',
    'package_update: false', 'package_upgrade: false', 'runcmd:',
    '  - [sh, -c, "printf ready > /var/tmp/accelerator-client-ready"]', ''])
(seed / 'user-data').write_text(user_data)
(seed / 'meta-data').write_text('instance-id: iid-accelerator-client-' + uuid.uuid4().hex + '\nlocal-hostname: accelerator-client-vm\n')
mac = '52:54:00:ac:10:01'
(seed / 'network-config').write_text('version: 2\nethernets:\n  client0:\n    match:\n      macaddress: "' + mac + '"\n    set-name: eth0\n    dhcp4: true\n    dhcp6: false\n')
run([str(iso_tool), '-output', str(LAB / 'seed.iso'), '-volid', 'cidata', '-joliet', '-rock',
     'user-data', 'meta-data', 'network-config'], cwd=seed, env=env)
firmware = TOOLS / 'usr/share/AAVMF'
code = firmware / 'AAVMF_CODE.fd'
template = firmware / 'AAVMF_VARS.fd'
if not code.is_file() or not template.is_file():
    raise RuntimeError('Expected AAVMF firmware files were not found: ' + str(list(firmware.glob('*'))))
variables = LAB / 'uefi-vars.fd'
if not variables.exists():
    shutil.copyfile(template, variables)

preferred = 2222
with socket.socket() as stream:
    try:
        stream.bind(('127.0.0.1', preferred))
    except OSError:
        stream.bind(('127.0.0.1', 0))
    port = stream.getsockname()[1]
config = {'name': 'accelerator-client-vm', 'architecture': 'aarch64', 'vcpus': 4, 'memoryMiB': 8192,
    'disk': str(disk), 'diskGiB': 40, 'qemu': str(QEMU_ROOT / 'usr/bin/qemu-system-aarch64'),
    'qemuData': str(QEMU_ROOT / 'usr/share/qemu'), 'qemuModules': str(QEMU_ROOT / 'usr/lib/aarch64-linux-gnu/qemu'),
    'libraryPath': env['LD_LIBRARY_PATH'], 'firmwareCode': str(code), 'firmwareVars': str(variables),
    'seed': str(LAB / 'seed.iso'), 'sshHost': '127.0.0.1', 'sshPort': port, 'sshUser': 'ubuntu',
    'sshKey': str(key), 'knownHosts': str(LAB / 'ssh-known-hosts'), 'mac': mac,
    'topology': 'Same physical host, separate Ubuntu client VM, TCP to native host Runtime servers',
    'devicePassthrough': False, 'hostFilesystemSharing': False}
(LAB / 'vm-config.json').write_text(json.dumps(config, indent=2) + '\n')
print('VM_PREPARED', json.dumps({key: config[key] for key in ['name', 'vcpus', 'memoryMiB', 'diskGiB', 'sshPort']}), flush=True)
