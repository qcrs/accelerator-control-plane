#!/usr/bin/env python3
"""Install a checked offline server payload inside its own fresh VM."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile

from serverctl import read_config,environment,build_driver,status


def image_inventory(root,cfg):
    inventory=json.loads((root/'images/inventory.json').read_text())
    expected={cfg['serverImage'],cfg['sdkBuilderImage']}
    if len(inventory)!=2 or {image['tag'] for image in inventory}!=expected:
        raise ValueError('A server payload must contain only its Runtime and SDK builder images')
    with tarfile.open(root/'images/runtime-and-algorithms.tar') as archive:
        manifest=json.load(archive.extractfile('manifest.json'))
    tags=[tag for image in manifest for tag in image.get('RepoTags',[])]
    if len(manifest)!=2 or len(tags)!=2 or set(tags)!=expected:
        raise ValueError('Image archive differs from the two-image server inventory; rebuild the payload')
    return inventory


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--config',required=True);args=parser.parse_args()
    cfg=read_config(args.config);root=Path(cfg['root'])
    if os.geteuid()!=0 or socket.gethostname()!=cfg['expectedHostname'] or os.uname().machine!='aarch64':
        raise ValueError('Run only as root inside the expected ARM64 guest; host installation refused')
    (root/'evidence').mkdir(exist_ok=True)
    manifest=json.loads((root/'PAYLOAD_MANIFEST.json').read_text())
    for name,target in manifest.get('symlinks',{}).items():
        if not (root/name).is_symlink() or os.readlink(root/name)!=target:raise ValueError('Payload link differs: '+name)
    for name,expected in manifest['files'].items():
        h=hashlib.sha256()
        with (root/name).open('rb') as stream:
            for block in iter(lambda:stream.read(4*1024*1024),b''):h.update(block)
        if h.hexdigest()!=expected:raise ValueError('Payload checksum mismatch: '+name)
    print('PAYLOAD_CHECKSUMS PASS',flush=True)
    images=image_inventory(root,cfg)
    selected=[]
    for deb in sorted((root/'debs').glob('*.deb')):
        fields=subprocess.check_output(['dpkg-deb','-f',str(deb),'Package','Version'],text=True).splitlines()
        package=fields[0].removeprefix('Package: ');version=fields[1].removeprefix('Version: ')
        current=subprocess.run(['dpkg-query','-W','-f=${Status}\n${Version}',package],capture_output=True,text=True)
        rows=current.stdout.splitlines()
        installed=current.returncode==0 and rows and rows[0]=='install ok installed'
        if installed and subprocess.run(['dpkg','--compare-versions',rows[-1],'ge',version]).returncode==0:continue
        selected.append(str(deb))
    env=dict(os.environ,DEBIAN_FRONTEND='noninteractive')
    if selected:
        subprocess.run(['dpkg','--force-confdef','--force-confold','--unpack',*selected],env=env,check=True)
        subprocess.run(['dpkg','--configure','-a'],env=env,check=True)
    sdk=Path(cfg['sdkRoot'])
    if not sdk.exists():subprocess.run(['tar','-xzf',str(root/'sdk.tar.gz'),'-C','/usr/local'],check=True)
    alias=Path('/usr/local')/cfg['backendAlias']
    if alias.is_symlink() and alias.resolve()!=sdk:raise ValueError('SDK alias belongs to another installation')
    if not alias.exists():alias.symlink_to(sdk.name)
    subprocess.run(['tar','-xzf',str(root/'driver-source.tar.gz'),'-C','/usr/src'],check=True)
    firmware=root/'firmware'
    if firmware.is_dir():shutil.copytree(firmware,'/lib/firmware',dirs_exist_ok=True)
    for rule in (root/'udev').glob('*.rules'):shutil.copy2(rule,Path('/etc/udev/rules.d')/rule.name)
    Path('/etc/ld.so.conf.d/accelerator-native.conf').write_text(str(sdk/'lib64')+'\n'+str(sdk/'lib')+'\n')
    subprocess.run(['ldconfig'],check=True)
    (root/'installation.json').write_text(json.dumps({'dockerSocket':cfg['dockerSocket'],'dockerData':cfg['dockerData']},indent=2)+'\n')
    tools=root/'tools';script=root/'source/deploy/remote-server/serverctl.py'
    docker_unit=f'''[Unit]
Description=Accelerator server Docker engine
After=network.target
[Service]
Type=notify
Environment="PATH={tools}/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
Environment="LD_LIBRARY_PATH={tools}/lib"
ExecStart={tools}/bin/dockerd --host=unix://{cfg['dockerSocket']} --data-root={cfg['dockerData']} --exec-root=/run/accelerator-server-docker --pidfile=/run/accelerator-server-docker.pid --group=ubuntu --iptables=false --bridge=none --ip-forward=false --ip-masq=false
Delegate=yes
KillMode=process
LimitNOFILE=1048576
Restart=on-failure
[Install]
WantedBy=multi-user.target
'''
    runtime_unit=f'''[Unit]
Description=Native {cfg['backend']} Runtime; waits for a real device
Requires=accelerator-server-docker.service
After=accelerator-server-docker.service
[Service]
Environment="PATH={sdk}/bin:{tools}/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
Environment="LD_LIBRARY_PATH={sdk}/lib64:{sdk}/lib:{tools}/lib"
ExecCondition=/usr/bin/python3 {script} --config {root}/server.json check-device
ExecStart=/usr/bin/python3 {script} --config {root}/server.json foreground
ExecStop=-{tools}/bin/docker --host=unix://{cfg['dockerSocket']} stop -t 20 {cfg['containerName']}
TimeoutStopSec=30
Restart=on-failure
RestartSec=10
[Install]
WantedBy=multi-user.target
'''
    unit_root=Path('/etc/systemd/system')
    for name,content in [('accelerator-server-docker.service',docker_unit),('accelerator-runtime.service',runtime_unit)]:
        path=unit_root/name
        if path.exists() and str(root) not in path.read_text():raise ValueError('Unit belongs to another installation: '+name)
        path.write_text(content)
    (unit_root/'accelerator-runtime.path').write_text('[Unit]\nDescription=Start Runtime when native device nodes appear\n[Path]\n'+
                ''.join('PathExistsGlob='+pattern+'\n' for pattern in cfg['deviceGlobs'])+'Unit=accelerator-runtime.service\n[Install]\nWantedBy=multi-user.target\n')
    subprocess.run(['systemctl','daemon-reload'],check=True)
    subprocess.run(['systemctl','enable','--now','accelerator-server-docker.service'],check=True)
    docker_env=environment(cfg)
    subprocess.run(['docker','info'],env=docker_env,check=True,stdout=subprocess.DEVNULL)
    subprocess.run(['docker','load','-i',str(root/'images/runtime-and-algorithms.tar')],env=docker_env,check=True)
    for image in images:
        actual=json.loads(subprocess.check_output(['docker','image','inspect',image['tag']],env=docker_env,text=True))[0]
        if actual['Id']!=image['imageID']:raise ValueError('Imported image differs: '+image['tag'])
    subprocess.run(['bash','demo/bootstrap.sh','--offline'],cwd=root/'source',env=docker_env,check=True)
    driver_result=build_driver(cfg)
    subprocess.run(['systemctl','enable','--now','accelerator-runtime.path'],check=True)
    subprocess.run(['systemctl','enable','accelerator-runtime.service'],check=True)
    subprocess.run(['systemctl','start','accelerator-runtime.service'],check=True)
    result=status(cfg);result.update(driverBuild='PASS' if driver_result==0 else 'FAIL',
               installed=True,imagesVerified=True,sourceAlgorithmsIncluded=True,controllerInstalled=False)
    (root/'evidence/install-result.json').write_text(json.dumps(result,indent=2)+'\n')
    print('SERVER_PREPARED '+json.dumps(result),flush=True)
    return 0 if driver_result==0 else 2


if __name__=='__main__':sys.exit(main())
