"""Render only measured tensors and assignments; no device simulation."""
import csv
import importlib.util
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from .reference import PROFILES
from .verification import load, write

COLORS = [(40, 160, 230), (235, 90, 90), (40, 175, 125), (230, 165, 45), (160, 100, 225), (40, 190, 200), (215, 100, 180), (140, 180, 75)]


def render(folder, reference, app, size):
    folder = Path(folder)
    if size == 'demo' and app != 'api':
        batches=load(folder/'batches.json')
        # A representative preview; every batch retains its full raw evidence.
        first=batches['batches'][0]
        return render(folder/first['directory'], Path(reference).parent/first['reference'], app, batches['config']['profile'])
    m = load(folder / "metrics.json")
    if app == "image":
        source = Path(__file__).resolve().parents[1] / "examples/compute-suite/render.py"
        spec = importlib.util.spec_from_file_location("existing_image_renderer", source)
        module = importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        module.render(folder)
        Image.open(folder / "overlay.png").save(folder / "inspection_labeled.png")
    elif app == "transformer":
        s = PROFILES[app][size]["sequence"]
        p = np.fromfile(folder / "attention_head0.f32", "<f4").reshape(s, s)
        heat = np.clip(p*s/3, 0, 1)
        rgb = np.stack((np.minimum(1, heat*2), np.maximum(0, 1-np.abs(heat*2-1)), np.maximum(0, 1-heat*2)), axis=-1)
        Image.fromarray((rgb*255).astype(np.uint8)).resize((768, 768)).save(folder / "attention_head0.png")
    elif app == "kmeans":
        cfg = {key:m[key] for key in ('samples','dimensions','clusters')}
        n, d, k = (cfg[key] for key in ("samples", "dimensions", "clusters"))
        labels, distances = np.fromfile(folder / "labels.i32", "<i4"), np.fromfile(folder / "distances.f32", "<f4")
        centers = np.fromfile(folder / "centroids.f32", "<f4").reshape(k, d)
        stats = np.fromfile(folder / "feature_stats.f32", "<f4").reshape(d, 2)
        indices = np.linspace(0, n-1, min(n, 4000), dtype=np.int64)
        points = []
        for feature in (1, 2):
            with np.errstate(over="ignore"):
                v = (indices+feature*n).astype(np.uint32)+np.uint32((42*747796405)&0xffffffff)
                v = (v^(v>>16))*np.uint32(2246822519);v = (v^(v>>13))*np.uint32(3266489917);v ^= v>>16
            noise = ((v%2049).astype(np.int32)-1024).astype(np.float32)*np.float32(.3/1024)
            raw = (indices%k)*6*(-1 if feature%2 else 1)+feature*.125+noise+np.where((indices>k)&(indices%997==0), 20, 0)
            points.append((raw-stats[feature, 0])*stats[feature, 1])
        points = np.asarray(points).T
        low, high = points.min(0), points.max(0)

        def scatter(name, assigned):
            image = Image.new("RGB", (900, 650), "#101827");draw = ImageDraw.Draw(image)
            draw.text((30, 20), f"K-Means: N={n:,}, D={d}, K={k}; displayed {len(indices)} actual samples; features 1,2", fill="white")
            coords = 60+(points-low)/np.maximum(high-low, 1e-9)*[780, 510]
            for idx, (x, y) in enumerate(coords):
                color = COLORS[int(labels[indices[idx]])%len(COLORS)] if assigned else (130, 145, 165)
                draw.ellipse((x-2, 610-y, x+2, 614-y), fill=color)
            image.save(folder / name)
        scatter("clusters_before.png", False);scatter("clusters_after.png", True)
        history = list(csv.DictReader((folder / "convergence.csv").open()))
        image = Image.new("RGB", (900, 500), "#101827");draw = ImageDraw.Draw(image)
        vals = np.asarray([float(r["inertia"]) for r in history]);top = float(vals.max()) or 1
        coords = [(60+i*780/max(1,len(vals)-1), 440-v/top*350) for i,v in enumerate(vals)]
        draw.text((30, 20), "Actual device iterations / inertia (no performance metric)", fill="white")
        if len(coords)>1:draw.line(coords, fill="#40bbdb", width=3)
        for x,y in coords:draw.ellipse((x-4,y-4,x+4,y+4), fill="white")
        image.save(folder / "convergence.png")
        with (folder / "centroids.csv").open("w") as stream:
            writer = csv.writer(stream);writer.writerow(["cluster", *[f"feature_{i}" for i in range(d)]]);writer.writerows([[i,*center] for i,center in enumerate(centers)])
        threshold = float(np.partition(distances, int(np.ceil(.99*n))-1)[int(np.ceil(.99*n))-1])
        anomalies = np.flatnonzero(distances > threshold)
        with (folder / "anomalies.csv").open("w") as stream:
            writer = csv.writer(stream);writer.writerow(["sample", "cluster", "squared_distance", "synthetic_anomaly"])
            writer.writerows((int(i), int(labels[i]), float(distances[i]), bool(i>k and i%997==0)) for i in anomalies)
        truth = np.arange(n);truth = (truth>k)&(truth%997==0)
        tp = int(np.count_nonzero(truth[anomalies]))
        m.update(anomalyThreshold=threshold, anomalyThresholdMethod="nearest-rank 99th percentile; strict greater-than", anomalyCandidates=len(anomalies),
                 syntheticPrecision=tp/len(anomalies) if len(anomalies) else 0, syntheticRecall=tp/int(truth.sum()) if truth.any() else None,
                 visualization={"samples": len(indices), "features": [1,2], "fullDimensionsComputed": d, "sampleIndices": "evenly spaced in full result"})
        write(folder / "metrics.json", m)
