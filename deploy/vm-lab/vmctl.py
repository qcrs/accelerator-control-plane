#!/usr/bin/env python3
"""Start/status/SSH/stop one configured isolated VM. No host service changes."""
from pathlib import Path
import argparse
import datetime as dt
import fcntl
import json
import ipaddress
import os
import socket
import subprocess
import sys
import tempfile
import time

from settings import LAB, config, guest_root
import pci_devices

def qmp(path, command, arguments=None):
    with socket.socket(socket.AF_UNIX) as stream:
        stream.settimeout(5)
        stream.connect(path)
        with stream.makefile('rwb') as channel:
            json.loads(channel.readline())
            for name in ['qmp_capabilities', command]:
                request={'execute':name}
                if name==command and arguments is not None:request['arguments']=arguments
                channel.write(json.dumps(request).encode() + b'\n')
                channel.flush()
                while True:
                    line = channel.readline()
                    if not line:
                        raise RuntimeError('QMP closed before returning a result')
                    result = json.loads(line)
                    if 'error' in result:
                        raise RuntimeError(result)
                    if 'return' in result:
                        break
            return result['return']

def state():
    path = LAB / 'vm-state.json'
    return json.loads(path.read_text()) if path.exists() else {}

def running(current):
    if not current.get('pid'):
        return False
    path = Path('/proc') / str(current['pid']) / 'cmdline'
    try:
        args = path.read_bytes().decode().split('\0')
    except OSError:
        return False
    name=current.get('name') or config()['name']
    return '-name' in args and args[args.index('-name') + 1] == name

def ssh_args(cfg):
    return ['/usr/bin/ssh', '-i', cfg['sshKey'], '-p', str(cfg['sshPort']),
            '-o', 'UserKnownHostsFile=' + cfg['knownHosts'], '-o', 'StrictHostKeyChecking=accept-new',
            '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', cfg['sshUser'] + '@' + cfg['sshHost']]

def check_kvm():
    try:
        fd=os.open('/dev/kvm',os.O_RDWR|os.O_CLOEXEC)
    except PermissionError:
        raise SystemExit('KVM device access required. Run with membership in the host KVM device group.')
    try:
        if fcntl.ioctl(fd,0xAE00,0)!=12:raise RuntimeError('Unexpected KVM API version')
    finally:os.close(fd)


def tcp_forwards(cfg):
    """SSH and optional Runtime listeners are installation configuration."""
    rows=[dict(hostAddress=cfg['sshHost'],hostPort=cfg['sshPort'],guestPort=22),*cfg.get('tcpForwards',[])]
    occupied=set();result=[]
    for row in rows:
        address=str(ipaddress.IPv4Address(row.get('hostAddress','127.0.0.1')))
        host,guest=int(row['hostPort']),int(row['guestPort'])
        if not 0<host<65536 or not 0<guest<65536:raise ValueError('Invalid TCP forwarding port')
        if (address,host) in occupied:raise ValueError('Duplicate host forwarding port')
        occupied.add((address,host));result.append((address,host,guest))
    return result

def shutdown(current,cfg):
    subprocess.run(ssh_args(cfg)+['sudo systemctl poweroff'],text=True,timeout=15,check=False)
    deadline=time.monotonic()+int(cfg.get('shutdownTimeoutSeconds',120))
    while running(current) and time.monotonic()<deadline:time.sleep(.5)
    if running(current):raise SystemExit('Guest shutdown is not confirmed; no forced stop was performed.')
    current['stoppedAt']=dt.datetime.now(dt.timezone.utc).isoformat()
    (LAB/'vm-state.json').write_text(json.dumps(current,indent=2)+'\n')

def restart_build_disk():
    cfg=config();current=state()
    if os.geteuid()==0:raise SystemExit('Use an ordinary user with access to /dev/kvm, not root.')
    check_kvm()  # Confirm restart capability before stopping anything.
    disks=cfg.get('extraDisks',[])
    if not disks or any(not Path(d['file']).is_file() or d.get('format') not in {'raw','qcow2'} for d in disks):
        raise SystemExit('Configure existing raw/qcow2 extraDisks before restarting to attach them')
    if running(current):
        probe='import subprocess,json,os\nfrom pathlib import Path\nfrom urllib.parse import urlsplit\nroot=Path('+repr(guest_root(cfg))+')\n'
        probe+=r'''
env=dict(os.environ,ACCELERATOR_PLATFORM_ROOT=str(root))
status=json.loads(subprocess.run(['python3',str(root/'source/deploy/vm-local/lifecycle.py'),'status'],env=env,capture_output=True,text=True,check=True,timeout=30).stdout)
config=json.loads((root/'source/bin/demo/config.vm-local.json').read_text())
ports={urlsplit('//'+target['computeEndpoint']).port for b in config['backends'].values() for target in b.get('targets',[b])}
expression='( '+' or '.join('dport = :'+str(p) for p in sorted(ports))+' )'
connections=subprocess.run(['ss','-Htn','state','established',expression],capture_output=True,text=True,check=True).stdout.strip()
print(json.dumps({'active':status['active'],'computeConnections':bool(connections)}))
'''
        p=subprocess.run(ssh_args(cfg)+['python3 -'],input=probe,capture_output=True,text=True,timeout=30,check=True)
        value=json.loads(p.stdout)
        if value['active'] or value['computeConnections']:raise SystemExit('VM has active work; retaining it: '+json.dumps(value))
        print('VM is idle. Normal shutdown of this test VM only; host services remain running.',flush=True)
        shutdown(current,cfg)
    return start()

def device_plan(cfg,without_devices=False,check_access=True):
    # Detached boots are explicit; no fallback can silently hide a failed GPU
    # attachment behind a working SSH session.
    pci_devices.requirements(cfg)
    if without_devices:
        return dict(enabled=False,devices=[],errors=[],readOnly=True,explicitDetachedBoot=True)
    return pci_devices.inspect(cfg,check_access=check_access)


def start(without_devices=False):
    cfg = config()
    required=pci_devices.requirements(cfg)
    current = state()
    if running(current):
        requested=bool(required) and not without_devices
        if requested!=bool(current.get('pciDevices')):
            raise SystemExit('Running VM has another PCI mode; cold-stop it before changing device assignment.')
        if requested and pci_devices.bindings(cfg,required)!={row['id']:row['bdf'] for row in current['pciDevices']}:
            raise SystemExit('Running VM has different physical devices; cold-stop it before changing local PCI bindings.')
        print(json.dumps({'action': 'attached', 'pid': current['pid'], 'sshPort': cfg['sshPort']}))
        return 0
    devices=device_plan(cfg,without_devices)
    pci_argv=pci_devices.qemu_arguments(devices)
    if os.geteuid() == 0:
        raise SystemExit('Run as an ordinary user with access to /dev/kvm, not as root.')
    check_kvm()
    (LAB/'logs').mkdir(parents=True, exist_ok=True)
    forwards=tcp_forwards(cfg)
    for address,host_port,_ in forwards:
        with socket.socket() as test:test.bind((address,host_port))
    token = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S')
    sockets = Path(tempfile.mkdtemp(prefix='ubuntu-client-'))
    qmp_path = str(sockets / 'qmp')
    serial = LAB / 'logs' / (token + '-serial.log')
    pidfile = LAB / 'qemu.pid'
    argv = ['nice', '-n', '10', cfg['qemu'], '-name', cfg['name'], '-no-user-config', '-nodefaults',
            '-machine', cfg.get('machine', 'virt,gic-version=host'), '-accel', 'kvm', '-cpu', cfg.get('cpu', 'host'),
            '-smp', str(cfg['vcpus']), '-m', str(cfg['memoryMiB']), '-display', 'none', '-monitor', 'none',
            '-serial', 'file:' + str(serial), '-daemonize', '-pidfile', str(pidfile),
            '-qmp', 'unix:' + qmp_path + ',server=on,wait=off',
            '-drive', 'if=pflash,format=raw,unit=0,readonly=on,file=' + cfg['firmwareCode'],
            '-drive', 'if=pflash,format=raw,unit=1,file=' + cfg['firmwareVars'],
            '-drive', 'if=none,id=system,format=qcow2,file=' + cfg['disk'],
            '-device', 'virtio-blk-device,drive=system',
            '-drive', 'if=none,id=seed,format=raw,readonly=on,file=' + cfg['seed'],
            '-device', 'virtio-blk-device,drive=seed',
            '-netdev', 'user,id=client,ipv6=off'+''.join(',hostfwd=tcp:'+address+':'+str(host_port)+'-:'+str(guest_port) for address,host_port,guest_port in forwards),
            '-device', 'virtio-net-device,netdev=client,mac=' + cfg['mac'],
            '-object', 'rng-random,id=rng0,filename=/dev/urandom', '-device', 'virtio-rng-device,rng=rng0']
    for index,disk in enumerate(cfg.get('extraDisks',[])):
        node='extra'+str(index)
        argv+=['-drive','if=none,id='+node+',format='+disk['format']+',file='+disk['file'],
               '-device','virtio-blk-device,drive='+node+',serial='+disk['serial']]
    argv+=pci_argv
    env = os.environ.copy()
    if cfg.get('qemuData'):argv += ['-L', cfg['qemuData']]
    if cfg.get('libraryPath'):env['LD_LIBRARY_PATH'] = cfg['libraryPath']
    if cfg.get('qemuModules'):env['QEMU_MODULE_DIR'] = cfg['qemuModules']
    with (LAB / 'logs' / (token + '-qemu-start.log')).open('w') as log:
        result = subprocess.run(argv, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=30)
    if result.returncode:
        raise SystemExit('QEMU start failed; inspect logs/' + token + '-qemu-start.log')
    current = {'name': cfg['name'], 'pid': int(pidfile.read_text()), 'qmp': qmp_path,
               'serialLog': str(serial), 'startedAt': dt.datetime.now(dt.timezone.utc).isoformat(),
               'uid': os.getuid(), 'gid': os.getgid(), 'command': argv, 'sshPort': cfg['sshPort'],
               'pciDevices':[dict(id=row['requirement']['id'],bdf=row['bdf'],iommuGroup=row['iommuGroup']) for row in devices['devices']],
               'explicitDetachedBoot':without_devices}
    for attempt in range(30):
        try:
            current['kvm'] = qmp(qmp_path, 'query-kvm')
            current['qemuStatus'] = qmp(qmp_path, 'query-status')
            break
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(0.1)
    if current.get('kvm', {}).get('enabled') is not True:
        raise RuntimeError('VM did not report KVM acceleration enabled')
    (LAB / 'vm-state.json').write_text(json.dumps(current, indent=2) + '\n')
    print(cfg['name']+' started with KVM. PID:', current['pid'], 'SSH: '+cfg['sshHost']+':' + str(cfg['sshPort']))
    print('PCI devices:',current['pciDevices'],'State:',LAB/'vm-state.json')
    return 0

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'status', 'ssh', 'stop','restart-build-disk','plan'])
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action in {'start','plan'}:
        options=argparse.ArgumentParser(description='Explicit PCI assignment mode')
        options.add_argument('--without-devices',action='store_true')
        selected=options.parse_args(args.command)
        if args.action=='start':return start(selected.without_devices)
        cfg=config();devices=device_plan(cfg,selected.without_devices)
        print(json.dumps(dict(name=cfg['name'],running=running(state()),PCI=devices,
            qemuPCIArguments=pci_devices.qemu_arguments(devices) if not devices['errors'] else [],
            automaticDriverBinding=False),indent=2))
        return 1 if devices['errors'] else 0
    if args.action=='restart-build-disk':return restart_build_disk()
    cfg = config()
    current = state()
    if args.action == 'status':
        result = {'running': running(current), 'sshPort': cfg['sshPort'], 'state': current}
        if result['running']:
            result['kvm'] = qmp(current['qmp'], 'query-kvm')
            result['qemuStatus'] = qmp(current['qmp'], 'query-status')
        print(json.dumps(result, indent=2))
        return 0
    if args.action == 'ssh':
        return subprocess.call(ssh_args(cfg) + args.command)
    if not running(current):
        print('This VM is already stopped.')
        return 0
    shutdown(current,cfg)
    print('Ubuntu client VM shut down normally; its disk is preserved.')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
