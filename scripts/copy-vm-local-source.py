#!/usr/bin/env python3
"""Copy source and offline Python/reference inputs, excluding credentials."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / 'dist/ubuntu-client-vm-20261210'
sys.path.insert(0,str(ROOT/'deploy/vm-lab'))
from vmctl import config,ssh_args

archive=LAB/'local-platform-assets/source.tar.gz'
names=['api','cmd','config','internal','runtime','demo','scripts','deploy','examples/compute-suite',
       'go.mod','go.sum','Makefile','Dockerfile','Dockerfile.offline','.dockerignore','demo.sh','demo-docker.sh',
       'bin/demo/wheels','bin/demo/get-pip.py']
def filter_(info):
    parts=Path(info.name).parts
    if '__pycache__' in parts or '.git' in parts:return None
    return info
with tarfile.open(archive,'w:gz',compresslevel=1) as tar:
    for name in names:
        tar.add(ROOT/name,arcname=name,filter=filter_)
target='/home/ubuntu/accelerator-platform-local'
subprocess.run(ssh_args(config())+['mkdir -p '+target+'/source'],check=True)
with archive.open('rb') as data:
    subprocess.run(ssh_args(config())+['tar -xzf - -C '+target+'/source'],stdin=data,check=True,timeout=180)
command='cp -a '+target+'/vendor '+target+'/source/vendor && mkdir -p '+target+'/source/bin/demo/references && rsync -a /home/ubuntu/accelerator-platform/bin/demo/references/ '+target+'/source/bin/demo/references/ && chmod +x '+target+'/source/deploy/vm-local/bootstrap.sh && cd '+target+'/source && bash demo/bootstrap.sh --offline'
subprocess.run(ssh_args(config())+[command],check=True,timeout=180)
base=json.loads((ROOT/'bin/demo/config.v3.json').read_text())
base.update(namespace='accelerator-vm-demo',workspaceRoot='../..',results='results',
            references='bin/demo/references',deploymentEvidence='bin/demo/environment.json',
            topology='Same-host isolated TCP',cliImage='accelerator-demo-cli:vm-local-20261210')
for backend,ports in [('corex',(64151,64152)),('mlu',(64251,64252))]:
    cfg=base['backends'][backend]
    for key in ['forwardPid','runtimeLogPid','serverLogFile']:cfg.pop(key,None)
    cfg.update(computeEndpoint=f'10.0.2.2:{ports[0]}',observationURL=f'http://10.0.2.2:{ports[1]}',
               runtimeKubeconfig='../credentials/remote-runtime-reader.json',runtimeNamespace='accelerator-system')
private=json.loads((LAB/'platform/credentials/demo-monitor.json').read_text())
private['clusters'][0]['cluster'].update(server='https://10.0.2.2:6443',**{'tls-server-name':'127.0.0.1'})
code='''import json
from pathlib import Path
root=Path(%r)
(root/'source/bin/demo/config.vm-local.json').write_text(%r)
path=root/'credentials/remote-runtime-reader.json';path.parent.mkdir(parents=True,exist_ok=True);path.parent.chmod(0o700);path.write_text(%r);path.chmod(0o600)
'''%(target,json.dumps(base,indent=2)+'\n',json.dumps(private))
subprocess.run(ssh_args(config())+['python3 -'],input=code,text=True,check=True,timeout=30)
print('Local platform source, vendor, references and restricted Runtime reader are ready')
