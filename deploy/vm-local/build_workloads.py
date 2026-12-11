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
from installation import settings

sys.path.insert(0, str(ROOT))
from demo.verification import sha, write
from demo.event_log import append_event

APPS = ['image', 'operators', 'transformer', 'kmeans', 'hold']
BUILDERS = {'corex': 'corex-sdk-builder:4.4.0-arm64',
            'mlu': 'mlu-sdk-builder:3.5.2-arm64'}


def image_info(name):
    info = json.loads(command(['docker', 'image', 'inspect', name],
                              capture_output=True, text=True).stdout)[0]
    return {'image': name, 'imageID': info['Id'], 'bytes': info['Size'],
            'architecture': info['Architecture'],
            'executionIdentity': {'architecture':info['Architecture'],'os':info['Os'],
                                  'layers':info['RootFS']['Layers'],'config':info.get('Config') or {}},
            'contentFingerprint': (info.get('Config', {}).get('Labels') or {}).get('accelerator.qcrs.io/content-fingerprint')}


def runtime_fingerprint(backend, abi, base_id, client_id, applications, definition, assets=None):
    return hashlib.sha256(json.dumps(dict(backend=backend, abi=abi, base=base_id,
                          client=client_id, applications=applications, definition=definition, assets=assets or {}),
                          sort_keys=True).encode()).hexdigest()


def image_matches(runtime, actual):
    if actual.get('status',{}).get('id') == runtime['imageID']:return True
    # Docker archive import may normalize configuration serialization/history.
    # Verify every uncompressed filesystem layer and the effective OCI config,
    # rather than treating a build-metadata-only ID difference as missing data.
    spec=actual.get('info',{}).get('imageSpec',{})
    identity=runtime.get('executionIdentity')
    if not identity or not spec:return False
    clean=lambda config:{k:v for k,v in config.items() if v is not None}
    return (spec.get('architecture')==identity['architecture'] and spec.get('os')==identity['os']
            and spec.get('rootfs',{}).get('diff_ids')==identity['layers']
            and clean(spec.get('config',{}))==clean(identity['config']))


def containerd_name(name):
    if '/' not in name:return 'docker.io/library/'+name
    first=name.split('/',1)[0]
    return name if '.' in first or ':' in first or first=='localhost' else 'docker.io/'+name


def ensure_import(runtime, folder, pin=False):
    """Docker and containerd are separate stores; verify layers and configuration."""
    cri = ['sudo', PLATFORM/'tools/bin/k3s', 'crictl', '--config', Path(settings()['k3sData'])/'agent/etc/crictl.yaml']
    def pin_image():
        if not pin:return
        name=containerd_name(runtime['image'])
        command(['sudo',PLATFORM/'tools/bin/k3s','ctr','-n','k8s.io','images','label',name,'io.cri-containerd.pinned=pinned'],capture_output=True)
        actual=json.loads(command([*cri,'inspecti','-o','json',runtime['image']],capture_output=True,text=True).stdout)
        if not actual['status'].get('pinned'):raise RuntimeError('CRI did not confirm image pin; refusing an unprotected queued image: '+name)
        runtime['containerdPinned']=True
    try:
        current = json.loads(command([*cri, 'inspecti', '-o', 'json', runtime['image']], capture_output=True, text=True).stdout)
        if image_matches(runtime,current):
            runtime['containerdImageID']=current['status']['id']
            pin_image()
            return 'Reused'
    except subprocess.CalledProcessError:pass
    with (EVIDENCE/'.image-import.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with (folder/'import.log').open('w') as log:
            save = subprocess.Popen(['docker', 'save', runtime['image']], env=environment(), stdout=subprocess.PIPE)
            try:
                loaded = subprocess.run(['sudo', str(PLATFORM/'tools/bin/k3s'), 'ctr', '--namespace', 'k8s.io',
                                         'images', 'import', '--platform', 'linux/'+runtime['architecture'], '-'],
                                        env=environment(), stdin=save.stdout, stdout=log, stderr=subprocess.STDOUT)
                save.stdout.close()
                saved = save.wait()
                if loaded.returncode or saved:raise RuntimeError(f'Image import failed: save={saved}, import={loaded.returncode}')
            finally:
                if save.poll() is None:save.terminate();save.wait()
    actual = json.loads(command([*cri, 'inspecti', '-o', 'json', runtime['image']], capture_output=True, text=True).stdout)
    if not image_matches(runtime,actual):raise RuntimeError('Imported containerd image layers/configuration differ from Docker')
    runtime['containerdImageID']=actual['status']['id']
    pin_image()
    return 'Imported'


def compile_backend(backend, cfg, folder, apps, event=None):
    event = event or (lambda *args, **kwargs: None)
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
    inventory = PLATFORM/'sdk-builder-inventory.json'
    builders = json.loads(inventory.read_text()) if inventory.is_file() else {}
    builder_name = cfg.get('builderImage') or builders.get(backend, {}).get('image') or BUILDERS[backend]
    builder = image_info(builder_name)
    base = cfg.get('workloadBaseImage', cfg['image'])
    parent = image_info(base)
    client = image_info(cfg['clientImage'])
    if len({parent['architecture'], client['architecture'], builder['architecture']}) != 1:
        raise ValueError('Builder, client and workload base CPU architectures must match')
    event('sdk_ready',builder=builder['image'],builderImageID=builder['imageID'],architecture=builder['architecture'])
    versions = command([*sandbox, builder_name, '/bin/sh', '-c',
                        'g++ --version; ' + ('clang++ --version' if backend == 'corex' else 'cncc --version')],
                       capture_output=True, text=True).stdout
    (folder / 'tool-versions.txt').write_text(versions)
    argv = [*sandbox, '-v', f'{source}:/src:ro', '-v', f'{output}:/out',
            '-v', f'{libraries}:/client-libs:ro', builder_name,
            'python3', '/src/examples/compute-suite/build.py', '--out', '/out',
            '--backends', backend, '--apps', *apps, '--corex-lib', '/client-libs']
    write(folder / 'invocation.json', {'command': argv, 'host': os.uname().nodename,
          'startedAt':dt.datetime.now(dt.timezone.utc).isoformat(),
          'builder': builder, 'sources': hashes, 'network': 'none', 'physicalDevices': []})
    event('compile_started',command=argv,evidence=str(folder/'compile.log'))
    with (folder / 'compile.log').open('w') as log:
        process = subprocess.Popen(argv, cwd=ROOT, env=environment(), text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in process.stdout:
            log.write(line)
            log.flush()
            print(line, end='', flush=True)
            if line.startswith('COMPILE_COMMAND '):event('compiler_command',command=line.removeprefix('COMPILE_COMMAND ').strip())
        code = process.wait()
        write(folder/'compile-result.json',dict(exitCode=code,completedAt=dt.datetime.now(dt.timezone.utc).isoformat()))
        if code:
            event('compile_failed',exitCode=code,evidence=str(folder/'compile.log'))
            raise subprocess.CalledProcessError(code, argv)
    compiled = json.loads((output / 'build.json').read_text())
    suffix = '-corex-remote' if backend == 'corex' else '-mlu'
    context = folder / 'runtime-image'
    (context / 'bin').mkdir(parents=True)
    for app in apps:
        binary = output / (app + suffix)
        if sha(binary) != compiled['binaries'][binary.name]:
            raise RuntimeError('Compiled binary checksum mismatch: ' + str(binary))
        shutil.copy2(binary, context / 'bin' / binary.name)
    event('compile_completed',exitCode=0,applicationHashes={app:sha(output/(app+suffix)) for app in apps})
    # Every application overlay starts at the fixed reviewed base. Other apps
    # retain the versions in that base instead of inheriting previous runs.
    applications = {app: sha(output/(app+suffix)) for app in apps}
    assets = {}
    for name in ('container_entry.py','profiles.py','profiles.json'):
        shutil.copy2(source/'demo'/name,context/name)
        assets[name] = sha(context/name)
    definition = 'FROM '+parent['imageID']+'\nCOPY bin/ /opt/demo/bin/\nCOPY container_entry.py profiles.py profiles.json /opt/demo/\n'
    key = runtime_fingerprint(backend, cfg.get('abiProfile'), parent['imageID'],
                              client['imageID'], applications, definition, assets)
    tag = backend + '-demo-workloads:vm-compiled-' + key
    (context / 'Dockerfile').write_text(definition+'LABEL accelerator.qcrs.io/content-fingerprint="'+key+'"\n')
    try:existing = image_info(tag)
    except subprocess.CalledProcessError:existing = None
    reused = existing is not None and existing['contentFingerprint'] == key
    if existing and not reused:raise RuntimeError('Existing content tag has a mismatched fingerprint: '+tag)
    if not reused:
        with (folder / 'image-build.log').open('w') as log:
            command(['docker', 'build', '--pull=false', '--network=none', '-t', tag, context],
                    stdout=log, stderr=subprocess.STDOUT)
    # Capture hashes of the actual inherited binaries too. A partial overlay
    # must not retain hash metadata from a different previous application image.
    inherited = folder/'base-binaries'
    inherited.mkdir()
    container = command(['docker','create',parent['imageID']],capture_output=True,text=True).stdout.strip()
    try:command(['docker','cp',container+':/opt/demo/bin/.',inherited])
    finally:command(['docker','rm',container],capture_output=True)
    runtime_applications = {app: sha(inherited/(app+suffix)) for app in APPS if (inherited/(app+suffix)).is_file()}
    cases = json.loads((inherited/'api_cases.json').read_text())[backend]
    if cases:runtime_applications['api'] = sha(inherited/('api-'+cases[0]['id']+suffix))
    runtime_applications.update(applications)
    runtime=existing if reused else image_info(tag)
    event('image_prepared',action='Reused' if reused else 'Built',image=tag,imageID=runtime['imageID'],baseImageID=parent['imageID'])
    return {'backend': backend, 'builder': builder, 'client':client,
            'workloadBaseImage': base, 'contentFingerprint': key, 'imageAction': 'Reused' if reused else 'Built',
            'runtimeParent': parent, 'selectedApplications': apps,
            'runtime': runtime, 'applications': applications,
            'runtimeApplications': runtime_applications, 'runtimeAssets': assets,
            'sourceHashes': hashes, 'host': os.uname().nodename,
            'physicalDevices': [], 'network': 'none',
            'scope': 'Selected apps freshly compiled; unselected apps are the fixed reviewed base versions. API probes, client libraries and hardware Runtime retained.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backends', nargs='+', choices=list(BUILDERS))
    parser.add_argument('--apps', nargs='+', choices=APPS, default=APPS)
    parser.add_argument('--config', type=Path, default=ROOT/'bin/demo/config.vm-local.json')
    parser.add_argument('--docker-only',action='store_true',help='Standalone execution does not require K3s/containerd')
    parser.add_argument('--run-dir',type=Path,help='Keep this run\'s build evidence with its single result directory')
    args = parser.parse_args(argv)
    apps = list(dict.fromkeys(args.apps))
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    folder = args.run_dir/'build' if args.run_dir else EVIDENCE/('workload-build-'+stamp)
    folder.mkdir(parents=True,exist_ok=bool(args.run_dir))
    path = args.config
    cfg = json.loads(path.read_text())
    results = {}
    for backend in dict.fromkeys(args.backends or list(cfg['backends'])):
        if backend not in cfg['backends']:raise ValueError('Backend is not configured: '+backend)
        with (EVIDENCE / ('.workload-build-'+backend+'.lock')).open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            stage = backend + ' 业务源码编译与镜像构建'
            record(stage, 'Running', 'apps=' + ','.join(apps) + '; VM local SDK builder; no physical device; network=none; ' + str(folder))
            try:
                emit=(lambda stage,**fields:append_event(args.run_dir,stage,source='build',backend=backend,**fields)) if args.run_dir else None
                results[backend] = compile_backend(backend, cfg['backends'][backend], folder / backend, apps,emit)
            except Exception as error:
                record(stage, 'Failed', str(error) + '; logs: ' + str(folder / backend))
                raise
            record(stage, 'Succeeded', results[backend]['runtime']['image'] + '; apps=' + ','.join(apps) + '; no card needed')
            if args.docker_only:
                results[backend]['containerdAction']='N/A (Standalone uses Docker)'
            else:
                client_dir=folder/backend/'client-runtime';client_dir.mkdir(exist_ok=True)
                results[backend]['clientContainerdAction']=ensure_import(results[backend]['client'],client_dir,pin=True)
                results[backend]['containerdAction']=ensure_import(results[backend]['runtime'],folder/backend,pin=bool(args.run_dir))
            if emit:emit('containerd_ready',action=results[backend]['containerdAction'],image=results[backend]['runtime']['image'],
                         clientAction=results[backend].get('clientContainerdAction','N/A'),pinned=results[backend]['runtime'].get('containerdPinned',False))
    write(folder / 'build-summary.json', results)
    # Only the short metadata update is shared. Source tasks pass a private
    # configuration snapshot, so a later build cannot retarget a queued run.
    with (EVIDENCE/'.workload-config.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cfg = json.loads(path.read_text())
        for backend, result in results.items():
            bc = cfg['backends'][backend]
            bc['workloadBaseImage'] = result['workloadBaseImage']
            bc['image'] = result['runtime']['image']
            bc['applicationHashes'] = result['runtimeApplications']
            bc['sourceBuildEvidence'] = str(folder / backend)
        write(path, cfg)
        if not args.run_dir:
            summary_path = PLATFORM / 'workload-build-summary.json'
            latest = json.loads(summary_path.read_text()) if summary_path.exists() else {}
            latest.update(results)
            write(summary_path, latest)
        record('业务运行镜像准备', 'Succeeded', ', '.join(result['runtime']['image']+' ('+result['containerdAction']+')' for result in results.values()))
        print('VM_WORKLOAD_BUILD PASS: ' + str(folder), flush=True)
    for backend in results:
        for name in ('source','client-libs','runtime-image','base-binaries'):
            path=folder/backend/name
            if path.is_dir():shutil.rmtree(path)
        for obj in (folder/backend/'bin').glob('*.o'):obj.unlink()
    return cfg

if __name__ == '__main__':
    main()
