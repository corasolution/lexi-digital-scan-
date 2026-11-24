"""3D objects: import, inspect, preview, clean up — never touching the original.

Formats in:  GLB / glTF (+.bin, textures), OBJ (+.mtl, textures), PLY, STL, or a .zip of any of those
             (what Polycam, Scaniverse, RealityScan, Apple Object Capture and Meshroom export).
             USDZ is kept as an original but can't be converted here; export GLB from the scan app too.
Access copy: binary glTF (.glb), metres, +Y up — what <model-viewer>/three.js and the eLibrary show.

Clean-up versions (each a NEW version, params recorded):
  remove_floaters   drop disconnected fragments smaller than X % of the largest piece
  close_holes       fill holes up to N edges
  decimate          quadric edge collapse to a face budget, texture-preserving when textured
  center / ground   move to origin, rest on the ground plane (y = 0)
  rotate            90° steps about X / Y / Z (fix up-axis from the scan app)
  real_size_mm      scale so the largest dimension equals a measured real size
"""
from __future__ import annotations

import io
import math
import shutil
import tempfile
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

MODEL_EXT = {".glb", ".gltf", ".obj", ".ply", ".stl", ".usdz", ".off", ".3mf"}
CONVERTIBLE = {".glb", ".gltf", ".obj", ".ply", ".stl", ".off", ".3mf"}
PART_EXT = {".mtl", ".bin", ".png", ".jpg", ".jpeg", ".webp", ".ktx2", ".tif", ".tiff"}


def _trimesh():
    import trimesh  # heavy import, only when 3D is used

    return trimesh


# ------------------------------------------------------------------ load / inspect

def load_scene(path: Path):
    tm = _trimesh()
    if path.suffix.lower() == ".usdz":
        raise ValueError("USDZ can't be converted here — export GLB or OBJ from the scanning app as well")
    scene = tm.load(str(path), force="scene", process=False)
    if not scene.geometry:
        raise ValueError(f"{path.name}: no 3D geometry found")
    return scene


def stats(scene) -> dict:
    tm = _trimesh()
    meshes = [g for g in scene.geometry.values() if isinstance(g, tm.Trimesh)]
    clouds = [g for g in scene.geometry.values() if isinstance(g, tm.PointCloud)]
    faces = int(sum(len(m.faces) for m in meshes))
    verts = int(sum(len(m.vertices) for m in meshes) + sum(len(c.vertices) for c in clouds))
    textured = any(getattr(m.visual, "kind", None) == "texture" for m in meshes)
    colored = any(getattr(m.visual, "kind", None) == "vertex" for m in meshes)
    ext = scene.extents if scene.bounds is not None else np.zeros(3)
    watertight = bool(meshes) and all(m.is_watertight for m in meshes)
    return {
        "meshes": len(meshes), "point_clouds": len(clouds), "faces": faces, "vertices": verts,
        "textured": textured, "vertex_colors": colored, "watertight": watertight,
        "extents": [round(float(x), 6) for x in ext],  # in model units (GLB: metres)
        "bounds": scene.bounds.round(6).tolist() if scene.bounds is not None else None,
    }


def to_single_mesh(scene):
    """Bake scene transforms and merge into one mesh (keeps textures as long as there is one material)."""
    tm = _trimesh()
    dumped = [g for g in scene.dump(concatenate=False) if isinstance(g, tm.Trimesh)]
    if not dumped:
        raise ValueError("model has no surface mesh (point cloud only) — reconstruct a surface first")
    if len(dumped) == 1:
        return dumped[0]
    return tm.util.concatenate(dumped)


def export_glb(scene_or_mesh, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = scene_or_mesh.export(file_type="glb")
    dest.write_bytes(data)
    return dest


# ------------------------------------------------------------------ preview renderer
# Software rasteriser (painter's algorithm, flat Lambert shading, face colours from texture
# or vertex colours). No GPU/OpenGL needed, so it works in the sidecar on any machine.

VIEWS = {  # name: (azimuth°, elevation°)
    "front": (0, 0), "right": (90, 0), "back": (180, 0), "top": (0, 89.9), "iso": (35, 25),
}


def _face_colors(mesh) -> np.ndarray:
    """Per-face RGB: texture sampled at the vertices (UV), or vertex/face colours, else clay."""
    vis = mesh.visual
    try:
        if vis.kind == "texture":
            vc = np.asarray(vis.to_color().vertex_colors)[:, :3].astype(np.float32)  # detached visual
            return vc[mesh.faces].mean(axis=1)
        if vis.kind == "vertex":
            return np.asarray(vis.vertex_colors)[:, :3].astype(np.float32)[mesh.faces].mean(axis=1)
        if vis.kind == "face":
            return np.asarray(vis.face_colors)[:, :3].astype(np.float32)
    except Exception:
        pass
    return np.full((len(mesh.faces), 3), (196, 190, 178), np.float32)  # neutral clay


def render_camera(mesh, az_deg: float, el_deg: float, size: int = 640, fov_deg: float | None = None,
                  light_world: bool = False, bg=(244, 245, 247), colors: np.ndarray | None = None,
                  distance: float = 2.6) -> Image.Image:
    """One view. Orthographic when fov_deg is None (previews); perspective pinhole otherwise
    (used to synthesise photogrammetry test photos). Light follows the camera unless light_world."""
    m = mesh
    colors = _face_colors(m) if colors is None else colors
    v = m.vertices - m.bounds.mean(axis=0)
    radius = float(np.linalg.norm(m.extents)) / 2 or 1.0
    az, el = np.radians(az_deg), np.radians(el_deg)
    fwd = -np.array([math.sin(az) * math.cos(el), math.sin(el), math.cos(az) * math.cos(el)])
    up0 = np.array([0, 1, 0]) if abs(el) < np.radians(89) else np.array([0, 0, -1])
    right = np.cross(fwd, up0)
    right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    x, y, z = v @ right, v @ up, v @ (-fwd)  # z: towards camera
    if fov_deg is None:
        s = (size * 0.44) / radius
        px, py = size / 2 + x * s, size / 2 - y * s
        depth = z
    else:
        cam_d = radius * distance
        f = (size / 2) / math.tan(math.radians(fov_deg) / 2)
        zc = cam_d - z  # distance in front of the camera
        px, py = size / 2 + f * x / zc, size / 2 - f * y / zc
        depth = -zc
    tri = m.faces
    fdepth = depth[tri].mean(axis=1)
    n = m.face_normals
    cam_dir = -fwd
    facing = n @ cam_dir
    if light_world:
        L = np.array([0.4, 0.8, 0.45])
    else:
        l = np.array([0.35, 0.75, 0.55])
        L = l[0] * right + l[1] * up + l[2] * cam_dir
    L = L / np.linalg.norm(L)
    shade = 0.35 + 0.65 * np.clip(np.abs(n @ L), 0, 1)
    img = Image.new("RGB", (size, size), bg)
    d = ImageDraw.Draw(img)
    order = np.argsort(fdepth)
    visible = order[facing[order] > 1e-4] if fov_deg is not None else order[np.abs(facing[order]) > 1e-4]
    cols = np.clip(colors * shade[:, None], 0, 255).astype(np.uint8)
    P = np.stack([px, py], axis=1)
    for fi in visible:
        a, b, c = P[tri[fi]]
        d.polygon([tuple(a), tuple(b), tuple(c)], fill=tuple(int(t) for t in cols[fi]))
    return img


def render_views(mesh, size: int = 640, views=("front", "right", "top", "iso"), max_faces: int = 80_000,
                 bg=(244, 245, 247)) -> dict[str, Image.Image]:
    m = simplify_plain(mesh, max_faces) if len(mesh.faces) > max_faces else mesh
    colors = _face_colors(m)
    return {name: render_camera(m, *VIEWS[name], size=size, bg=bg, colors=colors) for name in views}


def contact_sheet(images: dict[str, Image.Image], cell: int = 320) -> Image.Image:
    names = list(images)
    sheet = Image.new("RGB", (cell * len(names), cell + 28), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    for i, n in enumerate(names):
        sheet.paste(images[n].resize((cell, cell), Image.LANCZOS), (i * cell, 0))
        d.text((i * cell + 10, cell + 7), n, fill=(70, 76, 90))
    return sheet


# ------------------------------------------------------------------ clean-up (trimesh + fast_simplification, permissive licences)

def simplify_plain(mesh, target_faces: int):
    import fast_simplification

    tm = _trimesh()
    ratio = 1 - target_faces / max(len(mesh.faces), 1)
    pts, fcs = fast_simplification.simplify(mesh.vertices.astype(np.float32), mesh.faces.astype(np.int32),
                                            target_reduction=float(max(0.0, min(ratio, 0.99))))
    out = tm.Trimesh(pts, fcs, process=False)
    try:  # carry colour over to the preview: nearest original vertex
        if mesh.visual.kind in ("vertex", "texture"):
            src = np.asarray((mesh.visual.to_color() if mesh.visual.kind == "texture" else mesh.visual).vertex_colors)
            from scipy.spatial import cKDTree

            _, idx = cKDTree(mesh.vertices).query(out.vertices)
            out.visual.vertex_colors = src[idx]
    except Exception:
        pass
    return out


def _uv(mesh):
    vis = getattr(mesh, "visual", None)
    return np.asarray(vis.uv) if getattr(vis, "kind", None) == "texture" and getattr(vis, "uv", None) is not None else None


def remove_floaters(mesh, pct: float):
    """Keep connected components with at least pct % of the largest component's faces (UV/texture kept)."""
    tm = _trimesh()
    labels = tm.graph.connected_component_labels(mesh.face_adjacency, node_count=len(mesh.faces))
    sizes = np.bincount(labels)
    keep = sizes >= max(1, int(sizes.max() * pct / 100))
    faces_keep = np.flatnonzero(keep[labels])
    out = mesh.submesh([faces_keep], append=True, repair=False)
    out.remove_unreferenced_vertices()
    return out, int(len(mesh.faces) - len(out.faces))


def close_holes(mesh, max_edges: int = 60):
    """Fill boundary loops up to max_edges edges with a fan around the loop centroid.
    UV seams are open boundaries too, so only loops whose vertices are NOT on another loop's
    seam partner are filled; a texture's new centre vertex gets the mean UV of its loop."""
    tm = _trimesh()
    edges = mesh.edges_sorted
    uniq, counts = np.unique(edges, axis=0, return_counts=True)
    border = uniq[counts == 1]
    if not len(border):
        return mesh, 0
    # walk border edges into loops
    nxt: dict[int, list[int]] = {}
    for a, b in border:
        nxt.setdefault(int(a), []).append(int(b))
        nxt.setdefault(int(b), []).append(int(a))
    seen, loops = set(), []
    for start in nxt:
        if start in seen or len(nxt[start]) != 2:
            continue
        loop, prev, cur = [start], None, start
        seen.add(start)
        while True:
            cands = [v for v in nxt[cur] if v != prev]
            if not cands or len(nxt[cur]) != 2:
                loop = None
                break
            prev, cur = cur, cands[0]
            if cur == start:
                break
            if cur in seen:
                loop = None
                break
            loop.append(cur)
            seen.add(cur)
        if loop and 3 <= len(loop) <= max_edges:
            loops.append(loop)
    if not loops:
        return mesh, 0
    # seam check: a real hole's vertices have no coincident twin elsewhere (UV seams duplicate positions)
    from scipy.spatial import cKDTree

    tree = cKDTree(mesh.vertices)
    eps = float(mesh.scale) * 1e-7
    V, F = mesh.vertices.copy(), mesh.faces.copy()
    uv = _uv(mesh)
    new_v, new_uv, new_f, filled = [], [], [], 0
    for loop in loops:
        if any(len(tree.query_ball_point(V[i], eps)) > 1 for i in loop):
            continue  # a UV seam, not a hole
        c = len(V) + len(new_v)
        new_v.append(V[loop].mean(axis=0))
        if uv is not None:
            new_uv.append(uv[loop].mean(axis=0))
        # winding: match the faces that own the border edges
        a, b = loop[0], loop[1]
        owner = F[np.flatnonzero(((F == a) | (F == b)).sum(axis=1) == 2)[0]]
        k = list(owner).index(a)
        forward = owner[(k + 1) % 3] == b  # existing face has a→b, so the patch must use b→a
        for i in range(len(loop)):
            p, q = loop[i], loop[(i + 1) % len(loop)]
            new_f.append([q, p, c] if forward else [p, q, c])
        filled += 1
    if not filled:
        return mesh, 0
    V = np.vstack([V, new_v])
    F = np.vstack([F, new_f])
    out = tm.Trimesh(V, F, process=False)
    if uv is not None:
        out.visual = tm.visual.TextureVisuals(uv=np.vstack([uv, new_uv]), material=mesh.visual.material)
    elif getattr(mesh.visual, "kind", None) == "vertex":
        vc = np.asarray(mesh.visual.vertex_colors)
        out.visual.vertex_colors = np.vstack([vc, np.repeat(vc.mean(axis=0, keepdims=True).astype(vc.dtype), len(new_v), 0)])
    return out, filled


def decimate(mesh, target_faces: int, agg: float = 2.0):
    """Quadric decimation (fast_simplification, MIT) that keeps UVs: borders — including UV seams,
    which are open edges — are preserved, and every surviving vertex is an original vertex whose
    UV is carried over through the collapse history."""
    import fast_simplification

    tm = _trimesh()
    pts = mesh.vertices.astype(np.float64)
    tri = mesh.faces.astype(np.int64)
    ratio = float(max(0.0, min(1 - target_faces / max(len(tri), 1), 0.99)))
    uv = _uv(mesh)
    _, _, coll = fast_simplification.simplify(pts, tri, target_reduction=ratio, return_collapses=True, agg=agg,
                                              preserve_border=uv is not None)
    out_p, out_f, mapping = fast_simplification.replay_simplification(pts, tri, coll)
    out = tm.Trimesh(out_p, out_f, process=False)
    # Each new vertex: project onto the ORIGINAL surface, restricted to the faces around the original
    # vertices it absorbed (so it stays on its own UV island), and interpolate UV/colour barycentrically.
    groups: dict[int, list[int]] = {}
    for i, j in enumerate(mapping):
        if 0 <= j < len(out_p):
            groups.setdefault(int(j), []).append(i)
    vf = mesh.vertex_faces  # (n, k) padded with -1
    attr = uv if uv is not None else (np.asarray(mesh.visual.vertex_colors, float)
                                      if getattr(mesh.visual, "kind", None) == "vertex" else None)
    if attr is not None:
        new_attr = np.zeros((len(out_p), attr.shape[1]))
        for j in range(len(out_p)):
            src = groups.get(j, [])
            cand = np.unique(vf[src].ravel()) if src else np.array([], int)
            cand = cand[cand >= 0]
            if not len(cand):
                k = int(np.argmin(np.linalg.norm(pts - out_p[j], axis=1)))
                new_attr[j] = attr[k]
                continue
            tri3 = pts[tri[cand]]
            cp = tm.triangles.closest_point(tri3, np.repeat(out_p[j][None], len(cand), 0))
            best = int(np.argmin(np.linalg.norm(cp - out_p[j], axis=1)))
            bary = tm.triangles.points_to_barycentric(tri3[best][None], cp[best][None])[0]
            new_attr[j] = (attr[tri[cand[best]]] * bary[:, None]).sum(axis=0)
        if uv is not None:
            out.visual = tm.visual.TextureVisuals(uv=new_attr, material=mesh.visual.material)
        else:
            out.visual.vertex_colors = np.clip(new_attr, 0, 255).astype(np.uint8)
    out.remove_unreferenced_vertices()
    return out


def clean(mesh, options: dict, workdir: Path):
    """Run the clean-up steps (trimesh + fast_simplification — no GPL code). Returns (mesh, report).
    Textured meshes keep their UVs + texture through every step."""
    tm = _trimesh()
    report: dict = {"steps": [], "before": {"faces": int(len(mesh.faces)), "vertices": int(len(mesh.vertices))}}
    cleaned = mesh.copy()

    if options.get("remove_floaters", True):
        cleaned, removed = remove_floaters(cleaned, float(options.get("floater_pct", 2.0)))
        report["steps"].append("remove_floaters")
        report["floater_faces_removed"] = removed

    if options.get("close_holes"):
        try:
            cleaned, n = close_holes(cleaned, int(options.get("max_hole_edges", 60)))
            report["steps"].append("close_holes")
            report["holes_filled"] = n
        except Exception as e:  # odd topology: skip, don't fail the version
            report["close_holes_skipped"] = str(e)

    target = int(options.get("target_faces") or 0)
    if target and len(cleaned.faces) > target:
        # gentlest aggressiveness that reaches the target: better-shaped triangles, less texture smear
        for agg in (2.0, 3.0, 5.0, 7.0, 10.0):
            out = decimate(cleaned, target, agg=agg)
            if len(out.faces) <= target * 1.02:
                break
        cleaned = out
        report["decimate_aggressiveness"] = agg
        if len(cleaned.faces) > target * 1.02:
            report["decimate_note"] = "UV seams and borders limited the reduction"
        report["steps"].append(f"decimate_{target}")

    rot = options.get("rotate") or []  # e.g. [["x", 90], ["y", -90]]
    for axis, deg in rot:
        vec = {"x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}[axis]
        cleaned.apply_transform(tm.transformations.rotation_matrix(math.radians(float(deg)), vec))
    if rot:
        report["steps"].append("rotate")

    if options.get("real_size_mm"):
        largest_dim = float(max(cleaned.extents))
        factor = (float(options["real_size_mm"]) / 1000.0) / largest_dim
        cleaned.apply_scale(factor)
        report["steps"].append("real_size")
        report["scale_factor"] = factor

    if options.get("center", True):
        c = cleaned.bounds.mean(axis=0)
        cleaned.apply_translation([-c[0], -cleaned.bounds[0][1], -c[2]])  # centred, resting on y=0
        report["steps"].append("center_ground")

    report["after"] = {"faces": int(len(cleaned.faces)), "vertices": int(len(cleaned.vertices))}
    return cleaned, report


def _largest_component_faces(mesh) -> int:
    try:
        comps = mesh.split(only_watertight=False)
        return max(len(c.faces) for c in comps) if len(comps) else len(mesh.faces)
    except Exception:
        return len(mesh.faces)


# ------------------------------------------------------------------ zip uploads

def unpack_zip(zip_path: Path, dest: Path) -> list[Path]:
    """Extract a scan-app zip safely (no traversal, no absolute paths). Returns extracted files."""
    out = []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename
            if info.is_dir() or name.startswith("/") or ".." in Path(name).parts or name.startswith("__MACOSX"):
                continue
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            out.append(target)
    return out


def pick_primary(files: list[Path]) -> Path | None:
    """The file to treat as THE model when an upload has several (glb > gltf > obj > ply > stl > others)."""
    rank = [".glb", ".gltf", ".obj", ".ply", ".stl", ".off", ".3mf", ".usdz"]
    cands = sorted((f for f in files if f.suffix.lower() in MODEL_EXT), key=lambda f: (rank.index(f.suffix.lower()), -f.stat().st_size))
    return cands[0] if cands else None


def png_bytes(img: Image.Image) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG", optimize=True)
    return b.getvalue()
