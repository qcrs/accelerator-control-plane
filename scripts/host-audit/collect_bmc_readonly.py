#!/usr/bin/env python3
"""Query local IPMI information. No configuration, reset, or password commands."""
import datetime as dt
import json
import os
import subprocess

def query(args, allowed):
    command = ['/usr/bin/ipmitool', '-I', 'open', *args]
    try:
        result = subprocess.run(command, text=True, capture_output=True, timeout=12)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'argv': command, 'error': str(error)}
    fields = {}
    for line in result.stdout.splitlines():
        if ':' not in line:
            continue
        key, value = line.split(':', 1)
        if key.strip() in allowed:
            fields[key.strip()] = value.strip()
    return {'argv': command, 'exitCode': result.returncode, 'fields': fields, 'stderr': result.stderr[-2000:]}

report = {'collectedAt': dt.datetime.now(dt.timezone.utc).isoformat(),
          'effectiveUid': os.geteuid(), 'scope': 'read-only local IPMI information'}
report['managementController'] = query(['mc', 'info'], {
    'Device ID', 'Device Revision', 'Firmware Revision', 'IPMI Version', 'Manufacturer ID',
    'Manufacturer Name', 'Product ID', 'Product Name', 'Device Available'})
allowed = {'IP Address Source', 'IP Address', 'Subnet Mask', 'MAC Address',
           'Default Gateway IP', '802.1q VLAN ID', '802.1q VLAN Priority'}
report['lanChannels'] = {str(channel): query(['lan', 'print', str(channel)], allowed) for channel in [1, 2]}
print(json.dumps(report, ensure_ascii=False, indent=2))
