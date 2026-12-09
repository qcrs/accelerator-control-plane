"""Runs inside the actual device-free application container, using stdlib only."""
import glob
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import re
import hashlib


def run_api(backend, out):
    cases = json.loads(Path('/opt/demo/bin/api_cases.json').read_text())[backend]
    rows = []
    for case in cases:
        program = '/opt/demo/bin/api-'+case['id']+('-corex-remote' if backend=='corex' else '-mlu')
        args = [str(Path('/opt/demo/bin')/v) if v.endswith('.cubin') else v for v in case.get('args',[])]
        env = dict(os.environ, COREX_CLIENT_NETNS=os.readlink('/proc/self/ns/net'))
        p = subprocess.run([program,*args],text=True,capture_output=True,timeout=case['timeout'],env=env)
        text = p.stdout+p.stderr
        (out/(case['id']+'.log')).write_text(text)
        apis = sorted(set(re.findall(r'^DEMO_API (\w+)$',text,re.M)))
        passed = p.returncode==0 and case['marker'] in text and bool(apis)
        row={'case':case['id'],'family':case['family'],'exitCode':p.returncode,'result':'PASS' if passed else 'FAIL','calledAPIs':apis,'sourceSha256':case['sourceSha256'],'binarySha256':hashlib.sha256(Path(program).read_bytes()).hexdigest()}
        rows.append(row)
        print(f"[{'PASS' if passed else 'FAIL'}] API 功能用例 / API case: {case['id']} {case['family']} exit={p.returncode}",flush=True)
        print(text,end='',flush=True)
    apis=sorted({api for row in rows for api in row['calledAPIs']})
    failed=sum(row['result']!='PASS' for row in rows)
    result={'workload':'api','backend':backend,'cases':rows,'executedCases':len(rows),'uniqueAPIs':len(apis),'calledAPIs':apis,'functionalFamilies':len({r['family'] for r in rows}),'mismatch':failed,'checkedElements':len(rows),'kernelLaunches':0,'result':'FAIL' if failed else 'PASS'}
    (out/'metrics.json').write_text(json.dumps(result,indent=2))
    print(f"RESULT={result['result']} 覆盖接口 / Unique APIs: {len(apis)}; 用例 / Cases: {len(rows)}",flush=True)
    return 1 if failed else 0


def main():
    app, backend, size, out = sys.argv[1:5]
    os.environ['DEMO_OBSERVATION_HOLD_SECONDS']='2'
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    device = [p for pattern in ("/dev/iluvatar*", "/dev/cambricon*", "/dev/davinci*", "/dev/nvidia*", "/dev/cndrv*") for p in glob.glob(pattern)]
    env = {k: v for k, v in os.environ.items() if k not in {"LD_LIBRARY_PATH", "LD_PRELOAD"} and not k.startswith(("COREX_REMOTE_", "MLU_REMOTE_"))}
    probe = subprocess.run([f"/opt/demo/bin/probe-{backend}"], env=env, text=True, capture_output=True, timeout=20)
    program = f"/opt/demo/bin/{app}-" + ("mlu" if backend == "mlu" else "corex-remote")
    if app=='api':
        case=json.loads(Path('/opt/demo/bin/api_cases.json').read_text())[backend][0]
        program='/opt/demo/bin/api-'+case['id']+('-corex-remote' if backend=='corex' else '-mlu')
    ldd = subprocess.run(["ldd", program], text=True, capture_output=True)
    inspection = {"host": platform.node(), "architecture": platform.machine(), "devices": device,
                  "uid": os.getuid(), "privileged": False, "nativeSdkPresent": any(Path(p).exists() for p in ("/usr/local/corex", "/usr/local/corex-4.4.0", "/usr/local/neuware", "/usr/local/neuware-3.5.2")),
                  "nativeProbeExitCode": probe.returncode, "nativeProbeOutput": probe.stdout+probe.stderr, "nativeProbeEnv": "remote bindings removed",
                  "actualLibraryResolution": ldd.stdout+ldd.stderr, "remoteBindings": {k: os.environ[k] for k in ("LD_PRELOAD", "LD_LIBRARY_PATH", "COREX_REMOTE_HOST", "COREX_REMOTE_PORT", "MLU_REMOTE_HOST", "MLU_REMOTE_PORT") if k in os.environ},
                  "applicationSha256":hashlib.sha256(Path(program).read_bytes()).hexdigest(),
                  "mounts": Path("/proc/self/mountinfo").read_text(), "collectedAt": time.time()}
    (out / "local-inspection.json").write_text(json.dumps(inspection, indent=2))
    print("客户端容器检测 / Client Container Inspection: " + json.dumps({k: inspection[k] for k in ("host", "devices", "nativeProbeExitCode", "actualLibraryResolution")}), flush=True)
    if device or inspection["nativeSdkPresent"] or probe.returncode == 0:
        raise RuntimeError("client isolation / native negative probe failed")
    if app=='api':
        return run_api(backend,out)
    args = [program, "--out", str(out)]
    if app == "image":
        args += ["--size", str({"smoke":64, "medium":512, "large":1024}[size])]
    elif app in {"kmeans", "transformer"}:
        args += ["--profile", size, "--reference", f"/opt/demo/references/{app}-{size}"]
    else:
        args += ["--profile", size]
    with (out / "stdout.log").open("w") as log:
        child = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in child.stdout:
            print(line, end="", flush=True)
            log.write(line); log.flush()
        code = child.wait()
    (out / "exit-code").write_text(str(code)+"\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
