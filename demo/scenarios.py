"""Hardware acceptance orchestration, using the single existing control plane."""
import argparse
import copy
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

from .runner import Execution, claim_snapshot, runtime_env, workload
from .system import ROOT, command, fresh, observe, wait_for
from .verification import load, sha, verify_numerical, write


def native(system, backend, app, size, folder, timeout, seed=42,image_size=None,scale=None):
    folder.mkdir(parents=True,exist_ok=False)
    if size=='demo' and app!='api':
        from .profiles import plan,reference_name,batch_seed
        cfg=plan(app,size,backend);batches=[]
        for i in range(cfg['batches']):
            target=folder/'batches'/f'{i+1:03d}';target.parent.mkdir(exist_ok=True)
            seed=batch_seed(app,cfg,i);started=time.time()
            native(system,backend,app,cfg['profile'],target,timeout,seed,cfg.get('size'),cfg if app=='kmeans' else None)
            batches.append(dict(index=i+1,seed=seed,directory=str(target.relative_to(folder)),reference=reference_name(app,cfg,i),exitCode=0,startedAt=started,finishedAt=time.time()))
        write(folder/'batches.json',dict(experiment=app,profile=size,backend=backend,config=cfg,batches=batches))
        reference=Path(system.config.get('references',ROOT/'bin/demo/references'))/(app+'-demo')
        return verify_numerical(folder,reference,app,size)
    build=Path(system.config['build']).resolve()
    env={k:v for k,v in os.environ.items() if k not in {'LD_LIBRARY_PATH','LD_PRELOAD','DEMO_OBSERVATION_HOLD_SECONDS'} and not k.startswith(('COREX_REMOTE_','MLU_REMOTE_'))}
    sdk=Path(os.environ.get('COREX','/usr/local/corex-4.4.0') if backend=='corex' else os.environ.get('NEUWARE_HOME','/usr/local/neuware'))
    env['LD_LIBRARY_PATH']=str(sdk/'lib64');env['COREX_CLIENT_NETNS']=os.readlink('/proc/self/ns/net')
    if app=='api':
        cases=load(build/'api_cases.json')[backend];rows=[]
        for case in cases:
            binary=build/('api-'+case['id']+('-corex-native' if backend=='corex' else '-mlu'))
            args=[str(build/v) if v.endswith('.cubin') else v for v in case.get('args',[])]
            p=command([binary,*args],env=env,timeout=case['timeout'],check=False)
            text=p.stdout+p.stderr;(folder/(case['id']+'.log')).write_text(text)
            rows.append({'case':case['id'],'exitCode':p.returncode,'sourceSha256':case['sourceSha256'],'binarySha256':sha(binary),'calledAPIs':sorted(set(re.findall(r'^DEMO_API (\w+)$',text,re.M))),'result':'PASS' if p.returncode==0 and case['marker'] in text else 'FAIL'})
        result={'result':'PASS' if all(r['result']=='PASS' for r in rows) else 'FAIL','cases':rows,'uniqueAPIs':len({api for r in rows for api in r['calledAPIs']})}
        write(folder/'summary.json',result)
        if result['result']!='PASS':raise ValueError('Native API case failed')
        return result
    binary=build/(app+('-corex-native' if backend=='corex' else '-mlu'))
    reference=Path(system.config.get('references',ROOT/'bin/demo/references'))/(app+'-'+('demo' if scale else size)+(f'-seed{seed}' if app=='kmeans' and seed!=42 else ''))
    args=['--size',str(image_size or {'smoke':64,'medium':512,'large':1024}[size])] if app=='image' else ['--profile',size,'--reference',str(reference)]
    if scale:args+=['--clusters',str(scale['clusters'])]
    with (folder/'stdout.log').open('w') as stdout,(folder/'stderr.log').open('w') as stderr:
        p=subprocess.run([str(binary),*args,'--seed',str(seed),'--out',str(folder)],env=env,stdout=stdout,stderr=stderr,timeout=timeout)
    write(folder/'execution.json',{'binarySha256':sha(binary),'exitCode':p.returncode,'environment':'native SDK; remote bindings removed','backend':backend,'experiment':app,'profile':size})
    if p.returncode:raise ValueError('Native exit='+str(p.returncode))
    result=verify_numerical(folder,reference,app,size,image_size=image_size,scale=scale)
    from .render import render
    render(folder,reference,app,size)
    return result


def matrix(system,args,folder):
    rows=[]
    for backend in (['corex','mlu'] if args.backend=='both' else [args.backend]):
        for mode in ('native','standalone','managed'):
            cases=[('api','smoke')]+[(app,size) for app in ('transformer','image','kmeans') for size in ('smoke','medium','large')]
            for app,size in cases:
                row={'backend':backend,'mode':mode,'experiment':app,'profile':size,'result':'FAIL'};rows.append(row)
                print(f"[INFO] 验收开始 / Acceptance start: {backend} {mode} {app} {size}",flush=True)
                try:
                    if mode=='native':
                        dest=folder/(backend+'-'+mode+'-'+app+'-'+size);native(system,backend,app,size,dest,args.timeout);row['evidence']=str(dest)
                    else:
                        options=argparse.Namespace(experiment=app,size=size,mode=mode,endpoint=None,observer_url=None,out=None,timeout=args.timeout)
                        execution=Execution(system,options,backend)
                        try:row['evidence']=str(execution.run())
                        except Exception as e:write(execution.folder/'failure.json',{'result':'FAIL','error':str(e)});row['evidence']=str(execution.folder);raise
                    row['result']='PASS'
                except Exception as error:row['error']=str(error)
                write(folder/'summary.json',{'result':'PASS' if all(r['result']=='PASS' for r in rows) else 'FAIL','complete':False,'rows':rows})
                print(f"[{row['result']}] {backend} {mode} {app} {size} {row.get('error','')}",flush=True)
    result={'result':'PASS' if all(r['result']=='PASS' for r in rows) else 'FAIL','complete':True,'rows':rows,'expectedRows':60 if args.backend=='both' else 30,'scope':system.config['topology']}
    write(folder/'summary.json',result)
    return 0 if result['result']=='PASS' else 1


class Scheduling:
    def __init__(self,system,folder):
        self.s,self.folder=system,folder;self.names=[];self.started=dt.datetime.now(dt.timezone.utc).isoformat().replace('+00:00','Z');self.last_finished={}

    def pending(self,name):
        w=self.w(name);status=w.get('status',{})
        evaluated=any(c.get('type')=='Selected' and c.get('status')=='False' and c.get('reason')=='Unschedulable' and c.get('observedGeneration')==w['metadata']['generation'] for c in status.get('conditions',[]))
        return w if evaluated and status.get('phase')=='Pending' and not status.get('podRef') and not status.get('allocationRef') else None

    def idle(self,backend):
        return wait_for('fresh idle '+backend,lambda:(lambda e:e if fresh(e) and dt.datetime.fromisoformat(e['status']['observedAt'].replace('Z','+00:00')).timestamp()>=self.last_finished.get(backend,0) and e['status'].get('activeSessions')==0 and e['status'].get('reserved',0)==0 and e['status'].get('available')==len(e['spec']['devices']) else None)(self.s.endpoint(backend)),120)

    def create(self,backend,suffix,seconds=60):
        name='demo-'+backend+'-'+suffix+'-'+uuid.uuid4().hex[:6]
        pvc={'apiVersion':'v1','kind':'PersistentVolumeClaim','metadata':{'name':name,'namespace':self.s.namespace,'labels':{'accelerator.qcrs.io/demo-run':name}},'spec':{'accessModes':['ReadWriteOnce'],'resources':{'requests':{'storage':'64Mi'}}}}
        self.s.kube('create','-f','-',obj=pvc)
        spec=workload(self.s,backend,'hold','smoke',name,name)
        spec['spec']['podTemplate']['spec']['containers'][0]['env'].append({'name':'DEMO_HOLD_SECONDS','value':str(seconds)})
        write(self.folder/(name+'-submitted.json'),spec);self.s.kube('create','-f','-',obj=spec);self.names.append((backend,name));return name

    def w(self,name):return self.s.get('acceleratorworkload',name,self.s.namespace)

    def active(self,backend,name):
        def check():
            w=self.w(name)
            if w.get('status',{}).get('phase')=='Failed':raise ValueError(name+' failed')
            if w.get('status',{}).get('phase')!='Running':return None
            if observe(self.s.config['backends'][backend]['observationURL'])['data']['activeSessions']<1:return None
            pod=w['status']['podRef']['name'];text=self.s.kube('logs',pod,'-n',self.s.namespace,'-c','worker')
            return w if 'HOLD_NUMERICAL=PASS elements=8' in text else None
        return wait_for('actual session and completed hold kernel '+name,check,120)

    def release(self,name):
        pod=self.w(name)['status']['podRef']['name']
        self.s.kube('exec',pod,'-n',self.s.namespace,'-c','worker','--','/bin/sh','-c','touch /results/release')

    def verify(self,backend,name):
        w=wait_for(name+' terminal',lambda:(lambda w:w if w.get('status',{}).get('phase') in {'Succeeded','Failed'} else None)(self.w(name)),180)
        write(self.folder/(name+'-workload.json'),w)
        if w['status']['phase']!='Succeeded' or w['status']['selectedMode']!='Remote':raise ValueError('Auto did not succeed on Remote')
        pod=self.s.get('pod',w['status']['podRef']['name'],self.s.namespace)
        if pod['metadata']['uid']!=w['status']['podRef']['uid']:raise ValueError('Pod identity changed')
        text=self.s.kube('logs',pod['metadata']['name'],'-n',self.s.namespace,'-c','worker','--timestamps')
        (self.folder/(name+'-worker.log')).write_text(text);write(self.folder/(name+'-pod.json'),pod)
        if 'HOLD_NUMERICAL=PASS elements=8' not in text or 'HOLD_CLOSED=YES' not in text or 'CLIENT' not in text and 'Client Container Inspection' not in text:raise ValueError('missing numerical/cleanup/container proof')
        if any(c.get('state',{}).get('terminated',{}).get('exitCode')!=0 for c in pod['status']['containerStatuses']):raise ValueError('worker exit nonzero')
        self.last_finished[backend]=max(dt.datetime.fromisoformat(c['state']['terminated']['finishedAt'].replace('Z','+00:00')).timestamp() for c in pod['status']['containerStatuses'])
        lease=wait_for('Lease Released',lambda:(lambda l:l if l.get('status',{}).get('phase')=='Released' else None)(self.s.get('acceleratorlease',w['status']['allocationRef'],self.s.namespace)),90)
        if lease['spec']['owner']['uid']!=w['metadata']['uid']:raise ValueError('wrong Lease owner')
        write(self.folder/(name+'-lease.json'),lease)
        return pod

    def competition(self,backend,display_seconds=0):
        print(f'[INFO] P04 独占竞争 / Exclusive competition: {backend}',flush=True)
        self.idle(backend);a=self.create(backend,'owner');active=self.active(backend,a)
        claims=claim_snapshot(self.s,self.s.config['backends'][backend]['endpointName'])
        if len(claims['items'])!=1:raise ValueError('atomic Claim not unique')
        write(self.folder/(backend+'-P04-owner.json'),{'workload':active,'claims':claims,'direct':observe(self.s.config['backends'][backend]['observationURL'])})
        if display_seconds:print('DEMO_PLATFORM '+json.dumps({'stage':'occupied','owner':a,'backend':backend,'at':time.time()}),flush=True)
        b=self.create(backend,'waiter',1)
        pending=wait_for('competitor evaluated Unschedulable without Pod',lambda:self.pending(b),45)
        write(self.folder/(backend+'-P04-pending.json'),pending)
        print(f'[INFO] P04 已观察真实等待 / Evaluated Unschedulable; no worker Pod: {b}',flush=True)
        if display_seconds:
            print('DEMO_PLATFORM '+json.dumps({'stage':'waiting','owner':a,'waiter':b,'backend':backend,'at':time.time()}),flush=True)
            print('[INFO] 已完成小 Kernel；保持真实会话以展示平台占用 / Kernel verified; holding the real session to show platform occupation',flush=True)
            time.sleep(display_seconds)
        if len(claim_snapshot(self.s,self.s.config['backends'][backend]['endpointName'])['items'])!=1:raise ValueError('competitor obtained second Claim')
        self.release(a);pa=self.verify(backend,a)
        if display_seconds:print('DEMO_PLATFORM '+json.dumps({'stage':'released','owner':a,'waiter':b,'backend':backend,'at':time.time()}),flush=True)
        pb=self.verify(backend,b)
        wa=next(c['state']['terminated'] for c in pa['status']['containerStatuses'] if c['name']=='worker');wb=next(c['state']['terminated'] for c in pb['status']['containerStatuses'] if c['name']=='worker')
        if wb['startedAt']<wa['finishedAt']:raise ValueError('exclusive worker intervals overlap')
        self.idle(backend)
        if display_seconds:print('DEMO_PLATFORM '+json.dumps({'stage':'completed','owner':a,'waiter':b,'backend':backend,'at':time.time()}),flush=True)
        print(f'[PASS] P04 {backend}: 唯一 Claim、串行执行、数值及释放 / Unique Claim, serialized workers, numerical checks and release',flush=True)

    def occupation(self,backend):
        print(f'[INFO] P05 平台外真实会话 / Real external session: {backend}',flush=True)
        self.idle(backend);cfg=self.s.config['backends'][backend];name='demo-external-'+backend+'-'+uuid.uuid4().hex[:6]
        folder=self.folder/name;folder.mkdir()
        env=runtime_env(backend,cfg['computeEndpoint'])
        argv=['docker','run','--name',name,'--network','host','--user',f'{os.getuid()}:{os.getgid()}','--cap-drop=ALL','--security-opt=no-new-privileges','--mount',f'type=bind,src={folder.resolve()},dst=/results']
        for key,value in dict(env,DEMO_HOLD_SECONDS='90').items():argv += ['--env',key+'='+value]
        argv += [cfg['image'],'/opt/python/bin/python3','/opt/demo/container_entry.py','hold',backend,'smoke','/results']
        with (self.folder/(name+'.log')).open('w') as log:
            child=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT)
            try:
                wait_for('external native session',lambda:observe(cfg['observationURL'])['data']['activeSessions']>0,60)
                def untracked():
                    e=self.s.endpoint(backend)
                    with (self.folder/(backend+'-P05-observations.jsonl')).open('a') as trace:trace.write(json.dumps({'at':time.time(),'endpoint':e})+'\n')
                    return e if fresh(e) and e['status'].get('available',0)==0 and e['status'].get('activeSessions',0)>0 and any(c.get('reason')=='UntrackedSessions' for c in e['status'].get('conditions',[])) else None
                endpoint=wait_for('Controller UntrackedSessions',untracked,60)
                print(f'[INFO] P05 已观察 / Observed: UntrackedSessions ({backend})',flush=True)
                active_leases=[l for l in self.s.get('acceleratorleases',namespace=self.s.namespace)['items'] if l.get('status',{}).get('phase') not in {'Released','Failed','Expired'}]
                if active_leases:raise ValueError('external session has an active platform Lease')
                write(self.folder/(backend+'-P05-untracked.json'),{'endpoint':endpoint,'activeLeases':active_leases,'direct':observe(cfg['observationURL'])})
                b=self.create(backend,'external-waiter',1)
                pending=wait_for('external occupation blocks evaluated allocation',lambda:self.pending(b),30)
                write(self.folder/(backend+'-P05-pending.json'),pending)
                (folder/'release').touch();code=child.wait(timeout=30)
                if code or 'HOLD_CLOSED=YES' not in (self.folder/(name+'.log')).read_text():raise ValueError('external client did not clean up')
                self.verify(backend,b);self.idle(backend)
            finally:
                if child.poll() is None:
                    (folder/'release').touch();child.wait(timeout=30)
        info=json.loads(command(['docker','inspect',name]).stdout)[0]
        write(self.folder/(backend+'-P05-client.json'),{'id':info['Id'],'state':info['State'],'devices':info['HostConfig'].get('Devices'),'privileged':info['HostConfig']['Privileged'],'image':info['Image']})
        print(f'[PASS] P05 {backend}: 外部占用阻止分配，退出后恢复 / External occupation blocked allocation; recovery after disconnect',flush=True)

    def heterogeneous(self):
        for b in ('corex','mlu'):self.idle(b)
        a=self.create('corex','parallel');self.active('corex',a)
        b=self.create('mlu','parallel');self.active('mlu',b)
        snapshots={driver:observe(self.s.config['backends'][driver]['observationURL']) for driver in ('corex','mlu')}
        if any(value['data']['activeSessions']<1 for value in snapshots.values()):raise ValueError('no true overlap between backends')
        write(self.folder/'P03-overlap.json',snapshots)
        self.release(a);self.release(b);self.verify('corex',a);self.verify('mlu',b)

    def finish(self,backends):
        for b in backends:
            write(self.folder/(b+'-P06-idle.json'),self.idle(b))
            direct=observe(self.s.config['backends'][b]['observationURL']);write(self.folder/(b+'-P06-direct.json'),direct)
            if direct['data']['activeSessions'] or direct['data']['cleanupErrors']:raise ValueError('actual runtime cleanup incomplete')
            raw=self.s.logs(b,since=self.started,tail=-1);(self.folder/(b+'-server.log')).write_text(raw)
            events=[json.loads(line.split('DEMO_SERVER_EVENT ',1)[1]) for line in raw.splitlines() if 'DEMO_SERVER_EVENT ' in line]
            if not any(e.get('event')=='native_launch' and e.get('accepted') is True for e in events) or not any(e.get('event')=='native_sync' and e.get('accepted') is True for e in events):raise ValueError('scheduling native launch/sync evidence missing')
            claims=claim_snapshot(self.s,self.s.config['backends'][b]['endpointName'])
            write(self.folder/(b+'-P06-claims.json'),claims)
            if claims['items']:raise ValueError('residual Endpoint Claim')
        write(self.folder/'events.json',self.s.get('events',namespace=self.s.namespace))
        (self.folder/'controller.log').write_text(self.s.kube('logs','deployment/accelerator-manager','-n',self.s.config['systemNamespace'],'--all-pods=true','--tail=1000'))


def run(system,args):
    name=getattr(args,'run_id',None) or (('scene-' if args.scenario=='scheduling-demo' else 'acceptance-')+args.scenario+'-'+dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dt%H%M%S')+'-'+uuid.uuid4().hex[:4])
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}',name):raise ValueError('Invalid scenario run ID')
    folder=Path(args.out or system.config['results']).resolve()/name
    folder.mkdir(parents=True,exist_ok=bool(getattr(args,'run_id',None)))
    print('验收证据 / Acceptance evidence: '+str(folder),flush=True)
    if args.scenario=='matrix':return matrix(system,args,folder)
    if args.scenario=='scheduling-demo':
        from .scheduling_demo import run as real_competition
        from .retention import process_identity,clean
        write(folder/'scenario.json',dict(demoManaged=True,process=process_identity(),members={},backend=args.backend))
        try:return real_competition(system,args,folder)
        except Exception as error:
            if not (folder/'summary.json').is_file():write(folder/'summary.json',dict(result='FAIL',error=str(error),complete=True))
            raise
        finally:
            if load(folder/'summary.json').get('complete'):
                write(folder/'completed.json',dict(readyForCleanup=True,at=time.time()))
            clean(system,execute=True)
    if args.scenario=='standalone':
        from .standalone_window import run as independent_window
        return independent_window(system,args,folder)
    backends=['corex','mlu'] if args.backend=='both' else [args.backend]
    if args.scenario=='local':
        nodes=system.get('nodes');write(folder/'nodes.json',nodes)
        write(folder/'summary.json',{'result':'SKIP','reason':'no matching local Device Plugin resource; physical devices are not allocatable K8s resources','scenario':'P07'})
        return 0
    if args.scenario=='recovery':
        raise ValueError('P08 is optional; use existing k3s_suite.py --allow-disruption in an exclusive maintenance window')
    suite=Scheduling(system,folder);rows=[]
    if args.scenario=='platform':
        for backend in backends:suite.competition(backend,8)
        suite.finish(backends)
        write(folder/'summary.json',{'result':'PASS','complete':True,'scenario':'P04','backends':backends,'scope':system.config['topology']})
        return 0
    if args.scenario=='scheduling':
        nodes=system.get('nodes');write(folder/'P02-nodes.json',nodes)
        if any('/' in name and any(k in name.lower() for k in ('gpu','npu','mlu')) and str(v)!='0' for n in nodes['items'] for name,v in n['status'].get('allocatable',{}).items()):raise ValueError('this P02 requires no matching advertised local devices')
        for b in backends:write(folder/(b+'-P01-endpoint.json'),suite.idle(b))
        rows.append({'scenario':'P01/P02','result':'PASS','scope':'fresh endpoints, no local advertised capacity; all created Auto tasks require actual Remote selection'})
        if len(backends)==2:
            suite.heterogeneous();rows.append({'scenario':'P03','result':'PASS'})
        for b in backends:
            suite.competition(b);rows.append({'scenario':'P04','backend':b,'result':'PASS'});write(folder/'summary.json',{'complete':False,'rows':rows})
    if args.scenario in {'scheduling','occupation'}:
        for b in backends:
            suite.occupation(b);rows.append({'scenario':'P05','backend':b,'result':'PASS'});write(folder/'summary.json',{'complete':False,'rows':rows})
    suite.finish(backends);rows.append({'scenario':'P06','result':'PASS'})
    write(folder/'summary.json',{'result':'PASS','complete':True,'rows':rows,'scope':system.config['topology']})
    return 0
