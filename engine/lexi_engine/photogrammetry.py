"""Photogrammetry: 3D model from a set of photos of an object (USB camera or phone).

Capture: 40–120 photos in 2–3 orbits (low / middle / high), ~60–70 % overlap, object fills
most of the frame, soft even light, no moving background. Every photo is a v1 page.

Pipeline
  1. check_coverage (CPU, any machine, a few minutes): COLMAP structure-from-motion on
     downscaled copies → which photos registered, sparse point cloud, camera ring.
     Tells staff BEFORE the long reconstruction whether to reshoot.
  2. reconstruct → new version kind="reconstructed", backend:
       "apple"  macOS 12+ Apple Silicon: RealityKit Object Capture via the bundled
                `lexi-objcap` Swift CLI (native/objcap). Best quality, textured, fast.
       "colmap" Windows/Linux with an NVIDIA GPU: COLMAP dense MVS (CUDA) + Poisson mesh,
                vertex colours from the fused cloud.
       "preview" anywhere, CPU only: screened Poisson on the sparse SfM cloud. Coarse shape for
                cataloguing and QA — NOT archival quality. Labelled as such in the version.
     "auto" picks apple > colmap (if CUDA) > preview.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

import numpy as np

Progress = Callable[[int, int, str], None]


def _noop(d: int, t: int, m: str) -> None:
    pass


def backends() -> dict:
    """What this machine can run."""
    import pycolmap

    objcap = os.environ.get("LEXI_OBJCAP") or shutil.which("lexi-objcap")
    colmap = os.environ.get("LEXI_COLMAP") or shutil.which("colmap")
    cuda = False
    if colmap:
        try:
            out = subprocess.run([colmap, "help"], capture_output=True, text=True, timeout=20).stdout
            cuda = "with CUDA" in out
        except Exception:
            pass
    apple = bool(objcap) and platform.system() == "Darwin" and platform.machine() == "arm64"
    return {
        "apple": apple, "objcap": objcap,
        "colmap": bool(colmap and cuda), "colmap_path": colmap, "colmap_cuda": cuda,
        "preview": True, "pycolmap": pycolmap.__version__, "pycolmap_cuda": bool(getattr(pycolmap, "has_cuda", False)),
        "auto": "apple" if apple else "colmap" if (colmap and cuda) else "preview",
    }


def _prep_images(pages: list[dict], dest: Path, max_side: int) -> list[str]:
    """Downscaled, EXIF-rotated JPEG copies for SfM (originals are never touched)."""
    from PIL import Image, ImageOps

    dest.mkdir(parents=True, exist_ok=True)
    names = []
    for p in pages:
        with Image.open(p["path"]) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((max_side, max_side))
            name = f"{p['seq']:04d}.jpg"
            im.save(dest / name, quality=92)
            names.append(name)
    return names


def run_sfm(pages: list[dict], work: Path, max_side: int = 1600, progress: Progress = _noop) -> dict:
    """COLMAP SfM on CPU via pycolmap. Returns the best reconstruction + per-photo registration."""
    import pycolmap

    img_dir, db = work / "images", work / "database.db"
    names = _prep_images(pages, img_dir, max_side)
    progress(1, 4, f"Finding features in {len(names)} photos")
    ext = pycolmap.FeatureExtractionOptions()
    ext.max_image_size = max_side
    pycolmap.extract_features(db, img_dir, camera_mode=pycolmap.CameraMode.SINGLE, extraction_options=ext)
    progress(2, 4, "Matching photos")
    if len(names) <= 80:
        pycolmap.match_exhaustive(db)
    else:
        opts = pycolmap.SequentialPairingOptions()
        opts.overlap = 12
        opts.loop_detection = False
        pycolmap.match_sequential(db, pairing_options=opts)
    progress(3, 4, "Solving camera positions")
    out = work / "sparse"
    out.mkdir(exist_ok=True)
    recs = pycolmap.incremental_mapping(db, img_dir, out)
    if not recs:
        return {"ok": False, "registered": [], "unregistered": names, "points": 0, "rec": None}
    rec = max(recs.values(), key=lambda r: r.num_reg_images())
    reg = sorted(rec.images[i].name for i in rec.reg_image_ids())
    return {"ok": True, "rec": rec, "registered": reg, "unregistered": sorted(set(names) - set(reg)),
            "points": rec.num_points3D(), "names": names}


def _ring_gaps(rec) -> list[float]:
    """Azimuth gaps (degrees) in the camera ring around the object — big gaps = missing angles."""
    centers = np.array([rec.images[i].projection_center() for i in rec.reg_image_ids()])
    pts = np.array([p.xyz for p in rec.points3D.values()]) if rec.num_points3D() else centers
    c = np.median(pts, axis=0)
    rel = centers - c
    # main axis of the ring = smallest variance direction of the camera centres
    u, s, vt = np.linalg.svd(rel - rel.mean(axis=0))
    a1, a2 = vt[0], vt[1]
    ang = np.sort(np.degrees(np.arctan2(rel @ a2, rel @ a1)) % 360)
    gaps = np.diff(np.concatenate([ang, ang[:1] + 360]))
    return sorted(gaps.round(1).tolist(), reverse=True)[:3]


def check_coverage(pages: list[dict], progress: Progress = _noop) -> dict:
    if len(pages) < 12:
        return {"verdict": "reshoot", "reasons": [f"only {len(pages)} photos — take at least 40 in 2–3 orbits"],
                "registered": 0, "total": len(pages)}
    with tempfile.TemporaryDirectory() as td:
        r = run_sfm(pages, Path(td), max_side=1200, progress=progress)
        progress(4, 4, "Checking coverage")
        total = len(pages)
        if not r["ok"]:
            return {"verdict": "reshoot", "reasons": ["photos could not be matched — add texture/markers, "
                    "more overlap, even light"], "registered": 0, "total": total}
        n = len(r["registered"])
        gaps = _ring_gaps(r["rec"])
        reasons = []
        if n / total < 0.8:
            reasons.append(f"{total - n} of {total} photos didn't fit the model (blurry, too little overlap, or moved)")
        if gaps and gaps[0] > 45:
            reasons.append(f"a {gaps[0]:.0f}° gap around the object has no photos — shoot that side")
        if r["points"] < 2000:
            reasons.append("few matched points — the surface may be too plain/shiny; add light texture or markers")
        verdict = "good" if not reasons else ("ok" if n / total >= 0.6 and (not gaps or gaps[0] <= 90) else "reshoot")
        return {"verdict": verdict, "reasons": reasons, "registered": n, "total": total,
                "unregistered": [int(x.split(".")[0]) for x in r["unregistered"]],
                "sparse_points": r["points"], "largest_gaps_deg": gaps}


def density_surface(pts: np.ndarray, max_faces: int = 40_000):
    """Surface around a point cloud: splat points into a voxel grid sized to the point spacing, blur,
    marching cubes (scikit-image, BSD), then simplify (fast_simplification, MIT). Replaces screened
    Poisson for the CPU preview — coarse by design."""
    import fast_simplification
    from scipy.ndimage import gaussian_filter
    from scipy.spatial import cKDTree
    from skimage.measure import marching_cubes

    spacing = float(np.median(cKDTree(pts).query(pts, k=2)[0][:, 1]))
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    span = float((hi - lo).max()) * 1.1
    res = int(np.clip(span / (1.5 * spacing), 48, 160))
    lo = (lo + hi) / 2 - span / 2
    step = span / res
    idx = np.clip(((pts - lo) / step).astype(int), 0, res - 1)
    grid = np.zeros((res, res, res), np.float32)
    np.add.at(grid, tuple(idx.T), 1.0)
    grid = gaussian_filter(grid, sigma=1.0)
    level = float(np.percentile(grid[grid > 0], 60))
    V, F, _, _ = marching_cubes(grid, level=level)
    V = V * step + lo
    if len(F) > max_faces:
        V, F = fast_simplification.simplify(V.astype(np.float64), F.astype(np.int64), target_count=max_faces, agg=5)
    return V, np.asarray(F, dtype=np.int64)


def preview_mesh(pages: list[dict], dest_glb: Path, progress: Progress = _noop) -> dict:
    """CPU-only coarse model: SfM sparse cloud → smoothed density field → marching cubes (scikit-image,
    BSD) → trimmed to the points → vertex colours → GLB. Coarse by design: "not archival" in the UI."""
    import trimesh

    with tempfile.TemporaryDirectory() as td:
        r = run_sfm(pages, Path(td), max_side=1600, progress=progress)
        if not r["ok"] or r["points"] < 500:
            raise RuntimeError("not enough matched points for a model — run the coverage check and reshoot")
        rec = r["rec"]
        pts = np.array([p.xyz for p in rec.points3D.values()])
        cols = np.array([p.color for p in rec.points3D.values()], dtype=np.float64) / 255.0
        # drop outliers (background specks): beyond 2.5 robust radii from the median
        med = np.median(pts, axis=0)
        d = np.linalg.norm(pts - med, axis=1)
        keep = d < np.median(d) * 2.5
        pts, cols = pts[keep], cols[keep]
        progress(4, 5, f"Building surface from {len(pts)} points")
        V, F = density_surface(pts)
        # trim Poisson's balloon: drop faces far from any SfM point
        from scipy.spatial import cKDTree

        tree = cKDTree(pts)
        dist, idx = tree.query(V)
        spacing = np.median(tree.query(pts, k=2)[0][:, 1])
        far = dist > spacing * 6
        F = F[~far[F].any(axis=1)]
        vc = (np.c_[cols[idx], np.ones(len(idx))] * 255).astype(np.uint8)
        tm = trimesh.Trimesh(V, F, vertex_colors=vc, process=True)
        tm.remove_unreferenced_vertices()
        from .mesh3d import remove_floaters

        tm, _ = remove_floaters(tm, 5.0)  # drop isolated blobs (stray background points)
        # COLMAP world → model: centre, +Y up = mean camera "up" direction
        ups = np.array([-rec.images[i].cam_from_world().rotation.matrix()[1] for i in rec.reg_image_ids()])
        up = ups.mean(axis=0)
        up /= np.linalg.norm(up)
        rot = trimesh.geometry.align_vectors(up, [0, 1, 0])
        tm.apply_transform(rot)
        tm.apply_translation(-tm.bounds.mean(axis=0))
        tm.apply_translation([0, -tm.bounds[0][1], 0])
        dest_glb.parent.mkdir(parents=True, exist_ok=True)
        dest_glb.write_bytes(trimesh.Scene(tm).export(file_type="glb"))
        return {"backend": "preview", "registered": len(r["registered"]), "total": len(pages),
                "sparse_points": int(len(pts)), "faces": int(len(tm.faces)),
                "note": "Coarse preview from sparse points (CPU). Units are arbitrary — set the real size. "
                        "For archival quality reconstruct on a Mac (Object Capture) or an NVIDIA PC (COLMAP)."}


def colmap_dense(pages: list[dict], dest_glb: Path, colmap: str, quality: str = "medium",
                 progress: Progress = _noop) -> dict:
    """COLMAP CLI with CUDA: sparse → undistort → PatchMatch stereo → fusion → Poisson mesh.
    Untested in the build workspace (no GPU) — validated command sequence from the COLMAP docs."""
    import trimesh

    size = {"low": 1600, "medium": 2400, "high": 3200}[quality]
    with tempfile.TemporaryDirectory() as td:
        w = Path(td)
        img = w / "images"
        _prep_images(pages, img, size)
        run = lambda *a: subprocess.run([colmap, *a], check=True, capture_output=True, text=True)  # noqa: E731
        steps = [
            ("Finding features", ["feature_extractor", "--database_path", str(w / "db.db"), "--image_path", str(img),
                                  "--ImageReader.single_camera", "1", "--SiftExtraction.use_gpu", "1"]),
            ("Matching photos", ["exhaustive_matcher", "--database_path", str(w / "db.db"), "--SiftMatching.use_gpu", "1"]),
            ("Solving cameras", ["mapper", "--database_path", str(w / "db.db"), "--image_path", str(img),
                                 "--output_path", str(w / "sparse")]),
            ("Undistorting", ["image_undistorter", "--image_path", str(img), "--input_path", str(w / "sparse" / "0"),
                              "--output_path", str(w / "dense"), "--max_image_size", str(size)]),
            ("Dense stereo (GPU)", ["patch_match_stereo", "--workspace_path", str(w / "dense"),
                                    "--PatchMatchStereo.geom_consistency", "true"]),
            ("Fusing depth maps", ["stereo_fusion", "--workspace_path", str(w / "dense"),
                                   "--output_path", str(w / "dense" / "fused.ply")]),
            ("Meshing", ["poisson_mesher", "--input_path", str(w / "dense" / "fused.ply"),
                         "--output_path", str(w / "dense" / "mesh.ply"), "--PoissonMeshing.trim", "7"]),
        ]
        for i, (label, args) in enumerate(steps, 1):
            progress(i, len(steps) + 1, label)
            run(*args)
        mesh = trimesh.load(str(w / "dense" / "mesh.ply"), process=False)
        fused = trimesh.load(str(w / "dense" / "fused.ply"))
        from scipy.spatial import cKDTree

        _, idx = cKDTree(fused.vertices).query(mesh.vertices)
        mesh.visual.vertex_colors = np.asarray(fused.colors)[idx]
        mesh.apply_translation(-mesh.bounds.mean(axis=0))
        dest_glb.write_bytes(trimesh.Scene(mesh).export(file_type="glb"))
        return {"backend": "colmap", "quality": quality, "faces": int(len(mesh.faces))}


def apple_object_capture(pages: list[dict], dest_dir: Path, objcap: str, detail: str = "medium",
                         progress: Progress = _noop) -> Path:
    """macOS: `lexi-objcap <images> <out.usdz|obj> --detail <preview|reduced|medium|full|raw>`.
    Emits JSON progress lines on stdout. Untested in the build workspace (Linux)."""
    with tempfile.TemporaryDirectory() as td:
        img = Path(td) / "images"
        _prep_images(pages, img, 4096)
        out = dest_dir / "objcap.obj"
        dest_dir.mkdir(parents=True, exist_ok=True)
        p = subprocess.Popen([objcap, str(img), str(out), "--detail", detail], stdout=subprocess.PIPE, text=True)
        for line in p.stdout:  # {"progress": 0.42}
            try:
                progress(int(json.loads(line).get("progress", 0) * 100), 100, "Apple Object Capture")
            except ValueError:
                pass
        if p.wait() != 0 or not out.exists():
            raise RuntimeError("Object Capture failed — check photo coverage and lighting")
        return out
