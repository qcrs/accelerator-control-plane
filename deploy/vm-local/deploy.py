#!/usr/bin/env python3
"""Deploy the freshly built control plane into this VM's own K3s cluster."""
import copy
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time

from build import ROOT,PLATFORM,EVIDENCE,environment,record
sys.path.insert(0,str(ROOT))
from demo.verification import write

PREFIX=['sudo',str(PLATFORM/'tools/bin/k3s'),'kubectl','--kubeconfig',str(PLATFORM/'credentials/admin.yaml')]
NS='accelerator-vm-demo'


def kube(*args,body=None,timeout=60):
    return subprocess.run(PREFIX+list(map(str,args)),cwd=ROOT,env=environment(),input=body,
                          capture_output=True,text=True,check=True,timeout=timeout).stdout


def private(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);path.parent.chmod(0o700)
    path.write_text(json.dumps(value,indent=2)+'\n');path.chmod(0o600)


def credentials():
    raw=json.loads(kube('config','view','--raw','-o','json'))
    for role in ['demo-operator','demo-monitor']:
        token=kube('create','token',role,'-n',NS,'--duration=24h').strip()
        cfg={'apiVersion':'v1','kind':'Config','clusters':copy.deepcopy(raw['clusters']),
             'users':[{'name':role,'user':{'token':token}}],
             'contexts':[{'name':role,'context':{'cluster':raw['clusters'][0]['name'],'user':role,'namespace':NS}}],
             'current-context':role}
        cfg['clusters'][0]['cluster']['server']='https://127.0.0.1:6443'
        private(PLATFORM/'credentials'/(role+'.json'),cfg)


def main():
    (ROOT/'results').mkdir(parents=True,exist_ok=True)
    build=json.loads((PLATFORM/'build-summary.json').read_text())
    rendered=re.sub(r'(?m)^(\s*image:\s*)accelerator-control-plane:\S+',
                    lambda m:m.group(1)+build['managerImage'],kube('kustomize','config/default'))
    if build['managerImage'] not in rendered:raise RuntimeError('Rendered Controller image does not match the VM build')
    rendered=rendered.replace('imagePullPolicy: IfNotPresent','imagePullPolicy: Never')
    (EVIDENCE/'control-plane.yaml').write_text(rendered)
    record('部署 VM 本地控制层','Running',build['managerImage'])
    print(kube('apply','--server-side','--field-manager=vm-local-bootstrap','-f','-',body=rendered),flush=True)
    print(kube('rollout','status','deployment/accelerator-manager','-n','accelerator-system','--timeout=180s',timeout=190),flush=True)
    kube('create','namespace',NS,'--dry-run=client','-o','json')
    namespace={'apiVersion':'v1','kind':'Namespace','metadata':{'name':NS,'labels':{'accelerator.qcrs.io/vm-local':'true'}}}
    kube('apply','-f','-',body=json.dumps(namespace))
    rbac=(ROOT/'demo/rbac-v3.yaml').read_text().replace('accelerator-demo-v3','accelerator-vm-demo')
    kube('apply','-f','-',body=rbac)
    target_file=PLATFORM/'targets.json.active'
    registry=json.loads((target_file if target_file.exists() else PLATFORM/'targets.json').read_text())
    kube('apply','--server-side','--field-manager=vm-local-bootstrap','-f','-',body=json.dumps(registry))
    credentials()
    for path in (ROOT/'demo/jobs').glob('*.json'):
        value=json.loads(path.read_text())
        if value.get('kind')=='AcceleratorWorkload':
            value['metadata']['namespace']=NS;write(path,value)
    record('部署 VM 本地控制层','Succeeded','2 manager replicas Ready; independent K3s API, CRDs and namespace '+NS)
    deadline=time.monotonic()+120
    while True:
        endpoints=json.loads(kube('get','acceleratorendpoints','-o','json'))['items']
        if len(endpoints)==2 and all(e.get('status',{}).get('health')=='Healthy' for e in endpoints):break
        if time.monotonic()>deadline:raise RuntimeError('Remote Endpoints not Healthy; retain actual status and VM controller logs')
        time.sleep(1)
    record('远端 Runtime 健康检测','Succeeded','VM Controller HTTP GET /v1/observation; CoreX and MLU Healthy')
    os.environ.update(environment());os.environ['KUBECONFIG']=str(PLATFORM/'credentials/demo-operator.json')
    from demo.system import System
    from demo.lifecycle import attach_runtime_logs
    path=ROOT/'bin/demo/config.vm-local.json';system=System(path)
    attach_runtime_logs(system,ROOT/'bin/demo/observer')
    write(path,system.portable_config(path))
    write(PLATFORM/'deployment-summary.json',{'result':'READY','host':os.uname().nodename,'namespace':NS,
          'controllerImage':build['managerImage'],'endpoints':[{'name':e['metadata']['name'],'status':e['status']} for e in endpoints]})
    print('VM_LOCAL_DEPLOY READY',flush=True)


if __name__=='__main__':main()
