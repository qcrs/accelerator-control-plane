#!/usr/bin/env python3
"""Wait for the user's existing /dev/kvm authorization, then probe immediately."""
from pathlib import Path
import datetime as dt
import fcntl
import json
import os
import signal
import struct
import subprocess
import sys
import time

SOURCE = Path(__file__).resolve().parent
LAB = SOURCE.parents[1] / 'dist/vm-safe-smoke-20261210'
ROOT = LAB / 'qemu-root'
report = {'startedAt': dt.datetime.now(dt.timezone.utc).isoformat(), 'state': 'WAITING_FOR_KVM_DEVICE_ACCESS'}
print('WAITING_FOR_KVM_DEVICE_ACCESS; no permission changes are performed by this program', flush=True)
deadline = time.monotonic() + 300
fd = None
while fd is None and time.monotonic() < deadline:
    try:
        fd = os.open('/dev/kvm', os.O_RDWR | os.O_CLOEXEC)
    except PermissionError:
        time.sleep(0.1)
if fd is None:
    report.update(state='BLOCKED', reason='Current account cannot open /dev/kvm')
else:
    print('KVM_DEVICE_ACCESS_GRANTED', flush=True)
    report['apiVersion'] = fcntl.ioctl(fd, 0xAE00, 0)
    report['extensions'] = {str(cap): fcntl.ioctl(fd, 0xAE03, cap) for cap in [165]}
    vm = fcntl.ioctl(fd, 0xAE01, 0)
    try:
        init = bytearray(32)
        fcntl.ioctl(vm, 0x8020aeaf, init, True)
        report['armPreferredTarget'] = list(struct.unpack('8I', init))
        vcpu = fcntl.ioctl(vm, 0xAE41, 0)
        try:
            fcntl.ioctl(vcpu, 0x4020aeae, init)
            report['vcpuInit'] = 'PASS'
        finally:
            os.close(vcpu)
    except OSError as error:
        report['vcpuError'] = str(error)
    finally:
        os.close(vm)
        os.close(fd)
    print('KVM_LOW_LEVEL_PROBE', json.dumps(report), flush=True)
    env = os.environ.copy()
    env['LD_LIBRARY_PATH'] = ':'.join(str(ROOT / p) for p in ['usr/lib/aarch64-linux-gnu', 'lib/aarch64-linux-gnu'])
    env['QEMU_MODULE_DIR'] = str(ROOT / 'usr/lib/aarch64-linux-gnu/qemu')
    args = ['strace', '-f', '-o', str(LAB / 'logs/kvm-authorized.strace'), '-e', 'trace=openat,ioctl',
            str(ROOT / 'usr/bin/qemu-system-aarch64'), '-machine', 'virt,gic-version=host', '-accel', 'kvm',
            '-cpu', 'host', '-m', '128', '-smp', '1', '-display', 'none', '-monitor', 'none',
            '-serial', 'none', '-nodefaults', '-S']
    process = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = process.communicate(timeout=3)
        report.update(qemuProbeExit=process.returncode, qemuProbeStderr=err, state='QEMU_KVM_START_FAILED')
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGTERM)
        out, err = process.communicate(timeout=5)
        report.update(qemuProbeStderr=err, state='QEMU_KVM_PAUSED_VM_STARTED')
    (LAB / 'logs/kvm-authorized.stderr').write_text(err)
    print('QEMU_KVM_PROBE', report['state'], err.strip(), flush=True)
    if report['state'] == 'QEMU_KVM_PAUSED_VM_STARTED':
        result = subprocess.run([sys.executable, str(SOURCE / 'run_smoke.py'), '--accel', 'kvm'], cwd=LAB)
        report.update(fullSmokeExit=result.returncode, state='PASS' if result.returncode == 0 else 'FULL_SMOKE_FAILED')
report['finishedAt'] = dt.datetime.now(dt.timezone.utc).isoformat()
(LAB / 'kvm-diagnostic.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
print('KVM_DIAGNOSTIC_RESULT', report['state'], flush=True)
