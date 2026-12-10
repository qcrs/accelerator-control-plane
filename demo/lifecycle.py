"""Host launch/import and owned-run cleanup. No persistent helper service."""
import datetime as dt
import json
from pathlib import Path
import shutil
import subprocess
import glob
import os
import time

from .system import command, host_inspect, observe, wait_for,fresh
from .verification import load, sha, verify_run, write


def attach_runtime_logs(system,output):
    """Host-only, read-only kubectl/Docker subscriptions; CLI mounts no socket."""
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=True)
    for backend,cfg in system.config['backends'].items():
        if cfg.get('runtimeExternal') and not cfg.get('runtimeKubeconfig'):continue
        if cfg.get('serverLogFile') and not cfg.get('runtimeLogPid'):continue
        pid=cfg.get('runtimeLogPid')
        # K3s's kubectl can rewrite /proc/cmdline to just "kubectl".
        # Its actual stdout file identifies our existing subscription.
        if pid and cfg.get('serverLogFile'):
            if Path(f'/proc/{pid}/fd/1').resolve()==Path(cfg['serverLogFile']).resolve():continue
        path=output/(backend+'-'+str(time.time_ns())+'.log')
        since=dt.datetime.now(dt.timezone.utc).isoformat().replace('+00:00','Z')
        if cfg.get('serverContainer'):argv=['docker','logs','--follow','--timestamps','--since',since,cfg['serverContainer']]
        else:
            argv=system.runtime_command(backend,'0')
            argv += ['logs','--follow','--timestamps','--since-time='+since,cfg['serverResource'],'-n',cfg.get('runtimeNamespace',system.config['systemNamespace'])]
        with path.open('w') as log:process=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        cfg.update(serverLogFile=str(path),runtimeLogPid=process.pid)
    return system.config


def configure(system,args):
    """Read actual registration, then create explicit owned loopback forwards."""
    folder=Path(args.out_config).resolve().parent;folder.mkdir(parents=True,exist_ok=True)
    records=[]
    for backend,cfg in system.config['backends'].items():
        endpoint=system.endpoint(backend);address=endpoint['spec']['address'];remote_port=int(address.rsplit(':',1)[1]);observation_port=int(endpoint['spec']['parameters']['observationPort'])
        provider=system.get('acceleratorprovider',backend+'-remote')
        cfg['clientImage']=provider['spec']['clientRuntime']['image']
        cfg['model']=', '.join(sorted({d.get('model','Unknown') for d in endpoint['spec'].get('devices',[])}))
        cfg['deviceSource']='Endpoint spec / declared'
        local=args.corex_port if backend=='corex' else args.mlu_port
        if cfg.get('computeEndpoint')==f'127.0.0.1:{local}' and cfg.get('observationURL')==f'http://127.0.0.1:{local+1}':
            try:
                current=observe(cfg['observationURL'])
                records.append({'backend':backend,'reused':True,'registeredAddress':address,'localEndpoint':cfg['computeEndpoint'],'observation':current})
                continue
            except Exception:pass
        argv=['kubectl']
        if system.context:argv += ['--context',system.context]
        argv += ['port-forward','-n',system.config['systemNamespace'],'service/'+backend+'-remote-server',f'{local}:{remote_port}',f'{local+1}:{observation_port}','--address=127.0.0.1']
        with (folder/(backend+'-forward.log')).open('w') as log:process=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        cfg.update(computeEndpoint=f'127.0.0.1:{local}',observationURL=f'http://127.0.0.1:{local+1}',forwardPid=process.pid)
        def reachable():
            if process.poll() is not None:raise RuntimeError('port-forward exited; inspect '+str(folder/(backend+'-forward.log')))
            try:return observe(cfg['observationURL'])
            except Exception:return None
        wait_for('configured observation port reachable',reachable,20,.2)
        records.append({'backend':backend,'pid':process.pid,'registeredEndpointUID':endpoint['metadata']['uid'],'registeredAddress':address,'localEndpoint':cfg['computeEndpoint'],'observationURL':cfg['observationURL']})
    attach_runtime_logs(system,system.workspace/'bin/demo/observer')
    write(args.out_config,system.portable_config(args.out_config))
    return {'config':str(args.out_config),'topology':system.config['topology'],'forwards':records,'state':'INFO','note':'loopback forwards are owned host processes; check preflight before running'}


def preflight(system, mode):
    report={"mode":mode,"host":host_inspect(),"topology":system.config['topology'],"state":"READY"}
    report['diskFreeBytes']=shutil.disk_usage('.').free
    if shutil.which('docker'):
        result=command(['docker','version','--format','{{json .}}'],check=False)
        report['docker']={'exitCode':result.returncode,'output':result.stdout+result.stderr,'source':'current host Docker CLI'}
        images={system.config['cliImage']}
        for cfg in system.config['backends'].values():images.update(cfg[k] for k in ('image','clientImage','serverImage'))
        result=command(['docker','image','inspect',*sorted(images)],check=False)
        report['dockerImages']={'exitCode':result.returncode,'images':json.loads(result.stdout) if result.returncode==0 else [],'error':result.stderr}
        if result.returncode:report['state']='NOT READY'
    else:report['docker']={'state':'N/A','reason':'Docker CLI not present in this environment; standalone launch/import use the host launcher'}
    report['backends']={}
    for backend,config in system.config['backends'].items():
        row={}
        if config.get('observationURL'):row['observation']=observe(config['observationURL'])
        else:row['observation']='Unknown: observationURL required'
        if not config.get('observationURL') or isinstance(row['observation'],dict) and not row['observation']['data']['healthy']:report['state']='NOT READY'
        if mode=='standalone' and not config.get('computeEndpoint'):report['state']='NOT READY'
        if mode=='managed':
            row['endpoint']=system.endpoint(backend)
            if not fresh(row['endpoint']) or row['endpoint']['status'].get('health')!='Healthy':report['state']='NOT READY'
        report['backends'][backend]=row
    if mode=='managed':
        report['context']=system.kube('config','current-context').strip()
        report['kubernetesVersion']=json.loads(system.kube('version','-o','json'))
        report['apiResources']=system.kube('api-resources','--api-group=accelerator.qcrs.io','-o','name').splitlines()
        report['nodes']=system.get('nodes')
        report['storage']=system.get('storageclasses')
        report['systemPods']=system.get('pods',namespace=system.config['systemNamespace'])
        report['providers']=system.get('acceleratorproviders');report['pools']=system.get('acceleratorpools')
        report['controller']=system.get('deployment','accelerator-manager',system.config['systemNamespace'])
        report['activeLeases']=[l for l in system.get('acceleratorleases',namespace=system.namespace)['items'] if l.get('status',{}).get('phase') not in {'Released','Failed','Expired'}]
        report['activeWorkloads']=[w for w in system.get('acceleratorworkloads',namespace=system.namespace)['items'] if w.get('status',{}).get('phase') not in {'Succeeded','Failed'}]
        report['claims']=system.get('leases',namespace=system.config['systemNamespace'])
        report['logChannel']=system.kube('logs','deployment/accelerator-manager','-n',system.config['systemNamespace'],'--tail=1')
        if report['controller'].get('status',{}).get('readyReplicas',0)<1:report['state']='NOT READY'
    return report


def start(system,args):
    if args.mode=='managed':
        result=preflight(system,'managed')
        result['action']='attached to existing single control plane; no deployments changed'
        return result
    cfg=system.config['backends'][args.backend]
    if cfg.get('serverContainer'):
        result=command(['docker','inspect',cfg['serverContainer']])
        if not json.loads(result.stdout)[0]['State']['Running']:raise ValueError('configured Docker server is not running')
        return {'action':'attached','observation':observe(cfg['observationURL'])}
    if not args.confirm_device_free or not args.compute_port or not args.observation_port:
        raise ValueError('Independent creation requires explicit ports and --confirm-device-free after checking the physical device has no existing Runtime. This boundary prevents duplicate single-card servers; start never stops shared services. test standalone --allow-disruption performs the existing-cluster switch and restore.')
    name=args.server_name or 'accelerator-demo-'+args.backend+'-server'
    container=launch_server(cfg,args.backend,name,args.compute_port,args.observation_port)
    output=args.out_config or Path('bin/demo')/(args.backend+'-standalone.json')
    config=system.portable_config(output);config['backends']={args.backend:config['backends'][args.backend]};bc=config['backends'][args.backend]
    bc.update(serverContainer=name,computeEndpoint=f'127.0.0.1:{args.compute_port}',observationURL=f'http://127.0.0.1:{args.observation_port}')
    output.parent.mkdir(parents=True,exist_ok=True);write(output,config)
    return {'action':'Docker server created; no K8s calls','containerId':container,'config':str(output),'observationURL':bc['observationURL'],'state':'STARTING; inspect remote before running'}


def launch_server(cfg,backend,name,port,observation_port):
    devices=glob.glob('/dev/iluvatar*') if backend=='corex' else [p for p in ('/dev/cambricon_ctl','/dev/cambricon_dev0','/dev/cambricon_gdr','/dev/cambricon_ipcm0') if Path(p).exists()]
    if not devices:raise ValueError('actual accelerator device mappings not found')
    argv=['docker','run','-d','--init','--name',name,'--label','accelerator.qcrs.io/demo-server='+name,'--network','host']
    # Measured prerequisite: device-only cuInit=1001 in this CoreX driver;
    # the existing K3s server already uses privileged. Clients never do.
    if backend=='corex':argv.append('--privileged')
    for device in devices:argv += ['--device',device+':'+device]
    for key,value in {'BIND':'127.0.0.1','PORT':str(port),'OBSERVATION_PORT':str(observation_port)}.items():argv += ['--env',backend.upper()+'_REMOTE_'+key+'='+value]
    for key,value in cfg.get('serverEnv',{}).items():argv += ['--env',key+'='+str(value)]
    argv.append(cfg['serverImage'])
    return command(argv).stdout.strip()


def import_images(system,archive,out):
    """Explicit host bootstrap: narrow archive/binary/socket mounts, no privilege.

    Reuses the site's existing node-import Pod method. No whole-host mount,
    privileged container, Kubernetes credential or extra long-running process.
    """
    archive=Path(archive).resolve();out=Path(out);out.mkdir(parents=True,exist_ok=True)
    archive.chmod(0o644)
    nodes=system.get('nodes')['items']
    if len(nodes)!=1:raise ValueError('local archive import requires a specified single-node demo cluster')
    name='demo-import-'+dt.datetime.now(dt.timezone.utc).strftime('%m%d%H%M%S')
    pod={'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'namespace':system.config['systemNamespace']},
         'spec':{'nodeName':nodes[0]['metadata']['name'],'restartPolicy':'Never','automountServiceAccountToken':False,'activeDeadlineSeconds':600,
                 'containers':[{'name':'import','image':'busybox:1.36','imagePullPolicy':'IfNotPresent','command':['/k3s','ctr','--address','/run/demo-containerd.sock','--namespace','k8s.io','images','import','/bundle.tar'],
                   'securityContext':{'runAsUser':0,'allowPrivilegeEscalation':False,'capabilities':{'drop':['ALL']}},
                   'volumeMounts':[{'name':'k3s','mountPath':'/k3s','readOnly':True},{'name':'socket','mountPath':'/run/demo-containerd.sock'},{'name':'bundle','mountPath':'/bundle.tar','readOnly':True}]}],
                 'volumes':[{'name':'k3s','hostPath':{'path':str(Path(shutil.which('k3s')).resolve()),'type':'File'}},{'name':'socket','hostPath':{'path':'/run/k3s/containerd/containerd.sock','type':'Socket'}},{'name':'bundle','hostPath':{'path':str(archive),'type':'File'}}]}}
    write(out/'import-pod.json',pod);write(out/'import-input.json',{'sha256':sha(archive),'nodeUID':nodes[0]['metadata']['uid']})
    system.kube('create','-f','-',obj=pod)
    finished=wait_for('image import Pod completion',lambda:(lambda p:p if p.get('status',{}).get('phase') in {'Succeeded','Failed'} else None)(system.get('pod',name,system.config['systemNamespace'])),600)
    write(out/'import-result.json',finished)
    (out/'import.log').write_text(system.kube('logs',name,'-n',system.config['systemNamespace']))
    if finished['status']['phase']!='Succeeded':raise ValueError('image import failed; see '+str(out/'import.log'))
    system.kube('delete','pod',name,'-n',system.config['systemNamespace'],'--wait=false')


def stop(system,args):
    if args.server:
        if not args.confirm:raise ValueError('stopping an owned Standalone server requires --confirm')
        cfg=system.config['backends'][args.server];name=cfg['serverContainer']
        info=json.loads(command(['docker','inspect',name]).stdout)[0]
        if info['Config'].get('Labels',{}).get('accelerator.qcrs.io/demo-server')!=name:raise ValueError('not an owned demo server')
        observation=observe(cfg['observationURL'])
        if observation['data']['activeSessions'] or observation['data']['cleanupErrors']:raise ValueError('server has active sessions or unconfirmed cleanup errors')
        command(['docker','stop','--time=15',name]);return {'state':'INFO','action':'owned idle Docker server stopped; container/logs retained','container':name}
    if not args.cleanup_run:return {'state':'INFO','action':'shared controller, Runtime servers, workloads and history preserved; quit each observer with q/Ctrl-C'}
    if not args.confirm:raise ValueError('--cleanup-run requires --confirm after evidence export')
    root=Path(system.config['results']).resolve();folder=(root/args.cleanup_run).resolve()
    if not folder.is_relative_to(root) or folder==root:raise ValueError('invalid run ID')
    verify_run(folder)
    manifest=load(folder/'manifest.json')
    if manifest['runId']!=args.cleanup_run:raise ValueError('run ownership mismatch')
    if manifest['mode']=='standalone':
        actual=json.loads(command(['docker','inspect',args.cleanup_run]).stdout)[0]
        if actual['Id']!=load(folder/'execution/container.json')['Id'] or actual['State']['Running']:raise ValueError('container identity changed or still running')
        command(['docker','rm',args.cleanup_run])
    else:
        w=system.get('acceleratorworkload',args.cleanup_run,system.namespace)
        if w['metadata']['uid']!=load(folder/'platform/workload.json')['metadata']['uid']:raise ValueError('workload identity changed')
        if w.get('status',{}).get('phase') not in {'Succeeded','Failed'}:raise ValueError('run is still active')
        system.kube('delete','acceleratorworkload',args.cleanup_run,'-n',system.namespace)
        system.kube('delete','pvc',args.cleanup_run,'-n',system.namespace)
    return {'state':'INFO','action':'only owned run resources removed; exported evidence retained','runId':args.cleanup_run}
