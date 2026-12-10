#!/usr/bin/env python3
"""Build the controller and CLI inside this VM, using only imported inputs."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
PLATFORM=ROOT.parent
EVIDENCE=PLATFORM/'evidence'
sys.path.insert(0,str(ROOT))
from demo.verification import write


def environment():
    env=dict(os.environ)
    env.update(PATH=str(PLATFORM/'tools/bin')+':'+str(PLATFORM/'tools/go/bin')+':'+env['PATH'],
               LD_LIBRARY_PATH=str(PLATFORM/'tools/lib'),DOCKER_HOST='unix:///run/accelerator-build-docker.sock',
               DOCKER_BUILDKIT='0',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='2')
    return env


def command(argv,**kwargs):
    return subprocess.run([str(x) for x in argv],cwd=ROOT,env=environment(),check=True,**kwargs)


def record(name,status,detail):
    path=ROOT/'bin/demo/environment.json'
    value=json.loads(path.read_text()) if path.exists() else {'host':os.uname().nodename,'stages':[]}
    value['stages'].append(dict(name=name,status=status,at=dt.datetime.now(dt.timezone.utc).isoformat(),detail=detail))
    write(path,value)
    print(name,status,detail,flush=True)


def main():
    EVIDENCE.mkdir(parents=True,exist_ok=True)
    cfg_path=ROOT/'bin/demo/config.vm-local.json'
    cfg=json.loads(cfg_path.read_text())
    for path in (ROOT/'demo/jobs').glob('*.json'):
        value=json.loads(path.read_text())
        if value.get('kind')=='AcceleratorWorkload':
            value['metadata']['namespace']=cfg['namespace'];write(path,value)
    digest=hashlib.sha256()
    for name in ['go.mod','go.sum','Dockerfile.offline','.dockerignore']:
        path=ROOT/name;digest.update(name.encode()+b'\0'+path.read_bytes())
    for folder in ['api','cmd','internal','config','demo','deploy','vendor','examples/compute-suite']:
        for p in sorted((ROOT/folder).rglob('*')):
            if p.is_file() and '__pycache__' not in p.parts and p.name!='config.vm-local.template.json':
                digest.update(str(p.relative_to(ROOT)).encode()+b'\0'+p.read_bytes())
    source=digest.hexdigest()
    write(ROOT/'bin/demo/environment.json',{'host':os.uname().nodename,'sourceSha256':source,'stages':[]})
    manager='accelerator-control-plane:vm-local-'+source[:12]
    cfg['cliImage']='accelerator-demo-cli:vm-local-'+source[:12]
    write(cfg_path,cfg)
    record('控制层源码编译与镜像构建','Running','VM Docker; golang:1.26.5-bookworm; vendored modules; network=none')
    with (EVIDENCE/'manager-build.log').open('w') as log:
        command(['docker','build','--pull=false','--network=none','-f','Dockerfile.offline','-t',manager,'.'],stdout=log,stderr=subprocess.STDOUT)
    image=json.loads(command(['docker','image','inspect',manager],capture_output=True,text=True).stdout)[0]
    record('控制层源码编译与镜像构建','Succeeded',manager+' '+image['Id'])
    container=command(['docker','create',manager],capture_output=True,text=True).stdout.strip()
    try:command(['docker','cp',container+':/manager',ROOT/'bin/manager'])
    finally:command(['docker','rm',container],capture_output=True)
    record('平台 CLI 镜像构建','Running',cfg['cliImage'])
    with (EVIDENCE/'cli-build.log').open('w') as log:
        command([ROOT/'bin/demo/venv/bin/python','-m','demo.build_images','--config',cfg_path,
                 '--out',ROOT/'bin/demo/vm-image-build','--kinds','cli'],stdout=log,stderr=subprocess.STDOUT)
    cli=json.loads(command(['docker','image','inspect',cfg['cliImage']],capture_output=True,text=True).stdout)[0]
    record('平台 CLI 镜像构建','Succeeded',cfg['cliImage']+' '+cli['Id'])
    archive=PLATFORM/'images/vm-built-images.tar'
    command(['docker','save','-o',archive,manager,cfg['cliImage']])
    command(['sudo',PLATFORM/'tools/bin/k3s','ctr','--namespace','k8s.io','images','import','--platform','linux/arm64',archive],
            stdout=(EVIDENCE/'built-image-import.log').open('w'),stderr=subprocess.STDOUT)
    record('镜像导入 VM containerd','Succeeded','Controller and CLI imported; workload/client images imported by bootstrap')
    build=dict(sourceSha256=source,managerImage=manager,managerImageID=image['Id'],cliImage=cfg['cliImage'],cliImageID=cli['Id'],
               binarySha256=hashlib.sha256((ROOT/'bin/manager').read_bytes()).hexdigest(),host=os.uname().nodename)
    write(PLATFORM/'build-summary.json',build)
    print('VM_LOCAL_BUILD PASS',flush=True)


if __name__=='__main__':main()
