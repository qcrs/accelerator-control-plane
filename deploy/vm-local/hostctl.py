#!/usr/bin/env python3
"""Host-side SSH convenience for the existing VM; the platform runs in the VM."""
import argparse
import copy
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import tempfile

ROOT=Path(__file__).resolve().parents[2]
LAB=ROOT/'dist/ubuntu-client-vm-20261210'
OUT=LAB/'local-platform'
GUEST='/home/ubuntu/accelerator-platform-local/source'
sys.path.insert(0,str(ROOT/'deploy/vm-lab'))
import platformctl as common
from vmctl import config,ssh_args


def ssh(command,**kwargs):
    return subprocess.run(ssh_args(config())+[command],check=True,capture_output=True,text=True,**kwargs)


def save_private(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);path.parent.chmod(0o700)
    path.write_text(json.dumps(value,indent=2)+'\n');path.chmod(0o600)


def refresh_build_evidence():
    text=ssh('cat '+GUEST+'/bin/demo/environment.json',timeout=15).stdout
    json.loads(text)
    with tempfile.NamedTemporaryFile(mode='w',dir=OUT,prefix='.environment-',delete=False) as stream:
        stream.write(text)
        temporary=stream.name
    os.replace(temporary,OUT/'environment.json')


def connect():
    OUT.mkdir(parents=True,exist_ok=True)
    ssh('cd '+GUEST+' && bin/demo/venv/bin/python deploy/vm-local/refresh.py')
    ready=json.loads(ssh('cat /home/ubuntu/accelerator-platform-local/deployment-summary.json').stdout)
    if ready.get('result')!='READY':raise RuntimeError('VM local deployment has not become ready')
    ssh('mkdir -p '+GUEST+'/results')
    state_path=OUT/'api-forward.json'
    forwarding=json.loads(state_path.read_text()) if state_path.exists() else {}
    port=forwarding.get('port',7443)
    alive=False
    if forwarding.get('pid'):
        try:
            os.kill(forwarding['pid'],0)
            cmd=Path('/proc/'+str(forwarding['pid'])+'/cmdline').read_bytes()
            alive=b'ssh' in cmd and ('127.0.0.1:'+str(port)+':127.0.0.1:6443').encode() in cmd
        except OSError:pass
    if not alive:
        with socket.socket() as probe:probe.bind(('127.0.0.1',port))
        argv=ssh_args(config());argv=argv[:-1]+['-N','-o','ExitOnForwardFailure=yes',
              '-o','ServerAliveInterval=15','-o','ServerAliveCountMax=3','-L',f'127.0.0.1:{port}:127.0.0.1:6443',argv[-1]]
        with (OUT/'api-forward.log').open('a') as log:
            p=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        state_path.write_text(json.dumps(dict(pid=p.pid,port=port,argv=argv),indent=2)+'\n')
        time.sleep(.3)
        if p.poll() is not None:raise RuntimeError('SSH API forward failed; inspect '+str(OUT/'api-forward.log'))
    credentials=json.loads(ssh('cat /home/ubuntu/accelerator-platform-local/credentials/demo-operator.json').stdout)
    credentials['clusters'][0]['cluster']['server']='https://127.0.0.1:'+str(port)
    save_private(OUT/'credentials/demo-operator.json',credentials)
    value=json.loads(ssh('cat '+GUEST+'/bin/demo/config.vm-local.json').stdout)
    value.update(workspaceRoot=str(ROOT),results=str(OUT/'results-host'),references=str(ROOT/'bin/demo/references'),
                 deploymentEvidence=str(OUT/'environment.json'))
    for backend,ports in [('corex',(64151,64152)),('mlu',(64251,64252))]:
        cfg=value['backends'][backend]
        cfg.update(computeEndpoint=f'127.0.0.1:{ports[0]}',observationURL=f'http://127.0.0.1:{ports[1]}',
                   runtimeKubeconfig=str(LAB/'platform/credentials/demo-monitor.json'))
        # The host keeps its existing read-only native log subscriptions.
        cfg['serverLogFile']=json.loads((LAB/'platform/config.host.json').read_text())['backends'][backend]['serverLogFile']
        cfg.pop('runtimeLogPid',None)
    (OUT/'config.host.json').write_text(json.dumps(value,indent=2)+'\n')
    refresh_build_evidence()
    env=dict(os.environ,KUBECONFIG=str(OUT/'credentials/demo-operator.json'))
    actual=json.loads(subprocess.run(['kubectl','get','nodes','-o','json'],capture_output=True,text=True,check=True,env=env).stdout)
    if not any(n['metadata']['name']=='accelerator-client-vm' for n in actual['items']):
        raise RuntimeError('Expected the VM local Kubernetes Node, not the host cluster')
    (OUT/'ready.json').write_text(json.dumps(dict(ready,hostAPI=f'https://127.0.0.1:{port}',guestSource=GUEST),indent=2)+'\n')
    print('Connected host workbench to VM control plane; workloads execute on accelerator-client-vm',flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['connect','client','server','sync'])
    parser.add_argument('args',nargs=argparse.REMAINDER)
    args=parser.parse_args()
    if args.action=='connect':connect();return 0
    if not (OUT/'ready.json').exists():raise RuntimeError('Connect to the prepared VM local platform first')
    connect()
    common.OUT=OUT;common.GUEST=GUEST;common.HOST_CONFIG=OUT/'config.host.json'
    original_sync=common.sync_results
    def sync():
        result=original_sync()
        refresh_build_evidence()
        return result
    common.sync_results=sync
    # A fresh connection reads VM-issued scoped credentials, never host-admin credentials.
    common.refresh_credentials=lambda:None
    if args.action=='sync':common.sync_results();return 0
    if args.action=='server':return common.server(args.args)
    cfg=ssh_args(config())
    if not args.args or args.args[0] in ['interactive','observe','monitor']:cfg.insert(-1,'-t')
    import shlex
    command='cd '+GUEST+' && exec bash deploy/vm-local/platform.sh'
    if args.args:command+=' '+shlex.join(args.args)
    return subprocess.call(cfg+[command],env=dict(os.environ,TERM=os.environ.get('TERM') or 'xterm-256color'))


if __name__=='__main__':sys.exit(main())
