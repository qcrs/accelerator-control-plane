#!/usr/bin/env python3
"""Compile ordinary image and LLM-operator applications for both runtimes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess

SOURCE = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--backends', nargs='+', choices=['cpu','mlu','corex'], default=['cpu','mlu','corex'])
    p.add_argument('--apps', nargs='+', choices=['image','operators','transformer','kmeans','hold'], default=['image','operators'])
    p.add_argument('--corex-lib', type=Path, default=Path(os.environ.get('COREX_ROOT',Path.home()/'corex-remote-runtime'))/'dist/lib')
    a = p.parse_args()
    a.corex_lib = a.corex_lib.resolve()
    out = a.out.resolve(); out.mkdir(parents=True, exist_ok=True)
    corex = Path(os.environ.get('COREX','/usr/local/corex-4.4.0'))
    mlu = Path(os.environ.get('NEUWARE_HOME','/usr/local/neuware'))
    env = dict(os.environ, PATH=str(corex/'bin')+os.pathsep+os.environ.get('PATH',''))
    major = subprocess.check_output(['g++','-dumpfullversion'],text=True).strip().split('.')[0]
    libstdcpp = Path(subprocess.check_output(['g++','-print-file-name=libstdc++.so'],text=True).strip()).parent
    includes = []
    for path in [f'/usr/include/c++/{major}',f'/usr/include/aarch64-linux-gnu/c++/{major}',f'/usr/include/c++/{major}/backward']:
        includes += ['-isystem',path]
    commands = []

    def run(command,label):
        command = [str(x) for x in command]
        commands.append({'label':label,'command':command})
        (out/'commands.json').write_text(json.dumps(commands,indent=2)+'\n')
        print('COMPILE_COMMAND '+shlex.join(command),flush=True)
        with (out/(label+'.stdout')).open('w') as stdout, (out/(label+'.stderr')).open('w') as stderr:
            subprocess.run(command,cwd=out,env=env,stdout=stdout,stderr=stderr,check=True,timeout=180)
        print(label+'=PASS',flush=True)

    for app in a.apps:
        source = SOURCE if app in {'image','operators'} else SOURCE.parents[1]/'demo'
        if 'cpu' in a.backends and app in {'image','operators'}:
            run(['g++','-std=c++11','-O2','-Wall','-Wextra','-Wno-unused-function',SOURCE/(app+'_cpu.cpp'),'-o',out/(app+'-cpu')],app+'-cpu-build')
        if 'mlu' in a.backends:
            run([mlu/'bin/cncc','-std=c++11','-O2','-save-temps=obj',*includes,'--bang-mlu-arch=mtp_372',source/(app+'.mlu'),
                 '-L'+str(libstdcpp),'-lstdc++','-lm','-o',out/(app+'-mlu')],app+'-mlu-build')
            # Stable compiler intermediate names also stabilize file symbols
            # embedded inside the device fatbin. Retain commands and diagnostics.
            for pattern in (app+'-bang-*',app+'-host-*'):
                for path in out.glob(pattern):
                    if path.is_file() and path.suffix in {'.bc','.mlui','.o','.s','.cnfatbin','.c'}:path.unlink()
        if 'corex' in a.backends:
            obj=out/(app+'-corex.o')
            run([corex/'bin/clang++','-std=c++11','-O2','-x','ivcore','--cuda-path='+str(corex),'-I'+str(corex/'include'),
                 *includes,'-c',source/(app+'.cu'),'-o',obj],app+'-corex-compile')
            for mode,library,directory in [('native','cudart',corex/'lib64'),('remote','corex_remote_cudart',a.corex_lib)]:
                run(['g++',obj,'-L'+str(directory),'-l'+library,'-pthread','-lm','-Wl,-rpath,'+str(directory),
                     '-o',out/(app+'-corex-'+mode)],app+'-corex-'+mode+'-link')
    manifest={'sources':{},'binaries':{},'commands':commands}
    for source in SOURCE.iterdir():
        if source.suffix in {'.h','.cpp','.cu','.mlu','.py'}:manifest['sources'][source.name]=hashlib.sha256(source.read_bytes()).hexdigest()
    for source in (SOURCE.parents[1]/'demo').iterdir():
        if source.suffix in {'.h','.cu','.mlu','.py','.json'}:manifest['sources']['demo/'+source.name]=hashlib.sha256(source.read_bytes()).hexdigest()
    for binary in out.iterdir():
        if binary.is_file() and os.access(binary,os.X_OK) and binary.read_bytes()[:4]==b'\x7fELF':
            manifest['binaries'][binary.name]=hashlib.sha256(binary.read_bytes()).hexdigest()
    (out/'build.json').write_text(json.dumps(manifest,indent=2)+'\n')


if __name__=='__main__':main()
