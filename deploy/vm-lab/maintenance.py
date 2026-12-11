#!/usr/bin/env python3
"""Prepare this VM installation for a BIOS maintenance window; never binds PCI."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

from settings import config as vm_config,guest_root,REPO
from vmctl import running,ssh_args
import pci_devices


def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.partial')
    temporary.write_text(json.dumps(value,indent=2,ensure_ascii=False)+'\n');temporary.replace(path)


def timestamp():return dt.datetime.now(dt.timezone.utc).isoformat()


def boot_id():return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def load_profile(path):
    path=Path(path).resolve();profile=json.loads(path.read_text());base=path.parent
    if profile.get('schemaVersion')!=1 or {s.get('backend') for s in profile.get('servers',[])}!={'corex','mlu'} or len(profile['servers'])!=2:
        raise ValueError('Profile must describe exactly the CoreX and MLU server VMs')
    profile['clientConfig']=str((base/profile['clientConfig']).resolve())
    profile['receipt']=str((base/profile.get('receipt','maintenance-preparation.json')).resolve())
    if profile.get('kubeconfig'):profile['kubeconfig']=str((base/profile['kubeconfig']).resolve())
    names=[];addresses=[];paths=[profile['clientConfig']]
    for server in profile['servers']:
        server['vmConfig']=str((base/server['vmConfig']).resolve());cfg=vm_config(server['vmConfig'])
        if cfg.get('serverBackend')!=server['backend']:raise ValueError('Server VM role mismatch')
        pci_devices.requirements(dict(devicePassthrough=True,pciDevices=[server['requirement']]))
        if not re.fullmatch(pci_devices.BDF_PATTERN,server['bdf']):raise ValueError('Invalid local accelerator address')
        paths.append(server['vmConfig']);addresses.append(server['bdf']);names.append(cfg['name'])
    names.append(vm_config(profile['clientConfig'])['name'])
    if len(set(paths))!=3 or len(set(names))!=3 or len(set(addresses))!=2:raise ValueError('Maintenance targets must have distinct identities')
    runtimes=profile.get('hostRuntimes',[])
    if len(runtimes)!=2 or {r.get('backend') for r in runtimes}!={'corex','mlu'}:raise ValueError('Two exact host Runtime resources are required')
    for runtime in runtimes:
        if not re.fullmatch(r'(deployment|statefulset)/[a-z0-9][a-z0-9-]*',runtime['resource']):raise ValueError('Unexpected Runtime resource')
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]*',runtime['namespace']) or not runtime.get('expectedImage'):raise ValueError('Runtime identity is incomplete')
    return profile


def run(argv,*,env=None,timeout=60):
    return subprocess.run(list(map(str,argv)),env=env,text=True,capture_output=True,check=True,timeout=timeout).stdout


def kube(profile,*args):
    argv=[profile.get('kubectl','kubectl'),'--request-timeout=20s']
    if profile.get('kubeconfig'):argv+=['--kubeconfig',profile['kubeconfig']]
    return run([*argv,*args],timeout=35)


def resource_state(profile,target):
    item=json.loads(kube(profile,'get',target['resource'],'-n',target['namespace'],'-o','json'))
    images=[c['image'] for c in item['spec']['template']['spec']['containers']]
    if target['expectedImage'] not in images:raise ValueError('Runtime image does not match the selected installation: '+target['resource'])
    selector=item['spec']['selector']
    if selector.get('matchExpressions') or not selector.get('matchLabels'):raise ValueError('Runtime selector must have exact matchLabels')
    pods=json.loads(kube(profile,'get','pods','-n',target['namespace'],'-l',','.join(k+'='+v for k,v in sorted(selector['matchLabels'].items())),'-o','json'))
    live=[p['metadata']['name'] for p in pods['items'] if p.get('status',{}).get('phase') not in {'Succeeded','Failed'}]
    return dict(resource=target['resource'],namespace=target['namespace'],replicas=item['spec'].get('replicas',1),images=images,livePods=live)


def vm_state(path):
    cfg=vm_config(path);state_path=Path(path).parent/'vm-state.json'
    current=json.loads(state_path.read_text()) if state_path.exists() else {}
    if current.get('name') and current['name']!=cfg['name']:raise ValueError('VM state belongs to another VM')
    current['name']=cfg['name']
    return dict(name=cfg['name'],config=str(path),running=running(current),state=current)


def lifecycle(path,action,execute=False):
    cfg=vm_config(path)
    actual=run(ssh_args(cfg)+['hostname'],timeout=20).strip()
    if actual!=cfg['name']:raise ValueError('Client SSH reached an unexpected machine')
    root=guest_root(cfg)
    command=['env','ACCELERATOR_PLATFORM_ROOT='+root,'python3',root+'/source/deploy/vm-local/lifecycle.py',action]
    if execute:command+=['--execute','--timeout','180']
    output=run(ssh_args(cfg)+[shlex.join(command)],timeout=210)
    value,_=json.JSONDecoder().raw_decode(output.lstrip())
    return value,output


def selection_plan(server):
    cfg=vm_config(server['vmConfig'])
    return pci_devices.inspect(cfg,require_vfio=False,check_access=False)


def validate_selection(server):
    path=Path('/sys/bus/pci/devices')/server['bdf'];expected=server['requirement']
    for field,filename,width in [('vendor','vendor',4),('device','device',4),('pciClass','class',6)]:
        actual=pci_devices.text(path/filename)
        if actual is None or pci_devices.hex_id(actual,width)!=pci_devices.hex_id(expected[field],width):
            raise ValueError('Selected physical card identity differs: '+server['bdf'])
    if (path/'physfn').exists():raise ValueError('Maintenance profile must select a full PF')
    return (path/'driver').resolve().name if (path/'driver').exists() else None


def prepare(profile,execute=False):
    receipt_path=Path(profile['receipt'])
    record=json.loads(receipt_path.read_text()) if receipt_path.exists() else dict(schemaVersion=1,startedAt=timestamp(),bootIdBefore=boot_id(),steps=[])
    all_paths=[s['vmConfig'] for s in profile['servers']]+[profile['clientConfig']]
    states=[vm_state(path) for path in all_paths]
    if not execute:
        return dict(action='prepare',execute=False,VMs=states,hostRuntimes=[resource_state(profile,r) for r in profile['hostRuntimes']],
                    nativeDrivers={s['backend']:validate_selection(s) for s in profile['servers']},
                    operations=['drain client pools and verify no work','scale only the selected host Runtime resources to zero','normal guest shutdown','read-only cold disk checks','write destination-local GPU requirements and bindings'],
                    PCIRebinding=False,hostReboot=False,BIOSChanges=False)
    if record.get('readyForBIOS'):
        if any(s['running'] for s in states):raise ValueError('A prepared VM was restarted; review maintenance state before repeating')
        if any(r['replicas']!=0 or r['livePods'] for r in [resource_state(profile,target) for target in profile['hostRuntimes']]):
            raise ValueError('A host Runtime restarted; review maintenance state before repeating')
        if {s['backend']:validate_selection(s) for s in profile['servers']}!=record['nativeDriversBefore']:
            raise ValueError('Physical device ownership changed after maintenance preparation')
        return record
    def step(name,value):
        record['steps'].append(dict(name=name,at=timestamp(),result=value));write(receipt_path,record)
        print(name+' PASS',flush=True)
    try:
        drivers={s['backend']:validate_selection(s) for s in profile['servers']}
        record.setdefault('nativeDriversBefore',drivers)
        record.setdefault('originalHostRuntimes',[resource_state(profile,r) for r in profile['hostRuntimes']])
        record['readyForBIOS']=False;write(receipt_path,record)
        if vm_state(profile['clientConfig'])['running']:
            _,output=lifecycle(profile['clientConfig'],'drain',True)
            current,_=lifecycle(profile['clientConfig'],'status')
            if current['active']:raise ValueError('Client still has active accelerator work')
            record['clientDrained']=True;record['clientAfterDrain']=current
            step('client-drained',dict(active=current['active'],output=output))
        elif not record.get('clientDrained'):raise ValueError('Client is stopped without a verified drain receipt')
        for target in profile['hostRuntimes']:
            resource_state(profile,target)  # Confirm ownership before mutation.
            kube(profile,'scale',target['resource'],'-n',target['namespace'],'--replicas=0')
            deadline=time.monotonic()+180
            while True:
                current=resource_state(profile,target)
                if current['replicas']==0 and not current['livePods']:break
                if time.monotonic()>=deadline:raise ValueError('Host Runtime did not stop: '+target['resource'])
                time.sleep(1)
            step('host-runtime-stopped-'+target['backend'],current)
        for path in all_paths:
            env=dict(os.environ,ACCELERATOR_VM_CONFIG=str(path))
            output=run([sys.executable,REPO/'deploy/vm-lab/vmctl.py','stop'],env=env,timeout=210)
            current=vm_state(path)
            if current['running']:raise ValueError('Normal guest shutdown was not confirmed')
            step('vm-stopped-'+current['name'],dict(output=output,running=False))
        disks=[]
        for path in all_paths:
            cfg=vm_config(path);env=dict(os.environ)
            if cfg.get('libraryPath'):env['LD_LIBRARY_PATH']=cfg['libraryPath']
            for disk,fmt in [(cfg['disk'],'qcow2')]+[(d['file'],d['format']) for d in cfg.get('extraDisks',[])]:
                info=json.loads(run([cfg['qemuImg'],'info','--output=json',disk],env=env))
                check=json.loads(run([cfg['qemuImg'],'check','--output=json',disk],env=env)) if fmt=='qcow2' else None
                disks.append(dict(vm=cfg['name'],disk=disk,info=info,check=check,readOnly=True))
        record['coldDisks']=disks;step('cold-disk-checks',dict(count=len(disks),repairPerformed=False))
        for server in profile['servers']:
            path=Path(server['vmConfig']);cfg=json.loads(path.read_text());backup=path.with_name('vm-config.before-gpu.json')
            if not backup.exists():write(backup,cfg)
            binding=path.parent/'pci-bindings.local.json'
            write(binding,dict(schemaVersion=1,devices={server['requirement']['id']:dict(bdf=server['bdf'])}))
            cfg.update(devicePassthrough=True,pciDevices=[server['requirement']],pciBindings=binding.name,shutdownTimeoutSeconds=180)
            write(path,cfg)
            step('gpu-config-prepared-'+server['backend'],dict(config=str(path),bindings=str(binding),driverBindingChanged=False))
        after={s['backend']:validate_selection(s) for s in profile['servers']}
        if after!=record['nativeDriversBefore']:raise ValueError('Host GPU drivers changed during preparation')
        if any(vm_state(path)['running'] for path in all_paths):raise ValueError('A VM restarted during preparation')
        record.update(readyForBIOS=True,finishedAt=timestamp(),nativeDriversAfter=after,
            allVMsStopped=True,hostRuntimeDesiredReplicas=0,hostRebootPerformed=False,PCIRebinding=False,deviceResetPerformed=False,
            remainingAdministratorAction='Restart this host in the maintenance window and enable BIOS Support Smmu',
            afterRebootAction='Run check-after-reboot; it never binds devices or starts VMs')
        write(receipt_path,record);return record
    except Exception as error:
        record.update(readyForBIOS=False,error=str(error),failedAt=timestamp());write(receipt_path,record);raise


def status(profile):
    paths=[s['vmConfig'] for s in profile['servers']]+[profile['clientConfig']]
    receipt=Path(profile['receipt'])
    return dict(receipt=json.loads(receipt.read_text()) if receipt.exists() else None,
                VMs=[vm_state(path) for path in paths],
                hostRuntimes=[resource_state(profile,r) for r in profile['hostRuntimes']],
                nativeDrivers={s['backend']:validate_selection(s) for s in profile['servers']},readOnly=True)


def check_after_reboot(profile):
    receipt=json.loads(Path(profile['receipt']).read_text())
    plans={server['backend']:selection_plan(server) for server in profile['servers']}
    result=dict(collectedAt=timestamp(),bootIdBefore=receipt['bootIdBefore'],bootIdNow=boot_id(),
        hostRestartObserved=receipt['bootIdBefore']!=boot_id(),PCI=plans,readOnly=True,
        driverBindingPerformed=False,VMsStarted=False,explicitActivationAuthorizationRequired=True)
    result['readyForNextReview']=result['hostRestartObserved'] and all(value['ready'] for value in plans.values())
    result['state']='READY_FOR_DEVICE_OWNERSHIP_REVIEW' if result['readyForNextReview'] else 'WAITING_FOR_HOST_SMMU_AND_RESTART'
    write(Path(profile['receipt']).with_name('after-reboot-check.json'),result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile',type=Path,required=True)
    parser.add_argument('action',choices=['prepare','status','check-after-reboot'])
    parser.add_argument('--execute',action='store_true',help='Only prepare can drain, stop Runtime pods and gracefully stop VMs')
    args=parser.parse_args();profile=load_profile(args.profile)
    if args.execute and args.action!='prepare':raise ValueError('--execute is only allowed for prepare')
    result=prepare(profile,args.execute) if args.action=='prepare' else status(profile) if args.action=='status' else check_after_reboot(profile)
    print(json.dumps(result,indent=2,ensure_ascii=False))
    return 0


if __name__=='__main__':
    try:raise SystemExit(main())
    except (OSError,ValueError,subprocess.SubprocessError) as error:
        print(str(error),file=sys.stderr);raise SystemExit(1)
