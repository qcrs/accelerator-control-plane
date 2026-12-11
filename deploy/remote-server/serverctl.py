#!/usr/bin/env python3
"""Control one native Runtime on a prepared accelerator server."""
import argparse
import ctypes
import glob
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import urllib.request


def read_config(path):
    cfg=json.loads(Path(path).read_text())
    if cfg.get('role')!='runtime-server' or cfg.get('backend') not in {'corex','mlu'}:raise ValueError('Not a Runtime server configuration')
    return cfg


def environment(cfg):
    root=Path(cfg['root']);sdk=Path(cfg['sdkRoot'])
    env=dict(os.environ)
    for key in list(env):
        if key.startswith(('COREX_REMOTE_','MLU_REMOTE_')) or key in {'LD_PRELOAD','CUDA_INJECTION64_PATH'}:env.pop(key)
    env.update(PATH=str(sdk/'bin')+':'+str(root/'tools/bin')+':'+env.get('PATH',''),
               LD_LIBRARY_PATH=str(sdk/'lib64')+':'+str(sdk/'lib')+':'+str(root/'tools/lib'),
               DOCKER_HOST='unix://'+cfg['dockerSocket'],ACCELERATOR_PLATFORM_ROOT=str(root),
               COREX=cfg['sdkRoot'] if cfg['backend']=='corex' else '/usr/local/corex',
               NEUWARE_HOME=cfg['sdkRoot'] if cfg['backend']=='mlu' else '/usr/local/neuware',
               OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='2')
    return env


def run(cfg,args,**kwargs):
    return subprocess.run(list(map(str,args)),env=environment(cfg),text=True,**kwargs)


def device_nodes(cfg):
    return sorted({path for pattern in cfg['deviceGlobs'] for path in glob.glob(pattern)
                   if stat.S_ISCHR(os.stat(path).st_mode)})


def probe(cfg):
    nodes=device_nodes(cfg)
    result=dict(backend=cfg['backend'],hostname=socket.gethostname(),deviceNodes=nodes,
                state='WAITING_FOR_DEVICE',nativeComputationValidated=False,library=cfg['nativeLibrary'])
    try:library=ctypes.CDLL(cfg['nativeLibrary']);result['libraryLoad']='PASS'
    except OSError as error:result.update(libraryLoad='FAIL',error=str(error));return result
    if not nodes:return result
    init=library.cuInit if cfg['backend']=='corex' else library.cnInit
    count_fn=library.cuDeviceGetCount if cfg['backend']=='corex' else library.cnDeviceGetCount
    init.argtypes=[ctypes.c_uint];init.restype=ctypes.c_int
    count_fn.argtypes=[ctypes.POINTER(ctypes.c_int)];count_fn.restype=ctypes.c_int
    rc=init(0);count=ctypes.c_int();result['nativeInitRC']=rc
    if rc==0:result.update(deviceCountRC=count_fn(ctypes.byref(count)),deviceCount=count.value)
    if rc==0 and result.get('deviceCountRC')==0 and count.value>0:result['state']='DEVICE_READY'
    else:result['state']='DRIVER_OR_DEVICE_NOT_READY'
    return result


def status(cfg):
    result=probe(cfg)
    result['kernel']=os.uname().release
    result['docker']=run(cfg,['docker','info','--format','{{.ServerVersion}}'],capture_output=True).stdout.strip() or 'Unavailable'
    result['driverDKMS']=run(cfg,['dkms','status','-m',cfg['driverPackage'],'-v',cfg['driverVersion']],capture_output=True).stdout.strip()
    try:
        with urllib.request.urlopen('http://127.0.0.1:'+str(cfg['observationPort'])+'/v1/observation',timeout=3) as response:
            result['runtimeObservation']=json.load(response)
    except Exception as error:result['runtimeObservation']=dict(state='Not serving',reason=str(error))
    return result


def foreground(cfg):
    ready=probe(cfg)
    if ready['state']!='DEVICE_READY':raise ValueError(json.dumps(ready))
    info=run(cfg,['docker','image','inspect',cfg['serverImage']],capture_output=True,check=True)
    if json.loads(info.stdout)[0]['Id']!=cfg['serverImageID']:raise ValueError('Runtime image identity changed')
    args=['docker','run','--rm','--name',cfg['containerName'],'--network','host','--cap-drop=ALL',
          '--security-opt=no-new-privileges','--ulimit','memlock=-1:-1',
          '--mount','type=bind,src='+cfg['sdkRoot']+',dst='+cfg['sdkRoot']+',readonly']
    for path in ready['deviceNodes']:args+=['--device',path+':'+path]
    prefix='COREX' if cfg['backend']=='corex' else 'MLU'
    for key,value in {prefix+'_REMOTE_BIND':cfg['bindAddress'],prefix+'_REMOTE_PORT':cfg['computePort'],
                      prefix+'_REMOTE_OBSERVATION_PORT':cfg['observationPort'],
                      'LD_LIBRARY_PATH':cfg['sdkRoot']+'/lib64:'+cfg['sdkRoot']+'/lib:/opt/runtime/lib'}.items():args+=['--env',key+'='+str(value)]
    args.append(cfg['serverImage']);os.execvpe('docker',args,environment(cfg))


def build_driver(cfg):
    if os.geteuid()!=0:raise ValueError('Run driver preparation with sudo inside this VM')
    if socket.gethostname()!=cfg['expectedHostname']:raise ValueError('Driver preparation belongs to a different guest')
    root=Path(cfg['root']);evidence=root/'evidence';evidence.mkdir(exist_ok=True)
    kernel=os.uname().release;name=cfg['driverPackage'];version=cfg['driverVersion']
    commands=[['dkms','add','-m',name,'-v',version]] if not Path('/var/lib/dkms',name,version,'source').exists() else []
    commands += [['dkms','build','-m',name,'-v',version,'-k',kernel],['dkms','install','-m',name,'-v',version,'-k',kernel]]
    value=dict(kernel=kernel,package=name,version=version,commands=commands,result='PASS')
    with (evidence/'driver-build.log').open('w') as log:
        for args in commands:
            p=run(cfg,args,stdout=log,stderr=subprocess.STDOUT)
            if p.returncode:value.update(result='FAIL',exitCode=p.returncode,failedCommand=args);break
    if value['result']=='PASS':
        module=run(cfg,['modinfo','-k',kernel,'-F','vermagic',cfg['driverModule']],capture_output=True)
        value['vermagic']=module.stdout.strip()
        if module.returncode or not module.stdout.startswith(kernel+' '):value.update(result='FAIL',error='Module does not match guest kernel')
    (evidence/'driver-build.json').write_text(json.dumps(value,indent=2)+'\n')
    print(json.dumps(value),flush=True)
    return 0 if value['result']=='PASS' else 1


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',default=os.environ.get('ACCELERATOR_SERVER_CONFIG','/opt/accelerator-server/server.json'))
    p.add_argument('action',choices=['status','check-device','foreground','start','stop','logs','build-driver','activate-driver','build-algorithms','console'])
    args=p.parse_args();cfg=read_config(args.config);root=Path(cfg['root'])
    if args.action=='status':print(json.dumps(status(cfg),indent=2));return 0
    if args.action=='check-device':
        value=probe(cfg);print(json.dumps(value));return 0 if value['state']=='DEVICE_READY' else 1
    if args.action=='foreground':foreground(cfg)
    elif args.action=='build-driver':return build_driver(cfg)
    elif args.action=='activate-driver':
        if build_driver(cfg):return 1
        run(cfg,['modprobe',cfg['driverModule']],check=False)
        subprocess.run(['systemctl','start','accelerator-runtime.service'],check=True)
        print(json.dumps(status(cfg),indent=2))
    elif args.action in {'start','stop'}:return subprocess.call(['sudo','systemctl',args.action,'accelerator-runtime.service'])
    elif args.action=='logs':return subprocess.call(['journalctl','-u','accelerator-runtime.service','-n','100','--no-pager'])
    elif args.action=='build-algorithms':
        return run(cfg,['python3',root/'source/examples/compute-suite/build.py','--out',root/'algorithms/build',
                        '--backends','cpu',cfg['backend'],'--apps','image','operators','transformer','kmeans','hold',
                        '--corex-lib',root/'clients/corex/lib']).returncode
    elif args.action=='console':
        os.chdir(root/'source')
        argv=[str(root/'source/bin/demo/venv/bin/python'),'-m','demo.cli','--config',str(root/'config.server.json'),
              '--lang','zh','observe',cfg['backend'],'--source','direct']
        os.execvpe(argv[0],argv,environment(cfg))
    return 0


if __name__=='__main__':
    try:sys.exit(main())
    except Exception as error:print(str(error),file=sys.stderr);sys.exit(1)
