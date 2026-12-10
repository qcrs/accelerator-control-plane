#!/usr/bin/env python3
"""Compile demo kernels in local, device-free SDK containers and import images."""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from build import ROOT, PLATFORM, EVIDENCE, command, environment, record

sys.path.insert(0, str(ROOT))
from demo.verification import sha, write

APPS = ['image', 'operators', 'transformer', 'kmeans', 'hold']
BUILDERS = {'corex': 'corex-sdk-builder:4.4.0-arm64',
            'mlu': 'mlu-sdk-builder:3.5.2-arm64'}


def image_info(name):
    info = json.loads(command(['docker', 'image', 'inspect', name],
                              capture_output=True, text=True).stdout)[0]
    return {'image': name, 'imageID': info['Id'], 'bytes': info['Size'],
            'architecture': info['Architecture']}


def compile_backend(backend, cfg, folder, apps):
    folder.mkdir(parents=True)
    source = folder / 'source'
    hashes = {}
    for directory in ['demo', 'examples/compute-suite']:
        for path in (ROOT / directory).iterdir():
            if path.is_file() and path.suffix in {'.py', '.h', '.cpp', '.cu', '.mlu', '.json'}:
                target = source / directory / path.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
                hashes[str(target.relative_to(source))] = sha(path)
    output = folder / 'bin'
    output.mkdir()
    libraries = folder / 'client-libs'
    libraries.mkdir()
    if backend == 'corex':
        container = command(['docker', 'create', cfg['clientImage']],
                            capture_output=True, text=True).stdout.strip()
        try:
            command(['docker', 'cp', container + ':/opt/corex-remote/lib/.', libraries])
        finally:
            command(['docker', 'rm', container], capture_output=True)
    sandbox = ['docker', 'run', '--rm', '--network=none', '--cap-drop=ALL',
               '--security-opt=no-new-privileges', '--read-only',
               '--tmpfs', '/tmp:rw,nosuid,nodev,mode=1777', '--cpus=2',
               '--memory=2g', '--pids-limit=128', '--user', f'{os.getuid()}:{os.getgid()}']
    builder = image_info(BUILDERS[backend])
    versions = command([*sandbox, BUILDERS[backend], '/bin/sh', '-c',
                        'g++ --version; ' + ('clang++ --version' if backend == 'corex' else 'cncc --version')],
                       capture_output=True, text=True).stdout
    (folder / 'tool-versions.txt').write_text(versions)
    argv = [*sandbox, '-v', f'{source}:/src:ro', '-v', f'{output}:/out',
            '-v', f'{libraries}:/client-libs:ro', BUILDERS[backend],
            'python3', '/src/examples/compute-suite/build.py', '--out', '/out',
            '--backends', backend, '--apps', *apps, '--corex-lib', '/client-libs']
    write(folder / 'invocation.json', {'command': argv, 'host': os.uname().nodename,
          'builder': builder, 'sources': hashes, 'network': 'none', 'physicalDevices': []})
    with (folder / 'compile.log').open('w') as log:
        process = subprocess.Popen(argv, cwd=ROOT, env=environment(), text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in process.stdout:
            log.write(line)
            log.flush()
            print(line, end='', flush=True)
        if process.wait():
            raise subprocess.CalledProcessError(process.returncode, argv)
    compiled = json.loads((output / 'build.json').read_text())
    suffix = '-corex-remote' if backend == 'corex' else '-mlu'
    context = folder / 'runtime-image'
    (context / 'bin').mkdir(parents=True)
    for app in apps:
        binary = output / (app + suffix)
        if sha(binary) != compiled['binaries'][binary.name]:
            raise RuntimeError('Compiled binary checksum mismatch: ' + str(binary))
        shutil.copy2(binary, context / 'bin' / binary.name)
    # A partial build inherits the current image, preserving all other apps.
    # A full build can start at the original base without accumulating layers.
    base = cfg.get('workloadBaseImage', cfg['image']) if set(apps) == set(APPS) else cfg['image']
    key = hashlib.sha256(json.dumps({'sources': hashes, 'builder': builder['imageID'],
                                   'client': image_info(cfg['clientImage'])['imageID'],
                                   'base': image_info(base)['imageID'], 'apps': apps}, sort_keys=True).encode()).hexdigest()[:12]
    tag = backend + '-demo-workloads:vm-compiled-' + key
    (context / 'Dockerfile').write_text('FROM ' + base + '\nCOPY bin/ /opt/demo/bin/\n')
    with (folder / 'image-build.log').open('w') as log:
        command(['docker', 'build', '--pull=false', '--network=none', '-t', tag, context],
                stdout=log, stderr=subprocess.STDOUT)
    return {'backend': backend, 'builder': builder,
            'workloadBaseImage': cfg.get('workloadBaseImage', cfg['image']),
            'runtimeParent': image_info(base), 'selectedApplications': apps,
            'runtime': image_info(tag), 'applications': {app: sha(output / (app + suffix)) for app in apps},
            'sourceHashes': hashes, 'host': os.uname().nodename,
            'physicalDevices': [], 'network': 'none',
            'scope': 'Selected business apps recompiled; other apps inherited from runtimeParent. Existing API probes, remote client libraries and hardware Runtime retained.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backends', nargs='+', choices=list(BUILDERS), default=list(BUILDERS))
    parser.add_argument('--apps', nargs='+', choices=APPS, default=APPS)
    args = parser.parse_args(argv)
    apps = list(dict.fromkeys(args.apps))
    if not Path('/run/accelerator-build-docker.sock').exists():
        raise SystemExit('Start the target-local build Docker daemon first.')
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    with (EVIDENCE / '.workload-build.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
        folder = EVIDENCE / ('workload-build-' + stamp)
        folder.mkdir()
        path = ROOT / 'bin/demo/config.vm-local.json'
        cfg = json.loads(path.read_text())
        results = {}
        for backend in dict.fromkeys(args.backends):
            stage = backend + ' 业务源码编译与镜像构建'
            record(stage, 'Running', 'apps=' + ','.join(apps) + '; VM local SDK builder; no physical device; network=none; ' + str(folder))
            try:
                results[backend] = compile_backend(backend, cfg['backends'][backend], folder / backend, apps)
            except Exception as error:
                record(stage, 'Failed', str(error) + '; logs: ' + str(folder / backend))
                raise
            record(stage, 'Succeeded', results[backend]['runtime']['image'] + '; apps=' + ','.join(apps) + '; no card needed')
        write(folder / 'build-summary.json', results)
        tags = [result['runtime']['image'] for result in results.values()]
        # Stream directly into the local runtime store; no additional full tar on the VM root disk.
        with (folder / 'import.log').open('w') as log:
            save = subprocess.Popen(['docker', 'save', *tags], env=environment(), stdout=subprocess.PIPE)
            try:
                loaded = subprocess.run(['sudo', str(PLATFORM / 'tools/bin/k3s'), 'ctr',
                                         '--namespace', 'k8s.io', 'images', 'import',
                                         '--platform', 'linux/arm64', '-'],
                                        env=environment(), stdin=save.stdout, stdout=log, stderr=subprocess.STDOUT)
                save.stdout.close()
                saved = save.wait()
                if loaded.returncode or saved:
                    raise RuntimeError(f'Image import failed: save={saved}, import={loaded.returncode}')
            finally:
                if save.poll() is None:
                    save.terminate()
                    save.wait()
        for backend, result in results.items():
            bc = cfg['backends'][backend]
            bc['workloadBaseImage'] = result['workloadBaseImage']
            bc['image'] = result['runtime']['image']
            bc.setdefault('applicationHashes', {}).update(result['applications'])
            bc['sourceBuildEvidence'] = str(folder / backend)
        write(path, cfg)
        summary_path = PLATFORM / 'workload-build-summary.json'
        latest = json.loads(summary_path.read_text()) if summary_path.exists() else {}
        latest.update(results)
        write(summary_path, latest)
        record('业务镜像导入 VM containerd', 'Succeeded', ', '.join(tags))
        print('VM_WORKLOAD_BUILD PASS: ' + str(folder), flush=True)
        print('Reopen the workbench to use the new image tags.', flush=True)


if __name__ == '__main__':
    main()
