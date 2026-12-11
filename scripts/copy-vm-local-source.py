#!/usr/bin/env python3
"""Copy source/offline Python inputs through SSH, preserving deployed configuration."""
import argparse
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'deploy/vm-lab'))
from settings import LAB, guest_root
from vmctl import config, ssh_args


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--targets',type=Path,help='Optional targets.local.json for a newly staged installation')
    p.add_argument('--template',type=Path,help='Image/ABI template, required together with --targets')
    args=p.parse_args()
    if bool(args.targets)!=bool(args.template):p.error('--targets and --template must be provided together')
    archive=LAB/'local-platform-assets/source.tar.gz'
    archive.parent.mkdir(parents=True,exist_ok=True)
    names=['api','cmd','config','internal','runtime','demo','scripts','deploy','examples/compute-suite',
           'go.mod','go.sum','Makefile','Dockerfile','Dockerfile.offline','.dockerignore','demo.sh','demo-docker.sh',
           'bin/demo/wheels','bin/demo/get-pip.py']
    def filter_(info):
        path=Path(info.name)
        if any(part in {'__pycache__','.git','credentials','results'} for part in path.parts):return None
        if '.local.' in path.name or path.name.startswith('config.host.'):return None
        return info
    with tarfile.open(archive,'w:gz',compresslevel=1,dereference=True) as tar:
        for name in names:tar.add(ROOT/name,arcname=name,filter=filter_)
        if args.targets:
            tar.add(args.targets,arcname='targets.local.json')
            tar.add(args.template,arcname='demo/config.vm-local.template.json')
    target=guest_root()+'/source'
    subprocess.run(ssh_args(config())+['mkdir -p '+shlex.quote(target)],check=True)
    with archive.open('rb') as data:
        subprocess.run(ssh_args(config())+['tar -xzf - -C '+shlex.quote(target)],stdin=data,check=True,timeout=180)
    # Credentials, topology, references, and runtime state are installation
    # inputs. Updating code must not replace them with host-specific defaults.
    if args.targets:
        root=guest_root()
        command='mv '+shlex.quote(target+'/targets.local.json')+' '+shlex.quote(root+'/targets.local.json')
        subprocess.run(ssh_args(config())+[command],check=True,timeout=30)
    print('Source staged at '+target+'; existing credentials and deployed target configuration retained.')


if __name__=='__main__':main()
