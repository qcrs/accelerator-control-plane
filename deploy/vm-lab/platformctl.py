#!/usr/bin/env python3
"""Connect the prepared Ubuntu VM to the existing platform and workbench."""
import argparse
import base64
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile
import threading

from vmctl import config, running, ssh_args, state

LAB = Path(__file__).resolve().parents[2] / 'dist/ubuntu-client-vm-20261210'
REPO = LAB.parent.parent
OUT = LAB / 'platform'
NAMESPACE = 'accelerator-vm-demo'
GUEST = '/home/ubuntu/accelerator-platform'
HOST_CONFIG = OUT / 'config.host.json'
LABEL = {'accelerator.qcrs.io/vm-demo': '20261210'}
sys.path.insert(0, str(REPO))


def run(argv, **kwargs):
    return subprocess.run([str(v) for v in argv], check=True, **kwargs)


def kube(*args, obj=None):
    p = run(['kubectl', '--request-timeout=20s', *args], input=None if obj is None else json.dumps(obj),
            text=True, capture_output=True, timeout=40)
    return p.stdout


def obj(*args):
    return json.loads(kube(*args, '-o', 'json'))


def save(path, value, private=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if private:
        path.parent.chmod(0o700)
    temp = path.with_name('.' + path.name + '.new')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temp.chmod(0o600 if private else 0o644)
    temp.replace(path)


def ssh(cmd, *, payload=None, timeout=60):
    return run(ssh_args(config()) + [cmd], input=payload, text=True, capture_output=True, timeout=timeout)


def identity():
    pods = obj('get', 'pods', '-n', 'accelerator-system')['items']
    drivers = {}
    for device in ['0000:81:00.0', '0000:84:00.0']:
        path = Path('/sys/bus/pci/devices') / device / 'driver'
        drivers[device] = path.resolve().name if path.exists() else None
    return {'bootId': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'kernel': os.uname().release, 'drivers': drivers,
            'pods': {p['metadata']['name']: {'uid': p['metadata']['uid'],
                      'containers': [{'name': c['name'], 'imageID': c.get('imageID'),
                                      'restarts': c.get('restartCount'), 'ready': c.get('ready')}
                                     for c in p.get('status', {}).get('containerStatuses', [])]}
                     for p in pods}}


def require_vm():
    if not running(state()):
        raise RuntimeError('Ubuntu VM is stopped. Start it using the previously scoped KVM command first.')


def provision_namespace():
    existing = kube('get', 'namespace', NAMESPACE, '--ignore-not-found', '-o', 'json')
    if existing and json.loads(existing)['metadata'].get('labels', {}).get(next(iter(LABEL))) != '20261210':
        raise RuntimeError('Refusing to change an existing namespace without this lab ownership label')
    raw = kube('create', '--dry-run=client', '-f', REPO / 'demo/rbac-v3.yaml', '-o', 'json').strip()
    template = []
    decoder = json.JSONDecoder()
    while raw:
        item, end = decoder.raw_decode(raw)
        template.extend(item['items'] if item.get('kind') == 'List' else [item])
        raw = raw[end:].strip()
    resources = [{'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': NAMESPACE, 'labels': LABEL}}]
    for item in template:
        # Reuse the installed read roles; do not replace any shared role.
        if item['kind'] == 'ClusterRole' or (item['kind'] == 'Role' and item['metadata'].get('namespace') == 'accelerator-system'):
            continue
        item = copy.deepcopy(item)
        meta = item['metadata']
        meta.setdefault('labels', {}).update(LABEL)
        if meta.get('namespace') == 'accelerator-demo-v3':
            meta['namespace'] = NAMESPACE
        for subject in item.get('subjects', []):
            if subject.get('namespace') == 'accelerator-demo-v3':
                subject['namespace'] = NAMESPACE
        if item['kind'] == 'ClusterRoleBinding':
            meta['name'] = 'accelerator-vm-demo-reader'
        if item['kind'] == 'RoleBinding' and meta.get('namespace') == 'accelerator-system':
            meta['name'] = 'demo-system-reader-vm-20261210'
        resources.append(item)
    manifest = {'apiVersion': 'v1', 'kind': 'List', 'items': resources}
    save(OUT / 'resources.json', manifest)
    print(kube('apply', '-f', '-', obj=manifest), flush=True)


def credentials():
    base = json.loads((REPO / 'bin/demo/credentials-v3/demo-operator.json').read_text())
    base['clusters'][0]['cluster']['server'] = 'https://127.0.0.1:6443'
    for role in ['demo-operator', 'demo-monitor']:
        token = kube('create', 'token', role, '-n', NAMESPACE, '--duration=24h').strip()
        host = copy.deepcopy(base)
        host['users'] = [{'name': role, 'user': {'token': token}}]
        host['contexts'] = [{'name': role, 'context': {'cluster': host['clusters'][0]['name'], 'user': role, 'namespace': NAMESPACE}}]
        host['current-context'] = role
        save(OUT / 'credentials' / (role + '.json'), host, True)
        guest = copy.deepcopy(host)
        guest['clusters'][0]['cluster'].update(server='https://10.0.2.2:6443', **{'tls-server-name': '127.0.0.1'})
        # The VM NAT gateway maps to the host. CA verification remains enabled;
        # TLS uses the existing host API certificate's 127.0.0.1 SAN.
        path = GUEST + '/credentials/' + role + '.json'
        code = 'import json,os;from pathlib import Path;p=Path(' + repr(path) + ');p.parent.mkdir(parents=True,exist_ok=True);p.parent.chmod(0o700);p.write_text(' + repr(json.dumps(guest)) + ');p.chmod(0o600)'
        ssh('python3 -', payload=code)
        part = token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))
        print(role + ' credential expires ' + dt.datetime.fromtimestamp(claims['exp'], dt.timezone.utc).isoformat(), flush=True)


def refresh_credentials():
    path = OUT / 'credentials/demo-operator.json'
    if not path.exists():
        raise RuntimeError('Run prepare first')
    token = json.loads(path.read_text())['users'][0]['user']['token']
    part = token.split('.')[1]
    expiry = json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))['exp']
    if expiry - dt.datetime.now(dt.timezone.utc).timestamp() < 3600:
        credentials()


def client_config(guest=False):
    cfg = json.loads((REPO / 'bin/demo/config.v3.json').read_text())
    cfg.update(namespace=NAMESPACE, workspaceRoot=GUEST if guest else str(REPO),
               results='results' if guest else str(OUT / 'results-host'),
               references='bin/demo/references' if guest else str(REPO / 'bin/demo/references'),
               topology='Same-host isolated TCP')
    for backend, ports in [('corex', (64151, 64152)), ('mlu', (64251, 64252))]:
        c = cfg['backends'][backend]
        for key in ['forwardPid', 'serverLogFile', 'runtimeLogPid']:
            c.pop(key, None)
        address = '10.0.2.2' if guest else '127.0.0.1'
        c.update(computeEndpoint=f'{address}:{ports[0]}', observationURL=f'http://{address}:{ports[1]}')
    return cfg


def bundle():
    stage = OUT / 'bundle'
    stage.mkdir(parents=True, exist_ok=True)
    def copytree(src, dest):
        shutil.copytree(src, stage / dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__'))
    copytree(REPO / 'demo', 'demo')
    copytree(REPO / 'examples/compute-suite', 'examples/compute-suite')
    copytree(REPO / 'bin/demo/wheels', 'bin/demo/wheels')
    for name in ['demo.sh', 'bin/demo/get-pip.py']:
        dest = stage / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / name, dest)
    tools = stage / 'bin/tools'
    tools.mkdir(parents=True, exist_ok=True)
    # Reuse the exact multicall kubectl used by the existing CLI image.
    shutil.copy2(Path('/var/lib/rancher/k3s/data/current/bin/kubectl').resolve(), tools / 'kubectl')
    for source in (REPO / 'bin/demo/references').iterdir():
        if not source.is_dir() or not source.name.startswith(('transformer-', 'kmeans-')) or 'before-' in source.name:
            continue
        dest = stage / 'bin/demo/references' / source.name
        dest.mkdir(parents=True, exist_ok=True)
        for p in source.iterdir():
            if p.name == 'manifest.json' or (source.name.startswith('transformer-') and (p.name in {'prefill.f32', 'decode.f32'} or p.name.startswith('cache-L'))) or (source.name.startswith('kmeans-') and p.name in {'centroids.f32', 'feature_stats.f32', 'distances.f32', 'labels.i32'}):
                shutil.copy2(p, dest / p.name)
    for p in (stage / 'demo/jobs').glob('*.json'):
        value = json.loads(p.read_text())
        if value.get('kind') == 'AcceleratorWorkload':
            value['metadata']['namespace'] = NAMESPACE
            save(p, value)
    save(stage / 'bin/demo/config.vm.json', client_config(True))
    (stage / 'platform.sh').write_text('''#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
export PATH="$PWD/bin/tools:$PATH"
export KUBECONFIG="$PWD/credentials/demo-operator.json"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2
export TERM=${TERM:-xterm-256color}
if [[ "$TERM" == dumb ]]; then export TERM=xterm-256color; fi
if (( $# == 0 )); then set -- interactive --mode managed; fi
exec ./demo.sh --config bin/demo/config.vm.json --lang zh "$@"
''')
    (stage / 'platform.sh').chmod(0o755)
    archive = OUT / 'platform-client.tar.gz'
    with tarfile.open(archive, 'w:gz', compresslevel=1) as tar:
        for p in stage.iterdir():
            tar.add(p, arcname=p.name)
    print('Prepared offline platform client bundle: ' + str(archive.stat().st_size // 1024**2) + ' MiB', flush=True)
    return archive


def attach_logs():
    from demo.lifecycle import attach_runtime_logs
    from demo.system import System
    from demo.verification import write
    os.environ['KUBECONFIG'] = str(OUT / 'credentials/demo-operator.json')
    s = System(HOST_CONFIG)
    attach_runtime_logs(s, OUT / 'observer-host')
    write(HOST_CONFIG, s.portable_config(HOST_CONFIG))
    code = f'''import os
os.chdir({GUEST!r})
os.environ['PATH']=os.getcwd()+'/bin/tools:'+os.environ['PATH']
os.environ['KUBECONFIG']=os.getcwd()+'/credentials/demo-operator.json'
from demo.system import System
from demo.lifecycle import attach_runtime_logs
from demo.verification import write
s=System('bin/demo/config.vm.json')
attach_runtime_logs(s,'bin/demo/observer')
write('bin/demo/config.vm.json',s.portable_config('bin/demo/config.vm.json'))
print('Guest Runtime log subscriptions ready')
'''
    print(ssh('cd ' + GUEST + ' && bin/demo/venv/bin/python -', payload=code).stdout, flush=True)


def prepare():
    require_vm()
    OUT.mkdir(parents=True, exist_ok=True)
    save(OUT / 'host-before.json', identity())
    provision_namespace()
    archive = bundle()
    ssh('mkdir -p ' + GUEST)
    with archive.open('rb') as data:
        p = subprocess.run(ssh_args(config()) + ['tar -xzf - -C ' + GUEST], stdin=data, capture_output=True, timeout=300)
    if p.returncode:
        raise RuntimeError(p.stderr.decode())
    print('Installing the existing pinned CLI dependencies offline inside the VM', flush=True)
    p = ssh('cd ' + GUEST + ' && bash demo/bootstrap.sh --offline', timeout=240)
    (OUT / 'guest-bootstrap.log').write_text(p.stdout + p.stderr)
    credentials()
    save(HOST_CONFIG, client_config())
    (OUT / 'results-host').mkdir(exist_ok=True)
    ssh('mkdir -p ' + GUEST + '/results')
    attach_logs()
    save(OUT / 'host-after-prepare.json', identity())
    print('Platform VM client prepared. Namespace: ' + NAMESPACE, flush=True)


def sync_results():
    (OUT / 'results-host').mkdir(parents=True, exist_ok=True)
    # No --delete: mirror only the VM-owned result tree, retaining host files.
    shell = shlex.join(ssh_args(config())[:-1])
    target = ssh_args(config())[-1] + ':' + GUEST + '/results/'
    return run(['rsync', '-rt', '--quiet', '-e', shell, target, OUT / 'results-host'],
               text=True, capture_output=True, timeout=45)


def client(args):
    require_vm()
    refresh_credentials()
    argv = ssh_args(config())
    command = 'cd ' + GUEST + ' && exec ./platform.sh'
    if args:
        command += ' ' + shlex.join(args)
    if not args or args[0] in {'interactive', 'monitor', 'observe'}:
        argv.insert(-1, '-t')
    return subprocess.call(argv + [command], env=dict(os.environ, TERM=os.environ.get('TERM') or 'xterm-256color'))


def server(args):
    require_vm()
    refresh_credentials()
    sync_results()
    stopped = threading.Event()
    def mirror():
        while not stopped.wait(3):
            try:
                sync_results()
            except Exception as error:
                (OUT / 'result-sync-error.log').write_text(str(error) + '\n')
    thread = threading.Thread(target=mirror, daemon=True)
    thread.start()
    env = dict(os.environ, KUBECONFIG=str(OUT / 'credentials/demo-operator.json'),
               TERM='xterm-256color' if os.environ.get('TERM') in {None, 'dumb'} else os.environ['TERM'],
               OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='2')
    try:
        return subprocess.call([REPO / 'demo.sh', '--config', HOST_CONFIG, '--lang', 'zh',
                                *(args or ['interactive', '--mode', 'managed'])], cwd=REPO, env=env)
    finally:
        stopped.set()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['prepare', 'client', 'server', 'sync', 'refresh'])
    p.add_argument('args', nargs=argparse.REMAINDER)
    a = p.parse_args()
    if a.action == 'prepare':
        prepare()
    elif a.action == 'refresh':
        credentials()
    elif a.action == 'sync':
        sync_results()
    elif a.action == 'client':
        return client(a.args)
    else:
        return server(a.args)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as error:
        print('Command failed: ' + str(error.cmd[:5]), file=sys.stderr)
        print((error.stderr or '')[-3000:], file=sys.stderr)
        sys.exit(error.returncode)
