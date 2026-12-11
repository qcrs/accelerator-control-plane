"""Small, owned-run retention: active work plus one latest result per backend.

No daemon or second job ledger. The index is derived from per-run evidence and
the actual Kubernetes objects. Unknown ownership and unfinished export stay put.
"""
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import time

from .system import command
from .verification import load, write

LABEL='accelerator.qcrs.io/demo-run'
TERMINAL={'Succeeded','Failed'}
RELEASED={'Released','Expired','Failed'}
APPS={'api','transformer','kmeans','image','operators','hold'}


def process_identity(pid=None):
    pid=pid or os.getpid()
    try:return dict(pid=pid,startTicks=Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[19])
    except OSError:return dict(pid=pid,startTicks=None)


def process_alive(identity):
    if not isinstance(identity,dict) or not identity.get('pid') or not identity.get('startTicks'):return False
    current=process_identity(identity['pid'])
    return current.get('startTicks')==identity['startTicks']


def read(path,default=None):
    try:
        value=load(path)
        return value if isinstance(value,dict) else ({} if default is None else default)
    except (OSError,ValueError):return {} if default is None else default


def records(root):
    result=[]
    if not root.is_dir():return result
    for folder in root.iterdir():
        if not folder.is_dir() or folder.is_symlink() or folder.name.startswith('.'):continue
        req=read(folder/'request.json');manifest=read(folder/'manifest.json');summary=read(folder/'summary.json')
        if (folder/'archive.json').exists() or (folder/'custom-workload.json').exists() or (folder/'scenario.json').exists():continue
        own=req.get('demoManaged') is True or (folder.name.startswith(('demo-','source-')) and manifest.get('runId')==folder.name and req.get('experiment') in APPS)
        if not own:continue
        completion=read(folder/'completed.json')
        complete=bool(completion.get('readyForCleanup')) or (not completion and manifest.get('runId')==folder.name and summary.get('result') in {'PASS','FAIL','Cancelled'} and not process_alive(req.get('process')))
        at=summary.get('finishedAt') or req.get('startedAt') or folder.stat().st_mtime
        if isinstance(at,str):
            try:at=dt.datetime.fromisoformat(at.replace('Z','+00:00')).timestamp()
            except ValueError:at=folder.stat().st_mtime
        result.append(dict(id=folder.name,path=folder,request=req,summary=summary,manifest=manifest,
                           backend=req.get('backend',manifest.get('backend')),complete=complete,at=at,
                           group=req.get('scenario'),active=not complete))
    return result


def snapshot(system):
    workloads=system.get('acceleratorworkloads',namespace=system.namespace)['items']
    objects=json.loads(system.kube('get','pods,persistentvolumeclaims,acceleratorleases','-n',system.namespace,'-o','json'))['items']
    claims=system.get('leases.coordination.k8s.io',namespace=system.config['systemNamespace'])['items']
    return dict(workloads=workloads,objects=objects,claims=claims,namespace=system.namespace)


def resource_guard(record,snap):
    if record['request'].get('mode')!='managed':return None
    name=record['id']
    saved=read(record['path']/'platform/submitted.json') or read(record['path']/'platform/workload.json')
    namespace=saved.get('metadata',{}).get('namespace') or record['request'].get('namespace')
    if namespace and snap.get('namespace') and namespace!=snap['namespace']:return 'Different namespace; run cleanup with its own namespace'
    expected=saved.get('metadata',{}).get('uid')
    if not expected and any(o['metadata'].get('labels',{}).get(LABEL)==name for o in snap['objects']):return 'Resource ownership has no saved Workload UID'
    w=next((w for w in snap['workloads'] if w['metadata']['name']==name),None)
    if w:
        if not expected or w['metadata']['uid']!=expected:return 'Workload ownership not confirmed / UID changed'
        if w.get('status',{}).get('phase') not in TERMINAL or w['metadata'].get('deletionTimestamp'):return 'Workload still active / finalizing'
    leases=[v for v in snap['objects'] if v['kind']=='AcceleratorLease' and v.get('spec',{}).get('owner',{}).get('uid')==expected] if expected else []
    if any(v.get('status',{}).get('phase') not in RELEASED for v in leases):return 'Own Lease has not released'
    lease_names={v['metadata']['name'] for v in leases}
    for claim in snap['claims']:
        a=claim['metadata'].get('annotations',{})
        if a.get('accelerator.qcrs.io/lease-name') in lease_names and a.get('accelerator.qcrs.io/lease-namespace')==system_namespace(record,snap) and claim.get('spec',{}).get('holderIdentity'):
            return 'Own Endpoint Claim still held'
    pods=[v for v in snap['objects'] if v['kind']=='Pod' and v['metadata'].get('labels',{}).get(LABEL)==name]
    if any(v.get('status',{}).get('phase') not in TERMINAL for v in pods):return 'Worker / Collector still active'
    for pvc in (v for v in snap['objects'] if v['kind']=='PersistentVolumeClaim' and v['metadata'].get('labels',{}).get(LABEL)==name):
        for pod in (v for v in snap['objects'] if v['kind']=='Pod' and v.get('status',{}).get('phase') not in TERMINAL):
            if any(v.get('persistentVolumeClaim',{}).get('claimName')==pvc['metadata']['name'] for v in pod.get('spec',{}).get('volumes',[])):
                return 'PVC is mounted by an active Pod'
    exported=read(record['path']/'execution/export.json').get('completed') is True
    if saved and not exported and not (record['path']/'artifacts/local-inspection.json').is_file() and record['summary'].get('execution')!='Not submitted':
        return 'Export incomplete; retain PVC and diagnostics for resume'
    return None


def system_namespace(record,snap):
    saved=read(record['path']/'platform/submitted.json') or read(record['path']/'platform/workload.json')
    return saved.get('metadata',{}).get('namespace') or record['request'].get('namespace')


def choose(items,live_ids=()):
    active={r['id'] for r in items if r['active']}|set(live_ids)
    groups={r['group'] for r in items if r['id'] in active and r['group']}
    active|={r['id'] for r in items if r['group'] in groups}
    latest={}
    for r in sorted(items,key=lambda r:r['at'],reverse=True):
        if r['complete'] and r['id'] not in active and r['backend'] and r['backend'] not in latest:latest[r['backend']]=r['id']
    keep=active|set(latest.values())
    latest_groups={r['group'] for r in items if r['id'] in keep and r['group']}
    keep|={r['id'] for r in items if r['group'] in latest_groups}
    return active,latest,keep


def delete_object(system,obj):
    meta=obj['metadata'];kind=obj['kind'];namespace=meta.get('namespace',system.namespace)
    group,resource={'AcceleratorWorkload':('accelerator.qcrs.io/v1alpha1','acceleratorworkloads'),
                    'AcceleratorLease':('accelerator.qcrs.io/v1alpha1','acceleratorleases'),
                    'Pod':('', 'pods'),'PersistentVolumeClaim':('', 'persistentvolumeclaims')}[kind]
    url=('/apis/'+group if group else '/api/v1')+'/namespaces/'+namespace+'/'+resource+'/'+meta['name']
    system.kube('delete','--raw='+url,'-f','-',obj={'apiVersion':'v1','kind':'DeleteOptions','preconditions':{'uid':meta['uid']}})
    if kind=='AcceleratorWorkload':
        deadline=time.monotonic()+20
        while True:
            try:system.get('acceleratorworkload',meta['name'],namespace)
            except RuntimeError as e:
                if 'NotFound' in str(e):break
                raise
            if time.monotonic()>deadline:raise RuntimeError('Workload finalizer still running; retaining result and PVC')
            time.sleep(.2)


def remove_resources(system,record,snap):
    name=record['id']
    if record['request'].get('mode')=='standalone':
        saved=read(record['path']/'execution/container.json')
        actual=command(['docker','inspect',name],check=False)
        if actual.returncode:
            if 'no such' not in actual.stderr.lower():raise RuntimeError(actual.stderr)
            return
        container=json.loads(actual.stdout)[0]
        if container['Id']!=saved.get('Id') or container['State']['Running']:raise RuntimeError('Standalone container identity changed or still running')
        command(['docker','rm',name]);return
    w=next((w for w in snap['workloads'] if w['metadata']['name']==name),None)
    if w:delete_object(system,w)
    for obj in snap['objects']:
        if obj['kind'] in {'Pod','PersistentVolumeClaim'} and obj['metadata'].get('labels',{}).get(LABEL)==name:
            try:delete_object(system,obj)
            except RuntimeError as e:
                if 'NotFound' not in str(e):raise
    # Released leases are usually garbage-collected by the Workload owner.
    # Never remove Claim objects or bypass the controller's finalizers.


def image_refs(value):
    refs=set()
    if isinstance(value,dict):
        for k,v in value.items():
            if isinstance(v,str) and k in {'image','clientImage','serverImage','builderImage','workloadBaseImage','cliImage'}:refs.add(v)
            elif k=='imageRefs' and isinstance(v,list):refs.update(x for x in v if isinstance(x,str))
            else:refs.update(image_refs(v))
    elif isinstance(value,list):
        for v in value:refs.update(image_refs(v))
    return refs


def clean_images(system,removed,kept,snap):
    if not shutil.which('docker'):return []
    removed_ids={r['id'] for r in removed}
    remaining=dict(workloads=[w for w in snap['workloads'] if w['metadata']['name'] not in removed_ids],
                   objects=[o for o in snap['objects'] if o['metadata'].get('labels',{}).get(LABEL) not in removed_ids])
    protected=image_refs(system.config)|image_refs(remaining)
    root=Path(system.config['results'])
    for r in kept:
        protected|=image_refs(r['request'])|image_refs(read(r['path']/'build/config.json'))
    protected|=image_refs(read(Path(system.config.get('archiveRoot',system.workspace.parent/'archives'))/'archive-index.json'))
    active_backends={r['backend'] for r in kept if r['active']}
    candidates=set()
    for r in removed:
        candidates|=image_refs(r['request'])|image_refs(read(r['path']/'build/config.json'))
        for meta in (r['path']/'build').glob('build-summary.json'):candidates|=image_refs(read(meta))
    listing=command(['docker','image','ls','--filter','label=accelerator.qcrs.io/content-fingerprint','--format','{{.Repository}}:{{.Tag}}'],check=False)
    if listing.returncode==0:candidates.update(listing.stdout.splitlines())
    results=[]
    platform=Path(os.environ.get('ACCELERATOR_PLATFORM_ROOT',system.workspace.parent))
    locks=platform/'evidence';locks.mkdir(parents=True,exist_ok=True)
    for tag in sorted(candidates-protected):
        m=re.fullmatch(r'(corex|mlu)-demo-workloads:vm-compiled-[a-f0-9]{12,64}',tag)
        if not m or m[1] in active_backends:continue
        with (locks/('.workload-build-'+m[1]+'.lock')).open('w') as build_lock,(locks/'.image-import.lock').open('w') as import_lock:
            try:
                fcntl.flock(build_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                fcntl.flock(import_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:continue
            inspected=command(['docker','image','inspect',tag],check=False)
            if inspected.returncode:continue
            info=json.loads(inspected.stdout)[0]
            fingerprint=(info.get('Config',{}).get('Labels') or {}).get('accelerator.qcrs.io/content-fingerprint')
            if not fingerprint or not tag.endswith(fingerprint):continue
            p=command(['docker','image','rm',tag],check=False)
            result=dict(image=tag,dockerExitCode=p.returncode)
            if p.returncode:result['reason']=p.stderr[-400:]
            k3s=platform/'tools/bin/k3s'
            if k3s.is_file() and p.returncode==0:
                normalized=tag if '/' in tag else 'docker.io/library/'+tag
                ctr=command(['sudo',k3s,'ctr','-n','k8s.io','images','remove',normalized],check=False)
                result['containerdExitCode']=ctr.returncode
            results.append(result)
    return results


def clean(system,execute=False):
    root=Path(system.config['results']).resolve();root.mkdir(parents=True,exist_ok=True)
    with (root/'.retention.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        items=records(root);snap={'workloads':[],'objects':[],'claims':[]};errors=[]
        needs_api=any(r['request'].get('mode')=='managed' for r in items)
        if needs_api:
            try:snap=snapshot(system)
            except Exception as error:errors.append(str(error))
        live={w['metadata']['name'] for w in snap['workloads'] if w.get('status',{}).get('phase') not in TERMINAL}
        for r in items:
            if r.get('group'):
                group=(root/r['group']).resolve()
                if group.parent==root and not (group/'completed.json').exists() and process_alive(read(group/'scenario.json').get('process')):
                    r['active']=True;r['guard']='Active scenario retains all members'
            if r['request'].get('mode')=='managed' and errors:r['active']=True;r['guard']='Platform state unavailable'
            elif needs_api and r['request'].get('mode')=='managed':
                guard=resource_guard(r,snap)
                if guard:r['active']=True;r['guard']=guard
        active,latest,keep=choose(items,live)
        doomed=[r for r in items if r['id'] not in keep]
        plan=dict(active=sorted(active),latest=latest,delete=[r['id'] for r in doomed],
                  retained=[dict(runId=r['id'],reason=r.get('guard','active' if r['id'] in active else 'latest')) for r in items if r['id'] in keep],
                  errors=errors,executed=execute,removed=[],images=[])
        if execute:
            succeeded=[]
            for r in doomed:
                try:
                    remove_resources(system,r,snap)
                    # Path is a direct, non-symlink child validated in records().
                    if r['path'].parent.resolve()!=root:raise ValueError('Result path escaped the configured root')
                    succeeded.append(r)
                except Exception as error:plan['errors'].append(r['id']+': '+str(error))
            if not errors and (succeeded or items):
                try:plan['images']=clean_images(system,succeeded,[r for r in items if r not in succeeded],snap)
                except Exception as error:plan['errors'].append('Image cleanup: '+str(error))
            for r in succeeded:shutil.rmtree(r['path']);plan['removed'].append(r['id'])
            remaining_groups={r['group'] for r in items if r not in succeeded and r['group']}
            scenes=[(p,read(p/'scenario.json')) for p in root.glob('scene-*') if p.is_dir() and not p.is_symlink()]
            newest_scene={}
            for p,scene in sorted(scenes,key=lambda row:row[0].stat().st_mtime,reverse=True):
                if scene.get('demoManaged'):newest_scene.setdefault(scene.get('backend'),p)
            for folder,scene in scenes:
                if folder.is_symlink() or not scene.get('demoManaged') or folder.name in remaining_groups:continue
                if not scene.get('members') and newest_scene.get(scene.get('backend'))==folder:
                    newer=any(r['complete'] and r['at']>folder.stat().st_mtime and scene.get('backend') in {'both',r['backend']} for r in items)
                    if not newer:continue
                if (folder/'completed.json').is_file() and not (folder/'archive.json').exists():
                    shutil.rmtree(folder);plan['removed'].append(folder.name)
            # Legacy console folders are launch logs, not separate job history.
            for folder in root.glob('console-*'):
                if not folder.is_dir() or folder.is_symlink():continue
                req=read(folder/'request.json');log=folder/'launcher.log'
                if process_alive(req.get('process')) or not log.is_file():continue
                text=log.read_text(errors='replace')
                ids=set(re.findall(r'(?:Run ID|Final Result): ((?:demo|source)-[\w-]+)',text))
                if ids and not (ids&active) and all(any(r['id']==i and r['complete'] for r in items) or not (root/i).exists() for i in ids):
                    shutil.rmtree(folder);plan['removed'].append(folder.name)
            index=dict(updatedAt=dt.datetime.now(dt.timezone.utc).isoformat(),active=sorted(active),latest=latest,
                       scenarios=sorted({r['group'] for r in items if r['id'] in keep and r['group']}))
            write(root/'latest-index.json',index)
            write(root/'.last-clean.json',plan)
            if plan['removed'] or plan['images'] or plan['errors']:
                print('[RETENTION] '+json.dumps(dict(active=len(active),latest=latest,removed=len(plan['removed']),
                      images=len(plan['images']),errors=plan['errors']),ensure_ascii=False),flush=True)
        return plan


def complete_run(system,folder,error=None):
    """Called only after export/verification (or a captured failure) finishes."""
    folder=Path(folder);summary=read(folder/'summary.json');request=read(folder/'request.json')
    if not summary and error:
        summary=dict(runId=folder.name,result='FAIL',error=str(error),backend=request.get('backend'),mode=request.get('mode'),verification='Not performed',finishedAt=time.time())
        write(folder/'summary.json',summary)
    if not summary:return
    submitted=(folder/'platform/submitted.json').is_file()
    ready=not submitted or (folder/'artifacts/local-inspection.json').is_file() or read(folder/'execution/export.json').get('completed') is True
    write(folder/'completed.json',dict(readyForCleanup=ready,at=dt.datetime.now(dt.timezone.utc).isoformat()))
    # A running scene pins all members until the group itself has completed.
    clean(system,execute=True)


def archive(system,run_ids,destination=None):
    root=Path(system.config['results']).resolve()
    target=Path(destination or system.config.get('archiveRoot',system.workspace.parent/'archives')).resolve()
    target.mkdir(parents=True,exist_ok=True)
    index=read(target/'archive-index.json');index.setdefault('runs',{})
    for metadata in target.glob('*/archive.json'):
        entry=read(metadata)
        if entry.get('runId'):index['runs'][entry['runId']]=entry
    expanded=[]
    for run_id in run_ids:
        group=read(root/run_id/'scenario.json')
        if group.get('demoManaged'):expanded.extend(group.get('members',{}).values())
        expanded.append(run_id)
    run_ids=list(dict.fromkeys(expanded));moved=[]
    owned={r['id']:r for r in records(root)}
    snap=snapshot(system) if any(owned.get(i,{}).get('request',{}).get('mode')=='managed' for i in run_ids) else None
    for run_id in run_ids:
        folder=(root/run_id).resolve()
        if folder.parent!=root or not folder.is_dir() or (root/run_id).is_symlink():raise ValueError('Invalid archive run ID')
        req=read(folder/'request.json')
        if process_alive(req.get('process')) and not (folder/'completed.json').exists():raise ValueError('Run is active; finish before archiving')
        dest=target/run_id
        if dest.exists():raise ValueError('Archive already exists: '+str(dest))
        if run_id in owned:
            r=owned[run_id]
            if not r['complete']:raise ValueError('Run has not completed export/verification: '+run_id)
            guard=resource_guard(r,snap) if snap else None
            if guard:raise ValueError('Cannot archive '+run_id+': '+guard)
            remove_resources(system,r,snap or {'workloads':[],'objects':[],'claims':[]})
        record=dict(runId=run_id,originalPath=str(folder),path=str(dest),archivedAt=dt.datetime.now(dt.timezone.utc).isoformat(),imageRefs=list(image_refs(req)))
        write(folder/'archive.json',record)
        shutil.move(str(folder),str(dest));index['runs'][run_id]=record;moved.append(record)
        write(target/'archive-index.json',index)
    write(target/'archive-index.json',index)
    return moved
