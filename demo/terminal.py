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
from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .event_log import EventLog
from .system import ROOT, observe
from .ui import resource_totals, snapshot
from .verification import load, write

BG, SURFACE = '#0d1424', '#142037'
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
        self.selected_id=None;self.log_source='application';self.log_text='';self.log_title='';self.log_key=None
        self.log_filter='';self.log_tail=500;self.follow=True;self.prompt=None;self.prompt_text=''
        self.paused_logs=None
        self.next_refresh=0;self.next_local=0;self.render_count=0;self.reader=None
        self.summaries={};self.last_application={};self.archive=None;self.controller='Unknown'
        self.summary_versions={}
        self.cancel_request=None
        self.custom_request=None
        self.confirmation=None
        self.opened_at=time.time()
        self.flow_details=False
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
                recent=[w for w in self.workloads if w['metadata'].get('creationTimestamp') and dt.datetime.fromisoformat(w['metadata']['creationTimestamp'].replace('Z','+00:00')).timestamp()>=self.opened_at-1]
                if active or recent:self.selected_id=(active or recent)[0]['metadata']['name']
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
                    stat=path.stat();version=(stat.st_mtime_ns,stat.st_size)
                    if self.summary_versions.get(path)==version:continue
                    value=load(path)
                    self.summary_versions[path]=version
                    # Older matrix/operator directories store a list of runs,
                    # rather than this console's per-job summary object.
                    if not isinstance(value,dict):continue
                    if 'rows' in value and 'runId' not in value:continue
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
        self.notice=self.tr('正在提交；按 2 查看运行记录','Submitting; press 2 for run records')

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
        if not self.selected_id:
            text=Text(self.tr('尚未提交任务。','No run submitted.')+'\n',style='bold '+CYAN)
            text.append(self.tr('上方选择应用和设备 → Enter 查看说明 → Y 确认运行。','Choose an application/device above → Enter reviews → Y submits.')+'\n')
            text.append(self.tr('客户端和服务端打开同一个工作台；运行记录和结果按任务同步查看。','Open this same workbench on either host to inspect runs and results.'),style=DIM)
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
        return self.panel(Group(*(lines or self.resource_lines())),self.tr('设备与服务端执行 · 两端共用','DEVICES / SERVER EXECUTION'))

    def selector(self):
        text=Text(self.tr('下次运行 · 设备：','NEXT RUN · Device: ')+self.backends[self.device].upper()+' ◀▶ · '+self.mode+' · '+self.profile+'\n',style=CYAN)
        text.append(self.tr('选择应用：','Application: '))
        for i,(_,zh,en) in enumerate(TASKS):text.append(('[' if i==self.task else ' ')+(en if self.args.lang=='en' else zh)+('] ' if i==self.task else '  '),style='bold '+CYAN if i==self.task else DIM)
        text.append('\n'+self.tr('↑↓ 选应用  ←→ 选设备  P 规模  M 模式  Enter 查看并确认运行','↑↓ application  ←→ device  P scale  M mode  Enter review run'),style=DIM)
        return text

    def task_panel(self):
        text=Text()
        for i,(_,zh,en) in enumerate(TASKS):text.append(('› ' if i==self.task else '  ')+(en if self.args.lang=='en' else zh)+'\n',style='bold '+CYAN if i==self.task else WHITE)
        text.append(self.backends[self.device].upper()+' · '+self.profile+'\n'+self.mode,style=DIM)
        return self.panel(text,self.tr('任务','TASKS'),True)

    def pipeline_panel(self):
        from .jobs import pipeline
        if self.role=='client' and not self.selected_id:
            return self.panel(Text(self.tr('等待提交；提交后显示真实分配、计算、校验与回收进度。','Awaiting submission; actual allocation, computation, verification and release appear here.'),style=DIM),self.tr('平台执行流程','EXECUTION PIPELINE'))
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

    def flow_summary(self):
        if not self.selected_id:return Text(self.tr('流程：等待提交。Enter 查看运行说明，Y 确认后开始。','Flow: awaiting submission. Enter reviews; Y confirms.'),style=DIM)
        folder=self.folder();request=load(folder/'request.json') if folder and (folder/'request.json').is_file() else {}
        summary=self.summary()
        if request.get('mode',summary.get('mode',self.mode))=='standalone':
            return Text(self.tr('直接 TCP 执行，无平台 Lease；','Direct TCP execution, no platform Lease; ')+self.tr('校验：','verification: ')+str(summary.get('verification','Pending'))+' · '+self.tr('会话清理：','session cleanup: ')+str(summary.get('release','Pending')),style=DIM)
        from .jobs import pipeline
        observed=self.last_application.get(self.selected_id,[])
        if not observed and folder:observed=events(tail(folder/'stdout.log',500))
        w=self.selected_workload();rows=pipeline(w,w.get('_leasePhase','Unknown'),observed,self.summary())
        names={'Submitted':('接收','Submit'),'Selected / waiting':('选择','Select'),'Reserved':('预留','Lease'),
               'Runtime injected / Pod created':('启动','Start'),'Device computation':('同步','Sync'),'Verification':('校验','Verify'),'Release':('回收','Release')}
        text=Text(self.tr('流程：','Flow: '))
        for title,state,_,_ in rows:
            if title not in names:continue
            done=state in {'Confirmed','Sync observed','PASS','Released','Bound'}
            text.append(('✓ ' if done else '○ ')+self.tr(*names[title])+'  ',style=GREEN if done else DIM)
        text.append(self.tr(' D 展开细节',' D details'),style=DIM)
        return text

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
        role=self.tr('共享工作台','SHARED WORKBENCH') if self.role=='client' else self.tr('只读设备观察','READ-ONLY OBSERVER')
        head=Text(' '+self.tr('异构计算工作台','ACCELERATOR WORKBENCH'),style='bold '+CYAN)
        head.append('\n '+role+' · '+socket.gethostname()+' · '+(self.mode if self.role=='client' else self.args.source)+' · '+self.tr('控制面','Controller')+' '+('Unknown / STALE' if self.error else self.tr('正常','Ready') if self.controller=='Ready' else self.controller)+' · '+(time.strftime('%H:%M:%S',time.gmtime(self.updated)) if self.updated else 'Unknown'),style=DIM)
        if self.error:head.append(' · STALE',style=AMBER)
        totals=resource_totals(self.resources)
        pending=sum(w.get('status',{}).get('phase')=='Pending' for w in self.workloads)
        head.append('\n '+self.tr('设备可用','Free')+' '+str('Unknown' if self.error else totals['available'])+' · '+self.tr('已预留','Reserved')+' '+str('Unknown' if self.error else totals['reserved'])+' · '+self.tr('排队','Pending')+' '+str('N/A' if self.args.source=='direct' else 'Unknown' if self.error else pending),style=DIM)
        layout['header'].update(head)
        if self.confirmation:layout['body'].update(self.confirmation_panel())
        elif self.page=='home':
            body=layout['body'];height=self.console.size.height
            if self.role!='client':
                body.split_column(Layout(self.platform_panel(),size=min(7,max(4,len(self.resources)+3))),Layout(self.activity()))
            else:
                parts=[self.selector(),self.activity(),self.platform_panel()]
                if height>=30:parts.append(self.pipeline_panel() if self.flow_details else self.flow_summary())
                body.update(Group(*parts))
        elif self.page=='jobs':layout['body'].update(self.jobs_panel())
        elif self.page=='results':layout['body'].split_column(Layout(self.jobs_panel(True)),Layout(self.activity(),size=10))
        elif self.page=='logs':layout['body'].update(self.log_panel())
        elif self.page=='help':
            layout['body'].update(self.panel(Text(self.tr('两端都运行 ./start-demo.sh，打开相同工作台，共用平台运行记录与已导出的结果。\n\n↑↓ 选择应用，←→ 选择设备，P 规模，M 执行模式。\nEnter 查看设备、任务和规模；Y 明确确认后才提交。Esc 返回。\n2 运行记录：选择既有任务，Enter 查看；C 取消，Y 再确认；R 获取结果。\n3 详细日志：S 来源，F 暂停/跟随，↑↓ 滚动，/ 筛选，E 导出。\n1 工作台：当前运行、真实进度、结果和设备状态。\nQ 退出界面，已提交任务继续运行。','Run ./start-demo.sh on either host for the same workbench and shared run records/exported results.\n\n↑↓ application · ←→ device · P scale · M execution mode\nEnter reviews device/task/scale; only Y submits. Esc returns.\n2 Runs: select existing run; Enter opens; C then Y cancels; R collects results.\n3 Detailed logs: S source, F follow/pause, ↑↓ scroll, / filter, E export.\n1 Workbench: current run, real progress, results and device state.\nQ exits the interface; submitted jobs continue.'),style=WHITE),self.tr('操作说明','HELP')))
        else:layout['body'].update(self.remote())
        nav=[('1','工作台','Home','home'),('2','运行记录','Runs','jobs'),('3','详细日志','Logs','logs'),('4','设备','Devices','resources'),('5','结果','Results','results')] if self.role=='client' else [('1','主页','Home','home'),('2','日志','Logs','logs'),('3','资源','Resources','resources')]
        navigation=Text()
        for key,zh,en,page in nav:
            label=(en if self.args.lang=='en' else zh) if self.console.size.width<110 else self.tr(zh,en)
            navigation.append(' '+key+' '+label+' ',style='bold black on '+CYAN if self.page==page else DIM)
        navigation.append(' H Help · Q Quit',style=DIM)
        hints={'home':self.tr('↑↓ 选应用 · ←→ 选设备 · Enter 查看运行说明 · Q 退出','↑↓ application · ←→ device · Enter review run · Q quit'),
               'jobs':self.tr('↑↓ 选已有运行 · Enter 查看 · C 取消 · R 获取结果','↑↓ existing runs · Enter open · C cancel · R collect'),
               'results':self.tr('↑↓ 选结果 · Enter 查看 · R 获取结果','↑↓ results · Enter open · R collect'),
               'logs':self.tr('F 跟随/暂停 · ↑↓ 滚动 · / 筛选 · E 导出 · S 来源','F follow/pause · ↑↓ scroll · / filter · E export · S source')}
        notice=self.notice
        if self.page=='home' and notice.startswith(('已提交','Submitted','正在提交','Submitting')):
            result=self.summary().get('result')
            if result=='PASS':notice=self.tr('执行和数值校验已通过；5 查看结果，3 查看详细日志。','Execution and numerical verification passed; 5 results, 3 detailed logs.')
            elif result=='FAIL':notice=self.tr('本次运行失败；3 查看具体错误。','Run failed; 3 shows the exact error.')
            elif self.selected_workload().get('status',{}).get('phase')=='Pending':notice=self.tr('正在排队，设备释放后由控制面自动启动；2 查看记录。','Queued; the controller starts it after device release; 2 run records.')
            elif self.selected_workload().get('status',{}).get('phase')=='Running':notice=self.tr('任务正在运行；3 可展开该任务的详细日志。','Run in progress; 3 opens this run’s detailed logs.')
        status=(self.prompt+'> '+self.prompt_text) if self.prompt else 'STALE · '+self.error if self.error else notice or hints.get(self.page,self.tr('1 返回工作台 · H 帮助 · Q 退出','1 home · H help · Q quit'))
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
        pages={'1':'home','2':'jobs','3':'logs','4':'resources','5':'results'} if self.role=='client' else {'1':'home','2':'logs','3':'resources'}
        if key in pages:
            self.page=pages[key];self.next_refresh=0
            if self.page in {'jobs','results'} and not self.selected_id:
                names=self.job_ids()
                if names:self.selected_id=names[0]
        elif key=='escape':self.page='home'
        elif key in ('h','H'):self.page='help'
        elif self.page=='home':
            if key in ('d','D'):self.flow_details=not self.flow_details
            elif key in ('left','right'):self.device=(self.device+(-1 if key=='left' else 1))%len(self.backends);self.next_refresh=0
            elif key in ('up','down') and self.role=='client':self.task=(self.task+(-1 if key=='up' else 1))%len(TASKS)
            elif key in ('m','M') and self.role=='client':self.mode='standalone' if self.mode=='managed' else 'managed';self.args.source='direct' if self.mode=='standalone' else 'platform';self.next_refresh=0
            elif key in ('p','P') and self.role=='client':
                profiles=['smoke','medium','large','demo'];self.profile=profiles[(profiles.index(self.profile)+1)%4]
            elif key=='enter':self.prepare_submission()
        elif self.page in {'jobs','results'}:
            if key in ('up','down'):self.choose_job(-1 if key=='up' else 1)
            elif key=='enter':self.page='home'
            elif key in ('c','C'):
                w=self.selected_workload()
                if not w:
                    folder=self.folder();submitted=folder/'platform/submitted.json' if folder else None
                    if submitted and submitted.is_file():w=load(submitted)
                if w:self.confirmation=dict(kind='cancel',name=w['metadata']['name'],uid=w['metadata']['uid'])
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
