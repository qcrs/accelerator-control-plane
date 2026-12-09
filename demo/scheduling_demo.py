"""Real computation competition; no holds, extra queue or scheduling decisions."""
import argparse
import json
from pathlib import Path
import threading
import time

from .runner import Execution
from .scenarios import Scheduling
from .system import fresh,observe,wait_for
from .verification import load,write


def event(stage, **fields):
    print('DEMO_PLATFORM '+json.dumps(dict(stage=stage,at=time.time(),**fields)),flush=True)


def run(system,args,folder):
    backends=['corex','mlu'] if args.backend=='both' else [args.backend]
    records=[]
    for backend in backends:
        endpoints=[e for e in system.get('acceleratorendpoints')['items'] if e['spec'].get('runtime',{}).get('driver')==backend+'-remote']
        if len(endpoints)!=1 or endpoints[0]['metadata']['name']!=system.config['backends'][backend]['endpointName']:
            raise ValueError('exclusive computation demo requires one compatible Endpoint for this backend; configure a dedicated existing pool/target first')
        Scheduling(system,folder).idle(backend)
        write(folder/(backend+'-candidates.json'),{'items':endpoints,'scope':'single compatible Endpoint; cannot allocate an alternate card'})
        workers=[];errors={};executions={}
        def launch(label,app,target):
            opts=argparse.Namespace(experiment=app,size='demo',mode='managed',verification='job',endpoint=None,observer_url=None,out=None,timeout=args.timeout)
            execution=Execution(system,opts,target);executions[label]=execution
            def work():
                try:execution.run()
                except Exception as error:
                    errors[label]=str(error);write(execution.folder/'failure.json',{'result':'FAIL','error':str(error)})
            thread=threading.Thread(target=work);thread.start();workers.append(thread)
            return execution
        a=launch('A','kmeans',backend)
        def calculating():
            try:
                w=system.get('acceleratorworkload',a.id,system.namespace)
            except RuntimeError as error:
                if 'NotFound' in str(error):return None
                raise
            status=w.get('status',{});ref=status.get('podRef')
            if status.get('phase') in {'Succeeded','Failed'}:raise ValueError('A ended before active computation was observed: '+status['phase'])
            if not ref:return None
            pod=system.get('pod',ref['name'],system.namespace)
            if pod['metadata']['uid']!=ref['uid']:raise ValueError('A Pod UID mismatch')
            worker=next((c for c in pod.get('status',{}).get('containerStatuses',[]) if c['name']=='worker'),{})
            if 'running' not in worker.get('state',{}):return None
            raw=system.kube('logs',ref['name'],'-n',system.namespace,'-c','worker','--tail=1000')
            events=[]
            for line in raw.splitlines():
                if 'DEMO_EVENT ' in line:events.append(json.loads(line.split('DEMO_EVENT ',1)[1]))
            computing=[e for e in events if e.get('stage') in {'compute_started','compute_sync_completed'}]
            observation=observe(system.config['backends'][backend]['observationURL'])
            batches=[e for e in events if e.get('stage')=='batch_completed']
            recent_sync=computing and computing[-1]['stage']=='compute_sync_completed' and time.time()-computing[-1].get('timestamp',0)<10
            more_batches=not batches or batches[-1].get('completed',0)<batches[-1].get('total',0)
            if computing and (computing[-1]['stage']=='compute_started' or recent_sync and more_batches) and observation['data']['activeSessions']>0:
                return dict(workload=w,pod=pod,observation=observation,events=events,evidenceScope='Running application, real compute start/recent sync, remaining batches and active session; no hold')
        failure=None
        try:
            active=wait_for('A actual computation active',calculating,120,.2)
            write(folder/(backend+'-A-computing.json'),active);event('occupied',owner=a.id,backend=backend)
            b=launch('B','transformer',backend)
            def pending():
                if errors:raise ValueError(str(errors))
                w=system.get('acceleratorworkload',a.id,system.namespace)
                if w.get('status',{}).get('phase') in {'Succeeded','Failed'}:raise ValueError('A ended before competition was observed; increase real batches and rerun')
                try:value=Scheduling(system,folder).pending(b.id)
                except RuntimeError as error:
                    if 'NotFound' in str(error):return None
                    raise
                return value
            waiting=wait_for('B evaluated Pending, no Pod, while A computing',pending,40,.25)
            write(folder/(backend+'-B-pending.json'),waiting);event('waiting',owner=a.id,waiter=b.id,backend=backend)
            if args.backend=='both' and backend=='corex':
                c=launch('C','image','mlu')
                def overlap():
                    try:w=system.get('acceleratorworkload',c.id,system.namespace)
                    except RuntimeError as error:
                        if 'NotFound' in str(error):return None
                        raise
                    other=system.get('acceleratorworkload',a.id,system.namespace)
                    if other.get('status',{}).get('phase')=='Succeeded':other=system.get('acceleratorworkload',b.id,system.namespace)
                    if w.get('status',{}).get('phase')!='Running' or other.get('status',{}).get('phase')!='Running':return None
                    observations={k:observe(v['observationURL']) for k,v in system.config['backends'].items()}
                    return {'corex':other,'mlu':w,'observations':observations} if all(v['data']['activeSessions']>0 for v in observations.values()) else None
                write(folder/'heterogeneous-overlap.json',wait_for('independent heterogeneous jobs overlap',overlap,120,.3))
            for worker in workers:worker.join(args.timeout+180)
            if any(worker.is_alive() for worker in workers):raise TimeoutError('job collection still running')
            if errors:raise ValueError(str(errors))
            pa=load(a.folder/'platform/pod.json');pb=load(b.folder/'platform/pod.json')
            ta=next(s['state']['terminated'] for s in pa['status']['containerStatuses'] if s['name']=='worker')
            tb=next(s['state']['terminated'] for s in pb['status']['containerStatuses'] if s['name']=='worker')
            if tb['startedAt']<ta['finishedAt']:raise ValueError('exclusive worker intervals overlap')
            for label,execution in executions.items():
                summary=load(execution.folder/'summary.json')
                if summary['result']!='PASS' or summary.get('verification')!='PASS':raise ValueError('job failed independent verification: '+label)
                records.append(dict(label=label,backend=execution.backend,runId=execution.id,evidence=str(execution.folder),result='PASS'))
            Scheduling(system,folder).idle(backend)
            event('completed',owner=a.id,waiter=b.id,backend=backend)
        except Exception as error:failure=str(error)
        finally:
            for worker in workers:worker.join(args.timeout+180)
            write(folder/'summary.json',dict(result='FAIL' if failure else 'PASS',complete=True,rows=records,error=failure,
                  scope=system.config['topology'],computation='real K-Means and Transformer; no observation holds',errors=errors))
        if failure:raise ValueError(failure)
    return 0
