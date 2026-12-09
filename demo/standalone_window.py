"""Explicit idle-only switch to independent Docker servers, then restore K3s."""
import argparse
import copy
import glob
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.error
import http.client
import uuid

from .runner import Execution
from .system import ROOT, System, command, fresh, observe, wait_for
from .verification import write
from .lifecycle import launch_server,attach_runtime_logs


def run(system,args,folder):
    if not args.allow_disruption:raise ValueError('isolated server switch requires --allow-disruption; verifies all workloads/leases/claims idle before scaling')
    for kind,terminal in (('acceleratorworkloads',{'Succeeded','Failed'}),('acceleratorleases',{'Released','Failed','Expired'})):
        values=json.loads(system.kube('get',kind,'-A','-o','json'))['items']
        if any(v.get('status',{}).get('phase') not in terminal for v in values):raise ValueError('maintenance window is not idle: '+kind)
    if json.loads(system.kube('get','leases','-A','-l','accelerator.qcrs.io/claim-type=remote-endpoint','-o','json'))['items']:raise ValueError('active Claim blocks server switch')
    rows=[]
    for backend in (['corex','mlu'] if args.backend=='both' else [args.backend]):
        cfg=system.config['backends'][backend];resource=cfg['serverResource'];kind,name=resource.split('/')
        before=system.get(kind,name,system.config['systemNamespace']);replicas=before['spec']['replicas'];write(folder/(backend+'-deployment-before.json'),before)
        endpoint=system.endpoint(backend)
        if not fresh(endpoint) or endpoint['status'].get('activeSessions')!=0:raise ValueError('runtime not fresh/idle')
        labels=before['spec']['selector']['matchLabels'];selector=','.join(k+'='+v for k,v in labels.items())
        server='demo-independent-'+backend+'-'+uuid.uuid4().hex[:6];port=63051 if backend=='corex' else 64051
        row={'backend':backend,'result':'FAIL','scope':'Same-host isolated TCP; independent Docker server; no compute/control-plane dependency'};rows.append(row)
        try:
            system.kube('scale',resource,'-n',system.config['systemNamespace'],'--replicas=0')
            wait_for('old single-device server fully stopped',lambda:not json.loads(system.kube('get','pods','-n',system.config['systemNamespace'],'-l',selector,'-o','json'))['items'],120)
            server_id=launch_server(cfg,backend,server,port,port+1);row['serverContainerId']=server_id
            independent=copy.deepcopy(system.config);bc=independent['backends'][backend];bc.update(computeEndpoint='127.0.0.1:'+str(port),observationURL='http://127.0.0.1:'+str(port+1),serverContainer=server)
            independent['backends']={backend:bc};config=folder/(backend+'-standalone-config.json');write(config,independent);config.chmod(0o644)
            def ready():
                try:
                    snapshot=observe(bc['observationURL']);return snapshot if snapshot['data']['healthy'] else None
                except (urllib.error.URLError,http.client.RemoteDisconnected,ConnectionResetError,TimeoutError) as error:
                    with (folder/(backend+'-startup-observation.jsonl')).open('a') as log:log.write(json.dumps({'at':time.time(),'error':str(error)})+'\n')
                    return None
            wait_for('independent Docker runtime ready',ready,60)
            observer=command(['docker','run','--rm','--network','host','--cap-drop=ALL','--security-opt=no-new-privileges','--mount',f'type=bind,src={config},dst=/tmp/direct.json,readonly',system.config.get('cliImage','accelerator-demo-cli:v2'),'--config','/tmp/direct.json','observe',backend,'--source','direct','--once','--plain'])
            (folder/(backend+'-direct-cli-no-kubeconfig.log')).write_text(observer.stdout+observer.stderr)
            s=System(config)
            # A real Medium computation gives the independent HTTP observer an
            # observable session; tiny MLU smoke sessions can finish between polls.
            run_args=argparse.Namespace(experiment='kmeans',size='medium',mode='standalone',endpoint=None,observer_url=None,out=None,timeout=1800)
            execution=Execution(s,run_args,backend);row['evidence']=str(execution.run())
            after=observe(bc['observationURL']);write(folder/(backend+'-docker-idle.json'),after)
            if after['data']['activeSessions'] or after['data']['cleanupErrors']:raise ValueError('independent sessions not cleaned')
            row['result']='PASS'
        except Exception as e:row['error']=str(e)
        finally:
            existing=command(['docker','inspect',server],check=False)
            if existing.returncode==0:
                info=json.loads(existing.stdout)[0];write(folder/(backend+'-docker-inspect.json'),info)
                logs=command(['docker','logs','--timestamps',server],check=False);(folder/(backend+'-docker-server.log')).write_text(logs.stdout+logs.stderr)
                command(['docker','stop','--time=15',server],check=False)
                stopped=json.loads(command(['docker','inspect',server]).stdout)[0]
                write(folder/(backend+'-docker-stopped.json'),stopped['State']);row['serverStopExitCode']=stopped['State']['ExitCode']
            system.kube('scale',resource,'-n',system.config['systemNamespace'],'--replicas='+str(replicas))
            system.kube('rollout','status',resource,'-n',system.config['systemNamespace'],'--timeout=180s',timeout=190)
            # Recreate only the loopback forward owned by this demo configuration.
            local_port=cfg['computeEndpoint'].rsplit(':',1)[1];obs_port=cfg['observationURL'].rsplit(':',1)[1]
            with (folder/(backend+'-restored-forward.log')).open('w') as log:
                process=subprocess.Popen(['kubectl','port-forward','-n',system.config['systemNamespace'],'service/'+backend+'-remote-server',local_port+':50051',obs_port+':50052','--address=127.0.0.1'],stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            cfg['forwardPid']=process.pid
            write(folder/(backend+'-deployment-restored.json'),system.get(kind,name,system.config['systemNamespace']))
            def restored():
                try:return observe(cfg['observationURL'])['data']['healthy']
                except (urllib.error.URLError,http.client.RemoteDisconnected,ConnectionResetError,TimeoutError) as error:
                    with (folder/(backend+'-restore-observation.jsonl')).open('a') as log:log.write(json.dumps({'at':time.time(),'error':str(error)})+'\n')
                    return None
            wait_for('restored runtime healthy',restored,60)
        write(folder/'summary.json',{'result':'PASS' if all(r['result']=='PASS' for r in rows) else 'FAIL','complete':False,'rows':rows})
    attach_runtime_logs(system,ROOT/'bin/demo/observer')
    write(args.config,system.portable_config(args.config))
    write(folder/'summary.json',{'result':'PASS' if all(r['result']=='PASS' for r in rows) else 'FAIL','complete':True,'rows':rows})
    return 0 if all(r['result']=='PASS' for r in rows) else 1
