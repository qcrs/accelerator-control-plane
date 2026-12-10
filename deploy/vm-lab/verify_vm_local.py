#!/usr/bin/env python3
"""Real VM-local Managed jobs and card/log switching in both actual TUIs."""
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import struct
import subprocess
import sys
import termios
import time

LAB=Path(__file__).resolve().parents[2]/'dist/ubuntu-client-vm-20261210'
ROOT=LAB.parent.parent
BASE=LAB/'local-platform'
OUT=BASE/'evidence'/dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S')
OUT.mkdir(parents=True)
ENV=dict(os.environ,KUBECONFIG=str(BASE/'credentials/demo-operator.json'),TERM='xterm-256color')
CLIENTS=[]
ANSI=re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
sys.path.insert(0,str(ROOT))
from demo.verification import verify_run
from platformctl import identity


def kube(resource,name=None):
    args=['kubectl','get',resource]
    if name:args.append(name)
    if resource!='nodes':args+=['-n','accelerator-vm-demo']
    return json.loads(subprocess.run([*args,'-o','json'],env=ENV,text=True,capture_output=True,check=True,timeout=20).stdout)


def launch(role):
    master,slave=pty.openpty()
    fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',42,132,0,0))
    args=[str(ROOT/'start-vm-demo.sh'),role,'interactive','--mode','managed']
    p=subprocess.Popen(args,stdin=slave,stdout=slave,stderr=slave,cwd=ROOT,env=dict(os.environ,TERM='xterm-256color'),start_new_session=True)
    os.close(slave)
    value=dict(role=role,fd=master,process=p,log=(OUT/(role+'.ansi')).open('wb'),text='')
    CLIENTS.append(value);return value


def pump(seconds=1):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        ready,_,_=select.select([c['fd'] for c in CLIENTS],[],[],max(0,min(.2,until-time.monotonic())))
        for fd in ready:
            c=next(v for v in CLIENTS if v['fd']==fd)
            try:data=os.read(fd,65536)
            except OSError:data=b''
            if data:c['log'].write(data);c['log'].flush();c['text']+=ANSI.sub('',data.decode(errors='replace'))
        for c in CLIENTS:
            if c['process'].poll() is not None:raise RuntimeError(c['role']+' TUI exited; inspect '+str(OUT))


def key(c,value):
    os.write(c['fd'],value);pump(.5)


def wait(check,description,timeout=90):
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        value=check()
        if value:return value
        pump(1)
    raise TimeoutError(description)


def submit(c,backend):
    before={w['metadata']['uid'] for w in kube('acceleratorworkloads')['items']}
    key(c,b'\r')
    if {w['metadata']['uid'] for w in kube('acceleratorworkloads')['items']}!=before:raise AssertionError('Enter submitted without Y')
    key(c,b'y')
    w=wait(lambda:next((w for w in kube('acceleratorworkloads')['items'] if w['metadata']['uid'] not in before),None),'VM UI submission')
    print('Submitted from VM UI',backend,w['metadata']['name'],flush=True)
    return w['metadata']['name']


def logs(c,backend,name,source='application'):
    w=wait(lambda:(lambda w:w if w.get('status',{}).get('podRef') else None)(kube('acceleratorworkload',name)),'worker Pod reference')
    c['text']='';key(c,b'3')
    needle=backend.upper()+' · '+name+' · '+source
    wait(lambda:needle in c['text'],'log identity follows card/run')
    if source=='application':wait(lambda:w['status']['podRef']['uid'] in c['text'],'application logs use exact worker Pod UID')
    return w


def main():
    before_host=identity()
    if kube('acceleratorworkloads')['items']:raise RuntimeError('Expected the fresh dedicated VM namespace')
    server=launch('server');client=launch('client')
    wait(lambda:all('正常' in c['text'] and 'MR-V100' in c['text'] and 'MLU370-S4' in c['text'] for c in CLIENTS),'both VM-connected platform TUIs ready')
    key(client,b'b');wait(lambda:'本地构建 / 镜像 / 控制面部署' in client['text'],'actual VM build/deployment evidence visible')
    key(client,b'1');key(client,b'p');key(client,b'p')
    corex=submit(client,'corex')
    key(client,b'\x1b[C');key(client,b'\x1b[B');key(client,b'\x1b[B');key(client,b'p');key(client,b'p')
    mlu=submit(client,'mlu')
    key(client,b'\x1b[D');logs(client,'corex',corex)
    key(client,b'\x1b[C');logs(client,'mlu',mlu)
    key(client,b's');wait(lambda:'Runtime · aggregate since' in client['text'],'MLU native log uses external runtime context')
    key(client,b'\x1b[D');logs(client,'corex',corex)
    key(client,b'\x1b[C');logs(client,'mlu',mlu,'runtime')
    print('Card/task/log selections preserved across both cards',flush=True)
    rows=[]
    for backend,name in [('corex',corex),('mlu',mlu)]:
        path=BASE/'results-host'/name/'summary.json'
        def completed():
            if not path.exists():return None
            value=json.loads(path.read_text())
            if value.get('result')!='PASS':raise RuntimeError(json.dumps(value))
            return value
        result=wait(completed,'numerical verification and VM result export',timeout=300)
        folder=path.parent;verified=verify_run(folder)
        pod=json.loads((folder/'platform/pod.json').read_text())
        inspection=json.loads((folder/'artifacts/local-inspection.json').read_text())
        if pod['spec']['nodeName']!='accelerator-client-vm':raise AssertionError('Worker did not run in VM')
        if inspection.get('devices'):raise AssertionError('Worker received local accelerator devices')
        if verified.get('verification')!='PASS' or verified.get('release')!='Released':raise AssertionError(verified)
        rows.append(dict(backend=backend,runId=name,node=pod['spec']['nodeName'],podUID=pod['metadata']['uid'],result=result,
                         cardSwitchPreservedRun=True,applicationLogsMatchedPodUID=True))
        print('Verified',backend,name,'workerNode',pod['spec']['nodeName'],'numerical PASS, own Lease Released',flush=True)
    key(server,b'3');wait(lambda:corex in server['text'],'host workbench observes VM CoreX task')
    key(server,b'\x1b[C');logs(server,'mlu',mlu)
    if identity()!=before_host:raise AssertionError('Shared host drivers/controller/Runtime identity changed')
    result=dict(result='PASS',scope='VM owns K3s, Controller and workload Pods; host cards remain remote',
                namespace='accelerator-vm-demo',twoActualWorkbenches=True,rows=rows,
                hostSharedServicesAndDriversUnchanged=True,evidence=str(OUT))
    (BASE/'validation-summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print('VM_LOCAL_PLATFORM PASS',flush=True)


if __name__=='__main__':
    try:main()
    finally:
        for c in CLIENTS:
            try:os.write(c['fd'],b'q');c['process'].wait(timeout=10)
            except Exception:c['process'].terminate()
            c['log'].close();os.close(c['fd'])
