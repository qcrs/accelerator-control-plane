"""Export reviewed local source, images and real evidence; never credentials."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tarfile

from .system import ROOT,System,command
from .verification import load,sha,write
from .build_images import image_info as inspect_image,exported_image_info


def package(config,out):
    s=System(config);out=Path(out).resolve();out.mkdir(parents=True,exist_ok=True)
    images={s.config['cliImage'],'accelerator-demo-python:v2','ubuntu:22.04'}
    for backend,cfg in s.config['backends'].items():
        images.update(cfg[k] for k in ('image','clientImage','serverImage'))
    evidence=load(ROOT/'DEMO_VALIDATION_SUMMARY.json')
    images.update(check['image'] for check in evidence.get('software',{}).get('checks',[]) if 'image' in check)
    software_cli=ROOT/'docs/evidence/demo-v2-20261209/cli-unified-container-result.json'
    if software_cli.exists():images.add(load(software_cli)['image'])
    reused_cli=ROOT/'docs/evidence/demo-v2-20261209/cli-final-image-reuse.json'
    if reused_cli.exists():images.add(load(reused_cli)['finalImage'])
    ui_cli=ROOT/'docs/evidence/terminal-ui-20261209/docker-terminal-flow.json'
    if ui_cli.exists():images.add(load(ui_cli)['image'])
    prior_ui=ROOT/'docs/evidence/terminal-ui-20261209/summary.json'
    if prior_ui.exists():images.add(load(prior_ui)['finalImage'])
    simple_ui=ROOT/'docs/evidence/simple-terminal-20261209/docker-platform.json'
    if simple_ui.exists():images.add(load(simple_ui)['image'])
    selected=[r for r in evidence['matrix']['rows'] if r['mode']!='native']+evidence['independentDocker']['rows']
    selected += [r for r in evidence.get('legacyOperators',{}).get('rows',[]) if r['mode']=='standalone']
    for path in Path(evidence['evidenceSets']['independentDocker']).glob('*-standalone-config.json'):
        images.add(load(path)['cliImage'])
    for row in selected:
        folder=Path(row['evidence']);manifest=load(folder/'manifest.json')
        if manifest['mode']=='managed':
            pod=load(folder/'platform/pod.json');images.update(c['image'] for c in pod['spec']['containers'])
        else:
            info=json.loads(command(['docker','image','inspect',manifest['imageID']]).stdout)[0]
            images.add((info.get('RepoTags') or [manifest['imageID']])[0])
    deployment=s.get('deployment','accelerator-manager',s.config['systemNamespace'])
    images.update(c['image'] for c in deployment['spec']['template']['spec']['containers'])
    image_info={}
    for name in sorted(images):
        image_info[name]=inspect_image(name)
    archive=out/'images.tar';command(['docker','save','-o',archive,*sorted(images)],timeout=600)
    exported_image_info(archive,image_info)
    observed_pods=[]
    for row in selected:
        folder=Path(row['evidence']);manifest=load(folder/'manifest.json')
        if manifest['mode']=='managed':
            observed_pods.append((load(folder/'platform/pod.json'),str(folder)))
    observed_pods.extend((pod,'live system Pod at export') for pod in s.get('pods',namespace=s.config['systemNamespace'])['items'])
    for pod,evidence_path in observed_pods:
        for status in pod.get('status',{}).get('containerStatuses',[])+pod.get('status',{}).get('initContainerStatuses',[]):
            image=next(c['image'] for c in pod['spec']['containers']+pod['spec'].get('initContainers',[]) if c['name']==status['name'])
            if image in image_info:image_info[image].setdefault('k3sObserved',[]).append({'podUID':pod['metadata']['uid'],'node':pod['spec'].get('nodeName'),'container':status['name'],'imageID':status['imageID'],'evidence':evidence_path})
    write(out/'images.json',image_info);write(out/'images-archive.json',{'name':'images.tar','sha256':sha(archive),'images':image_info})
    code_archive=out/'sources.tar.gz'
    roots={'accelerator-control-plane':ROOT,'x-remote-runtime':Path(os.environ.get('COREX_ROOT',Path.home()/'corex-remote-runtime')),'mlu-remote-runtime':Path(os.environ.get('MLU_ROOT',Path.home()/'mlu-remote-runtime'))}
    repositories={}
    with tarfile.open(code_archive,'w:gz',compresslevel=1) as target:
        for name,root in roots.items():
            paths=subprocess.check_output(['git','-C',str(root),'ls-files','-z']).decode().split('\0')
            for relative in filter(None,paths):
                path=root/relative
                if path.is_file() or path.is_symlink():target.add(path,arcname='source/'+name+'/'+relative,recursive=False)
            repositories[name]={'head':command(['git','-C',root,'rev-parse','HEAD']).stdout.strip(),'status':command(['git','-C',root,'status','--short']).stdout,'diff':command(['git','-C',root,'diff']).stdout}
            if name!='accelerator-control-plane':
                untracked=subprocess.check_output(['git','-C',str(root),'ls-files','--others','--exclude-standard','-z']).decode().split('\0')
                for relative in filter(None,untracked):
                    path=root/relative
                    if Path(relative).parts[0] in {'server','src','include','compat','schema','scripts','packaging','probes','tests','docs'} and path.is_file():target.add(path,arcname='source/'+name+'/'+relative,recursive=False)
        for path in (ROOT/'demo').rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts:target.add(path,arcname='source/accelerator-control-plane/'+str(path.relative_to(ROOT)))
        for name in ('demo.sh','demo-docker.sh','README.zh-CN.md','TERMINAL_GUIDE.md','DEMO_RUNBOOK.md','DEMO_VALIDATION_REPORT.md','DEMO_VALIDATION_SUMMARY.json'):
            target.add(ROOT/name,arcname='source/accelerator-control-plane/'+name)
        target.add(ROOT/'docs/Accelerator_System_Demo_Implementation_Plan_v2.md',arcname='source/accelerator-control-plane/docs/Accelerator_System_Demo_Implementation_Plan_v2.md')
    write(out/'repositories.json',repositories)
    evidence_archive=out/'evidence-and-native-tools.tar.gz'
    with tarfile.open(evidence_archive,'w:gz',compresslevel=1) as target:
        for relative in ('results','docs/evidence/demo-v2-20261209','docs/evidence/terminal-ui-20261209','docs/evidence/simple-terminal-20261209','bin/demo/build','bin/demo/runtime','bin/demo/references','bin/demo/wheels'):
            target.add(ROOT/relative,arcname=relative,filter=lambda info:None if '/__pycache__/' in info.name else info)
        for relative in ('bin/demo/get-pip.py',):target.add(ROOT/relative,arcname=relative)
        # Generated live config contains paths/addresses and binary hashes only.
        target.add(config,arcname='bin/demo/config.recorded.json')
    files={p.name:{'bytes':p.stat().st_size,'sha256':sha(p)} for p in (archive,code_archive,evidence_archive,out/'images.json',out/'images-archive.json',out/'repositories.json')}
    write(out/'DELIVERY_MANIFEST.json',{'scope':'same-host multi-window real device acceptance','files':files,'credentialsIncluded':False,'architecture':'arm64'})
    (out/'OFFLINE_README.txt').write_text('Offline delivery / 离线交付\n1. sha256sum -c SHA256SUMS\n2. docker load -i images.tar\n3. mkdir restored; tar -xzf sources.tar.gz -C restored\n4. tar -xzf evidence-and-native-tools.tar.gz -C restored/source/accelerator-control-plane\n5. cd restored/source/accelerator-control-plane; bash demo/bootstrap.sh --offline\n6. export COREX_ROOT=../x-remote-runtime MLU_ROOT=../mlu-remote-runtime before a source rebuild. Rebuilding Native applications requires the recorded vendor SDK/driver; runnable images and binaries are included.\n7. Supply authorized restricted kubeconfig separately; no credential is included.\n8. Regenerate host-specific config/forwards and verify Node UID/image identity before deployment.\n9. Recorded config is bin/demo/config.recorded.json, not a startup configuration. Do not replay recorded host paths/PIDs on another host. Per-run verify accepts the extracted run folder; aggregate report links retain original provenance paths. See DEMO_RUNBOOK.md for startup, ownership and rollback.\n')
    for name in ('DELIVERY_MANIFEST.json','OFFLINE_README.txt'):files[name]={'bytes':(out/name).stat().st_size,'sha256':sha(out/name)}
    (out/'SHA256SUMS').write_text(''.join(value['sha256']+'  '+name+'\n' for name,value in files.items()))
    print('交付包 / Delivery: '+str(out),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,default=ROOT/'bin/demo/config.local.json');p.add_argument('--out',type=Path,required=True);a=p.parse_args();package(a.config,a.out)
