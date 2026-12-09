#!/usr/bin/env python3
"""Run new image/operator programs against native and independent remote servers."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time
import urllib.request
from render import render

SOURCE=Path(__file__).resolve().parent
ISOLATOR=SOURCE.parent/'pointcloud/isolated-client.sh'


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));return s.getsockname()[1]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--backend',choices=['cpu','mlu','corex','both'],required=True)
    p.add_argument('--level',choices=['smoke','medium','large'],default='large')
    p.add_argument('--build',type=Path,required=True)
    p.add_argument('--runtime-artifacts',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True,help='new results directory')
    p.add_argument('--mlu-root',type=Path,default=Path('/home/lvtong/mlu-remote-runtime'))
    a=p.parse_args();a.build=a.build.resolve();a.runtime_artifacts=a.runtime_artifacts.resolve()
    out=a.out.resolve();out.mkdir(parents=True,exist_ok=False)
    profiles=['smoke','medium','large'][:['smoke','medium','large'].index(a.level)+1]
    cases=[]
    for profile in profiles:
        cases.extend([('image-'+profile,'image',['--size',str({'smoke':64,'medium':512,'large':1024}[profile])]),
                      ('operators-'+profile,'operators',['--profile',profile])])
    env={k:v for k,v in os.environ.items() if k not in {'LD_LIBRARY_PATH','LD_PRELOAD'} and not k.startswith(('MLU_REMOTE_','COREX_REMOTE_'))}
    sdks={'mlu':Path(os.environ.get('NEUWARE_HOME','/usr/local/neuware')),'corex':Path(os.environ.get('COREX','/usr/local/corex-4.4.0'))}
    report={'result':'FAIL','scope':'same physical ARM host; independent TCP; remote client /dev and vendor SDKs hidden; no k3s validation',
            'sources':{f.name:sha(f) for f in SOURCE.iterdir() if f.suffix in {'.h','.cpp','.cu','.mlu','.py'}},'backends':{}}

    def save(): (out/'results.json').write_text(json.dumps(report,indent=2)+'\n')

    def execute(backend,mode,name,app,args,child_env,record):
        folder=out/backend/(mode+'-'+name);folder.mkdir(parents=True)
        binary=a.build/(app+'-cpu' if backend=='cpu' else app+'-mlu' if backend=='mlu' else app+'-corex-'+mode)
        command=[str(binary),*args,'--out',str(folder)]
        if mode=='remote':command=['bash',str(ISOLATOR),*command]
        row={'name':name,'mode':mode,'command':command,'binarySha256':sha(binary),'result':'FAIL'}
        record['cases'].append(row);save()
        print('START '+backend+' '+mode+' '+name,flush=True)
        with (folder/'stdout.log').open('w') as stdout,(folder/'stderr.log').open('w') as stderr:
            child=subprocess.Popen(command,env=child_env,stdout=stdout,stderr=stderr,start_new_session=True)
            try:child.wait(timeout=300)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=5)
                raise RuntimeError(backend+' '+mode+' '+name+' timed out')
        row['returncode']=child.returncode
        if child.returncode:raise RuntimeError(backend+' '+mode+' '+name+' failed; '+(folder/'stderr.log').read_text()[-1500:])
        metrics=json.loads((folder/'metrics.json').read_text());row['metrics']=metrics
        if metrics['result']!='PASS' or metrics['mismatch']!=0:raise RuntimeError('numeric check failed '+str(folder))
        if backend!='cpu' and metrics['kernelLaunches']!=(6 if app=='image' else 12):raise RuntimeError('missing device execution')
        if mode=='remote':
            text=(folder/'stdout.log').read_text()
            if 'CLIENT_ACCELERATOR_DEVICES=HIDDEN' not in text or 'CLIENT_VENDOR_SDKS=HIDDEN' not in text:raise RuntimeError('missing client isolation')
        render(folder)
        row['result']='PASS';save()
        print('PASS '+backend+' '+mode+' '+name+' elements='+str(metrics['checkedElements'])+' max_error='+str(metrics['maxAbsError']),flush=True)

    def observe(port):
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('http://127.0.0.1:'+str(port)+'/v1/observation',timeout=3) as response:return json.loads(response.read(4096))

    backends=['corex','mlu'] if a.backend=='both' else [a.backend]
    for backend in backends:
        record={'result':'FAIL','cases':[]};report['backends'][backend]=record
        server=None;handles=[]
        try:
            if backend=='cpu':
                for name,app,args in cases:execute(backend,'reference',name,app,args,env,record)
            else:
                native_env=dict(env,LD_LIBRARY_PATH=str(sdks[backend]/'lib64'))
                for name,app,args in cases:execute(backend,'native',name,app,args,native_env,record)
                port=free_port();obs_port=free_port();prefix=backend.upper()+'_REMOTE_'
                server_path=a.runtime_artifacts/(backend+'-server')
                record['serverSha256']=sha(server_path)
                record['serverContainsApplicationKernels']=any(name in server_path.read_bytes() for name in [b'image_gaussian_difference',b'op_attention_scores'])
                if record['serverContainsApplicationKernels']:raise RuntimeError('server unexpectedly contains application kernels')
                empty=out/backend/'empty-server-modules';empty.mkdir()
                server_env=dict(env,LD_LIBRARY_PATH=str(sdks[backend]/'lib64'),
                                **{prefix+'BIND':'127.0.0.1',prefix+'PORT':str(port),prefix+'OBSERVATION_PORT':str(obs_port)})
                server_env['MLU_REMOTE_MODULE_DIR']=str(empty)
                for channel in ['stdout','stderr']:handles.append((out/backend/('server.'+channel)).open('w'))
                server=subprocess.Popen([str(server_path)],cwd=empty,env=server_env,stdout=handles[0],stderr=handles[1],start_new_session=True)
                record['serverPid']=server.pid;record['endpoint']='127.0.0.1:'+str(port)
                deadline=time.monotonic()+20
                while time.monotonic()<deadline:
                    if server.poll() is not None:raise RuntimeError('owned server exited on startup')
                    text=(out/backend/'server.stdout').read_text()+(out/backend/'server.stderr').read_text()
                    if 'SERVER_READY' in text or '[server] listening' in text:break
                    time.sleep(.1)
                else:raise RuntimeError('server startup timeout')
                before=observe(obs_port);record['observationBefore']=before
                if not before['healthy'] or before['activeSessions'] or before['cleanupErrors']:raise RuntimeError('owned server is not idle and healthy')
                remote_env=dict(env,**{prefix+'HOST':'127.0.0.1',prefix+'PORT':str(port)})
                remote_env['LD_LIBRARY_PATH']=str(a.mlu_root/'build/shim')+':'+str(a.mlu_root/'build') if backend=='mlu' else str(a.runtime_artifacts/'corex-lib')
                for name,app,args in cases:execute(backend,'remote',name,app,args,remote_env,record)
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    after=observe(obs_port);record['observationAfter']=after
                    if after['activeSessions']==0:break
                    time.sleep(.1)
                if not after['healthy'] or after['activeSessions'] or after['cleanupErrors']:raise RuntimeError('cleanup not confirmed')
                text=(out/backend/'server.stdout').read_text()+(out/backend/'server.stderr').read_text()
                marker='SESSION_CLEANUP_EMPTY=YES' if backend=='corex' else 'SESSION_CLEANUP_EMPTY'
                if text.count(marker)<len(cases):raise RuntimeError('missing session cleanup logs')
                record['cleanupConfirmed']=True
            record['result']='PASS'
        except Exception as error:
            record['error']=str(error);print('BACKEND_FAIL '+backend+' '+str(error),flush=True)
        finally:
            if server is not None:
                if server.poll() is None:
                    server.terminate()
                    try:server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(server.pid,signal.SIGKILL);server.wait(timeout=5)
                        record['result']='FAIL';record['shutdownError']='owned server failed shutdown'
                record['serverExitCode']=server.returncode
            for handle in handles:handle.close()
            save()
    report['result']='PASS' if all(b['result']=='PASS' for b in report['backends'].values()) else 'FAIL';save()
    print('COMPUTE_SUITE='+report['result'],flush=True)
    raise SystemExit(0 if report['result']=='PASS' else 1)


if __name__=='__main__':main()
