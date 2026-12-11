#!/usr/bin/env python3
"""Freshly compile the selected demo source, build its image, then submit it."""
import json
from pathlib import Path
import datetime as dt
import copy
import glob
import os
import re
import shutil
import sys
import uuid

from build import ROOT, EVIDENCE, record
from build_workloads import main as build_workloads

sys.path.insert(0, str(ROOT))
from demo.cli import main as run_cli, parser
from demo.deployment import matches, target_records
from demo.system import System, fresh, observe
from demo.verification import write
from demo.event_log import append_event


def preflight(system, args, backend):
    """Inspect real candidates before compiling; this does not acquire a Lease."""
    cfg = system.config['backends'][backend]
    targets = target_records(system.config, backend)
    candidates = []
    if args.mode == 'managed':
        pools = {p['metadata']['name']: p for p in system.get('acceleratorpools')['items']}
        for target in targets:
            endpoint = system.get('acceleratorendpoint', target['id'])
            pool = pools.get(endpoint['spec']['poolRef']['name'], {})
            compatible = bool(pool) and matches(pool['metadata'].get('labels', {}), cfg.get('poolSelector', {}))
            eligible = compatible and not endpoint['spec'].get('unschedulable') and not pool.get('spec', {}).get('unschedulable')
            status = endpoint.get('status', {})
            candidates.append(dict(target=target, eligible=eligible,
                                   healthy=eligible and fresh(endpoint) and status.get('health') == 'Healthy',
                                   observation=status))
    else:
        if args.endpoint:
            if not args.observer_url and args.endpoint != cfg.get('computeEndpoint'):
                raise ValueError('An overridden Standalone endpoint also requires its own --observer-url')
            targets = [dict(targets[0], computeEndpoint=args.endpoint,
                            observationURL=args.observer_url or cfg.get('observationURL'))]
        for target in targets:
            try:
                observation = observe(args.observer_url or target['observationURL'])
                data = observation['data']
                healthy = data.get('driver') == backend+'-remote' and data['healthy'] and not data['cleanupErrors'] and data.get('capacity', 0)>0
                candidates.append(dict(target=target, eligible=True, healthy=healthy, observation=observation))
            except Exception as error:candidates.append(dict(target=target, eligible=True, healthy=False, error=str(error)))
    healthy = [c for c in candidates if c['healthy']]
    if not healthy and not args.wait_for_target:
        raise ValueError(backend+': no fresh healthy compatible target; configure a reachable Endpoint or explicitly use --wait-for-target for Managed queuing')
    if not healthy and args.mode == 'standalone':raise ValueError('Standalone requires a healthy idle target before compilation')
    idle=[c for c in healthy if c['observation']['data']['activeSessions']==0] if args.mode=='standalone' else []
    chosen = (idle or healthy or candidates)[0]
    if args.mode == 'standalone' and chosen['observation']['data']['activeSessions']:
        raise ValueError('Standalone target is occupied; no platform Lease protection')
    cfg.update(endpointName=chosen['target']['id'], computeEndpoint=chosen['target']['computeEndpoint'],
               observationURL=chosen['target']['observationURL'])
    return dict(backend=backend, at=dt.datetime.now(dt.timezone.utc).isoformat(),
                selectedTarget=chosen['target'], candidates=candidates, lease='Not acquired; controller re-evaluates after compilation')


def prepare_source(args):
    """Shared by the console, CLI and scheduling scenes; never submits a job."""
    from demo.retention import clean, process_identity
    system=System(args.config,args.context,args.namespace)
    backend=args.backend
    if backend not in system.config['backends']:raise ValueError('Requested backend is not configured: '+backend)
    run_id=getattr(args,'run_id',None) or 'source-'+uuid.uuid4().hex+'-'+backend
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,48}',run_id):raise ValueError('Invalid run ID')
    folder=Path(args.out or system.config['results'])/run_id
    folder.mkdir(parents=True,exist_ok=True)
    request_path=folder/'request.json'
    previous=json.loads(request_path.read_text()) if request_path.exists() else {}
    if (folder/'completed.json').exists() or (folder/'platform/submitted.json').exists():
        raise ValueError('Run ID already used; use resume to collect it, or a new run ID')
    if previous and (previous.get('backend')!=backend or previous.get('experiment')!=args.experiment):
        raise ValueError('Run ID belongs to a different task')
    request=dict(previous,runId=run_id,backend=backend,experiment=args.experiment,mode=args.mode,profile=args.size,
                 startedAt=previous.get('startedAt',dt.datetime.now(dt.timezone.utc).isoformat()),
                 demoManaged=True,process=process_identity(),sourceCompilation='Fresh',scenario=getattr(args,'scenario_group',None),
                 export='Not submitted',verification=args.verification)
    from demo.profiles import plan as computation_plan
    request['computation']=computation_plan(args.experiment,args.size,backend)
    write(request_path,request)
    append_event(folder,'task_received',source='build',backend=backend,application=args.experiment,profile=args.size,mode=args.mode,host=os.uname().nodename)
    print('[INFO] Run ID: '+run_id+'; phase=preflight',flush=True)
    clean(system,execute=True)
    build=folder/'build';build.mkdir(exist_ok=True)
    snapshot=build/'config.json'
    try:
        devices=sorted({p for pattern in ('/dev/iluvatar*','/dev/cambricon*','/dev/cndrv*','/dev/nvidia*') for p in glob.glob(pattern)})
        nodes=system.get('nodes')['items'] if args.mode=='managed' else []
        local=dict(host=os.uname().nodename,architecture=os.uname().machine,deviceNodes=devices,
                   resultDisk=dict(zip(('totalBytes','usedBytes','freeBytes'),shutil.disk_usage(folder))),
                   nodeConditions={n['metadata']['name']:n.get('status',{}).get('conditions',[]) for n in nodes},
                   allocatable={n['metadata']['name']:{k:v for k,v in n.get('status',{}).get('allocatable',{}).items() if any(x in k.lower() for x in ('gpu','mlu','npu'))} for n in nodes})
        write(build/'local-resources.json',local)
        append_event(folder,'local_resources_read',source='build',backend=backend,**local)
        if args.mode=='managed' and not any(not n.get('spec',{}).get('unschedulable') and
                any(c['type']=='Ready' and c['status']=='True' for c in n.get('status',{}).get('conditions',[])) and
                not any(c['type'] in {'DiskPressure','MemoryPressure','PIDPressure'} and c['status']=='True' for c in n.get('status',{}).get('conditions',[])) for n in nodes):
            raise ValueError('No Ready client Kubernetes node without resource pressure; inspect local-resources.json before building')
        plan=preflight(system,args,backend)
        write(build/'target-plan.json',plan)
        append_event(folder,'target_preselected',source='build',backend=backend,target=plan['selectedTarget'],lease='Not acquired')
        current=copy.deepcopy(system.config)
        current.update(workspaceRoot=str(system.workspace),sourceBuildEnabled=False)
        current['backends']={backend:current['backends'][backend]}
        current['backends'][backend]['sourceRunId']=run_id
        write(snapshot,current)
        build_workloads(['--config',str(snapshot),'--run-dir',str(folder),'--backends',backend,'--apps',args.experiment,
                         *(['--docker-only'] if args.mode=='standalone' else [])])
        current=json.loads(snapshot.read_text());bc=current['backends'][backend]
        request.update(image=bc['image'],applicationSha256=bc['applicationHashes'][args.experiment],
                       sourceBuildEvidence=bc['sourceBuildEvidence'],export='Pending export' if args.mode=='managed' else 'bind mount')
        write(request_path,request)
        print('SOURCE_TASK_IMAGE '+json.dumps(dict(backend=backend,app=args.experiment,image=bc['image'],applicationSha256=request['applicationSha256'])),flush=True)
        prepared=copy.copy(args);prepared.config=str(snapshot);prepared.run_id=run_id
        return System(snapshot,args.context,args.namespace),prepared
    except BaseException as error:
        append_event(folder,'task_failed',source='build',backend=backend,error=str(error))
        write(folder/'summary.json',dict(runId=run_id,result='FAIL',error=str(error),backend=backend,mode=args.mode,
              execution='Not submitted',verification='Not performed',release='No Workload/Lease created',finishedAt=__import__('time').time()))
        write(folder/'completed.json',dict(readyForCleanup=True,at=dt.datetime.now(dt.timezone.utc).isoformat()))
        try:clean(system,execute=True)
        except Exception as cleanup_error:print('[CLEANUP] '+str(cleanup_error),flush=True)
        raise


def execute_source(args):
    if args.experiment == 'api':
        raise SystemExit('run-source supports image/kmeans/transformer; API probes use the existing run command.')
    if args.mode=='managed' and args.endpoint:raise ValueError('Managed rejects --endpoint override')
    if args.backend=='both' and (args.endpoint or args.observer_url):raise ValueError('--backend both requires separate backend addresses in config')
    system=System(args.config,args.context,args.namespace)
    backends=list(system.config['backends']) if args.backend=='both' else [args.backend]
    def execute(backend):
        selected=copy.copy(args);selected.backend=backend
        prepared_system,selected=prepare_source(selected)
        values = ['--config', selected.config, '--lang', args.lang, '--timeout', str(args.timeout),
                  'run', args.experiment, '--backend', backend, '--mode', args.mode,
                  '--size', args.size, '--verification', args.verification, '--reuse-image']
        for key in ('out', 'context', 'namespace', 'endpoint', 'observer_url'):
            if getattr(args, key, None):values += ['--'+key.replace('_', '-'), str(getattr(args, key))]
        return run_cli(values)
    if len(backends)==1:return execute(backends[0])
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=len(backends)) as workers:
        results=list(workers.map(execute,backends))
    return 1 if any(results) else 0


def main(argv=None):
    values = ['--config', str(ROOT/'bin/demo/config.vm-local.json'), '--lang', 'zh', 'run', '--verification', 'job',
              *(sys.argv[1:] if argv is None else argv)]
    args = parser().parse_args(values)
    return execute_source(args)


if __name__ == '__main__':
    sys.exit(main())
