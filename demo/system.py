"""Read-only host, Kubernetes and existing Runtime Observation access."""
import datetime as dt
import glob
import json
import os
from pathlib import Path
import platform
import subprocess
import time
import copy
import urllib.request
import urllib.error

ROOT = Path(__file__).resolve().parents[1]


def command(argv, timeout=30, check=True, **kwargs):
    p = subprocess.run([str(v) for v in argv], text=True, capture_output=True, timeout=timeout, **kwargs)
    if check and p.returncode:
        raise RuntimeError(p.stderr.strip() or p.stdout.strip() or f"exit={p.returncode}: {argv[0]}")
    return p


class System:
    def __init__(self, config=None, context=None, namespace=None):
        self.config_path = Path(config or ROOT / "demo/config.example.json").resolve()
        self.config = json.loads(self.config_path.read_text())
        workspace = Path(os.environ.get('DEMO_WORKSPACE_ROOT', self.config.get('workspaceRoot', ROOT)))
        self.workspace = (self.config_path.parent/workspace).resolve() if not workspace.is_absolute() else workspace
        for name in ('results', 'build', 'references', 'deploymentEvidence'):
            if name in self.config:
                self.config[name] = str(self.path(self.config[name]))
        for cfg in self.config['backends'].values():
            if cfg.get('serverLogFile'):
                cfg['serverLogFile'] = str(self.path(cfg['serverLogFile']))
            if cfg.get('runtimeKubeconfig'):
                cfg['runtimeKubeconfig'] = str(self.path(cfg['runtimeKubeconfig']))
        self.context = context
        self.namespace = namespace or self.config["namespace"]

    def path(self, value):
        return (self.workspace/Path(value)).resolve()

    def result_location(self, folder):
        folder=Path(folder).resolve()
        root=Path(self.config['results']).resolve()
        host=self.config.get('hostResults')
        return host.rstrip('/')+'/'+str(folder.relative_to(root)) if host and folder.is_relative_to(root) else platform.node()+':'+str(folder)

    def portable_config(self,destination):
        value=copy.deepcopy(self.config)
        value['workspaceRoot']=os.path.relpath(self.workspace,Path(destination).resolve().parent)
        def relative(path):
            p=Path(path).resolve()
            return str(p.relative_to(self.workspace)) if p.is_relative_to(self.workspace) else str(p)
        for key in ('results','build','references','deploymentEvidence'):
            if key in value:value[key]=relative(value[key])
        for cfg in value['backends'].values():
            if cfg.get('serverLogFile'):cfg['serverLogFile']=relative(cfg['serverLogFile'])
            if cfg.get('runtimeKubeconfig'):cfg['runtimeKubeconfig']=relative(cfg['runtimeKubeconfig'])
        return value

    def kube(self, *args, obj=None, timeout=35):
        cmd = ["kubectl", "--request-timeout=25s"]
        if self.context:
            cmd += ["--context", self.context]
        return command([*cmd, *args], timeout=timeout, input=None if obj is None else json.dumps(obj)).stdout

    def get(self, resource, name=None, namespace=None):
        args = ["get", resource]
        if name:
            args.append(name)
        if namespace:
            args += ["-n", namespace]
        return json.loads(self.kube(*args, "-o", "json"))

    def endpoint(self, backend):
        return self.get("acceleratorendpoint", self.config["backends"][backend]["endpointName"])

    def logs(self, backend, since=None, tail=200):
        cfg=self.config['backends'][backend]
        args = ["logs", cfg["serverResource"], "-n", cfg.get('runtimeNamespace',self.config["systemNamespace"]), "--timestamps", "--tail="+str(tail)]
        if since:
            args += ["--since-time="+since]
        return self.runtime_kube(backend,*args)

    def runtime_command(self,backend,request_timeout='25s'):
        cfg=self.config['backends'][backend]
        if cfg.get('runtimeExternal') and not cfg.get('runtimeKubeconfig'):
            raise ValueError('External Runtime log access is not configured; provide its read-only kubeconfig. Application and Controller logs use the local platform.')
        argv=['kubectl','--request-timeout='+request_timeout]
        if cfg.get('runtimeKubeconfig'):argv+=['--kubeconfig',cfg['runtimeKubeconfig']]
        context=cfg.get('runtimeContext') if cfg.get('runtimeKubeconfig') else self.context
        if context:argv+=['--context',context]
        return argv

    def runtime_kube(self,backend,*args):
        return command([*self.runtime_command(backend),*args],timeout=35).stdout


def observe(url, source='client'):
    requested = time.time()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    attempts=[]
    for attempt in range(5):
        try:
            request=urllib.request.Request(url.rstrip("/") + ("" if url.endswith("/v1/observation") else "/v1/observation"),
                                           headers={'X-Accelerator-Observer':source})
            with opener.open(request, timeout=4) as response:
                data = json.load(response)
            break
        except urllib.error.HTTPError as error:
            # The existing protocol returns 503 while its bounded native
            # probe child is running. Preserve each response, then retry it.
            attempts.append({'at':time.time(),'httpStatus':error.code})
            if error.code!=503 or attempt==4:raise
            time.sleep(.1)
    if data.get("schemaVersion") != "v1" and data.get("schemaVersion") != 1:
        raise ValueError("unsupported observation schema")
    if not isinstance(data.get("activeSessions"), int) or not isinstance(data.get("cleanupErrors"), int) or not isinstance(data.get("healthy"), bool):
        raise ValueError("incomplete observation; resource state Unknown")
    return {"requestedAt": requested, "collectedAt": time.time(), "url": url, "source": "direct", "data": data,'attempts':attempts}


def observe_target(target, observer=None):
    """Keep an offline target visible without hiding other healthy services."""
    try:
        if not target.get('observationURL'):raise ValueError('observationURL is not configured')
        row = direct_row(target['backend'], (observer or observe)(target['observationURL']))
    except Exception as error:
        row = dict(backend=target['backend'], source='direct', health='Unknown', sessions='Unknown',
                   capacity='Unknown', reserved='N/A', available='N/A', reason=str(error))
    row.update(name=target['id'], address=target.get('computeEndpoint', 'Not configured'))
    return row


def fresh(endpoint, now=None):
    status = endpoint.get("status", {})
    try:
        at = dt.datetime.fromisoformat(status["observedAt"].replace("Z", "+00:00")).timestamp()
        age = (time.time() if now is None else now)-at
    except (KeyError, ValueError, TypeError):
        return False
    return 0 <= age <= 60 and status.get("observedGeneration") == endpoint["metadata"].get("generation") and status.get("confidence") == "Observed"


def endpoint_row(endpoint, now=None):
    status = endpoint.get("status", {})
    ok = fresh(endpoint, now)
    devices = endpoint['spec'].get('devices', [])
    return {"name": endpoint["metadata"]["name"], "health": status.get("health", "Unknown") if ok else "Unknown / STALE",
            "backend": endpoint['spec'].get('runtime', {}).get('driver', 'Unknown').removesuffix('-remote'),
            "capacity": len(devices), "deviceIDs": ', '.join(d['id'] for d in devices),
            "model": ', '.join(sorted({d.get('model', 'Unknown') for d in devices})), "deviceSource": "Endpoint spec / declared",
            "sessions": status.get("activeSessions", "Unknown") if ok else "Unknown", "reserved": status.get("reserved", 0) if ok else "Unknown",
            # Available/Reserved are omitempty integers in the existing CRD;
            # ActiveSessions is a pointer and an absent value remains Unknown.
            "available": status.get("available", 0 if status.get('health') else 'Unknown') if ok else "Unknown", "observedAt": status.get("observedAt", "Unknown"),
            "reason": status.get("reason", "Reason unconfirmed"), "observationSource":status.get('observationSource','Unknown'),
            "address": endpoint["spec"].get("address", "Unknown"), "source": "platform"}


def server_inventory(system, endpoints=None, topology=None):
    """Associate registered endpoints with real server Pods, Services and Nodes."""
    endpoints = endpoints if endpoints is not None else system.get('acceleratorendpoints')['items']
    namespace = system.config['systemNamespace']
    pods = topology['pods'] if topology is not None else system.get('pods', namespace=namespace)['items']
    services = {v['metadata']['name']: v for v in (topology['services'] if topology is not None else system.get('services', namespace=namespace)['items'])}
    nodes = {v['metadata']['name']: v for v in (topology['nodes'] if topology is not None else system.get('nodes')['items'])}
    rows = []
    for endpoint in endpoints:
        row = endpoint_row(endpoint)
        backend=row['backend'];cfg=system.config.get('backends',{}).get(backend,{})
        runtime_pods,runtime_services,runtime_nodes=pods,services,nodes
        if cfg.get('runtimeKubeconfig'):
            try:
                cache=getattr(system,'_external_runtime_inventory',{})
                key=(cfg['runtimeKubeconfig'],cfg.get('runtimeNamespace',namespace))
                if key not in cache or time.monotonic()-cache[key][0]>=30:
                    items=json.loads(system.runtime_kube(backend,'get','pods,services','-n',key[1],'-o','json'))['items']
                    remote_nodes=json.loads(system.runtime_kube(backend,'get','nodes','-o','json'))['items']
                    cache[key]=(time.monotonic(),items,remote_nodes)
                    system._external_runtime_inventory=cache
                _,items,remote_nodes=cache[key]
                runtime_pods=[v for v in items if v['kind']=='Pod']
                runtime_services={v['metadata']['name']:v for v in items if v['kind']=='Service'}
                runtime_nodes={v['metadata']['name']:v for v in remote_nodes}
            except Exception as error:
                runtime_pods=[];runtime_services={};runtime_nodes={}
                row['runtimeInventoryError']=str(error)
        host, port = endpoint['spec']['address'].rsplit(':', 1)
        name = cfg.get('serverResource','').split('/')[-1] if cfg.get('runtimeKubeconfig') else host.split('.')[0]
        selector = runtime_services.get(name, {}).get('spec', {}).get('selector', {})
        matches = [p for p in runtime_pods if p.get('status', {}).get('phase') == 'Running' and
                   (p['metadata']['name'] == name or selector and all(p['metadata'].get('labels', {}).get(k) == v for k, v in selector.items()))]
        node_names = sorted({p['spec']['nodeName'] for p in matches})
        addresses = [a['address'] for n in node_names for a in runtime_nodes.get(n,{}).get('status',{}).get('addresses', []) if a['type'] == 'InternalIP']
        row.update(node=', '.join(node_names) or 'Unknown', nodeIP=', '.join(addresses) or 'Unknown',
                   serverPods=[{'name': p['metadata']['name'], 'uid': p['metadata']['uid'], 'ip':p.get('status',{}).get('podIP')} for p in matches],
                   rpcPort=port, observationPort=endpoint['spec'].get('parameters', {}).get('observationPort', 'Unknown'),
                   identitySource='Kubernetes Pod/Service/Node API' if matches else 'No matching Kubernetes server Pod; external host identity unconfirmed')
        rows.append(row)
    return rows


def direct_row(backend, snapshot):
    data = snapshot["data"]
    if data.get('driver') != backend+'-remote':
        raise ValueError('observation belongs to a different backend: '+str(data.get('driver')))
    return {"name": backend, "backend": backend, "health": "Healthy" if data["healthy"] else "Unhealthy", "sessions": data["activeSessions"],
            "runtime": "busy" if data["activeSessions"] else "idle" if data["healthy"] else "unknown",
            "capacity": data.get("capacity", "Unknown"), "reserved": "N/A", "available": "N/A", "cleanupErrors": data["cleanupErrors"],
            "observedAt": dt.datetime.fromtimestamp(snapshot["collectedAt"], dt.timezone.utc).isoformat(), "source": "direct"}


def host_inspect():
    devices = sorted({p for pattern in ("/dev/iluvatar*", "/dev/cambricon*", "/dev/davinci*", "/dev/nvidia*", "/dev/cndrv*") for p in glob.glob(pattern)})
    result = {"host": platform.node(), "architecture": platform.machine(), "devices": devices, "scope": "current host only", "uid": os.getuid()}
    for backend, program in (("corex", "/usr/local/corex-4.4.0/bin/ixsmi"), ("mlu", "cnmon")):
        try:
            p = command([program], check=False, timeout=10)
            result[backend] = {"source": program, "exitCode": p.returncode, "output": p.stdout+p.stderr}
        except (OSError, subprocess.TimeoutExpired) as error:
            result[backend] = {"state": "Unknown", "reason": str(error)}
    result["remoteBindings"] = {key: os.environ[key] for key in ("LD_PRELOAD", "LD_LIBRARY_PATH", "COREX_REMOTE_HOST", "COREX_REMOTE_PORT", "MLU_REMOTE_HOST", "MLU_REMOTE_PORT") if key in os.environ}
    result['nativeProbes']={}
    native_env={k:v for k,v in os.environ.items() if k not in {'LD_PRELOAD','LD_LIBRARY_PATH'} and not k.startswith(('COREX_REMOTE_','MLU_REMOTE_'))}
    for backend in ('corex','mlu'):
        path=ROOT/'bin/demo/build'/('probe-'+backend)
        if path.exists():
            sdk=os.environ.get('COREX','/usr/local/corex-4.4.0') if backend=='corex' else os.environ.get('NEUWARE_HOME','/usr/local/neuware')
            probe=command([path],env=dict(native_env,LD_LIBRARY_PATH=sdk+'/lib64'),check=False,timeout=15)
            result['nativeProbes'][backend]={'exitCode':probe.returncode,'output':probe.stdout+probe.stderr,'bindings':'remote environment removed; native SDK path '+sdk+'/lib64'}
        else:result['nativeProbes'][backend]={'state':'Unknown','reason':'probe executable not built on this host'}
    return result


def physical_observation(backend):
    program=os.environ.get('COREX','/usr/local/corex-4.4.0')+'/bin/ixsmi' if backend=='corex' else 'cnmon'
    try:
        p=command([program],check=False,timeout=10)
        if p.returncode:return {'collectedAt':time.time(),'host':platform.node(),'source':program,'exitCode':p.returncode,'output':p.stdout+p.stderr,'state':'Unknown','reason':(p.stdout+p.stderr).strip()}
        return {'collectedAt':time.time(),'host':platform.node(),'source':program,'exitCode':p.returncode,'output':p.stdout+p.stderr,'summary':' '.join(line.strip() for line in p.stdout.splitlines() if 'MiB' in line)}
    except (OSError,subprocess.TimeoutExpired) as e:return {'collectedAt':time.time(),'host':platform.node(),'source':program,'state':'Unknown','reason':str(e)}


def platform_inspect(system):
    return {name: system.get(resource, namespace=namespace) for name, resource, namespace in (
        ("nodes", "nodes", None), ("providers", "acceleratorproviders", None), ("pools", "acceleratorpools", None),
        ("endpoints", "acceleratorendpoints", None), ("workloads", "acceleratorworkloads", system.namespace),
        ("leases", "acceleratorleases", system.namespace), ("pods", "pods", system.namespace), ("events", "events", system.namespace))}


def wait_for(description, function, timeout=240, interval=2):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        value = function()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError(description)
