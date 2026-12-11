"""Derive client connection and placement settings from the Endpoint registry.

The registry is the source of network topology; the existing demo configuration
supplies images and application assets. No KVM or host filesystem is required.
"""
import copy
import hashlib
import json
from urllib.parse import urlsplit

COMPATIBILITY_LABEL = 'accelerator.qcrs.io/deployment-compatibility'
POOL_LABEL = 'accelerator.qcrs.io/pool-name'
DRIVERS = {'corex-remote': 'corex', 'mlu-remote': 'mlu'}


def split_address(address):
    if not isinstance(address, str) or any(c.isspace() for c in address):
        raise ValueError('Runtime address must be host:port (IPv6: [address]:port)')
    try:
        parsed = urlsplit('//'+address)
        host, port = parsed.hostname, parsed.port
    except ValueError as error:
        raise ValueError('Invalid Runtime address: '+address) from error
    if not host or port is None or not 0 < port <= 65535 or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        raise ValueError('Runtime address must be host:port: '+address)
    if ':' in host and not address.startswith('['):
        raise ValueError('IPv6 Runtime addresses require brackets: '+address)
    return host, port


def observation_url(address, port):
    host, _ = split_address(address)
    try:
        number = int(port)
    except (TypeError, ValueError) as error:
        raise ValueError('observationPort must be an integer') from error
    if not 0 < number <= 65535:
        raise ValueError('observationPort must be between 1 and 65535')
    return 'http://'+('['+host+']' if ':' in host else host)+':'+str(number)+'/v1/observation'


def matches(labels, selector):
    if any(labels.get(k) != v for k, v in selector.get('matchLabels', {}).items()):
        return False
    for rule in selector.get('matchExpressions', []):
        key, op, values = rule['key'], rule['operator'], rule.get('values', [])
        if op not in {'In', 'NotIn', 'Exists', 'DoesNotExist'}:
            raise ValueError('Unsupported selector operator: '+op)
        if op == 'In' and (key not in labels or labels[key] not in values):return False
        if op == 'NotIn' and key in labels and labels[key] in values:return False
        if op == 'Exists' and key not in labels:return False
        if op == 'DoesNotExist' and key in labels:return False
    return True


def render(template, registry):
    """Return generated config and registry with actual pool compatibility labels.

    One backend currently uses one SDK/client ABI. Multiple endpoints in that
    compatible group are supported; different ABIs must use separate deployments.
    Reject ambiguous configurations instead of silently mixing compiled programs.
    """
    value, registry = copy.deepcopy(template), copy.deepcopy(registry)
    if registry.get('kind') != 'List' or not isinstance(registry.get('items'), list):
        raise ValueError('targets must be a Kubernetes List of Provider/Pool/Endpoint resources')
    objects = {}
    for item in registry['items']:
        kind, name = item.get('kind'), item.get('metadata', {}).get('name')
        if kind not in {'AcceleratorProvider', 'AcceleratorPool', 'AcceleratorEndpoint'} or not name:
            raise ValueError('targets may contain only named Provider/Pool/Endpoint resources')
        if (kind, name) in objects:
            raise ValueError('Duplicate target resource: '+kind+'/'+name)
        objects[kind, name] = item
        item.pop('status', None)
        for key in ('uid', 'resourceVersion', 'managedFields', 'creationTimestamp', 'generation'):
            item['metadata'].pop(key, None)
    backends, identities, records = {}, {}, []
    for (kind, name), item in objects.items():
        if kind != 'AcceleratorEndpoint':continue
        spec = item['spec']
        driver = spec['runtime']['driver']
        if driver not in DRIVERS:
            raise ValueError('No application build profile for driver '+driver)
        backend = DRIVERS[driver]
        if backend not in template.get('backends', {}):
            raise ValueError('Missing image/SDK profile for '+backend)
        bc = template['backends'][backend]
        pool_name = spec['poolRef']['name']
        pool = objects.get(('AcceleratorPool', pool_name))
        if not pool or pool['spec'].get('location') != 'Remote':
            raise ValueError(name+': missing remote pool '+pool_name)
        provider = objects.get(('AcceleratorProvider', pool['spec']['providerRef']['name']))
        if not provider or provider['spec']['driver'] != driver:
            raise ValueError(name+': pool/provider driver mismatch')
        if not matches(item['metadata'].get('labels', {}), pool['spec'].get('remote', {}).get('endpointSelector', {})):
            raise ValueError(name+': does not match its pool endpointSelector')
        client = provider['spec']['clientRuntime']
        if client.get('runtimeVersion') and spec['runtime'].get('version') != client['runtimeVersion']:
            raise ValueError(name+': Endpoint Runtime version does not match the registered client ABI')
        if bc.get('clientImage') and client['image'] != bc['clientImage']:
            raise ValueError(name+': registered client image differs from the image/ABI profile')
        identity = (driver, spec['runtime'].get('version', ''), spec['runtime'].get('apiVersion', ''), client['image'], client.get('runtimeVersion', ''))
        if backend in identities and identity != identities[backend]:
            raise ValueError(backend+': multiple incompatible Runtime/ABI profiles; use separate build configurations')
        identities[backend] = identity
        abi = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:20]
        pool['metadata'].setdefault('labels', {})[COMPATIBILITY_LABEL] = abi
        pool['metadata']['labels'][POOL_LABEL] = pool_name
        address = spec['address']
        split_address(address)
        url = observation_url(address, spec.get('parameters', {}).get('observationPort'))
        target = dict(id=name, backend=backend, pool=pool_name, abiProfile=abi,
                      computeEndpoint=address, observationURL=url,
                      unschedulable=bool(spec.get('unschedulable') or pool['spec'].get('unschedulable')))
        records.append(target)
        if backend not in backends:
            entry = copy.deepcopy(bc)
            for key in ('forwardPid', 'runtimeLogPid', 'serverLogFile', 'targets', 'endpointNames', 'poolSelector'):
                entry.pop(key, None)
            entry.update(endpointName=name, computeEndpoint=address, observationURL=url,
                         clientImage=client['image'], runtimeExternal=True, abiProfile=abi,
                         poolSelector={'matchLabels': {COMPATIBILITY_LABEL: abi}}, targets=[], endpointNames=[])
            entry.setdefault('workloadBaseImage', entry['image'])
            if bc.get('endpointName') == name and bc.get('computeEndpoint') == address:
                for key in ('serverLogFile', 'runtimeLogPid'):
                    if bc.get(key):entry[key] = bc[key]
            backends[backend] = entry
        backends[backend]['targets'].append(target)
        backends[backend]['endpointNames'].append(name)
    if not records:
        raise ValueError('Configure at least one Runtime Endpoint')
    value['backends'] = backends
    return value, registry


def target_records(config, backend=None):
    records = []
    for name, cfg in config['backends'].items():
        if backend and name != backend:continue
        records.extend(cfg.get('targets') or [dict(id=cfg.get('endpointName', name), backend=name,
                       computeEndpoint=cfg.get('computeEndpoint'), observationURL=cfg.get('observationURL'))])
    return records
