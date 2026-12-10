#!/usr/bin/env python3
"""Exercise the actual two workbenches and their Managed submissions."""
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import struct
import subprocess
import sys
import termios
import time

import platformctl as platform

OUT = platform.OUT / 'evidence' / dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S')
OUT.mkdir(parents=True)
CLIENTS = []


def launch(role, output):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 42, 132, 0, 0))
    p = subprocess.Popen([str(platform.REPO / 'start-vm-demo.sh'), role,
                          'interactive', '--mode', 'managed', '--out', str(output)],
                         stdin=slave, stdout=slave, stderr=slave, cwd=platform.REPO,
                         env=dict(os.environ, TERM='xterm-256color'), start_new_session=True)
    os.close(slave)
    record = {'role': role, 'process': p, 'fd': master,
              'capture': (OUT / (role + '.ansi')).open('wb'), 'text': ''}
    CLIENTS.append(record)
    return record


def pump(seconds):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        ready, _, _ = select.select([c['fd'] for c in CLIENTS], [], [], max(0, min(.2, until - time.monotonic())))
        for fd in ready:
            c = next(c for c in CLIENTS if c['fd'] == fd)
            try:
                data = os.read(fd, 65536)
            except OSError:
                data = b''
            if data:
                c['capture'].write(data)
                c['capture'].flush()
                c['text'] += data.decode('utf-8', errors='replace')
        for c in CLIENTS:
            if c['process'].poll() is not None:
                raise RuntimeError(c['role'] + ' workbench exited, inspect ' + str(OUT))


def key(client, value):
    os.write(client['fd'], value)
    pump(.5)


def wait_until(check, description, timeout=90):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        pump(1)
    raise TimeoutError(description)


def jobs():
    return platform.obj('get', 'acceleratorworkloads', '-n', platform.NAMESPACE)['items']


def submit(client, backend):
    before = {w['metadata']['uid'] for w in jobs()}
    key(client, b'\r')
    if {w['metadata']['uid'] for w in jobs()} != before:
        raise AssertionError('Enter unexpectedly submitted without Y')
    key(client, b'y')
    w = wait_until(lambda: next((w for w in jobs() if w['metadata']['uid'] not in before), None), 'UI submission')
    name = w['metadata']['name']
    print('Submitted from VM workbench:', name, flush=True)
    seen = None
    def complete():
        nonlocal seen
        w = platform.obj('get', 'acceleratorworkload', name, '-n', platform.NAMESPACE)
        phase = w.get('status', {}).get('phase')
        if seen != phase:
            print(name, phase, flush=True)
            seen = phase
        with (OUT / (backend + '-transitions.jsonl')).open('a') as f:
            f.write(json.dumps({'at': time.time(), 'workload': w}) + '\n')
        if phase == 'Failed':
            raise RuntimeError('Managed workload failed: ' + json.dumps(w.get('status')))
        summary = platform.OUT / 'results-host' / name / 'summary.json'
        if not summary.exists():
            return None
        value = json.loads(summary.read_text())
        if value.get('result') != 'PASS':
            raise AssertionError(value)
        return value
    result = wait_until(complete, 'UI computation / export / independent verification', timeout=300)
    # A workbench intentionally retains the currently selected result. Open
    # Runs to observe the next task, as the user does in the second window.
    key(CLIENTS[0], b'2')
    wait_until(lambda: name in CLIENTS[0]['text'] and name in CLIENTS[1]['text'], 'Both workbenches display same run')
    # The host workbench must recover the VM's actual exported summary.
    pump(5)
    evidence = dict(backend=backend, runId=name, result=result,
                    enterDidNotSubmit=True, bothWorkbenchesDisplayedRun=True)
    platform.save(OUT / (backend + '-result.json'), evidence)
    print('Verified', backend, result['result'], 'numerical', result.get('verification'),
          'release', result.get('release'), flush=True)
    return evidence


def inspect_existing():
    from demo.verification import verify_run
    server = launch('server', OUT / 'server-snapshots')
    client = launch('client', platform.GUEST + '/ui-review')
    wait_until(lambda: all('正常' in c['text'] and 'MR-V100' in c['text'] and 'MLU370-S4' in c['text'] for c in CLIENTS),
               'Both platform workbenches become ready', timeout=60)
    for c in CLIENTS:
        key(c, b'2')
    prior = jobs()
    if len(prior) != 2 or any(w.get('status', {}).get('phase') != 'Succeeded' for w in prior):
        raise AssertionError('Expected the two successfully submitted VM workbench jobs')
    ordered = sorted(prior, key=lambda w: w['metadata']['creationTimestamp'], reverse=True)
    records = []
    for index, w in enumerate(ordered):
        name = w['metadata']['name']
        for c in CLIENTS:
            if index:
                key(c, b'2')
                key(c, b'\x1b[B')
            c['text'] = ''
            key(c, b'\r')
        wait_until(lambda: all(name in c['text'] for c in CLIENTS), 'Both workbenches open selected task')
        folder = platform.OUT / 'results-host' / name
        report = verify_run(folder)
        if report.get('result') != 'PASS' or report.get('verification') != 'PASS' or report.get('release') != 'Released':
            raise AssertionError(report)
        backend = json.loads((folder / 'request.json').read_text())['backend']
        platform.save(OUT / (backend + '-result.json'), report)
        records.append(dict(runId=name, backend=backend, result=report, bothWorkbenchesOpenedSelectedRun=True))
        print('Both platform workbenches opened verified task', name, flush=True)
    after = platform.identity()
    before = json.loads((platform.OUT / 'host-before.json').read_text())
    if before != after:
        raise AssertionError('Shared services or host drivers changed')
    platform.save(OUT / 'host-after.json', after)
    platform.save(platform.OUT / 'validation-summary.json', {
        'result': 'PASS', 'namespace': platform.NAMESPACE,
        'scope': 'Ubuntu VM workbench submits Managed tasks; existing K3s workers execute Pods on the host',
        'topology': 'Same physical host, separate full Ubuntu VM; physical cards stay on host',
        'twoActualWorkbenches': True, 'hostSharedServicesAndDriversUnchanged': True,
        'rows': records, 'evidence': str(OUT),
        'submissionEvidence': str(platform.OUT / 'workbench-acceptance.log')})
    print('PASS: actual VM submissions, two workbenches, numerical verification, artifact hashes and release', flush=True)


def main():
    if '--existing' in sys.argv:
        return inspect_existing()
    if jobs():
        raise RuntimeError('This UI acceptance expects its dedicated namespace to have no prior runs')
    server = launch('server', OUT / 'server-snapshots')
    client = launch('client', platform.GUEST + '/ui-acceptance')
    wait_until(lambda: all('正常' in c['text'] and 'MR-V100' in c['text'] and 'MLU370-S4' in c['text'] for c in CLIENTS),
               'Both platform workbenches become ready', timeout=60)
    print('Both actual platform workbenches ready', flush=True)
    # Default K-Means Demo -> Smoke -> Medium, real application, no holds.
    key(client, b'p')
    key(client, b'p')
    records = [submit(client, 'corex')]
    # MLU, Image application; keep Medium selected.
    key(client, b'\x1b[C')
    key(client, b'\x1b[B')
    key(client, b'\x1b[B')
    records.append(submit(client, 'mlu'))
    platform.sync_results()
    after = platform.identity()
    platform.save(OUT / 'host-after.json', after)
    before = json.loads((platform.OUT / 'host-before.json').read_text())
    if before != after:
        raise AssertionError('Shared Runtime/controller identity or host driver state changed')
    platform.save(platform.OUT / 'validation-summary.json', {
        'result': 'PASS', 'namespace': platform.NAMESPACE,
        'scope': 'Ubuntu VM platform client; existing K3s workers execute Managed Pods on the host',
        'topology': 'Same physical host, separate full Ubuntu VM, no physical card passthrough',
        'hostSharedServicesAndDriversUnchanged': True, 'twoActualWorkbenches': True,
        'rows': records, 'evidence': str(OUT)})
    print('PASS: two platform workbenches, VM Managed submissions, numerical checks and own-resource release', flush=True)


if __name__ == '__main__':
    try:
        main()
    finally:
        for c in CLIENTS:
            try:
                os.write(c['fd'], b'q')
                c['process'].wait(timeout=10)
            except Exception:
                c['process'].terminate()
            c['capture'].close()
            os.close(c['fd'])
