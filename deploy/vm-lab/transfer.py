#!/usr/bin/env python3
"""Export a stopped VM as independent qcow2 disks; import using target-local QEMU."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from settings import config, guest_root
from vmctl import running, state
from pci_devices import requirements


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(4*1024*1024), b''):h.update(block)
    return h.hexdigest()


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2)+'\n')


def export_vm(destination, dry_run=False):
    cfg = config()
    live = running(state())
    requirement_error=None
    try:required=requirements(cfg)
    except (ValueError,KeyError) as error:required=[];requirement_error=str(error)
    plan = dict(action='export', destination=str(destination), running=live,
                canExport=not live and not cfg.get('hostFilesystemSharing') and requirement_error is None,
                disks=1+len(cfg.get('extraDisks', [])), privateSSHKeyIncluded=False,
                hostDeviceBindingsIncluded=False,physicalDeviceStateIncluded=False,
                requiresDestinationPCIRebind=bool(required),configurationError=requirement_error,
                guestIdentity='Preserved: move this deployment, do not run source and destination concurrently')
    print(json.dumps(plan, indent=2), flush=True)
    if dry_run:return plan
    if live:raise ValueError('VM is running. Drain workloads and use vmctl.py stop before a cold export.')
    if cfg.get('hostFilesystemSharing'):raise ValueError('Cold export does not include host filesystem sharing')
    if requirement_error:raise ValueError(requirement_error)
    destination = Path(destination).resolve()
    destination.mkdir(mode=0o700)  # Never overwrite a previous bundle.
    env = dict(os.environ)
    if cfg.get('libraryPath'):env['LD_LIBRARY_PATH'] = cfg['libraryPath']
    qemu_img = cfg.get('qemuImg') or str(Path(cfg['qemu']).with_name('qemu-img'))
    if not Path(qemu_img).is_file():qemu_img = shutil.which('qemu-img') or qemu_img
    public = {k: cfg[k] for k in ('name', 'architecture', 'vcpus', 'memoryMiB', 'diskGiB',
              'sshHost', 'sshPort', 'sshUser', 'mac', 'platformRoot', 'platformNodeName',
              'machine', 'cpu', 'topology', 'devicePassthrough', 'hostFilesystemSharing',
              'serverBackend', 'tcpForwards') if k in cfg}
    public['platformRoot'] = guest_root(cfg)
    if required:
        # Preserve the card capabilities, never the source host's BDF/group,
        # local binding file, driver ownership or live device state.
        public['pciDevices']=required
        public['pciBindings']='pci-bindings.local.json'
    disks = [('disk', cfg['disk'], 'qcow2', 'system.qcow2')]
    for index, disk in enumerate(cfg.get('extraDisks', [])):
        disks.append((None, disk['file'], disk['format'], f'data-{index}.qcow2'))
    public['extraDisks'] = []
    for index, (key, source, fmt, name) in enumerate(disks):
        # convert resolves the entire backing chain. Copying just the overlay
        # would leave a hidden dependency on the original host/base image.
        subprocess.run([qemu_img, 'convert', '-f', fmt, '-O', 'qcow2', source, str(destination/name)], env=env, check=True)
        info = json.loads(subprocess.run([qemu_img, 'info', '--output=json', str(destination/name)], env=env, check=True, capture_output=True, text=True).stdout)
        if info.get('backing-filename'):raise RuntimeError('Exported disk still has an external backing file')
        if key:public[key] = name
        else:
            extra = {k: v for k, v in cfg['extraDisks'][index-1].items() if k != 'file'}
            public['extraDisks'].append(dict(extra, file=name, format='qcow2'))
    for key, name in [('firmwareCode', 'firmware-code.fd'), ('firmwareVars', 'firmware-vars.fd'), ('seed', 'seed.iso')]:
        if cfg.get(key):
            shutil.copyfile(cfg[key], destination/name)
            public[key] = name
    write(destination/'vm-template.json', public)
    manifest = dict(schemaVersion=1, architecture=cfg['architecture'], guestIdentityPreserved=True,
                    privateSSHKeyIncluded=False,hostDeviceBindingsIncluded=False,physicalDeviceStateIncluded=False,
                    requiresDestinationPCIRebind=bool(required),
                    files={p.name: sha(p) for p in sorted(destination.iterdir()) if p.is_file()})
    write(destination/'VM_BUNDLE.json', manifest)
    print('Cold VM bundle ready: '+str(destination), flush=True)
    return manifest


def validate_bundle(bundle):
    bundle = Path(bundle).resolve()
    manifest = json.loads((bundle/'VM_BUNDLE.json').read_text())
    if manifest.get('schemaVersion') != 1:raise ValueError('Unsupported VM bundle schema')
    if 'vm-template.json' not in manifest.get('files', {}):raise ValueError('Unchecked VM template')
    aliases = {'arm64': 'aarch64', 'amd64': 'x86_64'}
    if aliases.get(manifest['architecture'], manifest['architecture']) != aliases.get(platform.machine(), platform.machine()):
        raise ValueError('KVM import requires matching host CPU architecture: '+manifest['architecture'])
    for name, expected in manifest['files'].items():
        path = bundle/name
        if Path(name).name != name or path.is_symlink() or not path.is_file():
            raise ValueError('Invalid bundle file: '+name)
        if sha(path) != expected:raise ValueError('VM bundle checksum mismatch: '+name)
    cfg = json.loads((bundle/'vm-template.json').read_text())
    required=requirements(cfg)
    if required and (cfg.get('pciBindings')!='pci-bindings.local.json' or 'pci-bindings.local.json' in manifest['files']):
        raise ValueError('Bundle must require a new destination-local PCI binding file')
    for name in [cfg['disk'], *(cfg[k] for k in ('firmwareCode', 'firmwareVars', 'seed') if k in cfg), *(d['file'] for d in cfg.get('extraDisks', []))]:
        if name not in manifest['files']:raise ValueError('Unchecked VM asset: '+name)
    return manifest, cfg


def import_vm(bundle, destination, ssh_key, qemu=None, ssh_port=None, dry_run=False):
    bundle, destination, ssh_key = Path(bundle).resolve(), Path(destination).resolve(), Path(ssh_key).expanduser().resolve()
    manifest, cfg = validate_bundle(bundle)
    if not ssh_key.is_file():raise ValueError('Supply the existing guest SSH private key separately via --ssh-key')
    architecture={'arm64':'aarch64','amd64':'x86_64'}.get(manifest['architecture'],manifest['architecture'])
    executable = qemu or 'qemu-system-'+architecture
    executable = shutil.which(executable)
    if not executable:raise ValueError('Install matching QEMU on the destination, or provide --qemu')
    cfg.update(qemu=executable, sshKey=str(ssh_key), knownHosts='ssh-known-hosts', sshHost='127.0.0.1')
    if ssh_port is not None:cfg['sshPort'] = ssh_port
    print(json.dumps(dict(action='import', destination=str(destination), config=cfg,
                         sourceMustRemainStopped=True, executed=not dry_run), indent=2), flush=True)
    if dry_run:return cfg
    destination.mkdir(mode=0o700)
    for name in manifest['files']:
        if name == 'vm-template.json':continue
        subprocess.run(['cp', '--sparse=always', '--reflink=auto', '--', str(bundle/name), str(destination/name)], check=True)
    write(destination/'vm-config.json', cfg)
    # No PID, QMP socket, old known_hosts, host key, or process state is copied.
    print('Imported. Select this directory with ACCELERATOR_LAB_ROOT, then use vmctl.py start.', flush=True)
    return cfg


def main():
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest='action', required=True)
    s = subs.add_parser('export');s.add_argument('--out', type=Path, required=True);s.add_argument('--dry-run', action='store_true')
    s = subs.add_parser('import');s.add_argument('bundle', type=Path);s.add_argument('--out', type=Path, required=True)
    s.add_argument('--ssh-key', type=Path, required=True);s.add_argument('--qemu');s.add_argument('--ssh-port', type=int)
    s.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    if args.action == 'export':export_vm(args.out, args.dry_run)
    else:import_vm(args.bundle, args.out, args.ssh_key, args.qemu, args.ssh_port, args.dry_run)


if __name__ == '__main__':main()
