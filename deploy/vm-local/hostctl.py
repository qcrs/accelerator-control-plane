#!/usr/bin/env python3
"""Optional host SSH adapter. The platform and Server Observer work without KVM."""
import argparse
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'deploy/vm-lab'))
import platformctl as common
from settings import LAB, config, guest_root, server_config
from vmctl import ssh_args

OUT = LAB/'local-platform'


def ssh(command, **kwargs):
    return subprocess.run(ssh_args(config())+[command], check=True, capture_output=True, text=True, **kwargs)


def save_private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_text(json.dumps(value, indent=2)+'\n')
    path.chmod(0o600)


def refresh_build_evidence():
    text = ssh('cat '+shlex.quote(guest_root()+'/source/bin/demo/environment.json'), timeout=15).stdout
    json.loads(text)
    with tempfile.NamedTemporaryFile(mode='w', dir=OUT, prefix='.environment-', delete=False) as stream:
        stream.write(text)
        temporary = stream.name
    os.replace(temporary, OUT/'environment.json')


def connect():
    cfg = config()
    platform = guest_root(cfg)
    guest = platform+'/source'
    OUT.mkdir(parents=True, exist_ok=True)
    ssh('cd '+shlex.quote(guest)+' && bin/demo/venv/bin/python deploy/vm-local/refresh.py')
    ready = json.loads(ssh('cat '+shlex.quote(platform+'/deployment-summary.json')).stdout)
    if ready.get('result') not in {'READY', 'DEGRADED'}:
        raise RuntimeError('Client deployment is not ready; inspect its deployment summary')
    state_path = OUT/'api-forward.json'
    forwarding = json.loads(state_path.read_text()) if state_path.exists() else {}
    port = int(cfg.get('apiForwardPort', 7443))
    remote_port = int(cfg.get('guestAPIPort', 6443))
    mapping = f'127.0.0.1:{port}:127.0.0.1:{remote_port}'
    alive = False
    if forwarding.get('pid'):
        try:
            cmd = Path('/proc/'+str(forwarding['pid'])+'/cmdline').read_bytes().split(b'\0')
            alive = Path(cmd[0].decode()).name == 'ssh' and mapping.encode() in cmd
        except OSError:pass
    if not alive:
        with socket.socket() as probe:probe.bind(('127.0.0.1', port))
        argv = ssh_args(cfg)
        argv = argv[:-1]+['-N', '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=15',
                         '-o', 'ServerAliveCountMax=3', '-L', mapping, argv[-1]]
        with (OUT/'api-forward.log').open('a') as log:
            p = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        state_path.write_text(json.dumps(dict(pid=p.pid, port=port, argv=argv), indent=2)+'\n')
        time.sleep(.3)
        if p.poll() is not None:raise RuntimeError('SSH API forward failed; inspect '+str(OUT/'api-forward.log'))
    credentials = json.loads(ssh('cat '+shlex.quote(platform+'/credentials/demo-operator.json')).stdout)
    credentials['clusters'][0]['cluster']['server'] = 'https://127.0.0.1:'+str(port)
    save_private(OUT/'credentials/demo-operator.json', credentials)
    value = json.loads(ssh('cat '+shlex.quote(guest+'/bin/demo/config.vm-local.json')).stdout)
    value.update(workspaceRoot=str(ROOT), results=str(OUT/'results-host'), references=str(ROOT/'bin/demo/references'),
                 deploymentEvidence=str(OUT/'environment.json'))
    # Host-local listener addresses and optional logs are an explicit access
    # view. Never guess them from a guest NAT gateway or fixed backend ports.
    try:host = json.loads(server_config().read_text())
    except ValueError:host = {'backends': {}}
    for backend, entry in value['backends'].items():
        local = host.get('backends', {}).get(backend, {})
        for key in ('computeEndpoint', 'observationURL', 'serverLogFile', 'runtimeKubeconfig', 'runtimeNamespace'):
            if local.get(key):entry[key] = local[key]
        if local.get('targets'):entry['targets'] = local['targets']
        elif local.get('computeEndpoint'):
            entry['targets'] = [dict(id=local.get('endpointName', backend), backend=backend,
                                     computeEndpoint=local['computeEndpoint'], observationURL=local.get('observationURL'))]
        entry.pop('runtimeLogPid', None)
    (OUT/'config.host.json').write_text(json.dumps(value, indent=2)+'\n')
    refresh_build_evidence()
    env = dict(os.environ, KUBECONFIG=str(OUT/'credentials/demo-operator.json'))
    nodes = json.loads(subprocess.run(['kubectl', 'get', 'nodes', '-o', 'json'], capture_output=True, text=True, check=True, env=env).stdout)
    expected = cfg.get('platformNodeName') or ready.get('nodeName') or ready.get('host')
    if expected and not any(n['metadata']['name'] == expected for n in nodes['items']):
        raise RuntimeError('Connected API does not contain the configured client node '+expected)
    (OUT/'ready.json').write_text(json.dumps(dict(ready, hostAPI=f'https://127.0.0.1:{port}', guestSource=guest), indent=2)+'\n')
    print('Connected to client control plane at '+cfg['sshHost']+'; guest source: '+guest, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['connect', 'client', 'server', 'sync'])
    p.add_argument('args', nargs=argparse.REMAINDER)
    args = p.parse_args()
    if args.action == 'server':return common.server(args.args)
    if args.action == 'connect':connect();return 0
    if config().get('legacyClientOnly'):
        return common.client(args.args) if args.action == 'client' else common.sync_results()
    guest = guest_root()+'/source'
    if args.action == 'sync':
        common.OUT, common.GUEST = OUT, guest
        result = common.sync_results()
        refresh_build_evidence()
        return result.returncode
    # Client entry needs only SSH. It never creates a Kubernetes API tunnel.
    argv = ssh_args(config())
    if sys.stdin.isatty() and (not args.args or args.args[0] in {'interactive', 'observe', 'monitor'}):argv.insert(-1, '-t')
    command = 'cd '+shlex.quote(guest)+' && exec env ACCELERATOR_CLIENT_ENTRY=ssh bash deploy/vm-local/platform.sh'
    if args.args:command += ' '+shlex.join(args.args)
    return subprocess.call(argv+[command], env=dict(os.environ, TERM=os.environ.get('TERM') or 'xterm-256color'))


if __name__ == '__main__':sys.exit(main())
