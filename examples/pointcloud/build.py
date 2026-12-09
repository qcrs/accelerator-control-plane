#!/usr/bin/env python3
"""Build a new ordinary application without rebuilding either remote runtime."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

SOURCE = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--backends', nargs='+', choices=['cpu', 'mlu', 'corex'], default=['cpu', 'mlu', 'corex'])
    p.add_argument('--corex-root', type=Path, default=Path('/home/lvtong/corex-remote-runtime'))
    p.add_argument('--corex-lib', type=Path, help='override the remote Runtime library directory')
    a = p.parse_args()
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    corex = Path(os.environ.get('COREX', '/usr/local/corex-4.4.0'))
    mlu = Path(os.environ.get('NEUWARE_HOME', '/usr/local/neuware'))
    env = dict(os.environ)
    env['PATH'] = str(corex/'bin') + os.pathsep + env.get('PATH', '')
    commands = []
    major = subprocess.check_output(['g++', '-dumpfullversion'], text=True).strip().split('.')[0]
    cxx_library = Path(subprocess.check_output(['g++', '-print-file-name=libstdc++.so'], text=True).strip()).parent
    includes = []
    for path in [f'/usr/include/c++/{major}', f'/usr/include/aarch64-linux-gnu/c++/{major}', f'/usr/include/c++/{major}/backward']:
        includes += ['-isystem', path]

    def run(command, label):
        command = [str(x) for x in command]
        commands.append({'label': label, 'command': command})
        (out/'commands.json').write_text(json.dumps(commands, indent=2)+'\n')
        with (out/(label+'.stdout')).open('w') as stdout, (out/(label+'.stderr')).open('w') as stderr:
            subprocess.run(command, cwd=out, env=env, stdout=stdout, stderr=stderr, check=True, timeout=180)
        print(label+'=PASS', flush=True)

    if 'cpu' in a.backends:
        run(['g++', '-std=c++11', '-O2', '-Wall', '-Wextra', '-Werror', SOURCE/'reference.cpp', '-o', out/'pointcloud-cpu'], 'cpu-build')
    if 'mlu' in a.backends:
        run([mlu/'bin/cncc', '-std=c++11', *includes, '--bang-mlu-arch=mtp_372', SOURCE/'pointcloud.mlu',
             '-L'+str(cxx_library), '-lstdc++', '-o', out/'pointcloud-mlu'], 'mlu-build')
        run(['readelf', '-dW', out/'pointcloud-mlu'], 'mlu-dependencies')
    if 'corex' in a.backends:
        run([corex/'bin/clang++', '-std=c++11', '-x', 'ivcore', '--cuda-path='+str(corex), '-I'+str(corex/'include'),
             *includes, '-c', SOURCE/'pointcloud.cu', '-o', out/'pointcloud-corex.o'], 'corex-compile')
        for mode, library, directory in [('native','cudart',corex/'lib64'),
                                         ('remote','corex_remote_cudart',a.corex_lib or a.corex_root/'dist/lib')]:
            binary = out/('pointcloud-corex-'+mode)
            run(['g++', out/'pointcloud-corex.o', '-L'+str(directory), '-l'+library, '-pthread',
                 '-Wl,-rpath,'+str(directory), '-o', binary], 'corex-'+mode+'-link')
            run(['readelf', '-dW', binary], 'corex-'+mode+'-dependencies')
    manifest = {'sources': {}, 'binaries': {}, 'commands': commands}
    for path in SOURCE.iterdir():
        if path.suffix in {'.h','.cu','.mlu','.cpp','.py'}:
            manifest['sources'][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    for path in out.glob('pointcloud-*'):
        if path.is_file() and path.suffix != '.o':
            manifest['binaries'][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    (out/'build.json').write_text(json.dumps(manifest, indent=2)+'\n')


if __name__ == '__main__':
    main()
