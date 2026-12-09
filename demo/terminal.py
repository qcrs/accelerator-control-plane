"""Three-page terminal: choose and run, local logs, remote instructions."""
import copy
import datetime as dt
import json
import os
from pathlib import Path
import queue
import re
import select
import shutil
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
TASKS = [('platform', '平台占用演示', 'Occupy → wait → release'),
         ('api', 'API 功能验证', 'API validation'), ('transformer', 'Transformer 计算', 'Transformer'),
         ('image', '图像缺陷检测', 'Image inspection'), ('kmeans', '百万样本聚类', 'K-Means · 1M samples')]
PROFILES = {'api': 'smoke', 'transformer': 'medium', 'image': 'large', 'kmeans': 'medium'}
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
        self.mode=getattr(args,'mode','managed')
        self.page,self.device,self.task,self.log_scroll='home',0,0 if self.mode=='managed' else 1,0
        self.resources,self.workloads,self.children=[],[],[]
        self.error,self.notice,self.log_error=None,'','';self.updated=None;self.failures=0
        self.next_refresh=0;self.next_local=0;self.render_count=0;self.reader=None
        self.archive=None
        if getattr(args,'out',None):
            path=Path(args.out);path.mkdir(parents=True,exist_ok=True)
            self.archive=(path/('simple-terminal-'+str(time.time_ns())+'.jsonl')).open('w')

    def tr(self,zh,en):
        return zh if self.args.lang=='zh' else en if self.args.lang=='en' else zh+' / '+en

    def panel(self,content,title='',selected=False):
        return Panel(content,title=Text(title,style='bold '+(CYAN if selected else DIM)),title_align='left',
                     border_style=CYAN if selected else '#2c405d',style=WHITE+' on '+SURFACE,padding=(0,1),box=box.ROUNDED)

    def selected_resource(self):
        backend=self.backends[self.device%len(self.backends)]
        return next((r for r in self.resources if r.get('backend')==backend),{})

    def collect(self,context=None):
        resources,workloads=snapshot(self.system,self.args);log_error=''
        if context and context.get('active') and context.get('runIds') and self.args.source=='platform':
            w=next((w for w in workloads if w['metadata']['name'] in context['runIds']),None)
            ref=w.get('status',{}).get('podRef') if w else None
            if ref and w.get('_podUID')==ref['uid']:
                try:
                    raw=self.system.kube('logs',ref['name'],'-n',self.system.namespace,'-c','worker','--timestamps','--tail=150')
                    Path(context['workerLog']).write_text(raw)
                except RuntimeError as error:log_error=str(error)
        return resources,workloads,log_error

    def apply(self,data,error=None):
        old=(self.resources,self.workloads,self.error,self.log_error)
        if error:self.error=error;self.failures+=1
        else:
            self.resources,self.workloads,self.log_error=data
            self.error=None;self.failures=0;self.updated=time.time()
        if self.archive:
            self.archive.write(json.dumps({'at':time.time(),'resources':self.resources,'workloads':self.workloads,'error':self.error},ensure_ascii=False)+'\n');self.archive.flush()
        return old!=(self.resources,self.workloads,self.error,self.log_error)

    def refresh(self):
        """Synchronous snapshot for exports; the interactive loop uses Reader."""
        try:self.apply(self.collect(self.context()))
        except Exception as error:self.apply(None,str(error))
        self.poll_local()

    def context(self):
        if not self.children:return None
        child=self.children[-1]
        return {'active':child['exitCode'] is None,'runIds':list(child['runIds']),'workerLog':str(child['log'].with_name('worker.log'))}

    def poll_local(self):
        before=json.dumps([{k:v for k,v in c.items() if k!='process' and k!='log'} for c in self.children],sort_keys=True,default=str)
        for child in self.children:
            child['lines']=tail(child['log'],150);text='\n'.join(child['lines'])
            child['runIds']=list(dict.fromkeys(child['runIds']+re.findall(r'(?:Run ID|Final Result): (demo-[\w-]+)',text)))
            match=re.search(r'Acceptance evidence: (.+)',text)
            if match:child['evidence']=match.group(1).strip()
            child['exitCode']=child['process'].poll()
            summaries=[Path(self.system.config['results']).resolve()/r/'summary.json' for r in child['runIds']]
            if child.get('evidence'):summaries=[Path(child['evidence'])/'summary.json']
            child['passed']=bool(summaries) and child['exitCode']==0 and all(p.is_file() and load(p).get('result')=='PASS' for p in summaries)
        after=json.dumps([{k:v for k,v in c.items() if k!='process' and k!='log'} for c in self.children],sort_keys=True,default=str)
        return before!=after

    def local_logs(self):
        if self.children:
            child=self.children[-1];lines=tail(child['log'],150)
            for run_id in child['runIds']:
                path=Path(self.system.config['results']).resolve()/run_id/'stdout.log'
                if path.is_file():return str(path),tail(path,250)
            worker=child['log'].with_name('worker.log')
            if worker.is_file():lines+=['','--- 本机采集的任务输出 / Locally collected worker output ---',*tail(worker,150)]
            return str(child['log']),lines
        if self.role=='observer':
            cfg=self.system.config['backends'][self.backends[self.device]];path=cfg.get('serverLogFile')
            return path or 'Runtime log not configured',tail(path,250) if path else []
        return self.tr('本次界面尚未启动任务','No task started in this console'),[]

    def submit(self):
        if self.role!='client':return
        if self.children and self.children[-1]['exitCode'] is None:
            self.notice=self.tr('当前任务正在运行，按 2 查看日志','Task running; press 2 for logs');return
        task=TASKS[self.task][0];backend=self.backends[self.device]
        if task=='platform' and self.mode!='managed':
            self.notice=self.tr('平台演示请使用默认平台模式','Use the default Managed entry for the platform demo');return
        if self.mode=='standalone' and not shutil.which('docker'):
            self.notice=self.tr('独立执行需要宿主机 Docker','Standalone execution requires the host Docker launcher');return
        folder=Path(self.system.config['results']).resolve()/('console-'+dt.datetime.now(dt.timezone.utc).strftime('%m%d%H%M%S%f'));folder.mkdir(parents=True)
        argv=[sys.executable,'-m','demo.cli','--config',str(Path(self.args.config).resolve()),'--namespace',self.system.namespace]
        if self.system.context:argv+=['--context',self.system.context]
        if task=='platform':argv+=['test','platform','--backend',backend]
        else:argv+=['run',task,'--backend',backend,'--mode',self.mode,'--size',PROFILES[task],'--timeout',str(self.args.timeout)]
        write(folder/'request.json',{'argv':argv,'createdAt':time.time()})
        with (folder/'launcher.log').open('w') as log:process=subprocess.Popen(argv,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        self.children.append({'process':process,'log':folder/'launcher.log','app':task,'backend':backend,'lines':[],'runIds':[],'exitCode':None,'passed':False})
        self.notice=self.tr('已启动，平台状态与结果显示在下方','Started; platform state and result appear below');self.next_refresh=0

    def platform_panel(self):
        rows=[dict(r,available='Unknown',reserved='Unknown',sessions='Unknown') for r in self.resources] if self.error else self.resources
        totals=resource_totals(rows)
        waiting=[w for w in self.workloads if w.get('status',{}).get('phase')=='Pending']
        heading=Text(self.tr('统一控制面','Unified control plane')+'\n',style='bold '+WHITE)
        heading.append(self.tr('可用','Free')+f" {totals['available']}   "+self.tr('占用','Reserved')+f" {totals['reserved']}   "+self.tr('等待','Waiting')+f" {len(waiting) if not self.error else 'Unknown'}\n",style=CYAN)
        table=Table.grid(expand=True,padding=(0,1));table.add_column();table.add_column(justify='right')
        for row in rows:
            available,reserved,sessions=(row.get(k,'Unknown') for k in ('available','reserved','sessions'))
            state,color=(self.tr('状态未知','Unknown'),AMBER)
            if type(reserved) is int and reserved>0:state,color=self.tr('平台占用','Reserved'),AMBER
            elif type(sessions) is int and sessions>0:state,color=self.tr('会话占用','Session busy'),AMBER
            elif type(available) is int and available>0:state,color=self.tr('空闲','Free'),GREEN
            table.add_row(row.get('backend','?').upper(),Text(state,style=color))
        jobs=[];visible=[w for w in self.workloads if w.get('status',{}).get('phase') not in {'Succeeded','Failed'}]
        if self.children:
            child=self.children[-1]
            names=set(child['runIds'])
            for event in events(child['lines'],'DEMO_PLATFORM '):names.update(event[k] for k in ('owner','waiter') if k in event)
            if names:visible=[w for w in self.workloads if w['metadata']['name'] in names]
        for w in visible[:3]:
            name=w['metadata']['name'];phase=w.get('status',{}).get('phase','Unknown')
            label='A' if '-owner-' in name else 'B' if '-waiter-' in name else name.rsplit('-',1)[-1]
            title=self.tr(*PHASES[phase]) if phase in PHASES else phase
            lease=w.get('_leasePhase','Unknown')
            lease=self.tr('已释放','Released') if lease=='Released' else self.tr('已分配','Allocated') if lease=='Bound' else self.tr('未分配','Not allocated') if not w.get('status',{}).get('allocationRef') else lease
            jobs.append(Text(f'{label}  {title}  ·  {lease}',style=GREEN if phase=='Succeeded' else CYAN))
        if not jobs:jobs.append(Text(self.tr('暂无运行或等待任务','No running or waiting tasks'),style=DIM))
        return self.panel(Group(heading,table,Text(''),*jobs),self.tr('平台实时状态','PLATFORM'))

    def task_panel(self):
        text=Text()
        for index,(_,zh,en) in enumerate(TASKS):
            name=en if self.args.lang=='en' else zh
            text.append(('› ' if index==self.task else '  ')+name+'\n',style='bold '+CYAN if index==self.task else WHITE)
        text.append('\n'+self.tr('↑↓ 选择 · Enter 启动','↑↓ choose · Enter start'),style=DIM)
        return self.panel(text,self.tr('演示','DEMO'),True)

    def activity(self):
        if self.role=='observer':
            row=self.selected_resource();events_=row.get('nativeEvents',{});physical=row.get('physicalDevice',{})
            text=Text(f"Sessions {row.get('sessions','Unknown')}  ·  Launch {events_.get('launchAccepted','N/A')}  ·  Sync {events_.get('syncCompleted','N/A')}\n",style=CYAN)
            text.append(physical.get('summary') or physical.get('state','N/A'),style=DIM)
            return self.panel(text,self.tr('真实 Runtime 活动','RUNTIME ACTIVITY'))
        if not self.children:
            text=Text(self.tr('平台演示：A 占用卡 → B 等待 → A 释放 → B 接续。','Platform demo: A occupies → B waits → A releases → B runs.'),style=WHITE)
            text.append('\n'+self.tr('会执行真实小 Kernel，再保持真实会话以便观察占用。','Runs a verified small kernel, then holds the real session for observation.'),style=DIM)
            return self.panel(text,self.tr('当前演示','CURRENT DEMO'))
        child=self.children[-1];text=Text(child['backend'].upper()+'  ·  '+next(t[1] for t in TASKS if t[0]==child['app'])+'\n',style='bold '+WHITE)
        text.append(self.tr('验收通过，资源已释放','Verified; resources released') if child['passed'] else self.tr('运行中','Running') if child['exitCode'] is None else self.tr('执行结束，详情见日志','Finished; see logs'),style=GREEN if child['passed'] else CYAN)
        steps={e['stage'] for e in events(child['lines'],'DEMO_PLATFORM ')}
        if child['app']=='platform':
            text.append('\n')
            for key,zh,en in STEPS:text.append(('● ' if key in steps else '○ ')+self.tr(zh,en)+'  ',style=GREEN if key in steps else DIM)
        else:
            _,lines=self.local_logs();event=stage_event(lines)
            if event:
                text.append('\n'+str(event.get('stage','Running')),style=DIM)
                for key in ('completed','total','inertia'):
                    if key in event:text.append(f'  {key}={event[key]}',style=DIM)
        return self.panel(text,self.tr('本次任务','CURRENT RUN'))

    def remote(self):
        row=self.selected_resource();backend=self.backends[self.device];text=Text(self.tr('在持卡节点打开观察端','Open the observer on the accelerator node')+'\n\n',style='bold '+CYAN)
        text.append(self.tr('节点','Node')+': '+row.get('node','Unknown')+'\n',style=WHITE)
        if row.get('nodeIP') not in (None,'Unknown'):text.append('ssh '+row['nodeIP']+'\n\n',style=WHITE)
        text.append(f'./demo.sh observe {backend} --source platform --endpoint-name {row.get("name","<endpoint>")}\n\n',style=WHITE)
        cfg=self.system.config['backends'][backend];url=self.args.observer_url or cfg.get('observationURL')
        if url:
            text.append(self.tr('Direct 观察入口','Direct observation entry')+'\n',style='bold '+CYAN)
            text.append(f'./demo.sh observe {backend} --observer-url {url} --log-file /path/to/runtime.log\n\n',style=WHITE)
        text.append(self.tr('Platform 使用受限 kubeconfig；Direct 使用实际可达的观察地址和本机日志。','Platform uses restricted kubeconfig; Direct uses a reachable observation URL and local log file.')+'\n',style=DIM)
        text.append(self.tr('Docker 打开界面','Open the console with Docker')+'\n',style='bold '+CYAN)
        text.append('KUBECONFIG=/path/to/restricted.json ./demo-docker.sh\n',style=WHITE)
        return self.panel(text,self.tr('远端怎么开','REMOTE STARTUP'))

    def log_panel(self):
        path,lines=self.local_logs();count=max(4,self.console.size.height-10);end=len(lines)-self.log_scroll
        visible=lines[max(0,end-count):end]
        return self.panel(Group(Text(str(path),style=CYAN),Text(self.log_error,style=AMBER),Text('\n'.join(visible) or self.tr('尚无本次任务日志','No current task logs'),style=WHITE,no_wrap=True,overflow='crop')),self.tr('本机日志 · ↑↓ 滚动 · F 跟随','LOCAL LOGS · ↑↓ scroll · F follow'))

    def render(self):
        layout=Layout();layout.split_column(Layout(name='header',size=3),Layout(name='body'),Layout(name='footer',size=2))
        header=Text(' ACCELERATOR  '+self.tr('平台演示','PLATFORM DEMO'),style='bold '+CYAN)
        header.append('  ·  '+socket.gethostname(),style=DIM)
        if self.error:header.append('  STALE',style=AMBER)
        layout['header'].update(header)
        if self.page=='home':
            selected=self.selected_resource();backend=self.backends[self.device]
            selector=Text(self.tr('卡','Card')+': ◀ '+backend.upper()+' '+selected.get('model','')+' ▶  ',style='bold '+CYAN)
            selector.append(self.tr('←→ 换卡','←→ change'),style=DIM)
            body=layout['body'];body.split_column(Layout(selector,size=2),Layout(name='middle'),Layout(self.activity(),size=7))
            if self.role=='client':body['middle'].split_row(Layout(self.task_panel(),ratio=1),Layout(self.platform_panel(),ratio=1))
            else:body['middle'].update(self.platform_panel())
        elif self.page=='logs':layout['body'].update(self.log_panel())
        else:layout['body'].update(self.remote())
        navigation=Text()
        for key,zh,en,page in [('1','主页','Home','home'),('2','本机日志','Logs','logs'),('3','远端说明','Remote','remote')]:
            navigation.append(' '+key+' '+self.tr(zh,en)+' ',style='bold black on '+CYAN if self.page==page else DIM)
        navigation.append('  Q '+self.tr('退出','Quit'),style=DIM)
        status='STALE · '+self.error if self.error else self.notice or self.tr('只选卡和任务，规模与执行方式已设为演示默认值。','Choose only a card and task; demo defaults are preset.')
        layout['footer'].update(Group(navigation,Text(status,style=AMBER if self.error else DIM,no_wrap=True,overflow='ellipsis')))
        return layout

    def key(self,key):
        if key in ('q','Q','\x03'):return False
        if key in ('1','escape'):self.page='home'
        elif key in ('2','l','L'):self.page='logs'
        elif key=='3':self.page='remote'
        elif self.page=='home':
            if key in ('left','right'):self.device=(self.device+(-1 if key=='left' else 1))%len(self.backends)
            elif key in ('up','down') and self.role=='client':self.task=(self.task+(-1 if key=='up' else 1))%len(TASKS)
            elif key=='enter':self.submit()
        elif self.page=='logs':
            _,lines=self.local_logs()
            if key=='up':self.log_scroll=min(max(0,len(lines)-1),self.log_scroll+1)
            elif key=='down':self.log_scroll=max(0,self.log_scroll-1)
            elif key in ('f','F'):self.log_scroll=0
        return True

    def run(self):
        from rich.live import Live
        self.reader=Reader(self.collect);dirty=True;last_logs=None
        try:
            with Keyboard() as keyboard,Live(self.render(),console=self.console,screen=True,auto_refresh=False,transient=True) as live:
                while True:
                    now=time.monotonic()
                    if not self.reader.busy and now>=self.next_refresh and self.failures<5:self.reader.request(self.context())
                    try:
                        data,error=self.reader.results.get_nowait();self.reader.busy=False
                        dirty=self.apply(data,error) or dirty;self.next_refresh=now+getattr(self.args,'interval',2)
                    except queue.Empty:pass
                    if now>=self.next_local:
                        dirty=self.poll_local() or dirty;self.next_local=now+.25
                        if self.page=='logs':
                            current=self.local_logs()
                            if current!=last_logs:dirty=True;last_logs=current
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
