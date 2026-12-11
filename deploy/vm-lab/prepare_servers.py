#!/usr/bin/env python3
"""Prepare independent device-free CoreX/MLU KVM servers and offline payloads."""
import argparse
import concurrent.futures
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import tarfile
import uuid

from settings import config as client_config,LAB as CLIENT_LAB,REPO,server_config
from vmctl import ssh_args


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(4*1024*1024),b''):h.update(block)
    return h.hexdigest()


def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,indent=2)+'\n')


def stage_images(images,backend,host_cfg):
    """Export only the Runtime and its SDK builder, including inherited layers."""
    images=Path(images);images.mkdir(parents=True,exist_ok=True)
    tags=[(host_cfg['serverImage'],'runtime'),
          ('corex-sdk-builder:4.4.0-arm64' if backend=='corex' else 'mlu-sdk-builder:3.5.2-arm64','sdk-builder')]
    inventory=[]
    for tag,role in tags:
        item=json.loads(subprocess.check_output(['docker','image','inspect',tag],text=True))[0]
        if item['Architecture']!='arm64':raise ValueError('Incompatible image architecture: '+tag)
        inventory.append(dict(tag=tag,role=role,imageID=item['Id'],bytes=item['Size'],architecture=item['Architecture']))
    archive=images/'runtime-and-algorithms.tar';partial=archive.with_suffix('.tar.partial')
    # Rebuild even when an older archive exists; otherwise a new inventory can
    # silently accompany the previous seven-image payload.
    subprocess.run(['docker','save','-o',partial,*[tag for tag,_ in tags]],check=True)
    partial.replace(archive)
    write(images/'inventory.json',inventory)
    return inventory


def package_payload(directory,backend,cfg):
    payload=directory/'payload'
    files={str(p.relative_to(payload)):sha(p) for p in sorted(payload.rglob('*')) if p.is_file() and not p.is_symlink() and p.name!='PAYLOAD_MANIFEST.json'}
    links={str(p.relative_to(payload)):os.readlink(p) for p in payload.rglob('*') if p.is_symlink()}
    write(payload/'PAYLOAD_MANIFEST.json',{'files':files,'symlinks':links,'backend':backend,'expectedHostname':cfg['name']})
    archive=directory/'server-payload.tar.gz';partial=archive.with_suffix('.gz.partial')
    if shutil.which('pigz'):
        subprocess.run(['tar','-I','pigz -1 -p 4','-cf',partial,'-C',payload,
                        *[path.name for path in sorted(payload.iterdir())]],check=True)
    else:
        with tarfile.open(partial,'w:gz',compresslevel=1) as tar:
            for path in sorted(payload.iterdir()):tar.add(path,arcname=path.name)
    partial.replace(archive)
    record=dict(vm=cfg,payloadSHA256=sha(archive),payloadBytes=archive.stat().st_size,guestInstallValidated=False,
                diskBackingFile=None,privateKeyIncludedInPayload=False,physicalDeviceValidated=False)
    write(directory/'PREPARATION.json',record)
    return record


def copied_tree(source,destination):
    shutil.copytree(source,destination,symlinks=True,dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__','.git','*.pyc'))


def source_files(destination):
    files=subprocess.check_output(['git','ls-files','--cached','--others','--exclude-standard','-z'],cwd=REPO).decode().split('\0')
    for name in files:
        if not name:continue
        p=Path(name)
        if any(part in {'.git','dist','bin','vendor','evidence','credentials','secrets','__pycache__'} for part in p.parts):continue
        if '.local.' in p.name or p.suffix in {'.key','.pem','.kubeconfig','.pyc','.env'}:continue
        source=REPO/p
        if not source.is_file():continue
        target=destination/p;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target)
    for name in ['wheels','references']:
        copied_tree(REPO/'bin/demo'/name,destination/'bin/demo'/name)
    shutil.copy2(REPO/'bin/demo/get-pip.py',destination/'bin/demo/get-pip.py')


def disk_and_identity(directory,backend,args):
    path=directory/'vm-config.json'
    if path.exists():
        cfg=json.loads(path.read_text())
        if cfg.get('serverBackend')!=backend:raise ValueError('Directory belongs to another VM')
        return cfg
    original=client_config();qemu_root=Path(original['qemu']).parents[2]
    copied_tree(qemu_root,directory/'tools/qemu')
    copied_tree(CLIENT_LAB/'tools-root',directory/'tools/host')
    libs=':'.join('tools/'+group+'/'+sub for group in ['host','qemu'] for sub in ['usr/lib/aarch64-linux-gnu','lib/aarch64-linux-gnu'])
    env=dict(os.environ,LD_LIBRARY_PATH=':'.join(str(directory/p) for p in libs.split(':')))
    qemu_img=directory/'tools/host/usr/bin/qemu-img'
    source=json.loads((CLIENT_LAB/'cloud-image-source.json').read_text())
    base=CLIENT_LAB/'downloads/jammy-server-cloudimg-arm64.img'
    if sha(base)!=source['sha256']:raise ValueError('Cloud image differs from its previously verified signed manifest')
    disk=directory/'system.qcow2'
    if not disk.exists():
        subprocess.run([qemu_img,'convert','-f','qcow2','-O','qcow2',base,disk],env=env,check=True)
        subprocess.run([qemu_img,'resize',disk,str(args.disk_gib)+'G'],env=env,check=True)
    info=json.loads(subprocess.check_output([qemu_img,'info','--output=json',disk],env=env,text=True))
    if info.get('backing-filename'):raise ValueError('New server disk must be independent')
    (directory/'keys').mkdir(mode=0o700,exist_ok=True);key=directory/'keys/ssh-server-key'
    if not key.exists():subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-C','accelerator-'+backend+'-server','-f',key],check=True)
    key.chmod(0o600);public=key.with_name(key.name+'.pub').read_text().strip()
    token=uuid.uuid4();name='accelerator-'+backend+'-server-vm';mac='52:54:00:'+':'.join(token.hex[i:i+2] for i in [0,2,4])
    seed=directory/'cloud-init';seed.mkdir(exist_ok=True)
    user={'hostname':name,'manage_etc_hosts':True,'users':[{'name':'ubuntu','groups':['sudo'],'shell':'/bin/bash',
          'sudo':'ALL=(ALL) NOPASSWD:ALL','lock_passwd':True,'ssh_authorized_keys':[public]}],
          'ssh_pwauth':False,'disable_root':True,'package_update':False,'package_upgrade':False,
          'runcmd':[['sh','-c','printf ready > /var/tmp/accelerator-server-ready']]}
    (seed/'user-data').write_text('#cloud-config\n'+json.dumps(user,indent=2)+'\n')
    (seed/'meta-data').write_text('instance-id: iid-'+name+'-'+token.hex+'\nlocal-hostname: '+name+'\n')
    (seed/'network-config').write_text(json.dumps({'version':2,'ethernets':{'server0':{
         'match':{'macaddress':mac},'set-name':'eth0','dhcp4':True,'dhcp6':False}}},indent=2)+'\n')
    subprocess.run([directory/'tools/host/usr/bin/genisoimage','-output',directory/'seed.iso','-volid','cidata','-joliet','-rock',
                    'user-data','meta-data','network-config'],cwd=seed,env=env,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    firmware=directory/'tools/host/usr/share/AAVMF'
    shutil.copy2(firmware/'AAVMF_CODE.fd',directory/'firmware-code.fd')
    shutil.copy2(firmware/'AAVMF_VARS.fd',directory/'firmware-vars.fd')
    offset=0 if backend=='corex' else 1;runtime=args.runtime_host_base_port+100*offset
    cfg={'name':name,'architecture':'aarch64','vcpus':args.vcpus,'memoryMiB':args.memory_gib*1024,'diskGiB':args.disk_gib,
         'disk':'system.qcow2','qemu':'tools/qemu/usr/bin/qemu-system-aarch64','qemuImg':'tools/host/usr/bin/qemu-img',
         'qemuData':'tools/qemu/usr/share/qemu','qemuModules':'tools/qemu/usr/lib/aarch64-linux-gnu/qemu','libraryPath':libs,
         'firmwareCode':'firmware-code.fd','firmwareVars':'firmware-vars.fd','seed':'seed.iso','sshHost':'127.0.0.1',
         'sshPort':args.ssh_base_port+offset,'sshUser':'ubuntu','sshKey':'keys/ssh-server-key','knownHosts':'ssh-known-hosts',
         'mac':mac,'platformRoot':'/opt/accelerator-server','serverBackend':backend,'devicePassthrough':False,'hostFilesystemSharing':False,
         'topology':'Independent native Runtime server VM; no physical accelerator attached; not registered in the active client cluster',
         'tcpForwards':[{'hostAddress':'127.0.0.1','hostPort':runtime,'guestPort':50051},
                        {'hostAddress':'127.0.0.1','hostPort':runtime+1,'guestPort':50052}]}
    write(path,cfg);write(directory/'base-image-origin.json',source)
    return cfg


def stage(directory,backend,cfg,args):
    payload=directory/'payload';payload.mkdir(exist_ok=True)
    root='/opt/accelerator-server';host_cfg=json.loads(server_config().read_text())['backends'][backend]
    sdk='corex-4.4.0' if backend=='corex' else 'neuware-3.5.2'
    if not (payload/'sdk.tar.gz').exists():
        subprocess.run(['tar','-I','gzip -1','-cf',payload/'sdk.tar.gz','-C','/usr/local',sdk],check=True)
    tools=payload/'tools';(tools/'bin').mkdir(parents=True,exist_ok=True);(tools/'lib').mkdir(exist_ok=True)
    source_tools=CLIENT_LAB/'local-platform-assets/payload/tools'
    for name in ['docker','dockerd','containerd','containerd-shim-runc-v2','runc','docker-proxy','docker-init']:
        shutil.copy2(source_tools/'bin'/name,tools/'bin'/name)
    for path in (source_tools/'lib').iterdir():
        if path.name not in {'libc.so.6','libm.so.6','libpthread.so.0','libdl.so.2','librt.so.1','ld-linux-aarch64.so.1'}:shutil.copy2(path,tools/'lib'/path.name)
    (payload/'debs').mkdir(exist_ok=True)
    for deb in (directory.parent/'common/debs').glob('*.deb'):shutil.copy2(deb,payload/'debs'/deb.name)
    if not list((payload/'debs').glob('*.deb')):raise ValueError('Prepare the offline dependency closure first')
    source_files(payload/'source')
    # Keep actual native and remote binaries, not compiler intermediates/history.
    binaries=payload/'algorithms/build';binaries.mkdir(parents=True,exist_ok=True)
    for path in (REPO/'bin/demo/build').iterdir():
        if path.name.endswith(tuple(['-cpu']+(['-corex-native','-corex-remote'] if backend=='corex' else ['-mlu']))) or path.name in {'api_cases.json','driver_kernel.cubin','probe-'+backend}:
            if path.is_file():shutil.copy2(path,binaries/path.name)
    inventory=stage_images(payload/'images',backend,host_cfg)
    client_dir=payload/'clients'/backend/'lib';client_dir.parent.mkdir(parents=True,exist_ok=True)
    if not client_dir.exists():
        container=subprocess.check_output(['docker','create',host_cfg['clientImage']],text=True).strip()
        try:subprocess.run(['docker','cp',container+':/opt/'+backend+'-remote/lib',str(client_dir)],check=True)
        finally:subprocess.run(['docker','rm',container],check=True,stdout=subprocess.DEVNULL)
    materials=payload/'driver-materials';materials.mkdir(exist_ok=True)
    if backend=='corex':
        source=Path('/usr/src/corex-4.4.0')
        with tarfile.open(payload/'driver-source.tar.gz','w:gz',compresslevel=1) as tar:tar.add(source,arcname=source.name)
        shutil.copy2(args.corex_driver_installer,materials)
    elif not (payload/'driver-source.tar.gz').is_file():raise ValueError('Extract the ARM RPM and verify the Ubuntu adaptation patch before staging MLU')
    (payload/'udev').mkdir(exist_ok=True)
    if backend=='corex':(payload/'udev/99-iluvatar.rules').write_text('KERNEL=="iluvatar*", MODE="0660", GROUP="ubuntu"\n')
    image=next(i for i in inventory if i['tag']==host_cfg['serverImage'])
    server={'role':'runtime-server','backend':backend,'expectedHostname':cfg['name'],'root':root,'sdkRoot':'/usr/local/'+sdk,
       'backendAlias':'corex' if backend=='corex' else 'neuware','nativeLibrary':'/usr/local/'+sdk+'/lib64/'+('libcuda.so.1' if backend=='corex' else 'libcndrv.so'),
       'driverPackage':'corex' if backend=='corex' else 'cambricon-mlu-driver-local','driverVersion':'4.4.0' if backend=='corex' else '5.10.35',
       'driverModule':'iluvatar' if backend=='corex' else 'cambricon-drv','deviceGlobs':['/dev/iluvatar*'] if backend=='corex' else ['/dev/cambricon*'],
       'dockerSocket':'/run/accelerator-server-docker.sock','dockerData':'/var/lib/accelerator-server-docker',
       'serverImage':image['tag'],'serverImageID':image['imageID'],'sdkBuilderImage':inventory[1]['tag'],
       'containerName':'accelerator-'+backend+'-runtime',
       'bindAddress':'0.0.0.0','computePort':50051,'observationPort':50052,'physicalDeviceValidated':False}
    write(payload/'server.json',server)
    b={'model':host_cfg.get('model','Unknown'),'image':host_cfg['image'],'clientImage':host_cfg['clientImage'],
       'customImage':host_cfg['customImage'],'serverImage':host_cfg['serverImage'],'serverContainer':server['containerName'],
       'endpointName':cfg['name'],'computeEndpoint':'127.0.0.1:50051','observationURL':'http://127.0.0.1:50052/v1/observation'}
    write(payload/'config.server.json',{'workspaceRoot':root+'/source','namespace':'accelerator-server-local','systemNamespace':'accelerator-system',
           'results':root+'/results','build':root+'/algorithms/build','references':root+'/source/bin/demo/references',
           'backends':{backend:b},'topology':cfg['topology']})
    # A server has no second Kubernetes allocation ledger.
    write(payload/'installation-plan.json',dict(server=server,controllerInstalled=False,driversFromSource=True,
             algorithms=['image','operators','transformer','kmeans','hold','api'],deviceCurrentlyVisible=False))
    record=package_payload(directory,backend,cfg)
    print('PREPARED '+json.dumps(dict(backend=backend,vm=cfg['name'],sshPort=cfg['sshPort'],payloadBytes=record['payloadBytes'])),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['prepare','install','status'])
    p.add_argument('--backend',choices=['corex','mlu','both'],default='both')
    p.add_argument('--directory',type=Path,default=REPO/'dist/vm-servers')
    p.add_argument('--vcpus',type=int,default=8);p.add_argument('--memory-gib',type=int,default=16);p.add_argument('--disk-gib',type=int,default=120)
    p.add_argument('--ssh-base-port',type=int,default=2223);p.add_argument('--runtime-host-base-port',type=int,default=65151)
    p.add_argument('--corex-driver-installer',type=Path,default=Path.home()/'corex-install/corex-driver-linux64-4.4.0_aarch64_10.2.run')
    args=p.parse_args();base=args.directory.resolve();base.mkdir(parents=True,exist_ok=True)
    backends=['corex','mlu'] if args.backend=='both' else [args.backend]
    if args.action=='prepare':
        configs={}
        for backend in backends:
            directory=base/backend;directory.mkdir(exist_ok=True);configs[backend]=disk_and_identity(directory,backend,args)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda b:stage(base/b,b,configs[b],args),backends))
        return 0
    for backend in backends:
        directory=base/backend;raw=json.loads((directory/'vm-config.json').read_text())
        # ssh_args consumes paths relative to the selected VM config.
        cfg={**raw,**{k:str(directory/raw[k]) for k in ['sshKey','knownHosts']}}
        if args.action=='status':
            subprocess.run(ssh_args(cfg)+['python3 /opt/accelerator-server/source/deploy/remote-server/serverctl.py status'],check=True)
            continue
        record=json.loads((directory/'PREPARATION.json').read_text());archive=directory/'server-payload.tar.gz'
        if sha(archive)!=record['payloadSHA256']:raise ValueError('Payload changed after preparation')
        root='/opt/accelerator-server'
        actual=subprocess.check_output(ssh_args(cfg)+['hostname'],text=True).strip()
        if actual!=raw['name']:raise ValueError('SSH reached another machine; refusing to write the server payload')
        subprocess.run(ssh_args(cfg)+['cloud-init status --wait'],check=True,timeout=240)
        subprocess.run(ssh_args(cfg)+['sudo mkdir -p '+root],check=True)
        with archive.open('rb') as stream:
            subprocess.run(ssh_args(cfg)+['sudo tar --no-same-owner -xzf - -C '+root],stdin=stream,check=True,timeout=1200)
        result=subprocess.run(ssh_args(cfg)+['sudo python3 '+root+'/source/deploy/remote-server/install.py --config '+root+'/server.json'],
                   text=True,stdout=(directory/'guest-install.log').open('w'),stderr=subprocess.STDOUT,timeout=1800)
        subprocess.run(ssh_args(cfg)+['sudo mkdir -p '+root+'/results && sudo chown -R ubuntu:ubuntu '+root+'/source '+root+'/algorithms '+root+'/results'],check=True)
        print(backend+' guest installation exit: '+str(result.returncode),flush=True)
        if result.returncode:raise RuntimeError('Inspect '+str(directory/'guest-install.log'))
    return 0


if __name__=='__main__':raise SystemExit(main())
