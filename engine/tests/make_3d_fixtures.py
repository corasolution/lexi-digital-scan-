"""Synthetic 3D scans: a textured vase (like a phone photogrammetry export) with floating
fragments, in the formats scanning apps produce: GLB, OBJ+MTL+PNG, a .zip, STL (mm, Z-up), PLY."""
import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
import zipfile
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image, ImageDraw

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "fixtures3d")
OUT.mkdir(parents=True, exist_ok=True)
rng = np.random.default_rng(3)


def vase(n_seg=96, n_rings=80):
    # profile radius by height (metres): base, belly, neck, lip — ~24 cm tall
    h = np.linspace(0, 0.24, n_rings)
    r = 0.045 + 0.04 * np.sin(np.pi * h / 0.17) * (h < 0.17) + 0.018 * (h >= 0.17) + 0.008 * np.exp(-((h - 0.235) / 0.004) ** 2)
    r = np.maximum(r, 0.02)
    a = np.linspace(0, 2 * np.pi, n_seg + 1)
    V, UV = [], []
    for i in range(n_rings):
        for j in range(n_seg + 1):
            V.append([r[i] * np.cos(a[j]), h[i], r[i] * np.sin(a[j])])
            UV.append([j / n_seg, i / (n_rings - 1)])
    F = []
    W = n_seg + 1
    for i in range(n_rings - 1):
        for j in range(n_seg):
            p = i * W + j
            F += [[p, p + W, p + 1], [p + 1, p + W, p + W + 1]]
    # bottom cap
    c = len(V)
    V.append([0, 0, 0]); UV.append([0.5, 0.0])
    for j in range(n_seg):
        F.append([c, j + 1, j])
    V, UV, F = np.array(V), np.array(UV), np.array(F)
    V += rng.normal(0, 0.0003, V.shape)  # scan noise
    return V, UV, F


def texture(w=512, h=512):
    im = Image.new("RGB", (w, h), (176, 104, 62))  # terracotta
    d = ImageDraw.Draw(im)
    for y in (90, 260, 300, 430):
        d.rectangle([0, h - y - 10, w, h - y + 10], fill=(40, 28, 22))
    for x in range(0, w, 32):
        d.polygon([(x, h - 280), (x + 16, h - 250), (x + 32, h - 280)], fill=(222, 190, 140))
    arr = np.asarray(im).astype(np.int16) + rng.integers(-12, 12, (h, w, 3))
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


V, UV, F = vase()
tex = texture()
mat = trimesh.visual.material.SimpleMaterial(image=tex)
m = trimesh.Trimesh(V, F, visual=trimesh.visual.TextureVisuals(uv=UV, image=tex, material=mat), process=False)
# floaters: bits of table / background the scan app picked up
floaters = []
for _ in range(6):
    s = trimesh.creation.icosphere(subdivisions=1, radius=float(rng.uniform(0.003, 0.008)))
    s.apply_translation(rng.uniform([-0.15, 0, -0.15], [0.15, 0.05, 0.15]))
    floaters.append(s)
fl = trimesh.util.concatenate(floaters)
fl.visual = trimesh.visual.TextureVisuals(uv=np.zeros((len(fl.vertices), 2)) + 0.01, image=tex, material=mat)
scan = trimesh.util.concatenate([m, fl])

scene = trimesh.Scene(scan)
(OUT / "vase_scan.glb").write_bytes(scene.export(file_type="glb"))
objdir = OUT / "vase_obj"
objdir.mkdir(exist_ok=True)
scan.export(str(objdir / "vase.obj"))
with zipfile.ZipFile(OUT / "vase_scan.zip", "w") as z:
    for f in objdir.iterdir():
        z.write(f, f"scan/{f.name}")
# STL in millimetres, Z-up (common for desktop structured-light scanners)
stl = trimesh.Trimesh(V * 1000, F, process=False)
stl.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
stl.export(str(OUT / "vase_mm_zup.stl"))
ply = trimesh.Trimesh(V, F, vertex_colors=np.tile([176, 104, 62, 255], (len(V), 1)), process=False)
ply.export(str(OUT / "vase_colors.ply"))
print("3D fixtures in", OUT, sorted(p.name for p in OUT.rglob("*") if p.is_file()))


# ---- photogrammetry test set: a richly textured object "photographed" in an orbit -----------------
from lexi_engine.mesh3d import render_camera  # noqa: E402

shots = OUT / "orbit"
shots.mkdir(exist_ok=True)
obj = trimesh.creation.icosphere(subdivisions=5, radius=0.1)          # ~20k faces
obj.vertices *= [1.0, 1.35, 0.8]                                     # a stone-like ellipsoid
obj.vertices += obj.vertex_normals * rng.normal(0, 0.0008, (len(obj.vertices), 1))
fc = rng.integers(30, 230, (len(obj.faces), 3)).astype(np.float32)   # high-frequency surface detail
blobs = rng.integers(0, len(obj.faces), 60)
for b in blobs:
    near = np.linalg.norm(obj.triangles_center - obj.triangles_center[b], axis=1) < 0.03
    fc[near] = fc[near] * 0.3 + rng.integers(0, 255, 3) * 0.7
n = 0
for el in (15, 40):
    for az in range(0, 360, 20):
        img = render_camera(obj, az, el, size=900, fov_deg=45, light_world=True, colors=fc, bg=(236, 236, 232))
        n += 1
        img.save(shots / f"IMG_{n:04d}.jpg", quality=92)
print("orbit photos:", n)
