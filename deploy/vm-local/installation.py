"""Installation paths are target-local; no VM or developer home is assumed."""
import argparse
import json
import os
from pathlib import Path
import socket

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = Path(os.environ.get('ACCELERATOR_PLATFORM_ROOT', ROOT.parent)).expanduser().resolve()


def settings():
    path = PLATFORM/'installation.json'
    current = json.loads(path.read_text()) if path.is_file() else {}
    defaults = {
        'dockerSocket': '/run/accelerator-build-docker.sock',
        'dockerData': '/var/lib/accelerator-build-docker',
        'k3sData': '/var/lib/accelerator-vm-k3s',
        'nodeName': socket.gethostname().split('.')[0],
        'clusterCIDR': '10.52.0.0/16', 'serviceCIDR': '10.53.0.0/16', 'clusterDNS': '10.53.0.10',
    }
    envs = {'dockerSocket': 'ACCELERATOR_DOCKER_SOCKET', 'dockerData': 'ACCELERATOR_DOCKER_DATA_DIR',
            'k3sData': 'ACCELERATOR_K3S_DATA_DIR', 'nodeName': 'ACCELERATOR_NODE_NAME',
            'clusterCIDR': 'ACCELERATOR_CLUSTER_CIDR', 'serviceCIDR': 'ACCELERATOR_SERVICE_CIDR',
            'clusterDNS': 'ACCELERATOR_CLUSTER_DNS'}
    result = {k: os.environ.get(envs[k], current.get(k, v)) for k, v in defaults.items()}
    for key in ('dockerSocket', 'dockerData', 'k3sData'):
        if not Path(result[key]).is_absolute():raise ValueError(key+' must be an absolute target-local path')
    result.update(platformRoot=str(PLATFORM), sourceRoot=str(ROOT))
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--value', choices=list(settings()))
    p.add_argument('--record', action='store_true')
    args = p.parse_args()
    value = settings()
    if args.record:
        (PLATFORM/'installation.json').write_text(json.dumps(value, indent=2)+'\n')
    print(value[args.value] if args.value else json.dumps(value, indent=2))


if __name__ == '__main__':main()
