"""Two ordinary PTYs, one explicit submission, real MLU computation/results."""
import fcntl
import os
from pathlib import Path
import pty
import re
import select
import struct
import subprocess
import termios
import time

from demo.system import System
from demo.verification import load,verify_run,write

out=Path('docs/evidence/console-usability-20261209');s=System('bin/demo/config.unified.json')
buffers={};sessions={};logs={}
def workloads():return s.get('acceleratorworkloads',namespace=s.namespace)['items']
before={w['metadata']['uid'] for w in workloads()}
def pump(seconds=.2):
 deadline=time.monotonic()+seconds
 while time.monotonic()<deadline:
  for name,(master,process) in sessions.items():
   if select.select([master],[],[],.02)[0]:
    try:data=os.read(master,262144)
    except OSError:continue
    logs[name].write(data);logs[name].flush();buffers[name]+=data.decode(errors='replace')
def plain(name):return re.sub(r'\x1b\[[0-9;?]*[A-Za-z]','',buffers[name]).replace('\r','')
def wait(label,test,timeout=120):
 deadline=time.monotonic()+timeout
 while time.monotonic()<deadline:
  pump(.2)
  if test():return
 raise TimeoutError(label)
def key(name,value):os.write(sessions[name][0],value);pump(.3)
def capture(label):
 for name in sessions:(out/(label+'-'+name+'.txt')).write_text(plain(name)[-22000:])
try:
 for name,args in [('client',[]),('server',['server'])]:
  master,slave=pty.openpty();fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',42,132,0,0))
  process=subprocess.Popen(['./start-demo.sh',*args],stdin=slave,stdout=slave,stderr=slave,start_new_session=True,env=dict(os.environ,DEMO_CONFIG='bin/demo/config.unified.json',TERM='xterm-256color'))
  os.close(slave);sessions[name]=(master,process);buffers[name]='';logs[name]=(out/(name+'.ansi')).open('wb')
 wait('both shared workbenches ready',lambda:all('共享工作台' in plain(n) and '控制面 正常' in plain(n) for n in sessions),30)
 capture('idle')
 # Application-mode arrow sequences from ordinary terminal emulators.
 key('client',b'\x1bOC');key('client',b'\x1bOB')
 key('client',b'\r'*8)
 wait('real scale confirmation',lambda:'确认运行' in plain('client') and '真实批次：8' in plain('client'),10)
 assert {w['metadata']['uid'] for w in workloads()}==before
 capture('confirm-no-submission')
 key('client',b'\x1b');key('client',b'\r');key('client',b'y')
 new=[]
 def created():
  global new
  new=[w for w in workloads() if w['metadata']['uid'] not in before]
  return bool(new)
 wait('single actual workload created',created,30);assert len(new)==1,new
 w=new[0];name=w['metadata']['name'];uid=w['metadata']['uid']
 assert w['spec']['accelerator']['vendor']=='cambricon'
 write(out/'created-workload.json',w)
 wait('same actual run visible in both workbenches',lambda:all(name in plain(n) for n in sessions),30)
 wait('actual worker runs',lambda:s.get('acceleratorworkload',name,s.namespace)['status']['phase']=='Running',45)
 pump(4);capture('shared-running')
 assert all('DEMO_SERVER_EVENT {' not in plain(n) and 'G6A_CUDA_MALLOC' not in plain(n) for n in sessions)
 folder=Path(s.config['results'])/name
 wait('actual independent numerical result',lambda:(folder/'summary.json').is_file(),180)
 result=load(folder/'summary.json');assert result['result']=='PASS',result
 verify_run(folder)
 wait('both workbenches show numerical PASS',lambda:all('PASS' in plain(n) and name in plain(n) for n in sessions),30)
 capture('shared-completed')
 assert len([w for w in workloads() if w['metadata']['uid'] not in before])==1
 write(out/'shared-console-summary.json',dict(result='PASS',runId=name,uid=uid,at=time.time(),output=s.result_location(folder),assertions=['same default workbench in client/server entry','application arrow keys work','eight Enter presses create no workload','scale/batches visible before confirmation','only Y submits','one actual MLU Transformer Demo workload','both ordinary PTYs follow identical UID','home has no raw Runtime logs','independent numerical PASS and own release','both workbenches display actual result']))
 print('PASS: two shared workbenches; one confirmed real run; '+name,flush=True)
finally:
 for name in sessions:
  try:key(name,b'q')
  except OSError:pass
 for name,(master,process) in sessions.items():
  try:code=process.wait(timeout=12)
  except subprocess.TimeoutExpired:code=None
  logs[name].close();os.close(master)
  print(name+' exit='+str(code),flush=True)
