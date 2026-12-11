#!/usr/bin/env python3
"""Validate target topology and generate local configuration before installing."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from demo.deployment import render
from demo.verification import write


def apply_registry(registry, previous, kube):
    """Never edit or retire a live connection behind an immutable Lease."""
    actual = {e['metadata']['name']: e for e in json.loads(kube('get','acceleratorendpoints','-o','json'))['items']}
    desired = {e['metadata']['name']: e for e in registry['items'] if e['kind']=='AcceleratorEndpoint'}
    old_names = {e['metadata']['name'] for e in previous.get('items',[]) if e['kind']=='AcceleratorEndpoint'}
    retired = old_names-desired.keys()
    changed = retired | {name for name,e in desired.items() if name in actual and actual[name]['spec'] != e['spec']}
    leases = json.loads(kube('get','acceleratorleases','-A','-o','json'))['items']
    active = [lease['metadata']['name'] for lease in leases
              if lease.get('status',{}).get('phase') not in {'Released','Expired','Failed'}
              and any(t.get('endpointName') in changed for t in lease['spec']['targets'])]
    if active:raise ValueError('Drain before changing target connections; active Leases: '+','.join(active))
    if changed:
        claims=json.loads(kube('get','leases.coordination.k8s.io','-A','-o','json'))['items']
        held=[c['metadata']['name'] for c in claims if c['metadata'].get('annotations',{}).get('accelerator.qcrs.io/endpoint') in changed and c.get('spec',{}).get('holderIdentity')]
        if held:raise ValueError('Drain before changing target connections; outstanding Endpoint Claims: '+','.join(held))
    for name in sorted(retired & actual.keys()):
        kube('patch','acceleratorendpoint',name,'--type=merge','-p',json.dumps({'spec':{'unschedulable':True}}))
    old_pools = {r['metadata']['name'] for r in previous.get('items',[]) if r['kind']=='AcceleratorPool'}
    new_pools = {r['metadata']['name'] for r in registry['items'] if r['kind']=='AcceleratorPool'}
    for name in sorted(old_pools-new_pools):
        kube('patch','acceleratorpool',name,'--type=merge','-p',json.dumps({'spec':{'unschedulable':True}}))
    return kube('apply','--server-side','--field-manager=vm-local-bootstrap','-f','-',body=json.dumps(registry))


def configure(platform, targets=None, template=None, check=False, apply=False):
    platform = Path(platform).resolve()
    targets = Path(targets) if targets else platform/('targets.local.json' if (platform/'targets.local.json').is_file() else 'targets.json')
    current = ROOT/'bin/demo/config.vm-local.json'
    template = Path(template) if template else (current if current.is_file() else ROOT/'demo/config.vm-local.template.json')
    cfg, registry = render(json.loads(template.read_text()), json.loads(targets.read_text()))
    cfg.update(workspaceRoot='../..', results='results', deploymentEvidence='bin/demo/environment.json', sourceBuildEnabled=True)
    for entry in cfg['backends'].values():
        if not (platform/'credentials/remote-runtime-reader.json').is_file():
            entry.pop('runtimeKubeconfig', None)
    if not check:
        if apply:
            from deploy import kube
            old_path=platform/'targets.json.active'
            previous=json.loads(old_path.read_text()) if old_path.is_file() else {'items':[]}
            apply_registry(registry,previous,kube)
        write(platform/'targets.json.active', registry)
        write(current, cfg)
    return {'targets': str(targets.resolve()), 'backends': list(cfg['backends']),
            'endpoints': [t for b in cfg['backends'].values() for t in b['targets']], 'written': not check}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--platform-root', type=Path, default=Path(os.environ.get('ACCELERATOR_PLATFORM_ROOT', ROOT.parent)))
    p.add_argument('--targets', type=Path)
    p.add_argument('--template', type=Path)
    p.add_argument('--check', action='store_true')
    p.add_argument('--apply', action='store_true', help='Apply target changes to the installed control plane without rebuilding')
    args = p.parse_args()
    if args.check and args.apply:p.error('--check and --apply cannot be combined')
    print(json.dumps(configure(args.platform_root, args.targets, args.template, args.check, args.apply), indent=2))


if __name__ == '__main__':main()
