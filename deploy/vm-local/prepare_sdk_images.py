#!/usr/bin/env python3
"""Prepare separate CPU-only SDK builders from the installed matching tools."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'deploy/vm-lab'))
from settings import LAB
OUT=Path(os.environ.get('ACCELERATOR_SDK_OUT',LAB/'sdk-build/minimal-builders'))
PACKAGES=['gcc-11','g++-11','cpp-11','libgcc-11-dev','libstdc++-11-dev',
          'libc6-dev','linux-libc-dev','binutils','binutils-aarch64-linux-gnu','libbinutils','make']


def cmd(argv,**kwargs):return subprocess.run(list(map(str,argv)),check=True,**kwargs)


class Files:
    def __init__(self,destination):
        self.root=Path(destination);self.root.mkdir(parents=True,exist_ok=True);self.visited=set()

    def add(self,source):
        source=Path('/'+str(source).lstrip('/'))
        # Resolve directory aliases (usrmerge, /usr/local/neuware), retaining
        # the final file symlink and its relative link target.
        source=source.parent.resolve()/source.name
        if str(source) in self.visited:return
        self.visited.add(str(source))
        relative=source.relative_to('/')
        # The Ubuntu base uses usrmerge. COPY must not replace /lib's symlink
        # with a directory whose loader only exists under /usr/lib.
        if relative.parts[0] in {'lib','bin','sbin'}:
            relative=Path('usr')/relative
        destination=self.root/relative
        destination.parent.mkdir(parents=True,exist_ok=True)
        if source.is_symlink():
            if destination.is_symlink() and os.readlink(destination)==os.readlink(source):pass
            elif not destination.exists():destination.symlink_to(os.readlink(source))
            link=Path(os.readlink(source))
            target=link if link.is_absolute() else source.parent/link
            if target.is_file():self.add(target)
            return
        if not source.is_file():return
        shutil.copy2(source,destination)
        with source.open('rb') as stream:elf=stream.read(4)==b'\x7fELF'
        if elf:
            result=subprocess.run(['ldd',str(source)],text=True,capture_output=True)
            for p in re.findall(r'=> (/\S+)',result.stdout):self.add(p)
            for p in re.findall(r'^\s*(/\S+) \(',result.stdout,re.M):self.add(p)

    def tree(self,path):
        path=Path(path)
        for p in path.rglob('*'):
            if p.is_file() or p.is_symlink():self.add(p)


def build(name,folder,parent,extra=''):
    path=folder/'Dockerfile'
    path.write_text('FROM '+parent+'\nCOPY rootfs/ /\n'+extra+'\nWORKDIR /workspace\n')
    with (OUT/(name.replace(':','-')+'.log')).open('w') as log:
        cmd(['docker','build','--pull=false','--network=none','-f',path,'-t',name,folder],stdout=log,stderr=subprocess.STDOUT)
    item=json.loads(cmd(['docker','image','inspect',name],capture_output=True,text=True).stdout)[0]
    return {'image':name,'imageID':item['Id'],'bytes':item['Size'],'architecture':item['Architecture']}


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    base=OUT/'gcc';files=Files(base/'rootfs');packages=[]
    for package in PACKAGES:
        version=cmd(['dpkg-query','-W','-f','${Package} ${Version}',package],capture_output=True,text=True).stdout
        packages.append(version)
        paths=cmd(['dpkg-query','-L',package],capture_output=True,text=True).stdout.splitlines()
        for name in paths:
            if name.startswith(('/usr/bin/','/usr/lib/','/usr/include/','/lib/')):files.add(name)
        files.tree(Path('/usr/share/doc')/package)
    for name,target in [('gcc','gcc-11'),('g++','g++-11'),('cc','gcc-11'),('c++','g++-11'),('cpp','cpp-11')]:
        path=base/'rootfs/usr/bin'/name
        if not path.exists():path.symlink_to(target)
    common='accelerator-cxx-builder:ubuntu22.04-gcc11'
    print('Building common GCC 11 environment',flush=True)
    inventory={'common':build(common,base,'accelerator-demo-python:v2','ENV PATH="/opt/python/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"'), 'packages':packages}
    corex=OUT/'corex';files=Files(corex/'rootfs');sdk=Path('/usr/local/corex-4.4.0')
    for directory in ['include','nvvm','lib64/clang']:files.tree(sdk/directory)
    for name in ['clang-18','clang','clang++','llc','lld','ld.lld','fatbinary','ixAssembler']:files.add(sdk/'bin'/name)
    for name in ['libcuda.so','libcudart.so']:files.add(sdk/'lib64'/name)
    for name in ['lib','release-corex.txt','EULA.txt','copyright']:files.add(sdk/name)
    alias=corex/'rootfs/usr/local/corex';alias.symlink_to('corex-4.4.0') if not alias.exists() else None
    print('Building CoreX compilation environment',flush=True)
    inventory['corex']=build('corex-sdk-builder:4.4.0-arm64',corex,common,
        'ENV COREX=/usr/local/corex-4.4.0\nENV PATH="/usr/local/corex-4.4.0/bin:/opt/python/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"')
    mlu=OUT/'mlu';files=Files(mlu/'rootfs');sdk=Path('/usr/local/neuware-3.5.2')
    for directory in ['include','mlvm','lib/clang','lib64']:files.tree(sdk/directory)
    for name in ['cncc','cnas','cnfatbin','cnlink','cnbin']:
        path=sdk/'bin'/name
        if path.exists():files.add(path)
    for name in ['README','LICENSE','env.sh']:files.add(sdk/name)
    alias=mlu/'rootfs/usr/local/neuware';alias.symlink_to('neuware-3.5.2') if not alias.exists() else None
    print('Building Neuware compilation environment',flush=True)
    inventory['mlu']=build('mlu-sdk-builder:3.5.2-arm64',mlu,common,
        'ENV NEUWARE_HOME=/usr/local/neuware\nENV PATH="/usr/local/neuware/bin:/opt/python/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"')
    inventory['scope']='Compilation dependencies for this platform\u2019s kernels/apps; excludes unrelated DNN/BLAS/NCCL and debugging/MLIR development kits. No physical device is mounted.'
    (OUT/'inventory.json').write_text(json.dumps(inventory,indent=2)+'\n')
    print(json.dumps(inventory,indent=2),flush=True)


if __name__=='__main__':main()
