"""Prepare every declared distinct Demo reference before the presentation."""
import os
from pathlib import Path
from .profiles import plan, reference_name, batch_seed
from .reference import generate
from .system import ROOT


def main():
    root=Path(os.environ.get('DEMO_REFERENCES', ROOT/'bin/demo/references'))
    for app in ('transformer', 'kmeans'):
        for backend in ('corex', 'mlu'):
            cfg=plan(app, 'demo', backend)
            for index in range(cfg['batches']):
                folder=root/reference_name(app, cfg, index)
                if not (folder/'manifest.json').is_file():
                    generate(app, cfg.get('referenceProfile',cfg['profile']), folder, batch_seed(app,cfg,index))


if __name__ == '__main__':
    main()
