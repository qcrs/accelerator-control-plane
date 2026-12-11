#!/usr/bin/env python3
"""Plan or execute drain/uninstall of this dedicated client installation."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

from installation import ROOT, PLATFORM

UNITS = ('accelerator-vm-k3s.service', 'accelerator-build-docker.service')
TERMINAL = {'AcceleratorWorkload': {'Succeeded', 'Failed'},
            'AcceleratorLease': {'Released', 'Expired', 'Failed'}}


def kube(*args):
    return subprocess.run(['sudo', str(PLATFORM/'tools/bin/k3s'), 'kubectl', '--kubeconfig',
                           str(PLATFORM/'credentials/admin.yaml'), '--request-timeout=20s', *args],
                          text=True, capture_output=True, check=True, timeout=30).stdout


def active_resources(items):
    return [{'kind': r['kind'], 'namespace': r['metadata'].get('namespace'), 'name': r['metadata']['name'],
             'phase': r.get('status', {}).get('phase', 'Unknown')} for r in items
            if r['kind'] in TERMINAL and r.get('status', {}).get('phase') not in TERMINAL[r['kind']]]


def targets():
    path = PLATFORM/'targets.json.active'
    if not path.is_file():raise ValueError('No installed target registry; run configure first')
    return [r['metadata']['name'] for r in json.loads(path.read_text())['items'] if r['kind'] == 'AcceleratorEndpoint']


def busy():
    active = active_resources(json.loads(kube('get', 'acceleratorworkloads,acceleratorleases', '-A', '-o', 'json'))['items'])
    for claim in json.loads(kube('get','leases.coordination.k8s.io','-A','-o','json'))['items']:
        if claim['metadata'].get('annotations',{}).get('accelerator.qcrs.io/endpoint') and claim.get('spec',{}).get('holderIdentity'):
            active.append(dict(kind='EndpointClaim',namespace=claim['metadata']['namespace'],name=claim['metadata']['name'],phase='Held'))
    for pod in json.loads(kube('get', 'pods', '-A', '-l', 'accelerator.qcrs.io/demo-run', '-o', 'json'))['items']:
        if pod.get('status', {}).get('phase') not in {'Succeeded', 'Failed'}:
            active.append({'kind': 'Pod', 'namespace': pod['metadata']['namespace'], 'name': pod['metadata']['name'], 'phase': pod.get('status', {}).get('phase', 'Unknown')})
    return active


def verify_units():
    if not (PLATFORM/'installation.json').is_file():
        raise ValueError('No installation receipt. Re-run the target-local bootstrap to register this installation.')
    marker = '# Accelerator installation: '+str(PLATFORM)
    paths = [Path('/etc/systemd/system')/name for name in UNITS]
    for path in paths:
        if path.is_symlink() or not path.is_file() or marker not in path.read_text().splitlines():
            raise ValueError('Service ownership does not match this installation: '+str(path))
    return paths


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['status', 'drain', 'uncordon', 'uninstall'])
    p.add_argument('--execute', action='store_true', help='Apply the printed plan; default is read-only')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--timeout', type=float, default=120)
    args = p.parse_args(argv)
    names = targets()
    active = busy()
    plan = dict(action=args.action, targets=names, active=active, services=list(UNITS),
                preserve=['Runtime servers', 'drivers', 'VM disks', 'results', 'credentials', 'Docker/K3s data'],
                execute=bool(args.execute and not args.dry_run))
    print(json.dumps(plan, indent=2), flush=True)
    if args.action == 'status' or not plan['execute']:return 0
    if args.action == 'uninstall':verify_units()
    if args.action in {'drain', 'uninstall', 'uncordon'}:
        patch = json.dumps({'spec': {'unschedulable': args.action != 'uncordon'}})
        registry=json.loads((PLATFORM/'targets.json.active').read_text())
        pools=[v['metadata']['name'] for v in registry['items'] if v['kind']=='AcceleratorPool']
        # Cordon pools, preserving Endpoint generation and bound connection
        # health for work that is already running.
        for name in pools:kube('patch', 'acceleratorpool', name, '--type=merge', '-p', patch)
    if args.action == 'uncordon':return 0
    deadline = time.monotonic()+args.timeout
    while True:
        active = busy()
        if not active:break
        if time.monotonic() >= deadline:
            raise RuntimeError('Drain timed out; targets remain unschedulable; active work and services retained: '+json.dumps(active))
        time.sleep(1)
    if args.action == 'uninstall':
        # Remove only units whose installation marker was checked above. Data
        # and accelerator-host runtimes are intentionally retained for reinstall.
        paths = verify_units()
        subprocess.run(['sudo', 'systemctl', 'disable', '--now', *UNITS], check=True)
        for path in paths:subprocess.run(['sudo', 'unlink', str(path)], check=True)
        subprocess.run(['sudo', 'systemctl', 'daemon-reload'], check=True)
    print('Drained; active workload/lease ledger is empty. '+('Client services removed; data retained.' if args.action == 'uninstall' else 'Targets remain unschedulable.'))
    return 0


if __name__ == '__main__':sys.exit(main())
