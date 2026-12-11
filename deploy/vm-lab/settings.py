"""Host-only VM settings. All relative asset paths are based on vm-config.json."""
import json
import os
from pathlib import Path
import shutil

REPO = Path(__file__).resolve().parents[2]


def lab_root():
    if os.environ.get('ACCELERATOR_VM_CONFIG'):
        return Path(os.environ['ACCELERATOR_VM_CONFIG']).expanduser().resolve().parent
    if os.environ.get('ACCELERATOR_LAB_ROOT'):
        return Path(os.environ['ACCELERATOR_LAB_ROOT']).expanduser().resolve()
    current = REPO/'dist/vm-lab'
    legacy = REPO/'dist/ubuntu-client-vm-20261210'
    return current if current.exists() or not legacy.exists() else legacy


LAB = lab_root()
CONFIG = Path(os.environ.get('ACCELERATOR_VM_CONFIG', LAB/'vm-config.json')).expanduser().resolve()


def config(filename=None):
    selected=Path(filename).expanduser().resolve() if filename is not None else CONFIG
    cfg = json.loads(selected.read_text())
    def path(value):
        p = Path(value).expanduser()
        return str((selected.parent/p).resolve() if not p.is_absolute() else p)
    for key in ('disk', 'firmwareCode', 'firmwareVars', 'seed', 'sshKey', 'knownHosts', 'qemuData', 'qemuModules','pciBindings'):
        if cfg.get(key):cfg[key] = path(cfg[key])
    cfg.setdefault('knownHosts', str(selected.parent/'ssh-known-hosts'))
    for key in ('qemu', 'qemuImg'):
        if cfg.get(key):
            cfg[key] = path(cfg[key]) if '/' in cfg[key] else shutil.which(cfg[key]) or cfg[key]
    if cfg.get('libraryPath'):
        cfg['libraryPath'] = ':'.join(path(part) for part in cfg['libraryPath'].split(':') if part)
    for disk in cfg.get('extraDisks', []):disk['file'] = path(disk['file'])
    return cfg


def guest_root(cfg=None):
    cfg = cfg if cfg is not None else config()
    user = cfg.get('sshUser', 'ubuntu')
    home = '/root' if user == 'root' else '/home/'+user
    return cfg.get('platformRoot', home+'/accelerator-platform-local')


def server_config():
    if os.environ.get('ACCELERATOR_SERVER_CONFIG'):
        return Path(os.environ['ACCELERATOR_SERVER_CONFIG']).expanduser().resolve()
    if CONFIG.exists() and config().get('serverConfig'):
        p = Path(config()['serverConfig'])
        return (CONFIG.parent/p).resolve()
    for p in (LAB/'platform/config.host.json', LAB/'local-platform/config.host.json', REPO/'bin/demo/config.local.json'):
        if p.is_file():return p
    raise ValueError('Set ACCELERATOR_SERVER_CONFIG to this server\'s local Runtime configuration')
