"""Two execution paths; Managed delegates all allocation to AcceleratorWorkload."""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import uuid

from .system import ROOT, command, fresh, host_inspect, observe, wait_for
from .deployment import split_address
from .verification import load, sha, verify_numerical, verify_run, write
from .event_log import append_event


def claim_snapshot(system, endpoint):
    claims = system.get("leases", namespace=system.config["systemNamespace"])
    claims["items"] = [item for item in claims["items"] if item["metadata"].get("annotations", {}).get("accelerator.qcrs.io/endpoint") == endpoint]
    return claims


def runtime_env(backend, address):
    host, port = split_address(address)
    prefix = backend.upper()+"_REMOTE_"
    path = "/opt/"+backend+"-remote/lib"
    env = {prefix+"HOST": host, prefix+"PORT": str(port), "LD_LIBRARY_PATH": path+":"+path+"/shim:"+path+"/driver-shim"}
    if backend == "mlu":
        env["LD_PRELOAD"] = path+"/shim/libcnrt.so:"+path+"/driver-shim/libcndrv.so"
    return env


def workload(system, backend, app, size, name, pvc):
    config = system.config["backends"][backend]
    result = {"apiVersion": "accelerator.qcrs.io/v1alpha1", "kind": "AcceleratorWorkload",
            "metadata": {"name": name, "namespace": system.namespace, "labels": {"accelerator.qcrs.io/demo-run": name}},
            "spec": {"accelerator": {"deviceType": "GPU" if backend == "corex" else "NPU", "vendor": "iluvatar" if backend == "corex" else "cambricon", "count": 1, "containerName": "worker"},
                     "placement": {"mode": "Auto", "order": ["Local", "Remote"], "reservationTTL": "30m"},
                     "podTemplate": {"metadata": {"labels": {"accelerator.qcrs.io/demo-run": name}}, "spec": {
                         "restartPolicy": "Never", "automountServiceAccountToken": False, "activeDeadlineSeconds": 3600,
                         "securityContext": {"fsGroup": 65532}, "volumes": [{"name": "results", "persistentVolumeClaim": {"claimName": pvc}}],
                         "containers": [{"name": "worker", "image": config["image"], "imagePullPolicy": "Never",
                             "command": ["/opt/python/bin/python3", "/opt/demo/container_entry.py", app, backend, size, "/results"],
                             "env": [{"name": "DEMO_RUN_ID", "value": name}], "volumeMounts": [{"name": "results", "mountPath": "/results"}],
                             "securityContext": {"runAsNonRoot": True, "runAsUser": 65532, "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
                             "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"memory": "4Gi"}}}]}}}}
    if config.get('poolSelector'):
        result['spec']['placement']['poolSelector'] = config['poolSelector']
    return result


class Execution:
    def __init__(self, system, args, backend):
        self.system, self.args, self.backend = system, args, backend
        self.config = dict(system.config["backends"][backend])
        self.is_job = getattr(args, 'verification', 'isolated') == 'job'
        self.resuming = getattr(args, 'resume', None)
        self.id = self.resuming or self.config.get('sourceRunId') or getattr(args,'run_id',None) or "demo-"+dt.datetime.now(dt.timezone.utc).strftime("%m%d%H%M%S")+"-"+backend+"-"+uuid.uuid4().hex[:6]
        self.folder = Path(args.out or system.config["results"]).resolve() / self.id
        self.artifacts = self.folder / "artifacts"
        previous=load(self.folder/'request.json') if (self.folder/'request.json').is_file() else {}
        prepared=previous.get('demoManaged') is True and previous.get('runId')==self.id and previous.get('backend')==backend and previous.get('experiment')==args.experiment
        if self.folder.exists() and not self.resuming and (not prepared or (self.folder/'completed.json').exists() or (self.folder/'platform/submitted.json').exists()):
            raise ValueError('Run ID already exists or belongs to another task')
        self.folder.mkdir(parents=True, exist_ok=bool(self.resuming or prepared))
        for name in ("execution", "platform", "artifacts"):
            (self.folder / name).mkdir(exist_ok=True)
        request=previous
        self.started = request.get('startedAt', dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"))
        self.stop = threading.Event()
        self.active = None
        self.errors = []
        self.url = args.observer_url or self.config.get("observationURL")
        if not self.url and not self.is_job:
            raise ValueError("explicit --observer-url or backend observationURL required")
        self.reference = Path(system.config.get("references", ROOT / "bin/demo/references")) / (args.experiment+"-"+args.size)
        from .profiles import plan,PROFILES
        requested=plan(args.experiment,args.size,backend)
        computation=dict(PROFILES.get(args.experiment,{}).get(requested['profile'],{}),**requested)
        if self.resuming and request.get('computation'):computation=request['computation']
        self.computation=computation
        from .retention import process_identity
        write(self.folder/'request.json', dict(request,runId=self.id, startedAt=self.started, experiment=args.experiment,
              backend=backend, profile=args.size, mode=args.mode, verification='job' if self.is_job else 'isolated',
              namespace=system.namespace,demoManaged=True,process=process_identity(),image=self.config['image'],
              scenario=getattr(args,'scenario_group',None) or request.get('scenario'),
              sourceCompilation=request.get('sourceCompilation','Prebuilt API probes' if args.experiment=='api' else 'Reused (--reuse-image)'),
              output=system.result_location(self.folder), computation=computation,containerOutput='/results',export='Pending export' if args.mode=='managed' else 'bind mount'))
        print(f'[INFO] 运行标识 / Run ID: {self.id}; 执行模式 / Execution Mode: {args.mode}\n日志 / Logs: ./demo.sh logs file {self.folder}/stdout.log --follow',flush=True)
        self.step('task_prepared',image=self.config['image'],backend=backend,application=args.experiment,
                  profile=args.size,mode=args.mode,host=os.uname().nodename)

    def save(self, name, value):
        write(self.folder / name, value)

    def step(self,stage,**details):
        details.pop('backend',None)
        if 'source' in details:details['evidenceSource']=details.pop('source')
        append_event(self.folder,stage,backend=self.backend,**details)

    def observer(self):
        with (self.folder / "execution/observations.jsonl").open("w") as log:
            while not self.stop.is_set():
                try:
                    snapshot = observe(self.url)
                    log.write(json.dumps(snapshot)+"\n");log.flush()
                    if snapshot["data"]["activeSessions"] > 0:
                        if self.active is None:
                            from .system import physical_observation
                            physical=physical_observation(self.backend)
                            (self.folder/'execution/device-observation.log').write_text(json.dumps(physical,ensure_ascii=False)+'\n')
                        if self.active is None and self.args.mode=='managed':
                            self.save('platform/endpoint-active.json',self.system.get('acceleratorendpoint',self.config['endpointName']))
                        self.active = snapshot
                        self.save("execution/remote-active.json", snapshot)
                except Exception as error:
                    self.errors.append(str(error))
                    log.write(json.dumps({"collectedAt": time.time(), "error": str(error)})+"\n");log.flush()
                self.stop.wait(.03)

    def standalone(self):
        address = self.args.endpoint or self.config.get("computeEndpoint")
        if not address:
            raise ValueError("Standalone requires an explicit configured computeEndpoint / --endpoint")
        env = runtime_env(self.backend, address)
        argv = ["docker", "run", "--name", self.id, "--network", "host", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
                '--label','accelerator.qcrs.io/demo-run='+self.id,
                "--mount", f"type=bind,src={self.artifacts},dst=/results"]
        for key, value in dict(env, DEMO_RUN_ID=self.id).items():
            argv += ["--env", key+"="+value]
        argv += [self.config["image"], "/opt/python/bin/python3", "/opt/demo/container_entry.py", self.args.experiment, self.backend, self.args.size, "/results"]
        self.save("execution/launch.json", {"argv": argv, "endpoint": address, "mode": "standalone"})
        with (self.folder / "stdout.log").open("w") as stdout, (self.folder / "stderr.log").open("w") as stderr:
            child = subprocess.Popen(argv, stdout=stdout, stderr=stderr)
            try:
                code = child.wait(timeout=self.args.timeout)
            except subprocess.TimeoutExpired:
                # Cancel only this owned client; a timeout can never pass.
                command(["docker", "stop", "--time=10", self.id], check=False)
                child.wait(timeout=20)
                raise
        info = json.loads(command(["docker", "inspect", self.id]).stdout)[0]
        self.save("execution/container.json", {key: info[key] for key in ("Id", "Image", "State", "HostConfig", "Mounts", "NetworkSettings")})
        self.image_id = info["Image"]
        self.save("platform/status.json", {"state": "N/A", "reason": "Standalone; no platform Lease or Claim created by this launcher"})
        return code

    def managed(self):
        s = self.system
        endpoint = s.get('acceleratorendpoint',self.config['endpointName'])
        self.endpoint_uid = endpoint["metadata"]["uid"]
        self.save("platform/endpoint-before.json", endpoint)
        self.step('remote_status_read',endpoint=endpoint['metadata']['name'],
                  method='Controller HTTP GET /v1/observation -> Endpoint.status',
                  observedAt=endpoint.get('status',{}).get('observedAt'),
                  health=endpoint.get('status',{}).get('health','Unknown'))
        try:
            s.get("namespace", s.namespace)
        except RuntimeError as error:
            if "NotFound" not in str(error):
                raise
            s.kube("create", "-f", "-", obj={"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": s.namespace}})
        pvc = {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": self.id, "namespace": s.namespace, "labels": {"accelerator.qcrs.io/demo-run": self.id}},
               "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "3Gi" if self.args.experiment in {'image','kmeans'} and self.args.size=='demo' else '2Gi'}}}}
        spec = workload(s, self.backend, self.args.experiment, self.args.size, self.id, self.id)
        if not self.resuming:
            s.kube("create", "-f", "-", obj=pvc)
            created=json.loads(s.kube("create", "-f", "-", '-o','json', obj=spec))
            self.save("platform/submitted.json", created)
        else:
            created=load(self.folder/'platform/submitted.json')
        uid=created['metadata']['uid']
        self.step('workload_submitted',name=self.id,uid=uid)
        self.save('execution/state.json', {'runId':self.id,'workloadUID':uid,'phase':'Submitted','export':'Pending export','output':s.result_location(self.folder)})
        history = []

        def finished():
            try:w = s.get("acceleratorworkload", self.id, s.namespace)
            except RuntimeError as error:
                cancellation=self.folder/'cancellation.json'
                if 'NotFound' in str(error) and cancellation.is_file() and load(cancellation).get('uid')==uid:
                    raise RuntimeError('Cancelled: Workload '+self.id+' deleted by selected UID; inspect cancellation evidence for cleanup') from error
                raise
            if w['metadata']['uid'] != uid:raise ValueError('Workload replaced; UID mismatch')
            status = w.get("status", {})
            phase = status.get("phase", "Unknown")
            # Observation and release evidence must follow the actual allocated
            # endpoint, which can differ from the preflight's first candidate.
            targets = status.get('decision', {}).get('targets', [])
            selected = next((t.get('endpointName') for t in targets if t.get('endpointName')), None)
            if selected and selected != self.config.get('endpointName'):
                target = next((t for t in self.config.get('targets', []) if t['id'] == selected), None)
                if not target:raise ValueError('Controller selected an endpoint outside the configured ABI group: '+selected)
                self.config.update(endpointName=selected, computeEndpoint=target['computeEndpoint'], observationURL=target['observationURL'])
                self.url = target['observationURL']
                actual = s.get('acceleratorendpoint',selected)
                self.endpoint_uid = actual['metadata']['uid']
                self.save('platform/endpoint-selected.json', actual)
            if not history or history[-1]["status"] != status:
                history.append({"at": time.time(), "status": status});self.save("platform/transitions.json", history)
                print(f"[INFO] 任务状态 / Workload: {self.id} {phase} selectedMode={status.get('selectedMode','Unknown')}", flush=True)
                self.step('workload_state',phase=phase,uid=uid,decision=status.get('decision'),conditions=status.get('conditions',[]))
                self.save('execution/state.json', {'runId':self.id,'workloadUID':uid,'phase':phase,'export':'Pending export','output':s.result_location(self.folder)})
            if phase in {"Succeeded", "Failed"}:
                return w
        w = wait_for("Managed workload terminal state: "+self.id, finished, self.args.timeout)
        self.save("platform/workload.json", w)
        pod = s.get("pod", w["status"]["podRef"]["name"], s.namespace)
        if pod['metadata']['uid'] != w['status']['podRef']['uid']:raise ValueError('Pod replaced; UID mismatch')
        self.save("platform/pod.json", pod)
        self.step('worker_finished',pod=pod['metadata']['name'],podUID=pod['metadata']['uid'],phase=pod.get('status',{}).get('phase'))
        leases = s.get("acceleratorleases", namespace=s.namespace)["items"]
        owned = [lease for lease in leases if lease["spec"]["owner"]["uid"] == w["metadata"]["uid"]]
        if len(owned) != 1:
            raise ValueError("expected one actual allocation Lease")
        lease_name = owned[0]["metadata"]["name"]
        lease = wait_for("Lease release", lambda: (lambda value: value if value.get("status", {}).get("phase") == "Released" else None)(s.get("acceleratorlease", lease_name, s.namespace)), 120)
        if lease['spec']['owner']['uid'] != uid:raise ValueError('Lease owner UID mismatch')
        self.save("platform/lease.json", lease)
        own_claims=[c for c in claim_snapshot(s,self.config['endpointName'])['items'] if c.get('metadata',{}).get('annotations',{}).get('accelerator.qcrs.io/lease-name') == lease_name and c['metadata']['annotations'].get('accelerator.qcrs.io/lease-namespace') == s.namespace]
        self.save('platform/own-claims-after.json',{'items':own_claims})
        if own_claims:raise ValueError('own claim remains after Lease release')
        self.step('lease_released',lease=lease_name,ownerUID=uid,ownClaimsRemaining=0)
        try:stdout = s.kube("logs", pod["metadata"]["name"], "-n", s.namespace, "-c", "worker", "--timestamps")
        except RuntimeError as error:
            if pod.get('status',{}).get('phase')!='Failed':raise
            self.save('execution/worker-log-error.json',dict(error=str(error),podUID=pod['metadata']['uid'],status=pod['status']))
            stdout=''
        (self.folder / "stdout.log").write_text(stdout)
        (self.folder / "stderr.log").write_text("Application stderr is merged into the Kubernetes worker log.\n")
        event_data=s.get("events", namespace=s.namespace)
        if self.is_job:
            own_ids={uid,pod['metadata']['uid'],lease['metadata']['uid']}
            event_data['items']=[e for e in event_data['items'] if e.get('involvedObject',{}).get('uid') in own_ids]
        self.save("platform/events.json", event_data)
        try:controller_log=s.kube("logs", "deployment/accelerator-manager", "-n", s.config["systemNamespace"], "--all-pods=true", "--since-time="+self.started, "--tail=-1")
        except RuntimeError as error:
            self.save('platform/controller-log-error.json',dict(error=str(error),source='Kubernetes logs; CRD/Lease/Pod evidence retained'))
            self.step('controller_log_unavailable',error=str(error))
            controller_log=''
        if self.is_job:controller_log='\n'.join(line for line in controller_log.splitlines() if self.id in line or uid in line)
        (self.folder / "platform/controller.log").write_text(controller_log)
        self.image_id = next(c["imageID"] for c in pod["status"]["containerStatuses"] if c["name"] == "worker")
        ended=[c.get('state',{}).get('terminated',{}).get('finishedAt') for c in pod['status'].get('containerStatuses',[])]
        self.worker_finished_at=max((dt.datetime.fromisoformat(at.replace('Z','+00:00')).timestamp() for at in ended if at),default=0)
        collector = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": self.id+"-collect", "namespace": s.namespace, "labels": {"accelerator.qcrs.io/demo-run": self.id}},
                     "spec": {"restartPolicy": "Never", "automountServiceAccountToken": False,"terminationGracePeriodSeconds":1,
                              "volumes": [{"name": "results", "persistentVolumeClaim": {"claimName": self.id, "readOnly": True}}],
                              "containers": [{"name": "collector", "image": self.config["image"], "imagePullPolicy": "Never", "command": ["/bin/sleep", "600"],
                                  "volumeMounts": [{"name": "results", "mountPath": "/results", "readOnly": True}],
                                  "securityContext": {"runAsNonRoot": True, "runAsUser": 65532, "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}]}}
        if self.resuming:
            old=s.kube('get','pods','-n',s.namespace,'-l','accelerator.qcrs.io/demo-run='+self.id,'-o','json')
            if not any(p['metadata']['name']==self.id+'-collect' for p in json.loads(old)['items']):s.kube('create','-f','-',obj=collector)
        else:s.kube("create", "-f", "-", obj=collector)
        s.kube("wait", "--for=condition=Ready", "pod/"+self.id+"-collect", "-n", s.namespace, "--timeout=90s", timeout=100)
        collected=s.get('pod',self.id+'-collect',s.namespace)
        if collected['metadata'].get('labels',{}).get('accelerator.qcrs.io/demo-run')!=self.id:
            raise ValueError('Collector ownership changed')
        self.save('platform/collector.json',collected)
        self.step('artifact_export_started',destination=str(self.artifacts),source='read-only collector Pod')
        try:s.kube("cp", s.namespace+"/"+self.id+"-collect:/results/.", str(self.artifacts), "-c", "collector", timeout=600)
        except Exception as error:
            self.step('artifact_export_failed',reason=str(error))
            self.save('execution/state.json',{'runId':self.id,'phase':'Export failed','export':str(error),'recovery':'./demo.sh resume '+self.id});raise
        from .retention import delete_object
        delete_object(s,collected)
        s.kube('wait','--for=delete','pod/'+self.id+'-collect','-n',s.namespace,'--timeout=45s',timeout=55)
        self.save('execution/export.json',dict(completed=True,collectorUID=collected['metadata']['uid'],
                  destination=str(self.artifacts),files=[str(p.relative_to(self.artifacts)) for p in self.artifacts.rglob('*') if p.is_file()]))
        self.save('execution/state.json', {'runId':self.id,'workloadUID':uid,'phase':w['status']['phase'],'export':'Exported','output':s.result_location(self.folder),'release':'Released'})
        self.step('artifacts_exported',destination=str(self.artifacts))
        return next(c["state"]["terminated"]["exitCode"] for c in pod["status"]["containerStatuses"] if c["name"] == "worker")

    def server_log(self):
        if getattr(self,'log_process',None):
            return (self.folder/'execution/server.log').read_text()
        if self.config.get("serverContainer"):
            result=command(["docker", "logs", "--timestamps", "--since", self.started, self.config["serverContainer"]])
            return result.stdout+result.stderr
        if self.config.get("serverLogFile"):
            return Path(self.config["serverLogFile"]).read_text()[self.log_offset:]
        return self.system.logs(self.backend, since=self.started, tail=-1)

    def server_identity(self):
        if self.config.get('serverContainer'):
            info=json.loads(command(['docker','inspect',self.config['serverContainer']]).stdout)[0]
            return {'source':'Docker inspect on accelerator host','host':os.uname().nodename,'containerId':info['Id'],'imageId':info['Image'],'state':info['State'],'devices':info['HostConfig'].get('Devices'),'networkMode':info['HostConfig']['NetworkMode']}
        kind,name=self.config['serverResource'].split('/')
        namespace=self.config.get('runtimeNamespace',self.system.config['systemNamespace'])
        server=json.loads(self.system.runtime_kube(self.backend,'get',kind,name,'-n',namespace,'-o','json'))
        selector=','.join(k+'='+v for k,v in server['spec']['selector']['matchLabels'].items())
        pods=json.loads(self.system.runtime_kube(self.backend,'get','pods','-n',namespace,'-l',selector,'-o','json'))['items']
        pods=[p for p in pods if p.get('status',{}).get('phase')=='Running']
        if len(pods)!=1:raise ValueError('single actual server Pod identity not confirmed')
        pod=pods[0];node=json.loads(self.system.runtime_kube(self.backend,'get','node',pod['spec']['nodeName'],'-o','json'))
        return {'source':'Kubernetes Pod/Node API','podName':pod['metadata']['name'],'podUID':pod['metadata']['uid'],'nodeName':node['metadata']['name'],'nodeUID':node['metadata']['uid'],'imageIDs':[c['imageID'] for c in pod['status']['containerStatuses']]}

    def start_log(self):
        if self.config.get('serverLogFile'):return
        if self.config.get('serverContainer'):
            argv=['docker','logs','--timestamps','--since',self.started,'--follow',self.config['serverContainer']]
        else:
            argv=self.system.runtime_command(self.backend,'0')
            argv += ['logs',self.config['serverResource'],'-n',self.config.get('runtimeNamespace',self.system.config['systemNamespace']),'--timestamps','--tail=-1','--since-time='+self.started,'--follow']
        self.log_handle=(self.folder/'execution/server.log').open('w')
        self.log_process=subprocess.Popen(argv,stdout=self.log_handle,stderr=subprocess.STDOUT)
        self.save('execution/log-channel.json',{'source':argv,'pid':self.log_process.pid,'startedAt':time.time()})

    def finish_log(self):
        if not getattr(self,'log_process',None):return
        code=self.log_process.poll()
        if code is not None:
            self.log_handle.close()
            raise ValueError('server log channel ended before collection completed; exit='+str(code))
        self.log_process.terminate();self.log_process.wait(timeout=10)
        self.log_handle.close()
        self.save('execution/log-channel.json',{'source':'live Runtime log subscription','complete':True,'endedAt':time.time(),'stoppedByCollector':True})

    def run(self):
        error=None
        try:return self._run()
        except BaseException as e:error=e;raise
        finally:
            from .retention import complete_run
            try:complete_run(self.system,self.folder,error)
            except Exception as e:print('[CLEANUP] '+str(e),flush=True)

    def _run(self):
        if self.is_job:return self.run_job()
        self.log_offset = len(Path(self.config["serverLogFile"]).read_text()) if self.config.get("serverLogFile") else 0
        self.save("execution/client-host.json", host_inspect())
        before = observe(self.url)
        self.save("execution/remote-before.json", before)
        if before["data"]["activeSessions"] != 0 or not before["data"]["healthy"] or before["data"]["cleanupErrors"] != 0:
            raise ValueError("exclusive acceptance requires a healthy idle runtime")
        thread = threading.Thread(target=self.observer, daemon=True)
        self.start_log()
        thread.start()
        code = None
        try:
            code = self.standalone() if self.args.mode == "standalone" else self.managed()
        except BaseException:
            self.finish_log()
            raise
        finally:
            self.stop.set();thread.join(timeout=6)
        self.save("execution/observer-summary.json", {"source": "direct", "startedAt": self.started, "endedAt": time.time(), "errors": self.errors, "activeCaptured": self.active is not None})
        after = wait_for("actual Runtime sessions to reach zero", lambda: (lambda value: value if value["data"]["activeSessions"] == 0 else None)(observe(self.url)), 60, .5)
        self.save("execution/remote-after.json", after)
        self.finish_log()
        raw = self.server_log()
        (self.folder / "execution/server.log").write_text(raw)
        events = []
        for line in raw.splitlines():
            if "DEMO_SERVER_EVENT " in line:
                events.append(json.loads(line.split("DEMO_SERVER_EVENT ", 1)[1]))
        (self.folder / "execution/server-events.jsonl").write_text("".join(json.dumps(e)+"\n" for e in events))
        inspection = load(self.artifacts / "local-inspection.json")
        expected=self.config.get('applicationHashes',{}).get(self.args.experiment)
        if expected is None:
            binary=Path(self.system.config['build'])/(self.args.experiment+('-corex-remote' if self.backend=='corex' else '-mlu'))
            if binary.is_file():expected=sha(binary)
        if not expected or inspection.get('applicationSha256')!=expected:raise ValueError('actual container application differs from compiled delivery; use generated config applicationHashes')
        if self.args.mode == "standalone":
            info = load(self.folder / "execution/container.json")
            inspection["privileged"] = info["HostConfig"]["Privileged"]
            if info["HostConfig"].get("Devices"):
                inspection["devices"].extend(info["HostConfig"]["Devices"])
        self.save("execution/local-inspection.json", inspection)
        self.save("execution/topology.json", {"scope": self.system.config["topology"], "clientHost": os.uname().nodename, "clientContainer": inspection["host"],
                   'serverIdentity':self.server_identity(),
                   "observationURL": self.url, "computeEndpoint": self.args.endpoint or self.config.get("computeEndpoint") if self.args.mode == "standalone" else self.system.get('acceleratorendpoint',self.config['endpointName'])["spec"]["address"],
                   "serverResource": self.config.get("serverContainer") or self.config.get("serverResource"), "physicalTwoHostValidated": False})
        self.save("execution/device-observation.json", host_inspect())
        if code != 0:
            raise ValueError(f"application failed exit={code}; see {self.folder}")
        if self.args.experiment=='api':
            m=load(self.artifacts/'metrics.json');m['kernelLaunches']=sum(e.get('event')=='native_launch' and e.get('accepted') is True for e in events);write(self.artifacts/'metrics.json',m)
        self.step('numerical_validation_started',method='independent CPU reference / output invariants')
        numerical=verify_numerical(self.artifacts, self.reference, self.args.experiment, self.args.size,expected_plan=self.computation)
        self.step('numerical_verified',checkedElements=numerical['checkedElements'],mismatch=numerical['mismatch'])
        print(f"[PASS] 独立数值验证 / Independent Numerical Validation: elements={numerical['checkedElements']} mismatch={numerical['mismatch']} maxAbsError={max((r['maxAbsError'] or 0) for r in numerical['rows'])}",flush=True)
        from .render import render
        render(self.artifacts, self.reference, self.args.experiment, self.args.size)
        if self.args.mode == "managed":
            endpoint = wait_for("fresh endpoint capacity restored", lambda: (lambda value: value if fresh(value) and dt.datetime.fromisoformat(value['status']['observedAt'].replace('Z','+00:00')).timestamp()>=self.worker_finished_at and value["status"].get("activeSessions") == 0 and value["status"].get("reserved", 0) == 0 and value["status"].get("available") == len(value["spec"]["devices"]) else None)(self.system.get('acceleratorendpoint',self.config['endpointName'])), 120)
            self.save("platform/endpoint-after.json", endpoint)
            self.save("platform/claims-after.json", claim_snapshot(self.system, self.config["endpointName"]))
        manifest = {"schemaVersion": 1, "runId": self.id, "experiment": self.args.experiment, "backend": self.backend, "profile": self.args.size,
                    "mode": self.args.mode, "startedAt": self.started, "finishedAt": time.time(), "exitCode": code, "imageID": self.image_id,
                    "seed": 42, "endpointUID": getattr(self, "endpoint_uid", None), "reference": load(self.reference / "manifest.json") if self.reference.is_dir() else "in-application independent system C++ reference",
                    'applicationSha256':inspection.get('applicationSha256'),
                    "sourceHashes": {str(p.relative_to(ROOT)): sha(p) for p in (ROOT/"demo").iterdir() if p.suffix in {".py", ".h", ".cu", ".mlu", ".json"}},
                    "files": {str(p.relative_to(self.folder)): sha(p) for p in self.folder.rglob("*") if p.is_file() and p.name not in {"manifest.json", "summary.json", "summary.txt", "launcher.log", "completed.json"}}}
        self.save("manifest.json", manifest)
        report = verify_run(self.folder)
        report.update(runId=self.id,execution='Succeeded',exitCode=code,verification='PASS',
                      release='Released' if self.args.mode=='managed' else 'Session cleanup observed',
                      output=self.system.result_location(self.folder),export='Exported',finishedAt=time.time())
        self.save("summary.json", report)
        (self.folder / "summary.txt").write_text(f"[PASS] 真实计算、独立数值验证及资源回收 / Computation, independent numerical verification and cleanup\n{self.backend} {self.args.experiment} {self.args.size} {self.args.mode}\n{report['scope']}\n")
        print(f"[PASS] 最终结果 / Final Result: {self.id}\n证据目录 / Evidence: {self.folder}", flush=True)
        return self.folder

    def run_job(self):
        """Own Pod/Lease and numerical results; no endpoint-wide idle assertion."""
        from .jobs import execution_summary
        self.save('execution/client-host.json',host_inspect())
        if self.args.mode == 'standalone':
            if not self.url:raise ValueError('Standalone requires observationURL to check target occupancy')
            before=observe(self.url);self.save('execution/remote-before.json',before)
            if not before['data']['healthy'] or before['data']['activeSessions'] or before['data']['cleanupErrors']:
                raise ValueError('Standalone target is busy/unhealthy; no platform Lease protection')
        code=self.standalone() if self.args.mode == 'standalone' else self.managed()
        if self.args.mode == 'managed':
            w,pod,lease=(load(self.folder/('platform/'+name+'.json')) for name in ('workload','pod','lease'))
            report=execution_summary(w,pod,lease)
            if report['result']!='PASS':raise ValueError('Managed execution failed: '+json.dumps(report))
        else:
            after=wait_for('Standalone session cleanup',lambda:(lambda v:v if v['data']['activeSessions']==0 else None)(observe(self.url)),60,.5)
            self.save('execution/remote-after.json',after)
            if after['data']['cleanupErrors'] or code:raise ValueError('Standalone exit/cleanup failed')
            report={'result':'PASS','execution':'Succeeded','exitCode':code,'release':'Session cleanup observed','scope':'Standalone job; idle precheck, no atomic platform Lease'}
        if code:raise ValueError('worker exit='+str(code))
        if self.config.get('applicationHashes',{}).get(self.args.experiment):
            inspection=load(self.artifacts/'local-inspection.json')
            expected=self.config.get('applicationHashes',{}).get(self.args.experiment)
            if not expected or inspection.get('applicationSha256')!=expected:
                raise ValueError('Actual application differs from this source task compilation')
            if inspection.get('devices') or inspection.get('nativeSdkPresent') or inspection.get('nativeProbeExitCode')==0:
                raise ValueError('Source task client isolation check failed')
            report['applicationSha256']=expected
        self.step('numerical_validation_started',method='independent CPU reference / output invariants')
        numerical=verify_numerical(self.artifacts,self.reference,self.args.experiment,self.args.size,expected_plan=self.computation)
        self.step('numerical_verified',checkedElements=numerical['checkedElements'],mismatch=numerical['mismatch'])
        from .render import render
        render(self.artifacts,self.reference,self.args.experiment,self.args.size)
        report.update(verification=numerical['result'],numerical=numerical,runId=self.id,mode=self.args.mode,
                      output=self.system.result_location(self.folder),export='Exported',finishedAt=time.time())
        self.save('summary.json',report)
        self.save('manifest.json',{'schemaVersion':1,'verification':'job','runId':self.id,'experiment':self.args.experiment,
                  'backend':self.backend,'profile':self.args.size,'mode':self.args.mode,'startedAt':self.started,
                  'exitCode':code,'imageID':self.image_id,'scope':report['scope'],
                  'files':{str(p.relative_to(self.folder)):sha(p) for p in self.folder.rglob('*') if p.is_file() and p.name not in {'manifest.json','summary.json','summary.txt','launcher.log','completed.json'}}})
        (self.folder/'summary.txt').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
        print(f'[PASS] Final Result: {self.id}\nNumerical verification: PASS; own resource released\nOutput: {report["output"]}\nEvidence scope: {report["scope"]}',flush=True)
        return self.folder
