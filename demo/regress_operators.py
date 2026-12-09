"""Re-run the retained operator suite against the existing Runtime servers."""
import argparse
import os
from pathlib import Path
import subprocess
import datetime as dt

from .runner import Execution
from .system import System,ROOT
from .verification import load,sha,verify_numerical,write


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config');a=p.parse_args();s=System(a.config or ROOT/'bin/demo/config.local.json')
    folder=ROOT/'results'/('operator-regression-'+dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S'));folder.mkdir();rows=[]
    for size in ('smoke','medium','large'):
        reference=ROOT/'bin/demo/references'/('operators-'+size)
        if not reference.exists():
            reference.mkdir();binary=ROOT/s.config['build']/'operators-cpu'
            with (reference/'stdout.log').open('w') as stdout,(reference/'stderr.log').open('w') as stderr:subprocess.run([str(binary),'--profile',size,'--out',str(reference)],stdout=stdout,stderr=stderr,check=True)
            write(reference/'manifest.json',{'reference':'independent system G++ CPU, no device calls','binarySha256':sha(binary),'profile':size,'seed':42,'files':{v.name:sha(v) for v in reference.iterdir() if v.is_file()}})
    for backend in ('corex','mlu'):
        for mode in ('native','standalone'):
            for size in ('smoke','medium','large'):
                row={'backend':backend,'mode':mode,'profile':size,'result':'FAIL'};rows.append(row)
                try:
                    if mode=='native':
                        target=folder/(backend+'-native-'+size);target.mkdir();binary=ROOT/s.config['build']/('operators-'+('corex-native' if backend=='corex' else 'mlu'))
                        env={k:v for k,v in os.environ.items() if k not in {'LD_PRELOAD','LD_LIBRARY_PATH'} and not k.startswith(('COREX_REMOTE_','MLU_REMOTE_'))};env['LD_LIBRARY_PATH']='/usr/local/corex-4.4.0/lib64' if backend=='corex' else '/usr/local/neuware/lib64'
                        with (target/'stdout.log').open('w') as so,(target/'stderr.log').open('w') as se:subprocess.run([str(binary),'--profile',size,'--out',str(target)],env=env,stdout=so,stderr=se,check=True,timeout=300)
                        verify_numerical(target,ROOT/'bin/demo/references'/('operators-'+size),'operators',size);row['evidence']=str(target)
                    else:
                        args=argparse.Namespace(experiment='operators',size=size,mode='standalone',endpoint=None,observer_url=None,out=None,timeout=600);row['evidence']=str(Execution(s,args,backend).run())
                    row['result']='PASS'
                except Exception as e:row['error']=str(e)
                write(folder/'summary.json',{'complete':False,'rows':rows});print(row,flush=True)
    write(folder/'summary.json',{'result':'PASS' if all(r['result']=='PASS' for r in rows) else 'FAIL','complete':True,'rows':rows})


if __name__=='__main__':main()
