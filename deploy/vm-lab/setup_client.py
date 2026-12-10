#!/usr/bin/env python3
"""Export existing remote clients and create owned loopback Runtime forwards."""
from pathlib import Path
import hashlib
import json
import shutil
import socket
import subprocess
import time
import urllib.request
import uuid

LAB = Path(__file__).resolve().parents[2] / 'dist/ubuntu-client-vm-20261210'
REPO = LAB.parent.parent
BUNDLE = LAB / 'bundle'
BUILD = REPO / 'bin/demo/build'
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def run(args):
    return subprocess.run(args, text=True, capture_output=True, check=True)

def available_pair(preferred):
    for port in range(preferred, preferred + 30, 2):
        first, second = socket.socket(), socket.socket()
        try:
            first.bind(('127.0.0.1', port))
            second.bind(('127.0.0.1', port + 1))
            return port
        except OSError:
            pass
        finally:
            first.close(); second.close()
    raise RuntimeError('No unused private forwarding port pair')

cases = json.loads((BUILD / 'api_cases.json').read_text())
manifest = {'scope': 'Existing validated ARM64 client binaries; no physical device or native SDK', 'backends': {}}
client = {'topology': 'Same physical host, separate full Ubuntu client VM, TCP to host Runtime', 'backends': {}}
forward_state = {}
for backend, chosen, preferred in [('corex', ['device_identity', 'numerical_pipeline'], 64151),
                                   ('mlu', ['runtime_families', 'bang_generic'], 64251)]:
    destination = BUNDLE / backend
    destination.mkdir(exist_ok=True)
    image = backend + '-remote-client:arm64-observed-v1'
    identity = json.loads(run(['docker', 'image', 'inspect', image]).stdout)[0]
    name = 'ubuntu-vm-client-export-' + backend + '-' + uuid.uuid4().hex[:6]
    container = run(['docker', 'create', '--name', name, '--network', 'none', '--entrypoint', '/bin/true', image]).stdout.strip()
    try:
        run(['docker', 'cp', container + ':/opt/' + backend + '-remote/lib', str(destination / 'lib')])
    finally:
        run(['docker', 'rm', container])
    selected = []
    for case in cases[backend]:
        if case['id'] not in chosen:
            continue
        binary = 'api-' + case['id'] + ('-corex-remote' if backend == 'corex' else '-mlu')
        source = BUILD / binary
        shutil.copy2(source, destination / binary)
        selected.append({'id': case['id'], 'binary': binary, 'marker': case['marker'],
                         'timeout': case['timeout'], 'source': case['source'],
                         'sourceSha256': case['sourceSha256'],
                         'compiledSourceSha256': case['compiledSourceSha256'],
                         'binarySha256': hashlib.sha256(source.read_bytes()).hexdigest()})
    manifest['backends'][backend] = {'image': image, 'imageId': identity['Id'], 'architecture': identity['Architecture'],
                                   'cases': selected}
    port = available_pair(preferred)
    args = ['kubectl', 'port-forward', '-n', 'accelerator-system', 'service/' + backend + '-remote-server',
            str(port) + ':50051', str(port + 1) + ':50052', '--address=127.0.0.1']
    path = LAB / 'logs' / (backend + '-forward.log')
    with path.open('w') as log:
        process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + 20
    while True:
        if process.poll() is not None:
            raise RuntimeError('Owned Runtime forward exited: ' + str(path))
        try:
            with HTTP.open('http://127.0.0.1:' + str(port + 1) + '/v1/observation', timeout=2) as response:
                observation = json.load(response)
            if observation.get('driver') != backend + '-remote' or observation.get('healthy') is not True:
                raise RuntimeError('Unexpected Runtime identity or health: ' + str(observation))
            break
        except (OSError, urllib.error.URLError):
            if time.monotonic() > deadline:
                raise
            time.sleep(0.3)
    forward_state[backend] = {'pid': process.pid, 'argv': args, 'computePort': port, 'observationPort': port + 1,
                              'initialObservation': observation}
    client['backends'][backend] = {'host': '10.0.2.2', 'port': port,
                                   'observationURL': 'http://10.0.2.2:' + str(port + 1) + '/v1/observation'}
    print('READY', backend, 'host loopback:', port, 'guest target: 10.0.2.2:' + str(port), flush=True)
manifest['files'] = {str(path.relative_to(BUNDLE)): hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in BUNDLE.rglob('*') if path.is_file() and not path.is_symlink()}
(BUNDLE / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
(BUNDLE / 'client-config.json').write_text(json.dumps(client, indent=2) + '\n')
(LAB / 'runtime-forwards.json').write_text(json.dumps(forward_state, indent=2) + '\n')
print('CLIENT_BUNDLE_READY', flush=True)
