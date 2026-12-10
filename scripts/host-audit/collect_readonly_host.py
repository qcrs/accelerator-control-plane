#!/usr/bin/env python3
"""Read-only PCI/IOMMU diagnosis. JSON goes to stdout; no host files are written.

Reads selected sysfs/ACPI files and filtered kernel logs. Subprocesses are limited
to dmesg, journalctl and lspci queries. No bind/unbind, reset, modprobe, configuration,
service operation, device access, or reboot is performed.
"""
from pathlib import Path
from collections import Counter
import datetime as dt
import hashlib
import json
import os
import re
import struct
import subprocess

NODE_TYPES = {0: 'ITS_GROUP', 1: 'NAMED_COMPONENT', 2: 'PCI_ROOT_COMPLEX',
              3: 'SMMU_V1_V2', 4: 'SMMU_V3', 5: 'PMCG', 6: 'RMR'}
LOG_PATTERN = re.compile(r'iommu|smmu|\biort\b|vfio|\bkvm\b|DMA.*remap', re.I)


def text_file(path):
    try:
        return Path(path).read_text().strip()
    except OSError as error:
        return {'error': str(error)}


def filtered_command(args):
    try:
        result = subprocess.run(args, text=True, capture_output=True, timeout=25)
        return {'argv': args, 'exitCode': result.returncode,
                'lines': [line for line in result.stdout.splitlines() if LOG_PATTERN.search(line)],
                'stderr': result.stderr[-3000:]}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'argv': args, 'error': str(error)}


def parse_iort(data):
    if len(data) < 48 or data[:4] != b'IORT':
        raise ValueError('Invalid IORT table header')
    length = struct.unpack_from('<I', data, 4)[0]
    if length > len(data) or length < 48:
        raise ValueError('IORT advertised length exceeds available data')
    data = data[:length]
    count, offset = struct.unpack_from('<II', data, 36)
    if count > 10000 or offset < 48:
        raise ValueError('Invalid IORT node count or offset')
    nodes = []
    for _ in range(count):
        if offset + 16 > length:
            raise ValueError('Truncated IORT node')
        kind, size, revision, identifier, maps, map_offset = struct.unpack_from('<BHBIII', data, offset)
        if size < 16 or offset + size > length:
            raise ValueError('Invalid IORT node length')
        node = {'tableOffset': offset, 'type': kind, 'typeName': NODE_TYPES.get(kind, 'UNKNOWN'),
                'length': size, 'revision': revision, 'identifier': identifier, 'mappings': []}
        if maps and (map_offset < 16 or map_offset + maps * 20 > size):
            raise ValueError('IORT mapping exceeds node boundaries')
        for index in range(maps):
            values = struct.unpack_from('<IIIII', data, offset + map_offset + index * 20)
            node['mappings'].append(dict(zip(['inputBase', 'idCountRaw', 'outputBase', 'outputReference', 'flags'], values)))
        payload = offset + 16
        if kind == 0 and size >= 20:
            node['itsCount'] = struct.unpack_from('<I', data, payload)[0]
        elif kind == 2 and size >= 32:
            node['pciSegment'] = struct.unpack_from('<I', data, payload + 12)[0]
            node['atsAttributes'] = struct.unpack_from('<I', data, payload + 8)[0]
            if size >= 33:
                node['memoryAddressLimit'] = data[payload + 16]
        elif kind == 3 and size >= 40:
            node['baseAddress'] = hex(struct.unpack_from('<Q', data, payload)[0])
            node['span'] = struct.unpack_from('<Q', data, payload + 8)[0]
            node['model'] = struct.unpack_from('<I', data, payload + 16)[0]
        elif kind == 4 and size >= 68:
            node['baseAddress'] = hex(struct.unpack_from('<Q', data, payload)[0])
            node['flags'] = struct.unpack_from('<I', data, payload + 8)[0]
            node['model'] = struct.unpack_from('<I', data, payload + 24)[0]
            node['interrupts'] = list(struct.unpack_from('<IIII', data, payload + 28))
        nodes.append(node)
        offset += size
    by_offset = {node['tableOffset']: node for node in nodes}
    for node in nodes:
        for mapping in node['mappings']:
            target = by_offset.get(mapping['outputReference'])
            mapping['targetType'] = target['typeName'] if target else 'INVALID_REFERENCE'
    counts = dict(Counter(node['typeName'] for node in nodes))
    return {'signature': 'IORT', 'length': length, 'revision': data[8],
            'checksumValid': sum(data) % 256 == 0, 'sha256': hashlib.sha256(data).hexdigest(),
            'oemId': data[10:16].decode('ascii', errors='replace').strip(),
            'nodeCount': count, 'nodeTypeCounts': counts,
            'smmuNodeCount': counts.get('SMMU_V1_V2', 0) + counts.get('SMMU_V3', 0), 'nodes': nodes}


report = {'collectedAt': dt.datetime.now(dt.timezone.utc).isoformat(),
          'effectiveUid': os.geteuid(), 'scope': 'read-only host PCI/IOMMU/ACPI diagnosis',
          'bootId': text_file('/proc/sys/kernel/random/boot_id'), 'cmdline': text_file('/proc/cmdline'),
          'kernel': os.uname().release, 'architecture': os.uname().machine}
report['firmware'] = {key: text_file('/sys/class/dmi/id/' + key)
                      for key in ['sys_vendor', 'product_name', 'board_name', 'bios_vendor', 'bios_version', 'bios_date']}
report['iommuDevices'] = [p.name for p in Path('/sys/class/iommu').glob('*')]
report['iommuGroupCount'] = len(list(Path('/sys/kernel/iommu_groups').glob('*')))
report['smmuPlatformDevices'] = [p.name for p in Path('/sys/bus/platform/devices').glob('*') if 'smmu' in p.name.lower()]
report['driverParameters'] = {name: text_file('/sys/module/' + name + '/parameters/disable_bypass')
                            for name in ['arm_smmu', 'arm_smmu_v3']}
try:
    with Path('/sys/firmware/acpi/tables/IORT').open('rb') as stream:
        iort = stream.read(1024 * 1024)
    report['iort'] = parse_iort(iort)
except (OSError, ValueError, struct.error) as error:
    report['iort'] = {'error': str(error)}
report['kernelLogs'] = {
    'dmesg': filtered_command(['/usr/bin/dmesg', '--color=never']),
    'journal': filtered_command(['/usr/bin/journalctl', '-k', '-b', '0', '--no-pager', '-o', 'short-monotonic']),
}
for name in ['/var/log/dmesg', '/var/log/kern.log']:
    try:
        with Path(name).open('r', errors='replace') as stream:
            content = stream.read(8 * 1024 * 1024)
        report['kernelLogs'][name] = {'lines': [line for line in content.splitlines() if LOG_PATTERN.search(line)]}
    except OSError as error:
        report['kernelLogs'][name] = {'error': str(error)}
report['cards'] = []
for bdf in ['0000:81:00.0', '0000:84:00.0']:
    device = Path('/sys/bus/pci/devices') / bdf
    group = device / 'iommu_group'
    row = {'bdf': bdf, 'physicalPath': str(device.resolve()),
           'driver': (device / 'driver').resolve().name,
           'iommuGroup': group.resolve().name if group.exists() else None,
           'resetMethod': text_file(device / 'reset_method'),
           'vendor': text_file(device / 'vendor'), 'device': text_file(device / 'device'),
           'sriovTotalVfs': text_file(device / 'sriov_totalvfs'), 'sriovEnabledVfs': text_file(device / 'sriov_numvfs')}
    result = subprocess.run(['/usr/bin/lspci', '-vvnn', '-s', bdf], text=True, capture_output=True, timeout=15)
    row['pciDetails'] = result.stdout
    row['pciDetailsStderr'] = result.stderr
    report['cards'].append(row)
result = subprocess.run(['/usr/bin/lspci', '-nn'], text=True, capture_output=True, timeout=15)
report['storageControllers'] = [line for line in result.stdout.splitlines() if re.search(r'RAID|SAS|SCSI', line, re.I)]
print(json.dumps(report, ensure_ascii=False, indent=2))
