#!/usr/bin/env python3
"""Compare every published device tensor with the independent system-G++ oracle."""
import argparse
import array
import hashlib
import json
import math
from pathlib import Path
import sys


def floats(path):
    data=array.array('f');data.frombytes(path.read_bytes())
    if sys.byteorder!='little':data.byteswap()
    return data


def compare(reference,actual):
    a,b=floats(reference),floats(actual)
    if len(a)!=len(b):raise ValueError('tensor shape mismatch '+str(actual))
    maximum=0.0;bad=0
    for x,y in zip(a,b):
        error=abs(float(x)-y)
        if not math.isfinite(x) or not math.isfinite(y):error=math.inf
        maximum=max(maximum,error)
        bad+=error>1e-4+1e-4*abs(float(x))
    if bad:raise ValueError(str(actual)+': '+str(bad)+' independent CPU mismatches')
    return {'elements':len(a),'maxAbsError':maximum,'mismatch':bad}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--hardware',type=Path,required=True)
    p.add_argument('--cpu',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    hardware=json.loads((a.hardware/'results.json').read_text())
    cpu=json.loads((a.cpu/'results.json').read_text())
    if hardware['result']!='PASS' or cpu['result']!='PASS':raise ValueError('execution suite is incomplete or failed')
    result={'result':'PASS','oracle':'separate system-G++ executable; independent float64 reductions',
            'tensorTolerance':'abs <= 1e-4 + 1e-4*abs(reference)',
            'scope':hardware['scope'],'cases':[]}
    for backend,record in hardware['backends'].items():
        if record['result']!='PASS' or not record.get('cleanupConfirmed'):raise ValueError('missing cleanup '+backend)
        obs=record['observationAfter']
        if not obs['healthy'] or obs['activeSessions'] or obs['cleanupErrors']:raise ValueError('unclean endpoint '+backend)
        if record['serverExitCode'] not in ([0,-15] if backend=='corex' else [0]):raise ValueError('unexpected server stop '+backend)
        for row in record['cases']:
            folder=a.hardware/backend/(row['mode']+'-'+row['name'])
            reference=a.cpu/'cpu'/('reference-'+row['name'])
            entry={'backend':backend,'mode':row['mode'],'name':row['name'],'files':{}}
            if row['name'].startswith('image-'):
                for name in ['input.pgm','reference.pgm','difference.pgm','edges.pgm','mask.pgm','overlay.ppm','regions.csv']:
                    if (folder/name).read_bytes()!=(reference/name).read_bytes():raise ValueError('independent CPU image differs '+str(folder/name))
                    entry['files'][name]={'cpuByteIdentical':True}
            else:
                names=['rmsnorm.f32','layernorm.f32','silu.f32','gemm_gate_up.f32','swiglu.f32',
                       'ffn_output.f32','rope_q.f32','attention_probabilities.f32','attention_output.f32']
                for name in names:entry['files'][name]=compare(reference/name,folder/name)
            if row['mode']=='remote':
                native=a.hardware/backend/('native-'+row['name'])
                relevant=[p for p in folder.iterdir() if p.suffix in {'.f32','.pgm','.ppm'} or p.name in {'regions.csv','attention_head0.csv'}]
                equal=all(p.read_bytes()==(native/p.name).read_bytes() for p in relevant)
                if not equal:raise ValueError('Native/Remote bytes differ '+str(folder))
                entry['nativeRemoteByteIdentical']=True
            result['cases'].append(entry)
    result['deviceExecutions']=len(result['cases'])
    result['independentTensorElements']=sum(f.get('elements',0) for c in result['cases'] for f in c['files'].values())
    result['maxIndependentAbsError']=max((f.get('maxAbsError',0) for c in result['cases'] for f in c['files'].values()),default=0)
    result['sourceSha256']=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    a.out.parent.mkdir(parents=True,exist_ok=True)
    a.out.write_text(json.dumps(result,indent=2)+'\n')
    print('INDEPENDENT_AUDIT=PASS executions='+str(result['deviceExecutions'])+
          ' tensor_elements='+str(result['independentTensorElements'])+
          ' max_error='+str(result['maxIndependentAbsError']))


if __name__=='__main__':main()
