"""AI photo restoration (opt-in): Real-ESRGAN "realesr-general-x4v3" (BSD-3, xinntao/Real-ESRGAN).

Denoises, removes JPEG/scan artefacts and upscales old photos ×4 (or ×2 by downscaling the ×4
result, which keeps the detail and is usually the better archive copy). Output is ALWAYS a new
version with kind="ai-restored" and a visible label, so an AI-generated reconstruction can never
be mistaken for the original scan.

No PyTorch: the official .pth checkpoint is read with a tiny torch-free unpickler, and the
SRVGGNetCompact network (conv → PReLU ×33 → pixel-shuffle ×4 + nearest-upsampled input) is
rebuilt as an ONNX graph and run with onnxruntime on CPU (GPU providers used when present).
The model is downloaded once from the GitHub release (Settings → AI restoration), checked
against its SHA-256 and converted locally into LEXI_MODELS/realesr-general-x4v3.onnx.
"""
from __future__ import annotations

import os
import pickle
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

import numpy as np

MODEL_NAME = "realesr-general-x4v3"
PTH_URL = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-x4v3.pth"
PTH_SHA256 = "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292"
SCALE = 4


def models_dir() -> Path:
    d = Path(os.environ.get("LEXI_MODELS") or Path.home() / ".lexi-digital-scan" / "models")
    d.mkdir(parents=True, exist_ok=True)
    return d


def onnx_path() -> Path:
    return models_dir() / f"{MODEL_NAME}.onnx"


def status() -> dict:
    p = onnx_path()
    ok = p.exists()
    try:
        import onnxruntime as ort

        providers = ort.get_available_providers()
    except ImportError:
        providers, ok = [], False
    return {"installed": ok, "model": MODEL_NAME, "path": str(p) if ok else None,
            "bytes": p.stat().st_size if ok else None, "providers": providers, "source": PTH_URL,
            "license": "BSD-3-Clause (Real-ESRGAN, Xintao Wang et al.)"}


# ------------------------------------------------------------------ torch-free checkpoint reader

class _TorchUnpickler(pickle.Unpickler):
    """Reads tensors from a PyTorch zip checkpoint into numpy without importing torch."""

    DTYPES = {"FloatStorage": np.float32, "HalfStorage": np.float16, "DoubleStorage": np.float64,
              "LongStorage": np.int64, "IntStorage": np.int32}

    def __init__(self, f, zf: zipfile.ZipFile, prefix: str):
        super().__init__(f)
        self.zf, self.prefix = zf, prefix

    def find_class(self, module, name):
        if module == "torch._utils" and name == "_rebuild_tensor_v2":
            return self._rebuild
        if module == "torch" and name in self.DTYPES:
            return self.DTYPES[name]
        if module == "collections" and name == "OrderedDict":
            import collections

            return collections.OrderedDict
        if module == "torch._utils" and name == "_rebuild_parameter":
            return lambda data, requires_grad, backward_hooks: data
        raise pickle.UnpicklingError(f"refusing to load {module}.{name}")  # no arbitrary code

    def persistent_load(self, pid):
        _, dtype, key, _location, _numel = pid
        raw = self.zf.read(f"{self.prefix}/data/{key}")
        return np.frombuffer(raw, dtype=dtype)

    @staticmethod
    def _rebuild(storage, offset, size, stride, *args):
        if not size:
            return storage[offset:offset + 1].reshape(())
        itemsize = storage.itemsize
        return np.lib.stride_tricks.as_strided(storage[offset:], shape=tuple(size),
                                               strides=tuple(s * itemsize for s in stride)).copy()


def load_pth(path: Path) -> dict[str, np.ndarray]:
    with zipfile.ZipFile(path) as zf:
        pkl = next(n for n in zf.namelist() if n.endswith("data.pkl"))
        prefix = pkl.rsplit("/", 1)[0]
        with zf.open(pkl) as f:
            obj = _TorchUnpickler(f, zf, prefix).load()
    sd = obj.get("params", obj.get("params_ema", obj)) if isinstance(obj, dict) else obj
    return {k: np.asarray(v, dtype=np.float32) for k, v in sd.items()}


# ------------------------------------------------------------------ ONNX graph (SRVGGNetCompact)

def build_onnx(sd: dict[str, np.ndarray], dest: Path) -> Path:
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    convs = sorted({int(k.split(".")[1]) for k in sd if k.startswith("body.") and k.endswith(".weight")})
    inits, nodes = [], []
    x = "input"
    for i in convs:
        w, b = sd[f"body.{i}.weight"], sd.get(f"body.{i}.bias")
        if w.ndim == 4:  # conv
            inits += [numpy_helper.from_array(w, f"w{i}"), numpy_helper.from_array(b, f"b{i}")]
            nodes.append(helper.make_node("Conv", [x, f"w{i}", f"b{i}"], [f"c{i}"], pads=[1, 1, 1, 1], kernel_shape=[3, 3]))
            x = f"c{i}"
        else:  # PReLU weight [C] → broadcast as [C,1,1]
            inits.append(numpy_helper.from_array(w.reshape(-1, 1, 1), f"a{i}"))
            nodes.append(helper.make_node("PRelu", [x, f"a{i}"], [f"p{i}"]))
            x = f"p{i}"
    nodes.append(helper.make_node("DepthToSpace", [x], ["up"], blocksize=SCALE, mode="CRD"))  # == PixelShuffle
    inits.append(numpy_helper.from_array(np.array([1, 1, SCALE, SCALE], np.float32), "scales"))
    nodes.append(helper.make_node("Resize", ["input", "", "scales"], ["base"], mode="nearest"))
    nodes.append(helper.make_node("Add", ["up", "base"], ["output"]))
    graph = helper.make_graph(nodes, MODEL_NAME,
                              [helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 3, None, None])],
                              [helper.make_tensor_value_info("output", TensorProto.FLOAT, [1, 3, None, None])], inits)
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], producer_name="lexi-digital-scan")
    model.ir_version = 8
    onnx.checker.check_model(model)
    dest.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(model, str(dest))
    return dest


def install(url: str | None = None, progress: Callable[[int, int, str], None] | None = None,
            sha256: str = PTH_SHA256) -> dict:
    """Download (GitHub release, or a mirror / local file:// copy of the SAME file) → verify → convert."""
    import hashlib

    src = url or PTH_URL
    with tempfile.TemporaryDirectory() as td:
        pth = Path(td) / "model.pth"
        with urllib.request.urlopen(src, timeout=120) as r, open(pth, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while chunk := r.read(1 << 16):
                f.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(done, total, "Downloading restoration model")
        digest = hashlib.sha256(pth.read_bytes()).hexdigest()
        if digest != sha256:  # mirrors too: only the published checkpoint is accepted
            raise RuntimeError("downloaded model does not match the published checksum")
        build_onnx(load_pth(pth), onnx_path())
    return status()


# ------------------------------------------------------------------ inference

_session = None


def _sess():
    global _session
    if _session is None:
        import onnxruntime as ort

        if not onnx_path().exists():
            raise RuntimeError("AI restoration model not installed — Settings → AI restoration → Install")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, (os.cpu_count() or 2) - 1)
        prov = [p for p in ("CUDAExecutionProvider", "CoreMLExecutionProvider", "DmlExecutionProvider")
                if p in ort.get_available_providers()] + ["CPUExecutionProvider"]
        _session = ort.InferenceSession(str(onnx_path()), opts, providers=prov)
    return _session


def restore(img_bgr: np.ndarray, out_scale: int = 2, tile: int = 192, pad: int = 12,
            max_input_side: int = 2400, progress: Callable[[int, int, str], None] | None = None) -> np.ndarray:
    """Tile-by-tile ×4 super-resolution (padded tiles → seamless), then resize to out_scale."""
    import cv2

    h0, w0 = img_bgr.shape[:2]
    if max(h0, w0) > max_input_side:  # very large scans: restore at a sane size
        s = max_input_side / max(h0, w0)
        img_bgr = cv2.resize(img_bgr, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    h, w = img_bgr.shape[:2]
    x = img_bgr[:, :, ::-1].astype(np.float32) / 255.0  # RGB 0..1
    out = np.zeros((h * SCALE, w * SCALE, 3), np.float32)
    sess = _sess()
    ys, xs = range(0, h, tile), range(0, w, tile)
    total, n = len(ys) * len(xs), 0
    for y in ys:
        for xx in xs:
            y0, x0 = max(0, y - pad), max(0, xx - pad)
            y1, x1 = min(h, y + tile + pad), min(w, xx + tile + pad)
            inp = np.ascontiguousarray(x[y0:y1, x0:x1].transpose(2, 0, 1)[None])
            res = sess.run(["output"], {"input": inp})[0][0].transpose(1, 2, 0)
            ty, tx = (y - y0) * SCALE, (xx - x0) * SCALE
            th, tw = min(tile, h - y) * SCALE, min(tile, w - xx) * SCALE
            out[y * SCALE:y * SCALE + th, xx * SCALE:xx * SCALE + tw] = res[ty:ty + th, tx:tx + tw]
            n += 1
            if progress:
                progress(n, total, f"AI restoration tile {n}/{total}")
    out = np.clip(out, 0, 1)[:, :, ::-1]
    out = (out * 255.0 + 0.5).astype(np.uint8)
    if out_scale != SCALE:
        out = cv2.resize(out, (w0 * out_scale, h0 * out_scale), interpolation=cv2.INTER_AREA)
    return out
