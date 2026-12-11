"""Read the real Runtime event stream; counters are observation-window counts."""
import json
import time
import datetime as dt
import fcntl
import os
import re
import subprocess
import threading
import tempfile
from pathlib import Path

CLIENT_SOURCES = ('build', 'platform', 'application', 'runtime')
SERVER_SOURCES = ('observation', 'session', 'execution', 'cleanup')
STAGES = {
    'task_received': ('接收任务', 'Task received'),
    'local_resources_read': ('检测客户端资源', 'Local resources inspected'),
    'target_preselected': ('确定兼容目标与 SDK', 'Compatible target / SDK selected'),
    'sdk_ready': ('编译环境已确认', 'SDK builder confirmed'),
    'compile_started': ('开始真实编译', 'Fresh compilation started'),
    'compiler_command': ('实际编译命令', 'Actual compiler command'),
    'compile_completed': ('编译成功', 'Compilation succeeded'),
    'compile_failed': ('编译失败', 'Compilation failed'),
    'image_prepared': ('运行镜像准备完成', 'Runtime image prepared'),
    'containerd_ready': ('运行时镜像就绪', 'Containerd image ready'),
    'task_prepared': ('本次运行资产已固定', 'Run assets pinned'),
    'remote_status_read': ('读取真实远端状态', 'Remote status read'),
    'workload_submitted': ('平台已接收任务', 'Workload accepted'),
    'workload_state': ('调度状态', 'Scheduling state'),
    'occupied': ('A 正在实际计算并占用资源', 'A is computing on the reserved resource'),
    'waiting': ('B 已实际排队，尚无 Pod/Allocation', 'B is queued without Pod/allocation'),
    'released': ('A 的租约已释放', 'A Lease released'),
    'handoff': ('B 已自动接续启动', 'B worker started automatically'),
    'completed': ('本轮调度和独立校验完成', 'Scene scheduling and independent verification completed'),
    'controller_log_unavailable': ('控制器日志暂不可取', 'Controller logs unavailable'),
    'worker_finished': ('应用计算已退出', 'Worker exited'),
    'lease_released': ('本任务租约与 Claim 已释放', 'Own Lease / Claim released'),
    'artifact_export_started': ('开始导出产物', 'Artifact export started'),
    'artifacts_exported': ('产物已导出', 'Artifacts exported'),
    'artifact_export_failed': ('产物导出失败', 'Artifact export failed'),
    'numerical_validation_started': ('开始独立数值校验', 'Independent verification started'),
    'numerical_verified': ('独立数值校验完成', 'Independent verification completed'),
    'task_failed': ('本次任务失败', 'Run failed'),
    'run_complete': ('本次任务结束', 'Run completed'),
    'plan': ('应用规模与参数', 'Application plan'),
    'batch_started': ('批次开始', 'Batch started'),
    'batch_completed': ('批次完成', 'Batch completed'),
    'batch_failed': ('批次失败', 'Batch failed'),
    'compute_started': ('远端计算开始', 'Remote computation started'),
    'compute_sync_completed': ('远端计算同步完成', 'Remote computation synchronized'),
    'step_sync_completed': ('Decode 步同步完成', 'Decode step synchronized'),
    'iteration': ('迭代完成', 'Iteration completed'),
    'prefill_layer_submitted': ('Prefill 层已提交', 'Prefill layer submitted'),
    'decode_layer_submitted': ('Decode 层已提交', 'Decode layer submitted'),
    'run_end': ('应用程序结束', 'Application ended'),
    'observation_request': ('收到 HTTP 观察请求', 'HTTP observation received'),
    'observation_response': ('HTTP 观察响应', 'HTTP observation response'),
    'native_launch': ('原生 Kernel 已接受', 'Native kernel launch accepted'),
    'native_sync': ('原生同步完成', 'Native synchronization completed'),
    'module_load': ('设备代码已加载', 'Device module loaded'),
    'session_open': ('计算会话已建立', 'Compute session opened'),
    'session_close': ('计算会话已关闭', 'Compute session closed'),
    'connection_accepted': ('接受 TCP 连接', 'TCP connection accepted'),
    'cleanup': ('会话资源回收', 'Session cleanup'),
    'cleanup_sync': ('清理前同步', 'Cleanup synchronization'),
    'context_destroy': ('会话 Context 销毁', 'Session context destruction'),
    'session_cleanup_started': ('连接已断开，开始清理原生资源', 'Disconnected; native cleanup started'),
}


def append_event(folder, stage, source='platform', backend=None, **fields):
    """One per-run journal is shared by the pipeline and translated Key logs."""
    folder = Path(folder)
    path = folder/'execution/steps.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    event = dict(at=dt.datetime.now(dt.timezone.utc).isoformat(), source=source,
                 stage=stage, runId=folder.name, backend=backend, **fields)
    with path.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(json.dumps(event, ensure_ascii=False)+'\n')
    print('PLATFORM_STEP '+json.dumps(event, ensure_ascii=False), flush=True)
    return event


def decode_event(line):
    for prefix in ('PLATFORM_STEP ', 'DEMO_EVENT ', 'DEMO_PLATFORM ', 'DEMO_SERVER_EVENT '):
        if prefix in line:
            try:return json.loads(line.split(prefix, 1)[1])
            except (ValueError, TypeError):return None
    if line.lstrip().startswith('{'):
        try:
            value=json.loads(line)
            return value if isinstance(value,dict) else None
        except ValueError:pass
    # These are existing native Runtime messages, not synthesized lifecycle
    # transitions. A cleanup-start line never claims cleanup completion.
    patterns=[(r'\bSESSION_ACCEPTED pid=(\d+)','connection_accepted',('pid',)),
              (r'\bSESSION_CONTEXT_DESTROY rc=(-?\d+) pid=(\d+)','context_destroy',('status','pid')),
              (r'\bcleanup_sync rc=(-?\d+)','cleanup_sync',('status',)),
              (r'\[server\] session start fd=(\d+) awaiting HELLO','connection_accepted',('fd',)),
              (r'\[server\] session fd=(\d+) disconnected; cleaning native resources','session_cleanup_started',('fd',))]
    for pattern,name,fields in patterns:
        match=re.search(pattern,line)
        if match:
            event=dict(event=name,evidenceSource='native text',**dict(zip(fields,map(int,match.groups()))))
            stamp=line.split(' ',1)[0]
            if re.match(r'\d{4}-\d\d-\d\dT',stamp):event['at']=stamp
            if 'status' in event:event['accepted']=event['status']==0
            return event
    return None


def server_category(event):
    name=str(event.get('event', event.get('stage',''))).lower()
    if 'observation' in name or 'http' in name:return 'observation'
    if 'cleanup' in name or 'release' in name or name=='context_destroy':return 'cleanup'
    if any(k in name for k in ('session','connect','handshake','disconnect')):return 'session'
    if any(k in name for k in ('launch','sync','module','kernel')):return 'execution'
    return None


def key_lines(lines, source, lang='both', server=False):
    """Translate actual structured events; Raw remains the original bytes/text."""
    output=[]
    for line in lines:
        event=decode_event(line)
        if not event:
            if not server and (line.startswith('COMPILE_COMMAND ') or re.search(r'\[(?:FAIL|ERROR|WARN|PASS)\]|RESULT=|Final Result:',line)):
                output.append(line)
            continue
        name=str(event.get('stage',event.get('event','')))
        if not name:continue
        if server and server_category(event)!=source:continue
        if not server and event.get('source') and event['source']!=source:continue
        zh,en=STAGES.get(name,(name,name))
        if event.get('accepted') is False:
            zh,en={'native_launch':('原生 Kernel 提交失败','Native kernel submission failed'),
                   'native_sync':('原生同步失败','Native synchronization failed'),
                   'module_load':('设备代码加载失败','Device module load failed')}.get(name,(zh,en))
        title=zh if lang=='zh' else en if lang=='en' else zh+' / '+en
        at=event.get('at',event.get('timestamp',''))
        if isinstance(at,(float,int)):at=dt.datetime.fromtimestamp(at,dt.timezone.utc).isoformat()
        details={k:v for k,v in event.items() if k not in {'at','timestamp','stage','event','source','schemaVersion','runId','backend'}}
        if server and event.get('source'):details['observerSource']=event['source']
        # Full records are in Raw. Key retains real counts, reasons and identities.
        output.append('['+str(at)[11:19]+'] '+title+(' · '+json.dumps(details,ensure_ascii=False,separators=(',',':')) if details else ''))
    return output


class NativeLogStreams:
    """Bounded, read-only subscriptions owned by one Observer process."""
    def __init__(self,system):
        self.system=system;self.stop=threading.Event();self.processes={};self.threads=[];self.states={}
        root=Path(system.config.get('observerLogRoot',system.workspace/'bin/demo/observer'))
        root.mkdir(parents=True,exist_ok=True)
        self.directory=tempfile.TemporaryDirectory(prefix='window-',dir=root)
        system.native_log_states=self.states
        for backend,cfg in system.config['backends'].items():
            try:
                if cfg.get('serverContainer'):
                    argv=['docker','logs','--follow','--timestamps','--since',dt.datetime.now(dt.timezone.utc).isoformat(),cfg['serverContainer']]
                elif cfg.get('serverResource'):
                    argv=[*system.runtime_command(backend,'0'),'logs','--follow','--timestamps','--since-time='+dt.datetime.now(dt.timezone.utc).isoformat(),
                          cfg['serverResource'],'-n',cfg.get('runtimeNamespace',system.config['systemNamespace'])]
                else:
                    self.states[backend]={'state':'External file' if cfg.get('serverLogFile') else 'Unknown','reason':'No native log command configured'}
                    continue
                path=Path(self.directory.name)/(backend+'.log');path.touch()
                cfg['serverLogFile']=str(path)
                worker=threading.Thread(target=self.follow,args=(backend,argv,path),daemon=True)
                worker.start();self.threads.append(worker)
            except Exception as error:self.states[backend]={'state':'Unknown','reason':str(error)}

    def follow(self,backend,argv,path):
        while not self.stop.is_set():
            try:
                child=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
                self.processes[backend]=child;self.states[backend]={'state':'Following','pid':child.pid,'source':argv}
                if self.stop.is_set():child.terminate();child.wait();return
                stream=path.open('ab',buffering=0)
                try:
                    for line in child.stdout:
                        stream.write(line)
                        if stream.tell()>1024*1024:
                            stream.close();os.replace(path,path.with_suffix('.previous'))
                            stream=path.open('ab',buffering=0)
                        if self.stop.is_set():break
                finally:stream.close()
                if self.stop.is_set() and child.poll() is None:child.terminate()
                code=child.wait()
                self.states[backend]={'state':'Unknown','reason':'Native log stream ended: '+str(code),'source':argv}
            except Exception as error:self.states[backend]={'state':'Unknown','reason':str(error)}
            self.stop.wait(1)

    def close(self):
        self.stop.set()
        for process in list(self.processes.values()):
            if process.poll() is None:
                process.terminate()
                try:process.wait(timeout=2)
                except subprocess.TimeoutExpired:process.kill();process.wait()
        for worker in self.threads:worker.join(timeout=2)
        self.directory.cleanup()


class EventLog:
    def __init__(self,window_only=False):self.sources={};self.window_only=window_only

    def read(self,path):
        if not path:return {'state':'Unknown','reason':'native event log source not configured'}
        path=Path(path)
        try:
            stat=path.stat();key=(stat.st_dev,stat.st_ino)
            state=self.sources.get(str(path))
            if state is not None and self.window_only and (state['key']!=key or stat.st_size<state['offset']):
                state.update(key=key,offset=0,pending=b'',skipFirst=False)
            if state is None or state['key']!=key or stat.st_size<state['offset']:
                start=max(0,stat.st_size-1024*1024)
                state={'key':key,'offset':start,'pending':b'','launchAccepted':0,'syncCompleted':0,'moduleLoads':0,'lastEvent':None,
                       'windowStart':time.time(),'baseline':(0,0) if self.window_only else None,'truncatedHistory':start>0,'parseErrors':0,'skipFirst':start>0,
                       'lastRequest':None,'lastResponse':None,'lastExecution':None,'lastCleanup':None}
                self.sources[str(path)]=state
            with path.open('rb') as stream:
                stream.seek(state['offset']);data=state['pending']+stream.read();state['offset']=stream.tell()
            lines=data.split(b'\n');state['pending']=lines.pop()
            if state.pop('skipFirst',False) and lines:lines=lines[1:]
            for line in lines:
                raw=line.decode(errors='replace');event=decode_event(raw)
                if not event:
                    if 'DEMO_SERVER_EVENT ' in raw:state['parseErrors']+=1
                    continue
                if not event.get('event'):continue
                if event.get('accepted') is True:
                    field={'native_launch':'launchAccepted','native_sync':'syncCompleted','module_load':'moduleLoads'}.get(event.get('event'))
                    if field:state[field]+=1
                state['lastEvent']=event
                field={'observation_request':'lastRequest','observation_response':'lastResponse'}.get(event.get('event'))
                if field:state[field]=event
                if server_category(event)=='execution':state['lastExecution']=event
                if server_category(event)=='cleanup':state['lastCleanup']=event
            if state['baseline'] is None:state['baseline']=(state['launchAccepted'],state['syncCompleted'])
            return {k:state[k] for k in ('launchAccepted','syncCompleted','moduleLoads','lastEvent','lastRequest','lastResponse','lastExecution','lastCleanup','windowStart','truncatedHistory','parseErrors')}|{
                'windowLaunchAccepted':state['launchAccepted']-state['baseline'][0],
                'windowSyncCompleted':state['syncCompleted']-state['baseline'][1],
                'state':'Unknown' if state['parseErrors'] else 'Observed','source':str(path),'reason':str(state['parseErrors'])+' malformed event lines' if state['parseErrors'] else '',
                'scope':'aggregate / unattributed; observation window since console attached' if self.window_only else 'aggregate log tail history (max 1MiB initial); window deltas since attach / rotation; per-task attribution Unknown'}
        except (OSError,ValueError) as error:return {'state':'Unknown','reason':str(error),'source':str(path)}
