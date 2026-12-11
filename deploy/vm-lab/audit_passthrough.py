#!/usr/bin/env python3
"""Read-only PCI/SMMU audit. Never binds, resets, enables VFs or changes networking."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import struct
import subprocess


DEVICES=['0000:7d:00.0','0000:7d:00.1','0000:7d:00.2','0000:7d:00.3',
         '0000:81:00.0','0000:84:00.0']
NODE_TYPES={0:'ITS_GROUP',1:'NAMED_COMPONENT',2:'PCI_ROOT_COMPLEX',3:'SMMUv1v2',4:'SMMUv3',5:'PMCG',6:'RMR'}


def read(path):
    try:return Path(path).read_text().strip()
    except OSError as error:return {'error':str(error)}


def command(argv):
    try:
        value=subprocess.run(argv,text=True,capture_output=True,timeout=25)
        return dict(command=argv,exitCode=value.returncode,stdout=value.stdout,stderr=value.stderr)
    except (OSError,subprocess.TimeoutExpired) as error:return dict(command=argv,error=str(error))


def pci_address(value):
    if not re.fullmatch(r'[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]',value):
        raise argparse.ArgumentTypeError('Use a full PCI address such as 0000:81:00.0')
    return value.lower()


def parse_iort(data):
    if len(data)<48 or data[:4]!=b'IORT':raise ValueError('Invalid or truncated IORT header')
    length=struct.unpack_from('<I',data,4)[0]
    if length!=len(data) or sum(data)%256:raise ValueError('Invalid IORT length or checksum')
    count,offset,_=struct.unpack_from('<III',data,36);nodes=[]
    for index in range(count):
        if offset<48 or offset+16>length:raise ValueError('Invalid IORT node offset')
        typ,size,revision,identifier,mappings,mapping_offset=struct.unpack_from('<BHBIII',data,offset)
        if size<16 or offset+size>length:raise ValueError('Invalid IORT node length')
        node=dict(index=index,offset=offset,type=typ,typeName=NODE_TYPES.get(typ,'UNKNOWN'),
                  length=size,revision=revision,identifier=identifier,mappings=[])
        if typ==2 and size>=36:
            node.update(pciSegment=struct.unpack_from('<I',data,offset+28)[0],memoryAddressLimit=data[offset+32])
        if typ in (3,4) and size>=24:node['baseAddress']=hex(struct.unpack_from('<Q',data,offset+16)[0])
        if mappings and (mapping_offset<16 or mapping_offset+20*mappings>size):raise ValueError('Invalid IORT mapping range')
        for n in range(mappings):
            values=struct.unpack_from('<IIIII',data,offset+mapping_offset+20*n)
            node['mappings'].append(dict(zip(['inputBase','idCount','outputBase','outputReference','flags'],values)))
        nodes.append(node);offset+=size
    return dict(revision=data[8],nodeCount=count,checksumValid=True,nodes=nodes,
                smmuNodeCount=sum(node['type'] in (3,4) for node in nodes))


def device(bdf):
    path=Path('/sys/bus/pci/devices')/bdf
    result=dict(BDF=bdf,present=path.exists(),sysfsPath=str(path.resolve()))
    if not path.exists():return result
    for name in ['vendor','device','class','dma_mask_bits','sriov_totalvfs','sriov_numvfs','sriov_vf_device','reset_method']:
        if (path/name).exists():result[name]=read(path/name)
    result['driver']=(path/'driver').resolve().name if (path/'driver').exists() else None
    result['iommuGroup']=(path/'iommu_group').resolve().name if (path/'iommu_group').exists() else None
    result['groupMembers']=[p.name for p in (path/'iommu_group/devices').glob('*')]
    result['resetAvailable']=(path/'reset').exists()
    result['MSIVectors']=len(list((path/'msi_irqs').glob('*')))
    result['BARs']=[]
    for index,line in enumerate((path/'resource').read_text().splitlines()[:6]):
        start,end,flags=[int(value,16) for value in line.split()]
        if start:result['BARs'].append(dict(index=index,start=hex(start),end=hex(end),bytes=end-start+1,flags=hex(flags)))
    result['networkInterfaces']=[]
    for interface in (path/'net').glob('*'):
        result['networkInterfaces'].append(dict(name=interface.name,operstate=read(interface/'operstate'),
            carrier=read(interface/'carrier'),driver=command(['ethtool','-i',interface.name])))
    result['PCIConfiguration']=command(['lspci','-Dvvnn','-s',bdf])
    return result


def collect(devices=None):
    selected=list(dict.fromkeys(DEVICES if devices is None else devices))
    kernel=os.uname().release
    result=dict(schemaVersion=1,collectedAt=dt.datetime.now(dt.timezone.utc).isoformat(),readOnly=True,
        uid=os.geteuid(),hostname=os.uname().nodename,kernel=kernel,architecture=os.uname().machine,
        commandLine=read('/proc/cmdline'))
    result['hardware']={name:read(Path('/sys/class/dmi/id')/name) for name in
        ['sys_vendor','product_name','board_name','bios_vendor','bios_version','bios_date']}
    config=read('/boot/config-'+kernel)
    result['kernelConfig']=[line for line in config.splitlines() if re.match(
        r'CONFIG_(ARM_SMMU|IOMMU|VFIO|PCI_IOV|PCI_MSI|ARM_GIC_V3|KVM)',line)] if isinstance(config,str) else config
    result['IOMMU']=dict(registeredDevices=[p.name for p in Path('/sys/class/iommu').glob('*')],
        groups={p.name:[member.name for member in (p/'devices').glob('*')] for p in Path('/sys/kernel/iommu_groups').glob('*')})
    try:result['IORT']=parse_iort(Path('/sys/firmware/acpi/tables/IORT').read_bytes())
    except (OSError,ValueError) as error:result['IORT']=dict(error=str(error))
    log=command(['dmesg','--color=never'])
    result['kernelLog']=dict(exitCode=log.get('exitCode'),stderr=log.get('stderr'),error=log.get('error'),
        relevantLines=[line for line in log.get('stdout','').splitlines() if re.search(r'smmu|iommu|iort|gicv3|\bits\b|vfio|acs|megaraid',line,re.I)])
    result['devices']=[device(bdf) for bdf in selected]
    upstream={Path('/sys/bus/pci/devices',bdf).resolve().parent.name for bdf in selected}
    result['upstreamPCIConfiguration']=[command(['lspci','-Dvvnn','-s',bdf]) for bdf in sorted(upstream)
        if re.fullmatch(r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]',bdf)]
    result['routes']=command(['ip','-j','route','show'])
    result['PCIeTopology']=command(['lspci','-Dtvnn'])
    result['VFIOParameters']={name:read(path) for name,path in {
        'unsafeNoIOMMU':'/sys/module/vfio/parameters/enable_unsafe_noiommu_mode',
        'unsafeInterrupts':'/sys/module/vfio_iommu_type1/parameters/allow_unsafe_interrupts',
        'lockdown':'/sys/kernel/security/lockdown'}.items()}
    result['VFIOModules']={name:command(['modinfo','-F','filename',name]) for name in ['vfio','vfio_pci','vfio_iommu_type1']}
    result['scope']='Host observation only; successful binding, DMA, interrupts and guest device use are not tested'
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,help='Optional JSON evidence file; the only file this tool writes')
    parser.add_argument('--device',action='append',type=pci_address,help='Audit only these PCI addresses; repeat for multiple cards')
    args=parser.parse_args();result=collect(args.device);content=json.dumps(result,indent=2,ensure_ascii=False)+'\n'
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(content)
        iort={key:value for key,value in result['IORT'].items() if key!='nodes'}
        print(json.dumps(dict(output=str(args.output),uid=result['uid'],
            registeredIOMMUCount=len(result['IOMMU']['registeredDevices']),
            IOMMUGroupCount=len(result['IOMMU']['groups']),IORT=iort),ensure_ascii=False))
    else:print(content,end='')
    return 0


if __name__=='__main__':raise SystemExit(main())
