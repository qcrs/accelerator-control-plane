#!/usr/bin/env python3
"""Package local source/tools/images without any kubeconfig, key or VM identity."""
import argparse
import contextlib
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import sys

ROOT=Path(__file__).resolve().parents[2]
PLATFORM=Path(os.environ.get('ACCELERATOR_PLATFORM_ROOT',ROOT.parent)).expanduser().resolve()


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(4*1024*1024),b''):h.update(block)
    return h.hexdigest()


def allowed(relative):
    parts=relative.parts
    if any(p in {'__pycache__','.git','credentials','secrets','evidence'} for p in parts):return False
    if len(parts)>1 and parts[0]=='source' and parts[1] in {'credentials','results','dist','exports','archives'}:return False
    if relative.suffix=='.pyc':return False
    if relative.suffix in {'.key','.pem','.kubeconfig','.env'} or relative.name in {'.env','kubeconfig','ssh-client-key','vm-state.json','installation.json'}:return False
    if relative.name in {'config.vm-local.template.json','config.vm-local.json'} or '.local.' in relative.name:return False
    if relative.name.startswith(('config.host.', 'config.vm.')):return False
    if parts[:3]==('source','bin','demo'):
        return len(parts)>3 and parts[3] in {'wheels','references','get-pip.py'}
    return True


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stdout',action='store_true',help='Stream the archive, avoiding a second copy on the target disk')
    parser.add_argument('--out',type=Path,default=PLATFORM/'release')
    args=parser.parse_args()
    output=args.out.resolve();output.mkdir(parents=True,exist_ok=True)
    files=[]
    for name in ['source','tools','images']:
        for path in sorted((PLATFORM/name).rglob('*')):
            relative=path.relative_to(PLATFORM)
            if path.is_file() and allowed(relative):files.append((path,str(relative)))
    for name in ['build-summary.json','image-inventory.json','workload-build-summary.json','sdk-builder-inventory.json']:
        path=PLATFORM/name
        if path.is_file():files.append((path,name))
    cfg=json.loads((ROOT/'bin/demo/config.vm-local.json').read_text())
    cfg.update(workspaceRoot='../..',results='results',build='bin/demo/build',references='bin/demo/references',deploymentEvidence='bin/demo/environment.json',
               topology='Configured TCP targets; physical separation not validated',sourceBuildEnabled=True)
    cfg.pop('hostResults',None)
    for backend in cfg['backends'].values():
        for key in ['serverLogFile','runtimeLogPid','forwardPid','sourceBuildEvidence','sourceRunId','targets','endpointNames','computeEndpoint','observationURL','poolSelector']:
            backend.pop(key,None)
        backend.update(runtimeKubeconfig='../credentials/remote-runtime-reader.json',runtimeExternal=True)
    additions={'source/demo/config.vm-local.template.json':json.dumps(cfg,indent=2)+'\n',
               'OFFLINE_README.txt':'''Linux ARM64 / Ubuntu 22.04 offline platform\n1. Extract into an empty directory.\n2. Run bash source/deploy/vm-local/install.sh --check.\n3. Copy targets.json to targets.local.json and set reachable hardware Runtime addresses and observation ports in that local override.\n4. Optionally supply credentials/remote-runtime-reader.json for remote native logs (read-only access). No credential or old Kubernetes identity is included.\n5. Run bash source/deploy/vm-local/install.sh (sudo is used only on this target machine).\n6. Run bash source/deploy/vm-local/platform.sh.\nUse install.sh --rebuild to compile the Controller and CLI images locally with the included source, vendor tree, build images and toolchain.\nBusiness workload/client/Runtime images are imported reviewed artifacts; vendor SDK kernel compilers are not included. Hardware Runtime servers require the matching host driver/SDK and physical device, and remain on their accelerator host.\nEach control plane has its own Lease ledger. For this topology, submit physical-card work only through the selected VM control plane; do not allocate the same cards concurrently through another control plane.\n'''}
    target_path=PLATFORM/('targets.json.active' if (PLATFORM/'targets.json.active').is_file() else 'targets.json')
    additions['targets.json']=target_path.read_text()
    if (PLATFORM/'images/sdk-builder-images.tar.gz').is_file():
        additions['OFFLINE_README.txt']=additions['OFFLINE_README.txt'].replace(
            'Business workload/client/Runtime images are imported reviewed artifacts; vendor SDK kernel compilers are not included.',
            'CoreX 4.4.0 and Neuware 3.5.2 SDK builder images are included for the five business apps (image/operators/transformer/kmeans/hold). Run source/bin/demo/venv/bin/python source/deploy/vm-local/build_workloads.py inside the installed target to rebuild them without a GPU. install.sh --rebuild also rebuilds these business apps. SDK builders load only into Docker, not K3s. Remote client libraries, API probes and hardware Runtime images remain reviewed artifacts; they are not recompiled by this command. The SDK subset omits unrelated math/debugger/MLIR components and is not a full vendor development installation.')
    if (ROOT/'deploy/vm-local/run_source.py').is_file():
        additions['OFFLINE_README.txt']+='\nSource tasks (image/kmeans/transformer) in this installation use preflight, compatible target selection, fresh compilation and immutable per-run images. The workbench and run-source share the same entry. API probes are prebuilt. --reuse-image explicitly skips compilation. To compile only: platform.sh build-workloads --backends corex --apps image. A new application requires its own build and launch integration.\n'
    additions['OFFLINE_README.txt']+='\nOnly targets.local.json controls client network topology. Configure one backend or several compatible Endpoints; offline targets do not block healthy ones. After edits, run platform.sh configure --apply. The generated config is not an additional topology input.\nHost VM settings are selected with ACCELERATOR_VM_CONFIG or ACCELERATOR_LAB_ROOT. This application bundle contains no VM identity. For a cold move of an existing VM use deploy/vm-lab/transfer.py; that preserves guest identity and requires stopping the source.\nPlan drain/uninstall with platform.sh drain or platform.sh uninstall; apply with --execute. Drain cordons pools and waits; it never cancels workloads. Uninstall retains data, results and hardware-host drivers/Runtime.\n'
    manifest={'architecture':'linux/arm64','os':'Ubuntu 22.04','credentialsIncluded':False,
              'build':json.loads((PLATFORM/'build-summary.json').read_text()),
              'files':{name:sha(path) for path,name in files}}
    additions['PACKAGE_MANIFEST.json']=json.dumps(manifest,indent=2)+'\n'
    checks={**manifest['files'],**{name:hashlib.sha256(value.encode()).hexdigest() for name,value in additions.items()}}
    additions['SHA256SUMS']=''.join(digest+'  '+name+'\n' for name,digest in sorted(checks.items()))
    archive=output/'accelerator-platform-arm64-ubuntu22.04.tar.gz'
    with contextlib.ExitStack() as stack:
        if args.stdout:
            compressed=stack.enter_context(gzip.GzipFile(fileobj=sys.stdout.buffer,mode='wb',compresslevel=1))
            tar=stack.enter_context(tarfile.open(fileobj=compressed,mode='w|',dereference=True))
        else:
            tar=stack.enter_context(tarfile.open(archive,'w:gz',compresslevel=1,dereference=True))
        for path,name in files:tar.add(path,arcname=name,recursive=False)
        for name,value in additions.items():
            data=value.encode();info=tarfile.TarInfo(name);info.size=len(data);info.mode=0o644
            tar.addfile(info,io.BytesIO(data))
    if args.stdout:
        print('Offline archive streamed; calculate its SHA256 on the receiving machine.',file=sys.stderr)
        return
    digest=sha(archive)
    (output/'SHA256SUMS').write_text(digest+'  '+archive.name+'\n')
    (output/'PACKAGE_MANIFEST.json').write_text(additions['PACKAGE_MANIFEST.json'])
    print(json.dumps({'archive':str(archive),'bytes':archive.stat().st_size,'sha256':digest,'credentialsIncluded':False}),flush=True)


if __name__=='__main__':main()
