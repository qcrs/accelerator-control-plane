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
import uuid
import glob

from rich import box
from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .event_log import EventLog, CLIENT_SOURCES, SERVER_SOURCES, key_lines, decode_event, server_category
from .system import ROOT, observe
from .ui import resource_totals, snapshot
from .verification import load, write

BG, SURFACE = 'default', 'default'
CYAN, WHITE, DIM = '#6ce5dc', '#e3eaf5', '#91a2bd'
GREEN, AMBER, RED = '#7cdbab', '#f2c878', '#f38f95'
TASKS = [('kmeans', '聚类分析', 'K-Means'), ('transformer', 'Transformer', 'Transformer'),
         ('image', '图像检测', 'Image inspection'), ('api', 'API 校验', 'API validation'),
         ('platform', '调度演示', 'Scheduling'), ('custom', '自定义', 'Custom Job')]
PROFILES = {'api':'smoke', 'transformer':'demo', 'image':'demo', 'kmeans':'demo'}

PHASES = {'Pending': ('等待', 'Waiting'), 'Reserving': ('预留', 'Reserving'),
          'Starting': ('启动', 'Starting'), 'Running': ('运行', 'Running'),
          'Succeeded': ('完成', 'Done'), 'Failed': ('失败', 'Failed')}
STEPS = [('occupied', 'A 占用', 'A occupied'), ('waiting', 'B 等待', 'B waiting'),
         ('released', 'A 释放', 'A released'), ('completed', 'B 完成', 'B completed')]
PIPELINE_LABELS={'Task preparation':'任务接收','Local resources':'本地资源检测','Target / SDK':'目标与编译环境',
                'Compilation':'真实源码编译','Image preparation':'镜像准备','Remote observation':'远端状态',
                'Submitted':'平台提交','Inspection / decision':'调度决策','Selected / waiting':'选择 / 等待',
                'Lease':'租约 / 目标','Runtime injected / Pod created':'注入与启动','Device computation':'远端计算',
                'Execution':'程序退出','Release':'资源回收','Result export':'结果导出','Verification':'独立数值校验'}
STATE_LABELS={'Confirmed':'已确认','Succeeded':'已完成','Failed':'失败','Running':'进行中','Pending':'等待',
              'Waiting':'等待','Not observed':'未观测','Unknown':'未知','Reused':'已复用','Built':'已构建',
              'Released':'已释放','Bound':'已绑定','Exported':'已导出','PASS':'通过','N/A':'不适用',
              'Sync observed':'同步已观测','Submitted':'已提交','Session cleanup observed':'会话已回收'}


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
            try:result.append(json.loads(line.split(prefix, 1)[1] if prefix else line))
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
        for sequence, key in [('\x1b[A','up'), ('\x1b[B','down'), ('\x1b[C','right'), ('\x1b[D','left'),
                              ('\x1bOA','up'), ('\x1bOB','down'), ('\x1bOC','right'), ('\x1bOD','left')]:
            if self.pending.startswith(sequence):self.pending=self.pending[len(sequence):];return key
        if self.pending.startswith('\r\n'):self.pending=self.pending[2:];return 'enter'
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
        self.selected_id=None;self.log_source='application' if role=='client' else 'observation';self.log_style='key';self.log_text='';self.log_title='';self.log_key=None
        self.log_filter='';self.log_tail=500;self.follow=True;self.prompt=None;self.prompt_text=''
        self.paused_logs=None
        self.next_refresh=0;self.next_local=0;self.render_count=0;self.reader=None
        self.summaries={};self.last_application={};self.archive=None;self.controller='Unknown'
        self.summary_versions={}
        self.cancel_request=None
        self.custom_request=None
        self.confirmation=None
        self.opened_at=time.time()
        self.flow_details=self.console.size.height>=34
        self.card_views={backend:{} for backend in self.backends}
        self.view_revision=0
        self.local_environment={};self.retention={};self.last_environment=0;self.environment_scroll=0
        self.scene_signature=None
        if getattr(args,'out',None):
            path=Path(args.out);path.mkdir(parents=True,exist_ok=True)
            self.archive=(path/('terminal-v4-'+str(time.time_ns())+'.jsonl')).open('w')

    def tr(self,zh,en):
        if zh==en:return zh
        return zh if self.args.lang=='zh' else en if self.args.lang=='en' else zh+' / '+en

    def panel(self,content,title='',selected=False):
        return Panel(content,title=Text(title,style='bold '+(CYAN if selected else DIM)),title_align='left',
                     border_style=CYAN if selected else '#2c405d',style=WHITE+' on '+SURFACE,padding=(0,1),box=box.ROUNDED)

    def selected_resource(self):
        backend=self.backends[self.device%len(self.backends)]
        return next((r for r in self.resources if r.get('backend')==backend),{})

    def run_backend(self,name):
        w=next((w for w in self.workloads if w['metadata']['name']==name),{})
        vendor=w.get('spec',{}).get('accelerator',{}).get('vendor')
        backend={'iluvatar':'corex','cambricon':'mlu'}.get(vendor)
        if backend:return backend
        child=next((c for c in self.children if c.get('id')==name or name in c.get('runIds',[])),{})
        if child.get('backend'):return child['backend']
        request=self.root()/str(name)/'request.json'
        if request.is_file():
            try:return load(request).get('backend')
            except (OSError,ValueError):pass
        match=re.search(r'(?:^|-)(corex|mlu)(?:-|$)',str(name))
        return match.group(1) if match else None

    def clear_log_view(self,preserve_scroll=False):
        self.log_text='';self.log_title='';self.log_key=None
        self.log_error=''
        if not preserve_scroll:self.paused_logs=None;self.log_scroll=0
        self.next_refresh=0
        self.view_revision+=1

    def select_run(self,name,backend=None):
        backend=backend or self.backends[self.device]
        self.card_views[backend]['selected_id']=name
        if backend==self.backends[self.device] and name!=self.selected_id:
            self.selected_id=name;self.clear_log_view()

    def active_selection(self,name):
        from .scheduling_view import read
        request=self.root()/name/'request.json'
        group=read(request).get('scenario')
        folder=(self.root()/group).resolve() if group else None
        return group if folder and folder.parent==self.root() and (folder/'scenario.json').is_file() else name

    def switch_device(self,direction):
        old=self.backends[self.device]
        fields=('selected_id','task','profile','mode','log_source','log_style','log_scroll','paused_logs','log_filter','log_tail','follow','flow_details')
        self.card_views[old].update({key:getattr(self,key) for key in fields})
        self.card_views[old]['language']=self.args.lang
        self.device=(self.device+direction)%len(self.backends)
        backend=self.backends[self.device];view=self.card_views[backend]
        self.args.lang=view.get('language',self.args.lang)
        defaults=dict(selected_id=None,task=0,profile='demo',mode=self.mode,
                      log_source='application' if self.role=='client' else 'observation',log_style='key',log_scroll=0,paused_logs=None,log_filter='',log_tail=500,follow=True,flow_details=self.flow_details)
        for key,value in defaults.items():setattr(self,key,view.get(key,value))
        if not self.selected_id:
            candidates=[w for w in self.workloads if self.run_backend(w['metadata']['name'])==backend and w.get('status',{}).get('phase') not in {'Succeeded','Failed'}]
            if candidates:self.selected_id=candidates[0]['metadata']['name']
        view['selected_id']=self.selected_id
        self.clear_log_view(preserve_scroll=True);self.notice=''

    def matches_log_context(self,request):
        request=request or {}
        current=self.context()
        for key in ('name','uid','device','page','source','viewRevision','modeSource'):
            if request.get(key)!=current.get(key):return False
        return True

    def selected_workload(self):
        current=next((w for w in self.workloads if w['metadata']['name']==self.selected_id),{})
        if current:return current
        if not self.selected_id:return {}
        folder=self.root()/self.selected_id
        for name in ('workload','submitted'):
            path=folder/'platform'/(name+'.json')
            if path.is_file():
                current=load(path)
                lease=folder/'platform/lease.json'
                if lease.is_file():current['_lease']=load(lease);current['_leasePhase']=current['_lease'].get('status',{}).get('phase','Unknown')
                pod=folder/'platform/pod.json'
                if pod.is_file():current['_podPhase']=load(pod).get('status',{}).get('phase','Unknown')
                current['_source']='saved run evidence'
                return current
        return {}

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
                    cancel=self.cancel_request,custom=self.custom_request,viewRevision=self.view_revision,modeSource=self.args.source)

    def collect(self,context=None):
        from .jobs import read_logs,cancel,submit
        resources,workloads=snapshot(self.system,self.args);logs=None;log_error='';action=None
        if self.role=='client' and self.args.source=='platform':
            # The same workbench shows the platform ledger and real server
            # execution on either host; raw logs remain on the Logs page.
            for row in resources:
                cfg=self.system.config['backends'].get(row.get('backend'),{})
                row['nativeEvents']=self.args.event_log.read(cfg.get('serverLogFile'))
                if cfg.get('observationURL'):
                    try:row['runtimeObservation']=observe(cfg['observationURL'])
                    except Exception as error:row['runtimeObservationError']=str(error)
        if context and context.get('cancel'):
            req=context['cancel']
            try:action=cancel(self.system,req['name'],req['uid'])
            except Exception as error:action={'error':str(error)}
        if context and context.get('custom'):
            try:action=submit(self.system,Path(context['custom']).expanduser())
            except Exception as error:action={'error':str(error)}
        if action is not None:
            action['_context']=context
            action['_kind']='submit' if context.get('custom') else 'cancel'
        if context and context.get('name') and self.args.source=='platform':
            w=next((w for w in workloads if w['metadata']['name']==context['name']),None)
            if not w and context.get('uid'):
                try:
                    w=self.system.get('acceleratorworkload',context['name'],self.system.namespace)
                    if w['metadata']['uid']==context['uid']:workloads.append(w)
                except Exception as error:log_error=str(error)
            if w:
                try:
                    if context.get('uid') and w['metadata']['uid']!=context['uid']:
                        raise ValueError('Workload replaced; UID mismatch')
                    source=context['source'] if context['page']=='logs' else 'application'
                    title,raw=read_logs(self.system,w['metadata']['name'],w['metadata']['uid'],source,context['tail'])
                    logs=dict(key=(w['metadata']['name'],source),title=title,text=raw,context=context)
                except Exception as error:log_error=str(error)
        elif self.role!='client' and context and context.get('page')=='logs':
            cfg=self.system.config['backends'][context['device']]
            try:
                if self.args.source=='platform':raw=self.system.logs(context['device'],tail=context['tail'])
                elif cfg.get('serverLogFile'):raw='\n'.join(tail(cfg['serverLogFile'],context['tail']))
                else:raise ValueError('Direct Runtime log source not configured; set serverLogFile')
                logs=dict(key=(context['device'],'runtime'),title='Runtime · aggregate source window',text=raw,context=context)
            except Exception as error:log_error=str(error)
        if time.monotonic()-self.last_environment>30:
            local=dict(host=socket.gethostname(),architecture=os.uname().machine,
                       deviceNodes=sorted({p for pattern in ('/dev/iluvatar*','/dev/cambricon*','/dev/cndrv*','/dev/nvidia*') for p in glob.glob(pattern)}),
                       sourceRoot=str(ROOT),pid=os.getpid(),entry=os.environ.get('ACCELERATOR_CLIENT_ENTRY','local'))
            self.local_environment=local;self.last_environment=time.monotonic()
        cached=getattr(self.args,'topology_cache',None)
        controller='N/A' if self.args.source=='direct' else 'Unknown'
        if cached:
            managers=[p for p in cached[1]['pods'] if p['metadata']['name'].startswith('accelerator-manager-')]
            if managers:controller='Ready' if any(any(c.get('ready') for c in p.get('status',{}).get('containerStatuses',[])) for p in managers) else 'Not ready'
        return resources,workloads,log_error,logs,controller,action,context

    def apply(self,data,error=None):
        if error:self.error=error;self.failures+=1
        else:
            origin=data[6] if len(data)>6 else None
            if origin and origin.get('modeSource')!=self.args.source:return False
            self.resources,self.workloads=data[:2]
            self.log_error=data[2] if len(data)<7 or self.matches_log_context(origin) else ''
            if len(data)>3:
                logs,self.controller,action=data[3:6]
                if logs and self.matches_log_context(logs.get('context',{})):
                    self.log_key,self.log_title,self.log_text=tuple(logs['key']),logs['title'],logs['text']
                    if self.log_key[1]=='application':self.last_application[self.log_key[0]]=events(self.log_text.splitlines())
                if action:
                    origin=action.get('_context',{})
                    backend=origin.get('device',self.backends[self.device])
                    if backend==self.backends[self.device]:
                        self.notice=action.get('error') or (self.tr('任务已提交，等待控制面处理','Task submitted; waiting for the controller') if action.get('_kind')=='submit' else self.tr('已请求取消，控制面正在回收','Cancellation requested; controller cleanup pending'))
                    if self.cancel_request==origin.get('cancel'):self.cancel_request=None
                    if self.custom_request==origin.get('custom'):self.custom_request=None
                    if action.get('name') and action.get('_kind')=='submit':self.select_run(action['name'],backend)
            self.error=None;self.failures=0;self.updated=time.time()
            if not self.selected_id:
                own=[w for w in self.workloads if self.run_backend(w['metadata']['name']) in {None,self.backends[self.device]}]
                active=[w for w in own if w.get('status',{}).get('phase') not in {'Succeeded','Failed'}]
                if active:self.select_run(self.active_selection(active[0]['metadata']['name']))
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
            ids=list(dict.fromkeys(child.get('runIds',[])+re.findall(r'(?:Run ID|Final Result): ((?:demo|source)-[\w-]+)',raw)))
            backend=child.get('backend',self.backends[self.device])
            # A scene keeps its own identity. Following only A hides B's handoff
            # and makes a completed member look like a frozen second run.
            if ids and child.get('app')!='platform':
                if self.card_views[backend].get('selected_id')==child.get('id'):
                    self.card_views[backend]['selected_id']=ids[0]
                if backend==self.backends[self.device] and self.selected_id==child.get('id'):
                    self.select_run(ids[0],backend)
            code=child['process'].poll() if child.get('process') else child.get('exitCode')
            if ids!=child.get('runIds') or code!=child.get('exitCode') or lines!=child.get('lines'):changed=True
            child.update(runIds=ids,exitCode=code,lines=lines)
            for name in ids:
                path=self.root()/name/'summary.json'
                if path.is_file():self.summaries[name]=load(path)
        # Recover persisted outputs independently of which terminal submitted them.
        if self.root().is_dir():
            self.retention=load(self.root()/'latest-index.json') if (self.root()/'latest-index.json').is_file() else {}
            visible=set(self.retention.get('active',[]))|set(self.retention.get('latest',{}).values())|set(self.retention.get('scenarios',[]))
            visible|={c['id'] for c in self.children if c.get('exitCode') is None}
            for path in self.root().glob('*/summary.json'):
                try:
                    if self.retention and path.parent.name not in visible:
                        req=load(path.parent/'request.json') if (path.parent/'request.json').is_file() else {}
                        if req.get('scenario') not in self.retention.get('scenarios',[]):continue
                    stat=path.stat();version=(stat.st_mtime_ns,stat.st_size)
                    if self.summary_versions.get(path)==version:continue
                    value=load(path)
                    self.summary_versions[path]=version
                    # Older matrix/operator directories store a list of runs,
                    # rather than this console's per-job summary object.
                    if not isinstance(value,dict):continue
                    if 'rows' in value and 'runId' not in value and not (path.parent/'scenario.json').is_file():continue
                    if self.summaries.get(path.parent.name)!=value:changed=True;self.summaries[path.parent.name]=value
                except (OSError,ValueError):continue
            for name in list(self.summaries):
                if not (self.root()/name/'summary.json').is_file():self.summaries.pop(name,None);changed=True
            self.children=[c for c in self.children if c.get('exitCode') is None or (self.root()/c['id']).exists()]
            if self.selected_id and self.selected_id.startswith(('demo-','source-','scene-')) and not (self.root()/self.selected_id).exists() and not any(w['metadata']['name']==self.selected_id for w in self.workloads):
                self.select_run(None);changed=True
            if not self.selected_id:
                active=[i for i in self.retention.get('active',[]) if self.run_backend(i)==self.backends[self.device]]
                if active:self.select_run(self.active_selection(active[0]));changed=True
        scene=self.scene()
        signature=scene['signature'] if scene else None
        if signature!=self.scene_signature:self.scene_signature=signature;changed=True
        return changed

    def local_logs(self):
        if not self.follow and self.paused_logs is not None:return self.paused_logs
        return self._local_logs()

    def _local_logs(self):
        child=self.selected_child();folder=self.folder()
        if self.role!='client':
            cfg=self.system.config['backends'][self.backends[self.device]];path=cfg.get('serverLogFile')
            if path:return path,tail(path,self.log_tail)
        if folder and self.log_source=='build':
            files=[folder/'execution/steps.jsonl',*sorted((folder/'build').glob('*/compile.log')),*sorted((folder/'build').glob('*/image-build.log')),*sorted((folder/'build').glob('*/import.log'))]
            lines=[]
            for path in files:
                if path.is_file():
                    raw=tail(path,self.log_tail)
                    if path.name=='steps.jsonl':raw=[l for l in raw if (decode_event(l) or {}).get('source')=='build']
                    if self.log_style=='key' and path.name!='steps.jsonl' and lines:continue
                    lines.extend(raw)
            return str(folder/'build'),lines
        if folder and self.log_source in {'platform','controller','events'}:
            lines=[]
            for path in [folder/'execution/steps.jsonl',folder/'platform/workload.json',folder/'platform/lease.json',folder/'platform/events.json',folder/'platform/controller.log']:
                if path.is_file():
                    raw=tail(path,self.log_tail)
                    if path.name=='steps.jsonl':raw=[l for l in raw if (decode_event(l) or {}).get('source')=='platform']
                    lines.extend(raw)
            if lines and self.log_key!=(self.selected_id,self.log_source):return str(folder/'platform'),lines
        if self.log_key==(self.selected_id,self.log_source):return self.log_title,self.log_text.splitlines()
        if folder:
            path=folder/'stdout.log'
            if self.log_source=='application' and path.is_file():return str(path),tail(path,self.log_tail)
        if child and self.log_source in {'build','application','launcher'}:return str(child['log']),tail(child['log'],self.log_tail)
        if self.role!='client' and self.log_text:return self.log_title,self.log_text.splitlines()
        return self.tr('等待所选任务的日志','Waiting for selected task logs'),[]

    def start_process(self,argv,label,backend):
        from .retention import process_identity
        run_id=self.selected_id if label=='resume' else ('scene-' if label=='platform' else 'demo-')+backend+'-'+uuid.uuid4().hex[:12]
        folder=self.root()/run_id;folder.mkdir(parents=True,exist_ok=label=='resume')
        if label!='resume':argv=[*argv,'--run-id',run_id]
        if label!='resume':
            write(folder/'request.json',{'runId':run_id,'argv':argv,'createdAt':time.time(),'backend':backend,'producer':'console','demoManaged':label!='platform',
                                         'experiment':label,'profile':self.profile,'mode':self.mode})
        with (folder/'launcher.log').open('a' if label=='resume' else 'w') as log:
            process=subprocess.Popen(argv,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        if label!='resume':write(folder/'launcher.json',dict(process=process_identity(process.pid),argv=argv))
        self.children.append(dict(id=folder.name,process=process,log=folder/'launcher.log',app=label,backend=backend,runIds=[],exitCode=None,lines=[]))
        self.select_run(folder.name,backend);self.next_refresh=0
        self.scene_signature=None
        self.notice=self.tr('正在预检和编译；2 查看日志','Preparing a fresh source run; 2 opens Logs')

    def prefix(self):
        argv=[sys.executable,'-m','demo.cli','--config',str(Path(self.args.config).resolve()),'--namespace',self.system.namespace]
        if self.system.context:argv+=['--context',self.system.context]
        return argv

    def prepare_submission(self):
        if self.role!='client':return
        task=TASKS[self.task][0]
        if task=='custom':self.submit();return
        row=self.selected_resource()
        busy=(isinstance(row.get('sessions'),int) and row['sessions']>0) or (isinstance(row.get('reserved'),int) and row['reserved']>0)
        blocked=busy and (self.mode=='standalone' or task=='platform')
        self.confirmation=dict(task=task,backend=self.backends[self.device],profile='smoke' if task=='api' else self.profile,
                               mode=self.mode,busy=busy,blocked=blocked)
        self.notice=self.tr('请检查运行说明；按 Y 确认，Esc 返回。回车不会重复提交。','Review the run; Y confirms, Esc returns. Enter never repeats submission.')

    def confirmation_panel(self):
        from .profiles import PROFILES,plan
        cfg=self.confirmation
        if cfg.get('kind')=='cancel':
            text=Text(self.tr('取消所选运行：','Cancel selected run: ')+cfg['name']+'\nUID: '+cfg['uid']+'\n\n',style=AMBER)
            text.append(self.tr('将由控制面停止此任务并回收其资源，已有文件保留。','The controller stops this run and releases its resources; existing files remain.')+'\n\n')
            text.append(self.tr('Y 确认取消    Esc 返回','Y confirm cancellation    Esc return'),style='bold '+CYAN)
            return Align.center(self.panel(text,self.tr('确认取消','CONFIRM CANCELLATION'),True),vertical='middle')
        if cfg.get('kind')=='custom':
            text=Text(self.tr('提交自定义任务文件：','Submit custom workload file: ')+cfg['path']+'\n\n')
            text.append(self.tr('平台使用文件中声明的镜像、命令和设备请求。','The platform uses the image, command and device request declared in this file.')+'\n\n')
            text.append(self.tr('Y 确认提交一次    Esc 返回','Y submit once    Esc return'),style='bold '+CYAN)
            return Align.center(self.panel(text,self.tr('确认运行','CONFIRM RUN'),True),vertical='middle')
        task=next(t for t in TASKS if t[0]==cfg['task'])
        text=Text(self.tr('应用：','Application: ')+self.tr(task[1],task[2])+'\n',style='bold '+CYAN)
        text.append(self.tr('设备：','Device: ')+cfg['backend'].upper()+' · '+self.selected_resource().get('model','Unknown')+'\n')
        text.append(self.tr('执行：','Execution: ')+cfg['mode']+' · '+cfg['profile']+'\n')
        if cfg['task'] in {'transformer','kmeans','image'}:
            p=plan(cfg['task'],cfg['profile'],cfg['backend']);scale=dict(PROFILES[cfg['task']][p['profile']],**p)
            if cfg['task']=='kmeans':detail=self.tr(f"{scale['samples']:,} 样本 × {scale['dimensions']} 维 · {scale['clusters']} 个聚类 · 最多 {scale['iterations']} 次迭代",f"{scale['samples']:,} samples × {scale['dimensions']} dimensions · K={scale['clusters']} · max iterations={scale['iterations']}")
            elif cfg['task']=='image':detail=f"{scale['size']} × {scale['size']} · "+self.tr('不同合成缺陷图','distinct synthetic defect inputs')
            else:detail=f"S={scale['sequence']} H={scale['hidden']} · {scale['layers']} layers · {scale['decode']} decode steps"
            text.append(detail+'\n'+self.tr('真实批次：','Real batches: ')+str(scale['batches'])+'\n')
            if cfg['profile']=='demo':text.append(self.tr('这是 Demo 大任务；可 Esc 返回，用 P 切换 Smoke 小任务试运行。','This is the large Demo plan; Esc then P selects a small Smoke trial.')+'\n',style=DIM)
        elif cfg['task']=='platform':text.append(self.tr('先运行 A，再提交 B，验证排队与自动接续；要求设备空闲。','Run A then B and verify actual waiting/handoff; requires an idle device.')+'\n')
        else:text.append(self.tr('执行已支持的代表性 API 行为用例。','Run the supported representative API cases.')+'\n')
        text.append('\n')
        if cfg['blocked']:text.append(self.tr('暂不能启动：设备仍被占用。Esc 返回后可选择另一设备或普通 Managed 任务。','Cannot start yet: device occupied. Esc returns; choose another device or a regular Managed job.'),style=AMBER)
        else:
            text.append(self.tr('设备忙：本次提交后会排队，前序任务释放后由控制面启动。','Device busy: this submission will wait for the preceding job to release it.') if cfg['busy'] else self.tr('提交后由现有平台选择并启动；结果保存在独立运行目录。','The existing platform selects and starts the run; results use a separate directory.'),style=AMBER if cfg['busy'] else WHITE)
            text.append('\n\n'+self.tr('Y 确认提交一次    Esc 取消    Enter 仅查看，不提交','Y submit once    Esc cancel    Enter only reviews'),style='bold '+CYAN)
        return Align.center(self.panel(text,self.tr('确认运行','CONFIRM RUN'),True),vertical='middle')

    def submit(self):
        if self.role!='client':return
        task=TASKS[self.task][0];backend=self.backends[self.device]
        if task=='custom':self.prompt='custom';self.prompt_text='';return
        if task=='platform':
            if self.mode!='managed':self.notice=self.tr('调度演示需要 Managed','Scheduling requires Managed');return
            self.start_process(self.prefix()+['test','scheduling-demo','--backend','both' if len(self.backends)>1 else backend,
                               '--primary-backend',backend,'--timeout',str(self.args.timeout)],'platform',backend);return
        if self.mode=='standalone' and not shutil.which('docker'):
            self.notice=self.tr('Standalone 请在宿主机使用同一入口，CLI 容器无 Docker Socket','Run Standalone from the host launcher; CLI container has no Docker socket');return
        self.start_process(self.prefix()+['run-source',task,'--backend',backend,'--mode',self.mode,'--size','smoke' if task=='api' else self.profile,
                           '--verification','job','--timeout',str(self.args.timeout)],task,backend)

    def job_ids(self):
        names=[w['metadata']['name'] for w in self.workloads]
        for child in self.children:
            if child.get('app')=='platform':names.append(child['id'])
            names.extend(child.get('runIds') or [child['id']])
        names.extend(reversed(list(self.summaries)))
        names.extend(self.retention.get('active',[]));names.extend(self.retention.get('latest',{}).values())
        allowed=set(self.retention.get('active',[]))|set(self.retention.get('latest',{}).values())|set(self.retention.get('scenarios',[]))
        allowed|={c['id'] for c in self.children if c.get('exitCode') is None}
        groups=set(self.retention.get('scenarios',[]))|{c['id'] for c in self.children if c.get('app')=='platform'}
        for name in names:
            req=self.root()/name/'request.json'
            if req.is_file() and load(req).get('scenario') in groups:allowed.add(name)
        return [name for name in dict.fromkeys(names) if self.run_backend(name) in {None,self.backends[self.device]} and
                (not self.retention or name in allowed or any(w['metadata']['name']==name and (w.get('status',{}).get('phase') not in {'Succeeded','Failed'} or w['metadata'].get('labels',{}).get('accelerator.qcrs.io/console')=='custom') for w in self.workloads))]

    def choose_job(self,direction):
        names=self.job_ids()
        if names:
            current=names.index(self.selected_id) if self.selected_id in names else 0
            self.select_run(names[(current+direction)%len(names)]);self.log_scroll=0;self.next_refresh=0;self.paused_logs=None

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
            for key,title in [('lastRequest',self.tr('HTTP 请求','HTTP request')),('lastResponse',self.tr('HTTP 响应','HTTP response')),('lastExecution',self.tr('原生执行','Native execution')),('lastCleanup',self.tr('资源回收','Cleanup'))]:
                event=ev.get(key)
                if event:
                    stamp=event.get('timestamp');at=time.strftime('%H:%M:%S',time.gmtime(stamp)) if isinstance(stamp,(int,float)) else 'Unknown'
                    text.append(title+' '+at+' · '+event.get('event','Unknown')+' · '+('source='+event.get('source','Unknown') if key=='lastRequest' else 'HTTP '+str(event.get('httpStatus')) if key=='lastResponse' else 'accepted='+str(event.get('accepted','Unknown')))+'\n')
                else:text.append(title+': '+self.tr('本窗口尚未观测','Not observed in this window')+'\n',style=DIM)
            text.append(physical.get('summary') or physical.get('reason') or physical.get('state','Unknown'),style=DIM)
            channel=row.get('nativeLogChannel',{})
            text.append('\n'+self.tr('原生日志通道：','Native log channel: ')+str(channel.get('state',ev.get('state','Unknown'))),style=DIM)
            text.append('\n'+ev.get('scope','Aggregate log window; session identity Unknown'),style=DIM)
            return self.panel(text,self.tr('真实设备与执行','DEVICE / EXECUTION'))
        if not self.selected_id:
            text=Text(self.tr('尚未提交任务。','No run submitted.')+'\n',style='bold '+CYAN)
            text.append(self.tr('上方选择应用和设备 → Enter 查看说明 → Y 确认运行。','Choose an application/device above → Enter reviews → Y submits.')+'\n')
            text.append(self.tr('客户端在当前系统编译和调度；持卡端 Observer 单独观察 Runtime。','This client compiles and submits here; the accelerator-host Observer reads its Runtime.'),style=DIM)
            return self.panel(text,self.tr('当前运行','CURRENT RUN'))
        summary=self.summary();w=self.selected_workload();status=w.get('status',{})
        folder=self.folder();metrics={}
        if folder and (folder/'artifacts/metrics.json').is_file():metrics=load(folder/'artifacts/metrics.json')
        child=self.selected_child();phase=status.get('phase') or summary.get('phase') or ('Running launcher' if child and child.get('exitCode') is None else summary.get('execution','Unknown'))
        if child and child.get('exitCode') not in (None,0) and not summary:phase='Failed'
        if summary.get('result')=='FAIL':phase='Failed'
        request=load(folder/'request.json') if folder and (folder/'request.json').is_file() else {}
        identity=' '.join(str(request[k]) for k in ('backend','experiment','mode','profile') if request.get(k))
        title_phase=self.tr(*PHASES[phase]) if phase in PHASES else self.tr('正在提交','Submitting') if phase=='Running launcher' else phase
        if phase=='Succeeded' and summary.get('result') not in {'PASS','FAIL'}:title_phase=self.tr('执行已结束，结果尚在收集或校验','Execution finished; results still collecting or verifying')
        text=Text(self.selected_id+' · '+title_phase+'\n',style='bold '+(RED if phase=='Failed' else GREEN if summary.get('result')=='PASS' else AMBER if phase=='Pending' else CYAN))
        if identity:text.append(identity+'\n',style=DIM)
        if phase=='Pending':
            backend=request.get('backend') or {'iluvatar':'corex','cambricon':'mlu'}.get(w.get('spec',{}).get('accelerator',{}).get('vendor'))
            row=next((r for r in self.resources if r.get('backend')==backend),{})
            reserved=row.get('reserved',0)
            waiting=self.tr('正在排队：设备已被占用，释放后自动开始。','Queued: device occupied; starts automatically after release.') if isinstance(reserved,int) and reserved>0 else self.tr('正在等待控制面分配设备；按 2 查看原因。','Waiting for device allocation; press 2 for the reason.')
            text.append(waiting+'\n',style=AMBER)
        if phase=='Failed' and child:
            _,raw=self.local_logs();errors=[line for line in raw if '[FAIL]' in line or 'Error:' in line]
            if errors:text.append(errors[-1][:240]+'\n',style=RED)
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
            stage=str(last.get('stage'))
            stages={'batch_started':('批次已开始','Batch started'),'batch_completed':('批次已完成','Batch completed'),
                    'compute_started':('计算已开始','Computation started'),'compute_sync_completed':('本批计算同步完成','Batch synchronized'),
                    'iteration':('迭代完成，可正常提前收敛','Iteration completed; early convergence allowed'),
                    'step_sync_completed':('Decode 步已同步','Decode step synchronized'),
                    'prefill_layer_submitted':('Prefill 层已提交','Prefill layer submitted'),'decode_layer_submitted':('Decode 层已提交','Decode layer submitted'),
                    'run_end':('计算程序结束','Application finished')}
            text.append(self.tr('批次 ','Batch ')+str(batch.get('batch',batch.get('completed','?')))+'/'+str(batch.get('total','?'))+' · '+(self.tr(*stages[stage]) if stage in stages else stage))
            if 'completed' in last:text.append(' '+str(last['completed'])+'/'+str(last.get('total','?')))
            text.append('\n')
        verification=summary.get('verification') or (summary.get('numerical',{}).get('result') if isinstance(summary.get('numerical'),dict) else summary.get('numerical')) or ('N/A (not configured)' if w.get('metadata',{}).get('labels',{}).get('accelerator.qcrs.io/console')=='custom' else 'Pending')
        release=str(summary.get('release',w.get('_leasePhase','Unknown')))
        running=phase in {'Pending','Reserving','Starting','Running','Running launcher'} and summary.get('result') not in {'PASS','FAIL','Cancelled'}
        if running:
            text.append(self.tr('数值校验：计算完成后进行','Numerical verification follows computation')+'\n',style=DIM)
        elif self.console.size.width<100:
            if release.startswith('Inspect '):release='Unknown (see evidence)'
            verify_short='N/A' if str(verification).startswith('N/A') or verification=='Not performed' else str(verification)
            text.append(self.tr('退出码 ','Exit ')+str(summary.get('exitCode','Unknown'))+' · '+self.tr('校验 ','Verify ')+verify_short+' · '+self.tr('资源 ','Release ')+release+'\n',style=GREEN if summary.get('result')=='PASS' else AMBER)
        else:text.append(self.tr('退出码 ','Exit ')+str(summary.get('exitCode','Unknown'))+' · '+self.tr('数值校验 ','Verification ')+str(verification)+' · '+self.tr('资源 ','Release ')+release+'\n',style=GREEN if summary.get('result')=='PASS' else AMBER)
        keys=('batches','samples','iterations','inertia','processed','regions','layers','cacheLength','executedCases','uniqueAPIs','maxAbsError') if self.console.size.width>=100 else ('batches','samples','processed','regions','maxAbsError')
        labels={'batches':'批数','samples':'样本数','iterations':'迭代数','inertia':'聚类损失','processed':'图像数','regions':'缺陷区域','layers':'层数','cacheLength':'Cache 长度','executedCases':'执行用例','uniqueAPIs':'API 数','maxAbsError':'最大误差'}
        stats=' · '.join((k if self.args.lang=='en' else labels[k])+'='+str(metrics[k]) for k in keys if k in metrics)
        if stats:text.append(stats+'\n',style=DIM)
        custom=w.get('metadata',{}).get('labels',{}).get('accelerator.qcrs.io/console')=='custom'
        output=summary.get('output') or (w.get('metadata',{}).get('annotations',{}).get('accelerator.qcrs.io/output','Not configured') if custom else 'Pending export' if w and not metrics else self.system.result_location(folder) if folder and folder.exists() else 'Not configured')
        if output=='Pending export' and folder and folder.exists():output=self.tr('待导出至 ','Pending export to ')+self.system.result_location(folder)
        if summary.get('export')=='Pending export':output='Pending export · '+str(output)
        text.append(self.tr('输出：','Output: ')+str(output),style=WHITE)
        return self.panel(text,self.tr('当前运行 · 进度与结果','CURRENT RUN / RESULT'))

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

    def platform_panel(self):
        lines=self.resource_lines()
        if self.role=='client':
            lines=[]
            for row in self.resources:
                ev=row.get('nativeEvents',{});runtime=row.get('runtimeObservation',{}).get('data',{})
                values=[row.get('backend','?').upper(),row.get('model','Unknown'), 'Unknown / STALE' if self.error else row.get('health','Unknown'),
                        self.tr('可用','Free')+' '+str('Unknown' if self.error else row.get('available','Unknown')),
                        self.tr('会话','Sessions')+' '+str(runtime.get('activeSessions',row.get('sessions','Unknown')))]
                if self.console.size.width>=110:values.append(self.tr('本窗口同步事件','Window syncs')+' '+str(ev.get('windowSyncCompleted','Unknown') if ev.get('state')=='Observed' else 'Unknown'))
                lines.append(Text(' · '.join(values),style=WHITE,no_wrap=True,overflow='ellipsis'))
        return self.panel(Group(*(lines or self.resource_lines())),self.tr('注册资源与服务状态','REGISTERED RESOURCES'))

    def selector(self):
        text=Text(self.tr('下次运行 · 设备：','NEXT RUN · Device: ')+self.backends[self.device].upper()+' ◀▶ · '+self.mode+' · '+self.profile+'\n',style=CYAN)
        text.append(self.tr('选择应用：','Application: '))
        for i,(_,zh,en) in enumerate(TASKS):text.append(('[' if i==self.task else ' ')+(en if self.args.lang=='en' else zh)+('] ' if i==self.task else '  '),style='bold '+CYAN if i==self.task else DIM)
        compile_mode=self.tr('已有 API 探针','Prebuilt API probes') if TASKS[self.task][0]=='api' else self.tr('每次真实编译','Fresh compilation every run')
        text.append('\n'+compile_mode+' · '+self.tr('↑↓ 应用  ←→ 后端  P 规模  M 模式  Enter 确认','↑↓ app  ←→ backend  P scale  M mode  Enter review'),style=DIM)
        return text

    def scene(self):
        if self.role!='client' or not self.selected_id:return None
        folder=self.root()/self.selected_id
        child=next((c for c in self.children if c.get('id')==self.selected_id),None)
        if not (folder/'scenario.json').is_file() and not (child and child.get('app')=='platform'):return None
        from .scheduling_view import snapshot
        return snapshot(folder,self.workloads,child)

    def scene_panel(self,scene):
        compact=self.console.size.height<34
        text=Text(no_wrap=True,overflow='ellipsis')
        result=scene['result'] or self.tr('进行中','In progress')
        observed_at=time.strftime('%H:%M:%S',time.gmtime(self.updated)) if self.updated else 'Unknown'
        text.append(scene['id']+' · '+result+' · '+self.tr('观测 ','Observed ')+observed_at+'\n',style='bold '+(GREEN if result=='PASS' else RED if result=='FAIL' else CYAN))
        text.append(self.tr('A 占用 → B 排队 → A 释放 → B 自动接续；C 在另一后端并行。','A occupies → B queues → A releases → B starts; C runs on the other backend.')+'\n',style=DIM)
        labels={'Preparing':('准备/编译，尚未提交','Preparing/building; not submitted'),
                'Not planned':('等待目标预检','Awaiting target preflight'),'Cancelled':('未提交/已取消','Not submitted/cancelled'),
                'Pending':('排队 Pending','Queued Pending'),'Reserving':('预留','Reserving'),'Starting':('启动','Starting'),
                'Running':('运行 Running','Running'),'Succeeded':('计算结束，收集/校验中','Worker finished; collecting/verifying'),
                'Failed':('失败','Failed'),'Unknown':('未知','Unknown')}
        for member in scene['members']:
            label=member['label'];phase=member['phase']
            skip=label=='C' and not member['runId'] and bool(scene['primary'])
            state=self.tr('跳过：无另一健康后端','Skipped: no other healthy backend') if skip else self.tr(*labels.get(phase,(phase,phase)))
            if phase=='Pending' and not member['evaluatedPending']:state=self.tr('等待评估 Pending','Awaiting evaluation Pending')
            verified=member['result']=='PASS' and member['verification']=='PASS'
            if verified:state=self.tr('完成 · 数值 PASS','Done · numerical PASS')
            elif member['result']=='FAIL':state=self.tr('失败 FAIL','Failed FAIL')
            color=GREEN if verified else RED if phase=='Failed' or member['result']=='FAIL' else AMBER if phase=='Pending' else CYAN
            text.append(label+' · '+str(member['backend'] or '?').upper()+' '+member['app']+' · '+state+'\n',style=color)
            if phase=='Pending':
                proof=self.tr('无 Pod/Allocation','No Pod/Allocation') if member['noPod'] and member['noAllocation'] else self.tr('检查分配状态','Inspect allocation state')
                text.append('  '+proof+' · '+str(member['reason'] or self.tr('等待控制面评估','Awaiting controller evaluation'))+'\n',style=AMBER)
            else:
                detail=str(member['runId'] or '—')+' · Lease='+member['lease']
                if phase=='Preparing' and member['preparation']:
                    from .event_log import STAGES
                    stage=member['preparation'];detail=str(member['runId'])+' · '+self.tr(*STAGES.get(stage,(stage,stage)))
                if phase=='Unknown' and member['reason']:detail=str(member['reason'])
                text.append('  '+detail+'\n',style=DIM)
        if self.error:text.append(self.tr('STALE：以下为上次观测；当前排队状态未知。','STALE: last observed state; current queue unknown.')+'\n',style=AMBER)
        elif scene['queued']:
            a=scene['members'][0]
            owner=a['phase'] in {'Running','Starting','Reserving'} and a['lease'] not in {'Released','Failed','Expired','Unknown'}
            text.append(self.tr('B 正在等 A 释放独占资源，控制器会自动接续。','B is waiting for A to release the exclusive resource; the controller starts B automatically.') if owner else self.tr('B 仍在等待；上方显示当前控制器原因。','B is still waiting; the controller reason is shown above.'),style=AMBER)
            text.append('\n')
        handoff=scene['handoff'];observed=scene['events']
        stages=[('occupied','A 占用','A occupies'),('waiting','B 已排队','B queued'),('released','A 已释放','A released'),('handoff','B 已接续','B started'),('completed','校验完成','Verified')]
        text.append(' → '.join(('✓ ' if key in observed or (handoff and key in {'released','handoff'}) else '○ ')+self.tr(zh,en) for key,zh,en in stages)+'\n',style=CYAN)
        if handoff:
            text.append(self.tr('实际接续：A 结束 ','Actual handoff: A finished ')+str(handoff.get('ownerFinishedAt','?'))[11:19]+' → B '+str(handoff.get('waiterStartedAt','?'))[11:19]+'\n',style=GREEN)
        elif not compact and 'waiting' in observed:text.append(self.tr('已留存 B 的真实 Pending、唯一 Claim 与无冲突分配证据。','Real B Pending, unique Claim and no conflicting allocation were captured.')+'\n',style=DIM)
        if scene['error']:text.append(str(scene['error'])+'\n',style=RED)
        text.append(self.tr('每轮独立 Scene ID；3 Jobs 可选择成员查看各自日志。','Each run has its own Scene ID; 3 Jobs selects a member for its logs.'),style=DIM)
        return self.panel(text,self.tr('本轮调度 · 实时队列与接续','THIS SCENE · LIVE QUEUE / HANDOFF'))


    def pipeline_rows(self):
        from .jobs import pipeline
        folder=self.folder();request=load(folder/'request.json') if folder and (folder/'request.json').is_file() else {}
        steps=events(tail(folder/'execution/steps.jsonl',200),prefix='') if folder else []
        progress=self.last_application.get(self.selected_id,[])
        if not progress and folder:progress=events(tail(folder/'stdout.log',1000))
        w=self.selected_workload()
        return pipeline(w,w.get('_leasePhase',self.summary().get('release','Unknown')),progress,self.summary(),self.selected_resource(),steps,request)

    def pipeline_panel(self):
        rows=self.pipeline_rows()
        compact=self.console.size.height<36 or self.console.size.width<105 or not self.flow_details
        if compact:
            titles={'Task preparation','Target / SDK','Compilation','Image preparation','Submitted','Lease','Runtime injected / Pod created','Device computation','Release','Verification'}
            rows=[r for r in rows if r[0] in titles]
        text=Text(no_wrap=True,overflow='ellipsis')
        if self.selected_id:
            folder=self.folder();req=load(folder/'request.json') if folder and (folder/'request.json').is_file() else {}
            text.append(' · '.join(str(req[k]) for k in ('backend','experiment','mode','profile') if req.get(k))+'\n',style=CYAN)
        if not self.selected_id:text.append(self.tr('尚未提交任务 / 选择任务后一次确认即可开始','No run submitted; select an application and confirm once')+'\n',style=DIM)
        for title,state,at,detail in rows:
            done=state in {'Confirmed','Sync observed','Succeeded','Released','PASS','Bound','Exported','Built','Reused','Session cleanup observed'}
            color=GREEN if done else RED if state=='Failed' else AMBER if state in {'Waiting','Running','Pending'} else DIM
            text.append(('✓ ' if done else '▶ ' if state=='Running' else '○ ')+self.tr(PIPELINE_LABELS.get(title,title),title)+': '+self.tr(STATE_LABELS.get(state,state),state),style=color)
            if at and not compact:text.append(' '+str(at)[11:19],style=DIM)
            if detail and (title in {'Target / SDK','Image preparation','Lease'} or not compact):text.append(' · '+str(detail),style=DIM)
            text.append('\n')
        summary=self.summary()
        if summary.get('error'):text.append(self.tr('原因：','Reason: ')+str(summary['error'])+'\n',style=RED)
        if self.selected_id:
            outcome=summary.get('verification','Pending')
            text.append(self.tr('结果：','Result: ')+str(summary.get('result','Pending'))+' · Verify='+str(outcome)+'\n',style=GREEN if outcome=='PASS' else DIM)
            text.append(self.tr('产物：','Output: ')+str(summary.get('output','Pending export')),style=DIM)
        return self.panel(text,self.tr('平台流程','PLATFORM PIPELINE')+' · '+str(self.selected_id or self.backends[self.device].upper()))

    def result_panel(self):
        if self.selected_id:return self.activity()
        name=self.selected_id or self.retention.get('latest',{}).get(self.backends[self.device])
        folder=self.root()/name if name else None
        summary=self.summary() if self.selected_id else load(folder/'summary.json') if folder and (folder/'summary.json').is_file() else {}
        text=Text()
        if not name:text.append(self.tr('本后端暂无完成结果','No completed result for this backend'),style=DIM)
        else:
            text.append(str(name)+'\n',style=CYAN)
            text.append('Result '+str(summary.get('result','Pending'))+' · Verify '+str(summary.get('verification','Pending'))+'\n',style=GREEN if summary.get('verification')=='PASS' else AMBER)
            text.append(self.tr('资源：','Release: ')+str(summary.get('release','Not observed'))+'\n')
            numerical=summary.get('numerical',{})
            if isinstance(numerical,dict):
                for key in ('checkedElements','mismatch'):
                    if key in numerical:text.append(key+'='+str(numerical[key])+' ')
                text.append('\n')
            text.append(self.tr('结果路径：','Output: ')+str(summary.get('output','Pending export')),style=DIM)
        return self.panel(text,self.tr('当前结果' if self.selected_id else '最近一份结果','CURRENT RESULT' if self.selected_id else 'LATEST RESULT'))



    def environment_panel(self):
        local=self.local_environment or dict(host=socket.gethostname(),architecture=os.uname().machine,sourceRoot=str(ROOT),pid=os.getpid())
        compact=self.console.size.height<34
        text=Text(self.tr('当前实际执行环境','ACTUAL EXECUTION ENVIRONMENT')+'\n',style='bold '+CYAN,no_wrap=True,overflow='ellipsis')
        for label,key in [('Host','host'),('Architecture','architecture'),('PID','pid'),('Entry','entry'),('Source root','sourceRoot'),('Physical device nodes','deviceNodes')]:
            text.append(label+': '+str(local.get(key,'Unknown'))+'\n')
        if self.role=='client':
            text.append('\n'+self.tr('编译与控制面位于此客户端系统；SSH 仅负责显示终端。','Compilation and the control plane run on this client OS; SSH only carries terminal I/O.')+'\n',style=DIM)
            text.append('Docker: '+os.environ.get('DOCKER_HOST','local Docker CLI')+'\n')
            text.append('Kubernetes: '+str(self.controller)+' · namespace='+self.system.namespace+'\n')
            path=self.system.config.get('deploymentEvidence')
            value=load(path) if path and Path(path).is_file() else {}
            latest={s.get('name'):s for s in value.get('stages',[])}
            for stage in ([] if compact else sorted(latest.values(),key=lambda v:v.get('at',''),reverse=True)[:2]):
                text.append('\n'+str(stage.get('name'))+' · '+str(stage.get('status'))+' · '+str(stage.get('at',''))+'\n',style=GREEN if stage.get('status')=='Succeeded' else AMBER)
                text.append(str(stage.get('detail',''))+'\n',style=DIM)
            if not latest:text.append(self.tr('尚未采集构建证据；下次源码任务会记录实际 SDK、命令和镜像身份。','No build evidence collected yet; the next source run records its SDK, commands and image identity.')+'\n',style=DIM)
        for backend,cfg in self.system.config['backends'].items():
            text.append('\n'+backend.upper()+'\n',style=CYAN)
            for label,key in [('Compute TCP','computeEndpoint'),('Observation HTTP','observationURL'),('Native log','serverLogFile')]:text.append(label+': '+str(cfg.get(key,'Not configured'))+'\n')
            for target in cfg.get('targets',[])[1:]:text.append(str(target['id'])+' · TCP '+str(target['computeEndpoint'])+' · HTTP '+str(target['observationURL'])+'\n')
            if self.role=='client':text.append('Compatible pools: '+str(cfg.get('poolSelector','Not configured'))+'\n')
            else:
                row=next((r for r in self.resources if r.get('backend')==backend),{})
                physical=row.get('physicalDevice',{})
                text.append('Native driver probe: '+str(physical.get('exitCode',physical.get('state','Unknown')))+'\n')
                text.append(str(physical.get('summary') or physical.get('reason') or 'Unknown')+'\n',style=DIM)
        text.append('\n'+self.tr('Unknown 表示尚无充分证据；物理设备、Runtime 和平台资源分别报告。','Unknown means evidence is unavailable; physical devices, Runtime and platform capacity are separate.'),style=DIM)
        lines=text.split('\n');count=max(1,self.console.size.height-7)
        self.environment_scroll=min(self.environment_scroll,max(0,len(lines)-count))
        visible=Text('\n',no_wrap=True,overflow='ellipsis').join(lines[self.environment_scroll:self.environment_scroll+count])
        return self.panel(visible,self.tr('环境与地址','ENVIRONMENT / ADDRESSES')+' · ↑↓ scroll')


    def jobs_panel(self):
        from .jobs import reason
        names=self.job_ids()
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
        return self.panel(text,self.backends[self.device].upper()+' · '+self.tr('活动与最近任务','ACTIVE / LATEST JOBS'))



    def log_panel(self):
        path,raw=self.local_logs()
        source=self.log_source
        choices=CLIENT_SOURCES if self.role=='client' else SERVER_SOURCES
        tabs=Text(self.tr('来源 (S)：','Source (S): '))
        names={'build':('编译','Build'),'platform':('平台','Platform'),'application':('应用','Application'),'runtime':('运行时','Runtime'),
               'observation':('观察','Observation'),'session':('会话','Session'),'execution':('执行','Execution'),'cleanup':('回收','Cleanup')}
        for option in choices:
            title=self.tr(*names[option])
            tabs.append(('['+title+'] ' if source==option else title+'  '),style='bold '+CYAN if source==option else DIM)
        controls=Text(self.tr('显示 (R)：','View (R): ')+('[Key] Raw' if self.log_style=='key' else 'Key [Raw]')+'   '+self.tr('语言 (L)：','Language (L): ')+{'both':'BI','zh':'ZH','en':'EN'}[self.args.lang]+'   '+('Follow' if self.follow else 'Paused'),style=CYAN)
        if self.log_style=='raw':lines=raw
        elif self.role=='client' and source=='platform':
            lines=[self.tr(PIPELINE_LABELS.get(title,title),title)+': '+self.tr(STATE_LABELS.get(state,state),state)+' · '+str(detail) for title,state,at,detail in self.pipeline_rows()]
        else:lines=key_lines(raw,source,self.args.lang,server=self.role!='client')
        if self.role!='client':
            filtered=[]
            for line in lines:
                event=decode_event(line)
                if self.log_style=='raw' and event and server_category(event)!=source:continue
                filtered.append(line)
            lines=filtered
        if self.log_filter:lines=[line for line in lines if self.log_filter.casefold() in line.casefold()]
        count=max(3,self.console.size.height-12);end=max(0,len(lines)-self.log_scroll)
        visible=lines[max(0,end-count):end]
        identity=self.backends[self.device].upper()+' · '+str(self.selected_id or self.tr('当前服务实例' if self.role!='client' else '未选择任务','Runtime instance' if self.role!='client' else 'No selected run'))
        scope=self.tr('原生服务日志按实例/时间窗口汇总；未声称属于某一任务。','Native logs are aggregate by instance/time window; per-task attribution is unavailable.') if self.role!='client' or source=='runtime' else str(path)
        return self.panel(Group(tabs,controls,Text(identity,style=CYAN),Text(scope,style=DIM),Text(self.log_error,style=AMBER),
                                Text('\n'.join(visible) or self.tr('当前分类尚无事件；R 可查看实际原始输出。','No events in this category yet; R shows the actual raw source.'),style=WHITE,no_wrap=True,overflow='ellipsis')),
                          self.tr('日志选项','LOG OPTIONS')+' · S source · R Key/Raw · L ZH/EN/BI · F follow · ↑↓ scroll · / filter · E export')


    def render(self):
        layout=Layout();layout.split_column(Layout(name='header',size=3),Layout(name='body'),Layout(name='footer',size=2))
        client=self.role=='client';scene=None
        head=Text(' '+('ACCELERATOR V4' if self.args.lang=='en' else '异构计算平台 V4')+' / '+('CLIENT' if client else 'SERVER'),style='bold '+CYAN,no_wrap=True,overflow='ellipsis')
        head.append(' · '+socket.gethostname()+' · '+(self.mode if client else 'Direct Observer'),style=DIM)
        head.append('\n CP: '+('N/A' if not client else 'STALE' if self.error else self.controller),style=DIM)
        for backend in self.backends:
            rows=[r for r in self.resources if r.get('backend')==backend]
            states={r.get('health','Unknown') for r in rows};health='Healthy' if states=={'Healthy'} else '/'.join(sorted(states)) if states else 'Unknown'
            active=sum(w.get('status',{}).get('phase') in {'Running','Starting','Reserving'} and self.run_backend(w['metadata']['name'])==backend for w in self.workloads)
            pending=sum(w.get('status',{}).get('phase')=='Pending' and self.run_backend(w['metadata']['name'])==backend for w in self.workloads)
            counts=(' '+self.tr('运行','Running')+'='+str(active)+' '+self.tr('排队','Queued')+'='+str(pending)) if client else ' S='+str(sum(r.get('sessions',0) for r in rows) if rows and all(type(r.get('sessions')) is int for r in rows) else 'Unknown')
            head.append(' | '+backend.upper()+' '+('STALE' if self.error else health)+counts,style=GREEN if health=='Healthy' and not self.error else AMBER)
        nodes=self.local_environment.get('deviceNodes')
        head.append('\n Exec: '+socket.gethostname()+' · '+('SSH display' if os.environ.get('ACCELERATOR_CLIENT_ENTRY')=='ssh' else 'Local terminal')+' · Device nodes: '+str(len(nodes) if isinstance(nodes,list) else 'Unknown')+' · '+self.backends[self.device].upper()+' ◀▶',style=DIM)
        layout['header'].update(head)
        if self.confirmation:layout['body'].update(self.confirmation_panel())
        elif self.page=='home':
            if client:
                layout['body'].split_column(Layout(self.selector(),size=3),Layout(name='main'))
                scene=self.scene()
                if scene:layout['main'].update(self.scene_panel(scene))
                elif self.console.size.width>=110:
                    layout['main'].split_row(Layout(self.pipeline_panel(),ratio=2),Layout(Group(self.platform_panel(),self.result_panel()),ratio=1))
                else:layout['main'].update(self.pipeline_panel())
            else:layout['body'].split_column(Layout(self.platform_panel(),size=min(7,max(4,len(self.resources)+3))),Layout(self.activity()))
        elif self.page=='logs':layout['body'].update(self.log_panel())
        elif self.page=='jobs' and client:layout['body'].update(self.jobs_panel())
        elif self.page=='environment':layout['body'].update(self.environment_panel())
        else:
            help_text=self.tr('Client 在当前系统预检、编译和提交；Server 直接观察持卡端 Runtime。\n\n←→ 切换后端，保留各自任务与日志设置。\nHome：↑↓ 应用，P 规模，M 模式，Enter 查看，Y 确认；D 展开证据。\nLogs：S 分类，R Key/Raw，L 中文/英文/双语，F 跟随，↑↓ 滚动，/ 过滤，E 导出。\nJobs：活动任务和每后端最近一份结果；C 后 Y 取消，R 恢复收集。\nEnvironment：当前执行主机、物理设备、SDK、镜像、K3s、实际地址。\n每次源码任务真实编译并重新计算；相同运行资产可以复用镜像。\nQ 仅退出界面，受管任务继续运行。','Client preflights, compiles and submits on this OS; Server observes the accelerator-host Runtime directly.\n\n←→ switches backend and restores its run/log settings.\nHome: ↑↓ app, P scale, M mode, Enter review, Y confirm; D evidence.\nLogs: S category, R Key/Raw, L ZH/EN/BI, F follow, ↑↓ scroll, / filter, E export.\nJobs: active jobs + one latest result per backend; C then Y cancel, R collect.\nEnvironment: execution host, physical devices, SDK, images, K3s and addresses.\nEach source task compiles and computes again; identical assets may reuse images.\nQ closes the console; Managed work continues.')
            layout['body'].update(self.panel(Text(help_text,style=WHITE),self.tr('帮助','HELP')))
        nav=[('1','主页','Home','home'),('2','日志','Logs','logs'),('3','任务','Jobs','jobs'),('4','环境','Environment','environment')] if client else [('1','主页','Home','home'),('2','日志','Logs','logs'),('3','环境','Environment','environment')]
        navigation=Text()
        for key,zh,en,page in nav:
            label=self.tr(zh,en) if self.console.size.width>=110 else en if self.args.lang=='en' else zh
            navigation.append(' '+key+' '+label+' ',style='bold black on '+CYAN if self.page==page else DIM)
        navigation.append(' H Help · Q Quit',style=DIM)
        hint=self.tr('Home 选择任务；Logs 明确选择分类、Key/Raw 与语言。','Home selects a task; Logs selects category, Key/Raw and language.') if client else self.tr('←→ 选择服务；2 日志：S 分类，R Key/Raw，L 语言。','←→ selects a service; 2 Logs: S category, R Key/Raw, L language.')
        status=(self.prompt+'> '+self.prompt_text) if self.prompt else 'STALE · '+self.error if self.error else self.notice or hint
        if self.page=='home' and not self.error:
            if scene:
                if scene['result']=='PASS':status=self.tr('本轮调度与独立校验通过；Enter 后 Y 开始新一轮。','Scene scheduling and verification passed; Enter then Y starts a fresh scene.')
                elif scene['result']=='FAIL':status=self.tr('本轮失败；2 查看本轮日志，3 查看成员结果。','Scene failed; 2 scene logs, 3 member results.')
                elif scene['queued']:status=self.tr('B 正在真实排队；A 释放后由控制器自动接续。','B is queued; the controller starts it after A releases the resource.')
                elif scene['handoff']:status=self.tr('B 已自动接续；继续等待各成员导出和独立校验。','B started automatically; member export and verification continue.')
                else:status=self.tr('正在运行本轮场景；阶段、成员状态与观测时间持续刷新。','This scene is active; member stages and observation time keep updating.')
            elif self.summary().get('result')=='PASS':status=self.tr('执行与独立数值校验通过；2 查看日志，3 查看活动与最近结果。','Execution and independent verification passed; 2 Logs, 3 Jobs/latest.')
        layout['footer'].update(Group(navigation,Text(status,style=AMBER if self.error else DIM,no_wrap=True,overflow='ellipsis')))
        return layout


    def key(self,key):
        if self.confirmation:
            if key in {'escape','n','N'}:self.confirmation=None;self.notice='';return True
            if key in {'q','Q','\x03'}:return False
            if key in {'y','Y'}:
                cfg=self.confirmation
                if cfg.get('blocked'):return True
                self.confirmation=None;self.notice=''
                if cfg.get('kind')=='cancel':
                    self.cancel_request=dict(name=cfg['name'],uid=cfg['uid']);self.next_refresh=0
                    self.notice=self.tr('已请求取消，等待控制面回收。','Cancellation requested; awaiting controller cleanup.')
                elif cfg.get('kind')=='custom':
                    self.custom_request=cfg['path'];self.next_refresh=0;self.notice=self.tr('正在提交文件中的任务。','Submitting the workload from the file.')
                else:self.submit()
            return True
        if self.prompt:
            if key=='escape':self.prompt=None;return True
            if key in ('\x7f','\b'):self.prompt_text=self.prompt_text[:-1];return True
            if key=='enter':
                prompt,value=self.prompt,self.prompt_text;self.prompt=None
                if prompt=='filter':self.log_filter=value;self.log_scroll=0
                elif prompt=='custom':
                    self.confirmation=dict(kind='custom',path=value)
                return True
            if len(key)==1 and key.isprintable():self.prompt_text+=key
            return True
        if key in ('q','Q','\x03'):return False
        if key in ('b','B'):self.page='environment';return True
        if key in ('left','right'):
            self.switch_device(-1 if key=='left' else 1);return True
        pages={'1':'home','2':'logs','3':'jobs','4':'environment'} if self.role=='client' else {'1':'home','2':'logs','3':'environment'}
        if key in pages:
            self.page=pages[key];self.next_refresh=0
            if self.page=='jobs' and not self.selected_id:
                names=self.job_ids()
                if names:self.select_run(names[0])
        elif key=='escape':self.page='home'
        elif key in ('h','H'):self.page='help'
        elif self.page=='environment':
            if key=='up':self.environment_scroll=max(0,self.environment_scroll-1)
            elif key=='down':self.environment_scroll+=1
        elif self.page=='home':
            if key in ('d','D'):self.flow_details=not self.flow_details
            elif key in ('up','down') and self.role=='client':self.task=(self.task+(-1 if key=='up' else 1))%len(TASKS)
            elif key in ('m','M') and self.role=='client':self.mode='standalone' if self.mode=='managed' else 'managed';self.next_refresh=0
            elif key in ('p','P') and self.role=='client':
                profiles=['smoke','medium','large','demo'];self.profile=profiles[(profiles.index(self.profile)+1)%4]
            elif key=='enter':self.prepare_submission()
        elif self.page=='jobs':
            if key in ('up','down'):self.choose_job(-1 if key=='up' else 1)
            elif key=='enter':self.page='home'
            elif key in ('c','C'):
                w=self.selected_workload()
                if not w:
                    folder=self.folder();submitted=folder/'platform/submitted.json' if folder else None
                    if submitted and submitted.is_file():w=load(submitted)
                if w:self.confirmation=dict(kind='cancel',name=w['metadata']['name'],uid=w['metadata']['uid'])
                else:self.notice='Task UID not available yet; refreshing';self.next_refresh=0
            elif key in ('r','R') and self.selected_id:
                if self.summary().get('verification')=='PASS':self.notice=self.tr('结果已完成导出和校验','Result already exported and verified')
                else:self.start_process(self.prefix()+['resume',self.selected_id],'resume',self.backends[self.device])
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
            elif key in ('s','S'):
                sources=CLIENT_SOURCES if self.role=='client' else SERVER_SOURCES
                old={'controller':'platform','events':'platform','launcher':'build'}.get(self.log_source,self.log_source)
                self.log_source=sources[(sources.index(old)+1)%len(sources)] if old in sources else sources[0]
                self.clear_log_view()
            elif key in ('r','R'):
                self.log_style='raw' if self.log_style=='key' else 'key';self.clear_log_view()
            elif key in ('l','L'):
                languages=['both','zh','en'];self.args.lang=languages[(languages.index(self.args.lang)+1)%len(languages)]
            elif key in ('+','-'):self.log_tail=max(50,min(5000,self.log_tail+(100 if key=='+' else -100)));self.next_refresh=0
            elif key in ('e','E'):
                folder=self.root().parent/'exports'/('logs-'+str(time.time_ns()));folder.mkdir(parents=True)
                (folder/'raw.log').write_text('\n'.join(lines)+'\n')
                (folder/'key.log').write_text('\n'.join(key_lines(lines,self.log_source,self.args.lang,self.role!='client'))+'\n')
                write(folder/'source.json',dict(title=self.local_logs()[0],selected=self.selected_id,source=self.log_source,style=self.log_style,language=self.args.lang,collectedAt=time.time()))
                self.notice='Exported '+str(folder)
        return True

    def run(self):
        from rich.live import Live
        streams=None
        if self.role!='client' and self.args.source=='direct' and not getattr(self.args,'log_file',None):
            from .event_log import NativeLogStreams
            streams=NativeLogStreams(self.system)
            self.args.event_log=EventLog(window_only=True)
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
            if streams:streams.close()
            if self.archive:self.archive.close()
        print(self.tr('已退出界面；后台任务继续执行。','Console closed; submitted tasks continue.'))


def run_terminal(system,args,role='client'):TerminalApp(system,args,role).run()
