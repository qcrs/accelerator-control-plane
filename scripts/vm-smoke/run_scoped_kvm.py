#!/usr/bin/env python3
"""Run only this VM smoke as the invoking user with the kvm primary group."""
from pathlib import Path
import datetime as dt
import fcntl
import grp
import json
import os
import subprocess
import sys

SOURCE = Path(__file__).resolve().parent
LAB = SOURCE.parents[1] / 'dist/vm-safe-smoke-20261210'
state_path = LAB / 'scoped-kvm-state.json'
state = {'startedAt': dt.datetime.now(dt.timezone.utc).isoformat(), 'pid': os.getpid(),
         'uid': os.getuid(), 'gid': os.getgid(), 'groups': os.getgroups(), 'status': 'STARTING'}
if os.getuid() != 1002 or os.getgid() != grp.getgrnam('kvm').gr_gid:
    raise SystemExit('Run as lvtong with primary group kvm; root execution is not accepted.')
fd = os.open('/dev/kvm', os.O_RDWR | os.O_CLOEXEC)
try:
    state['kvmApiVersion'] = fcntl.ioctl(fd, 0xAE00, 0)
finally:
    os.close(fd)
env = os.environ.copy()
env['PATH'] = '/usr/local/corex/bin:/usr/local/neuware/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
env['LD_LIBRARY_PATH'] = '/usr/local/corex/lib64:/usr/local/neuware/lib64'
api_env = json.loads((LAB / 'host-api-env.json').read_text())
env.update(api_env)
state['status'] = 'RUNNING'
state_path.write_text(json.dumps(state, indent=2) + '\n')
print('Running three device-free KVM VMs as uid', state['uid'], 'gid', state['gid'], flush=True)
log_path = LAB / 'logs/scoped-kvm-run.log'
with log_path.open('w') as log:
    process = subprocess.Popen([sys.executable, str(SOURCE / 'run_smoke.py'), '--accel', 'kvm'],
                               cwd=LAB, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in process.stdout:
        print(line, end='', flush=True)
        log.write(line)
        log.flush()
    code = process.wait()
state.update(status='PASS' if code == 0 else 'FAIL', exitCode=code,
             finishedAt=dt.datetime.now(dt.timezone.utc).isoformat(), log=str(log_path))
state_path.write_text(json.dumps(state, indent=2) + '\n')
print('Scoped KVM smoke:', state['status'], 'Evidence:', LAB / 'summary.json', flush=True)
raise SystemExit(code)
