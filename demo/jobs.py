"""Small Kubernetes client helpers. The existing controller owns scheduling."""
import datetime as dt
import json
from pathlib import Path
import time

from .system import command
from .verification import load, write


def reason(workload):
    status=workload.get('status', {})
    conditions=status.get('conditions', [])
    waiting=[c for c in conditions if c.get('status') == 'False' and c.get('type') in {'Accepted','Selected','Reserved','RuntimeReady','PodReady'}]
    return '; '.join(c.get('reason','')+': '+c.get('message','') for c in waiting) or status.get('decision', {}).get('reason', 'Not observed')


def worker_exit(pod):
    name=pod.get('_containerName','worker')
    worker=next((c for c in pod.get('status', {}).get('containerStatuses', []) if c['name'] == name), None)
    return worker.get('state', {}).get('terminated', {}).get('exitCode') if worker else None


def identities(system, workload):
    status=workload.get('status', {})
    ref=status.get('podRef')
    pod=system.get('pod',ref['name'],system.namespace) if ref else {}
    if ref and pod['metadata']['uid'] != ref['uid']:
        raise ValueError('Pod replaced; UID mismatch')
    pod['_containerName']=workload['spec']['accelerator']['containerName']
    lease=system.get('acceleratorlease',status['allocationRef'],system.namespace) if status.get('allocationRef') else {}
    if lease and lease['spec']['owner']['uid'] != workload['metadata']['uid']:
        raise ValueError('Lease owner UID mismatch')
    return pod,lease


def execution_summary(workload, pod, lease):
    status=workload.get('status', {})
    code=worker_exit(pod)
    phase=status.get('phase','Unknown')
    released=lease.get('status', {}).get('phase') == 'Released'
    return dict(workload=workload['metadata']['name'], uid=workload['metadata']['uid'], phase=phase,
                execution='Succeeded' if phase == 'Succeeded' and code == 0 else phase,
                exitCode=code, release='Released' if released else lease.get('status', {}).get('phase','Not allocated'),
                numerical='N/A (not configured)',
                result='PASS' if phase == 'Succeeded' and code == 0 and released else 'FAIL' if phase == 'Failed' or code not in (None,0) else 'Pending',
                scope='Job execution; Workload/Pod/Lease identities, exit and own release. No isolated Runtime attribution.',
                artifacts=workload['metadata'].get('annotations', {}).get('accelerator.qcrs.io/output', 'Not configured'), reason=reason(workload))


def template(system, backend, image, name):
    return {'apiVersion':'accelerator.qcrs.io/v1alpha1','kind':'AcceleratorWorkload',
            'metadata':{'name':name,'namespace':system.namespace},
            'spec':{'accelerator':{'deviceType':'GPU' if backend == 'corex' else 'NPU',
                      'vendor':'iluvatar' if backend == 'corex' else 'cambricon', 'count':1, 'containerName':'worker'},
                    'placement':{'mode':'Auto','order':['Local','Remote'],'reservationTTL':'30m'},
                    'podTemplate':{'spec':{'restartPolicy':'Never','automountServiceAccountToken':False,
                        'containers':[{'name':'worker','image':image,'imagePullPolicy':'IfNotPresent',
                                       'command':['/app/compute']}]}}}}


def submit(system, path):
    # Let kubectl parse YAML, including Kubernetes validation. Never apply an
    # arbitrary multi-resource manifest from this narrow task submission entry.
    spec=json.loads(system.kube('create','--dry-run=client','--validate=false','-f',str(path),'-o','json'))
    if spec.get('kind') != 'AcceleratorWorkload' or spec.get('apiVersion') != 'accelerator.qcrs.io/v1alpha1':
        raise ValueError('submit requires one AcceleratorWorkload')
    meta=spec.setdefault('metadata', {})
    if meta.get('namespace',system.namespace) != system.namespace:
        raise ValueError('YAML namespace differs from selected namespace')
    meta['namespace']=system.namespace
    meta.setdefault('labels', {})['accelerator.qcrs.io/console']='custom'
    obj=json.loads(system.kube('create','-f','-','-o','json',obj=spec))
    folder=Path(system.config['results'])/(obj['metadata']['name']+'-'+obj['metadata']['uid'][:8])
    folder.mkdir(parents=True,exist_ok=True)
    write(folder/'custom-workload.json',obj)
    return dict(name=obj['metadata']['name'],uid=obj['metadata']['uid'],namespace=system.namespace,
                runId=folder.name, output=system.result_location(folder), numerical='N/A (not configured)')


def cancel(system, name, expected_uid=None):
    workload=system.get('acceleratorworkload',name,system.namespace)
    uid=workload['metadata']['uid']
    if expected_uid and uid != expected_uid:
        raise ValueError('Workload replaced; UID mismatch; cancellation refused')
    # Kubernetes DELETE preconditions prevent deleting a replacement between
    # this read and the delete. Controller finalizers perform its own cleanup.
    path='/apis/accelerator.qcrs.io/v1alpha1/namespaces/'+system.namespace+'/acceleratorworkloads/'+name
    result=system.kube('delete','--raw='+path,'-f','-',obj={'apiVersion':'v1','kind':'DeleteOptions','preconditions':{'uid':uid}})
    folder=Path(system.config['results'])/('cancel-'+name+'-'+uid[:8]);folder.mkdir(parents=True,exist_ok=True)
    record={'name':name,'uid':uid,'requestedAt':time.time(),'state':'Deletion requested; controller cleanup pending','response':json.loads(result)}
    write(folder/'cancellation.json',record)
    own=Path(system.config['results'])/name
    if (own/'request.json').is_file():write(own/'cancellation.json',record)
    return record


def list_jobs(system):
    workloads=system.get('acceleratorworkloads',namespace=system.namespace)['items']
    items=json.loads(system.kube('get','pods,acceleratorleases','-n',system.namespace,'-o','json'))['items']
    pods={v['metadata']['uid']:v for v in items if v['kind']=='Pod'}
    leases={v['metadata']['name']:v for v in items if v['kind']=='AcceleratorLease'}
    result=[]
    for w in sorted(workloads,key=lambda v:v['metadata']['creationTimestamp'],reverse=True):
        status=w.get('status', {});pod=pods.get(status.get('podRef', {}).get('uid'),{})
        pod['_containerName']=w['spec']['accelerator']['containerName']
        row=execution_summary(w,pod,leases.get(status.get('allocationRef'),{}))
        folder=Path(system.config['results'])/w['metadata']['name']
        if w['metadata'].get('labels',{}).get('accelerator.qcrs.io/demo-run'):
            row['numerical']='Pending (built-in validator)'
        if (folder/'summary.json').is_file():
            summary=load(folder/'summary.json')
            row['verification']=summary.get('verification','Pending')
            row['numerical']=summary.get('numerical','Pending')
            row['output']=system.result_location(folder)
        result.append(row)
    return result


def collect_custom(system, folder):
    original=load(folder/'custom-workload.json')
    w=system.get('acceleratorworkload',original['metadata']['name'],system.namespace)
    if w['metadata']['uid'] != original['metadata']['uid']:
        raise ValueError('Workload replaced; UID mismatch')
    pod,lease=identities(system,w)
    result=execution_summary(w,pod,lease)
    write(folder/'workload.json',w);write(folder/'pod.json',pod);write(folder/'lease.json',lease)
    if pod:
        text=system.kube('logs',pod['metadata']['name'],'-n',system.namespace,'-c',w['spec']['accelerator']['containerName'],'--timestamps','--tail=-1')
        (folder/'stdout.log').write_text(text)
    write(folder/'summary.json',result)
    return result


def pipeline(workload, lease_phase='Unknown', application_events=(), summary=None, endpoint=None, steps=(), request=None):
    """Only label stages supported by observed conditions or application events."""
    meta=workload.get('metadata',{});status=workload.get('status',{})
    conditions={c['type']:c for c in status.get('conditions',[])}
    observed={s['stage']:s for s in steps};summary=summary or {};request=request or {}
    prepared=observed.get('task_prepared',{})
    image=prepared.get('image') or request.get('image')
    received=observed.get('task_received',{})
    rows=[('Task preparation','Confirmed' if received or prepared or request else 'Not observed',received.get('at',prepared.get('at','')),
           request.get('runId',meta.get('name','')))]
    local=observed.get('local_resources_read',{})
    rows.append(('Local resources','Confirmed' if local else 'Not observed',local.get('at',''),
                 'deviceNodes='+str(local.get('deviceNodes','Unknown'))+'; allocatable='+str(local.get('allocatable','Unknown'))))
    target=observed.get('target_preselected',{})
    sdk=observed.get('sdk_ready',{})
    rows.append(('Target / SDK','Confirmed' if target and sdk else 'Running' if target else 'Not observed',target.get('at',''),
                 str(target.get('target',{}).get('pool',target.get('target',{}).get('id','Not selected')))+'; '+str(sdk.get('builder','SDK not observed'))+'; preselection does not acquire a Lease'))
    compiled=observed.get('compile_completed',{});failed=observed.get('compile_failed',{})
    reused=request.get('sourceCompilation','')
    rows.append(('Compilation','Failed' if failed else 'Succeeded' if compiled else 'Running' if observed.get('compile_started') else 'N/A' if reused.startswith(('Prebuilt','Reused')) else 'Pending',
                 compiled.get('at',failed.get('at','')), 'Fresh; exit='+str(compiled.get('exitCode',failed.get('exitCode','Not observed'))) if compiled or failed else reused))
    img=observed.get('image_prepared',{});imported=observed.get('containerd_ready',{})
    rows.append(('Image preparation',img.get('action','Reused' if prepared and not compiled else 'Pending'),img.get('at',''),
                 str(img.get('image',image or 'Not ready'))+'; containerd='+str(imported.get('action','N/A' if request.get('mode')=='standalone' else 'Not observed'))))
    endpoint=endpoint or {};remote=observed.get('remote_status_read',{})
    health=endpoint.get('health',remote.get('health','Unknown'))
    rows.append(('Remote observation','Confirmed' if health=='Healthy' else 'Unknown',
                 endpoint.get('observedAt',remote.get('observedAt','')),
                 'Controller HTTP GET /v1/observation → Endpoint.status; '+str(health)))
    standalone=request.get('mode')=='standalone'
    rows.append(('Submitted', 'N/A' if standalone else 'Confirmed' if meta.get('uid') else 'Not observed',meta.get('creationTimestamp',''),meta.get('uid','Standalone; no Workload' if standalone else '')))
    decision=status.get('decision',{})
    rows.append(('Inspection / decision','N/A' if standalone else 'Confirmed' if decision else 'Not observed',decision.get('decidedAt',''),decision.get('reason','No candidate detail observed')))
    for label,kind in [('Selected / waiting','Selected')]:
        cond=conditions.get(kind,{})
        rows.append((label,'Confirmed' if cond.get('status')=='True' else 'Waiting' if cond.get('status')=='False' else 'Not observed',cond.get('lastTransitionTime',''),cond.get('reason','')+': '+cond.get('message','')))
    lease=workload.get('_lease',{});targets=status.get('decision',{}).get('targets',[])
    target=', '.join(t.get('endpointName','') for t in targets) or 'Not selected'
    rows.append(('Lease','N/A' if standalone else lease_phase,'',status.get('allocationRef','Not allocated')+' → '+target+
                 ('; owner='+str(lease.get('spec',{}).get('owner',{}).get('uid','Unknown')) if lease else '')))
    cond=conditions.get('RuntimeReady',{});ref=status.get('podRef',{})
    waiting=workload.get('_workerState',{}).get('waiting',{})
    detail='Pod '+ref.get('name','not created')+'; injected client Runtime and selected TCP target'
    if waiting:detail+='; '+waiting.get('reason','')+': '+waiting.get('message','')
    rows.append(('Runtime injected / Pod created','Confirmed' if cond.get('status')=='True' else 'Waiting' if ref else 'Not observed',
                 cond.get('lastTransitionTime',''),detail))
    complete=[e for e in application_events if e.get('stage') in {'compute_sync_completed','step_sync_completed','iteration','batch_completed'}]
    submitted=any(e.get('stage') in {'compute_started','prefill_layer_submitted','decode_layer_submitted'} for e in application_events)
    rows.append(('Device computation','Sync observed' if complete else 'Submitted' if submitted else 'Not observed','',complete[-1].get('stage','') if complete else ''))
    rows.append(('Execution',status.get('phase','Unknown'),'','Pod '+workload.get('_podPhase','Unknown')+'; 2 opens Logs'))
    rows.append(('Release',str(summary.get('release','Pending')) if standalone else 'Released' if lease_phase=='Released' or observed.get('lease_released') else 'Pending',observed.get('lease_released',{}).get('at',''),'Own cleanup; can precede result verification'))
    exported=observed.get('artifacts_exported',{});export_error=observed.get('artifact_export_failed',{})
    rows.append(('Result export','Failed' if export_error else 'Exported' if exported or summary.get('export')=='Exported' else 'Running' if observed.get('artifact_export_started') else 'Pending',
                 exported.get('at',''),export_error.get('reason') or exported.get('destination') or 'Read-only collector Pod → client result directory'))
    verified=observed.get('numerical_verified',{})
    rows.append(('Verification',str(summary.get('verification',summary.get('numerical','PASS' if verified else 'Running' if observed.get('numerical_validation_started') else 'Pending'))),
                 verified.get('at',''),'Independent CPU reference / invariants; '+('mismatch='+str(verified['mismatch']) if verified else 'await actual output')))
    return rows


def read_logs(system, name, uid, source='application', tail=250):
    w=system.get('acceleratorworkload',name,system.namespace)
    if uid and w['metadata']['uid'] != uid:
        raise ValueError('Workload replaced; UID mismatch')
    status=w.get('status',{});ref=status.get('podRef')
    if source=='platform':
        pod,lease=identities(system,w)
        evidence=dict(workload=w,lease=lease,podState=pod.get('status',{}))
        events=system.get('events',namespace=system.namespace)['items']
        ids={uid or w['metadata']['uid']}|({ref['uid']} if ref else set())
        evidence['events']=[e for e in events if e.get('involvedObject',{}).get('uid') in ids]
        raw=system.kube('logs','deployment/accelerator-manager','-n',system.config['systemNamespace'],'--all-pods=true','--since-time='+w['metadata']['creationTimestamp'],'--tail='+str(tail))
        return 'Platform · exact Workload/Pod/Lease UID + filtered Controller',json.dumps(evidence,ensure_ascii=False,indent=2)+'\n'+'\n'.join(line for line in raw.splitlines() if name in line or w['metadata']['uid'] in line)
    if source=='events':
        data=system.get('events',namespace=system.namespace)['items']
        ids={w['metadata']['uid']} | ({ref['uid']} if ref else set())
        return 'Scheduler Events · exact Workload/Pod UID', '\n'.join(json.dumps(e,ensure_ascii=False) for e in data if e.get('involvedObject',{}).get('uid') in ids)
    if source=='application':
        if not ref:return 'Application · Pending; no Pod',reason(w)
        pod=system.get('pod',ref['name'],system.namespace)
        if pod['metadata']['uid'] != ref['uid']:raise ValueError('Pod replaced; UID mismatch')
        states=pod.get('status',{}).get('containerStatuses',[])
        worker=next((c for c in states if c['name']==w['spec']['accelerator']['containerName']),{})
        if not worker or 'waiting' in worker.get('state',{}):
            return 'Application · Container waiting',json.dumps(worker.get('state',{}),ensure_ascii=False)
        return 'Application · Pod UID '+ref['uid'],system.kube('logs',ref['name'],'-n',system.namespace,'-c',w['spec']['accelerator']['containerName'],'--timestamps','--tail='+str(tail))
    since=w['metadata']['creationTimestamp']
    if source=='controller':
        raw=system.kube('logs','deployment/accelerator-manager','-n',system.config['systemNamespace'],'--all-pods=true','--since-time='+since,'--tail='+str(tail))
        return 'Controller · name/UID filter', '\n'.join(line for line in raw.splitlines() if name in line or w['metadata']['uid'] in line)
    targets=status.get('decision',{}).get('targets',[])
    endpoint_names={v.get('endpointName') for v in targets}
    backend=next((b for b,c in system.config['backends'].items() if endpoint_names & set(c.get('endpointNames',[c.get('endpointName')]))),None)
    if not backend:return 'Runtime · no remote target selected','N/A; '+reason(w)
    # The Runtime has no client run-ID handshake. These are explicitly aggregate
    # source-window logs, never evidence that a different session belongs to w.
    return 'Runtime · aggregate since '+since+'; no per-task attribution',system.logs(backend,since=since,tail=tail)
