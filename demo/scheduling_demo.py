"""Source-built A/B competition and optional C on another healthy backend."""
import argparse
import copy
import datetime as dt
import json
import sys
import threading
import time
import uuid

from .deployment import COMPATIBILITY_LABEL, POOL_LABEL, matches
from .event_log import append_event
from .runner import Execution, claim_snapshot
from .scenarios import Scheduling
from .system import ROOT, System, fresh, observe, wait_for
from .verification import load, write


def select_pool(system, backend, folder):
    """Narrow the existing placement selector; never create/pin an allocation."""
    cfg=system.config['backends'][backend];endpoints=system.get('acceleratorendpoints')['items']
    for pool in system.get('acceleratorpools')['items']:
        spec=pool['spec'];labels=pool['metadata'].get('labels',{});name=pool['metadata']['name']
        if spec.get('location')!='Remote' or spec.get('unschedulable') or not matches(labels,cfg.get('poolSelector',{})):continue
        if spec.get('remote',{}).get('allocationMode','ExclusiveEndpoint')!='ExclusiveEndpoint':continue
        candidates=[e for e in endpoints if e['spec']['poolRef']['name']==name and
                    e['spec'].get('runtime',{}).get('driver')==backend+'-remote' and not e['spec'].get('unschedulable') and
                    matches(e['metadata'].get('labels',{}),spec.get('remote',{}).get('endpointSelector',{}))]
        if len(candidates)!=1:continue
        endpoint=candidates[0]
        target=next((t for t in cfg.get('targets',[]) if t['id']==endpoint['metadata']['name']),None)
        if not target or not fresh(endpoint) or endpoint.get('status',{}).get('health')!='Healthy':continue
        if labels.get(POOL_LABEL)!=name or not labels.get(COMPATIBILITY_LABEL):
            raise ValueError('Reapply target configuration to label the existing pool: '+name)
        value=copy.deepcopy(system.config);value['workspaceRoot']=str(system.workspace);chosen=value['backends'][backend]
        chosen.update(targets=[target],endpointNames=[target['id']],endpointName=target['id'],
                      computeEndpoint=target['computeEndpoint'],observationURL=target['observationURL'])
        chosen.setdefault('poolSelector',{}).setdefault('matchLabels',{})[POOL_LABEL]=name
        path=folder/('selection-'+backend+'.json');write(path,value)
        write(folder/(backend+'-candidates.json'),dict(pool=pool,items=candidates,selector=chosen['poolSelector'],
              scope='Existing exclusive pool with one eligible compatible Endpoint'))
        return System(path,system.context,system.namespace)
    raise ValueError(backend+': no healthy existing exclusive pool with exactly one eligible compatible Endpoint')


def computing(system, execution):
    try:w=system.get('acceleratorworkload',execution.id,system.namespace)
    except RuntimeError as error:
        if 'NotFound' in str(error):return None
        raise
    status=w.get('status',{});ref=status.get('podRef')
    if status.get('phase') in {'Succeeded','Failed'} or not ref:return None
    pod=system.get('pod',ref['name'],system.namespace)
    if pod['metadata']['uid']!=ref['uid']:raise ValueError('Worker Pod UID changed')
    worker=next((c for c in pod.get('status',{}).get('containerStatuses',[]) if c['name']=='worker'),{})
    if 'running' not in worker.get('state',{}):return None
    raw=system.kube('logs',ref['name'],'-n',system.namespace,'-c','worker','--tail=1000')
    events=[json.loads(line.split('DEMO_EVENT ',1)[1]) for line in raw.splitlines() if 'DEMO_EVENT ' in line]
    calculations=[e for e in events if e.get('stage') in {'compute_started','compute_sync_completed'}]
    batches=[e for e in events if e.get('stage')=='batch_completed']
    if not calculations:return None
    last=calculations[-1];more=not batches or batches[-1].get('completed',0)<batches[-1].get('total',0)
    underway=last['stage']=='compute_started' or (time.time()-last.get('timestamp',0)<10 and more)
    observation=observe(execution.url)
    if not underway or not observation['data']['activeSessions']:return None
    return dict(workload=w,pod=pod,observation=observation,events=events,
                evidenceScope='Actual compute start/recent sync, unfinished batches and live native session; no holds')


def handoff(system,owner,waiter):
    """Observe B's real worker start and A's released, UID-bound Lease."""
    states={}
    for label,execution in [('owner',owner),('waiter',waiter)]:
        w=system.get('acceleratorworkload',execution.id,system.namespace)
        status=w.get('status',{});ref=status.get('podRef')
        if status.get('phase')=='Failed':raise ValueError(execution.id+' failed before handoff')
        if not ref:return None
        pod=system.get('pod',ref['name'],system.namespace)
        if pod['metadata']['uid']!=ref['uid']:raise ValueError('Handoff Pod UID changed')
        worker=next((c.get('state',{}) for c in pod.get('status',{}).get('containerStatuses',[]) if c['name']=='worker'),{})
        states[label]=dict(workload=w,pod=pod,worker=worker)
    finished=states['owner']['worker'].get('terminated',{}).get('finishedAt')
    started=(states['waiter']['worker'].get('running') or states['waiter']['worker'].get('terminated') or {}).get('startedAt')
    if not finished or not started:return None
    if dt.datetime.fromisoformat(started.replace('Z','+00:00'))<dt.datetime.fromisoformat(finished.replace('Z','+00:00')):
        raise ValueError('Exclusive worker intervals overlap')
    w=states['owner']['workload'];lease_name=w.get('status',{}).get('allocationRef')
    if not lease_name:return None
    lease=system.get('acceleratorlease',lease_name,system.namespace)
    if lease.get('spec',{}).get('owner',{}).get('uid')!=w['metadata']['uid']:raise ValueError('Handoff Lease owner UID changed')
    if lease.get('status',{}).get('phase')!='Released':return None
    return dict(owner=owner.id,waiter=waiter.id,ownerFinishedAt=finished,waiterStartedAt=started,
                ownerUID=w['metadata']['uid'],waiterUID=states['waiter']['workload']['metadata']['uid'],
                ownerLease=lease,ownerPodUID=states['owner']['pod']['metadata']['uid'],waiterPodUID=states['waiter']['pod']['metadata']['uid'])


def run(system,args,folder):
    sys.path.insert(0,str(ROOT/'deploy/vm-local'))
    from run_source import prepare_source
    requested=list(system.config['backends']) if args.backend=='both' else [args.backend]
    preferred=getattr(args,'primary_backend',None)
    if preferred:
        if preferred not in requested:raise ValueError('Primary backend must be included in --backend')
        requested=[preferred,*[b for b in requested if b!=preferred]]
    selected={};skips={};workers=[];executions={};errors={};rows=[];failure=None
    for backend in requested:
        try:
            selected[backend]=select_pool(system,backend,folder)
            Scheduling(selected[backend],folder).idle(backend)
        except Exception as error:
            selected.pop(backend,None)
            if args.backend!='both':raise
            skips[backend]=str(error)
    if not selected:raise ValueError('No healthy compatible backend for A/B: '+str(skips))
    primary=next(iter(selected));other=next((b for b in selected if b!=primary),None);prepared={}
    try:
        # Every source image is ready before A starts; compilation acquires no Lease.
        tasks=[('A','kmeans',primary),('B','transformer',primary)]
        if other:tasks.append(('C','image',other))
        else:rows.append(dict(label='C',result='SKIP',reason='No second healthy compatible backend',details=skips))
        metadata=load(folder/'scenario.json')
        metadata.update(runId=folder.name,scenario='scheduling-demo',primaryBackend=primary,independentBackend=other,
                        planned={label:dict(app=app,backend=backend,runId='demo-'+backend+'-'+label.lower()+'-'+uuid.uuid4().hex[:12]) for label,app,backend in tasks})
        write(folder/'scenario.json',metadata)
        for label,app,backend in tasks:
            options=argparse.Namespace(config=str(folder/('selection-'+backend+'.json')),context=system.context,
                    namespace=system.namespace,experiment=app,backend=backend,size='demo',mode='managed',verification='job',
                    endpoint=None,observer_url=None,out=str(folder.parent),timeout=args.timeout,wait_for_target=False,
                    scenario_group=folder.name,run_id=metadata['planned'][label]['runId'])
            source_system,options=prepare_source(options);prepared[label]=(source_system,options,backend)
            metadata=load(folder/'scenario.json');metadata.setdefault('members',{})[label]=options.run_id
            write(folder/'scenario.json',metadata)
            append_event(folder,'image_prepared',source='build',backend=backend,label=label,run=options.run_id,
                         action='Ready before competition')

        def launch(label):
            source_system,options,backend=prepared[label]
            execution=Execution(source_system,options,backend);executions[label]=execution
            def work():
                try:execution.run()
                except Exception as error:errors[label]=str(error);write(execution.folder/'failure.json',dict(result='FAIL',error=str(error)))
            thread=threading.Thread(target=work,name='demo-scene-'+label);thread.start();workers.append(thread)
            return execution

        a=launch('A');active=wait_for('A actual computation',lambda:computing(system,a),180,.2)
        write(folder/'A-computing.json',active);append_event(folder,'occupied',backend=primary,owner=a.id)
        b=launch('B')
        def pending():
            if errors:raise ValueError(str(errors))
            state=system.get('acceleratorworkload',a.id,system.namespace).get('status',{})
            if state.get('phase') in {'Succeeded','Failed'}:raise ValueError('A ended before B competition was observed')
            try:waiting=Scheduling(system,folder).pending(b.id)
            except RuntimeError as error:
                if 'NotFound' in str(error):return None
                raise
            if not waiting:return None
            claims=claim_snapshot(system,a.config['endpointName'])
            if len([c for c in claims['items'] if c.get('spec',{}).get('holderIdentity')])!=1:
                raise ValueError('Expected exactly one A Claim while B is Pending')
            return dict(workload=waiting,claims=claims,owner=state,evaluatedPending=True,noPod=True,noAllocation=True)
        write(folder/'B-pending.json',wait_for('B evaluated Pending without conflicting resources',pending,45,.2))
        append_event(folder,'waiting',backend=primary,owner=a.id,waiter=b.id)
        if other:
            c=launch('C')
            def overlap():
                if errors:raise ValueError(str(errors))
                independent=computing(system,c)
                if not independent:return None
                for label,execution in [('A',a),('B',b)]:
                    running=computing(system,execution)
                    if running:return dict(observedAt=time.time(),primary=dict(label=label,**running),independent=independent)
            write(folder/'heterogeneous-overlap.json',wait_for('C actual computation overlaps A or B',overlap,180,.2))
        def transitioned():
            if errors:raise ValueError(str(errors))
            return handoff(system,a,b)
        transition=wait_for('A release and B actual worker start',transitioned,args.timeout,.5)
        write(folder/'handoff.json',transition)
        append_event(folder,'released',backend=primary,owner=a.id,lease=transition['ownerLease']['metadata']['name'],
                     finishedAt=transition['ownerFinishedAt'])
        append_event(folder,'handoff',backend=primary,owner=a.id,waiter=b.id,startedAt=transition['waiterStartedAt'])
        for worker in workers:worker.join(args.timeout+180)
        if any(w.is_alive() for w in workers):raise TimeoutError('Scene export/verification still running')
        if errors:raise ValueError(str(errors))
        pa=load(a.folder/'platform/pod.json');pb=load(b.folder/'platform/pod.json')
        ta=next(c['state']['terminated'] for c in pa['status']['containerStatuses'] if c['name']=='worker')
        tb=next(c['state']['terminated'] for c in pb['status']['containerStatuses'] if c['name']=='worker')
        if tb['startedAt']<ta['finishedAt']:raise ValueError('Exclusive worker intervals overlap')
        if transition['ownerFinishedAt']!=ta['finishedAt'] or transition['waiterStartedAt']!=tb['startedAt']:
            raise ValueError('Handoff evidence differs from final worker identities/times')
        for label,execution in executions.items():
            summary=load(execution.folder/'summary.json')
            if summary.get('result')!='PASS' or summary.get('verification')!='PASS':raise ValueError('Independent verification failed: '+label)
            rows.append(dict(label=label,backend=execution.backend,runId=execution.id,evidence=str(execution.folder),result='PASS'))
        for backend,s in selected.items():Scheduling(s,folder).idle(backend)
        append_event(folder,'completed',backend=primary,owner=a.id,waiter=b.id)
    except Exception as error:failure=str(error)
    finally:
        for worker in workers:worker.join(args.timeout+180)
        for label,(_,options,backend) in prepared.items():
            if label in executions:continue
            target=folder.parent/options.run_id
            append_event(target,'task_failed',backend=backend,error='Scene stopped before submission: '+str(failure))
            write(target/'summary.json',dict(runId=options.run_id,result='Cancelled',execution='Not submitted',
                  verification='Not performed',release='No Workload/Lease created',error=failure,finishedAt=time.time()))
            write(target/'completed.json',dict(readyForCleanup=True,at=time.time()))
        write(folder/'summary.json',dict(runId=folder.name,scenario='scheduling-demo',result='FAIL' if failure else 'PASS',complete=not any(w.is_alive() for w in workers),
              rows=rows,error=failure,errors=errors,scope=system.config['topology'],
              computation='Freshly compiled real A/B/C; existing exclusive pool and selector; no holds'))
    if failure:raise ValueError(failure)
    return 0
