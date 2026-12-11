"""Shared bilingual terminal presentation; all state comes from system.py."""
import json
import select
import shutil
import sys
import time
from pathlib import Path

from .system import direct_row, endpoint_row, observe,physical_observation,server_inventory,observe_target
from .deployment import target_records
from .event_log import EventLog

WORDS = {
    "title": ("异构加速器管理平台", "Accelerator Control Plane"), "resources": ("资源监测", "Resource Observation"),
    "workloads": ("任务", "Workloads"), "updated": ("更新时间", "Updated"), "unknown": ("未知", "Unknown"),
    "health": ("健康", "Health"), "sessions": ("活动会话", "Sessions"), "reserved": ("已预留", "Reserved"),
    "available": ("可调度", "Available"), "observer": ("服务端观测终端", "Server Observer Terminal"),
    "backend": ("后端", "Backend"), "model": ("型号（注册）", "Model (declared)"), "deviceIDs": ("设备 ID", "Device IDs"),
    "capacity": ("容量", "Capacity"), "total": ("远端资源汇总", "Remote resource total"),
    'launchAccepted':('Kernel 已提交','Kernel Launch Accepted'),'syncCompleted':('同步完成事件','Synchronization Completed Events'),
    "stale": ("观测中断，保留最后有效状态", "Observation interrupted; last valid state retained"),
    "UntrackedSessions": ("发现未登记会话，暂停新分配", "Untracked runtime session; allocation blocked"),
    "RuntimeObserved": ("运行时已观测；尚不代表数值通过", "Runtime observed; numerical result is separate")}


def label(key, lang="both"):
    zh, en = WORDS.get(key, (key, key))
    return zh if lang == "zh" else en if lang == "en" else zh+" / "+en


def resource_totals(resources):
    """Aggregate endpoint rows for display, with no resource allocation logic."""
    source = resources[0].get('source','Unknown') if resources and all(r.get('source') == resources[0].get('source') for r in resources) else 'Unknown'
    totals = {'source': source}
    for key in ('capacity', 'available', 'reserved', 'sessions'):
        values = [r.get(key) for r in resources]
        totals[key] = sum(values) if values and all(type(v) is int for v in values) else 'Unknown'
        if source == 'direct' and key in {'available', 'reserved'}: totals[key] = 'N/A'
    return totals


def snapshot(system, args):
    if args.source == "direct":
        targets = target_records(system.config, None if args.target in {'all', 'both'} else args.target)
        resources = []
        for target in targets:
            backend = target['backend']
            if args.observer_url:target=dict(target,observationURL=args.observer_url)
            resources.append(observe_target(target, lambda url:observe(url,source='server-console')))
            cfg=system.config['backends'][backend]
            resources[-1].update(model=cfg.get('model','Unknown'),node=cfg.get('node','Unknown'))
            resources[-1]['physicalDevice']=physical_observation(backend)
            events=getattr(args,'event_log',EventLog()).read(system.config['backends'][backend].get('serverLogFile'))
            resources[-1]['nativeEvents']=events
            states=getattr(system,'native_log_states',{})
            if isinstance(states,dict) and backend in states:
                resources[-1]['nativeLogChannel']=states[backend]
                if states[backend].get('state')=='Unknown':events=dict(events,state='Unknown',reason=states[backend].get('reason',''))
            resources[-1]['nativeEvents']=events
            for field in ('launchAccepted','syncCompleted'):
                resources[-1][field]=events.get('window'+field[0].upper()+field[1:],'Unknown') if events.get('state')=='Observed' else 'Unknown'
        return resources, []
    endpoints = system.get("acceleratorendpoints")["items"]
    if getattr(args,'endpoint_name',None):
        endpoints=[e for e in endpoints if e['metadata']['name']==args.endpoint_name]
        if not endpoints:raise ValueError('Endpoint not found: '+args.endpoint_name)
    elif args.target not in {"all", "both"}:
        cfg=system.config['backends'][args.target]
        endpoints = [e for e in endpoints if e['metadata']['name'] in cfg.get('endpointNames',[cfg['endpointName']])]
    topology=None
    if getattr(args,'lightweight',False):
        items=json.loads(system.kube('get','acceleratorworkloads,acceleratorleases,pods','-n',system.namespace,'-o','json'))['items']
        workloads=[v for v in items if v['kind']=='AcceleratorWorkload']
        pods={v['metadata']['uid']:v for v in items if v['kind']=='Pod'}
        leases={v['metadata']['name']:v for v in items if v['kind']=='AcceleratorLease'}
        cached=getattr(args,'topology_cache',None)
        if cached is None or time.monotonic()-cached[0]>=30:
            infra=json.loads(system.kube('get','pods,services','-n',system.config['systemNamespace'],'-o','json'))['items']
            topology={'pods':[v for v in infra if v['kind']=='Pod'],'services':[v for v in infra if v['kind']=='Service'],'nodes':system.get('nodes')['items']}
            args.topology_cache=(time.monotonic(),topology)
        topology=args.topology_cache[1]
    else:
        workloads = system.get("acceleratorworkloads", namespace=system.namespace)["items"]
        pods={p['metadata']['uid']:p for p in system.get('pods',namespace=system.namespace)['items']}
        leases={l['metadata']['name']:l for l in system.get('acceleratorleases',namespace=system.namespace)['items']}
    for w in workloads:
        status=w.get('status',{});ref=status.get('podRef',{});pod=pods.get(ref.get('uid'),{})
        w['_podPhase']=pod.get('status',{}).get('phase','Unknown' if ref else 'Pod not created')
        w['_podUID']=pod.get('metadata',{}).get('uid')
        w['_leasePhase']=leases.get(status.get('allocationRef'),{}).get('status',{}).get('phase','Unknown')
        w['_lease']=leases.get(status.get('allocationRef'),{})
        worker=next((c for c in pod.get('status',{}).get('containerStatuses',[]) if c['name']==w.get('spec',{}).get('accelerator',{}).get('containerName','worker')), {})
        w['_workerState']=worker.get('state',{})
    workloads=sorted(workloads,key=lambda w:w['metadata']['creationTimestamp'],reverse=True)
    workloads=[w for w in workloads if w.get('status',{}).get('phase') not in {'Succeeded','Failed'}]+[w for w in workloads if w.get('status',{}).get('phase') in {'Succeeded','Failed'}][:8]
    return server_inventory(system,endpoints,topology), workloads


def draw(resources, workloads, args, error=None):
    if error:
        resources=[dict(row,health='Unknown / STALE',sessions='Unknown / last='+str(row.get('sessions','Unknown')),reserved='Unknown / last='+str(row.get('reserved','Unknown')),available='Unknown / last='+str(row.get('available','Unknown'))) for row in resources]
    totals = resource_totals(resources)
    summary = label('total', args.lang)+': '+ ' | '.join(f'{label(k,args.lang)}={totals[k]}' for k in ('capacity','available','reserved','sessions'))
    summary += ' | source='+totals['source']
    narrow = shutil.get_terminal_size((80,24)).columns < 100
    if args.plain or not sys.stdout.isatty():
        print(label("title", args.lang)+" "+time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),flush=True)
        if error:
            print("[WAIT] STALE "+label("stale",args.lang)+": "+error,flush=True)
        print(summary,flush=True)
        for row in resources:
            print(" | ".join(f"{label(k,args.lang)}={row.get(k,'Unknown')}" for k in ("name","backend","model","deviceIDs","health","sessions","reserved","available","launchAccepted","syncCompleted","observedAt","source")),flush=True)
            if row.get('physicalDevice'):print('物理设备活动 / Physical Device Activity: '+(row['physicalDevice'].get('summary') or row['physicalDevice'].get('reason') or row['physicalDevice'].get('state','Unknown')),flush=True)
            if row.get('nativeEvents',{}).get('state')=='Unknown':print('Runtime 日志 / Log source Unknown: '+row['nativeEvents'].get('reason','Not configured'),flush=True)
        for w in workloads:
            st = w.get("status", {})
            print(f"{w['metadata']['namespace']}/{w['metadata']['name']} Workload={st.get('phase','Unknown')} Pod={w.get('_podPhase','Unknown')} selectedMode={st.get('selectedMode','Unknown')} Lease={w.get('_leasePhase','Unknown')} allocationRef={st.get('allocationRef','Unknown')}",flush=True)
        return None
    from rich.console import Group
    from rich.panel import Panel
    from rich.table import Table
    table = Table(title=label("resources",args.lang))
    keys = ("backend","model","health","available") if narrow else ("name","backend","model","deviceIDs","health","sessions","reserved","available")
    for key in keys:table.add_column(label(key,args.lang))
    for row in resources:table.add_row(*(str(row.get(k,"Unknown")) for k in keys))
    tasks = Table(title=label("workloads",args.lang))
    for key in ("TASK","SELECTED","WORKLOAD","POD","LEASE"):tasks.add_column(key)
    for w in workloads:
        st=w.get("status",{});tasks.add_row(w["metadata"]["name"],st.get("selectedMode","Unknown"),st.get("phase","Unknown"),w.get('_podPhase','Unknown'),w.get('_leasePhase','Unknown'))
    items = [Panel(summary,title=label('title',args.lang)),table,tasks]
    for row in resources:
        if row.get('physicalDevice'):items.append(Panel(row['physicalDevice'].get('summary',row['physicalDevice'].get('state','Unknown')),title='物理设备活动 / Physical Device Activity — '+row['name']))
        if row.get('nativeEvents'):items.append(Panel(json.dumps(row['nativeEvents'],ensure_ascii=False),title='真实执行事件 / Native Execution Events — '+row['name']))
    if error:items.insert(0,Panel("STALE: "+label("stale",args.lang)+"\n"+error,style="yellow"))
    items.append(Panel("q: 退出 / Quit   l: 日志 / Logs   d: 详情 / Describe   e: 事件 / Events\nReserved/Available direct = N/A; launch accepted ≠ sync completed",title=label("title",args.lang)))
    return Group(*items)


def monitor(system,args,log_callback=None):
    last=([],[]);failures=0
    args.event_log=EventLog(window_only=isinstance(getattr(system,'native_log_states',None),dict))
    archive=None
    if getattr(args,'out',None):
        output=Path(args.out);output.mkdir(parents=True,exist_ok=True)
        archive=(output/(args.command+'-'+str(time.time_ns())+'.jsonl')).open('w')
    if not args.plain and sys.stdout.isatty():
        from rich.live import Live
        live=Live(auto_refresh=False);live.start()
    else:live=None
    try:
        while True:
            error=None
            try:last=snapshot(system,args);failures=0
            except Exception as exc:error=str(exc);failures+=1
            if archive:archive.write(json.dumps({'at':time.time(),'resources':last[0],'workloads':last[1],'error':error},ensure_ascii=False)+'\n');archive.flush()
            display=draw(*last,args,error)
            if live:live.update(display,refresh=True)
            if args.once:
                if error:raise RuntimeError(error)
                return
            # Finite reconnect: retain the last snapshot and terminate visibly.
            if failures>=5:raise RuntimeError("observation disconnected after five attempts: "+str(error))
            if sys.stdin.isatty() and select.select([sys.stdin],[],[],args.interval)[0]:
                key=sys.stdin.readline().strip()
                if key in {"q","quit"}:return
                if key in {"l","d","e"} and log_callback:
                    if live:live.stop()
                    try:log_callback(key)
                    finally:
                        if live:live.start()
            elif not sys.stdin.isatty():time.sleep(args.interval)
    finally:
        if live:live.stop()
        if archive:archive.close()
