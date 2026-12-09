"""Unified bilingual CLI. No scheduler, ledger, Agent or web server."""
import argparse
import copy
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

from .system import ROOT, System, command, direct_row, endpoint_row, host_inspect, observe, platform_inspect
from .verification import load, verify_run, write


def globals_(p, defaults=False):
    local=ROOT/'bin/demo/config.local.json'
    values={"config":str(local if local.exists() else ROOT/"demo/config.example.json"),"context":None,"namespace":None,"lang":"both","out":None,"timeout":1800,"plain":False,"no_color":False}
    for name,value in values.items():
        kw={"default":value if defaults else argparse.SUPPRESS}
        if isinstance(value,bool):kw["action"]="store_true"
        elif name=="timeout":kw["type"]=int
        elif name=="lang":kw["choices"]=["both","zh","en"]
        p.add_argument("--"+name.replace("_","-"),**kw)


def parser():
    p=argparse.ArgumentParser(description=__doc__);globals_(p,True)
    subs=p.add_subparsers(dest="command")
    def sub(name):
        s=subs.add_parser(name);globals_(s);return s
    s=sub("preflight");s.add_argument("--mode",choices=["standalone","managed"],default="managed")
    s=sub('configure');s.add_argument('--out-config',type=Path,default=ROOT/'bin/demo/config.local.json');s.add_argument('--corex-port',type=int,default=61051);s.add_argument('--mlu-port',type=int,default=62051)
    s=sub("start");s.add_argument("--mode",choices=["standalone","managed"],default="managed");s.add_argument("--backend",choices=["corex","mlu"],default="mlu");s.add_argument("--compute-port",type=int);s.add_argument("--observation-port",type=int);s.add_argument('--confirm-device-free',action='store_true');s.add_argument('--server-name');s.add_argument('--out-config',type=Path)
    s=sub("inspect");s.add_argument("target",choices=["local","remote","platform","all"]);s.add_argument("--backend",choices=["corex","mlu","all"],default="all");s.add_argument("--source",choices=["platform","direct"],default="direct");s.add_argument("--observer-url")
    for name in ("monitor","observe"):
        s=sub(name);s.add_argument("target",nargs="?",choices=["corex","mlu","all"],default="all");s.add_argument("--source",choices=["platform","direct"],default="platform" if name=="monitor" else "direct");s.add_argument("--observer-url");s.add_argument("--once",action="store_true");s.add_argument("--follow",action="store_true");s.add_argument("--interval",type=float,default=3)
        s.add_argument('--log-file',type=Path);s.add_argument('--endpoint-name')
    s=sub('devices');s.add_argument('--source',choices=['platform','direct'],default='platform')
    s=sub("interactive");s.add_argument('--mode',choices=['managed','standalone'],default='managed')
    s=sub('client');s.add_argument('--mode',choices=['managed','standalone'],default='managed')
    sub('servers')
    s=sub("run");s.add_argument("experiment",choices=["api","transformer","image","kmeans"]);s.add_argument("--backend",choices=["corex","mlu","both"],required=True);s.add_argument("--mode",choices=["managed","standalone"],default="managed");s.add_argument("--size",choices=["smoke","medium","large"],default="smoke");s.add_argument("--endpoint");s.add_argument("--observer-url")
    s=sub("logs");s.add_argument("kind",choices=["workload","runtime","controller","file"]);s.add_argument("name",nargs="?");s.add_argument('--source',choices=['platform','direct'],default='platform');s.add_argument("--tail",type=int,default=100);s.add_argument("--follow",action="store_true");s.add_argument("--since");s.add_argument("--grep");s.add_argument("--level");s.add_argument("--raw",action="store_true");s.add_argument("--export",type=Path)
    s=sub("events");s.add_argument("name",nargs="?")
    s=sub("describe");s.add_argument("kind",choices=["workload","endpoint","pod","lease"]);s.add_argument("name")
    for name in ("verify","results"):
        s=sub(name);s.add_argument("run_id");s.add_argument("--export",type=Path)
    s=sub("build");s.add_argument("--export",action="store_true");s.add_argument("--import-k3s",action="store_true")
    s=sub("windows");s.add_argument("--session")
    s=sub("test");s.add_argument("scenario",choices=["scheduling","occupation","standalone","local","recovery","matrix","platform"]);s.add_argument("--backend",choices=["corex","mlu","both"],default="both");s.add_argument("--allow-disruption",action="store_true")
    s=sub("stop");s.add_argument("--cleanup-run");s.add_argument("--confirm",action="store_true");s.add_argument('--server',choices=['corex','mlu'])
    return p


def emit(args,value):
    text=json.dumps(value,ensure_ascii=False,indent=2)
    print(text,flush=True)
    if args.out:
        out=Path(args.out);out.mkdir(parents=True,exist_ok=True)
        (out/(args.command+"-"+dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".json")).write_text(text+"\n")


def logs(system,args):
    if args.level:raise ValueError("--level requires a structured level field; Runtime logs currently do not provide it. Use --grep.")
    if args.kind=='runtime' and args.source=='direct':
        cfg=system.config['backends'][args.name]
        if cfg.get('serverLogFile'):
            args=copy.copy(args);args.kind='file';args.name=cfg['serverLogFile'];return logs(system,args)
        if not cfg.get('serverContainer'):raise ValueError('Direct log source unavailable; configure serverLogFile or serverContainer; platform logs remain explicitly --source platform')
        argv=['docker','logs','--timestamps','--tail',str(args.tail)]
        if args.follow:argv.append('--follow')
        if args.since:argv += ['--since',args.since]
        argv.append(cfg['serverContainer'])
    elif args.kind=="file":
        argv=["tail","-n",str(args.tail)]
        if args.follow:argv.append("-F")
        argv.append(args.name)
    else:
        argv=["kubectl","--request-timeout=25s"]
        if system.context:argv += ["--context",system.context]
        ns=system.namespace
        if args.kind=="workload":
            w=system.get("acceleratorworkload",args.name,ns)
            ref=w.get("status",{}).get("podRef")
            if not ref:raise ValueError("任务 Pod 尚未创建 / Pod not created")
            pod=system.get("pod",ref["name"],ns)
            if pod["metadata"]["uid"]!=ref["uid"]:raise ValueError("Pod 已替换 / Pod replaced; UID mismatch")
            states=[v.get('state',{}) for v in pod.get('status',{}).get('containerStatuses',[]) if v['name']=='worker']
            if not states or 'waiting' in states[0]:raise ValueError("容器等待 / Container waiting: "+json.dumps(states))
            target=ref["name"];container=["-c","worker"]
        elif args.kind=="runtime":target=system.config["backends"][args.name]["serverResource"];ns=system.config["systemNamespace"];container=[]
        else:target="deployment/accelerator-manager";ns=system.config["systemNamespace"];container=["--all-pods=true"]
        argv += ["logs",target,"-n",ns,*container,"--timestamps","--tail="+str(args.tail)]
        if args.follow:argv.append("--follow")
        if args.since:argv.append("--since="+args.since)
    stream=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    handle=args.export.open("a") if args.export else None
    try:
        any_line=False
        for line in stream.stdout:
            any_line=True
            if handle:handle.write(line);handle.flush()
            if not args.grep or args.grep in line:print(line,end="",flush=True)
        code=stream.wait()
        if code:raise RuntimeError(f"日志通道不可用 / Log channel unavailable (exit={code}); raw output above")
        if not any_line:print("[INFO] 暂无日志 / No logs yet")
        if args.follow:print("[WAIT] 日志流结束 / Log EOF; refresh Pod identity before reconnecting")
    except KeyboardInterrupt:
        stream.terminate();stream.wait(timeout=10)
    finally:
        if handle:handle.close()


def main(argv=None):
    args=parser().parse_args(argv)
    if args.command is None:args.command='interactive';args.mode='managed'
    if args.no_color:os.environ["NO_COLOR"]="1"
    system=System(args.config,args.context,args.namespace)
    if args.command=="run":
        if args.mode=="managed" and args.endpoint:raise ValueError("Managed 由控制面选择地址 / Managed rejects --endpoint override")
        if args.backend=="both" and (args.endpoint or args.observer_url):raise ValueError("--backend both requires separate backend addresses in config")
        from .runner import Execution
        failures=[]
        for backend in (["corex","mlu"] if args.backend=="both" else [args.backend]):
            execution=None
            try:execution=Execution(system,args,backend);execution.run()
            except Exception as e:
                if execution:write(execution.folder/"failure.json",{"result":"FAIL","error":str(e)})
                print(f"[FAIL] {backend}: {e}",file=sys.stderr,flush=True);failures.append(str(e))
        return 1 if failures else 0
    if args.command=="inspect":
        result={}
        if args.target in {"local","all"}:result["local"]=host_inspect()
        if args.target in {"remote","all"}:
            result['remote']=[]
            for backend in (system.config['backends'] if args.backend=='all' else [args.backend]):
                if args.source=='platform':result['remote'].append(endpoint_row(system.endpoint(backend)))
                else:
                    url=args.observer_url or system.config['backends'][backend].get('observationURL')
                    if not url:raise ValueError(backend+': observationURL required')
                    result['remote'].append(direct_row(backend,observe(url)))
        if args.target in {"platform","all"}:result["platform"]=platform_inspect(system)
        emit(args,result)
    elif args.command in {"monitor","observe"}:
        if args.source=='direct' and args.target=='all' and (args.observer_url or args.log_file):raise ValueError('请指定一个后端 / Select one backend for an explicit observer URL or log file')
        if args.source=='direct' and args.endpoint_name:raise ValueError('--endpoint-name 需使用 --source platform / --endpoint-name requires platform source')
        if args.log_file:
            system.config['backends'][args.target]['serverLogFile']=str(args.log_file.resolve())
        if not args.once and not args.plain and sys.stdin.isatty() and sys.stdout.isatty():
            from .terminal import run_terminal
            run_terminal(system,args,'observer' if args.command=='observe' else 'monitor');return 0
        from .ui import monitor
        def callback(key):
            if args.command=='observe':
                backend=args.target if args.target!='all' else input('后端 / Backend [corex|mlu]: ').strip()
                prefix=['--config',args.config]
                main([*prefix,*(['logs','runtime',backend,'--source',args.source] if key=='l' else ['inspect','remote','--backend',backend,'--source',args.source])]);return
            target=input("任务名 / Workload name: ").strip()
            prefix=["--config",args.config,"--namespace",system.namespace]
            if system.context:prefix += ['--context',system.context]
            main([*prefix,*( ["logs","workload",target] if key=='l' else ["describe","workload",target] if key=='d' else ["events",target])])
        monitor(system,args,callback)
    elif args.command=='devices':
        from .ui import draw
        if args.source=='platform':rows=[endpoint_row(e) for e in system.get('acceleratorendpoints')['items']]
        else:rows=[dict(direct_row(b,observe(c['observationURL'])),backend=b) for b,c in system.config['backends'].items()]
        display=draw(rows,[],args)
        if display:
            from rich.console import Console
            Console().print(display)
        print(('型号/设备 ID 来自 Endpoint 注册；可用数来自新鲜平台观察 / Model and IDs: declared; available: fresh platform observation.' if args.source=='platform' else 'Direct 未读取平台账本；可用/预留 N/A / Direct has no platform ledger; Available/Reserved N/A.')+'\n按后端选择 / Select backend: --backend corex|mlu|both; Managed 由统一控制面分配 / Unified controller allocates.',flush=True)
    elif args.command in {'interactive','client'}:
        if not args.plain and sys.stdin.isatty() and sys.stdout.isatty():
            from .terminal import run_terminal
            run_terminal(system,args);return 0
        prefix=['--config',args.config,'--namespace',system.namespace,'--lang',args.lang]
        if system.context:prefix += ['--context',system.context]
        print("本地控制终端 / Client Terminal\ndevices: 统一设备列表 / Unified inventory\nuse corex|mlu|both: 选择后端 / Select backend\nrun api|transformer|image|kmeans: 使用所选后端 / Run on selection\nq: 退出 / Quit",flush=True)
        try:main([*prefix,'devices','--source','platform' if args.mode=='managed' else 'direct'])
        except Exception as e:print('[WAIT] 资源列表未知 / Inventory Unknown: '+str(e),flush=True)
        selected=None
        while True:
            try:line=input(f"demo[{selected or 'select backend'};{args.mode}]> ").strip()
            except EOFError:return 0
            if line in {'q','quit','exit'}:return 0
            if not line:continue
            try:
                tokens=shlex.split(line)
                if tokens[0]=='use':
                    if len(tokens)!=2 or tokens[1] not in {*system.config['backends'],'both'}:raise ValueError('use corex|mlu|both')
                    selected=tokens[1];print('[INFO] 已选后端 / Selected backend: '+selected,flush=True);continue
                if tokens[0]=='run':
                    if not any(t=='--backend' or t.startswith('--backend=') for t in tokens):
                        if not selected:raise ValueError('请先选择后端 / Select backend first: use corex|mlu|both')
                        tokens += ['--backend',selected]
                    if not any(t=='--mode' or t.startswith('--mode=') for t in tokens):tokens += ['--mode',args.mode]
                if tokens==['devices']:tokens += ['--source','platform' if args.mode=='managed' else 'direct']
                main([*prefix,*tokens])
            except (Exception,SystemExit) as e:print('[FAIL] '+str(e),flush=True)
    elif args.command=="logs":logs(system,args)
    elif args.command=="events":
        events=system.get('events',namespace=system.namespace)
        if args.name:
            w=system.get('acceleratorworkload',args.name,system.namespace);uid=w['metadata']['uid'];events['items']=[e for e in events['items'] if e.get('involvedObject',{}).get('uid')==uid]
        emit(args,events)
    elif args.command=="describe":
        resource={'workload':'acceleratorworkload','endpoint':'acceleratorendpoint','pod':'pod','lease':'acceleratorlease'}[args.kind]
        emit(args,system.get(resource,args.name,None if args.kind=='endpoint' else system.namespace))
    elif args.command in {"verify","results"}:
        root=Path(system.config['results']).resolve();folder=(root/args.run_id).resolve()
        if not folder.is_relative_to(root) or folder==root:raise ValueError('run ID escapes results directory')
        if args.command=='verify':emit(args,verify_run(folder))
        else:
            emit(args,{'runId':args.run_id,'files':[str(p.relative_to(folder)) for p in folder.rglob('*') if p.is_file()]})
        if args.export:shutil.copytree(folder,args.export/args.run_id,dirs_exist_ok=False)
    elif args.command=="windows":
        print('在普通终端分别打开 / Open in separate ordinary terminals:\n\n  客户端 / Client\n  ./demo.sh\n\n  持卡节点 / Accelerator node\n  ./demo.sh observe corex --observer-url http://127.0.0.1:<published-observation-port>\n\n无需终端复用器；节点和实际端口请查看 ./demo.sh servers / Use ./demo.sh servers for real nodes and ports.')
    elif args.command=='servers':
        from .system import server_inventory
        emit(args,server_inventory(system))
    elif args.command=='configure':
        from .lifecycle import configure
        emit(args,configure(system,args))
    elif args.command in {"preflight","start"}:
        from .lifecycle import preflight,start
        result=preflight(system,args.mode) if args.command=='preflight' else start(system,args)
        emit(args,result)
        if result.get('state')=='NOT READY':return 1
    elif args.command=="build":
        command(['bash',ROOT/'demo/build.sh',*(['--export'] if args.export else []),*(['--import-k3s'] if args.import_k3s else [])],timeout=3600)
    elif args.command=="test":
        from .scenarios import run
        return run(system,args)
    elif args.command=="stop":
        from .lifecycle import stop
        emit(args,stop(system,args))
    return 0


if __name__=='__main__':
    try:sys.exit(main())
    except KeyboardInterrupt:sys.exit(130)
    except Exception as e:print('[FAIL] 操作失败 / Operation failed: '+str(e),file=sys.stderr,flush=True);sys.exit(1)
