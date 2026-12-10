#!/usr/bin/env python3
"""Start/status/SSH/stop one isolated Ubuntu client VM. No host service changes."""
from pathlib import Path
import argparse
import datetime as dt
import fcntl
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

LAB = Path(__file__).resolve().parents[2] / 'dist/ubuntu-client-vm-20261210'

def config():
    return json.loads((LAB / 'vm-config.json').read_text())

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
    return '-name' in args and args[args.index('-name') + 1] == 'accelerator-client-vm'

def ssh_args(cfg):
    return ['/usr/bin/ssh', '-i', cfg['sshKey'], '-p', str(cfg['sshPort']),
            '-o', 'UserKnownHostsFile=' + cfg['knownHosts'], '-o', 'StrictHostKeyChecking=accept-new',
            '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', cfg['sshUser'] + '@' + cfg['sshHost']]

def check_kvm():
    try:
        fd=os.open('/dev/kvm',os.O_RDWR|os.O_CLOEXEC)
    except PermissionError:
        raise SystemExit('KVM device access required. Use the scoped sudo -u lvtong -g kvm command.')
    try:
        if fcntl.ioctl(fd,0xAE00,0)!=12:raise RuntimeError('Unexpected KVM API version')
    finally:os.close(fd)

def shutdown(current,cfg):
    subprocess.run(ssh_args(cfg)+['sudo systemctl poweroff'],text=True,timeout=15,check=False)
    deadline=time.monotonic()+45
    while running(current) and time.monotonic()<deadline:time.sleep(.5)
    if running(current):raise SystemExit('Guest shutdown is not confirmed; no forced stop was performed.')
    current['stoppedAt']=dt.datetime.now(dt.timezone.utc).isoformat()
    (LAB/'vm-state.json').write_text(json.dumps(current,indent=2)+'\n')

def restart_build_disk():
    cfg=config();current=state()
    if os.geteuid()==0:raise SystemExit('Use the ordinary lvtong user with the kvm group, not root.')
    check_kvm()  # Confirm restart capability before stopping anything.
    disks=cfg.get('extraDisks',[])
    if len(disks)!=1 or disks[0].get('serial')!='ACCELSDK20261210':raise SystemExit('Expected the dedicated SDK disk configuration')
    disk=Path(disks[0]['file'])
    if disk.parent!=LAB/'sdk-build' or not disk.is_file() or disk.stat().st_size!=96*1024**3:
        raise SystemExit('SDK disk path/type/size does not match this lab')
    if running(current):
        probe=r'''import subprocess,json
base=['sudo','/home/ubuntu/accelerator-platform-local/tools/bin/kubectl','--kubeconfig','/home/ubuntu/accelerator-platform-local/credentials/admin.yaml']
rows=json.loads(subprocess.run(base+['get','acceleratorworkloads,acceleratorleases','-A','-o','json'],capture_output=True,text=True,check=True,timeout=20).stdout)['items']
active=[{'kind':v['kind'],'name':v['metadata']['name'],'phase':v.get('status',{}).get('phase')} for v in rows if v.get('status',{}).get('phase') not in ({'Succeeded','Failed'} if v['kind']=='AcceleratorWorkload' else {'Released','Expired','Failed'})]
connections=subprocess.run(['ss','-Htn','state','established','( dport = :64151 or dport = :64251 )'],capture_output=True,text=True,check=True).stdout.strip()
print(json.dumps({'active':active,'computeConnections':bool(connections)}))
'''
        p=subprocess.run(ssh_args(cfg)+['python3 -'],input=probe,capture_output=True,text=True,timeout=30,check=True)
        value=json.loads(p.stdout)
        if value['active'] or value['computeConnections']:raise SystemExit('VM has active work; retaining it: '+json.dumps(value))
        print('VM is idle. Normal shutdown of this test VM only; host services remain running.',flush=True)
        shutdown(current,cfg)
    return start()

def start():
    cfg = config()
    current = state()
    if running(current):
        print(json.dumps({'action': 'attached', 'pid': current['pid'], 'sshPort': cfg['sshPort']}))
        return 0
    if os.geteuid() == 0:
        raise SystemExit('Run as lvtong with kvm group, not as root.')
    check_kvm()
    with socket.socket() as test:
        test.bind((cfg['sshHost'], cfg['sshPort']))
    token = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S')
    sockets = Path(tempfile.mkdtemp(prefix='ubuntu-client-'))
    qmp_path = str(sockets / 'qmp')
    serial = LAB / 'logs' / (token + '-serial.log')
    pidfile = LAB / 'qemu.pid'
    argv = ['nice', '-n', '10', cfg['qemu'], '-name', cfg['name'], '-no-user-config', '-nodefaults',
            '-machine', 'virt,gic-version=host', '-accel', 'kvm', '-cpu', 'host',
            '-smp', str(cfg['vcpus']), '-m', str(cfg['memoryMiB']), '-display', 'none', '-monitor', 'none',
            '-serial', 'file:' + str(serial), '-daemonize', '-pidfile', str(pidfile), '-L', cfg['qemuData'],
            '-qmp', 'unix:' + qmp_path + ',server=on,wait=off',
            '-drive', 'if=pflash,format=raw,unit=0,readonly=on,file=' + cfg['firmwareCode'],
            '-drive', 'if=pflash,format=raw,unit=1,file=' + cfg['firmwareVars'],
            '-drive', 'if=none,id=system,format=qcow2,file=' + cfg['disk'],
            '-device', 'virtio-blk-device,drive=system',
            '-drive', 'if=none,id=seed,format=raw,readonly=on,file=' + cfg['seed'],
            '-device', 'virtio-blk-device,drive=seed',
            '-netdev', 'user,id=client,ipv6=off,hostfwd=tcp:127.0.0.1:' + str(cfg['sshPort']) + '-:22',
            '-device', 'virtio-net-device,netdev=client,mac=' + cfg['mac'],
            '-object', 'rng-random,id=rng0,filename=/dev/urandom', '-device', 'virtio-rng-device,rng=rng0']
    for index,disk in enumerate(cfg.get('extraDisks',[])):
        node='extra'+str(index)
        argv+=['-drive','if=none,id='+node+',format='+disk['format']+',file='+disk['file'],
               '-device','virtio-blk-device,drive='+node+',serial='+disk['serial']]
    env = os.environ.copy()
    env['LD_LIBRARY_PATH'] = cfg['libraryPath']
    env['QEMU_MODULE_DIR'] = cfg['qemuModules']
    with (LAB / 'logs' / (token + '-qemu-start.log')).open('w') as log:
        result = subprocess.run(argv, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=30)
    if result.returncode:
        raise SystemExit('QEMU start failed; inspect logs/' + token + '-qemu-start.log')
    current = {'name': cfg['name'], 'pid': int(pidfile.read_text()), 'qmp': qmp_path,
               'serialLog': str(serial), 'startedAt': dt.datetime.now(dt.timezone.utc).isoformat(),
               'uid': os.getuid(), 'gid': os.getgid(), 'command': argv, 'sshPort': cfg['sshPort']}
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
    print('Ubuntu client VM started with KVM. PID:', current['pid'], 'SSH: 127.0.0.1:' + str(cfg['sshPort']))
    print('It has no physical accelerator or host filesystem mounts. State:', LAB / 'vm-state.json')
    return 0

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'status', 'ssh', 'stop','restart-build-disk'])
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action == 'start':
        return start()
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
