#!/usr/bin/env python3
"""Prepare an unprivileged, directory-local QEMU smoke environment."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import gzip
import json
import os
import subprocess
import struct
import urllib.request

SOURCE = Path(__file__).resolve().parent
LAB = SOURCE.parents[1] / 'dist/vm-safe-smoke-20261210'
DOWNLOADS = LAB / "downloads"
ROOT = LAB / "qemu-root"
for folder in (DOWNLOADS, ROOT, LAB / "logs"):
    folder.mkdir(parents=True, exist_ok=True)


def command(args):
    return subprocess.run(args, text=True, capture_output=True, check=True).stdout


queue = ["qemu-system-arm"]
seen = set()
packages = []
while queue:
    pkg = queue.pop(0)
    if pkg in seen:
        continue
    seen.add(pkg)
    state = subprocess.run(
        ["dpkg-query", "-W", "-f=${db:Status-Status}", pkg],
        text=True, capture_output=True,
    )
    if state.stdout == "installed":
        continue
    fields = {}
    for line in command(["apt-cache", "show", "--no-all-versions", pkg]).split("\n\n", 1)[0].splitlines():
        if not line.startswith(" ") and ": " in line:
            key, value = line.split(": ", 1)
            fields[key] = value
    if "Filename" not in fields:
        raise RuntimeError("No package download metadata: " + pkg)
    row = {k: fields[k] for k in ("Package", "Version", "Architecture", "Filename", "Size", "SHA256")}
    row["url"] = "https://ports.ubuntu.com/ubuntu-ports/" + row["Filename"]
    row["path"] = str(DOWNLOADS / Path(row["Filename"]).name)
    packages.append(row)
    for line in command(["apt-cache", "depends", "--important", pkg]).splitlines():
        if line.lstrip().startswith(("Depends:", "PreDepends:")):
            dep = line.split(":", 1)[1].strip()
            if not dep.startswith("<"):
                queue.append(dep)

(LAB / "package-manifest.json").write_text(json.dumps(packages, indent=2) + "\n")
print("Directory-local packages:", len(packages), "bytes:", sum(int(p["Size"]) for p in packages), flush=True)


def download(row):
    path = Path(row["path"])
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != row["SHA256"]:
        with urllib.request.urlopen(row["url"], timeout=45) as response:
            content = response.read()
        actual = hashlib.sha256(content).hexdigest()
        if actual != row["SHA256"]:
            raise RuntimeError("Package SHA256 mismatch: " + row["Package"])
        path.write_bytes(content)
    print("Verified", row["Package"], flush=True)


with ThreadPoolExecutor(max_workers=4) as pool:
    list(pool.map(download, packages))
for row in packages:
    subprocess.run(["dpkg-deb", "--extract", row["path"], str(ROOT)], check=True)

env = os.environ.copy()
env["LD_LIBRARY_PATH"] = ":".join(str(ROOT / p) for p in ("usr/lib/aarch64-linux-gnu", "lib/aarch64-linux-gnu"))
env["QEMU_MODULE_DIR"] = str(ROOT / "usr/lib/aarch64-linux-gnu/qemu")
qemu = ROOT / "usr/bin/qemu-system-aarch64"
version = subprocess.run([str(qemu), "--version"], env=env, text=True, capture_output=True, check=True)
(LAB / "logs/qemu-version.txt").write_text(version.stdout + version.stderr)
print(version.stdout.strip(), flush=True)

sources = []
base = "https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/aarch64/netboot/"
for name in ("vmlinuz-virt", "initramfs-virt"):
    path = DOWNLOADS / name
    if not path.exists():
        with urllib.request.urlopen(base + name, timeout=45) as response:
            content = response.read()
            metadata = dict(response.headers)
        path.write_bytes(content)
    else:
        metadata = {}
    row = {"name": name, "url": base + name, "bytes": path.stat().st_size,
           "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "headers": metadata}
    sources.append(row)
    print("Guest boot asset", name, row["bytes"], row["sha256"], flush=True)
(LAB / "guest-boot-sources.json").write_text(json.dumps(sources, indent=2) + "\n")
kernel = (DOWNLOADS / "vmlinuz-virt").read_bytes()
if kernel[4:8] == b'zimg':
    offset, length = struct.unpack_from('<II', kernel, 8)
    kernel = gzip.decompress(kernel[offset:offset + length])
if kernel[56:60] != b'ARM\x64':
    raise RuntimeError('Guest kernel is not an ARM64 Linux Image')
(DOWNLOADS / 'Image').write_bytes(kernel)
print("PREPARE_COMPLETE", flush=True)
