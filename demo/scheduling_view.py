"""Read one scene's real member state without creating a second job ledger."""
import json
from pathlib import Path

from .jobs import reason
from .verification import load


def read(path):
    try:
        value=load(path)
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):return {}


def journal(path):
    try:
        with Path(path).open('rb') as stream:
            stream.seek(max(0,Path(path).stat().st_size-65536))
            lines=stream.read().decode(errors='replace').splitlines()[-300:]
    except OSError:return []
    result=[]
    for line in lines:
        try:event=json.loads(line)
        except ValueError:continue
        if isinstance(event,dict) and event.get('stage'):result.append(event)
    return result


def snapshot(folder,workloads,launcher=None):
    folder=Path(folder);metadata=read(folder/'scenario.json')
    planned=metadata.get('planned',{})
    members=metadata.get('members',{})
    live={w['metadata']['name']:w for w in workloads}
    rows=[]
    for label in ('A','B','C'):
        plan=planned.get(label,{})
        name=members.get(label) or plan.get('runId')
        path=folder.parent/name if name else None
        request=read(path/'request.json') if path else {}
        saved=read(path/'platform/submitted.json') if path else {}
        w=live.get(name,{})
        mismatch=bool(w and saved.get('metadata',{}).get('uid') and w['metadata']['uid']!=saved['metadata']['uid'])
        if mismatch:w={}
        source='live' if w else 'saved'
        if not w and not mismatch and path:w=read(path/'platform/workload.json') or saved
        summary=read(path/'summary.json') if path else {}
        state=read(path/'execution/state.json') if path else {}
        if mismatch:summary={};state={}
        steps=journal(path/'execution/steps.jsonl') if path else []
        status=w.get('status',{});phase=status.get('phase') or state.get('phase')
        generation=w.get('metadata',{}).get('generation')
        evaluated=any(c.get('type')=='Selected' and c.get('status')=='False' and c.get('reason')=='Unschedulable' and
                      generation is not None and c.get('observedGeneration')==generation for c in status.get('conditions',[]))
        lease=None if mismatch else w.get('_leasePhase') or summary.get('release') or (read(path/'platform/lease.json').get('status',{}).get('phase') if path else None)
        if mismatch:phase='Unknown'
        elif not phase:
            phase='Failed' if summary.get('result')=='FAIL' else 'Cancelled' if summary.get('result')=='Cancelled' else 'Preparing' if name else 'Not planned'
        pod=read(path/'platform/pod.json') if path else {}
        worker=w.get('_workerState') or next((c.get('state',{}) for c in pod.get('status',{}).get('containerStatuses',[]) if c.get('name')=='worker'),{})
        rows.append(dict(label=label,runId=name,backend=request.get('backend') or plan.get('backend'),
                         app=request.get('experiment') or plan.get('app') or {'A':'kmeans','B':'transformer','C':'image'}[label],
                         phase=phase,source=source,lease=lease or 'Unknown',result=summary.get('result'),verification=summary.get('verification'),
                         preparation=steps[-1].get('stage') if steps else None,
                         reason='Workload UID changed' if mismatch else reason(w) if phase=='Pending' else summary.get('error'),
                         noPod=not status.get('podRef'),noAllocation=not status.get('allocationRef'),worker=worker))
        rows[-1]['evaluatedPending']=evaluated
    steps=journal(folder/'execution/steps.jsonl')
    evidence={event['stage']:event for event in steps}
    pending=read(folder/'B-pending.json');handoff=read(folder/'handoff.json')
    summary=read(folder/'summary.json')
    result=summary.get('result')
    if not result and launcher and launcher.get('exitCode') not in (None,0):result='FAIL'
    primary=metadata.get('primaryBackend') or next((r['backend'] for r in rows if r['label']=='A'),None)
    waiting=next(r for r in rows if r['label']=='B')
    return dict(id=folder.name,primary=primary,members=rows,result=result,complete=summary.get('complete',False),
                error=summary.get('error'),events=evidence,pending=pending,handoff=handoff,
                queued=waiting['phase']=='Pending' and waiting['source']=='live' and waiting['evaluatedPending'] and waiting['noPod'] and waiting['noAllocation'],
                signature=repr((folder.name,metadata,rows,steps,summary,launcher.get('exitCode') if launcher else None)))
