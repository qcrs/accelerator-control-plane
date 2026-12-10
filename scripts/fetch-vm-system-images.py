#!/usr/bin/env python3
"""Fetch pinned public ARM64 system images into a verified OCI archive."""
import concurrent.futures
import hashlib
import io
import json
from pathlib import Path
import tarfile
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'dist/ubuntu-client-vm-20261210/local-platform-assets'
BLOBS = OUT / 'system-oci-blobs'
ACCEPT = ', '.join(['application/vnd.oci.image.index.v1+json',
                    'application/vnd.oci.image.manifest.v1+json',
                    'application/vnd.docker.distribution.manifest.list.v2+json',
                    'application/vnd.docker.distribution.manifest.v2+json'])
IMAGES = [('rancher/local-path-provisioner', 'v0.0.37'),
          ('rancher/mirrored-coredns-coredns', '1.14.7'),
          ('rancher/mirrored-library-busybox', '1.37.0'),
          ('rancher/mirrored-pause', '3.10.2'),
          ('rancher/klipper-helm', 'v0.13.3-build20261021')]


def fetch(repo, token, kind, key):
    url = 'https://registry-1.docker.io/v2/' + repo + '/' + kind + '/' + key
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + token, 'Accept': ACCEPT})
    with urllib.request.urlopen(request, timeout=90) as r:
        value = r.read()
    if key.startswith('sha256:') and hashlib.sha256(value).hexdigest() != key[7:]:
        raise ValueError('Digest mismatch: ' + repo + ' ' + key)
    return value


def image(row):
    repo, tag = row
    url = 'https://auth.docker.io/token?' + urllib.parse.urlencode({'service': 'registry.docker.io', 'scope': 'repository:' + repo + ':pull'})
    with urllib.request.urlopen(url, timeout=30) as r:
        token = json.load(r)['token']
    top = fetch(repo, token, 'manifests', tag)
    source_digest = 'sha256:' + hashlib.sha256(top).hexdigest()
    manifest = json.loads(top)
    if 'manifests' in manifest:
        desc = next(v for v in manifest['manifests'] if v.get('platform', {}).get('os') == 'linux' and v['platform'].get('architecture') == 'arm64')
        raw = fetch(repo, token, 'manifests', desc['digest'])
        manifest = json.loads(raw)
    else:
        raw = top
        desc = {'digest': source_digest, 'size': len(raw), 'mediaType': manifest['mediaType']}
    used = {desc['digest']}
    (BLOBS / desc['digest'][7:]).write_bytes(raw)
    for layer in [manifest['config'], *manifest['layers']]:
        digest = layer['digest']
        p = BLOBS / digest[7:]
        if not p.exists() or hashlib.sha256(p.read_bytes()).hexdigest() != digest[7:]:
            value = fetch(repo, token, 'blobs', digest)
            if len(value) != layer['size']:
                raise ValueError('Blob length mismatch: ' + digest)
            p.write_bytes(value)
        used.add(digest)
    name = 'docker.io/' + repo + ':' + tag
    desc = dict(desc, annotations={'io.containerd.image.name': name, 'org.opencontainers.image.ref.name': name},
                platform={'os': 'linux', 'architecture': 'arm64'})
    print('Verified', name, desc['digest'], flush=True)
    return desc, used, {'image': name, 'sourceIndexDigest': source_digest, 'arm64ManifestDigest': desc['digest']}


def main():
    BLOBS.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(image, IMAGES))
    archive = OUT / 'k3s-system-images-complete.tar'
    temporary = archive.with_suffix('.tar.building')
    with tarfile.open(temporary, 'w') as tar:
        for name, value in [('oci-layout', {'imageLayoutVersion': '1.0.0'}),
                            ('index.json', {'schemaVersion': 2, 'manifests': [d for d, _, _ in rows]})]:
            data = json.dumps(value).encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for digest in sorted(set().union(*(used for _, used, _ in rows))):
            tar.add(BLOBS / digest[7:], arcname='blobs/sha256/' + digest[7:])
    temporary.replace(archive)
    metadata = {'archive': archive.name, 'sha256': hashlib.sha256(archive.read_bytes()).hexdigest(),
                'images': [m for _, _, m in rows], 'architecture': 'linux/arm64',
                'scope': 'Public registry download; all config, manifest and layer digests checked; host cache untouched'}
    (OUT / 'k3s-system-images-complete.json').write_text(json.dumps(metadata, indent=2) + '\n')
    print('Complete OCI archive:', archive, archive.stat().st_size, 'bytes', flush=True)


if __name__ == '__main__':
    main()
