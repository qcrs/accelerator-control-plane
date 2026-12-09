"""One responsive terminal for Client jobs and read-only Observer roles."""
import copy
import datetime as dt
import json
import os
from pathlib import Path
import queue
import re
import select
import shutil
import shlex
import socket
import subprocess
import sys
import termios
import threading
import time
import tty

from rich import box
from rich.console import Console, Group
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .event_log import EventLog
from .system import ROOT
from .ui import resource_totals, snapshot
from .verification import load, write

BG, SURFACE = '#0d1424', '#142037'
CYAN, WHITE, DIM = '#6ce5dc', '#e3eaf5', '#91a2bd'
GREEN, AMBER, RED = '#7cdbab', '#f2c878', '#f38f95'
TASKS = [('kmeans', '聚类分析', 'K-Means'), ('transformer', 'Transformer', 'Transformer'),
         ('image', '图像检测', 'Image inspection'), ('api', 'API 校验', 'API validation'),
         ('platform', '真实计算调度', 'Scheduling'), ('custom', '自定义任务', 'Custom Job')]
PROFILES = {'api':'smoke', 'transformer':'demo', 'image':'demo', 'kmeans':'demo'}

PHASES = {'Pending': ('等待', 'Waiting'), 'Reserving': ('预留', 'Reserving'),
          'Starting': ('启动', 'Starting'), 'Running': ('运行', 'Running'),
          'Succeeded': ('完成', 'Done'), 'Failed': ('失败', 'Failed')}
STEPS = [('occupied', 'A 占用', 'A occupied'), ('waiting', 'B 等待', 'B waiting'),
         ('released', 'A 释放', 'A released'), ('completed', 'B 完成', 'B completed')]


def tail(path, lines=100):
    path = Path(path)
    if not path.is_file():return []
    with path.open('rb') as source:
        source.seek(max(0, path.stat().st_size-65536))
        return source.read().decode('utf-8', errors='replace').splitlines()[-lines:]


def events(lines, prefix='DEMO_EVENT '):
    result = []
    for line in lines:
        if prefix in line:
            try:result.append(json.loads(line.split(prefix, 1)[1]))
            except json.JSONDecodeError:continue
    return result


def stage_event(lines):
    result = events(lines)
    return result[-1] if result else None


class Keyboard:
    def __enter__(self):
        self.fd = sys.stdin.fileno();self.original = termios.tcgetattr(self.fd);self.pending = ''
        tty.setcbreak(self.fd);return self

    def read(self, timeout=.05):
        if not self.pending and select.select([self.fd], [], [], timeout)[0]:
            self.pending = os.read(self.fd, 128).decode('utf-8', errors='replace')
        if not self.pending:return None
        for sequence, key in [('\x1b[A','up'), ('\x1b[B','down'), ('\x1b[C','right'), ('\x1b[D','left')]:
            if self.pending.startswith(sequence):self.pending=self.pending[len(sequence):];return key
        key,self.pending=self.pending[0],self.pending[1:]
        return {'\r':'enter','\n':'enter','\x1b':'escape'}.get(key,key)

    def __exit__(self,*exc):termios.tcsetattr(self.fd,termios.TCSADRAIN,self.original)


class Reader:
    """One in-process read worker; network calls never block keyboard handling."""
    def __init__(self,collect):
        self.collect=collect;self.requests=queue.Queue();self.results=queue.Queue();self.busy=False;self.stop=object()
        self.thread=threading.Thread(target=self.run,daemon=True);self.thread.start()

    def request(self,context):
        if not self.busy:self.busy=True;self.requests.put(context)

    def run(self):
        while True:
            context=self.requests.get()
            if context is self.stop:return
            try:self.results.put((self.collect(context),None))
            except Exception as error:self.results.put((None,str(error)))

    def close(self):self.requests.put(self.stop)


class TerminalApp:
    def __init__(self,system,args,role='client',console=None):
        self.system,self.args,self.role=system,copy.copy(args),role
        self.console=console or Console(no_color=getattr(args,'no_color',False),style=WHITE+' on '+BG)
        self.args.source=getattr(args,'source','direct' if getattr(args,'mode','managed')=='standalone' else 'platform')
        self.args.target=getattr(args,'target','all');self.args.observer_url=getattr(args,'observer_url',None)
        self.args.event_log=EventLog();self.args.lightweight=True
        self.backends=list(system.config['backends']) if self.args.target=='all' else [self.args.target]
        self.mode=getattr(args,'mode','managed');self.profile='demo'
        self.page,self.device,self.task,self.log_scroll='home',0,0,0
        self.resources,self.workloads,self.children=[],[],[]
        self.error,self.notice,self.log_error=None,'','';self.updated=None;self.failures=0
        self.selected_id=None;self.log_source='application';self.log_text='';self.log_title='';self.log_key=None
        self.log_filter='';self.log_tail=500;self.follow=True;self.prompt=None;self.prompt_text=''
        self.paused_logs=None
        self.next_refresh=0;self.next_local=0;self.render_count=0;self.reader=None
        self.summaries={};self.last_application={};self.archive=None;self.controller='Unknown'
        self.cancel_request=None
        self.custom_request=None
        if getattr(args,'out',None):
            path=Path(args.out);path.mkdir(parents=True,exist_ok=True)
            self.archive=(path/('terminal-v3-'+str(time.time_ns())+'.jsonl')).open('w')

    def tr(self,zh,en):
        if zh==en:return zh
        return zh if self.args.lang=='zh' else en if self.args.lang=='en' else zh+' / '+en

    def panel(self,content,title='',selected=False):
        return Panel(content,title=Text(title,style='bold '+(CYAN if selected else DIM)),title_align='left',
                     border_style=CYAN if selected else '#2c405d',style=WHITE+' on '+SURFACE,padding=(0,1),box=box.ROUNDED)

    def selected_resource(self):
        backend=self.backends[self.device%len(self.backends)]
        return next((r for r in self.resources if r.get('backend')==backend),{})

    def selected_workload(self):
        return next((w for w in self.workloads if w['metadata']['name']==self.selected_id),{})

    def selected_child(self):
        if not self.selected_id:return None
        return next((c for c in self.children if self.selected_id in [c.get('id'),*c.get('runIds',[])]),None)

    def root(self):return Path(self.system.config['results']).resolve()

    def folder(self):
        if not self.selected_id:return None
        direct=self.root()/self.selected_id
        if direct.exists():return direct
        uid=self.selected_workload().get('metadata',{}).get('uid')
        custom=self.root()/(self.selected_id+'-'+uid[:8]) if uid else None
        return custom if custom and custom.exists() else direct

    def context(self):
        w=self.selected_workload()
        return dict(name=self.selected_id,uid=w.get('metadata',{}).get('uid'),page=self.page,
                    source=self.log_source,tail=self.log_tail,device=self.backends[self.device],
                    cancel=self.cancel_request,custom=self.custom_request)

    def collect(self,context=None):
        from .jobs import read_logs,cancel,submit
        resources,workloads=snapshot(self.system,self.args);logs=None;log_error='';action=None
        if context and context.get('cancel'):
            req=context['cancel']
            try:action=cancel(self.system,req['name'],req['uid'])
            except Exception as error:action={'error':str(error)}
        if context and context.get('custom'):
            try:action=submit(self.system,Path(context['custom']).expanduser())
            except Exception as error:action={'error':str(error)}
        if context and context.get('name') and self.args.source=='platform':
            w=next((w for w in workloads if w['metadata']['name']==context['name']),None)
            if not w and context.get('uid'):
                try:
                    w=self.system.get('acceleratorworkload',context['name'],self.system.namespace)
                    if w['metadata']['uid']==context['uid']:workloads.append(w)
                except Exception as error:log_error=str(error)
            if w:
                try:
                    source=context['source'] if context['page']=='logs' else 'application'
                    title,raw=read_logs(self.system,w['metadata']['name'],w['metadata']['uid'],source,context['tail'])
                    logs=dict(key=(w['metadata']['name'],source),title=title,text=raw)
                except Exception as error:log_error=str(error)
        elif self.role!='client' and context and context.get('page')=='logs':
            cfg=self.system.config['backends'][context['device']]
            try:
                if self.args.source=='platform':raw=self.system.logs(context['device'],tail=context['tail'])
                elif cfg.get('serverLogFile'):raw='\n'.join(tail(cfg['serverLogFile'],context['tail']))
                else:raise ValueError('Direct Runtime log source not configured; set serverLogFile')
                logs=dict(key=(context['device'],'runtime'),title='Runtime · aggregate source window',text=raw)
            except Exception as error:log_error=str(error)
        cached=getattr(self.args,'topology_cache',None)
        controller='N/A' if self.args.source=='direct' else 'Unknown'
        if cached:
            managers=[p for p in cached[1]['pods'] if p['metadata']['name'].startswith('accelerator-manager-')]
            if managers:controller='Ready' if any(any(c.get('ready') for c in p.get('status',{}).get('containerStatuses',[])) for p in managers) else 'Not ready'
        return resources,workloads,log_error,logs,controller,action

    def apply(self,data,error=None):
        if error:self.error=error;self.failures+=1
        else:
            self.resources,self.workloads,self.log_error=data[:3]
            if len(data)>3:
                logs,self.controller,action=data[3:]
                if logs:
                    self.log_key,self.log_title,self.log_text=tuple(logs['key']),logs['title'],logs['text']
                    if self.log_key[1]=='application':self.last_application[self.log_key[0]]=events(self.log_text.splitlines())
                if action:
                    self.notice=action.get('error') or self.tr('已请求取消，控制面正在回收','Cancellation requested; controller cleanup pending')
                    self.cancel_request=None
                    self.custom_request=None
                    if action.get('name'):self.selected_id=action['name']
            self.error=None;self.failures=0;self.updated=time.time()
            if not self.selected_id:
                active=[w for w in self.workloads if w.get('status',{}).get('phase') not in {'Succeeded','Failed'}]
                if active:self.selected_id=active[0]['metadata']['name']
        if self.archive:
            self.archive.write(json.dumps({'at':time.time(),'role':self.role,'selected':self.selected_id,'resources':self.resources,'workloads':self.workloads,'error':self.error},ensure_ascii=False)+'\n');self.archive.flush()
        return True

    def refresh(self):
        try:self.apply(self.collect(self.context()))
        except Exception as error:self.apply(None,str(error))
        self.poll_local()

    def poll_local(self):
        changed=False
        for child in self.children:
            lines=tail(child['log'],150);raw='\n'.join(lines)
            ids=list(dict.fromkeys(child.get('runIds',[])+re.findall(r'(?:Run ID|Final Result): (demo-[\w-]+)',raw)))
            if self.selected_id==child.get('id') and ids:self.selected_id=ids[0]
            code=child['process'].poll() if child.get('process') else child.get('exitCode')
            if ids!=child.get('runIds') or code!=child.get('exitCode') or lines!=child.get('lines'):changed=True
            child.update(runIds=ids,exitCode=code,lines=lines)
            for name in ids:
                path=self.root()/name/'summary.json'
                if path.is_file():self.summaries[name]=load(path)
        # Recover persisted outputs independently of which terminal submitted them.
        if self.root().is_dir():
            for path in self.root().glob('*/summary.json'):
                try:
                    value=load(path)
                    # Older matrix/operator directories store a list of runs,
                    # rather than this console's per-job summary object.
                    if not isinstance(value,dict):continue
                    if self.summaries.get(path.parent.name)!=value:changed=True;self.summaries[path.parent.name]=value
                except (OSError,ValueError):continue
        return changed

    def local_logs(self):
        if not self.follow and self.paused_logs is not None:return self.paused_logs
        return self._local_logs()

    def _local_logs(self):
        child=self.selected_child();folder=self.folder()
        if self.role!='client':
            cfg=self.system.config['backends'][self.backends[self.device]];path=cfg.get('serverLogFile')
            if path:return path,tail(path,self.log_tail)
        if self.log_key==(self.selected_id,self.log_source):return self.log_title,self.log_text.splitlines()
        if folder:
            path=folder/'stdout.log'
            if self.log_source=='application' and path.is_file():return str(path),tail(path,self.log_tail)
        if child and self.log_source in {'application','launcher'}:return str(child['log']),tail(child['log'],self.log_tail)
        if self.role!='client' and self.log_text:return self.log_title,self.log_text.splitlines()
        return self.tr('等待所选任务的日志','Waiting for selected task logs'),[]

    def start_process(self,argv,label,backend):
        folder=self.root()/('console-'+str(time.time_ns()));folder.mkdir(parents=True)
        write(folder/'request.json',{'argv':argv,'createdAt':time.time()})
        with (folder/'launcher.log').open('w') as log:
            process=subprocess.Popen(argv,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        self.children.append(dict(id=folder.name,process=process,log=folder/'launcher.log',app=label,backend=backend,runIds=[],exitCode=None,lines=[]))
        self.selected_id=folder.name;self.next_refresh=0
        self.notice=self.tr('已提交；按 2 查看所有任务','Submitted; press 2 for all jobs')

    def prefix(self):
        argv=[sys.executable,'-m','demo.cli','--config',str(Path(self.args.config).resolve()),'--namespace',self.system.namespace]
        if self.system.context:argv+=['--context',self.system.context]
        return argv

    def submit(self):
        if self.role!='client':return
        task=TASKS[self.task][0];backend=self.backends[self.device]
        if task=='custom':self.prompt='custom';self.prompt_text='';return
        if task=='platform':
            if self.mode!='managed':self.notice=self.tr('调度演示需要 Managed','Scheduling requires Managed');return
            self.start_process(self.prefix()+['test','scheduling-demo','--backend',backend],'platform',backend);return
        if self.mode=='standalone' and not shutil.which('docker'):
            self.notice=self.tr('Standalone 请在宿主机使用同一入口，CLI 容器无 Docker Socket','Run Standalone from the host launcher; CLI container has no Docker socket');return
        self.start_process(self.prefix()+['run',task,'--backend',backend,'--mode',self.mode,'--size','smoke' if task=='api' else self.profile,
                           '--verification','job','--timeout',str(self.args.timeout)],task,backend)

    def job_ids(self):
        names=[w['metadata']['name'] for w in self.workloads]
        for child in self.children:names.extend(child.get('runIds') or [child['id']])
        names.extend(reversed(list(self.summaries)))
        return list(dict.fromkeys(names))

    def choose_job(self,direction):
        names=self.job_ids()
        if names:
            current=names.index(self.selected_id) if self.selected_id in names else 0
            self.selected_id=names[(current+direction)%len(names)];self.log_scroll=0;self.next_refresh=0;self.paused_logs=None

    def summary(self):
        if self.selected_id in self.summaries:return self.summaries[self.selected_id]
        folder=self.folder()
        if folder and (folder/'summary.json').is_file():return load(folder/'summary.json')
        if folder and (folder/'execution/state.json').is_file():return load(folder/'execution/state.json')
        return {}

    def activity(self):
        if self.role!='client':
            row=self.selected_resource();ev=row.get('nativeEvents',{});physical=row.get('physicalDevice',{})
            text=Text('Sessions '+str(row.get('sessions','Unknown'))+' · CleanupErrors '+str(row.get('cleanupErrors','Unknown'))+'\n',style=CYAN)
            text.append('Window launch '+str(ev.get('windowLaunchAccepted','Unknown'))+' · sync '+str(ev.get('windowSyncCompleted','Unknown'))+'\n')
            text.append(physical.get('summary') or physical.get('reason') or physical.get('state','Unknown'),style=DIM)
            last=ev.get('lastEvent') or {};text.append('\nLatest: '+json.dumps(last,ensure_ascii=False),style=DIM)
            text.append('\n'+ev.get('scope','Aggregate log window; session identity Unknown'),style=DIM)
            return self.panel(text,self.tr('真实设备与执行','DEVICE / EXECUTION'))
        summary=self.summary();w=self.selected_workload();status=w.get('status',{})
        folder=self.folder();metrics={}
        if folder and (folder/'artifacts/metrics.json').is_file():metrics=load(folder/'artifacts/metrics.json')
        child=self.selected_child();phase=status.get('phase') or summary.get('phase') or ('Running launcher' if child and child.get('exitCode') is None else summary.get('execution','Unknown'))
        if summary.get('result')=='FAIL':phase='Failed'
        request=load(folder/'request.json') if folder and (folder/'request.json').is_file() else {}
        identity=' '.join(str(request[k]) for k in ('backend','experiment','mode','profile') if request.get(k))
        text=Text((self.selected_id or self.tr('尚未提交任务','No submitted task'))+' · '+phase+'\n',style='bold '+CYAN)
        if identity:text.append(identity+'\n',style=DIM)
        scale=request.get('computation',{})
        if scale and not metrics and summary.get('result') not in {'PASS','FAIL','Cancelled'}:
            fields=[k+'='+str(scale[k]) for k in ('samples','dimensions','clusters','sequence','hidden','layers','decode','size','batches') if k in scale]
            if fields:text.append('Requested: '+' '.join(fields)+'\n',style=DIM)
        progress=self.last_application.get(self.selected_id,[])
        if not progress:
            _,lines=self.local_logs();progress=events(lines)
        if progress:
            batch=next((e for e in reversed(progress) if e.get('stage') in {'batch_started','batch_completed'}),{})
            last=progress[-1]
            text.append('Batch '+str(batch.get('batch',batch.get('completed','?')))+'/'+str(batch.get('total','?'))+' · '+str(last.get('stage')))
            if 'completed' in last:text.append(' '+str(last['completed'])+'/'+str(last.get('total','?')))
            text.append('\n')
        verification=summary.get('verification') or (summary.get('numerical',{}).get('result') if isinstance(summary.get('numerical'),dict) else summary.get('numerical')) or ('N/A (not configured)' if w.get('metadata',{}).get('labels',{}).get('accelerator.qcrs.io/console')=='custom' else 'Pending')
        release=str(summary.get('release',w.get('_leasePhase','Unknown')))
        if self.console.size.width<100:
            if release.startswith('Inspect '):release='Unknown (see evidence)'
            verify_short='N/A' if str(verification).startswith('N/A') or verification=='Not performed' else str(verification)
            text.append('Exit '+str(summary.get('exitCode','Unknown'))+' · Verify '+verify_short+' · Release '+release+'\n',style=GREEN if summary.get('result')=='PASS' else AMBER)
        else:text.append('Exit '+str(summary.get('exitCode','Unknown'))+' · Verification '+str(verification)+' · Release '+release+'\n',style=GREEN if summary.get('result')=='PASS' else AMBER)
        keys=('batches','samples','iterations','inertia','processed','regions','layers','cacheLength','executedCases','uniqueAPIs','maxAbsError') if self.console.size.width>=100 else ('batches','samples','processed','regions','maxAbsError')
        stats=' · '.join(str(k)+'='+str(metrics[k]) for k in keys if k in metrics)
        if stats:text.append(stats+'\n',style=DIM)
        custom=w.get('metadata',{}).get('labels',{}).get('accelerator.qcrs.io/console')=='custom'
        output=summary.get('output') or (w.get('metadata',{}).get('annotations',{}).get('accelerator.qcrs.io/output','Not configured') if custom else 'Pending export' if w and not metrics else self.system.result_location(folder) if folder and folder.exists() else 'Not configured')
        if summary.get('export')=='Pending export':output='Pending export · '+str(output)
        text.append('Output: '+str(output),style=WHITE)
        return self.panel(text,self.tr('进度与结果','PROGRESS / RESULT'))

    def resource_lines(self):
        lines=[]
        for row in self.resources:
            unknown=bool(self.error)
            fields=[row.get('backend','?').upper(),row.get('model','Unknown'), 'Unknown / STALE' if unknown else row.get('health','Unknown')]
            fields += [label+'='+str('N/A' if row.get('source')=='direct' and k in {'reserved','available'} else 'Unknown' if unknown else row.get(k,'Unknown')) for label,k in (('S','sessions'),('R','reserved'),('A','available'))]
            try:age=str(round(time.time()-dt.datetime.fromisoformat(row['observedAt'].replace('Z','+00:00')).timestamp(),1))+'s'
            except (KeyError,ValueError):age='Unknown'
            fields+=['age='+age]
            lines.append(Text(' · '.join(fields),style=AMBER if unknown else WHITE))
        return lines or [Text(self.tr('资源未知，等待真实观测','Resources Unknown; waiting for observation'),style=AMBER)]

    def platform_panel(self):return self.panel(Group(*self.resource_lines()),self.tr('资源摘要','RESOURCES'))

    def task_panel(self):
        text=Text()
        for i,(_,zh,en) in enumerate(TASKS):text.append(('› ' if i==self.task else '  ')+(en if self.args.lang=='en' else zh)+'\n',style='bold '+CYAN if i==self.task else WHITE)
        text.append(self.backends[self.device].upper()+' · '+self.profile+'\n'+self.mode,style=DIM)
        return self.panel(text,self.tr('任务','TASKS'),True)

    def pipeline_panel(self):
        from .jobs import pipeline
        labels={'Submitted':'接收任务','Inspection / decision':'检测与决策','Selected / waiting':'选择或等待','Reserved':'资源预留',
                'Runtime injected / Pod created':'注入与启动','Lease':'资源凭据','Device computation':'设备计算','Execution':'执行状态','Verification':'数值验证','Release':'资源回收',
                'Explicit target':'显式目标','Scheduler / Lease':'调度与凭据','Client':'客户端','TCP / computation':'连接与计算','Cleanup':'会话回收'}
        w=self.selected_workload();summary=self.summary();progress=self.last_application.get(self.selected_id,[])
        if self.mode=='standalone' and not w:
            child=self.selected_child();cfg=self.system.config['backends'][self.backends[self.device]]
            rows=[('Explicit target',cfg.get('computeEndpoint','Not configured'),'',''),('Scheduler / Lease','N/A','',''),
                  ('Client', 'Launched' if child else 'Not observed','',''),('TCP / computation','Sync observed' if any(e.get('stage')=='compute_sync_completed' for e in progress) else 'Not observed','',''),
                  ('Verification',str(summary.get('verification','Pending')),'',''),('Cleanup',str(summary.get('release','Pending')),'','')]
        else:rows=pipeline(w,w.get('_leasePhase','Unknown'),progress,summary)
        text=Text()
        limit=6 if self.console.size.height<30 else 10
        if self.console.size.height<30 and self.console.size.width<100:
            rows=[(r[0],r[1],'','') for i,r in enumerate(rows) if i in (2 if w.get('status',{}).get('phase')=='Pending' else 6,7)]
        elif limit<10:rows=[rows[i] for i in (0,1,3,4,6,8) if i<len(rows)]
        for title,state,at,detail in rows[:limit]:
            confirmed=state in {'Confirmed','Sync observed','Succeeded','Released','PASS','Bound'}
            color=GREEN if confirmed else RED if state=='Failed' else AMBER if state in {'Waiting','Pending','Unknown'} else DIM
            text.append(('✓ ' if confirmed else '● ' if state in {'Waiting','Running','Pending'} else '○ ')+self.tr(labels.get(title,title),title)+': '+state,style=color)
            if at:text.append(' '+at[11:19],style=DIM)
            if detail:text.append(' · '+detail,style=DIM)
            text.append('\n')
        return self.panel(text,self.tr('平台执行流程 · 仅真实证据','EXECUTION PIPELINE · observed evidence'))

    def jobs_panel(self,results=False):
        from .jobs import reason
        names=list(reversed(list(self.summaries))) if results else self.job_ids()
        if not names:return self.panel(Text(self.tr('暂无任务','No jobs'),style=DIM),self.tr('任务','JOBS'))
        selected=names.index(self.selected_id) if self.selected_id in names else 0
        capacity=max(2,self.console.size.height-13);start=max(0,selected-capacity//2)
        text=Text()
        for name in names[start:start+capacity]:
            w=next((w for w in self.workloads if w['metadata']['name']==name),{})
            summary=self.summaries.get(name,{})
            state=w.get('status',{}).get('phase',summary.get('result','Launching'))
            text.append(('› ' if name==self.selected_id else '  ')+name+'  '+state+'  Lease='+w.get('_leasePhase',summary.get('release','Unknown'))+'\n',style=CYAN if name==self.selected_id else WHITE)
        w=self.selected_workload()
        if w:text.append('\n'+reason(w),style=AMBER)
        text.append('\n↑↓ Select · Enter Home · C cancel selected UID · R resume/export',style=DIM)
        return self.panel(text,self.tr('结果历史' if results else '任务列表','RESULTS' if results else 'JOBS'))

    def remote(self):
        content=[*self.resource_lines()]
        for row in self.resources:
            b=row.get('backend');cfg=self.system.config['backends'].get(b,{})
            content.append(Text('\n'+str(b).upper()+' · node='+str(row.get('node','Unknown'))+' · source='+str(row.get('source','Unknown')),style=CYAN))
            for label,value in [('Service TCP',row.get('address','N/A')),('Client TCP',cfg.get('computeEndpoint','Not configured')),('Observation HTTP',cfg.get('observationURL','Not configured')),('Log source',cfg.get('serverLogFile','Not configured')),('Reason',row.get('reason','Unknown'))]:content.append(Text(label+': '+str(value),style=WHITE))
        content.append(Text('\n'+self.tr('拓扑','Topology')+': '+self.system.config.get('topology','Unknown')+'\n'+self.observer_command(),style=DIM))
        cached=getattr(self.args,'topology_cache',None)
        if cached:
            alloc={n['metadata']['name']:{k:v for k,v in n['status'].get('allocatable',{}).items() if any(t in k.lower() for t in ('gpu','mlu','npu'))} for n in cached[1]['nodes']}
            content.append(Text('K8s allocatable (separate from physical/visible devices): '+json.dumps(alloc),style=DIM))
        return self.panel(Group(*content),self.tr('地址、设备与来源','RESOURCES / ADDRESSES'))

    def observer_command(self):
        if self.system.config.get('observerCommand'):return self.system.config['observerCommand']
        path=Path(self.args.config).resolve()
        cfg=str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
        return 'Observer on accelerator host: ./demo.sh --config '+shlex.quote(cfg)+' observe all --source direct'

    def log_panel(self):
        path,lines=self.local_logs()
        if self.log_filter:lines=[line for line in lines if self.log_filter.casefold() in line.casefold()]
        count=max(3,self.console.size.height-10);end=max(0,len(lines)-self.log_scroll)
        visible=lines[max(0,end-count):end]
        return self.panel(Group(Text(path,style=CYAN),Text(self.log_error,style=AMBER),Text('\n'.join(visible) or self.tr('尚无日志','No logs yet'),style=WHITE,no_wrap=True,overflow='crop')),
                          self.tr('日志','LOGS')+' · S source · F follow/pause · ↑↓ scroll · / filter · E export · +/- tail')

    def render(self):
        layout=Layout();layout.split_column(Layout(name='header',size=3),Layout(name='body'),Layout(name='footer',size=2))
        role='CLIENT' if self.role=='client' else 'OBSERVER'
        head=Text(' ACCELERATOR CONTROL PLANE · '+self.tr('异构加速器管理平台','Accelerator platform'),style='bold '+CYAN)
        head.append('\n '+role+' · '+socket.gethostname()+' · '+(self.mode if self.role=='client' else self.args.source)+' · Controller '+('Unknown / STALE' if self.error else self.controller)+' · '+(time.strftime('%H:%M:%S',time.gmtime(self.updated)) if self.updated else 'Unknown'),style=DIM)
        if self.error:head.append(' · STALE',style=AMBER)
        totals=resource_totals(self.resources)
        pending=sum(w.get('status',{}).get('phase')=='Pending' for w in self.workloads)
        head.append('\n Free '+str('Unknown' if self.error else totals['available'])+' · Reserved '+str('Unknown' if self.error else totals['reserved'])+' · Pending '+str('N/A' if self.args.source=='direct' else 'Unknown' if self.error else pending)+' · '+self.tr('物理设备与 K8s 可调度数分开查看资源页','Physical / K8s allocatable: Resources'),style=DIM)
        layout['header'].update(head)
        if self.page=='home':
            body=layout['body'];height=self.console.size.height
            if self.role!='client':
                body.split_column(Layout(self.platform_panel(),size=min(7,max(4,len(self.resources)+3))),Layout(self.activity()))
            else:
                activity_size=10;resource_size=min(6,max(4,len(self.resources)+2))
                body.split_column(Layout(name='top'),Layout(self.platform_panel(),size=resource_size),Layout(self.activity(),size=activity_size))
                if self.console.size.width>=110 and height>=28:body['top'].split_row(Layout(self.task_panel(),size=30),Layout(self.pipeline_panel()))
                else:
                    task=TASKS[self.task]
                    selector=Text('◀ '+self.backends[self.device].upper()+' ▶ · '+self.tr(task[1],task[2])+' · '+self.profile+' · '+self.mode,style=CYAN)
                    body['top'].split_column(Layout(selector,size=1),Layout(self.pipeline_panel()))
        elif self.page=='jobs':layout['body'].update(self.jobs_panel())
        elif self.page=='results':layout['body'].split_column(Layout(self.jobs_panel(True)),Layout(self.activity(),size=10))
        elif self.page=='logs':layout['body'].update(self.log_panel())
        elif self.page=='help':
            layout['body'].update(self.panel(Text('1–5 pages · ↑↓ task/job · ←→ backend · Enter submit/open\nM Managed/Standalone · P Smoke/Medium/Large/Demo\nJobs: C cancel selected UID · R collect existing task artifacts\nLogs: S source · F follow/pause · / filter · E export · +/- tail\nCustom Job: select it, Enter, type YAML file path, Enter\nH help · Q quit (jobs continue)\n\n'+self.observer_command()+'\n\n'+self.tr('Direct 无 Kubernetes 依赖，账本 N/A；原生设备工具缺失时 Unknown。','Direct needs no Kubernetes; ledger N/A. Missing native tools = Unknown.'),style=WHITE),self.tr('帮助','HELP')))
        else:layout['body'].update(self.remote())
        nav=[('1','主页','Home','home'),('2','任务','Jobs','jobs'),('3','日志','Logs','logs'),('4','资源','Resources','resources'),('5','结果','Results','results')] if self.role=='client' else [('1','主页','Home','home'),('2','日志','Logs','logs'),('3','资源','Resources','resources')]
        navigation=Text()
        for key,zh,en,page in nav:
            label=(en if self.args.lang=='en' else zh) if self.console.size.width<110 else self.tr(zh,en)
            navigation.append(' '+key+' '+label+' ',style='bold black on '+CYAN if self.page==page else DIM)
        navigation.append(' H Help · Q Quit',style=DIM)
        status=(self.prompt+'> '+self.prompt_text) if self.prompt else 'STALE · '+self.error if self.error else self.notice or '↑↓ Task · ←→ Backend · M Mode · P Profile · Enter Submit'
        layout['footer'].update(Group(navigation,Text(status,style=AMBER if self.error else DIM,no_wrap=True,overflow='ellipsis')))
        return layout

    def key(self,key):
        if self.prompt:
            if key=='escape':self.prompt=None;return True
            if key in ('\x7f','\b'):self.prompt_text=self.prompt_text[:-1];return True
            if key=='enter':
                prompt,value=self.prompt,self.prompt_text;self.prompt=None
                if prompt=='filter':self.log_filter=value;self.log_scroll=0
                elif prompt=='custom':
                    self.custom_request=value;self.next_refresh=0;self.notice='Submitting YAML in background'
                return True
            if len(key)==1 and key.isprintable():self.prompt_text+=key
            return True
        if key in ('q','Q','\x03'):return False
        pages={'1':'home','2':'jobs','3':'logs','4':'resources','5':'results'} if self.role=='client' else {'1':'home','2':'logs','3':'resources'}
        if key in pages:self.page=pages[key];self.next_refresh=0
        elif key=='escape':self.page='home'
        elif key in ('h','H'):self.page='help'
        elif self.page=='home':
            if key in ('left','right'):self.device=(self.device+(-1 if key=='left' else 1))%len(self.backends);self.next_refresh=0
            elif key in ('up','down') and self.role=='client':self.task=(self.task+(-1 if key=='up' else 1))%len(TASKS)
            elif key in ('m','M') and self.role=='client':self.mode='standalone' if self.mode=='managed' else 'managed';self.args.source='direct' if self.mode=='standalone' else 'platform';self.next_refresh=0
            elif key in ('p','P') and self.role=='client':
                profiles=['smoke','medium','large','demo'];self.profile=profiles[(profiles.index(self.profile)+1)%4]
            elif key=='enter':self.submit()
        elif self.page in {'jobs','results'}:
            if key in ('up','down'):self.choose_job(-1 if key=='up' else 1)
            elif key=='enter':self.page='home'
            elif key in ('c','C'):
                w=self.selected_workload()
                if not w:
                    folder=self.folder();submitted=folder/'platform/submitted.json' if folder else None
                    if submitted and submitted.is_file():w=load(submitted)
                if w:self.cancel_request=dict(name=w['metadata']['name'],uid=w['metadata']['uid']);self.next_refresh=0;self.notice='Cancel selected UID requested'
                else:self.notice='Task UID not available yet; refreshing';self.next_refresh=0
            elif key in ('r','R') and self.selected_id:self.start_process(self.prefix()+['resume',self.selected_id],'resume',self.backends[self.device])
        elif self.page=='logs':
            _,lines=self.local_logs()
            if key=='up':
                if self.follow:self.paused_logs=self._local_logs()
                self.follow=False;self.log_scroll=min(max(0,len(lines)-1),self.log_scroll+1)
            elif key=='down':self.log_scroll=max(0,self.log_scroll-1)
            elif key in ('f','F'):
                self.paused_logs=self._local_logs() if self.follow else None
                self.follow=not self.follow;self.log_scroll=0
            elif key=='/':self.prompt='filter';self.prompt_text=self.log_filter
            elif key in ('s','S') and self.role=='client':
                sources=['application','runtime','controller','events','launcher'];self.log_source=sources[(sources.index(self.log_source)+1)%len(sources)];self.log_scroll=0;self.next_refresh=0;self.paused_logs=None
            elif key in ('+','-'):self.log_tail=max(50,min(5000,self.log_tail+(100 if key=='+' else -100)));self.next_refresh=0
            elif key in ('e','E'):
                folder=self.root()/('logs-'+str(time.time_ns()));folder.mkdir(parents=True)
                (folder/'raw.log').write_text('\n'.join(lines)+'\n');write(folder/'source.json',dict(title=self.local_logs()[0],selected=self.selected_id,source=self.log_source,collectedAt=time.time()))
                self.notice='Exported '+self.system.result_location(folder)
        return True

    def run(self):
        from rich.live import Live
        self.reader=Reader(self.collect);dirty=True;last_logs=None
        try:
            with Keyboard() as keyboard,Live(self.render(),console=self.console,screen=True,auto_refresh=False,transient=True) as live:
                while True:
                    now=time.monotonic()
                    if not self.reader.busy and now>=self.next_refresh:self.reader.request(self.context())
                    try:
                        data,error=self.reader.results.get_nowait();self.reader.busy=False
                        dirty=self.apply(data,error) or dirty;self.next_refresh=now+getattr(self.args,'interval',2)
                    except queue.Empty:pass
                    if now>=self.next_local:
                        dirty=self.poll_local() or dirty;self.next_local=now+.5
                        if self.page=='logs':
                            current=self.local_logs()
                            if current!=last_logs:
                                if not self.follow and last_logs:self.log_scroll+=max(0,len(current[1])-len(last_logs[1]))
                                dirty=True;last_logs=current
                    if dirty:live.update(self.render(),refresh=True);self.render_count+=1;dirty=False
                    key=keyboard.read()
                    if key:
                        if not self.key(key):break
                        dirty=True
        except KeyboardInterrupt:pass
        finally:
            self.reader.close()
            if self.archive:self.archive.close()
        print(self.tr('已退出界面；后台任务继续执行。','Console closed; submitted tasks continue.'))


def run_terminal(system,args,role='client'):TerminalApp(system,args,role).run()
