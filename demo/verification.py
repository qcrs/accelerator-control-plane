"""Numerical and evidence validation shared by the launcher and offline verifier."""
import csv
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

PROFILES = json.loads(Path(__file__).with_name("profiles.json").read_text())


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path=Path(path)
    with tempfile.NamedTemporaryFile(mode='w',dir=path.parent,prefix='.'+path.name,delete=False) as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        temporary=stream.name
    os.chmod(temporary,0o644)
    os.replace(temporary,path)


def compare(name, ref, actual, atol, rtol):
    import numpy as np
    if ref.shape != actual.shape or ref.size == 0:
        raise ValueError(name + ": missing/incorrect shape")
    finite = np.isfinite(ref) & np.isfinite(actual)
    error = np.abs(ref.astype(np.float64)-actual)
    bad = (~finite) | (error > atol + rtol*np.abs(ref))
    return {"stage": name, "elements": int(ref.size), "mismatch": int(bad.sum()),
            "maxAbsError": float(error.max()) if np.all(finite) else None, "atol": atol, "rtol": rtol}


def verify_numerical(folder, reference, app, size, image_size=None, scale=None, expected_plan=None):
    import numpy as np
    folder, reference = Path(folder), Path(reference)
    if size == 'demo' and app != 'api':
        from .profiles import plan, reference_name,batch_seed
        batch_manifest = load(folder/'batches.json')
        keys={'profile','referenceProfile','samples','dimensions','clusters','iterations','datasets','size','batches','seed'}
        cfg = {k:v for k,v in expected_plan.items() if k in keys} if expected_plan else plan(app, size, batch_manifest['backend'])
        batches = batch_manifest['batches']
        if batch_manifest.get('config') != cfg or len(batches) != cfg['batches']:
            raise ValueError('incomplete/different actual batch plan')
        rows, metrics = [], []
        for index, batch in enumerate(batches):
            name = reference_name(app, cfg, index)
            target = folder/'batches'/f'{index+1:03d}'
            if batch.get('index') != index+1 or batch.get('exitCode') != 0 or batch.get('reference') != name or batch.get('seed') != batch_seed(app,cfg,index):
                raise ValueError('batch identity/seed/exit mismatch')
            ref = reference.parent/name
            if app in {'transformer','kmeans'} and load(ref/'manifest.json')['seed'] != batch['seed']:
                raise ValueError('independent reference seed differs')
            report = verify_numerical(target, ref, app, cfg['profile'],image_size=cfg.get('size'),scale=cfg if app=='kmeans' else None)
            rows.extend(dict(row, batch=index+1) for row in report['rows'])
            metrics.append(load(target/'metrics.json'))
        report = {'result':'PASS','mismatch':0,'checkedElements':sum(r['elements'] for r in rows),'rows':rows}
        combined = dict(workload=app, profile=size, baseProfile=cfg['profile'], batches=len(batches),
                        result='PASS', mismatch=0, checkedElements=report['checkedElements'],
                        maxAbsError=max((r['maxAbsError'] or 0) for r in rows),
                        kernelLaunches=sum(m['kernelLaunches'] for m in metrics), batchMetrics=metrics)
        if app == 'image':
            combined.update(processed=len(batches), regions=sum(load(folder/b['directory']/'detection.json')['regions'] for b in batches))
        elif app == 'kmeans':
            combined.update(samplesPerBatch=metrics[0]['samples'], samples=sum(m['samples'] for m in metrics),
                            iterations=sum(m['iterations'] for m in metrics), inertia=metrics[-1]['inertia'])
        else:
            base = PROFILES[app][cfg['profile']]
            combined.update(layers=base['layers'], cacheLength=base['sequence']+base['decode'])
        write(folder/'verification.json',report);write(folder/'metrics.json',combined)
        return report
    m = load(folder / "metrics.json")
    cfg = PROFILES.get(app, {}).get(size, {})
    if scale is not None:cfg=dict(cfg,**{k:scale[k] for k in ('samples','dimensions','clusters','iterations')})
    if app == 'image' and image_size is not None:cfg=dict(cfg,size=image_size)
    rows = []
    if app == "transformer":
        shapes = load(folder / "tensor_shapes.json")
        if any(shapes.get(k) != v for k, v in cfg.items()):
            raise ValueError("actual Transformer dimensions below/different from requested profile")
        names = ["prefill", "decode"] + [f"cache-L{layer}-{kind}" for layer in range(cfg["layers"]) for kind in ("k", "v")]
        for name in names:
            rows.append(compare(name, np.fromfile(reference / (name+".f32"), "<f4"), np.fromfile(folder / (name+".f32"), "<f4"), 2e-4, 2e-4))
        if m.get("kernelLaunches") != 14*cfg["layers"]*(cfg["decode"]+1):
            raise ValueError("missing Transformer launches")
        p = np.fromfile(folder / "attention_head0.f32", "<f4").reshape(cfg["sequence"], cfg["sequence"])
        if not np.isfinite(p).all() or np.max(np.abs(p.sum(1)-1)) > 2e-5 or np.any(np.triu(p, 1) != 0) or np.any(p < 0):
            raise ValueError("softmax/mask invariant failed")
        stage = list(csv.DictReader((folder / "stage_checks.csv").read_text().splitlines()))
        if not stage or any(int(r["mismatch"]) for r in stage):
            raise ValueError("stage verification missing/failed")
    elif app == "kmeans":
        if any(m.get(k) != cfg[k] for k in ("samples", "dimensions", "clusters")) or m.get("maxIterations") != cfg["iterations"]:
            raise ValueError("actual K-Means dimensions below/different from requested profile")
        n, d, k = (cfg[key] for key in ("samples", "dimensions", "clusters"))
        for name, count, atol, rtol in (("centroids", k*d, 2e-3, 2e-3), ("distances", n, 2e-3, 2e-3), ("feature_stats", d*2, 2e-3, 2e-3)):
            ref, actual = np.fromfile(reference / (name+".f32"), "<f4"), np.fromfile(folder / (name+".f32"), "<f4")
            if len(actual) != count:
                raise ValueError("incomplete " + name)
            rows.append(compare(name, ref, actual, atol, rtol))
        labels, ref = np.fromfile(folder / "labels.i32", "<i4"), np.fromfile(reference / "labels.i32", "<i4")
        if len(labels) != n or labels.shape != ref.shape or np.any(labels < 0) or np.any(labels >= k):
            raise ValueError("invalid labels")
        rows.append({"stage": "all-labels", "elements": n, "mismatch": int(np.count_nonzero(labels != ref)), "maxAbsError": int(np.max(np.abs(labels-ref)))})
        counts = list(csv.DictReader((folder / "cluster_counts.csv").read_text().splitlines()))
        if [int(r["count"]) for r in counts] != list(np.bincount(labels, minlength=k)) or sum(int(r["count"]) for r in counts) != n or m.get("assignedSamples") != n:
            raise ValueError("counts do not sum to N/match labels")
        history = list(csv.DictReader((folder / "convergence.csv").read_text().splitlines()))
        if len(history) != m["iterations"] or m["kernelLaunches"] != 5+3*len(history):
            raise ValueError("missing real iterations/launches")
        last = math.inf
        for row in history:
            inertia = float(row["inertia"])
            if not math.isfinite(inertia) or inertia > last + max(1, last)*1e-4:
                raise ValueError("inertia increased")
            last = inertia
        expected_stop = "CONVERGED" if float(history[-1]["shift"]) <= 1e-8 else "MAX_ITERATIONS"
        if m["stopReason"] != expected_stop:
            raise ValueError("incorrect convergence claim")
        distances = np.fromfile(folder / "distances.f32", "<f4")
        if np.any(distances < 0) or abs(float(distances.astype(np.float64).sum())-m["inertia"]) > max(1, m["inertia"])*1e-6:
            raise ValueError("final inertia inconsistent")
        m["labelAgreement"] = float(np.mean(labels == ref))
        m["verificationScope"] = "all labels, distances, centers, stats; independent CPU float64"
    elif app == 'operators':
        if m.get('kernelLaunches')!=12 or m.get('mismatch')!=0 or m.get('result')!='PASS' or m.get('dimensions')!=load(reference/'metrics.json').get('dimensions'):
            raise ValueError('legacy operator suite failed/profile mismatch')
        names=['rmsnorm','layernorm','silu','gemm_gate_up','swiglu','ffn_output','rope_q','attention_probabilities','attention_output']
        for name in names:rows.append(compare(name,np.fromfile(reference/(name+'.f32'),'<f4'),np.fromfile(folder/(name+'.f32'),'<f4'),1e-4,1e-4))
        stages=list(csv.DictReader((folder/'stage_checks.csv').read_text().splitlines()))
        if not stages or any(int(r['mismatch']) for r in stages):raise ValueError('legacy operator stage check failed')
    elif app == "api":
        cases = m.get('cases',[])
        if not cases or any(c.get('result')!='PASS' or c.get('exitCode')!=0 or not c.get('calledAPIs') for c in cases):
            raise ValueError('missing/failed actual API cases')
        union = {api for c in cases for api in c['calledAPIs']}
        if m.get('uniqueAPIs')!=len(union) or m.get('executedCases')!=len(cases):
            raise ValueError('API count inconsistent')
        rows=[{'stage':c['case'],'elements':len(c['calledAPIs']),'mismatch':0,'maxAbsError':0} for c in cases]
    elif app == "image":
        if m.get("kernelLaunches") != 6 or m.get("mismatch") != 0 or m.get("result") != "PASS" or m.get("checkedElements", 0) < cfg["size"]**2:
            raise ValueError("image numerical evidence missing")
        stages = list(csv.DictReader((folder / "stage_checks.csv").read_text().splitlines()))
        if {r['stage'] for r in stages} != {'gaussian','difference','sobel','threshold','erosion','opening','tile_counts'} or any(int(r["mismatch"]) or int(r["elements"]) <= 0 for r in stages):
            raise ValueError("image stages incomplete")
        for name in ("input.pgm", "reference.pgm", "mask.pgm", "overlay.ppm", "regions.csv", "detection.json"):
            if (folder / name).stat().st_size == 0:
                raise ValueError("empty image artifact " + name)
        detection = load(folder / "detection.json")
        if f"{cfg['size']}x{cfg['size']}" not in m.get("dimensions", ""):
            raise ValueError("image profile mismatch")
        rows = [{"stage": "image-independent-CPU", "elements": m["checkedElements"], "mismatch": m["mismatch"], "maxAbsError": m["maxAbsError"]}]
    else:
        raise ValueError("unsupported numerical verifier " + app)
    failed = sum(r["mismatch"] for r in rows)
    report = {"result": "FAIL" if failed else "PASS", "mismatch": failed, "checkedElements": sum(r["elements"] for r in rows), "rows": rows}
    write(folder / "verification.json", report)
    m.update(result=report["result"], mismatch=failed, checkedElements=report["checkedElements"], maxAbsError=max((r["maxAbsError"] or 0) for r in rows))
    write(folder / "metrics.json", m)
    if failed:
        raise ValueError(f"independent numerical mismatch={failed}")
    return report


def verify_run(folder):
    """Use recorded observation time windows, never today's health for old runs."""
    folder = Path(folder)
    m = load(folder / "manifest.json")
    if m["exitCode"] != 0:
        raise ValueError("application exit code is nonzero")
    for name, digest in m["files"].items():
        path = (folder / name).resolve()
        if not path.is_relative_to(folder.resolve()) or not path.is_file() or sha(path) != digest:
            raise ValueError("missing/changed artifact: " + name)
    if m.get('verification') == 'job':
        summary=load(folder/'summary.json')
        numerical=load(folder/'artifacts/verification.json')
        if numerical.get('result') != 'PASS' or numerical.get('mismatch') != 0 or numerical.get('checkedElements',0) < 1:
            raise ValueError('missing actual job numerical proof')
        if m['mode']=='managed':
            from .jobs import execution_summary
            w,pod,lease=(load(folder/('platform/'+n+'.json')) for n in ('workload','pod','lease'))
            status=w.get('status',{})
            if status.get('podRef',{}).get('uid') != pod['metadata']['uid'] or lease['spec']['owner']['uid'] != w['metadata']['uid'] or status.get('allocationRef') != lease['metadata']['name']:
                raise ValueError('job Workload/Pod/Lease identity mismatch')
            if execution_summary(w,pod,lease)['result'] != 'PASS' or load(folder/'platform/own-claims-after.json')['items']:
                raise ValueError('job execution/own resource cleanup failed')
        if summary.get('result') != 'PASS':raise ValueError('job summary failed')
        return summary
    numerical = load(folder / "artifacts/verification.json")
    metrics = load(folder / "artifacts/metrics.json")
    if numerical.get("result") != "PASS" or numerical.get("mismatch") != 0 or numerical.get("checkedElements", 0) <= 0 or metrics.get("result") != "PASS" or metrics.get("mismatch") != 0:
        raise ValueError("missing actual numerical proof")
    if metrics.get('kernelLaunches',0)<1:raise ValueError('no actual device kernels')
    topology = load(folder / "execution/topology.json")
    if topology.get("scope") not in {"Same-host isolated TCP", "Physical two-host"}:
        raise ValueError("topology unconfirmed")
    if topology.get('scope')=='Physical two-host' and not topology.get('physicalTwoHostValidated'):
        raise ValueError('physical two-host identity not validated')
    inspection = load(folder / "execution/local-inspection.json")
    if inspection.get("devices") or inspection.get("privileged") or inspection.get("nativeSdkPresent") or inspection.get("nativeProbeExitCode") in (None, 0):
        raise ValueError("client isolation/native negative proof missing")
    before, active, after = [load(folder / f"execution/remote-{stage}.json") for stage in ("before", "active", "after")]
    for snapshot in (before, active, after):
        data = snapshot["data"]
        if not data.get("healthy") or data.get("cleanupErrors") != 0 or not isinstance(data.get("activeSessions"), int):
            raise ValueError("invalid runtime observation")
        if not 0 <= snapshot["collectedAt"] - snapshot["requestedAt"] <= 10:
            raise ValueError("observation is not fresh in acceptance window")
    if before["data"]["activeSessions"] != 0 or active["data"]["activeSessions"] < 1 or after["data"]["activeSessions"] != 0:
        raise ValueError("session lifecycle not proved")
    events = [json.loads(line) for line in (folder / "execution/server-events.jsonl").read_text().splitlines()]
    accepted = [e for e in events if e.get("event") == "native_launch" and e.get("accepted") is True]
    synced = [e for e in events if e.get("event") == "native_sync" and e.get("accepted") is True]
    if len(accepted) < metrics.get("kernelLaunches", 1) or not synced or max(e["timestamp"] for e in synced) < max(e["timestamp"] for e in accepted):
        raise ValueError("server native launch/sync evidence incomplete")
    if m["mode"] == "managed":
        w, pod, lease, endpoint = [load(folder / ("platform/"+name+".json")) for name in ("workload", "pod", "lease", "endpoint-after")]
        status = w.get("status", {})
        if status.get("phase") != "Succeeded" or status.get("selectedMode") != "Remote" or status.get("podRef", {}).get("uid") != pod["metadata"]["uid"] or status.get("allocationRef") != lease["metadata"]["name"] or lease['spec']['owner']['uid'] != w['metadata']['uid']:
            raise ValueError("Workload/Pod/Lease identity mismatch")
        terminated = [c.get("state", {}).get("terminated", {}) for c in pod.get("status", {}).get("containerStatuses", []) if c["name"] == "worker"]
        if len(terminated) != 1 or terminated[0].get("exitCode") != 0 or lease.get("status", {}).get("phase") != "Released":
            raise ValueError("worker failure/lease not Released")
        if endpoint["metadata"]["uid"] != m["endpointUID"] or endpoint["status"].get("activeSessions") != 0 or endpoint["status"].get("reserved", 0) != 0 or endpoint["status"].get("available") != len(endpoint["spec"]["devices"]):
            raise ValueError("endpoint not restored")
        from .system import fresh
        if not fresh(endpoint,m['finishedAt']):
            raise ValueError('endpoint observation stale in acceptance window')
        if load(folder / "platform/claims-after.json")["items"]:
            raise ValueError("claim not released")
    return {"result": "PASS", "numerical": numerical, "acceptedLaunches": len(accepted), "completedSyncs": len(synced), "scope": topology["scope"]}
