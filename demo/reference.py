"""Independent NumPy/CPU references. Never loads a remote or native device library."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PROFILES = json.loads((HERE / "profiles.json").read_text())


def deterministic(n, seed, scale=1, start=0):
    with np.errstate(over="ignore"):
        v = np.arange(start, start+n, dtype=np.uint32) + np.uint32((seed * 747796405) & 0xffffffff)
        v = (v ^ (v >> 16)) * np.uint32(2246822519)
        v = (v ^ (v >> 13)) * np.uint32(3266489917)
        v ^= v >> 16
    return ((v % 2049).astype(np.int32) - 1024).astype(np.float32) * np.float32(scale / 1024)


def save(folder, name, value):
    np.asarray(value, dtype="<f4").tofile(folder / (name + ".f32"))


def transformer(folder, size, seed=42):
    cfg = PROFILES["transformer"][size]
    s, h, heads, ff, layers, steps = (cfg[k] for k in ("sequence", "hidden", "heads", "intermediate", "layers", "decode"))
    hd, cap = h // heads, s + steps
    x = deterministic(s * h, seed).reshape(s, h)
    decode = deterministic(steps * h, seed + 1).reshape(steps, h)
    save(folder, "input", x)
    save(folder, "decode-input", decode)
    weights, caches = [], []
    for layer in range(layers):
        w = {}
        for idx, (name, shape) in enumerate((("qkv", (h, 3*h)), ("o", (h, h)), ("gate", (h, ff)), ("up", (h, ff)), ("down", (ff, h)), ("g1", (h,)), ("g2", (h,)))):
            w[name] = deterministic(int(np.prod(shape)), seed + 10 + layer * 7 + idx, .125 if name.startswith("g") and name in {"g1", "g2"} else .015625).reshape(shape)
            if name in {"g1", "g2"}:
                w[name] += 1
            save(folder, f"layer{layer}-{name}", w[name])
        weights.append(w)
        caches.append((np.zeros((heads, cap, hd), np.float32), np.zeros((heads, cap, hd), np.float32)))

    def norm(x, gamma):
        z = x.astype(np.float64)
        return (z / np.sqrt(np.mean(z*z, axis=-1, keepdims=True) + 1e-5) * gamma).astype(np.float32)

    def mm(a, b):
        return (a.astype(np.float64) @ b.astype(np.float64)).astype(np.float32)

    outputs = []
    for step in range(-1, steps):
        start = 0 if step == -1 else s + step
        if step >= 0:
            x = decode[step:step+1].copy()
        rows, length = len(x), start + len(x)
        for layer, w in enumerate(weights):
            tag = ("prefill" if step == -1 else f"decode{step}") + f"-L{layer}-"

            def checkpoint(name, value):
                if size == "smoke":
                    save(folder, tag + name, value)

            z = norm(x, w["g1"])
            checkpoint("norm1", z)
            qkv = mm(z, w["qkv"])
            checkpoint("qkv", qkv)
            q, k, v = (a.reshape(rows, heads, hd).transpose(1, 0, 2).copy() for a in np.split(qkv, 3, axis=1))
            angles = np.arange(start, length, dtype=np.float64)[:, None] / (10000.0 ** (np.arange(0, hd, 2, dtype=np.float64) / hd))
            cs, sn = np.cos(angles), np.sin(angles)
            for tensor in (q, k):
                even, odd = tensor[..., ::2].astype(np.float64), tensor[..., 1::2].astype(np.float64)
                tensor[..., ::2] = even*cs-odd*sn
                tensor[..., 1::2] = even*sn+odd*cs
            kc, vc = caches[layer]
            kc[:, start:length], vc[:, start:length] = k, v
            checkpoint('cache-k',kc);checkpoint('cache-v',vc)
            scores = (q.astype(np.float64) @ kc[:, :length].astype(np.float64).transpose(0, 2, 1) / np.sqrt(hd)).astype(np.float32)
            mask = np.arange(length)[None, :] > np.arange(start, length)[:, None]
            scores[:, mask] = -1e20
            exp = np.exp(scores.astype(np.float64)-scores.max(axis=-1, keepdims=True))
            p = (exp / exp.sum(axis=-1, keepdims=True)).astype(np.float32)
            checkpoint("prob", p)
            att = (p.astype(np.float64) @ vc[:, :length].astype(np.float64)).astype(np.float32).transpose(1, 0, 2).reshape(rows, h)
            checkpoint("attention", att)
            x = x + mm(att, w["o"])
            z = norm(x, w["g2"])
            checkpoint("norm2", z)
            gate, up = mm(z, w["gate"]), mm(z, w["up"])
            activation = (gate.astype(np.float64)/(1+np.exp(-gate.astype(np.float64)))*up).astype(np.float32)
            checkpoint("swiglu", activation)
            x = x + mm(activation, w["down"])
            checkpoint("output", x)
        if step == -1:
            save(folder, "prefill", x)
        else:
            outputs.append(x.copy())
    save(folder, "decode", np.concatenate(outputs))
    for layer, (kc, vc) in enumerate(caches):
        save(folder, f"cache-L{layer}-k", kc)
        save(folder, f"cache-L{layer}-v", vc)
    return cfg


def kmeans_data(n, d, k, seed):
    data = np.empty((d, n), np.float32)
    samples = np.arange(n)
    for feature in range(d):
        # Counter indexing matches the application without sharing its kernels.
        noise = deterministic(n, seed, .3 if seed == 42 else .3+(seed % 5)*.2, feature*n)
        center = (samples % k).astype(np.float32)*np.float32(6 if seed == 42 else 6+(seed % 3)*.2)
        data[feature] = 7 if feature == 0 else center*np.float32(-1 if feature % 2 else 1) + np.float32(feature*.125) + noise + np.where((samples > k) & (samples % 997 == 0), np.float32(20), np.float32(0))
    return data


def kmeans(folder, size, seed=42):
    cfg = PROFILES["kmeans"][size]
    n, d, k, maximum = (cfg[key] for key in ("samples", "dimensions", "clusters", "iterations"))
    raw = kmeans_data(n, d, k, seed).astype(np.float64)
    mean, std = raw.mean(axis=1), raw.std(axis=1)
    inv = np.divide(1., std, out=np.zeros_like(std), where=std > 1e-4)
    stats = np.stack((mean, inv), axis=1)
    save(folder, "feature_stats", stats)
    x = ((raw - mean[:, None]) * inv[:, None]).T.copy()
    del raw
    centers = x[:k].copy()

    def assign(centers):
        labels, distances = np.empty(n, np.int32), np.empty(n, np.float64)
        for begin in range(0, n, 65536):
            points = x[begin:begin+65536]
            distances2 = (points*points).sum(1)[:, None] - 2*(points @ centers.T) + (centers*centers).sum(1)[None, :]
            lab = distances2.argmin(1)  # first / smallest cluster wins ties
            labels[begin:begin+len(points)] = lab
            distances[begin:begin+len(points)] = ((points - centers[lab])**2).sum(1)
        return labels, distances

    convergence = []
    for iteration in range(maximum):
        labels, distance = assign(centers)
        counts = np.bincount(labels, minlength=k)
        new = centers.copy()
        for cluster in range(k):
            if counts[cluster]:
                new[cluster] = x[labels == cluster].mean(0)
        shift = float(((new-centers)**2).sum())
        convergence.append([iteration+1, float(distance.sum()), shift])
        centers = new
        if shift <= 1e-8:
            break
    labels, distance = assign(centers)
    labels.astype("<i4").tofile(folder / "labels.i32")
    save(folder, "distances", distance)
    save(folder, "centroids", centers)
    (folder / "convergence.json").write_text(json.dumps(convergence))
    return dict(cfg, iterationsExecuted=len(convergence), inertia=float(distance.sum()), comparison="all labels, distances, centers; independent float64 CPU", stopReason="CONVERGED" if convergence[-1][2] <= 1e-8 else "MAX_ITERATIONS")


def generate(app, size, folder, seed=42):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    cfg = globals()[app](folder, size, seed)
    manifest = {"experiment": app, "profile": size, "seed": seed, "reference": "independent CPU NumPy float64", "config": cfg,
                "referenceSourceSha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "files": {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in folder.iterdir() if f.is_file()}}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"[INFO] CPU 参考完成 / CPU reference complete: {app} {size}", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("experiment", choices=["transformer", "kmeans"])
    p.add_argument("--size", choices=["smoke", "medium", "large", "demo"], required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument('--seed', type=int, default=42)
    a = p.parse_args()
    generate(a.experiment, a.size, a.out, a.seed)
