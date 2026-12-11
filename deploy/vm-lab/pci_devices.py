"""Validate explicitly selected accelerator PFs without changing host devices.

This module never writes PCI sysfs, loads modules, binds drivers or resets cards.
The QEMU launcher may only use devices already assigned to vfio-pci by an operator.
"""
import array
import fcntl
import json
import os
from pathlib import Path
import re
import resource


BDF_PATTERN=r'[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]'
ID_PATTERN=r'[a-zA-Z][a-zA-Z0-9_-]{0,47}'


def hex_id(value,width):
    text=str(value).lower().removeprefix('0x')
    if not re.fullmatch('[0-9a-f]{1,'+str(width)+'}',text):raise ValueError('Invalid PCI identity: '+str(value))
    return text.zfill(width)


def requirements(cfg):
    entries=cfg.get('pciDevices',[])
    if not isinstance(entries,list):raise ValueError('pciDevices must be a list')
    if bool(entries)!=bool(cfg.get('devicePassthrough',False)):
        raise ValueError('devicePassthrough and explicit pciDevices requirements must agree')
    result=[];identities=set()
    for value in entries:
        identity=value.get('id','')
        if not re.fullmatch(ID_PATTERN,identity) or identity in identities:raise ValueError('Invalid or duplicate PCI requirement id')
        identities.add(identity)
        item=dict(id=identity,vendor=hex_id(value['vendor'],4),device=hex_id(value['device'],4),
                  pciClass=hex_id(value['pciClass'],6))
        if item['pciClass'] not in {'120000','030000','030200'}:
            raise ValueError('Only whole accelerator/GPU functions are supported')
        result.append(item)
    return result


def bindings(cfg,required):
    filename=cfg.get('pciBindings')
    if not filename:raise ValueError('Configure a destination-local pciBindings JSON file')
    path=Path(filename)
    if not path.is_file():raise ValueError('Missing local PCI bindings: '+str(path))
    value=json.loads(path.read_text())
    if value.get('schemaVersion')!=1 or not isinstance(value.get('devices'),dict):raise ValueError('Invalid local PCI bindings schema')
    expected={item['id'] for item in required}
    if set(value['devices'])!=expected:raise ValueError('Local PCI bindings must match all configured requirements exactly')
    result={};seen=set()
    for identity,item in value['devices'].items():
        bdf=item.get('bdf','').lower()
        if not re.fullmatch(BDF_PATTERN,bdf) or bdf in seen:raise ValueError('Invalid or duplicate local PCI address')
        seen.add(bdf);result[identity]=bdf
    return result


def text(path):
    try:return Path(path).read_text().strip()
    except OSError:return None


def vfio_group_status(path):
    # VFIO_GROUP_GET_STATUS only observes group ownership; no device FD,
    # container, DMA mapping or reset ioctl is created.
    payload=array.array('I',[8,0])
    fd=os.open(path,os.O_RDWR|os.O_CLOEXEC)
    try:fcntl.ioctl(fd,0x3b67,payload,True)
    finally:os.close(fd)
    return dict(viable=bool(payload[1]&1),containerSet=bool(payload[1]&2))


def inspect(cfg,*,sysfs=Path('/sys'),devfs=Path('/dev'),require_vfio=True,check_access=True):
    required=requirements(cfg)
    result=dict(enabled=bool(required),devices=[],errors=[],readOnly=True,ready=not required,
                automaticDriverBinding=False,deviceResetPerformed=False)
    if not required:return result
    try:selected=bindings(cfg,required)
    except (OSError,ValueError,KeyError) as error:
        result['errors'].append(str(error));return result
    addresses=set(selected.values());sysfs=Path(sysfs);devfs=Path(devfs)
    if not list((sysfs/'class/iommu').glob('*')):result['errors'].append('Host SMMU/IOMMU is not registered')
    for item in required:
        bdf=selected[item['id']];path=sysfs/'bus/pci/devices'/bdf
        row=dict(requirement=item,bdf=bdf,errors=[],groupMembers=[])
        result['devices'].append(row)
        if not path.is_dir():row['errors'].append('PCI device is absent')
        else:
            row['actual']=dict(vendor=text(path/'vendor'),device=text(path/'device'),pciClass=text(path/'class'))
            for field,width in [('vendor',4),('device',4),('pciClass',6)]:
                actual=row['actual'][field]
                if actual is None or hex_id(actual,width)!=item[field]:row['errors'].append('PCI '+field+' identity does not match requirement')
            if (path/'physfn').exists():row['errors'].append('A VF cannot satisfy a whole-card PF requirement')
            row['driver']=(path/'driver').resolve().name if (path/'driver').exists() else None
            row['resetMethods']=text(path/'reset_method')
            link=path/'iommu_group'
            if not link.is_symlink() or not link.exists():row['errors'].append('Device has no real IOMMU group')
            else:
                group=link.resolve();row['iommuGroup']=group.name
                if not group.name.isdecimal():row['errors'].append('Invalid IOMMU group identity')
                for member in sorted((group/'devices').iterdir()):
                    pci_class=text(member/'class');driver=(member/'driver').resolve().name if (member/'driver').exists() else None
                    bridge=pci_class is not None and int(pci_class,16)>>8==0x0604
                    row['groupMembers'].append(dict(bdf=member.name,pciClass=pci_class,driver=driver,bridge=bridge))
                    if not bridge and member.name not in addresses:
                        row['errors'].append('IOMMU group includes another unassigned device: '+member.name)
                    if require_vfio and not bridge and member.name in addresses and driver!='vfio-pci':
                        row['errors'].append('Selected group member is not bound to vfio-pci: '+member.name)
                if not row['groupMembers']:row['errors'].append('IOMMU group has no device membership')
                if not any(member['bdf']==bdf for member in row['groupMembers']):row['errors'].append('Device is not listed in its claimed IOMMU group')
                if require_vfio:
                    node=devfs/'vfio'/group.name
                    row['vfioGroupDevice']=str(node)
                    if not node.exists():row['errors'].append('VFIO group device does not exist')
                    elif check_access:
                        if not os.access(node,os.R_OK|os.W_OK):row['errors'].append('Current user cannot access the VFIO group device')
                        elif not row['errors']:
                            try:
                                row['vfioGroupStatus']=vfio_group_status(node)
                                if not row['vfioGroupStatus']['viable']:row['errors'].append('VFIO group is not viable')
                                if row['vfioGroupStatus']['containerSet']:row['errors'].append('VFIO group is already owned by a container/VM')
                            except OSError as error:row['errors'].append('Cannot inspect VFIO group ownership: '+str(error))
            if require_vfio and row['driver']!='vfio-pci':row['errors'].append('Device remains with its native driver; explicit administrator binding is required')
        result['errors'].extend(bdf+': '+error for error in row['errors'])
    if require_vfio:
        for relative in ['module/vfio/parameters/enable_unsafe_noiommu_mode','module/vfio_iommu_type1/parameters/allow_unsafe_interrupts']:
            if text(sysfs/relative) in {'Y','1'}:result['errors'].append('Protected assignment requires unsafe VFIO modes to remain disabled')
        if check_access:
            control=devfs/'vfio/vfio'
            if not os.access(control,os.R_OK|os.W_OK):result['errors'].append('Current user cannot access /dev/vfio/vfio')
            limit=resource.getrlimit(resource.RLIMIT_MEMLOCK)[0];needed=int(cfg.get('memoryMiB',0))*1024**2
            result['memlock']=dict(softBytes=limit,guestMemoryBytes=needed)
            if limit!=resource.RLIM_INFINITY and limit<needed:result['errors'].append('Locked-memory allowance is smaller than guest RAM')
    result['ready']=not result['errors']
    return result


def qemu_arguments(report):
    if report['errors']:raise ValueError('PCI preflight failed: '+'; '.join(report['errors']))
    argv=[]
    for row in report['devices']:
        argv+=['-device','vfio-pci,host='+row['bdf']+',id=passthrough-'+row['requirement']['id']+',bus=pcie.0']
    return argv
