"""Offline Docker delivery using existing Ubuntu/client images and recorded ABI."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tarfile

from .system import ROOT, command
from .verification import sha, write


def image_info(name):
    info=json.loads(command(["docker", "image", "inspect", name]).stdout)[0]
    result={"dockerImageID": info["Id"], "descriptor": info.get("Descriptor"), "repoDigests": info.get("RepoDigests", []), "architecture": info["Architecture"]}
    descriptor=info.get('Descriptor',{})
    if descriptor.get('mediaType') in {'application/vnd.oci.image.manifest.v1+json','application/vnd.docker.distribution.manifest.v2+json'}:result['manifestDigest']=descriptor['digest']
    return result


def exported_image_info(archive,images):
    """Docker Image ID may be a manifest digest; read config bytes from export."""
    with tarfile.open(archive) as source:
        for entry in json.load(source.extractfile('manifest.json')):
            digest='sha256:'+hashlib.sha256(source.extractfile(entry['Config']).read()).hexdigest()
            for tag in entry.get('RepoTags') or []:
                if tag in images:images[tag]['configDigest']=digest
    return images


def build(config, out, export=False, import_k3s=False,kinds=('python','workloads','cli','custom'),drivers=('corex','mlu')):
    out=Path(out).resolve();out.mkdir(parents=True,exist_ok=True)
    images={}

    def docker(ctx, dockerfile, tag, args=()):
        with (out/(tag.replace(":", "-")+".log")).open("w") as log:
            subprocess.run(["docker", "build", "--pull=false", "--network=none", "-f", str(ROOT/"demo"/dockerfile), "-t", tag, *args, str(ctx)], stdout=log, stderr=subprocess.STDOUT, check=True)
        images[tag]=image_info(tag)
        print("[INFO] 镜像构建完成 / Image built: "+tag,flush=True)

    with tempfile.TemporaryDirectory(prefix="accelerator-demo-images-") as temp:
        ctx=Path(temp);(ctx/"python/bin").mkdir(parents=True);(ctx/"lib").mkdir()
        shutil.copy2("/usr/bin/python3.10",ctx/"python/bin/python3")
        shutil.copytree("/usr/lib/python3.10",ctx/"python/lib/python3.10", ignore=shutil.ignore_patterns("__pycache__", "test", "tests"))
        deps={}
        for binary in [Path("/usr/bin/python3.10"), *(ctx/"python/lib/python3.10/lib-dynload").glob("*.so")]:
            text=command(["ldd",binary]).stdout
            for name,path in re.findall(r"^\s*(\S+) => (/\S+)",text,re.M):
                if name not in {"libc.so.6","libm.so.6"}:
                    deps[name]=path
        for name,path in deps.items():shutil.copy2(path,ctx/"lib"/name)
        write(out/"python-abi.json", {"executable":sha('/usr/bin/python3.10'),"libraries":{name:{"path":path,"sha256":sha(path)} for name,path in deps.items()},"packages":command(['dpkg-query','-W','python3.10-minimal','libpython3.10-stdlib','libc6']).stdout})
        if 'python' in kinds:docker(ctx,"Dockerfile.python","accelerator-demo-python:v2")
    buildpath=Path(config["build"]).resolve()
    for backend,bconfig in config["backends"].items():
        if 'workloads' not in kinds or backend not in drivers:continue
        with tempfile.TemporaryDirectory(prefix="accelerator-demo-workload-") as temp:
            ctx=Path(temp);(ctx/"bin").mkdir();(ctx/"references").mkdir()
            for binary in buildpath.iterdir():
                if binary.is_file() and ((binary.name.endswith("-mlu") if backend=="mlu" else binary.name.endswith("-corex-remote")) or binary.name in {"probe-"+backend,"driver_kernel.cubin","api_cases.json"}):
                    shutil.copy2(binary,ctx/"bin"/binary.name)
                    (ctx/'bin'/binary.name).chmod(0o755 if os.access(binary,os.X_OK) else 0o644)
            for directory in Path(config.get("references",ROOT/"bin/demo/references")).iterdir():
                if directory.is_dir() and directory.name.startswith(('transformer-', 'kmeans-')):shutil.copytree(directory,ctx/"references"/directory.name)
            shutil.copy2(ROOT/"demo/container_entry.py",ctx/"container_entry.py")
            for name in ('profiles.py', 'profiles.json'):
                shutil.copy2(ROOT/'demo'/name, ctx/name)
            bconfig['applicationHashes']={app:sha(ctx/'bin'/(app+('-corex-remote' if backend=='corex' else '-mlu'))) for app in ('transformer','kmeans','image','hold','operators')}
            cases=json.loads((ctx/'bin/api_cases.json').read_text())[backend]
            bconfig['applicationHashes']['api']=sha(ctx/'bin'/('api-'+cases[0]['id']+('-corex-remote' if backend=='corex' else '-mlu')))
            docker(ctx,"Dockerfile.workloads",bconfig["image"],["--build-arg","BACKEND="+backend,"--build-arg","CLIENT_IMAGE="+bconfig["clientImage"]])
    if 'custom' in kinds:
        for backend in drivers:
            bc=config['backends'][backend]
            bc.setdefault('customImage',backend+'-custom-compute:demo-v3-20261209')
            binary='api-numerical_pipeline-corex-remote' if backend=='corex' else 'api-queue_notifier-mlu'
            with tempfile.TemporaryDirectory(prefix='accelerator-custom-') as temp:
                shutil.copy2(ROOT/'demo/custom-entry.sh',Path(temp)/'custom-entry.sh')
                docker(Path(temp),'Dockerfile.custom',bc['customImage'],['--build-arg','WORKLOAD_IMAGE='+bc['image'],'--build-arg','BINARY='+binary])
    with tempfile.TemporaryDirectory(prefix="accelerator-demo-cli-") as temp:
        ctx=Path(temp)
        site=Path(os.environ.get("DEMO_SITE_PACKAGES",ROOT/"bin/demo/venv/lib/python3.10/site-packages"))
        shutil.copytree(site,ctx/"site-packages",ignore=shutil.ignore_patterns("__pycache__","pip*","setuptools*","test","tests"))
        kubectl=Path(os.environ.get('KUBECTL_BINARY',shutil.which('kubectl'))).resolve()
        if kubectl.name=='k3s':kubectl=Path('/var/lib/rancher/k3s/data/current/bin/kubectl').resolve()
        shutil.copy2(kubectl,ctx/"kubectl")
        write(out/'cli-tools.json',{'kubectl':{'path':str(kubectl),'sha256':sha(kubectl)}})
        shutil.copytree(ROOT/"demo",ctx/"demo",ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT/"examples/compute-suite",ctx/"examples/compute-suite",ignore=shutil.ignore_patterns("__pycache__"))
        reference_root=Path(config.get('references',ROOT/'bin/demo/references'))
        for source in reference_root.iterdir():
            if source.is_dir() and source.name.startswith(('transformer-', 'kmeans-')):
                app=source.name.split('-')[0];dest=ctx/'references'/source.name;dest.mkdir(parents=True)
                for path in source.iterdir():
                    if path.name=='manifest.json' or (app=='transformer' and (path.name in {'prefill.f32','decode.f32'} or path.name.startswith('cache-L'))) or (app=='kmeans' and path.name in {'centroids.f32','feature_stats.f32','distances.f32','labels.i32'}):shutil.copy2(path,dest/path.name)
        if 'cli' in kinds:docker(ctx,"Dockerfile.cli",config.get('cliImage','accelerator-demo-cli:v2'))
    for backend,bc in config["backends"].items():
        for key in ("clientImage",):images[bc[key]]=image_info(bc[key])
    write(out/"images.json",images)
    write(out/'config.json',config)
    if export or import_k3s:
        archive=out/"images.tar"
        command(["docker","save","-o",archive,*images],timeout=600)
        exported_image_info(archive,images);write(out/'images.json',images)
        write(out/"archive.json",{"path":str(archive),"sha256":sha(archive),"images":images})
        if import_k3s:
            from .lifecycle import import_images
            from .system import System
            system=System();system.config=config
            import_images(system,archive,out/'import')
    return images


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--config",type=Path,default=ROOT/"demo/config.example.json");p.add_argument("--out",type=Path,required=True);p.add_argument("--export",action="store_true");p.add_argument("--import-k3s",action="store_true");p.add_argument('--kinds',nargs='+',choices=['python','workloads','cli','custom'],default=['python','workloads','cli','custom']);p.add_argument('--drivers',nargs='+',choices=['corex','mlu'],default=['corex','mlu']);a=p.parse_args()
    from .system import System
    system=System(a.config)
    build(system.config,a.out,a.export,a.import_k3s,a.kinds,a.drivers)
    write(a.out/'config.json',system.portable_config(a.out/'config.json'))
