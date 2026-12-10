#!/usr/bin/env python3
"""Freshly compile the selected demo source, build its image, then submit it."""
import json
from pathlib import Path
import sys
import uuid

from build import ROOT, EVIDENCE, record
from build_workloads import main as build_workloads

sys.path.insert(0, str(ROOT))
from demo.cli import main as run_cli, parser
from demo.verification import write


def main(argv=None):
    config = ROOT / 'bin/demo/config.vm-local.json'
    values = ['--config', str(config), '--lang', 'zh', 'run', '--verification', 'job',
              *(sys.argv[1:] if argv is None else argv)]
    args = parser().parse_args(values)
    if args.experiment == 'api':
        raise SystemExit('run-source supports image/kmeans/transformer; API probes use the existing run command.')
    if Path(args.config).resolve() != config.resolve():
        raise SystemExit('run-source uses the local VM configuration only.')
    backends = ['corex', 'mlu'] if args.backend == 'both' else [args.backend]
    stage = '源码任务：编译后提交'
    target = f'{args.experiment}; backends={",".join(backends)}'
    record(stage, 'Running', target + '; fresh compilation before creating Workload/Lease')
    try:
        build_workloads(['--backends', *backends, '--apps', args.experiment])
        current = json.loads(config.read_text())
        current['workspaceRoot'] = str(ROOT)
        snapshot = EVIDENCE / ('source-task-' + uuid.uuid4().hex + '.config.json')
        write(snapshot, current)
        values[1] = str(snapshot)
        for backend in backends:
            print('SOURCE_TASK_IMAGE ' + json.dumps({'backend': backend, 'app': args.experiment,
                  'image': current['backends'][backend]['image'],
                  'applicationSha256': current['backends'][backend]['applicationHashes'][args.experiment]}), flush=True)
        record(stage, 'Running', target + '; compilation and image import succeeded; submitting task')
        result = run_cli(values)
    except Exception as error:
        record(stage, 'Failed', target + '; ' + str(error))
        raise
    record(stage, 'Succeeded' if result == 0 else 'Failed', target + '; see run ID for execution and verification')
    return result


if __name__ == '__main__':
    sys.exit(main())
