"""Host launcher for the nonprivileged CLI image; no daemon or Docker socket in it."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .system import ROOT,System


def main(args=None):
    args=list(sys.argv[1:] if args is None else args)
    config=Path(os.environ.get('DEMO_CONFIG',ROOT/'bin/demo/config.local.json')).resolve()
    value=System(config).config
    results=Path(value['results']).resolve();results.mkdir(parents=True,exist_ok=True)
    import socket
    value['hostResults']=value.get('hostResults',socket.gethostname()+':'+str(results))
    value['hostConfig']=str(config)
    cli_config=str(config.relative_to(ROOT)) if config.is_relative_to(ROOT) else str(config)
    import shlex
    value['observerCommand']='./demo.sh --config '+shlex.quote(cli_config)+' observe all --source direct'
    value['results']='/results';value['workspaceRoot']='/opt/accelerator';value.pop('references',None)
    image=os.environ.get('DEMO_CLI_IMAGE',value['cliImage'])
    mounts=['--mount',f'type=bind,src={results},dst=/results']
    # Custom manifests are a read-only input contract, separate from results.
    inputs=Path(os.environ.get('DEMO_INPUTS',ROOT/'demo/jobs')).resolve()
    if inputs.is_dir():mounts+=['--mount',f'type=bind,src={inputs},dst=/inputs,readonly']
    for backend,cfg in value['backends'].items():
        cfg.pop('runtimeLogPid',None);cfg.pop('forwardPid',None)
        source=cfg.pop('serverLogFile',None)
        if source and Path(source).is_file():
            target='/run/demo-logs/'+backend+'.log'
            mounts+=['--mount',f'type=bind,src={Path(source).resolve()},dst={target},readonly'];cfg['serverLogFile']=target
    if '--log-file' in args:
        index=args.index('--log-file')+1;path=Path(args[index]).resolve()
        if not path.is_file():raise FileNotFoundError(path)
        mounts+=['--mount',f'type=bind,src={path},dst=/run/explicit-runtime.log,readonly'];args[index]='/run/explicit-runtime.log'
    credential=os.environ.get('KUBECONFIG')
    env=[]
    if credential:
        credential=Path(credential).resolve()
        mounts+=['--mount',f'type=bind,src={credential},dst=/run/kubeconfig,readonly'];env=['--env','KUBECONFIG=/run/kubeconfig']
    elif not ('observe' in args and '--source' not in args or '--source' in args and args[args.index('--source')+1]=='direct'):
        raise ValueError('请显式提供受限 kubeconfig / Set KUBECONFIG to a restricted, self-contained kubeconfig')
    with tempfile.TemporaryDirectory(prefix='accelerator-console-') as temp:
        path=Path(temp)/'config.json';path.write_text(json.dumps(value));path.chmod(0o644);Path(temp).chmod(0o755)
        term=os.environ.get('TERM','xterm-256color')
        if term=='dumb':term='xterm-256color'
        argv=['docker','run','--rm','--init','--detach','--network','host','--user',f'{os.getuid()}:{os.getgid()}',
              '--cap-drop=ALL','--security-opt=no-new-privileges','--env','TERM='+term,
              *mounts,*env,'--mount',f'type=bind,src={path},dst=/run/demo-config.json,readonly',
              '--entrypoint','/bin/sleep',image,'infinity']
        container=subprocess.check_output(argv,text=True).strip()
        print('终端会话容器 / Console container: '+container[:12],flush=True)
        try:
            result=subprocess.call(['docker','exec',*(['-it'] if sys.stdin.isatty() and sys.stdout.isatty() else ['-i']),container,
                                    '/opt/python/bin/python3','-m','demo.cli','--config','/run/demo-config.json',*args])
        finally:
            processes=subprocess.check_output(['docker','top',container,'-eo','pid,args'],text=True)
            active=[line for line in processes.splitlines() if ' demo.cli ' in line and any(action in line for action in (' run ',' test ',' resume '))]
            if active:
                print('后台验收仍在运行；会话容器已保留 / Background validation continues; console container retained: '+container[:12],flush=True)
                print('再次打开 / Reopen: docker exec -it '+container[:12]+' /opt/python/bin/python3 -m demo.cli --config /run/demo-config.json',flush=True)
                print('结束后停止 / Stop after completion: docker stop '+container[:12],flush=True)
            else:subprocess.run(['docker','stop','--time=5',container],stdout=subprocess.DEVNULL,check=True)
        return result


if __name__=='__main__':
    try:sys.exit(main())
    except (OSError,ValueError) as error:print('[FAIL] '+str(error),file=sys.stderr);sys.exit(1)
