"""Lexi Digital Scan processing engine."""
__version__ = "1.31.0"


def _preload_fribidi() -> None:
    """macOS: Pillow's Khmer shaping (raqm) needs FriBiDi, which the Pillow wheel does not ship; it
    dlopen()s "libfribidi.dylib" by name the first time text is drawn. The macOS sidecar carries a
    copy renamed to exactly that install name (scripts/build-engine.sh); loading it here first
    makes Pillow's lookup find it — DYLD_* variables can't be set from inside a running process.
    Source runs can point LEXI_FRIBIDI at such a copy. Must run before PIL._imagingft is imported."""
    import os
    import sys

    if sys.platform != "darwin":
        return
    cands = [os.environ.get("LEXI_FRIBIDI", "")]
    if getattr(sys, "frozen", False):
        cands.append(os.path.join(getattr(sys, "_MEIPASS", ""), "libfribidi.dylib"))
    for p in cands:
        if p and os.path.isfile(p):
            try:
                import ctypes
                ctypes.CDLL(p, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                continue
            return


_preload_fribidi()
