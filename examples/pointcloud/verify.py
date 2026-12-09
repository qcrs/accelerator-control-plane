#!/usr/bin/env python3
"""Validate the new point-cloud application; own only the server started here."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import urllib.request

SOURCE = Path(__file__).resolve().parent


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--build', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True, help='new evidence directory')
    p.add_argument('--backend', choices=['cpu', 'mlu', 'corex'], required=True)
    p.add_argument('--runtime-artifacts', type=Path, help='fresh servers and CoreX client libraries from build-remote-validation.sh')
    p.add_argument('--remote-only', action='store_true')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int)
    p.add_argument('--mlu-root', type=Path, default=Path('/home/lvtong/mlu-remote-runtime'))
    p.add_argument('--corex-root', type=Path, default=Path('/home/lvtong/corex-remote-runtime'))
    a = p.parse_args()
    if a.remote_only and (a.backend == 'cpu' or not a.port):
        p.error('--remote-only requires an accelerator backend and --port')
    if a.backend != 'cpu' and not a.remote_only and not a.runtime_artifacts:
        p.error('owned-server validation requires --runtime-artifacts')
    a.build = a.build.resolve()
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out/'empty-server-modules').mkdir()
    (out/'map.csv').write_text('0,0,0\n4,0,0\n0,4,0\n0,0,4\n')
    (out/'queries.csv').write_text('0,0,1\n0,3,0\n0,0,7\n0,0,2\n')
    cases = [
        ('analytical', ['--map',str(out/'map.csv'),'--query-file',str(out/'queries.csv'),'--radius','1']),
        ('seed42', ['--points','1024','--queries','257','--seed','42','--radius','0.5']),
        ('seed97', ['--points','2048','--queries','513','--seed','97','--radius','1']),
        ('single-query', ['--points','17','--queries','1','--seed','3','--radius','0.25']),
    ]
    env = {k:v for k,v in os.environ.items()
           if k not in {'LD_PRELOAD','LD_LIBRARY_PATH'} and not k.startswith(('MLU_REMOTE_','COREX_REMOTE_'))}
    corex_sdk = Path(os.environ.get('COREX','/usr/local/corex-4.4.0'))
    mlu_sdk = Path(os.environ.get('NEUWARE_HOME','/usr/local/neuware'))
    results = []
    report = {'result':'FAIL','backend':a.backend,'cases':results,
              'scope':'CPU reference only' if a.backend == 'cpu' else
                      'independent processes, real TCP; client mount namespace hides /dev and both vendor SDKs; same physical host',
              'sources':{f.name:sha(f) for f in SOURCE.iterdir() if f.suffix in {'.h','.cu','.mlu','.cpp','.py','.sh'}}}
    server = None
    server_handles = []

    def execute(binary, label, args, child_env, isolated=False):
        command = [str(binary), *args, '--output', str(out/(label+'.csv'))]
        if isolated: command = ['bash',str(SOURCE/'isolated-client.sh'),*command]
        completed = subprocess.run(command,env=child_env,capture_output=True,text=True,timeout=60)
        (out/(label+'.stdout')).write_text(completed.stdout)
        (out/(label+'.stderr')).write_text(completed.stderr)
        metrics = dict(line.split('=',1) for line in completed.stdout.splitlines() if '=' in line)
        row = {'name':label,'command':command,'binarySha256':sha(binary),
               'returncode':completed.returncode,'metrics':metrics}
        results.append(row)
        if completed.returncode or metrics.get('RESULT') != 'PASS' or metrics.get('MISMATCH') != '0':
            raise RuntimeError(label+' failed: '+completed.stderr[-1800:])
        if a.backend != 'cpu' and metrics.get('KERNELS') != '3':
            raise RuntimeError(label+': missing three-kernel execution')
        if isolated and (metrics.get('CLIENT_ACCELERATOR_DEVICES') != 'HIDDEN' or
                         metrics.get('CLIENT_VENDOR_SDKS') != 'HIDDEN'):
            raise RuntimeError(label+': no client isolation evidence')
        if label.endswith('analytical') and [metrics[k] for k in ['CLEAR','WARNING','DANGER']] != ['1','1','2']:
            raise RuntimeError(label+': analytical result differs')
        print(label+'=PASS max_error='+metrics['MAX_ABS_ERROR'],flush=True)

    def observation(obs_port):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('http://127.0.0.1:'+str(obs_port)+'/v1/observation',timeout=3) as response:
            return json.loads(response.read(4096))

    try:
        if a.backend == 'cpu':
            for name,args in cases: execute(a.build/'pointcloud-cpu','cpu-'+name,args,env)
            bad = subprocess.run([str(a.build/'pointcloud-cpu'),'--radius','nan'],
                                 env=env,capture_output=True,text=True,timeout=5)
            (out/'invalid-radius.stderr').write_text(bad.stderr)
            if bad.returncode == 0 or 'RESULT=FAIL' not in bad.stderr:
                raise RuntimeError('nonfinite radius was accepted')
        else:
            sdk = mlu_sdk if a.backend == 'mlu' else corex_sdk
            native = a.build/('pointcloud-mlu' if a.backend == 'mlu' else 'pointcloud-corex-native')
            remote = a.build/('pointcloud-mlu' if a.backend == 'mlu' else 'pointcloud-corex-remote')
            if not a.remote_only:
                native_env = dict(env,LD_LIBRARY_PATH=str(sdk/'lib64'))
                for name,args in cases: execute(native,'native-'+name,args,native_env)
            data_port = a.port or port()
            obs_port = port()
            prefix = a.backend.upper()+'_REMOTE_'
            remote_env = dict(env,**{prefix+'HOST':a.host,prefix+'PORT':str(data_port)})
            if a.backend == 'mlu':
                remote_env['LD_LIBRARY_PATH'] = str(a.mlu_root/'build/shim')+':'+str(a.mlu_root/'build')
            else:
                remote_env['LD_LIBRARY_PATH'] = str(a.runtime_artifacts/'corex-lib' if a.runtime_artifacts else a.corex_root/'dist/lib')
            if not a.remote_only:
                server_binary = a.runtime_artifacts/(a.backend+'-server')
                report['serverSha256'] = sha(server_binary)
                report['endpoint'] = '127.0.0.1:'+str(data_port)
                server_env = dict(env,LD_LIBRARY_PATH=str(sdk/'lib64'),
                                  **{prefix+'BIND':'127.0.0.1',prefix+'PORT':str(data_port),
                                     prefix+'OBSERVATION_PORT':str(obs_port)})
                server_env['MLU_REMOTE_MODULE_DIR'] = str(out/'empty-server-modules')
                for channel in ['stdout','stderr']: server_handles.append((out/('server.'+channel)).open('w'))
                server = subprocess.Popen([str(server_binary)],cwd=out/'empty-server-modules',env=server_env,
                                          stdout=server_handles[0],stderr=server_handles[1])
                report['serverPid'] = server.pid
                deadline = time.monotonic()+20
                while time.monotonic() < deadline:
                    if server.poll() is not None: raise RuntimeError('server exited during startup')
                    text = (out/'server.stdout').read_text()+(out/'server.stderr').read_text()
                    if 'SERVER_READY' in text or '[server] listening' in text: break
                    time.sleep(.1)
                else: raise RuntimeError('server startup timed out')
                before = observation(obs_port)
                report['observationBefore'] = before
                if before.get('healthy') is not True or before.get('activeSessions') != 0 or before.get('cleanupErrors') != 0:
                    raise RuntimeError('owned server not healthy and session-free')
            for name,args in cases: execute(remote,'remote-'+name,args,remote_env,isolated=True)
            if server:
                deadline = time.monotonic()+10
                while time.monotonic() < deadline:
                    after = observation(obs_port)
                    report['observationAfter'] = after
                    if after.get('activeSessions') == 0: break
                    time.sleep(.1)
                if after.get('healthy') is not True or after.get('activeSessions') != 0 or after.get('cleanupErrors') != 0:
                    raise RuntimeError('server cleanup not confirmed')
                logs = (out/'server.stdout').read_text()+(out/'server.stderr').read_text()
                cleanup = 'SESSION_CLEANUP_EMPTY=YES' if a.backend == 'corex' else 'SESSION_CLEANUP_EMPTY'
                if logs.count(cleanup) < len(cases): raise RuntimeError('missing per-session cleanup logs')
                if a.backend == 'corex':
                    for kernel in ['pointcloud_exact_nearest','pointcloud_classify_clearance','pointcloud_summarize_clearance']:
                        if kernel not in logs: raise RuntimeError('server did not record '+kernel)
                report['serverCleanupConfirmed'] = True
        report['result'] = 'PASS'
    except Exception as error:
        report['error'] = str(error)
        print('POINTCLOUD_VALIDATION=FAIL '+str(error),flush=True)
    finally:
        if server is not None:
            if server.poll() is None:
                server.terminate()
                try: server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill(); server.wait(timeout=5)
                    report['result'] = 'FAIL'
                    report['shutdownError'] = 'owned server failed graceful shutdown'
            report['serverExitCode'] = server.returncode
        for handle in server_handles: handle.close()
        (out/'results.json').write_text(json.dumps(report,indent=2)+'\n')
    print('POINTCLOUD_VALIDATION='+report['result'],flush=True)
    raise SystemExit(0 if report['result'] == 'PASS' else 1)


if __name__ == '__main__':
    main()
