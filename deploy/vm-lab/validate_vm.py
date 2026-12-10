#!/usr/bin/env python3
"""Validate a full Ubuntu VM and real remote calls without changing host services."""
from pathlib import Path
import datetime as dt
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
import urllib.request

from vmctl import config, qmp, running, ssh_args, state

LAB = Path(__file__).resolve().parents[2] / 'dist/ubuntu-client-vm-20261210'
REPO = LAB.parent.parent
OUT = LAB / 'evidence' / dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S')
OUT.mkdir(parents=True, exist_ok=False)
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def write(name, value):
    (OUT / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')

def kube(*args):
    return json.loads(subprocess.run(['kubectl', '--request-timeout=10s', *args, '-o', 'json'],
                      text=True, capture_output=True, check=True, timeout=20).stdout)

def check_idle():
    for resource, terminal in [('acceleratorworkloads', {'Succeeded', 'Failed'}),
                               ('acceleratorleases', {'Released', 'Failed', 'Expired'})]:
        active = [x['metadata']['name'] for x in kube('get', resource, '-A')['items']
                  if x.get('status', {}).get('phase') not in terminal]
        if active:
            raise RuntimeError('Existing active resources block isolated client test: ' + resource + str(active))
    if kube('get', 'leases', '-A', '-l', 'accelerator.qcrs.io/claim-type=remote-endpoint')['items']:
        raise RuntimeError('An existing Endpoint Claim blocks isolated client testing')

def ssh(command, timeout=30, payload=None, binary=False):
    return subprocess.run(ssh_args(config()) + [command], input=payload, capture_output=True,
                          text=not binary, timeout=timeout)

IDENTITY = r'''import json,os,subprocess
from pathlib import Path
vendors=[]
for p in Path('/sys/bus/pci/devices').glob('*/vendor'):
 v=p.read_text().strip()
 if v in ['0x1e3e','0xcabc']:vendors.append({'path':str(p),'vendor':v})
print(json.dumps({'hostname':os.uname().nodename,'kernel':os.uname().release,'architecture':os.uname().machine,
 'bootId':Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
 'osRelease':Path('/etc/os-release').read_text(),'pid1':Path('/proc/1/comm').read_text().strip(),
 'virtualization':subprocess.run(['systemd-detect-virt'],capture_output=True,text=True).stdout.strip(),
 'rootFilesystem':json.loads(subprocess.run(['findmnt','-J','/'],capture_output=True,text=True,check=True).stdout),
 'addresses':json.loads(subprocess.run(['ip','-j','address'],capture_output=True,text=True,check=True).stdout),
 'acceleratorPciDevices':vendors,'acceleratorDeviceNodes':[str(p) for pattern in ['iluvatar*','cambricon*'] for p in Path('/dev').glob(pattern)],
 'nativeSdkPaths':{p:Path(p).exists() for p in ['/usr/local/corex','/usr/local/neuware']}}))'''

def main():
    cfg = config(); current = state()
    if not running(current):
        raise RuntimeError('Ubuntu VM is not running')
    enabled = qmp(current['qmp'], 'query-kvm')
    if enabled.get('enabled') is not True:
        raise RuntimeError('KVM acceleration is not confirmed')
    deadline = time.monotonic() + 240
    while True:
        result = ssh('test -f /var/tmp/accelerator-client-ready && cloud-init status --wait', timeout=20)
        if result.returncode == 0:
            (OUT / 'cloud-init-status.log').write_text(result.stdout + result.stderr)
            break
        if time.monotonic() > deadline:
            raise RuntimeError('SSH/cloud-init readiness timed out: ' + result.stderr[-1000:])
        time.sleep(2)
    identity = ssh("python3 - <<'VM_IDENTITY'\n" + IDENTITY + '\nVM_IDENTITY', timeout=20)
    if identity.returncode:
        raise RuntimeError(identity.stderr)
    guest = json.loads(identity.stdout)
    write('guest-identity.json', guest)
    assert 'VERSION_ID="22.04"' in guest['osRelease'] and guest['architecture'] == 'aarch64'
    assert guest['pid1'] == 'systemd' and guest['virtualization'] == 'kvm'
    assert guest['bootId'] != Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    assert not guest['acceleratorPciDevices'] and not guest['acceleratorDeviceNodes']
    assert not any(guest['nativeSdkPaths'].values())
    print('UBUNTU_VM_IDENTITY_PASS', guest['hostname'], guest['kernel'], flush=True)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as tar:
        tar.add(LAB / 'bundle', arcname='accelerator-client')
    transferred = ssh('tar -xzf - -C "$HOME"', timeout=60, payload=archive.getvalue(), binary=True)
    if transferred.returncode:
        raise RuntimeError(transferred.stderr.decode())
    summary = {'status': 'RUNNING', 'scope': 'Same physical host; full Ubuntu VM client -> TCP -> host native Runtime/card',
               'mode': 'Standalone; no Workload/Lease/Claim created by this test', 'kvm': enabled,
               'guest': guest, 'backends': {}, 'vmLeftRunning': True}
    forwards = json.loads((LAB / 'runtime-forwards.json').read_text())
    for backend, resource in [('corex', 'statefulset/corex-remote-server'), ('mlu', 'deployment/mlu-remote-server')]:
        check_idle()
        port = forwards[backend]['observationPort']
        with HTTP.open('http://127.0.0.1:' + str(port) + '/v1/observation', timeout=5) as response:
            observation = json.load(response)
        if observation.get('healthy') is not True or observation.get('activeSessions') != 0 or observation.get('cleanupErrors') != 0:
            raise RuntimeError('Backend is not verified idle: ' + backend)
        write(backend + '-observation-before.json', observation)
        started = dt.datetime.now(dt.timezone.utc).isoformat().replace('+00:00', 'Z')
        result = ssh('python3 "$HOME/accelerator-client/run_checks.py" --backend ' + backend, timeout=300)
        (OUT / (backend + '-client.stdout')).write_text(result.stdout)
        (OUT / (backend + '-client.stderr')).write_text(result.stderr)
        print(result.stdout, end='', flush=True)
        if result.returncode:
            raise RuntimeError(backend + ' client failed: ' + result.stderr[-2000:])
        with HTTP.open('http://127.0.0.1:' + str(port) + '/v1/observation', timeout=5) as response:
            after = json.load(response)
        write(backend + '-observation-after.json', after)
        assert after.get('healthy') is True and after.get('activeSessions') == after.get('cleanupErrors') == 0
        logs = subprocess.run(['kubectl', '--request-timeout=10s', '-n', 'accelerator-system', 'logs', resource,
                               '--timestamps', '--since-time=' + started], text=True, capture_output=True, check=True, timeout=20)
        log_path = OUT / (backend + '-server.log');log_path.write_text(logs.stdout)
        sys.path.insert(0, str(REPO))
        from demo.event_log import EventLog
        counts = EventLog().read(log_path)
        write(backend + '-native-events.json', counts)
        if counts.get('state') != 'Observed' or counts.get('launchAccepted', 0) < 1 or counts.get('syncCompleted', 0) < 1:
            raise RuntimeError('Native launch/sync evidence missing for ' + backend)
        summary['backends'][backend] = {'status': 'PASS', 'clientExitCode': result.returncode,
            'nativeLaunchAccepted': counts['launchAccepted'], 'nativeSyncCompleted': counts['syncCompleted'],
            'sessionCleanup': 'PASS', 'evidenceScope': 'Controlled idle endpoint and aggregate server log window; no per-client identity handshake'}
        print('REAL_REMOTE_BACKEND_PASS', backend, flush=True)
    payload = ssh('tar -czf - -C "$HOME/accelerator-client" results', timeout=30, binary=True)
    if payload.returncode:
        raise RuntimeError(payload.stderr.decode())
    (OUT / 'guest-results.tar.gz').write_bytes(payload.stdout)
    with tarfile.open(fileobj=io.BytesIO(payload.stdout), mode='r:gz') as tar:
        members = tar.getmembers()
        if any(m.name.startswith('/') or '..' in Path(m.name).parts or not (m.isfile() or m.isdir()) for m in members):
            raise RuntimeError('Unexpected guest result archive entry')
        tar.extractall(OUT / 'guest-results')
    before = json.loads((LAB / 'host-before.json').read_text())
    pods = kube('get', 'pods', '-n', 'accelerator-system')
    def pod_identities(values):
        return {x['metadata']['uid']: {'name': x['metadata']['name'], 'phase': x['status']['phase'],
            'containers': [(c['name'], c['restartCount'], c['ready']) for c in x['status'].get('containerStatuses', [])]} for x in values['items']}
    host_checks = {'bootUnchanged': before['bootId'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        'cmdlineUnchanged': before['cmdline'] == Path('/proc/cmdline').read_text().strip(),
        'systemPackagesUnchanged': before['dpkgStatusSha256'] == hashlib.sha256(Path('/var/lib/dpkg/status').read_bytes()).hexdigest(),
        'cardDriversUnchanged': before['driverBindings'] == {b: (Path('/sys/bus/pci/devices') / b / 'driver').resolve().name for b in before['driverBindings']},
        'existingPodsUnchanged': pod_identities(json.loads(before['commands']['pods']['stdout'])) == pod_identities(pods)}
    for key, cmd in [('links', ['ip', '-j', 'link']), ('routes', ['ip', '-j', 'route'])]:
        now = json.loads(subprocess.run(cmd, text=True, capture_output=True, check=True).stdout)
        host_checks[key + 'Unchanged'] = now == json.loads(before['commands'][key]['stdout'])
    if not all(host_checks.values()):
        raise RuntimeError('Host invariants changed: ' + str(host_checks))
    summary.update(status='PASS', hostChecks=host_checks, evidenceDirectory=str(OUT),
                   finishedAt=dt.datetime.now(dt.timezone.utc).isoformat())
    write('summary.json', summary)
    (LAB / 'validation-summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n')
    print('VALIDATION_PASS', OUT / 'summary.json', flush=True)

if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        write('failure.json', {'status': 'FAIL', 'error': str(error), 'evidenceDirectory': str(OUT)})
        raise
