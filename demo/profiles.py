"""One scale contract for the launcher, references, images and verifier."""
import json
from pathlib import Path

PROFILES = json.loads(Path(__file__).with_name('profiles.json').read_text())
SIZES = ('smoke', 'medium', 'large', 'demo')


def plan(app, size, backend):
    if app == 'api':
        return {'profile': 'smoke', 'batches': 1, 'seed': 42}
    if app in {'operators','hold'}:
        return {'profile':size,'batches':1,'seed':42}
    cfg = dict(PROFILES[app][size])
    batches = cfg.pop('batches', 1)
    for key,value in cfg.items():
        if isinstance(value,dict):cfg[key]=value[backend]
    return dict(cfg, batches=batches.get(backend, 1) if isinstance(batches, dict) else batches,
                profile=cfg.get('profile', size), seed=42)


def reference_name(app, cfg, index=0):
    if cfg.get('datasets'):index %= cfg['datasets']
    base = app + '-' + cfg.get('referenceProfile',cfg['profile'])
    return base + (f'-seed{42+index}' if app == 'kmeans' and index else '')


def batch_seed(app,cfg,index):
    return 42+(index % cfg.get('datasets',cfg['batches'])) if app in {'kmeans','image'} else 42
