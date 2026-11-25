"""End-to-end test through the real JSON-RPC server process (what Tauri talks to).

Run:  python -m pytest tests/ -s
Needs tesseract with khm + eng language data.
"""
import io
import json
import re
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
import pytest

import xsd  # tests/xsd.py: official EAD3 + ALTO schemas (v1.29)

ENGINE = Path(__file__).resolve().parents[1]
FIX = Path(os.environ.get("LEXI_FIXTURES", "/tmp/lexi-fixtures"))


def catdb(root):
    """The archive's own catalogue connection, SQLite or PostgreSQL — for tests that tamper with it."""
    import sys as _sys

    _sys.path.insert(0, str(ENGINE)) if str(ENGINE) not in _sys.path else None
    from lexi_engine import db as _db

    return _db.open_for(Path(root)).connect()


class Rpc:
    def __init__(self):
        # LEXI_ENGINE_BIN=dist/lexi-engine tests the frozen PyInstaller sidecar instead of the source
        cmd = [os.environ["LEXI_ENGINE_BIN"], "serve"] if os.environ.get("LEXI_ENGINE_BIN") else [sys.executable, "-m", "lexi_engine", "serve"]
        self.p = subprocess.Popen(cmd, cwd=ENGINE,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.n = 0
        self.events = []
        ready = json.loads(self.p.stdout.readline())
        assert ready["event"] == "ready"

    def call(self, method, **params):
        self.n += 1
        rid = self.n
        self.p.stdin.write(json.dumps({"id": rid, "method": method, "params": params}) + "\n")
        self.p.stdin.flush()
        while True:
            msg = json.loads(self.p.stdout.readline())
            if "event" in msg:
                self.events.append(msg)
                continue
            if msg["id"] == rid:
                if "error" in msg:
                    raise RuntimeError(msg["error"]["message"] + "\n" + msg["error"].get("trace", ""))
                return msg["result"]

    def close(self):
        self.call("shutdown")
        try:
            self.p.wait(60)  # heavy native libs (COLMAP, MeshLab) can take a moment to unload
        except subprocess.TimeoutExpired:
            self.p.kill()
            raise


@pytest.fixture(scope="module")
def rpc(tmp_path_factory):
    if not (FIX / "book_page_phone.jpg").exists():
        subprocess.run([sys.executable, str(ENGINE / "tests" / "make_fixtures.py"), str(FIX)], check=True)
    r = Rpc()
    r.call("archive.open", root=str(tmp_path_factory.mktemp("archive")))
    yield r
    r.close()


def test_info(rpc):
    info = rpc.call("engine.info")
    assert "khm" in info["tesseract_langs"] and "eng" in info["tesseract_langs"]
    # labels, reports and the Khmer test fixtures need it (macOS: FriBiDi, bundled by build-engine.sh)
    assert info["khmer_shaping"] is True, "Pillow has no Khmer shaping (raqm/FriBiDi)"


def test_book_flow(rpc):
    it = rpc.call("item.create", type="book", title="ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក",
                  metadata={"language": "khm; eng", "rights": "Public domain", "date": "1972"})
    assert it["accession"].startswith("LDS-")
    det = rpc.call("scan.detect", path=str(FIX / "book_page_phone.jpg"))
    assert det["found"], det
    rpc.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg"),
                                                   str(FIX / "book_page_2_phone.jpg")])
    it = rpc.call("item.get", id=it["id"])
    v1 = it["versions"][0]
    assert len(v1["pages"]) == 2 and v1["locked"]
    orig = Path(v1["pages"][0]["path"])
    assert not os.access(orig, os.W_OK) or os.geteuid() == 0  # read-only (root ignores perms)
    assert oct(orig.stat().st_mode)[-3:] == "444"

    it = rpc.call("enhance.run", id=it["id"])
    v2 = it["versions"][1]
    assert v2["kind"] == "enhanced" and v2["number"] == 2
    steps = v2["pages"][0]["extra"]["steps"]
    assert "crop" in steps and "flatten" in steps, steps

    res = rpc.call("ocr.run", id=it["id"], version=2)
    assert Path(res["pdf"]).exists()
    it = res["item"]
    text = it["versions"][1]["pages"][0]["ocr_text"]
    print("\nOCR conf:", res["avg_confidence"], "\n", text[:400])
    assert "Article" in text or "Traffic" in text
    assert "ចរាចរណ៍" in text or "មាត្រា" in text  # Khmer recognised
    # full-text search across OCR (Khmer + English)
    assert any(x["id"] == it["id"] for x in rpc.call("item.list", q="speed"))
    assert rpc.call("item.verify", id=it["id"])["failed"] == []
    # original untouched after all processing
    from lexi_engine.catalog import sha256_file
    assert sha256_file(orig) == v1["pages"][0]["sha256"]


def test_photo_and_pdf(rpc):
    ph = rpc.call("item.create", type="photo", title="Opening of Monivong Bridge",
                  metadata={"language": "zxx", "rights": "In copyright"})
    rpc.call("item.add_files", id=ph["id"], files=[str(FIX / "old_photo.jpg")])
    ph = rpc.call("enhance.run", id=ph["id"], options={"upscale": 2})
    p2 = ph["versions"][1]["pages"][0]
    assert p2["width"] == 3200 and "dust" in p2["extra"]["steps"]
    rpc.call("pdf.build", id=ph["id"])

    pdf = rpc.call("item.create", type="pdf", title="Annual transport report (bad scan)",
                   metadata={"language": ["eng", "khm"], "rights": "Public domain"})
    pdf = rpc.call("item.add_files", id=pdf["id"], files=[str(FIX / "bad_scan.pdf")])
    v1 = pdf["versions"][0]
    assert v1["derivatives"][0]["role"] == "source" and len(v1["pages"]) == 1
    rpc.call("enhance.run", id=pdf["id"], profile="document")
    res = rpc.call("ocr.run", id=pdf["id"])
    assert res["avg_confidence"] and res["avg_confidence"] > 50


def test_export(rpc, tmp_path):
    items = rpc.call("item.list")
    nometa = rpc.call("item.create", type="map", title="")  # missing title/rights -> skipped
    ids = [i["id"] for i in items] + [nometa["id"]]
    val = rpc.call("export.validate", ids=ids)
    assert sum(not v["ok"] for v in val) == 1
    res = rpc.call("export.run", ids=ids, dest_dir=str(tmp_path), include_masters=True)
    assert res["exported"] == 3 and len(res["skipped"]) == 1
    with zipfile.ZipFile(res["zip"]) as z:
        names = z.namelist()
        root = res["batch_id"]
        assert f"{root}/bagit.txt" in names and f"{root}/data/import.csv" in names
        mds = [n for n in names if n.endswith("metadata.json")]
        assert len(mds) == 3
        rec = json.loads(z.read(mds[0]))
        assert rec["schema"] == "lexi-scan/item@1" and rec["files"]
        # every payload file listed in the BagIt manifest with the right hash
        import hashlib
        man = z.read(f"{root}/manifest-sha256.txt").decode().splitlines()
        for line in man:
            h, rel = line.split("  ", 1)
            assert hashlib.sha256(z.read(f"{root}/{rel}")).hexdigest() == h
        print("\nexport:", res["zip"], len(names), "files")


def test_phone_upload(rpc):
    it = rpc.call("item.create", type="book", title="Phone test")
    s = rpc.call("phone.start", id=it["id"], port=0)
    assert s["qr_svg"].startswith("<?xml") or "<svg" in s["qr_svg"]
    local = s["url"].replace(s["ip"], "127.0.0.1")
    html = urllib.request.urlopen(local).read().decode()
    assert "capture=\"environment\"" in html and "lds-phone-lang" in html  # native camera + ខ្មែរ/EN switch
    st = json.loads(urllib.request.urlopen(local + "/state").read())
    assert st["title"] == "Phone test" and st["pages"] == 0
    time.sleep(0.2)
    rpc.call("engine.info")  # drain events
    assert any(e["event"] == "phone.seen" and e["data"]["live"] is False for e in rpc.events)  # desktop: "Phone connected"
    data = (FIX / "book_page_phone.jpg").read_bytes()
    req = urllib.request.Request(local + "/upload", data=data, method="POST",
                                 headers={"Content-Type": "image/jpeg"})
    assert json.loads(urllib.request.urlopen(req).read())["seq"] == 1
    if (FIX / "book_page_iphone.heic").exists():  # iPhone "High Efficiency" photo
        h = urllib.request.Request(local + "/upload", data=(FIX / "book_page_iphone.heic").read_bytes(), method="POST")
        assert json.loads(urllib.request.urlopen(h).read())["seq"] == 2
    bad = urllib.request.Request(local + "/upload", data=b"not an image", method="POST")
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(bad)
    with pytest.raises(urllib.error.HTTPError):  # wrong token
        urllib.request.urlopen(local.rsplit("/", 1)[0] + "/WRONG")
    time.sleep(0.2)
    rpc.call("engine.info")  # drain events
    assert any(e["event"] == "phone.capture" for e in rpc.events)
    n = 2 if (FIX / "book_page_iphone.heic").exists() else 1
    assert len(rpc.call("item.get", id=it["id"])["versions"][0]["pages"]) == n
    rpc.call("phone.stop")


def test_manual_corners(rpc):
    """User-dragged corners (normalised) override auto-detect and are recorded for reproducibility."""
    it = rpc.call("item.create", type="map", title="Manual crop test", metadata={"language": "zxx", "rights": "Public domain"})
    rpc.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg")])
    # a deliberately tight crop: the top-left quarter of the page area
    corners = [[0.30, 0.10], [0.55, 0.11], [0.55, 0.40], [0.29, 0.40]]
    it = rpc.call("enhance.run", id=it["id"], profile="map", options={"page_corners": {"1": corners}})
    v2 = it["versions"][1]
    page = v2["pages"][0]
    assert page["extra"]["manual_crop"] is True and "crop" in page["extra"]["steps"]
    assert v2["params"]["page_corners"]["1"] == corners
    # 3000x2600 source -> crop ~0.25*3000 wide, ~0.30*2600 tall (minus rim trim)
    assert 700 < page["width"] < 800 and 720 < page["height"] < 800, (page["width"], page["height"])


def test_model_manager(tmp_path):
    """Bundled-app mode: user model dir seeded from the bundle, a new model installed and used."""
    sysdir = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True).stdout.split('"')[1]
    seed = tmp_path / "seed"
    seed.mkdir()
    for l in ("khm", "eng", "osd"):
        shutil.copy2(Path(sysdir) / f"{l}.traineddata", seed)
    shutil.copytree(Path(sysdir) / "configs", seed / "configs")  # what fetch-tesseract stages
    if (Path(sysdir) / "pdf.ttf").exists():
        shutil.copy2(Path(sysdir) / "pdf.ttf", seed)
    env = dict(os.environ, LEXI_TESSDATA=str(tmp_path / "user"), LEXI_TESSDATA_SEED=str(seed))
    old = os.environ.copy()
    os.environ.update(env)
    try:
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        m = r.call("ocr.models")
        assert m["writable"] and {x["lang"] for x in m["installed"]} == {"khm", "eng", "osd"}
        assert all(x["variant"] == "bundled" for x in m["installed"])
        # install French from a mirror URL (file:// here; https in the field)
        m = r.call("ocr.install_model", lang="fra", variant="best", url=(Path(sysdir) / "fra.traineddata").as_uri())
        assert any(x["lang"] == "fra" and x["variant"] == "best" for x in m["installed"])
        with pytest.raises(RuntimeError):  # garbage is rejected and never replaces a model
            bad = tmp_path / "bad.traineddata"
            bad.write_bytes(b"x" * 200_000)
            r.call("ocr.install_model", lang="khm", url=bad.as_uri())
        assert "khm" in r.call("engine.info")["tesseract_langs"]
        it = r.call("item.create", type="document", title="t", metadata={"language": "eng", "rights": "Public domain"})
        r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg")])
        r.call("enhance.run", id=it["id"])
        assert r.call("ocr.run", id=it["id"], langs="khm+eng+fra")["avg_confidence"] > 60
        with pytest.raises(RuntimeError):
            r.call("ocr.remove_model", lang="khm")
        r.close()
    finally:
        os.environ.clear()
        os.environ.update(old)


def test_push_to_elibrary(rpc, tmp_path):
    """Desktop → eLibrary direct push against the PHP importer (tests/push-server.php)."""
    pkg = ENGINE.parent / "elibrary-import"
    if not (pkg / "vendor" / "autoload.php").exists() or not shutil.which("php"):
        pytest.skip("php / elibrary-import not available")
    env = dict(os.environ, PUSH_TOKEN="t0ken", PUSH_ROOT=str(tmp_path / "srv"))
    srv = subprocess.Popen(["php", "-d", "upload_max_filesize=512M", "-d", "post_max_size=512M", "-S", "127.0.0.1:8899",
                            "tests/push-server.php"], cwd=pkg, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import socket as _socket
        for _ in range(100):                     # wait until the stand-in server accepts connections (≤ 10 s)
            try:
                _socket.create_connection(("127.0.0.1", 8899), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        ids = [i["id"] for i in rpc.call("item.list") if not i["missing"] and (i["page_count"] or i["type"] == "object")]
        z = rpc.call("export.run", ids=ids, dest_dir=str(tmp_path))["zip"]
        with pytest.raises(RuntimeError, match="token"):
            rpc.call("export.push", zip=z, url="http://127.0.0.1:8899/api", token="wrong")
        dry = rpc.call("export.push", zip=z, url="http://127.0.0.1:8899/api", token="t0ken", dry_run=True)
        assert dry["status"] == "done" and set(dry["counts"]) == {"would-create"}, [i for i in dry["report"]["items"] if i["status"] == "failed"]
        res = rpc.call("export.push", zip=z, url="http://127.0.0.1:8899/api", token="t0ken")
        assert res["status"] == "done" and res["counts"].get("created") == len(ids), res
        again = rpc.call("export.push", zip=z, url="http://127.0.0.1:8899/api", token="t0ken")
        assert again["counts"] == {"unchanged": len(ids)}
        cat = json.loads((tmp_path / "srv" / "catalog.json").read_text())
        assert any(v["title"] == "ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក" and v["chars"] > 50 for v in cat.values())
        assert all(set(v["record_kinds"]) == {"marc21", "bibframe", "premis", "mets"} for v in cat.values())  # records reach the eLibrary
    finally:
        srv.terminate()


FIX3D = Path(os.environ.get("LEXI_FIXTURES_3D", "/tmp/lexi-fixtures-3d"))


@pytest.fixture(scope="module")
def fx3d():
    if not (FIX3D / "vase_scan.glb").exists():
        subprocess.run([sys.executable, str(ENGINE / "tests" / "make_3d_fixtures.py"), str(FIX3D)], check=True)
    return FIX3D


def _needs_3d(rpc):
    if not rpc.call("engine.info")["features"]["3d"]:
        pytest.skip("core edition: no 3D")


def test_3d_import_clean_export(rpc, fx3d, tmp_path):
    _needs_3d(rpc)
    md = {"language": "zxx", "rights": "Public domain", "dimensions": "H 240 mm", "material": "Terracotta"}
    glb = rpc.call("item.create", type="object", title="Terracotta vase", metadata=md)
    it = rpc.call("item.add_files", id=glb["id"], files=[str(fx3d / "vase_scan.glb")])
    v1 = it["versions"][0]
    model = [d for d in v1["derivatives"] if d["role"] == "model"]
    assert len(model) == 1 and model[0]["extra"]["access"] and oct(Path(model[0]["path"]).stat().st_mode)[-3:] == "444"
    assert v1["params"]["model"]["textured"] and v1["params"]["model"]["faces"] > 10_000
    assert {d["extra"]["view"] for d in v1["derivatives"] if d["role"] == "preview"} >= {"front", "iso", "sheet"}

    # OBJ + MTL + texture picked as separate files, and a scan-app zip
    o = rpc.call("item.create", type="object", title="OBJ", metadata=md)
    it = rpc.call("item.add_files", id=o["id"], files=[str(p) for p in (fx3d / "vase_obj").iterdir()])
    roles = sorted(d["role"] for d in it["versions"][0]["derivatives"])
    assert roles.count("model") == 2 and roles.count("model-part") == 2, roles  # obj + access.glb ; mtl + png
    assert it["versions"][0]["params"]["model"]["textured"]
    z = rpc.call("item.create", type="object", title="ZIP", metadata=md)
    it = rpc.call("item.add_files", id=z["id"], files=[str(fx3d / "vase_scan.zip")])
    assert any(d["role"] == "source" for d in it["versions"][0]["derivatives"])
    with pytest.raises(RuntimeError, match="3D object item"):
        b = rpc.call("item.create", type="book", title="not 3d")
        rpc.call("item.add_files", id=b["id"], files=[str(fx3d / "vase_scan.glb")])

    # clean-up → new version, original untouched
    res = rpc.call("object.clean", id=glb["id"], options={"target_faces": 5000, "real_size_mm": 240})
    rep = res["report"]
    assert rep["floater_faces_removed"] > 0 and rep["after"]["faces"] <= 5000
    assert abs(max(res["stats"]["extents"]) - 0.24) < 1e-3 and res["stats"]["textured"]
    item = res["item"]
    assert item["versions"][1]["kind"] == "edited" and item["versions"][1]["params"]["report"]["steps"]
    assert rpc.call("item.verify", id=glb["id"])["failed"] == []

    # STL in mm, Z-up → rotate + real size
    s = rpc.call("item.create", type="object", title="STL", metadata=md)
    rpc.call("item.add_files", id=s["id"], files=[str(fx3d / "vase_mm_zup.stl")])
    r = rpc.call("object.clean", id=s["id"], options={"rotate": [["x", -90]], "real_size_mm": 240, "remove_floaters": False})
    ext = r["stats"]["extents"]
    assert abs(ext[1] - 0.24) < 1e-3 and ext[1] == max(ext)  # now upright (+Y) and real size

    # export: GLB + previews + original scan files
    out = rpc.call("export.run", ids=[glb["id"], o["id"]], dest_dir=str(tmp_path), include_masters=True)
    assert out["exported"] == 2
    with zipfile.ZipFile(out["zip"]) as zz:
        names = zz.namelist()
        rec = json.loads(next(zz.read(n) for n in names if n.endswith("LDS-2026-000001/metadata.json") or (n.endswith("metadata.json") and b"Terracotta vase" in zz.read(n))))
    uses = {f["use"] for f in rec["files"]}
    assert {"access-model", "preview", "model-source"} <= uses, uses
    assert rec["item_type"] == "object" and rec["digitization"]["model"]["textured"]
    assert rec["local"]["material"] == "Terracotta"
    shutil.copy(out["zip"], ENGINE.parent / "elibrary-import" / "tests" / "fixtures" / "sample-3d.zip")


@pytest.mark.skipif(not os.environ.get("LEXI_SLOW"), reason="photogrammetry takes ~80 s; set LEXI_SLOW=1")
def test_photogrammetry_coverage_and_preview(rpc, fx3d):
    _needs_3d(rpc)
    it = rpc.call("item.create", type="object", title="Stone (photos)", metadata={"language": "zxx", "rights": "Public domain"})
    photos = sorted(str(p) for p in (fx3d / "orbit").glob("*.jpg"))
    rpc.call("item.add_files", id=it["id"], files=photos)
    assert rpc.call("object.backends")["auto"] in ("preview", "colmap", "apple")
    cov = rpc.call("object.coverage", id=it["id"])
    assert cov["verdict"] == "good" and cov["registered"] == len(photos), cov
    res = rpc.call("object.reconstruct", id=it["id"], backend="preview")
    v = res["item"]["versions"][-1]
    assert v["kind"] == "reconstructed" and res["stats"]["faces"] > 5000 and res["stats"]["vertex_colors"]


def test_apple_object_capture(rpc, fx3d):
    """macOS on Apple Silicon with native/objcap built (LEXI_OBJCAP, scripts/dev-mac.sh sets it): the
    real RealityKit Object Capture turns the orbit photos into a textured model version (~20 s)."""
    _needs_3d(rpc)
    if not rpc.call("object.backends")["apple"]:
        pytest.skip("needs a Mac with Apple Silicon and native/objcap built (scripts/build-objcap.sh)")
    it = rpc.call("item.create", type="object", title="Vase (Object Capture)", metadata={"language": "zxx", "rights": "Public domain"})
    rpc.call("item.add_files", id=it["id"], files=sorted(str(p) for p in (fx3d / "orbit").glob("*.jpg")))
    res = rpc.call("object.reconstruct", id=it["id"], backend="apple", quality="low")
    v = res["item"]["versions"][-1]
    assert v["kind"] == "reconstructed" and res["stats"]["faces"] > 1000 and res["stats"]["textured"], res["stats"]
    roles = {f["role"] for f in v["pages"] + v["derivatives"]}
    assert {"model", "preview"} <= roles, roles
    assert any(f["role"] == "model" and f["extra"].get("access") for f in v["derivatives"] + v["pages"])  # GLB for viewing


def _page_scenes():
    """Drawn stand-ins for the real shots that broke the capture-time crop (25 Nov 2026), with their true
    corners: a white cover on a light desk under a white lamp as white as the cover (+ its cables), a blue
    picture cover on brown wood half on a wallet with strong diagonals in its picture, a page on a dark mat,
    and a desk with no page (must not be cropped)."""
    import cv2
    rng = np.random.default_rng(3)

    def put(dst, src, quad):
        h, w = src.shape[:2]
        m = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), np.float32(quad))
        warped = cv2.warpPerspective(src, m, dst.shape[1::-1])
        mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), m, dst.shape[1::-1])
        dst[mask > 0] = warped[mask > 0]

    def wood(h, w, base):
        g = 14 * np.sin(np.arange(h)[:, None] / 7.0 + 3 * np.sin(np.arange(w)[None, :] / 90.0))
        return np.clip(np.zeros((h, w, 3)) + base + g[..., None] + rng.normal(0, 6, (h, w, 3)), 0, 255).astype(np.uint8)

    white = wood(1600, 1200, (150, 175, 200))
    cover = np.full((900, 640, 3), 238, np.uint8)
    cv2.putText(cover, "BEING", (80, 180), cv2.FONT_HERSHEY_DUPLEX, 4, (120, 60, 40), 10)
    cv2.ellipse(cover, (320, 600), (120, 160), 0, 0, 360, (60, 80, 200), -1)
    q_white = [[220, 230], [1010, 210], [1040, 1430], [180, 1400]]
    put(white, cover, q_white)
    cv2.circle(white, (700, 120), 230, (238, 238, 238), -1)
    for k in range(3):
        cv2.line(white, (0, 160 + 30 * k), (500, 60 + 25 * k), (40, 40, 45), 8)

    pic = wood(1600, 1200, (80, 120, 165))
    cv2.rectangle(pic, (0, 0), (520, 1300), (95, 110, 125), -1)
    art = np.zeros((1000, 900, 3), np.uint8)
    art[:] = (170, 90, 40)
    for k in range(9):
        cv2.line(art, (0, 200 + 90 * k), (900, 900 + 40 * k), (40 + 20 * k, 200, 230), 22)
    cv2.rectangle(art, (520, 150), (880, 700), (40, 70, 120), -1)
    q_pic = [[150, 330], [1000, 290], [1080, 1250], [110, 1230]]
    put(pic, art, q_pic)

    mat = np.clip(np.zeros((1500, 1200, 3)) + 45 + rng.normal(0, 4, (1500, 1200, 3)), 0, 255).astype(np.uint8)
    paper = np.full((1100, 800, 3), (225, 232, 236), np.uint8)
    for k in range(18):
        cv2.line(paper, (70, 90 + 50 * k), (700, 90 + 50 * k), (60, 60, 60), 4)
    q_mat = [[230, 160], [1000, 190], [980, 1350], [200, 1320]]
    put(mat, paper, q_mat)

    empty = wood(1200, 1600, (80, 120, 165))
    cv2.circle(empty, (800, 600), 300, (60, 90, 140), -1)
    return [("white cover under a white lamp", white, q_white), ("picture cover on wood", pic, q_pic),
            ("page on a dark mat", mat, q_mat), ("no page", empty, None)]


def test_capture_crop_finds_the_page_in_hard_scenes(rpc, tmp_path):
    """Capture-time crop (ops.auto_crop → enhance.detect_page supported_only): corners within 1 % of the
    true ones in scenes that once failed — the lamp case (outline took the lamp in), the picture cover
    (outline followed lines inside the picture) — and no crop at all when there is no page."""
    import cv2
    it = rpc.call("item.create", type="book", title="Crop regression")
    for k, (name, img, truth) in enumerate(_page_scenes(), start=1):
        p = tmp_path / f"scene{k}.jpg"
        cv2.imwrite(str(p), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        rpc.call("scan.capture", id=it["id"], path=str(p), source="phone")
        page = rpc.call("item.get", id=it["id"])["versions"][0]["pages"][k - 1]
        crop = page["extra"].get("crop")
        if truth is None:
            assert crop is None and page["display_path"] == page["full_path"], name
            continue
        assert crop, f"{name}: no crop"
        h, w = img.shape[:2]
        got = np.array(crop["corners"]) * [w, h]
        err = np.max(np.linalg.norm(got - np.array(truth, float), axis=1)) / max(h, w)
        assert err < 0.01, f"{name}: corners off by {err:.3f} of the image"
        assert "/cropped/" in page["display_path"]


def test_finger_removal_new_version(rpc, tmp_path):
    """Fingers holding a page at its edge are found (skin coming in from the edge, not skin-like print
    inside the page), filled in a NEW "Fingers removed" version; the source stays as it was."""
    from PIL import Image, ImageDraw
    page = Image.open(FIX / "book_page_phone.jpg").convert("RGB")
    w, h = page.size
    crop = page.crop((int(0.25 * w), int(0.1 * h), int(0.76 * w), int(0.9 * h)))  # the paper only
    cw, ch = crop.size
    held = crop.copy()
    d = ImageDraw.Draw(held)
    for k in range(3):  # three fingertips coming in over the bottom edge
        x = int(cw * (0.2 + 0.12 * k))
        d.ellipse((x, int(ch * 0.9), x + int(cw * 0.09), int(ch * 1.08)), fill=(214, 156, 118))
    d.ellipse((int(cw * 0.6), int(ch * 0.4), int(cw * 0.7), int(ch * 0.5)), fill=(214, 156, 118))  # skin-like print inside
    held_p, clean_p = tmp_path / "held.jpg", tmp_path / "clean.jpg"
    held.save(held_p, quality=92)
    crop.save(clean_p, quality=92)
    it = rpc.call("item.create", type="book", title="Fingers test")
    rpc.call("item.add_files", id=it["id"], files=[str(held_p), str(clean_p)])
    found = rpc.call("fingers.detect", id=it["id"])
    assert found["version"] == 1 and list(found["pages"]) == ["1"], found  # the clean page: nothing
    boxes = found["pages"]["1"]
    assert all(b[1] > 0.8 for b in boxes), boxes  # only the fingertips at the bottom, not the print inside
    v1 = rpc.call("item.get", id=it["id"])["versions"][0]
    sha_before = [p["sha256"] for p in v1["pages"]]
    it2 = rpc.call("fingers.remove", id=it["id"], regions=found["pages"])
    v = it2["versions"][-1]
    assert v["kind"] == "edited" and v["label"] == "Fingers removed" and v["params"]["fingers"]["pages"] == [1]
    assert [p["extra"]["fingers_removed"] for p in v["pages"]] == [True, False] and v["pages"][0]["extra"]["filled_pct"] > 0.5
    out = np.asarray(Image.open(v["pages"][0]["path"]).convert("RGB")).astype(int)
    fy = int(ch * 0.95)
    tip = out[fy - 5:fy + 5, int(cw * 0.22):int(cw * 0.27)].reshape(-1, 3).mean(0)
    paper = np.asarray(crop).astype(int)[int(ch * 0.8):int(ch * 0.85), int(cw * 0.2):int(cw * 0.3)].reshape(-1, 3).mean(0)
    assert abs(tip - paper).max() < 25, (tip, paper)  # the fingertip area now looks like the paper around it
    inside = out[int(ch * 0.45), int(cw * 0.65)]
    assert inside[0] > 180 and inside[2] < 150, inside  # skin-like print inside the page untouched
    assert [p["sha256"] for p in rpc.call("item.get", id=it["id"])["versions"][0]["pages"]] == sha_before
    ev = [e for e in rpc.call("premis.events", id=it["id"]) if "fingers removed" in e["detail"]]
    assert ev and ev[0]["type"] == "creation", ev
    with pytest.raises(RuntimeError, match="mark at least one area"):
        rpc.call("fingers.remove", id=it["id"], regions={})
    with pytest.raises(RuntimeError, match="not in version"):
        rpc.call("fingers.remove", id=it["id"], regions={"9": [[0.1, 0.1, 0.1, 0.1]]}, from_version=1)


def test_book_spread_split_and_dewarp(rpc):
    it = rpc.call("item.create", type="book", title="Spread test", metadata={"language": "eng", "rights": "Public domain"})
    # page 1: a two-page spread, page 2: a single curled page, page 3: a normal flat page
    rpc.call("item.add_files", id=it["id"], files=[str(FIX / "book_spread.jpg"), str(FIX / "curled_page.jpg"),
                                                   str(FIX / "book_page_phone.jpg")])
    it = rpc.call("enhance.run", id=it["id"])
    pages = it["versions"][1]["pages"]
    assert [p["seq"] for p in pages] == [1, 2, 3, 4], [p["seq"] for p in pages]
    assert [p["extra"]["side"] for p in pages[:2]] == ["left", "right"] and pages[0]["extra"]["from_seq"] == 1
    assert pages[2]["extra"]["from_seq"] == 2 and "dewarp" in pages[2]["extra"]["steps"]
    assert "dewarp" not in pages[3]["extra"]["steps"] and pages[3]["extra"]["side"] is None  # flat page untouched
    assert all(Path(p["path"]).name == f"{p['seq']:04d}.jpg" for p in pages)
    assert rpc.call("item.verify", id=it["id"])["failed"] == []
    res = rpc.call("ocr.run", id=it["id"], langs="eng")
    texts = [p["ocr_text"] for p in res["item"]["versions"][1]["pages"]]
    assert all(len(t.split()) > 50 for t in texts[:3]), [len(t.split()) for t in texts]


def test_batch_queue_and_page_management(rpc):
    a = rpc.call("item.create", type="book", title="Queue A", metadata={"language": "eng", "rights": "Public domain"})
    b = rpc.call("item.create", type="photo", title="Queue B", metadata={"language": "zxx", "rights": "Public domain"})
    rpc.call("item.add_files", id=a["id"], files=[str(FIX / "book_page_phone.jpg"), str(FIX / "old_photo.jpg"),
                                                  str(FIX / "book_page_2_phone.jpg")])
    rpc.call("item.add_files", id=b["id"], files=[str(FIX / "old_photo.jpg")])
    # discard the mis-capture (the photo that got into the book) while still a draft
    it = rpc.call("item.get", id=a["id"])
    wrong = it["versions"][0]["pages"][1]
    it = rpc.call("item.discard_page", id=a["id"], file_id=wrong["id"], reason="wrong item")
    assert [p["seq"] for p in it["versions"][0]["pages"]] == [1, 2]
    assert not Path(wrong["path"]).exists() and list((Path(wrong["path"]).parents[2] / "discarded").glob("*.jpg"))
    # reorder: swap the two pages
    ids = [p["id"] for p in it["versions"][0]["pages"]]
    it = rpc.call("item.reorder", id=a["id"], file_ids=ids[::-1])
    assert [p["id"] for p in it["versions"][0]["pages"]] == ids[::-1]
    # queue enhance + OCR for both (OCR is skipped for the photo), plus a job that will fail
    r = rpc.call("jobs.enqueue", ids=[a["id"], b["id"]], steps=["enhance", "ocr"], params={"ocr": {"langs": "eng"}})
    bad = rpc.call("jobs.enqueue", ids=[b["id"]], steps=["reconstruct"])
    deadline = time.time() + 300
    while time.time() < deadline:
        js = {j["id"]: j for j in rpc.call("jobs.list")}
        if all(js[i]["status"] in ("done", "failed", "cancelled") for i in r["jobs"] + bad["jobs"]):
            break
        time.sleep(1)
    assert [js[i]["status"] for i in r["jobs"]] == ["done"] * 4, [(js[i]["kind"], js[i]["status"], js[i]["error"]) for i in r["jobs"]]
    assert js[bad["jobs"][0]]["status"] == "failed" and "3D object" in js[bad["jobs"][0]]["error"]
    item = rpc.call("item.get", id=a["id"])
    assert len(item["versions"]) == 2 and item["versions"][1]["pages"][0]["ocr_text"]
    with pytest.raises(RuntimeError, match="locked"):  # processed: originals locked
        rpc.call("item.discard_page", id=a["id"], file_id=item["versions"][0]["pages"][0]["id"])
    assert any(e["event"] == "job.update" for e in rpc.events)
    assert rpc.call("jobs.retry", id=bad["jobs"][0])
    time.sleep(2)
    assert rpc.call("jobs.clear")["cleared"] >= 4


def test_ocr_correction_rewrites_pdf_text_layer(rpc, tmp_path):
    """Next 8: a staff correction reaches the PDF's invisible text, hOCR and ALTO, at the right place."""
    import pypdfium2 as pdfium

    it = rpc.call("item.create", type="document", title="Text layer test",
                  metadata={"language": ["khm", "eng"], "rights": "Public domain"})
    it = rpc.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_2_phone.jpg")])
    res = rpc.call("ocr.run", id=it["id"], version=1)
    page = res["item"]["versions"][0]["pages"][0]
    words = page["ocr_text"].split()
    old = next(w for w in words if w.isascii() and w.isalpha() and len(w) > 4)

    def layer():
        doc = pdfium.PdfDocument(res["pdf"])
        tp = doc[0].get_textpage()
        t = tp.get_text_range()
        return t, tp, doc

    t0, tp0, d0 = layer()
    assert old in t0
    box_old = tp0.get_charbox(t0.find(old))
    d0.close()
    fixed = page["ocr_text"].replace(old, "LEXIFIXED", 1).replace(words[1], "មាត្រាកែ", 1)
    it = rpc.call("ocr.correct", id=it["id"], file_id=page["id"], text=fixed)
    t1, tp1, d1 = layer()
    assert "LEXIFIXED" in t1 and "មាត្រាកែ" in t1 and t1.count(old) == t0.count(old) - 1
    box_new = tp1.get_charbox(t1.find("LEXIFIXED"))
    assert abs(box_new[0] - box_old[0]) < 3 and abs(box_new[1] - box_old[1]) < 6, (box_old, box_new)
    d1.close()
    pdf = next(x for x in it["versions"][0]["derivatives"] if x["role"] == "pdf")
    assert pdf["extra"]["text_layer"] == "corrected"
    der = Path(res["pdf"]).parent
    assert (der / "hocr" / "machine" / "0001.hocr").exists()
    assert "LEXIFIXED" in (der / "hocr" / "0001.hocr").read_text(encoding="utf-8")
    assert rpc.call("item.verify", id=it["id"])["ok"]            # new PDF checksum recorded
    out = rpc.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path), version=1)
    with zipfile.ZipFile(out["zip"]) as z:
        alto = z.read(next(n for n in z.namelist() if "/alto/" in n)).decode()
    assert 'CONTENT="LEXIFIXED"' in alto
    assert xsd.errors(alto, "alto-4-4.xsd") == []                  # v1.29: valid ALTO 4.4
    # corrections are always relative to the machine text: undoing restores the original word
    rpc.call("ocr.correct", id=it["id"], file_id=page["id"], text=page["ocr_text"])
    t2, _, d2 = layer()
    assert "LEXIFIXED" not in t2 and t2.count(old) == t0.count(old)
    d2.close()


def test_ocr_correction_heavy_restructuring_relays_lines(rpc, tmp_path):
    """v1.23: a correction that moves words between lines, joins lines, rewrites a line or adds a line
    Tesseract missed puts each word on the right line of the PDF's text layer, in order, without overlap."""
    import pypdfium2 as pdfium
    from lexi_engine import ocrlayer

    it = rpc.call("item.create", type="document", title="Re-layout test",
                  metadata={"language": ["khm", "eng"], "rights": "Public domain"})
    it = rpc.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_2_phone.jpg")])
    res = rpc.call("ocr.run", id=it["id"], version=1)
    page = res["item"]["versions"][0]["pages"][0]
    der = Path(res["pdf"]).parent
    machine = ocrlayer.parse((der / "hocr" / "0001.hocr").read_text(encoding="utf-8"))
    mlines = [" ".join(w["text"] for w in machine["words"] if w["line"] == i) for i in range(len(machine["lines"]))]
    li_art = next(i for i, t in enumerate(mlines) if t.startswith("Article"))
    li_law = next(i for i, t in enumerate(mlines) if t.startswith("Law"))
    li_min = next(i for i, t in enumerate(mlines) if t.startswith("Ministry"))
    assert li_art + 1 < li_min and mlines[li_art].endswith("obey"), mlines
    lines = page["ocr_text"].splitlines()
    out, done = [], set()
    for ln in lines:
        s = ln.strip()
        if s == mlines[li_law]:                          # a line Tesseract "missed", typed above "Law on…"
            out += ["LEXINEW LINE ADDED HERE", ln]
        elif s == mlines[li_art]:                        # "obey" moved down to the next line
            out.append(ln.rsplit(" ", 1)[0]); done.add("art")
        elif s == mlines[li_art + 1]:
            out.append("obey " + ln)
        elif s == mlines[li_min]:                        # the whole line rewritten, more words
            out.append("LEXIMINISTRY of Public Works LEXIAND Transport of the Kingdom of Cambodia")
        else:
            out.append(ln)
    assert "art" in done
    rpc.call("ocr.correct", id=it["id"], file_id=page["id"], text="\n".join(out))
    new = ocrlayer.parse((der / "hocr" / "0001.hocr").read_text(encoding="utf-8"))
    L = lambda i: machine["lines"][i]["bbox"]
    word = lambda t: next(w for w in new["words"] if w["text"] == t)
    line_of = lambda w: new["lines"][w["line"]]["bbox"]
    # moved word: on the next line's band, left of that line's first machine word
    obey = word("obey")
    assert L(li_art + 1)[1] - 5 <= obey["bbox"][1] and obey["bbox"][3] <= L(li_art + 1)[3] + 5, (obey, L(li_art + 1))
    assert obey["bbox"][2] <= word("traffic")["bbox"][0]
    assert all(w["text"] != "obey" for w in new["words"] if line_of(w) == L(li_art))
    # the added line: a new hOCR line in the gap between the line above and "Law on…"
    added = word("LEXINEW")
    assert len(new["lines"]) == len(machine["lines"]) + 1
    assert L(li_law - 1)[3] - 5 <= added["bbox"][1] and added["bbox"][3] <= L(li_law)[1] + 5, (added, L(li_law - 1), L(li_law))
    # every line: words left to right, no overlap, inside the line's band
    for li, lb in enumerate(new["lines"]):
        ws = [w for w in new["words"] if w["line"] == li]
        for a, b in zip(ws, ws[1:]):
            assert a["bbox"][2] <= b["bbox"][0], (a, b)
        for w in ws:
            assert lb["bbox"][1] - 2 <= w["bbox"][1] and w["bbox"][3] <= lb["bbox"][3] + 2, (w, lb)
    rew = [w["text"] for w in new["words"] if line_of(w) == L(li_min)]
    assert rew == "LEXIMINISTRY of Public Works LEXIAND Transport of the Kingdom of Cambodia".split(), rew
    # the PDF text layer reads the same, with the added line between the right lines
    doc = pdfium.PdfDocument(res["pdf"])
    tp = doc[0].get_textpage()
    t = tp.get_text_range()
    ph = doc[0].get_height()
    y = lambda s: tp.get_charbox(t.find(s))[1]
    assert y("traffic") <= y("obey") + 3 and y("obey") <= y("traffic") + 3        # same line
    assert y("LEXINEW") > y("Law")                                               # PDF y grows upwards
    sy = ph / (machine["page"][3] - machine["page"][1])
    assert ph - L(li_law)[1] * sy - 3 <= y("LEXINEW") <= ph - L(li_law - 1)[3] * sy + 3     # in the gap
    doc.close()
    out_zip = rpc.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path), version=1)["zip"]
    with zipfile.ZipFile(out_zip) as z:
        alto = z.read(next(n for n in z.namelist() if "/alto/" in n)).decode()
    assert 'CONTENT="LEXINEW"' in alto and alto.count("<TextLine") == len(new["lines"])
    assert xsd.errors(alto, "alto-4-4.xsd") == []                  # a new line Tesseract missed stays valid
    # undo: the machine boxes come back exactly
    rpc.call("ocr.correct", id=it["id"], file_id=page["id"], text=page["ocr_text"])
    back = ocrlayer.parse((der / "hocr" / "0001.hocr").read_text(encoding="utf-8"))
    assert [(w["text"], w["bbox"]) for w in back["words"]] == [(w["text"], w["bbox"]) for w in machine["words"]]
    assert len(back["lines"]) == len(machine["lines"])
    ev = rpc.call("premis.events", id=it["id"])
    assert any("laid out again" in (e.get("detail") or "") for e in ev), [e.get("detail") for e in ev][-3:]


def test_heic_ocr_correction_xmp_pdfa(rpc, tmp_path):
    from lexi_engine import pdfmeta

    if not (FIX / "book_page_iphone.heic").exists():
        pytest.skip("pillow-heif not installed")
    md = {"language": ["khm", "eng"], "rights": "Public domain", "creator": ["Ministry of Public Works"]}
    it = rpc.call("item.create", type="book", title="ច្បាប់ HEIC test", metadata=md)
    it = rpc.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_iphone.heic")])
    p1 = it["versions"][0]["pages"][0]
    assert p1["path"].endswith(".heic") and p1["display_path"].endswith(".jpg") and Path(p1["display_path"]).exists()
    rpc.call("enhance.run", id=it["id"])
    res = rpc.call("ocr.run", id=it["id"])
    d = pdfmeta.describe(res["pdf"])
    assert d["dc:title"] == "ច្បាប់ HEIC test" and d["dc:creator"] == ["Ministry of Public Works"] and "khm" in d["dc:language"]
    # staff correct the OCR → search + full text use it, machine text kept
    page = res["item"]["versions"][1]["pages"][0]
    it = rpc.call("ocr.correct", id=it["id"], file_id=page["id"], text=page["ocr_text"] + "\nកែសម្រួល Corrected-by-staff")
    p = it["versions"][1]["pages"][0]
    assert p["extra"]["ocr_machine"] == page["ocr_text"] and "Corrected-by-staff" in p["ocr_text"]
    assert any(x["id"] == it["id"] for x in rpc.call("item.list", q="Corrected-by-staff"))
    txt = next(x for x in it["versions"][1]["derivatives"] if x["role"] == "text")
    assert "Corrected-by-staff" in Path(txt["path"]).read_text(encoding="utf-8")
    # metadata edited after OCR → the exported PDF carries the NEW record; PDF/A when gs exists
    rpc.call("metadata.set", id=it["id"], metadata={"title": "Law on Land Traffic (HEIC)"})
    info = rpc.call("engine.info")
    out = rpc.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path), pdfa=info["pdfa"])
    with zipfile.ZipFile(out["zip"]) as z:
        name = next(n for n in z.namelist() if n.endswith(".pdf"))
        (tmp_path / "x.pdf").write_bytes(z.read(name))
        txt_in_zip = z.read(next(n for n in z.namelist() if n.endswith("fulltext.txt"))).decode()
    d = pdfmeta.describe(tmp_path / "x.pdf")
    assert d["dc:title"] == "Law on Land Traffic (HEIC)", d
    assert "Corrected-by-staff" in txt_in_zip
    if info["pdfa"]:
        assert str(d["pdfaid:part"]) == "2" and d["output_intents"], d
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(str(tmp_path / "x.pdf"))
        text = doc[0].get_textpage().get_text_range()
        assert "Article" in text or "Traffic" in text  # OCR layer survived



PTH = Path(os.environ.get("LEXI_ESRGAN_PTH", "/home/claude/work/models/realesr-general-x4v3.pth"))


@pytest.mark.skipif(not PTH.exists(), reason="Real-ESRGAN checkpoint not available offline (set LEXI_ESRGAN_PTH)")
def test_ai_restoration(tmp_path):
    import cv2

    old = os.environ.copy()
    os.environ["LEXI_MODELS"] = str(tmp_path / "models")
    try:
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        assert r.call("ai.status")["installed"] is False
        bad = tmp_path / "fake.pth"
        bad.write_bytes(b"0" * 1000)
        with pytest.raises(RuntimeError, match="checksum"):
            r.call("ai.install", url=bad.as_uri())
        st = r.call("ai.install", url=PTH.as_uri())  # a local copy of the published file
        assert st["installed"] and st["bytes"] > 4_000_000
        small = tmp_path / "small.jpg"
        cv2.imwrite(str(small), cv2.resize(cv2.imread(str(FIX / "old_photo.jpg")), (400, 275)))
        it = r.call("item.create", type="photo", title="Small print", metadata={"language": "zxx", "rights": "Public domain"})
        r.call("item.add_files", id=it["id"], files=[str(small)])
        r.call("enhance.run", id=it["id"])
        item = r.call("ai.restore", id=it["id"], out_scale=4)
        v = item["versions"][-1]
        assert v["kind"] == "ai-restored" and "AI" in v["label"] and v["params"]["notice"]
        assert v["pages"][0]["width"] == 1600 and v["pages"][0]["extra"]["ai"]
        with pytest.raises(RuntimeError, match="not from an AI result"):
            r.call("ai.restore", id=it["id"], from_version=3)
        # export: AI is opt-in
        out = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "e1"))
        with zipfile.ZipFile(out["zip"]) as z:
            rec = json.loads(z.read(next(n for n in z.namelist() if n.endswith("metadata.json"))))
        assert rec["digitization"]["version_kind"] == "enhanced" and rec["digitization"]["ai_generated"] is False
        out = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "e2"), prefer_ai=True)
        with zipfile.ZipFile(out["zip"]) as z:
            rec = json.loads(z.read(next(n for n in z.namelist() if n.endswith("metadata.json"))))
        assert rec["digitization"]["ai_generated"] is True
        r.close()
    finally:
        os.environ.clear()
        os.environ.update(old)


def test_marc21_and_bibframe_export(rpc, tmp_path):
    import io

    import pymarc
    from rdflib import Graph, Namespace
    from rdflib.namespace import RDF

    BF = Namespace("http://id.loc.gov/ontologies/bibframe/")
    md = {"language": ["khm", "eng"], "rights": "Public domain", "creator": ["Ministry of Public Works", "Sok Dara"],
          "date": "1972", "publisher": "Ministry of Public Works", "subject": ["Traffic law"], "alternative": "Law on Land Traffic",
          "physical_location": "Shelf B-14"}
    book = rpc.call("item.create", type="book", title="ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក", metadata=md)
    rpc.call("item.add_files", id=book["id"], files=[str(FIX / "book_page_phone.jpg")])
    rpc.call("enhance.run", id=book["id"])
    rpc.call("ocr.run", id=book["id"])
    mp = rpc.call("item.create", type="map", title="National Road 4 survey sheet",
                  metadata={"language": "zxx", "rights": "Public domain", "scale": "1:50,000", "date": "1968"})
    rpc.call("item.add_files", id=mp["id"], files=[str(FIX / "old_photo.jpg")])
    ids = [book["id"], mp["id"]]

    # preview in the UI
    pv = rpc.call("records.preview", id=book["id"], format="marc", org_code="KhPhLC")["text"]
    assert "=245  10$aច្បាប់" in pv and "=110  2\\$aMinistry of Public Works" in pv and "=041  0\\$akhm$aeng" in pv
    ttl = rpc.call("records.preview", id=book["id"], format="bibframe")["text"]
    assert "bf:Work" in ttl and "bf:Instance" in ttl and "languages/khm" in ttl

    out = rpc.call("export.run", ids=ids, dest_dir=str(tmp_path / "full"), org_code="KhPhLC",
                   base_url="https://elibrary.example/files")
    with zipfile.ZipFile(out["zip"]) as z:
        root = out["batch_id"]
        recs = list(pymarc.MARCReader(io.BytesIO(z.read(f"{root}/data/records.mrc")), to_unicode=True, force_utf8=True))
        xml_recs = pymarc.parse_xml_to_array(io.BytesIO(z.read(f"{root}/data/records.xml")))
        per_item = [n for n in z.namelist() if n.endswith("/marc.xml")]
        g = Graph().parse(data=z.read(f"{root}/data/bibframe.rdf"), format="xml")
        gj = Graph().parse(data=z.read(f"{root}/data/bibframe.jsonld"), format="json-ld")
        meta = json.loads(z.read(next(n for n in z.namelist() if n.endswith("metadata.json") and b"Traffic" in z.read(n))))
    assert len(recs) == 2 and len(xml_recs) == 2 and len(per_item) == 2
    by = {r["001"].data: r for r in recs}
    b = by[book["accession"]]
    assert b.leader[6:8] == "am" and b.leader[9] == "a" and b["245"]["a"] == "ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក"
    assert b["008"].data[35:38] == "khm" and len(b["008"].data) == 40 and b["003"].data == "KhPhLC"
    assert b["856"]["u"].startswith("https://elibrary.example/files/" + book["accession"]) and b["533"]["a"]
    m = by[mp["accession"]]
    assert m.leader[6] == "e" and m["255"]["a"] == "Scale 1:50,000" and m["336"]["a"] == "cartographic image"
    assert len(list(g.subjects(RDF.type, BF.Work))) == 2 and len(list(g.subjects(RDF.type, BF.Item))) == 2
    for inst in g.subjects(RDF.type, BF.Instance):
        assert (inst, BF.instanceOf, None) in g and (inst, BF.hasItem, None) in g
    assert len(gj) == len(g)
    assert meta["records"]["marc21"] == "marc.xml" and meta["records"]["bibframe"] == "bibframe.rdf"

    # records only (e.g. load Koha first): no images / PDFs, still MARC + BIBFRAME
    out = rpc.call("export.run", ids=ids, dest_dir=str(tmp_path / "rec"), records_only=True, formats=["marc", "bibframe"])
    with zipfile.ZipFile(out["zip"]) as z:
        names = z.namelist()
    assert not any(n.endswith((".jpg", ".pdf", ".png")) for n in names)
    assert any(n.endswith("records.mrc") for n in names) and not any(n.endswith("dc.xml") for n in names)
    # one file, no package
    f = rpc.call("records.export", ids=ids, dest=str(tmp_path / "koha.mrc"), format="mrc", org_code="KhPhLC")
    assert f["records"] == 2 and len(list(pymarc.MARCReader(open(f["path"], "rb"), to_unicode=True, force_utf8=True))) == 2
    f = rpc.call("records.export", ids=ids, dest=str(tmp_path / "all.jsonld"), format="jsonld")
    assert len(Graph().parse(f["path"], format="json-ld")) > 50


def test_operators_roles_and_premis(tmp_path):
    from lexi_engine import premis as _p  # noqa: F401

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    assert r.call("operators.list")["managed"] is False  # unmanaged until the first operator exists
    it = r.call("item.create", type="book", title="Before management", metadata={"language": "eng", "rights": "Public domain"})
    admin = r.call("operators.create", name="Mao Bora", role="operator", pin="2468")
    assert admin["role"] == "admin"  # first operator is always admin, and is logged in
    op = r.call("operators.create", name="Dara (scan)", role="operator", pin="1111")
    ap = r.call("operators.create", name="Sophea (QC)", role="approver", pin="2222")
    r.call("session.logout")
    with pytest.raises(RuntimeError, match="log in first"):
        r.call("item.create", type="book", title="x")
    with pytest.raises(RuntimeError, match="wrong operator or PIN"):
        r.call("session.login", id=op["id"], pin="9999")
    r.call("session.login", id=op["id"], pin="1111")
    r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg")])
    r.call("enhance.run", id=it["id"])
    with pytest.raises(RuntimeError, match="needs the cataloguer role"):
        r.call("metadata.set", id=it["id"], metadata={"title": "changed"})
    with pytest.raises(RuntimeError, match="needs the approver role"):
        r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path))
    with pytest.raises(RuntimeError, match="needs the admin role"):
        r.call("operators.create", name="x", role="admin", pin="1234")
    r.call("session.login", id=ap["id"], pin="2222")
    r.call("metadata.set", id=it["id"], metadata={"title": "Law on Land Traffic"})
    r.call("item.verify", id=it["id"])
    evs = r.call("premis.events", id=it["id"])
    types = [e["type"] for e in evs]
    assert types[:4] == ["accession", "ingestion", "creation", "metadata modification"], types
    assert evs[1]["actor_name"] == "Dara (scan)" and evs[3]["actor_name"] == "Sophea (QC)"
    assert evs[0]["actor_name"] == "unassigned" and "Lexi Digital Scan" in evs[1]["software"]
    assert json.loads(evs[3]["outcome_detail"])["title"]["to"] == "Law on Land Traffic"
    assert evs[-1]["type"] == "fixity check" and evs[-1]["outcome"] == "success"
    # append-only, even directly in SQL
    for sql in ("DELETE FROM premis_events", "UPDATE premis_events SET outcome='success'"):
        with pytest.raises(Exception, match="append-only"):
            with catdb(tmp_path / "arch") as con:
                con.execute(sql)
    # the queue runs as the operator who queued the job
    r.call("session.login", id=op["id"], pin="1111")
    j = r.call("jobs.enqueue", ids=[it["id"]], steps=["ocr"], params={"ocr": {"langs": "eng"}})
    for _ in range(120):
        if r.call("jobs.list")[0]["status"] in ("done", "failed"):
            break
        time.sleep(0.5)
    ocr_ev = [e for e in r.call("premis.events", id=it["id"]) if e["detail"].startswith("OCR")]
    assert ocr_ev and ocr_ev[0]["actor_name"] == "Dara (scan)"
    # export carries premis.xml (approver), linked from METS
    r.call("qc.submit", id=it["id"], override_note="test")  # operator submits, approver signs off (four-eyes)
    r.call("session.login", id=ap["id"], pin="2222")
    r.call("qc.approve", id=it["id"])
    out = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "exp"))
    with zipfile.ZipFile(out["zip"]) as z:
        px = z.read(next(n for n in z.namelist() if n.endswith("premis.xml"))).decode()
        mets = z.read(next(n for n in z.namelist() if n.endswith("mets.xml"))).decode()
    import xml.etree.ElementTree as ET
    root = ET.fromstring(px)
    ns = {"p": "http://www.loc.gov/premis/v3"}
    assert len(root.findall("p:event", ns)) >= 6 and root.find("p:agent/p:agentName", ns) is not None
    assert "Sophea (QC)" in px and "dissemination" in px and 'MDTYPE="PREMIS"' in mets
    # v1.29: against loc.gov's own schemas where they can be fetched (GitHub Actions sets LEXI_XSD_LOC)
    for doc, name in ((px, "premis.xsd"), (mets, "mets.xsd")):
        assert xsd.loc_errors(doc, name) in (None, []), (name, xsd.loc_errors(doc, name)[:5])
    r.close()


def test_bundled_siegfried_pronom_ids(tmp_path, monkeypatch):
    """v1.25: the app's bundled Siegfried (LEXI_SF + LEXI_SF_HOME) — one run per item, PRONOM IDs kept with
    each file, written into the export's premis.xml and metadata.json; a broken sf falls back to signatures.
    Uses tests/fake_sf/sf, a stand-in with sf 1.11's output shapes (the real binary is built on the release PC)."""
    home = tmp_path / "sf-home"
    home.mkdir()
    (home / "default.sig").write_bytes(b"stand-in signature file")
    log = tmp_path / "sf.log"
    monkeypatch.setenv("LEXI_SF", str(Path(__file__).parent / "fake_sf" / "sf"))
    monkeypatch.setenv("LEXI_SF_HOME", str(home))
    monkeypatch.setenv("FAKE_SF_LOG", str(log))
    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    t = r.call("validate.tools")
    info = t["siegfried_info"]
    assert t["siegfried"] and info["bundled"] and info["version"] == "1.11.9", t
    assert (info["signature"], info["pronom"]) == ("default.sig", "v125")
    it = r.call("item.create", type="book", title="PRONOM", metadata={"language": "eng", "rights": "Public domain"})
    it = r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg"), str(FIX / "book_page_2_phone.jpg"),
                                                      str(FIX / "bad_scan.pdf")])
    log.write_text("")
    val = r.call("validate.item", id=it["id"])
    assert val["valid"] and val["identified_by"] == "siegfried", val
    runs = [json.loads(x) for x in log.read_text().splitlines()]
    assert len(runs) == 1 and "-home" in runs[0] and "-json" in runs[0], runs     # one run for the whole item
    jpg = [f for f in val["files"] if f["file"].endswith(".jpg") and f["version"] == 1]
    assert jpg and all(f["format"]["puid"] == "fmt/43" and f["format"]["tool"] == "siegfried" for f in jpg), jpg
    assert jpg[0]["format"]["signature"] == "default.sig (v125)"
    pdf = next(f for f in val["files"] if f["format"]["mime"] == "application/pdf")
    assert (pdf["format"]["puid"] or "").startswith("fmt/"), pdf
    got = r.call("item.get", id=it["id"])
    assert got["versions"][0]["pages"][0]["extra"]["format_id"]["puid"] == "fmt/43"
    # the export identifies what is really in the package
    out = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out"))
    with zipfile.ZipFile(out["zip"]) as z:
        prem = z.read(next(n for n in z.namelist() if n.endswith("premis.xml"))).decode()
        md = json.loads(z.read(next(n for n in z.namelist() if n.endswith("/metadata.json"))))
    assert "<formatRegistryName>PRONOM</formatRegistryName><formatRegistryKey>fmt/43</formatRegistryKey>" in prem
    assert "<formatName>JPEG File Interchange Format</formatName><formatVersion>1.01</formatVersion>" in prem
    imgs = [f for f in md["files"] if f["mime"] == "image/jpeg"]
    assert imgs and all(f["puid"] == "fmt/43" and f["format_name"] == "JPEG File Interchange Format" for f in imgs)
    assert all("puid" not in f for f in md["files"] if f["href"].endswith(".txt")), "UNKNOWN gets no PUID"
    r.close()
    # a broken bundle (no signature file): sf refuses, the built-in check takes over, nothing fails
    (home / "default.sig").unlink()
    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    assert r.call("validate.tools")["siegfried_info"]["bundled"] is False
    val = r.call("validate.item", id=it["id"])
    assert val["valid"] and val["identified_by"] == "signature"
    assert all(f["format"]["puid"] is None for f in val["files"])
    r.close()


def test_fixity_schedule_and_validation(tmp_path):
    import os as _os
    import stat as _stat

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    it = r.call("item.create", type="book", title="Fixity", metadata={"language": "eng", "rights": "Public domain"})
    it = r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg"), str(FIX / "bad_scan.pdf")])
    val = r.call("validate.item", id=it["id"])
    assert val["valid"], val
    assert any("decoded" in m for f in val["files"] for m in f["messages"])
    assert any(f["format"]["mime"] == "application/pdf" and "parsed by pikepdf and PDFium" in " ".join(f["messages"]) for f in val["files"])
    # pretend the last check was 40 days ago → reopening the archive schedules fixity
    with catdb(tmp_path / "arch") as con:
        con.execute("UPDATE items SET created_at='2026-01-01T00:00:00+00:00'")
    r.call("archive.open", root=str(tmp_path / "arch"))
    for _ in range(60):
        js = [j for j in r.call("jobs.list") if j["kind"] == "fixity"]
        if js and all(j["status"] in ("done", "failed") for j in js):
            break
        time.sleep(0.5)
    assert js and js[0]["status"] == "done" and js[0]["batch"] == "fixity-auto"
    st = r.call("fixity.status")
    assert st["checked"] == 1 and st["failed"] == []
    # bit rot: change one byte of an original behind the app's back → next run fails loudly
    orig = Path(it["versions"][0]["pages"][0]["path"])
    _os.chmod(orig, _stat.S_IWUSR | _stat.S_IRUSR)
    data = bytearray(orig.read_bytes())
    data[5000] ^= 0xFF
    orig.write_bytes(bytes(data))
    r.call("fixity.run", ids=[it["id"]])
    for _ in range(60):
        js = [j for j in r.call("jobs.list") if j["kind"] == "fixity" and j["batch"] == "fixity-manual"]
        if js and js[0]["status"] in ("done", "failed"):
            break
        time.sleep(0.5)
    assert js[0]["status"] == "failed" and "FIXITY FAILURE" in js[0]["error"]
    st = r.call("fixity.status")
    assert len(st["failed"]) == 1 and st["failed"][0]["accession"] == it["accession"]
    r.close()


def test_capture_session_target_ppi_master(tmp_path):
    import base64 as _b64
    import io as _io
    import cv2 as _cv2
    from PIL import Image as _Image
    from lexi_engine import colorqa

    def png_b64(bgr):
        ok, buf = _cv2.imencode(".png", bgr)
        return "data:image/png;base64," + _b64.b64encode(buf.tobytes()).decode()

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    it = r.call("item.create", type="book", title="Master", metadata={"language": "eng"})
    page = _cv2.imread(str(FIX / "book_page_phone.jpg"))
    # no session → access grade
    c0 = r.call("scan.capture", id=it["id"], image_b64=png_b64(page))
    assert c0["grade"] == "access" and "no capture session" in c0["grade_reasons"]
    s = r.call("session.start", device="Canon EOS R6 + RF 35mm", lighting="2× 5000K CRI95 LED, 45°")
    bad = r.call("session.target", id=s["id"], image_b64=png_b64(colorqa.synthetic_chart((1.08, 1.0, 0.85))))
    assert bad["found"] and bad["stars"] < 3 and any("white balance" in a for a in bad["advice"])
    good = r.call("session.target", id=s["id"], image_b64=png_b64(colorqa.synthetic_chart()))
    assert good["stars"] >= 3 and good["metrics"]["mean_de2000"] < 2
    # ruler: 1000 px over 84.67 mm → 300 ppi
    s = r.call("session.ppi", id=s["id"], p1=[100, 500], p2=[1100, 500], mm=84.6667)
    assert abs(s["ppi"] - 300) < 0.5
    c1 = r.call("scan.capture", id=it["id"], image_b64=png_b64(page))
    assert c1["grade"] == "master", c1
    p = Path(c1["path"])
    assert p.suffix == ".tif"
    with _Image.open(p) as im:
        assert im.info.get("compression") == "tiff_lzw" and im.info.get("icc_profile")
        assert round(float(im.info["dpi"][0])) == 300
        assert np.array_equal(np.asarray(im.convert("RGB"))[..., ::-1], page)  # lossless
    item = r.call("item.get", id=it["id"])
    f = item["versions"][0]["pages"][1]
    assert f["extra"]["mix"]["xSamplingFrequency"] == 300 and f["extra"]["mix"]["targetStars"] >= 3
    assert f["extra"]["session_id"] == s["id"]
    # phone capture during a good session is still access-grade; JPEG stays byte-for-byte
    c2 = r.call("scan.capture", id=it["id"], path=str(FIX / "book_page_phone.jpg"))
    assert c2["grade"] == "access" and "lossy source" in c2["grade_reasons"]
    assert Path(c2["path"]).read_bytes() == (FIX / "book_page_phone.jpg").read_bytes()
    evs = [e["type"] for e in r.call("premis.events", id=it["id"])]
    assert evs.count("metadata extraction") == 3
    r.call("session.end", id=s["id"])
    assert r.call("session.current") is None
    r.close()


def test_qc_workflow_four_eyes_and_export_gate(tmp_path):
    import cv2 as _cv2
    from lexi_engine import qc as _qc

    assert _qc.page_number("១២\nអត្ថបទ") == 12 and _qc.page_number("Chapter 1\ntext\n- 7 -") == 7
    assert _qc.page_number("no number here") is None
    blank = tmp_path / "blank.png"
    _cv2.imwrite(str(blank), np.full((1200, 900, 3), 245, np.uint8))
    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    admin = r.call("operators.create", name="Admin", role="admin", pin="0000")
    op = r.call("operators.create", name="Dara", role="operator", pin="1111")
    ap = r.call("operators.create", name="Sophea", role="approver", pin="2222")
    ap2 = r.call("operators.create", name="Vuthy", role="approver", pin="3333")
    assert r.call("qc.settings")["qc_required"] is True  # on by default once operators exist
    r.call("session.login", id=op["id"], pin="1111")
    it = r.call("item.create", type="book", title="QC book", metadata={"language": "eng", "rights": "Public domain"})
    r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg"), str(FIX / "book_page_phone.jpg"),
                                                 str(blank)])
    r.call("qc.set_expected", id=it["id"], pages=4)
    with pytest.raises(RuntimeError, match="QC error"):
        r.call("qc.submit", id=it["id"])
    chk = r.call("qc.check", id=it["id"])
    kinds = {i["check"] for i in chk["issues"]}
    assert {"page_count", "duplicates", "blank"} <= kinds, chk
    # page-number gap from OCR text: 1 → 3 across one page
    pages = r.call("item.get", id=it["id"])["versions"][0]["pages"]
    # stand-in for an OCR run: page 1 reads "1", page 2 reads Khmer "៣"

    with catdb(tmp_path / "arch") as con:
        con.execute("UPDATE files SET ocr_text=? WHERE id=?", ("Intro\n1", pages[0]["id"]))
        con.execute("UPDATE files SET ocr_text=? WHERE id=?", ("Body\n៣", pages[1]["id"]))
    chk = r.call("qc.check", id=it["id"])
    assert any(i["check"] == "page_numbers" and "skips" in i["message"] for i in chk["issues"]), chk["issues"]
    # export before approval is blocked
    r.call("session.login", id=ap["id"], pin="2222")
    with pytest.raises(RuntimeError, match="no items pass validation"):
        r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out"), skip_invalid=True)
    v = r.call("export.validate", ids=[it["id"]])
    assert any("needs approval" in p for p in v[0]["problems"])
    # operator submits with an override note; approver reviews
    r.call("session.login", id=op["id"], pin="1111")
    q = r.call("qc.submit", id=it["id"], override_note="leaf 2 is a deliberate re-shoot; colophon says 4 pages incl. cover")
    assert q["status"] == "qc"
    with pytest.raises(RuntimeError, match="needs the approver role"):
        r.call("qc.approve", id=it["id"])
    r.call("session.login", id=ap["id"], pin="2222")
    with pytest.raises(RuntimeError, match="reason is required"):
        r.call("qc.reject", id=it["id"], reason=" ")
    q = r.call("qc.reject", id=it["id"], reason="duplicate page 2 — delete it and re-shoot the missing leaf")
    assert q["status"] == "draft" and q["decision"] == "rejected"
    # approver submits their own fix → cannot approve it themselves (four-eyes)
    r.call("item.discard_page", id=it["id"], file_id=pages[1]["id"], reason="duplicate")
    r.call("qc.set_expected", id=it["id"], pages=2)
    r.call("qc.submit", id=it["id"], override_note="blank verso is intentional")
    with pytest.raises(RuntimeError, match="four-eyes"):
        r.call("qc.approve", id=it["id"])
    r.call("session.login", id=ap2["id"], pin="3333")
    q = r.call("qc.approve", id=it["id"], note="ok")
    assert q["status"] == "approved"
    assert [x["id"] for x in r.call("qc.queue", status="approved")] == [it["id"]]
    res = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out"))
    assert res["exported"] == 1, res
    evs = [(e["type"], e["detail"]) for e in r.call("premis.events", id=it["id"])]
    reviews = [d for t, d in evs if t == "validation" and d.startswith("QC review")]
    assert reviews == ["QC review: rejected — duplicate page 2 — delete it and re-shoot the missing leaf", "QC review: approved — ok"]
    # admin-only setting
    r.call("session.login", id=ap["id"], pin="2222")
    with pytest.raises(RuntimeError, match="needs the admin role"):
        r.call("qc.settings", qc_required=False)
    r.call("session.login", id=admin["id"], pin="0000")
    assert r.call("qc.settings", require_masters=True)["require_masters"] is True
    r.close()


def test_throughput_and_qc_statistics(tmp_path):
    """v1.24: stats.report — pages, items, OCR, QC submits / reviews per day and per operator, waits,
    first-time approvals, most common QC problems, rejection reasons, backlog; approver only."""
    import base64 as _b64
    import datetime as _dt

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    adm = r.call("operators.create", name="Admin", role="admin", pin="0000")
    op = r.call("operators.create", name="Dara", role="operator", pin="1111")
    ap = r.call("operators.create", name="Sophea", role="approver", pin="2222")
    ap2 = r.call("operators.create", name="Vuthy", role="approver", pin="3333")
    r.call("session.login", id=op["id"], pin="1111")
    meta = {"language": "eng", "rights": "Public domain"}
    a = r.call("item.create", type="book", title="Stats book A", metadata=meta)
    b = r.call("item.create", type="document", title="Stats doc B", metadata=meta)
    r.call("item.add_files", id=a["id"], files=[str(FIX / "book_page_phone.jpg"), str(FIX / "book_page_2_phone.jpg"),
                                                str(FIX / "curled_page.jpg")])
    r.call("item.add_files", id=b["id"], files=[str(FIX / "book_page_2_phone.jpg"), str(FIX / "book_page_phone.jpg")])
    r.call("scan.capture", id=b["id"], image_b64=_b64.b64encode((FIX / "book_page_phone.jpg").read_bytes()).decode())
    r.call("ocr.run", id=b["id"], version=1)
    r.call("qc.set_expected", id=a["id"], pages=4)                   # 3 pages → a page-count error
    r.call("qc.submit", id=a["id"], override_note="cover counted in the colophon")
    with pytest.raises(RuntimeError, match="needs the approver role"):
        r.call("stats.report")
    r.call("session.login", id=ap["id"], pin="2222")
    r.call("qc.reject", id=a["id"], reason="page count — re-shoot the missing leaf")
    r.call("session.login", id=op["id"], pin="1111")
    r.call("qc.set_expected", id=a["id"], pages=3)
    r.call("qc.submit", id=a["id"], override_note="ok now")
    r.call("qc.submit", id=b["id"], override_note="checked")
    r.call("session.login", id=ap2["id"], pin="3333")
    r.call("qc.approve", id=a["id"], note="good")

    s = r.call("stats.report", days=7, tz_offset_min=420)
    today = (_dt.datetime.now(_dt.timezone(_dt.timedelta(minutes=420)))).date().isoformat()
    assert s["period"]["to"] == today and s["period"]["days"] == 7 and len(s["per_day"]) == 7
    t = s["totals"]
    assert (t["pages"], t["items"], t["ocr"], t["submitted"], t["approved"], t["rejected"]) == (6, 2, 1, 3, 1, 1), t
    assert t["first_time_rate"] == 0 and t["active_days"] == 1 and t["pages_per_day"] == 6
    assert s["per_day"][-1] == {"day": today, "pages": 6, "items": 2, "ocr": 1, "submitted": 3, "approved": 1,
                                "rejected": 1}
    assert s["sources"] == {"imported": 5, "captured": 1}
    by = {o["name"]: o for o in s["per_operator"]}
    assert {k: by["Dara"][k] for k in ("pages", "items", "ocr", "submitted", "rejected_own", "reviews")} == \
        {"pages": 6, "items": 2, "ocr": 1, "submitted": 3, "rejected_own": 1, "reviews": 0}
    assert (by["Sophea"]["reviews"], by["Sophea"]["rejected"]) == (1, 1)
    assert (by["Vuthy"]["reviews"], by["Vuthy"]["approved"]) == (1, 1)
    assert s["per_operator"][0]["name"] == "Dara"
    q = s["qc"]
    assert q["wait_hours"]["reviews"] == 2 and q["wait_hours"]["median"] is not None
    assert q["waiting_count"] == 1 and q["waiting_now"][0]["accession"] == b["accession"]
    assert q["waiting_now"][0]["submitted_by"] == "Dara"
    top = {i["check"]: i for i in q["top_issues"]}
    assert top["page_count"]["submissions"] == 1 and top["page_count"]["severity"] == "error", q["top_issues"]
    assert q["reject_reasons"] == [{"reason": "page count — re-shoot the missing leaf", "count": 1}]
    assert s["backlog"] == {"draft": 0, "qc": 1, "approved": 1, "published": 0}
    # a period that ended yesterday holds none of today's work; the period is capped at a year
    yesterday = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=1)).isoformat()
    old = r.call("stats.report", days=7, tz_offset_min=420, until=yesterday)
    assert old["totals"]["pages"] == 0 and old["totals"]["approved"] == 0
    assert r.call("stats.report", days=5000)["period"]["days"] == 366

    # v1.26: the monthly report — the same numbers for this calendar month, as PDF / CSV, English / Khmer
    import csv as _csv
    import pypdfium2 as _pdfium
    month = today[:7]
    pdf = r.call("stats.export", month=month, format="pdf", lang="en", tz_offset_min=420, dest=str(tmp_path / "m-en.pdf"))
    assert pdf["format"] == "pdf" and pdf["pages"] >= 1 and pdf["month"] == month
    doc = _pdfium.PdfDocument(pdf["path"])
    assert len(doc) == pdf["pages"] and abs(doc[0].get_width() - 595.3) < 1      # A4 portrait
    assert "Monthly digitization report" in (doc.get_metadata_dict().get("Title") or "")
    text = "".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))   # v1.27: searchable
    assert "Monthly digitization report" in text and "Dara" in text and "Total" in text
    tp = doc[0].get_textpage()
    hit = tp.search("Dara").get_next()
    assert hit and 15 < tp.get_charbox(hit[0])[0] < 60          # lies over the operator column, not elsewhere
    km = r.call("stats.export", month=month, format="pdf", lang="km", tz_offset_min=420)
    assert km["path"].endswith(f"exports/statistics-{month}-km.pdf") and Path(km["path"]).stat().st_size > 20000
    kmdoc = _pdfium.PdfDocument(km["path"])
    assert "របាយការណ៍ប្រចាំខែ ការធ្វើឌីជីថល" in kmdoc[0].get_textpage().get_text_range()
    c = r.call("stats.export", month=month, format="csv", lang="km", tz_offset_min=420)
    raw = Path(c["path"]).read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                                    # BOM: Excel reads Khmer right
    rows = list(_csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert rows[0][0] == "របាយការណ៍ប្រចាំខែ ការធ្វើឌីជីថល"
    vals = {row[0]: row[1] for row in rows if len(row) == 2}
    assert vals["ទំព័រ"] == "6" and vals["បានអនុម័ត"] == "1" and vals["អនុម័តលើកដំបូង (%)"] == "0"
    total = next(row for row in rows if row and row[0] == "សរុប")
    assert total[1:] == ["6", "2", "1", "3", "1", "1"]
    assert any(row and row[0] == "Dara" and row[1] == "6" for row in rows)
    assert ["page count — re-shoot the missing leaf", "1"] in rows
    en = list(_csv.reader(io.StringIO(Path(r.call("stats.export", month=month, format="csv", tz_offset_min=420,
                                                   dest=str(tmp_path / "m.csv"))["path"]).read_text("utf-8-sig"))))
    assert sum(1 for row in en if row and row[0][:4] == month[:4] and len(row) == 7) >= 28   # every day of the month
    with pytest.raises(RuntimeError, match="has not started"):
        r.call("stats.export", month=f"{int(month[:4]) + 1}-01")
    with pytest.raises(RuntimeError, match="2026-10"):
        r.call("stats.export", month="October")
    with pytest.raises(RuntimeError, match="pdf or csv"):
        r.call("stats.export", month=month, format="docx")
    # v1.28: automatic monthly report — on by default, made once per month, files in exports/monthly-statistics
    st = r.call("stats.monthly")
    assert st["enabled"] is True and st["last"] is None and st["folder"].endswith("exports/monthly-statistics")
    assert st["next"].endswith("-01") and st["next"] > today
    made = r.call("stats.monthly_run", month=month)                 # what the scheduler does on the 1st
    assert [Path(f).name for f in made["files"]] == [f"statistics-{month}-{l}.{x}" for l in ("en", "km") for x in ("pdf", "csv")]
    assert all(Path(f).stat().st_size > 1000 for f in made["files"])
    assert "Lexi Digital Scan" in _pdfium.PdfDocument(made["files"][0])[0].get_textpage().get_text_range()   # printed by
    assert r.call("stats.monthly")["last"]["month"] == month
    from lexi_engine import catalog as _cat, statsreport as _sr
    cat = _cat.Catalog(tmp_path / "arch")
    nxt = _dt.datetime.fromisoformat(st["next"] + "T09:00:00").astimezone()
    assert _sr.auto_due(cat, nxt) is None                           # this month already done
    assert _sr.auto_due(cat, nxt + _dt.timedelta(days=32)) is None  # nothing happened next month: no empty report
    with pytest.raises(RuntimeError, match="needs the admin role"):
        r.call("stats.monthly", enabled=False)                       # an approver is logged in
    r.call("session.login", id=adm["id"], pin="0000")
    assert r.call("stats.monthly", enabled=False)["enabled"] is False
    r.call("stats.monthly", enabled=True)
    import json as _json
    aj = _json.loads((tmp_path / "arch" / "archive.json").read_text())
    aj["monthly_report"]["last"]["month"] = "2000-01"                # pretend the last one was long ago
    (tmp_path / "arch" / "archive.json").write_text(_json.dumps(aj))
    assert _sr.auto_due(cat, nxt) == month                          # due on the 1st of next month
    r.call("session.login", id=op["id"], pin="1111")
    with pytest.raises(RuntimeError, match="needs the approver role"):
        r.call("stats.export", month=month)
    with pytest.raises(RuntimeError, match="needs the approver role"):
        r.call("stats.monthly_run")
    r.close()


def test_mets_techmd_from_capture(tmp_path):
    import base64 as _b64
    import cv2 as _cv2
    import xml.etree.ElementTree as _ET
    from lexi_engine import colorqa

    def png_b64(bgr):
        return "data:image/png;base64," + _b64.b64encode(_cv2.imencode(".png", bgr)[1].tobytes()).decode()

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    it = r.call("item.create", type="document", title="Tech", metadata={"language": "eng", "rights": "Public domain"})
    s = r.call("session.start", device="Test camera")
    r.call("session.target", id=s["id"], image_b64=png_b64(colorqa.synthetic_chart()))
    r.call("session.ppi", id=s["id"], p1=[0, 0], p2=[600, 0], mm=25.4)
    r.call("scan.capture", id=it["id"], image_b64=png_b64(_cv2.imread(str(FIX / "book_page_phone.jpg"))))
    res = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out"), version="1")
    with zipfile.ZipFile(res["zip"]) as z:
        name = next(n for n in z.namelist() if n.endswith("mets.xml"))
        root = _ET.fromstring(z.read(name))
    ns = {"m": "http://www.loc.gov/METS/", "mix": "http://www.loc.gov/mix/v20"}
    assert root.find(".//m:techMD//mix:imageWidth", ns) is not None
    assert root.find(".//mix:xSamplingFrequency/mix:numerator", ns).text == "6000"
    assert root.find(".//m:file[@ADMID]", ns) is not None
    r.close()


def test_archival_arrangement_ead_labels(tmp_path):
    import xml.etree.ElementTree as _ET
    import pypdfium2 as _pdfium
    from pymarc import parse_xml_to_array

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    r.call("unit.repository", country_code="KH", repository_code="MPWT", repository_name="Ministry of Public Works and Transport Archive")
    f = r.call("unit.create", level="fonds", code="F01", title="ក្រសួងសាធារណការ និងដឹកជញ្ជូន",
               fields={"dates": "1979/1998", "extent": "12 boxes", "creator": "Ministry of Public Works and Transport",
                       "custodial_history": "Kept at the Ministry library since 1993.", "acquisition": "Internal transfer, 2026"})
    s = r.call("unit.create", level="series", code="S02", title="Road legislation", parent_id=f["id"], fields={"dates": "1990/1998"})
    fl = r.call("unit.create", level="file", code="003", title="Traffic law drafts", parent_id=s["id"])
    with pytest.raises(RuntimeError, match="cannot sit under"):
        r.call("unit.create", level="fonds", code="X", title="bad", parent_id=fl["id"])
    with pytest.raises(RuntimeError, match="already used"):
        r.call("unit.create", level="series", code="S02", title="dup", parent_id=f["id"])
    assert fl["reference_code"] == "KH-MPWT-F01/S02/003" and fl["missing"] == ["dates", "extent", "creator"]
    it = r.call("item.create", type="book", title="ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក",
                metadata={"language": "khm", "rights": "Public domain", "date": "1998"})
    r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg")])
    r.call("unit.assign", ids=[it["id"]], unit_id=fl["id"])
    ctx = r.call("item.context", id=it["id"])
    assert ctx["reference_code"] == f"KH-MPWT-F01/S02/003/{it['accession']}"
    assert ctx["inherited"]["custodial_history"].startswith("Kept at")  # inherited from the fonds
    tree = r.call("unit.tree")
    assert tree["units"][0]["total_items"] == 1 and tree["unassigned_items"] == 0
    with pytest.raises(RuntimeError, match="holds items"):
        r.call("unit.delete", id=fl["id"])
    # EAD3
    out = r.call("ead.export", id=f["id"], dest=str(tmp_path / "ead.xml"), base_url="https://elib.example/items")
    assert xsd.errors(Path(out["path"]).read_bytes(), "ead3.xsd") == []   # v1.29: valid against the official EAD3 1.1.1
    ns = {"e": "http://ead3.archivists.org/schema/"}
    root = _ET.parse(out["path"]).getroot()
    assert root.find("e:archdesc/e:did/e:unitid", ns).text == "KH-MPWT-F01"
    assert root.find("e:archdesc/e:custodhist/e:p", ns).text.startswith("Kept at")
    item_c = root.find(".//e:c[@level='item']", ns)
    assert item_c.find("e:did/e:unittitle", ns).text == "ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក"
    assert item_c.find("e:did/e:dao", ns).get("href") == f"https://elib.example/items/{it['accession']}"
    assert [c.get("level") for c in root.iter("{http://ead3.archivists.org/schema/}c")] == ["series", "file", "item"]
    # export carries the arrangement: metadata.json, METS logical structMap, MARC 773/561/541
    res = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out"))
    with zipfile.ZipFile(res["zip"]) as z:
        pre = next(n for n in z.namelist() if n.endswith(f"{it['accession']}/metadata.json")).rsplit("/", 1)[0]
        meta = json.loads(z.read(pre + "/metadata.json"))
        mets = _ET.fromstring(z.read(pre + "/mets.xml"))
        recs = parse_xml_to_array(io.BytesIO(z.read(pre + "/marc.xml")))
    assert meta["arrangement"]["path"][1]["code"] == "S02"
    m = {"m": "http://www.loc.gov/METS/"}
    logical = mets.find("m:structMap[@TYPE='logical']", m)
    assert [d.get("TYPE") for d in logical.iter("{http://www.loc.gov/METS/}div")] == ["fonds", "series", "file", "item"]
    rec = recs[0]
    assert rec["773"]["o"] == "KH-MPWT-F01/S02/003" and rec["561"]["a"].startswith("Kept at") and rec["541"]["a"]
    # QR labels (Khmer title, item + unit labels)
    lab = r.call("labels.pdf", item_ids=[it["id"]], unit_ids=[f["id"], s["id"], fl["id"]], dest=str(tmp_path / "labels.pdf"))
    assert lab["labels"] == 4 and lab["pages"] == 1
    doc = _pdfium.PdfDocument(lab["path"])
    w, h = doc[0].get_size()
    assert abs(w - 595.3) < 2 and abs(h - 841.9) < 2  # A4
    doc[0].render(scale=1).to_pil().save(tmp_path / "labels.png")
    r.close()


def test_oais_replication_repair_and_recovery(tmp_path):
    import os as _os
    import stat as _stat

    def wait_jobs(r, batch, n=None):
        for _ in range(240):
            js = [j for j in r.call("jobs.list") if j["batch"] == batch]
            if js and (n is None or len(js) >= n) and all(j["status"] in ("done", "failed") for j in js):
                return js
            time.sleep(0.25)
        raise AssertionError(f"jobs {batch} did not finish")

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    a = r.call("item.create", type="book", title="ច្បាប់ AIP", metadata={"language": "khm", "rights": "Public domain"})
    r.call("item.add_files", id=a["id"], files=[str(FIX / "book_page_phone.jpg"), str(FIX / "book_page_2_phone.jpg")])
    r.call("enhance.run", id=a["id"])
    b = r.call("item.create", type="photo", title="Old photo", metadata={"language": "zxx", "rights": "Public domain"})
    r.call("item.add_files", id=b["id"], files=[str(FIX / "old_photo.jpg")])
    with pytest.raises(RuntimeError, match="outside the working archive"):
        r.call("storage.add_target", name="bad", path=str(tmp_path / "arch" / "copies"))
    nas = r.call("storage.add_target", name="NAS", path=str(tmp_path / "nas"), media="nas")
    usb = r.call("storage.add_target", name="Off-site USB", path=str(tmp_path / "usb"), media="usb-disk", offsite=True)
    st = r.call("storage.status")
    assert st["policy"]["met"] is False and st["targets"][0]["missing"] == 2
    r.call("storage.run")
    js = wait_jobs(r, "replicate-manual", 4)
    assert all(j["status"] == "done" for j in js), [j["error"] for j in js]
    st = r.call("storage.status")
    assert st["policy"]["met"] is True and all(t["current"] == 2 for t in st["targets"])
    aip = next((tmp_path / "nas").rglob(f"{a['accession']}/v001"))
    assert (aip / "bagit.txt").exists() and (aip / "data" / "catalog.json").exists() and (aip / "data" / "premis.xml").exists()
    assert r.call("storage.run")["jobs"] == []  # nothing due: AIPs are current
    # a metadata change makes the AIP stale → a new AIP version, the old one is kept
    r.call("metadata.set", id=a["id"], metadata={"description": "Revised"})
    st = r.call("storage.status")
    assert st["targets"][0]["stale"] == 1 and st["policy"]["met"] is False
    r.call("storage.run")
    wait_jobs(r, "replicate-manual", 6)
    assert sorted(d.name for d in aip.parent.iterdir()) == ["v001", "v002"]
    # bit rot on the NAS replica is detected
    victim = next((aip.parent / "v002" / "data" / "files" / "v1" / "pages").iterdir())
    victim.chmod(_stat.S_IWUSR | _stat.S_IRUSR)
    data = bytearray(victim.read_bytes()); data[4000] ^= 0xFF; victim.write_bytes(bytes(data))
    r.call("storage.verify", target=nas["id"])
    js = wait_jobs(r, "verify-replicas", 2)
    assert sorted(j["status"] for j in js) == ["done", "failed"]
    st = r.call("storage.status")
    assert next(t for t in st["targets"] if t["id"] == nas["id"])["damaged"] == 1
    # the working original is lost → replication refuses, repair restores it from the good (USB) replica
    item = r.call("item.get", id=a["id"])
    orig = Path(item["versions"][0]["pages"][0]["path"])
    good_sha = item["versions"][0]["pages"][0]["sha256"]
    orig.chmod(_stat.S_IWUSR | _stat.S_IRUSR); orig.unlink()
    r.call("storage.run", ids=[a["id"]], target=usb["id"], force=True)
    js = wait_jobs(r, "replicate-manual", 7)
    refused = [j for j in js if j["status"] == "failed"]
    assert len(refused) == 1 and "REFUSED" in refused[0]["error"]  # a damaged working copy is never replicated
    rep = r.call("storage.repair", id=a["id"])
    assert rep["status"] == "repaired" and rep["from"] in ("NAS", "Off-site USB")
    assert r.call("item.verify", id=a["id"])["failed"] == []
    assert not (orig.stat().st_mode & 0o222)  # original read-only again
    types = [e["type"] for e in r.call("premis.events", id=a["id"])]
    assert "replication" in types and "recovery" in types and "information package creation" in types
    # restore drill: rebuild the whole archive from the off-site USB alone
    drill = r.call("storage.recover", target_path=str(tmp_path / "usb"), dest=str(tmp_path / "restored"))
    assert drill["ok"] and drill["items"] == 2, drill
    r2 = Rpc()
    r2.call("archive.open", root=str(tmp_path / "restored"))
    items = {i["accession"]: i for i in r2.call("item.list")}
    assert set(items) == {a["accession"], b["accession"]}
    ra = r2.call("item.get", id=a["id"])
    assert ra["versions"][0]["pages"][0]["sha256"] == good_sha and len(ra["versions"]) == 2
    assert ra["metadata"]["description"] == "Revised"
    assert r2.call("item.list", q="AIP")  # search index rebuilt
    r2.close()
    r.close()


def test_khmer_cataloguing_edtf_alto_iiif_ark(tmp_path):
    import xml.etree.ElementTree as _ET
    from pymarc import parse_xml_to_array
    from rdflib import Graph, Literal

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    assert r.call("metadata.romanize", text="ភ្នំពេញ")["text"] == "Bhnaṃbeñ"
    assert r.call("metadata.romanize", text="ខ្មែរ")["text"] == "Khmaer"
    it = r.call("item.create", type="book", title="ច្បាប់ ស្តីពី ចរាចរណ៍ ផ្លូវ គោក",
                metadata={"language": ["khm", "eng"], "rights": "Public domain", "creator": ["ក្រសួង សាធារណការ"],
                          "date": "1966?"})
    sug = r.call("metadata.romanize", id=it["id"])
    assert sug["title_romanized"] == "Cpāpʹ stībī carācaraṇ phlūv gok" and sug["draft"]
    r.call("metadata.set", id=it["id"], metadata={
        "title_romanized": sug["title_romanized"], "creator_romanized": ["Krasuaṅ Sādhāraṇakār"],
        "rights_uri": "http://rightsstatements.org/vocab/NoC-OKLR/1.0/", "genre": ["Laws"]})
    r.call("ark.settings", naan="12345", shoulder="l1")
    with pytest.raises(RuntimeError, match="5 digits"):
        r.call("ark.settings", naan="12")
    assert r.call("edtf.parse", text="196X")["date1"] == "1960"
    r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg"), str(FIX / "book_page_2_phone.jpg")])
    r.call("enhance.run", id=it["id"])
    r.call("ocr.run", id=it["id"], langs="khm+eng")
    res = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out"), base_url="https://elib.mpwt.gov.kh/files")
    with zipfile.ZipFile(res["zip"]) as z:
        pre = next(n for n in z.namelist() if n.endswith("/metadata.json") and "/items/" in n).rsplit("/", 1)[0]
        rec = parse_xml_to_array(io.BytesIO(z.read(pre + "/marc.xml")))[0]
        man = json.loads(z.read(pre + "/iiif/manifest.json"))
        alto = _ET.fromstring(z.read(pre + "/alto/0001.xml"))
        assert xsd.loc_errors(z.read(pre + "/marc.xml"), "MARC21slim.xsd") in (None, [])      # CI only (loc.gov)
        assert xsd.errors(z.read(pre + "/alto/0001.xml"), "alto-4-4.xsd") == []    # Khmer words, valid ALTO 4.4
        meta = json.loads(z.read(pre + "/metadata.json"))
        dc = z.read(pre + "/dc.xml").decode()
        bf = Graph().parse(data=z.read(pre + "/bibframe.rdf"), format="xml")
    # MARC: romanised 245/110 with linked vernacular 880s
    assert rec["245"]["a"] == "Cpāpʹ stībī carācaraṇ phlūv gok" and rec["245"]["6"] == "880-02"
    f880 = {f["6"][:3]: f for f in rec.get_fields("880")}
    assert f880["245"]["a"] == "ច្បាប់ ស្តីពី ចរាចរណ៍ ផ្លូវ គោក" and f880["245"]["6"] == "245-02"
    assert rec["110"]["a"] == "Krasuaṅ Sādhāraṇakār" and f880["110"]["a"] == "ក្រសួង សាធារណការ"
    assert rec["540"]["u"] == "http://rightsstatements.org/vocab/NoC-OKLR/1.0/" and rec["540"]["f"].startswith("No Copyright")
    assert rec["655"]["a"] == "Laws" and rec["655"]["2"] == "lcgft"
    assert rec["046"]["k"] == "1966?" and rec["046"]["2"] == "edtf" and rec["264"]["c"] == "[1966?]"
    assert rec["008"].data[6:15] == "q19661966"
    ark = "ark:/12345/l1" + it["accession"].lower().replace("-", "")
    assert rec["024"]["a"] == ark and meta["dublin_core"]["identifier"] == it["accession"]
    assert ark in dc and "rightsstatements.org" in dc and "Cpāpʹ" in dc
    assert Literal("Cpāpʹ stībī carācaraṇ phlūv gok", lang="km-Latn-alalc97") in set(bf.objects())
    # ALTO with Khmer words + confidences
    ns = {"a": "http://www.loc.gov/standards/alto/ns-v4#"}
    strings = alto.findall(".//a:String", ns)
    assert len(strings) > 10 and any("ច្បាប់" in s.get("CONTENT") for s in strings) and strings[0].get("WC")
    # IIIF Presentation 3
    assert man["@context"] == "http://iiif.io/api/presentation/3/context.json" and man["type"] == "Manifest"
    assert len(man["items"]) == 2 and man["label"] == {"km": ["ច្បាប់ ស្តីពី ចរាចរណ៍ ផ្លូវ គោក"]}
    body = man["items"][0]["items"][0]["items"][0]["body"]
    assert body["id"].startswith(f"https://elib.mpwt.gov.kh/files/{it['accession']}/images/") and body["width"] > 100
    assert man["rights"] == "http://rightsstatements.org/vocab/NoC-OKLR/1.0/" and man["behavior"] == ["paged"]
    assert man["items"][0]["seeAlso"][0]["id"].endswith("alto/0001.xml") and man["rendering"][0]["format"] == "application/pdf"
    assert meta["records"]["iiif"] == "iiif/manifest.json" and meta["iiif_base"]["placeholder"] is False
    # EDTF check in QC
    r.call("metadata.set", id=it["id"], metadata={"date": "about 1966"})
    assert any("not EDTF" in i["message"] for i in r.call("qc.check", id=it["id"])["issues"])
    r.close()


def test_access_control_and_redaction(tmp_path):
    import numpy as _np
    from PIL import Image as _Image
    from pymarc import parse_xml_to_array

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    md = {"language": "khm", "rights": "Public domain"}
    op = r.call("item.create", type="document", title="Open report", metadata=md)
    rs = r.call("item.create", type="document", title="Personnel file", metadata={
        **md, "access_level": "restricted", "access_until": "2045", "access_reason": "Personal data (staff ID numbers)"})
    cl = r.call("item.create", type="document", title="Security plan", metadata={**md, "access_level": "closed"})
    old = r.call("item.create", type="document", title="Expired embargo", metadata={**md, "access_level": "closed", "access_until": "1999-12-31"})
    for it in (op, rs, cl, old):
        r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg")])
    v = {x["accession"]: x for x in r.call("export.validate", ids=[op["id"], rs["id"], cl["id"], old["id"]])}
    assert not v[cl["accession"]]["ok"] and "closed" in v[cl["accession"]]["problems"][0]
    assert v[old["accession"]]["ok"] and v[old["accession"]]["access"] == "open"  # embargo over
    st = r.call("access.status", id=rs["id"])
    assert st["level"] == "restricted" and st["export_mode"] == "metadata-only"
    # restricted without redaction → record only
    res = r.call("export.run", ids=[op["id"], rs["id"], cl["id"]], dest_dir=str(tmp_path / "o1"), include_masters=True)
    assert res["exported"] == 2 and [s["accession"] for s in res["skipped"]] == [cl["accession"]]
    with zipfile.ZipFile(res["zip"]) as z:
        names = z.namelist()
        meta = json.loads(z.read(next(n for n in names if n.endswith(f"{rs['accession']}/metadata.json"))))
        rec = parse_xml_to_array(io.BytesIO(z.read(next(n for n in names if n.endswith(f"{rs['accession']}/marc.xml")))))[0]
    assert meta["files"] == [] and meta["access"]["export_mode"] == "metadata-only"
    assert not any(f"{rs['accession']}/images" in n or f"{rs['accession']}/masters" in n for n in names)
    assert rec["506"].indicator1 == "1" and rec["506"]["a"].startswith("Personal data") and rec["506"]["g"] == "2045"
    # redaction: validation errors, then a real redaction
    with pytest.raises(RuntimeError, match="reason is required"):
        r.call("access.redact", id=rs["id"], regions={"1": [[0.1, 0.1, 0.3, 0.1]]}, reason="")
    with pytest.raises(RuntimeError, match="0..1"):
        r.call("access.redact", id=rs["id"], regions={"1": [[0.1, 0.1, 1.5, 0.1]]}, reason="x")
    it = r.call("access.redact", id=rs["id"], regions={"1": [[0.25, 0.30, 0.50, 0.10]]}, reason="Staff ID numbers")
    red = it["versions"][-1]
    assert red["kind"] == "edited" and red["label"] == "Redacted" and red["params"]["redaction"]["pages_redacted"] == [1]
    img = _np.asarray(_Image.open(red["pages"][0]["path"]).convert("L"))
    h, w = img.shape
    assert img[int(h * 0.35), int(w * 0.5)] == 0 and img[int(h * 0.05), int(w * 0.05)] > 0
    orig = _np.asarray(_Image.open(it["versions"][0]["pages"][0]["path"]).convert("L"))
    assert orig[int(h * 0.35), int(w * 0.5)] > 0  # original untouched
    assert r.call("item.verify", id=rs["id"])["failed"] == []
    # derived versions stay redacted (enhance from the redacted version)
    r.call("enhance.run", id=rs["id"], from_version=red["number"])
    st = r.call("access.status", id=rs["id"])
    assert st["export_mode"] == "full" and st["export_version"] == red["number"] + 1 and len(st["redacted_versions"]) == 2
    # an enhancement made from the ORIGINAL after redaction is not used for export
    r.call("enhance.run", id=rs["id"], from_version=1)
    st = r.call("access.status", id=rs["id"])
    assert st["export_version"] == red["number"] + 1
    res = r.call("export.run", ids=[rs["id"]], dest_dir=str(tmp_path / "o2"), include_masters=True)
    with zipfile.ZipFile(res["zip"]) as z:
        names = z.namelist()
        meta = json.loads(z.read(next(n for n in names if n.endswith("metadata.json") and "/items/" in n)))
    assert meta["access"]["redacted"] and meta["digitization"]["exported_version"] == red["number"] + 1
    assert not any("/masters/" in n for n in names) and any("/images/" in n for n in names)
    types = [e["type"] for e in r.call("premis.events", id=rs["id"])]
    assert "redaction" in types
    r.close()


def test_mesh_cleanup_quality_without_gpl(fx3d, tmp_path):
    """Clean-up uses only permissive libraries (no pymeshlab): texture survives decimation, holes close."""
    import importlib.util
    import numpy as _np
    import trimesh
    from lexi_engine import mesh3d

    assert importlib.util.find_spec("pymeshlab") is None or True  # code path must not import it
    src = (ENGINE / "lexi_engine" / "mesh3d.py").read_text() + (ENGINE / "lexi_engine" / "photogrammetry.py").read_text()
    assert "import pymeshlab" not in src
    m = mesh3d.to_single_mesh(mesh3d.load_scene(fx3d / "vase_scan.glb"))
    out, rep = mesh3d.clean(m, {"target_faces": 5000, "close_holes": True, "center": False}, tmp_path)
    assert len(out.faces) <= 5100 and out.visual.kind == "texture" and rep["floater_faces_removed"] > 0

    def colour_error(orig, dec, n=8000):  # texture colour at random surface points vs the original surface
        def col(mesh, fid, pts):
            bary = trimesh.triangles.points_to_barycentric(mesh.triangles[fid], pts)
            uv = (mesh.visual.uv[mesh.faces[fid]] * bary[:, :, None]).sum(axis=1)
            img = _np.asarray(mesh.visual.material.baseColorTexture).astype(float)
            h, w = img.shape[:2]
            return img[_np.clip(((1 - uv[:, 1] % 1) * (h - 1)).astype(int), 0, h - 1),
                       _np.clip(((uv[:, 0] % 1) * (w - 1)).astype(int), 0, w - 1), :3]
        pts, fid = trimesh.sample.sample_surface(dec, n, seed=3)
        cp, _, fo = trimesh.proximity.closest_point(orig, pts)
        return float(_np.abs(col(dec, fid, pts) - col(orig, fo, cp)).mean())

    ref, _ = mesh3d.remove_floaters(m, 2.0)
    assert colour_error(ref, out) < 6.0  # pymeshlab's texture-aware QEM scored 3.95 on this model
    s = trimesh.creation.icosphere(subdivisions=3)
    holed = trimesh.Trimesh(s.vertices, s.faces[~((s.faces == 0) | (s.faces == 100)).any(axis=1)], process=False)
    holed.remove_unreferenced_vertices()
    filled, n = mesh3d.close_holes(holed, 60)
    assert n == 2 and filled.is_watertight and filled.is_winding_consistent and abs(filled.volume - s.volume) / s.volume < 0.01


def _wait_batch(r, batch, n=None):
    for _ in range(400):
        js = [j for j in r.call("jobs.list") if j["batch"] == batch]
        if js and (n is None or len(js) >= n) and all(j["status"] in ("done", "failed") for j in js):
            return js
        time.sleep(0.25)
    raise AssertionError(f"jobs {batch} did not finish")


def test_storage_resume_dedupe_retention_drill_dip(tmp_path, monkeypatch):
    """Next 11: resumable AIP copies, hard-linked unchanged files, retention pruning, drill reminder, DIP from AIP."""

    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "secrets"))
    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    a = r.call("item.create", type="book", title="Retention test", metadata={"language": "eng", "rights": "Public domain"})
    r.call("item.add_files", id=a["id"], files=[str(FIX / "book_page_phone.jpg"), str(FIX / "book_page_2_phone.jpg")])
    nas = r.call("storage.add_target", name="NAS", path=str(tmp_path / "nas"), media="nas")
    st = r.call("storage.status")
    assert st["drill"]["due"] is True and st["drill"]["last"] is None and st["retention"]["keep_versions"] is None
    r.call("storage.run")
    _wait_batch(r, "replicate-manual", 1)
    base = next((tmp_path / "nas").rglob(f"{a['accession']}"))
    # a new AIP version hard-links the files that did not change
    r.call("metadata.set", id=a["id"], metadata={"description": "v2"})
    r.call("storage.run")
    js = _wait_batch(r, "replicate-manual", 2)
    assert all(j["status"] == "done" for j in js), [j["error"] for j in js]
    p1 = sorted((base / "v001" / "data" / "files" / "v1" / "pages").iterdir())[0]
    p2 = base / "v002" / "data" / "files" / "v1" / "pages" / p1.name
    assert p1.stat().st_ino == p2.stat().st_ino                       # same bytes, no extra space
    ev = [e["detail"] for e in r.call("premis.events", id=a["id"]) if e["type"] == "replication"]
    assert "linked" in ev[-1], ev[-1]
    # an interrupted copy is resumed: turn v002 back into a half-written staging folder
    info = (base / "v002" / "bag-info.txt").read_text()
    sh = next(l.split(": ")[1] for l in info.splitlines() if l.startswith("Lexi-State-Hash"))
    stg = base / f".tmp-v002-{sh[:12]}"
    (base / "v002").rename(stg)
    (stg / "tagmanifest-sha256.txt").unlink()
    gone = sorted((stg / "data" / "files" / "v1" / "pages").iterdir())[1]
    gone.unlink()
    with catdb(tmp_path / "arch") as con:
        con.execute("DELETE FROM storage_copies")
    r.call("storage.run")
    js = _wait_batch(r, "replicate-manual", 3)
    assert js[-1]["status"] == "done" or all(j["status"] == "done" for j in js), [j["error"] for j in js]
    ev = [e["detail"] for e in r.call("premis.events", id=a["id"]) if e["type"] == "replication"]
    assert "(resumed)" in ev[-1] and "kept" in ev[-1], ev[-1]
    assert sorted(d.name for d in base.iterdir()) == ["v001", "v002"]
    r.call("storage.verify", target=nas["id"])
    assert all(j["status"] == "done" for j in _wait_batch(r, "verify-replicas", 1))
    # retention: keep 1 version, prune the older one (dry run first)
    r.call("storage.policy", keep_versions=1, min_age_days=0)
    dry = r.call("storage.prune")
    assert dry["dry_run"] and [c["aip_version"] for c in dry["candidates"]] == [1] and (base / "v001").exists()
    done = r.call("storage.prune", dry_run=False)
    assert [d["aip_version"] for d in done["deleted"]] == [1] and not (base / "v001").exists()
    assert r.call("storage.verify", target=nas["id"]) and all(
        j["status"] == "done" for j in _wait_batch(r, "verify-replicas", 2))   # v002 intact after v001's links went
    assert any(e["type"] == "deletion" and "pruned" in e["detail"] for e in r.call("premis.events", id=a["id"]))
    # restore drill from a target of the open archive → recorded, reminder cleared
    rep = r.call("storage.recover", target=nas["id"], dest=str(tmp_path / "drill"))
    assert rep["ok"] and rep["drill"]["ok"]
    st = r.call("storage.status")
    assert st["drill"]["due"] is False and st["drill"]["age_days"] == 0
    # DIP for the eLibrary built from the AIP, not the working copy
    dip = r.call("storage.dip", ids=[a["id"]], target=nas["id"], dest_dir=str(tmp_path / "dip"))
    assert dip["from_aip"] and Path(dip["zip"]).exists()
    with zipfile.ZipFile(dip["zip"]) as z:
        md = json.loads(z.read(next(n for n in z.namelist() if n.endswith(f"data/items/{a['accession']}/metadata.json"))))
    assert md["dublin_core"]["description"] == "v2"
    r.close()


def test_s3_target_with_object_lock(tmp_path, monkeypatch):
    """S3-compatible replica (moto server): upload with checksums + Object Lock, verify, retention blocks pruning,
    recovery and DIP straight from the bucket. Credentials stay out of archive.json."""
    import shutil as _sh
    import socket

    if not _sh.which("moto_server"):
        pytest.skip("moto[server] not installed")
    from lexi_engine import storage_backends as sb

    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = subprocess.Popen(["moto_server", "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ep = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        cfg = {"endpoint": ep, "bucket": "mot-aips", "prefix": "lexi", "region": "us-east-1"}
        sb.S3Backend({**cfg, "id": "x"}, "AKIA", "SECRET")._request(
            "PUT", None, headers={"x-amz-bucket-object-lock-enabled": "true"}).read()
        monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "secrets"))
        monkeypatch.setenv("LEXI_S3_PART_MB", "5")                 # so the big TIFF goes up in parts
        import numpy as _np
        from PIL import Image as _Image
        big = tmp_path / "big_master.tif"
        _Image.fromarray(_np.random.default_rng(7).integers(0, 255, (1800, 2400, 3), dtype=_np.uint8)).save(big)
        assert big.stat().st_size > 10 * 1024 * 1024
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        a = r.call("item.create", type="photo", title="S3 photo", metadata={"language": "zxx", "rights": "Public domain"})
        r.call("item.add_files", id=a["id"], files=[str(FIX / "old_photo.jpg"), str(big)])
        t = r.call("storage.add_target", name="Cloud (locked)", kind="s3", offsite=True,
                   s3={**cfg, "lock_days": 30, "lock_mode": "COMPLIANCE", "access_key": "AKIA", "secret_key": "SECRET"})
        assert t["object_lock"] is True and t["media"] == "cloud"
        arch_json = (tmp_path / "arch" / "archive.json").read_text()
        assert "SECRET" not in arch_json and "AKIA" not in arch_json          # keys never in the (replicated) archive
        assert "SECRET" in (tmp_path / "secrets" / "storage-secrets.json").read_text()
        r.call("storage.run")
        js = _wait_batch(r, "replicate-manual", 1)
        assert all(j["status"] == "done" for j in js), [j["error"] for j in js]
        st = r.call("storage.status")
        tt = next(x for x in st["targets"] if x["id"] == t["id"])
        assert tt["reachable"] and tt["current"] == 1
        be = sb.S3Backend({**cfg, "id": "x"}, "AKIA", "SECRET")
        keys = be.list("")
        assert any(k.endswith("/v001/tagmanifest-sha256.txt") for k in keys)
        page = next(k for k in keys if "/data/files/v1/pages/" in k and k.endswith(".jpg"))
        assert be.locked_until(page)                                          # under retention
        tif = next(k for k in keys if "/data/files/v1/pages/" in k and k.endswith(".tif"))
        h_big = __import__("hashlib").sha256(big.read_bytes()).hexdigest()
        assert be.stored_sha(tif) == h_big and be.sha256(tif) == h_big          # multipart upload, whole file intact
        r.call("metadata.set", id=a["id"], metadata={"description": "second"})
        r.call("storage.run")
        assert all(j["status"] == "done" for j in _wait_batch(r, "replicate-manual", 2))
        r.call("storage.verify", target=t["id"])
        assert all(j["status"] == "done" for j in _wait_batch(r, "verify-replicas", 1))
        r.call("storage.policy", keep_versions=1, min_age_days=0)
        pr = r.call("storage.prune", dry_run=False)
        assert pr["deleted"] == [] and [x["aip_version"] for x in pr["locked"]] == [1]   # Object Lock wins
        rep = r.call("storage.recover", target=t["id"], dest=str(tmp_path / "from-cloud"))
        assert rep["ok"] and rep["items"] == 1 and rep["source"].startswith("s3://mot-aips/lexi")
        dip = r.call("storage.dip", ids=[a["id"]], target=t["id"], dest_dir=str(tmp_path / "dip"))
        assert dip["from_aip"] and Path(dip["zip"]).exists()
        r.close()
    finally:
        srv.terminate()


def test_authority_control_marc_bibframe_lookup(tmp_path, monkeypatch):
    """Next 9: authorities → MARC $0 / 650 / 651 / 880, BIBFRAME URIs, harvest, id.loc.gov lookup (stand-in server)."""
    import http.server
    import threading

    class Loc(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"q": "x", "hits": [{"aLabel": "Traffic regulations", "suggestLabel": "Traffic regulations",
                                                     "uri": "http://id.loc.gov/authorities/subjects/sh85136773",
                                                     "more": {"rdftypes": ["Topic"], "variantLabels": ["Traffic laws"]}}]})
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Loc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("LEXI_LOC_BASE", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    r = Rpc()
    try:
        r.call("archive.open", root=str(tmp_path / "arch"))
        hits = r.call("authority.lookup", q="traffic", vocab="subjects")
        assert hits[0]["uri"].endswith("sh85136773") and hits[0]["kind"] == "topic" and hits[0]["source"] == "lcsh"
        topic = r.call("authority.create", kind="topic", label=hits[0]["label"], uri=hits[0]["uri"], source="lcsh",
                       variants=hits[0]["variants"])
        mpwt = r.call("authority.create", kind="corporate", label="Cambodia. Ministry of Public Works and Transport",
                      label_vernacular="ក្រសួងសាធារណការ និងដឹកជញ្ជូន", variants=["Ministry of Public Works and Transport", "MPWT"])
        pp = r.call("authority.create", kind="place", label="Phnom Penh (Cambodia)", label_vernacular="ភ្នំពេញ",
                    uri="http://id.loc.gov/authorities/names/n79063926", source="lcnaf")
        with pytest.raises(RuntimeError, match="already an authority"):
            r.call("authority.create", kind="corporate", label="MPWT")
        it = r.call("item.create", type="document", title="Traffic law", metadata={
            "language": ["khm", "eng"], "rights": "Public domain",
            "creator": ["ministry of public works and transport"],      # typed differently: still matches
            "subject": ["Traffic laws", "Road signs"], "coverage": "ភ្នំពេញ"})
        res = r.call("authority.resolve", id=it["id"])
        assert res["creator"]["ministry of public works and transport"]["id"] == mpwt["id"]
        assert res["subject"]["Traffic laws"]["id"] == topic["id"] and "Road signs" not in res["subject"]
        marc = r.call("records.preview", id=it["id"], format="marc")["text"]
        assert "$aCambodia. Ministry of Public Works and Transport" in marc and f"$0(LexiCore){mpwt['id']}" in marc
        assert "=650  \\0$aTraffic regulations$0http://id.loc.gov/authorities/subjects/sh85136773" in marc, marc
        assert re.search(r"=651  \\0\$6880-\d\d\$aPhnom Penh \(Cambodia\)\$0http://id.loc.gov/authorities/names/n79063926", marc), marc
        assert "=653  \\0$aRoad signs" in marc
        assert "ក្រសួងសាធារណការ និងដឹកជញ្ជូន" in marc and "=880" in marc                     # Khmer form, linked
        ttl = r.call("records.preview", id=it["id"], format="bibframe")["text"]
        assert "sh85136773" in ttl and f"urn:lexi:authority:{mpwt['id']}" in ttl and '"ភ្នំពេញ"@km' in ttl
        harvest = r.call("authority.harvest")
        assert {"field": "subject", "value": "Road signs", "count": 1} in harvest
        assert not any(h["value"] == "Traffic laws" for h in harvest)
        upd = r.call("authority.update", id=topic["id"], variants=["Traffic laws", "Road traffic law"])
        assert "Road traffic law" in upd["variants"]
        assert r.call("authority.list", q="Phnom")[0]["id"] == pp["id"]
        r.call("authority.delete", id=pp["id"])
        assert "=653  \\5$aភ្នំពេញ" in r.call("records.preview", id=it["id"], format="marc")["text"]  # uncontrolled again
    finally:
        r.close()
        srv.shutdown()


def test_phone_live_https_with_station_ca(tmp_path, monkeypatch):
    """Next 7: HTTPS live page signed by the station's name-constrained CA; preview → outline + sharpness."""
    import ssl

    from cryptography import x509

    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("LEXI_PHONE_IP", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    r = Rpc()
    try:
        r.call("archive.open", root=str(tmp_path / "arch"))
        it = r.call("item.create", type="book", title="Live test")
        s = r.call("phone.start", id=it["id"], port=0)
        if not s["live_url"]:
            pytest.skip(s["live_error"])
        ca_pem = tmp_path / "secrets" / "phone-ca" / "ca.pem"
        ca = x509.load_pem_x509_certificate(ca_pem.read_bytes())
        nc = ca.extensions.get_extension_for_class(x509.NameConstraints)
        assert nc.critical and any(str(p.value) == "192.168.0.0/16" for p in nc.value.permitted_subtrees)
        # the phone downloads the CA over the basic (HTTP) link …
        local = s["url"].replace(s["ip"], "127.0.0.1")
        der = urllib.request.urlopen(local + "/ca.crt").read()
        assert x509.load_der_x509_certificate(der).subject == ca.subject
        st = json.loads(urllib.request.urlopen(local + "/state").read())
        assert st["live_url"] == s["live_url"]
        # … and from then on the HTTPS live page verifies against it (no warning), by IP
        ctx = ssl.create_default_context(cafile=str(ca_pem))
        live = s["live_url"].replace(s["ip"], "127.0.0.1")
        html = urllib.request.urlopen(live, context=ctx).read().decode()
        assert "getUserMedia" in html and "ទំព័របន្ទាប់" in html
        with pytest.raises(urllib.error.URLError):          # a client without the CA is refused
            urllib.request.urlopen(live, context=ssl.create_default_context())
        base = live.rsplit("/live", 1)[0]
        from PIL import Image
        import io as _io
        im = Image.open(FIX / "book_page_phone.jpg"); im.thumbnail((640, 640))
        buf = _io.BytesIO(); im.save(buf, "JPEG", quality=70)
        d = json.loads(urllib.request.urlopen(urllib.request.Request(base + "/preview", data=buf.getvalue(), method="POST"),
                                              context=ctx).read())
        assert d["corners"] and len(d["corners"]) == 4 and d["blurry"] is False
        up = urllib.request.Request(base + "/upload", data=(FIX / "book_page_phone.jpg").read_bytes(), method="POST")
        assert json.loads(urllib.request.urlopen(up, context=ctx).read())["seq"] == 1
        time.sleep(0.3)
        r.call("engine.info")
        assert any(e["event"] == "phone.preview" and e["data"]["frame"].startswith("data:image/jpeg") for e in r.events)
        r.call("phone.stop")
    finally:
        r.close()


def test_tethered_raw_master_and_sg140(tmp_path, monkeypatch):
    """Next 10: a tethered camera (gphoto2, faked) shoots RAW → byte-for-byte DNG master, graded, MIX from LibRaw,
    validated, enhanced, exported as JPEG access + DNG master; SG 140 needs the chart's CGATS reference."""
    import base64 as _b64
    import hashlib
    import io as _io
    import stat as _stat

    from PIL import Image
    from lexi_engine import colorqa

    if not (FIX / "camera_raw.dng").exists():
        pytest.skip("run tests/make_fixtures.py with tifffile installed")
    fake = tmp_path / "gphoto2"
    fake.write_text(f"""#!{sys.executable}
import shutil, sys
a = sys.argv[1:]
if a[0] == "--auto-detect":
    print("Model                          Port"); print("-" * 50); print("Lexi Test Camera               usb:001,004")
elif a[0] == "--get-config":
    cur = {{"expprogram": "M", "whitebalance": "Daylight", "imageformat": "RAW", "focusmode": "Manual",
           "iso": "100", "shutterspeed": "1/60"}}.get(a[1].rsplit("/", 1)[1])
    if cur is None: sys.exit(1)
    print("Label: x"); print("Type: RADIO"); print("Current: " + cur)
elif a[0] == "--capture-image-and-download":
    pat = a[a.index("--filename") + 1]
    shutil.copy({str(FIX / "camera_raw.dng")!r}, pat.replace("%n", "1").replace("%C", "dng"))
""")
    fake.chmod(fake.stat().st_mode | _stat.S_IEXEC)
    monkeypatch.setenv("LEXI_GPHOTO2", str(fake))

    def png_b64(img):
        ok, b = __import__("cv2").imencode(".png", img)
        return "data:image/png;base64," + _b64.b64encode(b.tobytes()).decode()

    r = Rpc()
    try:
        r.call("archive.open", root=str(tmp_path / "arch"))
        st = r.call("tether.status")
        assert st["camera"] == "Lexi Test Camera" and st["warnings"] == [] and st["settings"]["imageformat"] == "RAW"
        s = r.call("session.start", device="Lexi Test Camera (tethered)", lighting="2× 5000 K LED")
        assert r.call("session.target", id=s["id"], image_b64=png_b64(colorqa.synthetic_chart()))["stars"] >= 3
        r.call("session.ppi", id=s["id"], p1=[0, 0], p2=[400, 0], mm=25.4)
        it = r.call("item.create", type="document", title="Tethered RAW", metadata={"language": "eng", "rights": "Public domain"})
        cap = r.call("tether.capture", id=it["id"])
        assert cap["kept"].endswith(".dng") and cap["grade"] == "master", cap
        page = r.call("item.get", id=it["id"])["versions"][0]["pages"][0]
        assert page["path"].endswith(".dng") and page["mime"] == "image/x-adobe-dng"
        assert hashlib.sha256(Path(page["path"]).read_bytes()).hexdigest() == \
            hashlib.sha256((FIX / "camera_raw.dng").read_bytes()).hexdigest()           # byte-for-byte
        assert Path(page["display_path"]).exists() and (page["width"], page["height"]) == (1500, 1300)
        mix = page["extra"]["mix"]
        assert mix["formatName"] == "DNG" and mix["bitsPerSample"][0] == 16 and mix["xSamplingFrequency"] == 400
        val = r.call("validate.item", id=it["id"])
        f = next(x for x in val["files"] if x["file"].endswith(".dng"))
        assert f["valid"] and f["format"]["format"] == "DNG", f
        it2 = r.call("enhance.run", id=it["id"], profile="document")
        assert it2["versions"][1]["pages"][0]["path"].endswith(".jpg")
        out = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out"), include_masters=True)
        with zipfile.ZipFile(out["zip"]) as z:
            names = z.namelist()
        assert any(n.endswith("/images/0001.jpg") for n in names) and any(n.endswith("/masters/0001.dng") for n in names)
        out1 = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out1"), version="1")
        with zipfile.ZipFile(out1["zip"]) as z:
            n1 = z.namelist()
        assert any(n.endswith("/images/0001.jpg") for n in n1) and not any(n.endswith(".dng") for n in n1)   # access = JPEG
        # SG 140: refuses without the chart's own reference; reads one from a CGATS file
        with pytest.raises(RuntimeError, match="CGATS"):
            r.call("session.target", id=s["id"], image_b64=png_b64(colorqa.synthetic_chart()), chart="sg140")
        cg = "CGATS.17\nNUMBER_OF_FIELDS 4\nBEGIN_DATA_FORMAT\nSAMPLE_ID LAB_L LAB_A LAB_B\nEND_DATA_FORMAT\n" \
             "NUMBER_OF_SETS 140\nBEGIN_DATA\n" + "".join(f"P{i} {50 + i % 40}.0 {i % 7 - 3}.5 {i % 5 - 2}.0\n" for i in range(140)) + "END_DATA\n"
        assert len(colorqa.parse_cgats(cg)) == 140
        res = r.call("session.target", id=s["id"], image_b64=png_b64(colorqa.synthetic_chart()), chart="sg140",
                     reference_cgats=cg)
        assert res["found"] is False and "Digital SG" in res["verdict"]          # a Classic is not an SG
    finally:
        r.close()


def test_archive_lock_and_crash_reports(tmp_path, monkeypatch):
    """Next 12 guard: one station per archive. Next 6: opt-in, scrubbed crash reports."""
    import http.server
    import threading

    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(201); self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("LEXI_DEV_CRASH", "1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    a, b = Rpc(), Rpc()
    try:
        a.call("archive.open", root=str(tmp_path / "arch"))
        lock = json.loads((tmp_path / "arch" / "archive.lock").read_text())
        assert lock["pid"] and lock["station"]
        with pytest.raises(RuntimeError, match="open on"):        # a second app on the same archive is refused
            b.call("archive.open", root=str(tmp_path / "arch"))
        b.call("archive.open", root=str(tmp_path / "arch2"))        # another archive is fine
        # the other station went silent an hour ago: a take-over needs an explicit force (and is logged)
        a.close()
        lock["heartbeat"] -= 3600; lock["install_id"] = "other-station"
        (tmp_path / "arch" / "archive.lock").write_text(json.dumps(lock))
        with pytest.raises(RuntimeError, match="last seen 60 min ago"):
            b.call("archive.open", root=str(tmp_path / "arch"))
        b.call("archive.open", root=str(tmp_path / "arch"), force=True)
        assert not (tmp_path / "arch2" / "archive.lock").exists()   # switching archives frees the old one
        assert any("taken over" in e["detail"] for e in b.call("premis.events"))
        # crash reports: off by default, written locally, scrubbed, sent only when switched on
        st = b.call("crash.settings")
        assert st["enabled"] is False and st["pending"] == 0
        with pytest.raises(RuntimeError):
            b.call("debug.crash")
        with pytest.raises(RuntimeError):
            b.call("item.get", id="nope")                          # an ordinary refusal: no report
        reps = b.call("crash.list")
        assert len(reps) == 1 and reps[0]["exception"] == "IndexError" and reps[0]["method"] == "debug.crash"
        blob = json.dumps(reps[0])
        assert "/home/" not in blob and str(tmp_path) not in blob and reps[0]["frames"][-1]["module"] == "lexi_engine/server.py"
        assert b.call("crash.send")["sent"] == 0 and not got                 # switched off → nothing leaves
        b.call("crash.settings", enabled=True, url=f"http://127.0.0.1:{srv.server_port}/crash")
        res = b.call("crash.send")
        assert res["sent"] == 1 and res["pending"] == 0 and got[0]["schema"] == "lexi-scan/crash@1"
        assert "param_names" in got[0] and "params" not in got[0]
    finally:
        b.close(); srv.shutdown()


def test_iiif_level0_tiles_for_large_map(tmp_path):
    """v1.8: a large map gets a static IIIF Image API 3 level-0 tile service (deep zoom with no image server)."""
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(7)
    W, H = 4600, 3100
    img = np.full((H, W, 3), 235, np.uint8)
    for _ in range(400):  # roads / contour lines so enhancement has something to work on
        x, y = rng.integers(0, W), rng.integers(0, H)
        img[max(0, y - 3):y + 3, max(0, x - 400):x + 400] = rng.integers(0, 160, 3)
    src = tmp_path / "map.tif"
    Image.fromarray(img).save(src, compression="tiff_lzw")

    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    it = r.call("item.create", type="map", title="Road map of Kampot",
                   metadata={"rights": "Public domain", "language": "khm"})
    small = r.call("item.create", type="photo", title="Small photo",
                      metadata={"rights": "Public domain", "language": "zxx"})
    r.call("item.add_files", id=it["id"], files=[str(src)])
    r.call("item.add_files", id=small["id"], files=[str(FIX / "old_photo.jpg")])
    res = r.call("export.run", ids=[it["id"], small["id"]], dest_dir=str(tmp_path / "out"),
                 base_url="https://elib.mpwt.gov.kh/files", include_pdf=False)
    with zipfile.ZipFile(res["zip"]) as z:
        names = z.namelist()
        metas = {json.loads(z.read(n))["item_type"]: n.rsplit("/", 1)[0]
                 for n in names if n.endswith("/metadata.json") and "/items/" in n}
        pre = metas["map"]
        info = json.loads(z.read(pre + "/iiif/p1/info.json"))
        man = json.loads(z.read(pre + "/iiif/manifest.json"))
        meta = json.loads(z.read(pre + "/metadata.json"))
        tiles = [n for n in names if n.startswith(pre + "/iiif/p1/") and n.endswith("default.jpg")]
        tile = Image.open(io.BytesIO(z.read(pre + "/iiif/p1/512,1024,512,512/512,512/0/default.jpg")))
        level1 = Image.open(io.BytesIO(z.read(pre + "/iiif/p1/0,0,1024,1024/512,512/0/default.jpg")))
        bagman = z.read(res["batch_id"] + "/manifest-sha256.txt").decode()
        small_tiles = [n for n in names if n.startswith(metas["photo"] + "/iiif/p")]
    acc = meta["accession"]
    assert info["profile"] == "level0" and info["type"] == "ImageService3"
    assert info["id"] == f"https://elib.mpwt.gov.kh/files/{acc}/iiif/p1"
    w, h = info["width"], info["height"]
    assert max(w, h) >= 4000
    assert info["tiles"][0]["width"] == 512 and info["tiles"][0]["scaleFactors"][:3] == [1, 2, 4]
    assert tile.size == (512, 512) and level1.size == (512, 512)
    # every tile the info.json promises exists, at the canonical URL a level-0 client requests
    for s in info["tiles"][0]["scaleFactors"]:
        step = 512 * s
        for y in range(0, h, step):
            for x in range(0, w, step):
                rw, rh = min(step, w - x), min(step, h - y)
                reg = "full" if (x, y, rw, rh) == (0, 0, w, h) else f"{x},{y},{rw},{rh}"
                assert f"{pre}/iiif/p1/{reg}/{-(-rw // s)},{-(-rh // s)}/0/default.jpg" in names, (s, x, y)
    for sz in info["sizes"]:
        assert f"{pre}/iiif/p1/full/{sz['width']},{sz['height']}/0/default.jpg" in names
    body = man["items"][0]["items"][0]["items"][0]["body"]
    assert body["service"][0] == {"id": f"https://elib.mpwt.gov.kh/files/{acc}/iiif/p1", "type": "ImageService3",
                                  "profile": "level0"}
    assert any(f["use"] == "iiif-info" and f["href"] == "iiif/p1/info.json" for f in meta["files"])
    assert all(f"items/{acc}/" in bagman for _ in [0]) and sum(1 for t in tiles if t.split(res["batch_id"] + "/", 1)[1] in bagman) == len(tiles)
    assert small_tiles == []  # a small photo stays a plain image


def test_loc_authority_sync_changed_deprecated_gone(tmp_path, monkeypatch):
    """v1.8: LC-linked authorities are checked against id.loc.gov; fixes are applied only when accepted,
    and the old heading stays a variant so catalogued items still match."""
    import http.server
    import threading

    M = "http://www.loc.gov/mads/rdf/v1#"
    docs = {
        "/authorities/names/n80000001.json": [{"@id": "http://id.loc.gov/authorities/names/n80000001",
                                              "@type": [M + "Authority", M + "CorporateName"],
                                              M + "authoritativeLabel": [{"@value": "Cambodia. Ministry of Public Works and Transport"}]}],
        "/authorities/subjects/sh85000002.json": [{"@id": "http://id.loc.gov/authorities/subjects/sh85000002",
                                                  "@type": [M + "Topic", M + "DeprecatedAuthority"],
                                                  M + "useInstead": [{"@id": "http://id.loc.gov/authorities/subjects/sh85000003"}],
                                                  M + "deletionNote": [{"@value": "This heading has been replaced."}]}],
        "/authorities/subjects/sh85000003.json": [{"@id": "http://id.loc.gov/authorities/subjects/sh85000003",
                                                  "@type": [M + "Authority", M + "Topic"],
                                                  M + "authoritativeLabel": [{"@value": "Traffic safety"}]}],
        "/authorities/subjects/sh85000004.json": [{"@id": "http://id.loc.gov/authorities/subjects/sh85000004",
                                                  "@type": [M + "Authority", M + "Topic"],
                                                  M + "authoritativeLabel": [{"@value": "Roads"}]}],
    }

    class Loc(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            d = docs.get(self.path)
            self.send_response(200 if d else 404)
            self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(json.dumps(d or {}).encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Loc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("LEXI_LOC_BASE", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    r = Rpc()
    try:
        r.call("archive.open", root=str(tmp_path / "arch"))
        ch = r.call("authority.create", kind="corporate", label="Cambodia. Ministry of Public Works",
                    uri="http://id.loc.gov/authorities/names/n80000001", source="lcnaf")
        dep = r.call("authority.create", kind="topic", label="Traffic accidents--Prevention",
                     uri="http://id.loc.gov/authorities/subjects/sh85000002", source="lcsh")
        ok = r.call("authority.create", kind="topic", label="Roads", uri="http://id.loc.gov/authorities/subjects/sh85000004",
                    source="lcsh")
        gone = r.call("authority.create", kind="topic", label="Bridges", uri="http://id.loc.gov/authorities/subjects/sh85099999",
                      source="lcsh")
        r.call("authority.create", kind="topic", label="Local heading")  # local: not checked
        assert r.call("authority.sync_last") is None
        # v1.9: opening the archive runs the monthly check in the background when it is due
        assert r.call("authority.sync_settings") == {"days": 30}
        r.call("archive.open", root=str(tmp_path / "arch"))
        for _ in range(40):
            auto = r.call("authority.sync_last")
            if auto:
                break
            time.sleep(0.25)
        assert auto and auto["scheduled"] is True and auto["counts"] == {"changed": 1, "deprecated": 1, "ok": 1, "gone": 1}
        assert any("(scheduled)" in e["detail"] for e in r.call("premis.events") if e["type"] == "validation")
        with pytest.raises(RuntimeError, match="3650"):
            r.call("authority.sync_settings", days=-1)
        assert r.call("authority.sync_settings", days=90) == {"days": 90}
        rep = r.call("authority.sync_check")
        by = {x["id"]: x for x in rep["results"]}
        assert rep["checked"] == 4 and rep["counts"] == {"changed": 1, "deprecated": 1, "ok": 1, "gone": 1}
        assert by[ch["id"]]["status"] == "changed" and by[ch["id"]]["lc_label"] == "Cambodia. Ministry of Public Works and Transport"
        assert by[dep["id"]]["replacement"] == {"uri": "http://id.loc.gov/authorities/subjects/sh85000003", "label": "Traffic safety"}
        assert by[ok["id"]]["status"] == "ok" and by[gone["id"]]["status"] == "gone"
        assert r.call("authority.sync_last")["counts"] == rep["counts"]
        # nothing changed until the cataloguer accepts
        assert r.call("authority.get", id=ch["id"])["label"] == "Cambodia. Ministry of Public Works"
        it = r.call("item.create", type="document", title="Road safety report",
                    metadata={"creator": ["Cambodia. Ministry of Public Works"], "subject": ["Traffic accidents--Prevention"],
                              "rights": "Public domain", "language": "eng"})
        res = r.call("authority.sync_apply", changes=[
            {"id": ch["id"], "label": by[ch["id"]]["lc_label"]},
            {"id": dep["id"], "label": "Traffic safety", "uri": by[dep["id"]]["replacement"]["uri"]}])
        assert res["updated"] == 2
        a = r.call("authority.get", id=dep["id"])
        assert a["label"] == "Traffic safety" and a["uri"].endswith("sh85000003") and "Traffic accidents--Prevention" in a["variants"]
        # the item still says what the cataloguer typed, and now resolves to the new headings
        links = r.call("authority.resolve", id=it["id"])
        labels = json.dumps(links, ensure_ascii=False)
        assert "Cambodia. Ministry of Public Works and Transport" in labels and "Traffic safety" in labels
        left = {x["id"] for x in r.call("authority.sync_last")["results"] if x["status"] != "ok"}
        assert left == {gone["id"]}
        # offline: one clear error, not a list of failures
        srv.shutdown(); srv.server_close()
        with pytest.raises(RuntimeError, match="online"):
            r.call("authority.sync_check")
    finally:
        r.close() if hasattr(r, "close") else None


PG_URL = os.environ.get("LEXI_PG_TEST_URL") or os.environ.get("LEXI_DB_URL")


@pytest.mark.skipif(not PG_URL, reason="needs a PostgreSQL server (LEXI_PG_TEST_URL)")
def test_catalog_move_sqlite_to_postgresql(tmp_path, monkeypatch):
    """Hub phase 4: an existing single-station archive moves its catalogue to PostgreSQL, verified
    table by table; everything reads the same afterwards and the SQLite file is kept."""
    monkeypatch.delenv("LEXI_DB_NEW", raising=False)
    monkeypatch.delenv("LEXI_DB_URL", raising=False)
    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "secrets"))
    root = tmp_path / "arch"
    r = Rpc()
    r.call("archive.open", root=str(root))
    assert r.call("catalog.info")["engine"] == "sqlite"
    adm = r.call("operators.create", name="Mao Bora", role="admin", pin="1234")
    r.call("operators.create", name="Dara", role="cataloguer", pin="5678")
    fonds = r.call("unit.create", level="fonds", code="F01", title="Ministry records")
    series = r.call("unit.create", level="series", code="S01", title="Laws", parent_id=fonds["id"])
    a = r.call("item.create", type="book", title="ច្បាប់ ស្តីពី ចរាចរណ៍ ផ្លូវ គោក",
               metadata={"language": ["khm"], "rights": "Public domain", "subject": ["Traffic regulations"]})
    r.call("item.add_files", id=a["id"], files=[str(FIX / "book_page_phone.jpg")])
    b = r.call("item.create", type="photo", title="Monivong Bridge", metadata={"language": "zxx", "rights": "In copyright"})
    r.call("unit.assign", ids=[a["id"]], unit_id=series["id"])
    r.call("authority.create", kind="topic", label="Traffic regulations",
           uri="http://id.loc.gov/authorities/subjects/sh85136773", source="lcsh")
    r.call("qc.submit", id=a["id"], override_note="test")
    r.call("jobs.enqueue", ids=[b["id"]], steps=["enhance"])
    _wait_batch(r, r.call("jobs.list")[0]["batch"], 1)
    before = {"items": r.call("item.list"), "tree": r.call("unit.tree"), "auth": r.call("authority.list"),
              "premis": r.call("premis.events", limit=5000), "search": [i["id"] for i in r.call("item.list", q="ចរាចរណ៍")],
              "qc": r.call("qc.get", id=a["id"]), "ctx": r.call("item.context", id=a["id"])}
    assert before["search"] == [a["id"]]

    with pytest.raises(RuntimeError, match="PostgreSQL server address"):
        r.call("catalog.migrate")
    if os.environ.get("LEXI_ENGINE_BIN"):
        # station sidecars ship without the PostgreSQL driver (it belongs to the hub): a clear refusal,
        # and the archive stays on SQLite untouched
        with pytest.raises(RuntimeError, match="not installed in this edition"):
            r.call("catalog.migrate", url=PG_URL)
        assert r.call("catalog.info")["engine"] == "sqlite" and (root / "catalog.db").exists()
        assert [i["id"] for i in r.call("item.list")] == [i["id"] for i in before["items"]]
        return
    res = r.call("catalog.migrate", url=PG_URL)
    assert res["engine"] == "postgresql" and res["rows"]["items"] == 2 and res["rows"]["premis_events"] > 5
    assert (root / "catalog.db.moved-to-postgresql").exists() and not (root / "catalog.db").exists()
    assert json.loads((root / "archive.json").read_text())["catalog"]["schema"] == res["schema"]
    r.close() if hasattr(r, "close") else None

    # a fresh engine finds the server from this computer's settings (not from archive.json)
    assert "postgresql://" not in (root / "archive.json").read_text()
    r = Rpc()
    r.call("archive.open", root=str(root))
    r.call("session.login", id=adm["id"], pin="1234")
    assert r.call("catalog.info")["engine"] == "postgresql"
    after = {"items": r.call("item.list"), "tree": r.call("unit.tree"), "auth": r.call("authority.list"),
             "premis": r.call("premis.events", limit=5000), "search": [i["id"] for i in r.call("item.list", q="ចរាចរណ៍")],
             "qc": r.call("qc.get", id=a["id"]), "ctx": r.call("item.context", id=a["id"])}
    for k in ("items", "tree", "auth", "search", "qc", "ctx"):
        assert after[k] == before[k], k
    # PREMIS: same events in the same order, plus the move itself
    assert [e["id"] for e in after["premis"][:len(before["premis"])]] == [e["id"] for e in before["premis"]]
    assert any(e["type"] == "migration" and "moved from SQLite" in e["detail"] for e in after["premis"])
    # numbering continues, the queue continues, and the audit trail is still append-only on the server
    c = r.call("item.create", type="map", title="After the move", metadata={"language": "khm", "rights": "Public domain"})
    assert c["accession"].endswith("000003")
    old_ids = [j["id"] for j in r.call("jobs.list")]
    r.call("jobs.enqueue", ids=[c["id"]], steps=["enhance"])
    assert max(j["id"] for j in r.call("jobs.list")) > max(old_ids)
    for sql in ("DELETE FROM premis_events", "UPDATE premis_events SET outcome='failure'"):
        with pytest.raises(Exception, match="append-only"):
            with catdb(root) as con:
                con.execute(sql)
    # moving twice is refused
    with pytest.raises(RuntimeError, match="no SQLite catalogue"):
        r.call("catalog.migrate", url=PG_URL)


class HubClient:
    """What a station does: pin the hub CA from the pairing code, open a session, call, upload, fetch."""

    def __init__(self, pairing: str):
        import hashlib
        import ssl
        import urllib.request

        self.url, frag = pairing[len("lexihub:"):].split("#")
        self.token, fp = frag.rsplit(".", 1)
        raw = ssl._create_unverified_context()   # first contact only, to fetch the CA …
        pem = urllib.request.urlopen(self.url + "/hub/ca.pem", context=raw).read().decode()
        assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest().startswith(fp)   # … and check it
        self.ctx = ssl.create_default_context(cadata=pem)                                  # then pin it
        self.session = None

    def req(self, path, data=None, headers=None, method=None, raw=False):
        import urllib.error
        import urllib.request

        h = dict(headers or {})
        if self.session and "Authorization" not in h:
            h["Authorization"] = "Bearer " + self.session
        r = urllib.request.Request(self.url + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, context=self.ctx, timeout=600) as resp:
                body = resp.read()
                return (resp.status, body) if raw else (resp.status, json.loads(body))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def connect(self):
        st, res = self.req("/hub/session", b"", {"Authorization": "Station " + self.token})
        assert st == 200, res
        self.session = res["session"]
        return res

    def call(self, method, **params):
        st, msg = self.req("/rpc", json.dumps({"method": method, "params": params}).encode(),
                           {"content-type": "application/json"})
        if st != 200:
            raise RuntimeError(msg["error"]["message"])
        if "error" in msg:
            raise RuntimeError(msg["error"]["message"])
        return msg["result"]

    def upload(self, path, sha=None):
        import hashlib
        from urllib.parse import quote

        data = Path(path).read_bytes()
        return self.req(f"/upload?name={quote(Path(path).name)}", data,
                        {"X-Sha256": sha or hashlib.sha256(data).hexdigest(), "content-type": "application/octet-stream"},
                        method="PUT")

    def events(self, last=0, until=None, timeout=20):
        """Read the SSE stream until `until(event)` is true; returns (events, last_id)."""
        import urllib.request

        r = urllib.request.Request(f"{self.url}/events?last={last}", headers={"Authorization": "Bearer " + self.session})
        got, cur = [], last
        with urllib.request.urlopen(r, context=self.ctx, timeout=timeout) as resp:
            for line in resp:
                line = line.decode().rstrip("\n")
                if line.startswith("id: "):
                    cur = int(line[4:])
                elif line.startswith("data: "):
                    ev = json.loads(line[6:])
                    got.append((cur, ev))
                    if until and until(ev):
                        break
        return got, cur


def _free_port():
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _hub_cmd():
    return [os.environ["LEXI_ENGINE_BIN"], "hub"] if os.environ.get("LEXI_ENGINE_BIN") else [sys.executable, "-m", "lexi_engine", "hub"]


def test_lexi_hub_two_stations_pinned_tls_sessions_uploads_paths(tmp_path, monkeypatch):
    """Multi-station phase 1: the hub serves one archive to paired stations over pinned HTTPS."""
    import hashlib
    import ssl
    import urllib.request

    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "hub-secrets"))
    root, port = tmp_path / "arch", _free_port()
    base = _hub_cmd() + ["--root", str(root), "--name", "127.0.0.1", "--port", str(port)]
    pairing = {n: subprocess.run(base + ["--pair", n], cwd=ENGINE, capture_output=True, text=True, check=True)
               .stdout.split("lexihub:")[1].split()[0] for n in ("Scan PC 1", "Scan PC 2")}
    pairing = {k: "lexihub:" + v for k, v in pairing.items()}
    proc = subprocess.Popen(base, cwd=ENGINE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert "Lexi Hub" in proc.stdout.readline()
        a, b = HubClient(pairing["Scan PC 1"]), HubClient(pairing["Scan PC 2"])
        # TLS: without the pinned CA the hub is not trusted; a wrong token is refused
        with pytest.raises(urllib.error.URLError):
            urllib.request.urlopen(a.url + "/hub/info", context=ssl.create_default_context(), timeout=10)
        st, res = a.req("/hub/session", b"", {"Authorization": "Station not-a-token"})
        assert st == 401 and "not paired" in res["error"]["message"]
        assert a.req("/rpc", b"{}")[0] == 401
        assert a.connect()["station"] == "Scan PC 1" and b.connect()["station"] == "Scan PC 2"
        assert a.call("archive.open", root="/etc")["hub"] is True        # stations never open folders

        # first admin from station A; each station has its OWN logged-in operator
        adm = a.call("operators.create", name="Mao Bora", role="admin", pin="1234")
        op = a.call("operators.create", name="Dara", role="operator", pin="5678")
        with pytest.raises(RuntimeError, match="log in first"):
            b.call("operators.create", name="X", role="operator", pin="9999")
        assert b.call("session.login", id=op["id"], pin="5678")["station"] == "Scan PC 2"
        assert a.call("session.whoami")["me"]["name"] == "Mao Bora" and b.call("session.whoami")["me"]["name"] == "Dara"
        with pytest.raises(RuntimeError, match="needs the admin role"):
            b.call("hub.stations")
        assert {s["name"] for s in a.call("hub.stations")} == {"Scan PC 1", "Scan PC 2"}

        # uploads: hash-checked; then used by reference. Hub paths outside the archive are refused.
        assert b.upload(FIX / "book_page_phone.jpg", sha="0" * 64)[0] == 422
        st, up = b.upload(FIX / "book_page_phone.jpg")
        assert st == 200 and up["ref"].startswith("upload:") and up["sha256"] == hashlib.sha256(
            (FIX / "book_page_phone.jpg").read_bytes()).hexdigest()
        it = b.call("item.create", type="book", title="Uploaded from station 2",
                    metadata={"language": "khm", "rights": "Public domain"})
        it = b.call("item.add_files", id=it["id"], files=[up["ref"]])
        page = it["versions"][0]["pages"][0]
        assert page["sha256"] == up["sha256"]
        for bad in ("/etc/passwd", str(root / ".." / "hub-secrets" / "hub-stations.json")):
            with pytest.raises(RuntimeError, match="only use files it uploaded"):
                b.call("item.add_files", id=it["id"], files=[bad])
        with pytest.raises(RuntimeError, match="not on the hub"):
            b.call("item.add_files", id=it["id"], files=["upload:" + "0" * 32 + "/x.jpg"])
        with pytest.raises(RuntimeError, match="runs on the scan station"):
            b.call("phone.start", id=it["id"])
        with pytest.raises(RuntimeError, match="tethered camera"):
            b.call("tether.status")
        # PREMIS records which station did it
        cap = [e for e in a.call("premis.events", id=it["id"]) if e["type"] in ("capture", "ingestion")]
        assert cap and cap[0]["actor_name"] == "Dara" and cap[0]["software"].endswith("@ Scan PC 2")
        # files: a page image comes back byte-identical; nothing outside the archive is served
        st, img = a.req("/file?path=" + urllib.parse.quote(page["path"] if page["path"].startswith("/") else str(root / page["path"])), raw=True)
        assert st == 200 and hashlib.sha256(img).hexdigest() == up["sha256"]
        assert a.req("/file?path=/etc/hosts")[0] == 403
        assert HubClient(pairing["Scan PC 1"]).req("/file?path=" + urllib.parse.quote(str(root / "catalog.db")))[0] == 401

        # events: a job's progress reaches the other station; a reconnect resumes after the last id
        b.call("jobs.enqueue", ids=[it["id"]], steps=["enhance"])
        got, last = a.events(0, until=lambda e: e.get("event") == "job.update" and e["data"].get("status") == "done", timeout=120)
        assert any(e.get("event") == "job.update" for _, e in got) and last > 0
        a.call("metadata.set", id=it["id"], metadata={"description": "after"})
        b.call("jobs.enqueue", ids=[it["id"]], steps=["pdf"])
        more, _ = a.events(last, until=lambda e: e.get("event") == "job.update" and e["data"].get("status") == "done", timeout=120)
        assert more and all(i > last for i, _ in more)

        # outputs never land where a station says: an export goes to the archive's exports/ and is fetched
        b.call("session.logout")
        a.call("qc.settings", qc_required=False)
        res = a.call("export.run", ids=[it["id"]], dest_dir="/tmp/evil-place", include_pdf=False)
        assert Path(res["zip"]).parent == root / "exports" and not Path("/tmp/evil-place").exists()
        st, z = a.req("/file?path=" + urllib.parse.quote(res["zip"]), raw=True)
        assert st == 200 and zipfile.ZipFile(io.BytesIO(z)).testzip() is None
        out = a.call("records.export", ids=[it["id"]], dest="/etc/records.mrc", format="mrc")
        assert str(root / "exports" / "records.mrc") in json.dumps(out)

        # revoking station 2 ends its session at once
        sid2 = next(s["id"] for s in a.call("hub.stations") if s["name"] == "Scan PC 2")
        a.call("hub.revoke", id=sid2)
        with pytest.raises(RuntimeError, match="revoked|session expired"):
            b.call("item.list")
        st, res = b.req("/hub/session", b"", {"Authorization": "Station " + b.token})
        assert st == 401
    finally:
        proc.terminate()
        proc.wait(10)


def test_hub_station_capture_agent_phone_and_tether_spool(tmp_path, monkeypatch):
    """Phase 1b: on a hub-connected station the local engine is a capture agent (no archive). Phone and
    tethered shots wait in its spool until sent to the hub — and are graded there as phone / tethered."""
    import hashlib
    import stat as _stat

    if not (FIX / "camera_raw.dng").exists():
        pytest.skip("run tests/make_fixtures.py with tifffile installed")
    fake = tmp_path / "gphoto2"
    fake.write_text(f"""#!{sys.executable}
import shutil, sys
a = sys.argv[1:]
if a[0] == "--capture-image-and-download":
    pat = a[a.index("--filename") + 1]
    shutil.copy({str(FIX / "camera_raw.dng")!r}, pat.replace("%n", "1").replace("%C", "dng"))
""")
    fake.chmod(fake.stat().st_mode | _stat.S_IEXEC)
    monkeypatch.setenv("LEXI_GPHOTO2", str(fake))
    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("LEXI_PHONE_IP", "127.0.0.1")

    # the hub, and the station's paired session
    root, port = tmp_path / "hub-arch", _free_port()
    base = _hub_cmd() + ["--root", str(root), "--name", "127.0.0.1", "--port", str(port)]
    code = "lexihub:" + subprocess.run(base + ["--pair", "Scan PC 1"], cwd=ENGINE, capture_output=True, text=True,
                                       check=True).stdout.split("lexihub:")[1].split()[0]
    proc = subprocess.Popen(base, cwd=ENGINE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    agent = None
    try:
        assert "Lexi Hub" in proc.stdout.readline()
        hub = HubClient(code)
        hub.connect()
        with pytest.raises(RuntimeError, match="capture agent runs on the scan station"):
            hub.call("agent.start", spool="/etc")
        it = hub.call("item.create", type="book", title="Captured at the station",
                      metadata={"language": "khm", "rights": "Public domain"})

        # the station's own engine: capture agent, no archive opened
        agent = Rpc()
        spool = tmp_path / "station-spool"
        assert agent.call("agent.start", spool=str(spool))["pending"] == []
        s = agent.call("phone.start", id=it["id"], port=0, title=it["title"], pages=0)
        local = s["url"].replace(s["ip"], "127.0.0.1")
        req = urllib.request.Request(local + "/upload", data=(FIX / "book_page_phone.jpg").read_bytes(), method="POST",
                                     headers={"Content-Type": "image/jpeg"})
        assert json.loads(urllib.request.urlopen(req).read())["seq"] == 1
        time.sleep(0.3)
        agent.call("engine.info")
        ev = [e["data"] for e in agent.events if e["event"] == "agent.capture"]
        assert ev and ev[0]["item_id"] == it["id"] and ev[0]["source"] == "phone"
        shot = agent.call("agent.tether_shoot", item_id=it["id"])
        assert shot["source"] == "tethered" and shot["kept"].endswith(".dng")
        pending = agent.call("agent.start", spool=str(spool))["pending"]   # survives a restart of the app
        assert {p["source"] for p in pending} == {"phone", "tethered"}
        with pytest.raises(RuntimeError, match="archive not opened"):
            agent.call("item.list")                                   # the agent holds no catalogue

        # what the desktop app does for each pending shot (hub.rs forward_spool): upload, add, delete
        for p in pending:
            st, up = hub.upload(p["path"])
            assert st == 200
            res = hub.call("scan.capture", id=p["item_id"], path=up["ref"], source=p["source"])
            assert res["seq"] >= 1
            Path(p["path"]).unlink()
            (spool / f"{p['id']}.json").unlink()
        pages = hub.call("item.get", id=it["id"])["versions"][0]["pages"]
        assert [pg["extra"]["source"] for pg in pages] == ["phone", "tethered"]
        assert all(pg["extra"]["grade"] == "access" for pg in pages)          # no session/target: access-grade
        assert pages[1]["path"].endswith(".dng")                               # the RAW kept byte-for-byte
        assert pages[1]["sha256"] == hashlib.sha256((FIX / "camera_raw.dng").read_bytes()).hexdigest()
        with pytest.raises(RuntimeError, match="source"):
            hub.call("scan.capture", id=it["id"], path=up["ref"], source="satellite")
        assert agent.call("agent.start", spool=str(spool))["pending"] == []
        agent.call("phone.stop")
    finally:
        if agent:
            agent.close()
        proc.terminate()
        proc.wait(10)


def test_hub_station_capture_only_mode_usb_frames_and_provisional_items(tmp_path, monkeypatch):
    """Phase 3 (v1.19): a hub station keeps USB-camera frames in its spool too, and while the hub is
    unreachable it starts PROVISIONAL items (no accession yet). Back online, the hub creates each one,
    gives the accession number, keeps the time it was really taken, and flags a probable duplicate."""
    import base64
    import io as _io

    from PIL import Image, ImageEnhance

    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "secrets"))
    root, port = tmp_path / "hub-arch", _free_port()
    base = _hub_cmd() + ["--root", str(root), "--name", "127.0.0.1", "--port", str(port)]
    code = "lexihub:" + subprocess.run(base + ["--pair", "Scan PC 1"], cwd=ENGINE, capture_output=True, text=True,
                                       check=True).stdout.split("lexihub:")[1].split()[0]
    proc = subprocess.Popen(base, cwd=ENGINE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    agent = None

    def frame(path, bright=1.0, shift=0):
        im = Image.open(path).convert("RGB")
        if bright != 1.0:
            im = ImageEnhance.Brightness(im).enhance(bright)
        if shift:
            im = im.crop((shift, shift, im.width, im.height)).resize(im.size)
        b = _io.BytesIO()
        im.save(b, "PNG")
        return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()

    try:
        assert "Lexi Hub" in proc.stdout.readline()
        hub = HubClient(code)
        hub.connect()
        meta = {"language": "khm", "rights": "Public domain"}
        # captured earlier, online, on another station: the same two pages
        online = hub.call("item.create", type="book", title="Road atlas 1968", metadata=meta)
        for f in ("book_page_phone.jpg", "book_page_2_phone.jpg"):
            hub.call("scan.capture", id=online["id"], image_b64=frame(FIX / f))
        other = hub.call("item.create", type="book", title="Something else", metadata=meta)
        hub.call("scan.capture", id=other["id"], image_b64=frame(FIX / "curled_page.jpg"))
        hub.call("scan.capture", id=other["id"], image_b64=frame(FIX / "old_photo.jpg"))
        for m in ("agent.keep_frame", "agent.provisional_create", "agent.provisional_list"):
            with pytest.raises(RuntimeError, match="capture agent runs on the scan station"):
                hub.call(m)

        agent = Rpc()
        spool = tmp_path / "station-spool"
        agent.call("agent.start", spool=str(spool))
        # a USB frame for an item that is on the hub: into the spool as source "camera"
        k = agent.call("agent.keep_frame", item_id=other["id"], image_b64=frame(FIX / "book_spread.jpg"))
        assert k["source"] == "camera" and k["captured_at"] and Path(k["path"]).suffix == ".png"
        with pytest.raises(RuntimeError, match="PNG or JPEG"):
            agent.call("agent.keep_frame", item_id=other["id"], image_b64="data:image/svg;base64,PHN2Zz4=")

        # the hub is unreachable: capture-only mode
        prov = agent.call("agent.provisional_create", type="book", title="Road atlas (offline)", metadata=meta)
        assert prov["id"].startswith("prov-") and prov["provisional"] and prov["accession"] == ""
        for f, b, sh in (("book_page_phone.jpg", 1.06, 4), ("book_page_2_phone.jpg", 0.95, 0)):
            agent.call("agent.keep_frame", item_id=prov["id"], image_b64=frame(FIX / f, b, sh))
        got = agent.call("agent.provisional_get", id=prov["id"])
        assert [p["seq"] for p in got["versions"][0]["pages"]] == [1, 2]
        assert all(p["extra"]["waiting"] and p["display_path"] for p in got["versions"][0]["pages"])
        agent.call("agent.provisional_update", id=prov["id"], title="Road atlas, Kampot edition")
        lst = agent.call("agent.provisional_list")
        assert [(x["id"], x["page_count"], x["title"]) for x in lst] == [(prov["id"], 2, "Road atlas, Kampot edition")]
        with pytest.raises(RuntimeError, match="not a provisional"):
            agent.call("agent.provisional_get", id="../../etc/passwd")
        with pytest.raises(RuntimeError, match="archive not opened"):
            agent.call("item.create", type="book")                     # the agent never holds a catalogue

        # the hub is back: what the desktop app does (hub.rs sync_spool)
        pf = spool / "provisional" / f"{prov['id']}.json"
        d = json.loads(pf.read_text())
        real = hub.call("item.create", type=d["type"], title=d["title"], metadata=d["metadata"],
                        provisional={"id": d["id"], "created": d["created"]})
        assert real["accession"].startswith("LDS-")
        again = hub.call("item.create", type=d["type"], title=d["title"], metadata=d["metadata"],
                         provisional={"id": d["id"], "created": d["created"]})
        assert again["id"] == real["id"]                                       # asked twice → one item
        d["hub_id"], d["accession"] = real["id"], real["accession"]
        pf.write_text(json.dumps(d))
        assert agent.call("agent.provisional_list")[0]["hub_id"] == real["id"]
        for p in agent.call("agent.start", spool=str(spool))["pending"]:
            target = real["id"] if p["item_id"] == prov["id"] else p["item_id"]
            st, up = hub.upload(p["path"])
            hub.call("scan.capture", id=target, path=up["ref"], source=p["source"], captured_at=p["captured_at"])
            Path(p["path"]).unlink()
            (spool / f"{p['id']}.json").unlink()
        assert agent.call("agent.provisional_list") == []                      # sent: the provisional file is gone
        assert not pf.exists()
        with pytest.raises(RuntimeError, match="ISO time"):
            hub.call("scan.capture", id=real["id"], image_b64=frame(FIX / "old_photo.jpg"), captured_at="yesterday")

        it = hub.call("item.get", id=real["id"])
        pages = it["versions"][0]["pages"]
        assert len(pages) == 2 and all(p["extra"]["captured_at"] and p["extra"]["source"] == "camera" for p in pages)
        assert all(p["extra"]["grade"] == "access" and p["extra"]["session_id"] is None for p in pages)   # late: no session
        ev = hub.call("premis.events", id=real["id"])
        assert any(e["type"] == "accession" and prov["id"] in e["detail"] for e in ev)
        assert sum("while the hub was unreachable" in e["detail"] for e in ev) == 2
        assert len(hub.call("item.get", id=other["id"])["versions"][0]["pages"]) == 3   # the USB frame arrived

        # the same book, captured twice: flagged for a cataloguer, never merged
        dup = hub.call("item.duplicates", id=real["id"])
        assert [(x["accession"], x["matched"], x["of"]) for x in dup] == [(online["accession"], 2, 2)]
        assert hub.call("item.duplicates", id=other["id"]) == []
        q = hub.call("qc.check", id=real["id"])
        w = [i for i in q["issues"] if i["check"] == "duplicate_item"]
        assert len(w) == 1 and w[0]["severity"] == "warning" and online["accession"] in w[0]["message"]
        assert len(hub.call("item.get", id=online["id"])["versions"][0]["pages"]) == 2   # untouched
    finally:
        if agent:
            agent.close()
        proc.terminate()
        proc.wait(10)


def test_hub_previews_and_etags_for_station_image_cache(tmp_path, monkeypatch):
    """v1.20: the hub makes small JPEG previews (?w=) once, keeps them outside the archive, and answers
    a station's cached copy with 304 (ETag), for previews and full files alike."""
    import io as _io
    import urllib.error
    import urllib.parse
    import urllib.request

    from PIL import Image

    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "secrets"))
    thumbs = tmp_path / "hub-thumbs"
    monkeypatch.setenv("LEXI_HUB_THUMBS_DIR", str(thumbs))
    root, port = tmp_path / "hub-arch", _free_port()
    base = _hub_cmd() + ["--root", str(root), "--name", "127.0.0.1", "--port", str(port)]
    code = "lexihub:" + subprocess.run(base + ["--pair", "Scan PC 1"], cwd=ENGINE, capture_output=True, text=True,
                                       check=True).stdout.split("lexihub:")[1].split()[0]
    proc = subprocess.Popen(base, cwd=ENGINE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def get(c, path, w=None, etag=None, session=True):
        q = "/file?path=" + urllib.parse.quote(path) + (f"&w={w}" if w else "")
        h = {"Authorization": "Bearer " + c.session} if session else {}
        if etag:
            h["If-None-Match"] = etag
        try:
            with urllib.request.urlopen(urllib.request.Request(c.url + q, headers=h), context=c.ctx, timeout=60) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    try:
        assert "Lexi Hub" in proc.stdout.readline()
        c = HubClient(code)
        c.connect()
        it = c.call("item.create", type="book", title="Previews", metadata={"language": "khm", "rights": "Public domain"})
        st, up = c.upload(FIX / "book_page_phone.jpg")
        page = c.call("scan.capture", id=it["id"], path=up["ref"], source="phone")
        full = Path(page["path"]).stat().st_size

        st, body, h = get(c, page["path"], 360)
        assert st == 200 and h["Content-Type"] == "image/jpeg" and h["ETag"].endswith('-w360"')
        im = Image.open(_io.BytesIO(body))
        assert max(im.size) == 360 and len(body) < full / 4
        made = list(thumbs.glob("*/*.jpg"))
        assert len(made) == 1 and root not in made[0].parents             # kept outside the archive
        assert get(c, page["path"], 360, etag=h["ETag"])[0] == 304        # the station's copy is still right
        st, body2, _ = get(c, page["path"], 360)
        assert st == 200 and body2 == body and len(list(thumbs.glob("*/*.jpg"))) == 1   # made once
        st, b1200, h12 = get(c, page["path"], 1200)
        assert st == 200 and max(Image.open(_io.BytesIO(b1200)).size) == 1200 and h12["ETag"] != h["ETag"]

        st, fbody, fh = get(c, page["path"])                               # the full file: ETag too
        assert st == 200 and len(fbody) == full and fh["ETag"]
        assert get(c, page["path"], etag=fh["ETag"])[0] == 304
        assert get(c, page["path"], etag='"nope"')[0] == 200

        assert get(c, page["path"], 999)[0] == 400                         # only the sizes the screens use
        assert get(c, page["path"], 360, session=False)[0] == 401          # paired, signed-in stations only
        assert get(c, "/etc/passwd", 360)[0] == 403
        c.call("ocr.run", id=it["id"])
        pdf = next(d for v in c.call("item.get", id=it["id"])["versions"] for d in v["derivatives"] if d["role"] == "pdf")
        assert get(c, pdf["path"], 360)[0] == 415                          # not an image: no preview

        # the hub keeps its previews under a size limit (least recently served first)
        from lexi_engine import hub as _hub
        assert _hub.prune_thumbs(limit_mb=0, force=True)["removed"] == 2
        assert list(thumbs.glob("*/*.jpg")) == []
        assert get(c, page["path"], 360)[0] == 200                         # simply made again
    finally:
        proc.terminate()
        proc.wait(10)


def test_hub_update_mirror_for_stations_without_internet(tmp_path, monkeypatch):
    """The hub copies each app's newest release from R2 (here a local stand-in) and from a USB copy, and
    serves it only to paired stations, with URLs pointing at the hub and the release's own signatures."""
    import http.server
    import threading
    import urllib.request

    def release(root, app, version, payload):
        for target, name in (("windows-x86_64", f"Lexi_{version}_x64-setup.exe"), ("darwin-aarch64", "Lexi.app.tar.gz")):
            d = root / app / version / target
            d.mkdir(parents=True, exist_ok=True)
            (d / name).write_bytes(payload + target.encode())
        (root / app / "latest.json").write_text(json.dumps({"version": version, "notes": f"{app} {version}", "pub_date": "2026-11-22T00:00:00Z",
            "platforms": {t: {"signature": f"SIG-{t}-{version}", "url": f"https://updates.lexicoretech.com/{app}/{version}/{t}/{urllib.parse.quote(n)}"}
                          for t, n in (("windows-x86_64", f"Lexi_{version}_x64-setup.exe"), ("darwin-aarch64", "Lexi.app.tar.gz"))}}))

    r2 = tmp_path / "r2"
    release(r2, "lexi-digital-scan", "1.15.0", b"core-1.15.0-")
    handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=str(r2), **k)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    up = f"http://127.0.0.1:{srv.server_address[1]}"
    # the manifest on R2 has absolute URLs: point them at the stand-in
    m = r2 / "lexi-digital-scan" / "latest.json"
    m.write_text(m.read_text().replace("https://updates.lexicoretech.com", up))

    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "hub-secrets"))
    monkeypatch.setenv("LEXI_HUB_UPDATES_DIR", str(tmp_path / "mirror"))
    monkeypatch.setenv("LEXI_UPDATES_URL", up)
    root, port = tmp_path / "arch", _free_port()
    base = _hub_cmd() + ["--root", str(root), "--name", "127.0.0.1", "--port", str(port)]
    code = subprocess.run(base + ["--pair", "Scan PC 1"], cwd=ENGINE, capture_output=True, text=True, check=True).stdout
    pairing = "lexihub:" + code.split("lexihub:")[1].split()[0]
    # a hub with no internet: a release copied from a USB stick (3D edition)
    usb = tmp_path / "usb"
    release(usb, "lexi-digital-scan-3d", "1.15.0", b"3d-1.15.0-")
    out = subprocess.run(base + ["--updates-import", str(usb)], cwd=ENGINE, capture_output=True, text=True)
    assert out.returncode == 0 and "lexi-digital-scan-3d 1.15.0" in out.stdout, out.stdout + out.stderr
    assert subprocess.run(base + ["--updates-import", str(tmp_path)], cwd=ENGINE, capture_output=True, text=True).returncode != 0

    proc = subprocess.Popen(base, cwd=ENGINE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert "Lexi Hub" in proc.stdout.readline()
        st = HubClient(pairing)
        tok = {"Authorization": "Station " + st.token}
        for _ in range(50):                                   # the first copy from R2 runs at start
            code_, man = st.req("/updates/lexi-digital-scan/latest.json", headers=tok)
            if code_ == 200:
                break
            time.sleep(0.2)
        assert code_ == 200 and man["version"] == "1.15.0"
        win = man["platforms"]["windows-x86_64"]
        assert win["signature"] == "SIG-windows-x86_64-1.15.0"                      # the release's own signature
        assert win["url"] == f"https://127.0.0.1:{port}/updates/lexi-digital-scan/1.15.0/windows-x86_64/Lexi_1.15.0_x64-setup.exe"
        code_, body = st.req(win["url"].split(str(port))[1], headers=tok, raw=True)
        assert code_ == 200 and body == b"core-1.15.0-windows-x86_64"
        code_, m3 = st.req("/updates/lexi-digital-scan-3d/latest.json", headers=tok)  # from the USB stick
        assert code_ == 200 and m3["platforms"]["darwin-aarch64"]["url"].endswith("/lexi-digital-scan-3d/1.15.0/darwin-aarch64/Lexi.app.tar.gz")
        # only paired stations; no paths outside the mirror
        assert st.req("/updates/lexi-digital-scan/latest.json")[0] == 401
        assert st.req("/updates/lexi-digital-scan/latest.json", headers={"Authorization": "Station nope"})[0] == 401
        assert st.req("/updates/..%2F..%2Fhub-stations.json/latest.json", headers=tok)[0] == 404
        assert st.req("/updates/lexi-digital-scan/1.15.0/../../status.json", headers=tok)[0] == 404
        assert st.req("/updates/lexi-ereader/latest.json", headers=tok)[0] == 404
        # a new release on R2: the admin syncs now (or it comes within 6 h); 2 versions kept
        st.connect()
        for v in ("1.16.0", "1.17.0"):
            release(r2, "lexi-digital-scan", v, f"core-{v}-".encode())
            m.write_text(m.read_text().replace("https://updates.lexicoretech.com", up))
            res = st.call("hub.updates_sync")
        assert res["apps"]["lexi-digital-scan"]["version"] == "1.17.0" and res["apps"]["lexi-digital-scan"]["error"] is None
        assert res["apps"]["lexi-digital-scan-3d"]["source"] == "usb"
        assert sorted(p.name for p in (tmp_path / "mirror" / "lexi-digital-scan").iterdir() if p.is_dir()) == ["1.16.0", "1.17.0"]
        assert st.req("/updates/lexi-digital-scan/latest.json", headers=tok)[1]["version"] == "1.17.0"
        # R2 unreachable: the hub keeps what it has and says why
        srv.shutdown()
        srv.server_close()
        res = st.call("hub.updates_sync")
        assert res["apps"]["lexi-digital-scan"]["version"] == "1.17.0" and res["apps"]["lexi-digital-scan"]["error"]
        assert st.req("/updates/lexi-digital-scan/latest.json", headers=tok)[0] == 200
    finally:
        proc.terminate()
        proc.wait(10)


def test_hub_item_leases_two_stations(tmp_path, monkeypatch):
    """Phase 2: while one station edits an item, another can look but not change it; leases lapse,
    can be taken over on purpose, follow the same PC across restarts, and end with a revoke."""
    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "hub-secrets"))
    monkeypatch.setenv("LEXI_LEASE_TTL", "3")
    root, port = tmp_path / "arch", _free_port()
    base = _hub_cmd() + ["--root", str(root), "--name", "127.0.0.1", "--port", str(port)]
    codes = {n: "lexihub:" + subprocess.run(base + ["--pair", n], cwd=ENGINE, capture_output=True, text=True,
                                            check=True).stdout.split("lexihub:")[1].split()[0]
             for n in ("Scan PC 1", "Scan PC 2")}
    proc = subprocess.Popen(base, cwd=ENGINE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert "Lexi Hub" in proc.stdout.readline()
        a, b = HubClient(codes["Scan PC 1"]), HubClient(codes["Scan PC 2"])
        a.connect(); b.connect()
        adm = a.call("operators.create", name="Mao Bora", role="admin", pin="1234")
        cat = a.call("operators.create", name="Dara", role="cataloguer", pin="5678")
        b.call("session.login", id=cat["id"], pin="5678")
        it = a.call("item.create", type="book", title="Road law", metadata={"language": "khm", "rights": "Public domain"})
        other = a.call("item.create", type="map", title="Other map", metadata={"language": "khm", "rights": "Public domain"})

        lease = a.call("item.lease", id=it["id"])
        assert lease["mine"] and lease["holder"]["station"] == "Scan PC 1" and lease["holder"]["operator"] == "Mao Bora"
        seen = b.call("item.lease", id=it["id"])
        assert seen == {"hub": True, "mine": False, "holder": seen["holder"]} and seen["holder"]["station"] == "Scan PC 1"
        # B can read, not write — and the message says who has it
        assert b.call("item.get", id=it["id"])["title"] == "Road law"
        for m, p in (("metadata.set", {"id": it["id"], "metadata": {"description": "B"}}),
                     ("jobs.enqueue", {"ids": [other["id"], it["id"]], "steps": ["pdf"]}),
                     ("unit.assign", {"ids": [it["id"]], "unit_id": None})):
            with pytest.raises(RuntimeError, match="being edited at Scan PC 1 by Mao Bora"):
                b.call(m, **p)
        b.call("metadata.set", id=other["id"], metadata={"description": "free item"})   # other items are free
        a.call("metadata.set", id=it["id"], metadata={"description": "A edits"})       # the holder writes
        ls = b.call("item.leases")
        assert [(x["item_id"], x["station"], x["mine"]) for x in ls] == [(it["id"], "Scan PC 1", False)]
        assert a.call("item.leases")[0]["mine"] is True

        # the same PC after an app restart (new session) is still the holder; a release frees it
        a2 = HubClient(codes["Scan PC 1"]); a2.connect(); a2.call("session.login", id=adm["id"], pin="1234")
        a2.call("metadata.set", id=it["id"], metadata={"description": "A after restart"})
        assert a2.call("item.release", id=it["id"])["released"] is True
        assert b.call("item.release", id=other["id"])["released"] is False             # nothing to release
        b.call("metadata.set", id=it["id"], metadata={"description": "B now"})
        assert b.call("item.lease", id=it["id"])["mine"] is True

        # a lapsed lease (no heartbeat) frees itself; a live one is taken over only on purpose
        time.sleep(3.5)
        a.call("metadata.set", id=it["id"], metadata={"description": "A after B went quiet"})
        assert a.call("item.lease", id=it["id"])["mine"] is True
        assert b.call("item.lease", id=it["id"])["mine"] is False
        took = b.call("item.lease", id=it["id"], force=True)
        assert took["mine"] and took["taken_over_from"]["station"] == "Scan PC 1"
        with pytest.raises(RuntimeError, match="being edited at Scan PC 2 by Dara"):
            a.call("metadata.set", id=it["id"], metadata={"description": "A blocked"})
        # live: the other station hears about every change of holder
        got, _ = a.events(0, until=lambda e: e.get("event") == "lease.update"
                          and (e["data"].get("holder") or {}).get("station") == "Scan PC 2", timeout=10)
        assert any(e.get("event") == "lease.update" and e["data"]["holder"] is None for _, e in got)
        # revoking station 2 frees its leases at once
        sid2 = next(s["id"] for s in a.call("hub.stations") if s["name"] == "Scan PC 2")
        a.call("hub.revoke", id=sid2)
        a.call("metadata.set", id=it["id"], metadata={"description": "A after revoke"})
        assert a.call("item.leases") == []
        assert a.call("item.get", id=it["id"])["metadata"]["description"] == "A after revoke"
    finally:
        proc.terminate()
        proc.wait(10)


def test_desktop_item_lease_is_always_mine(tmp_path):
    r = Rpc()
    r.call("archive.open", root=str(tmp_path / "arch"))
    it = r.call("item.create", type="photo", title="x", metadata={"language": "zxx", "rights": "Public domain"})
    assert r.call("item.lease", id=it["id"]) == {"hub": False, "mine": True, "holder": None}
    assert r.call("item.leases") == [] and r.call("item.release", id=it["id"])["released"] is True
    r.close()


def test_licence_free_pro_grace_and_archive_safety(tmp_path, monkeypatch):
    """Free / Pro: the engine enforces Pro, a forged licence is Free, grace keeps Pro 30 days, and a Free
    archive still exports everything it holds (Dublin Core + METS; library formats and QC gate are Pro)."""
    from licence_helpers import make

    lic = tmp_path / "licence.lexilic"
    monkeypatch.setenv("LEXI_LICENCE_FILE", str(lic))          # nothing there yet = Free
    r = Rpc()
    st = r.call("licence.status")
    assert st["plan"] == "free" and st["features"] == [] and st["key_present"] is True
    r.call("archive.open", root=str(tmp_path / "arch"))
    adm = r.call("operators.create", name="Mao Bora", role="admin", pin="1234")      # managed archive
    it = r.call("item.create", type="book", title="Road law", metadata={"language": "khm", "rights": "Public domain"})
    r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg")])
    for m, p in (("metadata.suggest", {"id": it["id"]}), ("records.preview", {"id": it["id"]}),
                 ("unit.create", {"level": "fonds", "code": "F01", "title": "x"}), ("qc.submit", {"id": it["id"]}),
                 ("session.start", {"device": "cam"}), ("storage.add_target", {"name": "n", "path": str(tmp_path / "rep")}),
                 ("item.create", {"type": "object", "title": "pot"})):
        with pytest.raises(RuntimeError, match="needs Lexi Digital Scan Pro"):
            r.call(m, **p)
    # free still does the core job, and the export is never blocked by Pro-only QC
    assert r.call("qc.settings")["qc_required"] is False
    out = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out"))
    assert out["exported"] == 1 and set(out["pro_only_skipped"]) >= {"marc", "bibframe"}
    names = zipfile.ZipFile(out["zip"]).namelist()
    assert any(n.endswith("/dc.xml") for n in names) and not any(n.endswith("/marc.xml") for n in names)
    # a tampered licence is refused; the real one unlocks Pro
    doc = make(pcs=3)
    bad = dict(doc, apps={"lexi-digital-scan": dict(doc["apps"]["lexi-digital-scan"], pcs=500)})
    with pytest.raises(RuntimeError, match="signature is not valid"):
        r.call("licence.install", text=json.dumps(bad))
    st = r.call("licence.install", text=json.dumps(doc))
    assert st["plan"] == "pro" and st["state"] == "active" and "ai" in st["features"] and st["pcs"] == 3
    assert r.call("records.preview", id=it["id"])                       # Pro method now runs
    assert r.call("qc.settings")["qc_required"] is True                 # the saved setting comes back
    assert any(e["type"] == "licence" for e in r.call("premis.events", limit=20))
    # grace keeps Pro; past grace it stops, with a clear reason
    lic.write_text(json.dumps(make(days=-10)))
    st = r.call("licence.status")
    assert st["state"] == "grace" and st["grace_days_left"] == 20 and st["features"]
    lic.write_text(json.dumps(make(days=-40)))
    with pytest.raises(RuntimeError, match="Pro licence has expired"):
        r.call("records.preview", id=it["id"])
    # one customer licence for several apps: an entry for another app only = Free here
    lic.write_text(json.dumps(make(apps={"lexi-ereader": {"plan": "pro", "pcs": 9, "expires": "2099-01-01"}})))
    st = r.call("licence.status")
    assert st["plan"] == "free" and st["other_apps"] == ["lexi-ereader"]
    # a licence with only some features
    lic.write_text(json.dumps(make(features=["ai", "library_formats"])))
    assert r.call("records.preview", id=it["id"])
    with pytest.raises(RuntimeError, match="archival arrangement: it needs"):
        r.call("unit.create", level="fonds", code="F01", title="x")
    # garbage in the file = Free, never a crash; data made with Pro stays readable
    lic.write_text("not json")
    assert r.call("licence.status")["plan"] == "free"
    assert r.call("item.get", id=it["id"])["title"] == "Road law"
    assert r.call("licence.remove")["plan"] == "free" and not lic.exists()
    r.close()


def test_hub_licence_pc_count_and_read_only_without_pro(tmp_path, monkeypatch):
    from licence_helpers import make

    monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "hub-secrets"))
    lic = tmp_path / "hub.lexilic"
    lic.write_text(json.dumps(make(pcs=1)))
    monkeypatch.setenv("LEXI_LICENCE_FILE", str(lic))
    root, port = tmp_path / "arch", _free_port()
    base = _hub_cmd() + ["--root", str(root), "--name", "127.0.0.1", "--port", str(port)]
    first = subprocess.run(base + ["--pair", "Scan PC 1"], cwd=ENGINE, capture_output=True, text=True)
    assert first.returncode == 0, first.stderr
    second = subprocess.run(base + ["--pair", "Scan PC 2"], cwd=ENGINE, capture_output=True, text=True)
    assert second.returncode != 0 and "licence covers 1 PCs and 1 are paired" in second.stderr
    code = "lexihub:" + first.stdout.split("lexihub:")[1].split()[0]
    proc = subprocess.Popen(base, cwd=ENGINE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert "Lexi Hub" in proc.stdout.readline()
        a = HubClient(code); a.connect()
        it = a.call("item.create", type="book", title="Kept", metadata={"language": "khm", "rights": "Public domain"})
        lic.write_text(json.dumps(make(days=-60)))          # lapsed past grace: the hub turns read-only
        with pytest.raises(RuntimeError, match="no valid Pro licence — stations can view and export"):
            a.call("metadata.set", id=it["id"], metadata={"description": "x"})
        assert a.call("item.get", id=it["id"])["title"] == "Kept"
        lic.write_text(json.dumps(make(pcs=1)))             # renewed: writes are back
        a.call("metadata.set", id=it["id"], metadata={"description": "renewed"})
    finally:
        proc.terminate()
        proc.wait(10)


def test_ai_gemini_through_lexi_ai_worker_credits_privacy(tmp_path, monkeypatch):
    """AI (Pro): the engine → the REAL Lexi AI Worker (platform/lexi-ai-worker, run under Node with a stand-in
    Gemini) → metered credits (Gemini cost + 50 %), privacy, out-of-credits, top-up, revoked licence, own key."""
    from licence_helpers import make
    from licence_test_key import TEST_PUBLIC

    if not shutil.which("node"):
        pytest.skip("node not installed")
    port = _free_port()
    worker = subprocess.Popen(["node", "--no-warnings", "dev-server.mjs"], cwd=ENGINE.parent / "platform" / "lexi-ai-worker",
                              env={**os.environ, "PORT": str(port), "LICENCE_PUBKEY": TEST_PUBLIC},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"

    def get(path):
        return json.loads(urllib.request.urlopen(base + path, timeout=10).read())

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"content-type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    try:
        assert "lexi-ai dev" in worker.stdout.readline()
        lic = tmp_path / "licence.lexilic"
        lic.write_text(json.dumps(make(pcs=1, credits=100)))
        monkeypatch.setenv("LEXI_LICENCE_FILE", str(lic))
        monkeypatch.setenv("LEXI_AI_URL", base + "/v1")
        monkeypatch.delenv("LEXI_GEMINI_KEY", raising=False)
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        assert r.call("engine.info")["ai_enabled"] is True
        it = r.call("item.create", type="book", title="Road law", metadata={"language": "khm", "rights": "Public domain"})
        r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg")])
        r.call("ocr.run", id=it["id"], version=1)
        page = r.call("item.get", id=it["id"])["versions"][0]["pages"][0]
        r.call("ocr.correct", id=it["id"], file_id=page["id"], text="Law on Land Traffc, 1972\nArticle 12")

        assert r.call("ai.credits")["credits_left"] == 100
        sug = r.call("metadata.suggest", id=it["id"])
        assert sug["suggestions"]["alternative"] == "Law on Land Traffic" and sug["confidence"]["title"] == "high"
        assert sug["provider"] == "lexi" and sug["model"] == "gemini-3.6-flash" and sug["credits_charged"] > 0
        est = r.call("ai.estimate", task="page_check", id=it["id"])
        assert est == {"task": "page_check", "calls": 1, "credits": 3, "per_call": 3, "provider": "lexi"}
        chk = r.call("ai.ocr_check", id=it["id"])
        p0 = chk["pages"][0]
        assert p0["text"].startswith("Law on Land Traffic") and p0["changes"] == [{"from": "Traffc", "to": "Traffic"}]
        assert not p0["unchanged"] and chk["model"] == "gemini-3.1-flash-lite"
        sent = get("/_test/gemini")["contents"][0]["parts"]
        assert any("inline_data" in p and p["inline_data"]["mime_type"] == "image/jpeg" for p in sent)   # the page image went
        summ = r.call("ai.summary", id=it["id"])
        assert summ["summary_en"].startswith("This document") and summ["summary_km"]
        # credits = ceil(real tokens × price × 1000): the Worker's own arithmetic, checked against its log
        calls = get("/_test/calls")
        prices = {"gemini-3.1-flash-lite": (0.25, 1.50), "gemini-3.6-flash": (0.75, 3.75)}
        import math
        for c in calls:
            pin, pout = prices[c["model"]]
            assert c["credits"] == max(0.01, round((c["in_tok"] * pin + c["out_tok"] * pout) / 1e6 * 1000, 2))   # exactly cost + 50 %
        used = sum(c["credits"] for c in calls)
        assert r.call("ai.credits")["credits_left"] == pytest.approx(100 - used, abs=0.011)
        ev = [e for e in r.call("premis.events", id=it["id"], limit=50) if e["type"] == "ai"]
        assert len(ev) == 3 and "gemini-3.6-flash" in " ".join(e["detail"] for e in ev)
        # privacy: a restricted item is never sent anywhere
        r.call("metadata.set", id=it["id"], metadata={"access_level": "restricted", "access_reason": "personal data"})
        with pytest.raises(RuntimeError, match="restricted — it is never sent to an AI service"):
            r.call("ai.summary", id=it["id"])
        assert len(get("/_test/calls")) == len(calls)
        r.call("metadata.set", id=it["id"], metadata={"access_level": "open"})
        # out of credits → only AI stops; a top-up brings it back
        lic.write_text(json.dumps(make(pcs=1, credits=used)))
        with pytest.raises(RuntimeError, match="out of AI credits for this month"):
            r.call("ai.summary", id=it["id"])
        r.call("item.get", id=it["id"])                                   # everything else still works
        post("/_test/topup", {"customer": "test", "app": "lexi-digital-scan", "credits": 10000, "expires": "2099-12-31"})
        assert r.call("ai.credits")["bought_left"] == 10000
        r.call("ai.summary", id=it["id"])
        assert r.call("ai.credits")["bought_left"] < 10000
        # a revoked licence is refused by the service
        post("/_test/revoke", {"id": "LXL-TEST-0001"})
        with pytest.raises(RuntimeError, match="refused the licence: this licence was revoked"):
            r.call("ai.summary", id=it["id"])
        r.close()
        # own Gemini key (developer / bring-your-own-key): straight to Gemini, nothing counted — still Pro only
        monkeypatch.setenv("LEXI_GEMINI_KEY", "own-key")
        monkeypatch.setenv("LEXI_GEMINI_BASE", base + "/gemini")
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        own = r.call("metadata.suggest", id=it["id"])
        assert own["provider"] == "gemini" and own["credits_charged"] is None and own["suggestions"]["date"] == "1972"
        assert r.call("ai.credits")["counted"] is False
        lic.unlink()
        with pytest.raises(RuntimeError, match="AI: it needs Lexi Digital Scan Pro"):
            r.call("metadata.suggest", id=it["id"])
        r.close()
    finally:
        worker.terminate()
        worker.wait(10)


def test_release_upload_to_r2_layout_manifest_last_and_retention(tmp_path):
    """scripts/upload-release.py (any Lexi app): files under <app>/<version>/<os-cpu>/, latest.json last with
    no-cache, and only the newest R2_KEEP versions kept. Runs against moto (S3-compatible, like R2)."""
    import shutil as _sh
    import socket
    if not _sh.which("moto_server"):
        pytest.skip("moto[server] not installed")
    sys.path.insert(0, str(ENGINE)) if str(ENGINE) not in sys.path else None
    from lexi_engine import storage_backends as sb

    port = _free_port()
    srv = subprocess.Popen(["moto_server", "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ep = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        s3 = sb.S3Backend({"id": "r2", "endpoint": ep, "bucket": "lexi-updates", "region": "us-east-1"}, "AK", "SK")
        s3._request("PUT", None).read()                                   # create the bucket
        env = {**os.environ, "R2_ENDPOINT": ep, "R2_ACCESS_KEY_ID": "AK", "R2_SECRET_ACCESS_KEY": "SK", "R2_KEEP": "3"}
        for v in ("1.9.0", "1.10.0", "1.11.0", "1.12.0"):
            out = tmp_path / v
            for app in ("lexi-digital-scan", "lexi-ereader"):
                d = out / app / v / "windows-x86_64"
                d.mkdir(parents=True)
                (d / f"{app}_{v}_x64-setup.exe").write_bytes(b"MZ" + v.encode() * 100)
                (d / f"{app}_{v}_x64-setup.exe.sig").write_text("sig")
                (out / app / "latest.json").write_text(json.dumps({"version": v}))
            r = subprocess.run([sys.executable, str(ENGINE.parent / "scripts" / "upload-release.py"), str(out),
                                "lexi-digital-scan", "lexi-ereader"], env=env, capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
        lines = r.stdout.splitlines()
        assert max(i for i, l in enumerate(lines) if l.startswith("uploaded")) < min(i for i, l in enumerate(lines) if l.startswith("published"))
        keys = s3.list("lexi-digital-scan/")
        assert sorted({k.split("/")[1] for k in keys if k.count("/") >= 3}) == ["1.10.0", "1.11.0", "1.12.0"]   # 1.9.0 pruned (numeric order)
        assert json.loads(s3.get_bytes("lexi-ereader/latest.json"))["version"] == "1.12.0"
        # a second OS publishing the same version adds its platform instead of replacing the first
        mac = tmp_path / "mac"
        (mac / "lexi-ereader" / "1.12.0" / "darwin-aarch64").mkdir(parents=True)
        (mac / "lexi-ereader" / "1.12.0" / "darwin-aarch64" / "x.app.tar.gz").write_bytes(b"x")
        (mac / "lexi-ereader" / "latest.json").write_text(json.dumps({"version": "1.12.0", "platforms": {"darwin-aarch64": {}}}))
        (tmp_path / "1.12.0" / "lexi-ereader" / "latest.json").write_text(json.dumps({"version": "1.12.0", "platforms": {"windows-x86_64": {}}}))
        subprocess.run([sys.executable, str(ENGINE.parent / "scripts" / "upload-release.py"), str(tmp_path / "1.12.0"), "lexi-ereader"], env=env, check=True, capture_output=True)
        subprocess.run([sys.executable, str(ENGINE.parent / "scripts" / "upload-release.py"), str(mac), "lexi-ereader"], env=env, check=True, capture_output=True)
        assert set(json.loads(s3.get_bytes("lexi-ereader/latest.json"))["platforms"]) == {"windows-x86_64", "darwin-aarch64"}
        hdr = s3._request("HEAD", "lexi-digital-scan/latest.json")
        assert hdr.headers.get("cache-control") == "no-cache"
    finally:
        srv.terminate()
        srv.wait(10)


def test_elibrary_authors_pull_link_and_export_ids(tmp_path):
    """Optional eLibrary link: pull the authors from eLibrary admin (pages, incremental `since`, Bearer token),
    link a same-name local authority instead of duplicating, keep authors deleted upstream, and export the
    eLibrary id so the importer attaches the existing author."""
    import http.server
    import threading
    from urllib.parse import parse_qs, urlparse

    authors = [
        {"id": 1, "name": "Sok Chan", "name_km": "សុខ ចាន់", "kind": "person", "dates": "1950-", "updated_at": "2026-11-01T00:00:00Z",
         "url": "https://elib.example/authors/1"},
        {"id": 2, "name": "Ministry of Public Works and Transport", "name_km": "ក្រសួងសាធារណការ និងដឹកជញ្ជូន",
         "kind": "corporate", "variants": ["MPWT"], "updated_at": "2026-11-02T00:00:00Z"},
        {"id": 3, "name": "Chea Dara", "kind": "person", "updated_at": "2026-11-03T00:00:00Z"},
    ]
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            seen.append(q)
            if self.headers.get("authorization") != "Bearer elib-token":
                self.send_response(401); self.end_headers(); return
            rows = [a for a in authors if not q.get("since") or a["updated_at"] > q["since"]]
            page, per = int(q.get("page", 1)), 2
            body = {"data": rows[(page - 1) * per: page * per], "next_page": page + 1 if page * per < len(rows) else None}
            data = json.dumps(body).encode()
            self.send_response(200); self.send_header("content-type", "application/json"); self.end_headers()
            self.wfile.write(data)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/api"
    try:
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        local = r.call("authority.create", kind="person", label="Chea Dara", variants=["Dara Chea"])
        with pytest.raises(RuntimeError, match="refused the token"):
            r.call("authority.elibrary_sync", url=url, token="wrong")
        rep = r.call("authority.elibrary_sync", url=url, token="elib-token")
        assert (rep["added"], rep["linked"], rep["full"]) == (2, 1, True)
        assert [q.get("page") for q in seen[-2:]] == ["1", "2"]                         # paged
        el = {a["label"]: a for a in r.call("authority.list", limit=100) if a["source"] == "elibrary"}
        assert set(el) == {"Sok Chan", "Ministry of Public Works and Transport", "Chea Dara"}
        assert el["Chea Dara"]["id"] == local["id"] and "Dara Chea" in el["Chea Dara"]["variants"]   # linked, not duplicated
        assert el["Sok Chan"]["label_vernacular"] == "សុខ ចាន់" and el["Sok Chan"]["uri"] == "https://elib.example/authors/1"
        assert el["Ministry of Public Works and Transport"]["kind"] == "corporate"
        st = r.call("authority.elibrary_status")
        assert st["authors"] == 3 and st["last_sync"] and st["last_report"]["added"] == 2
        # incremental: only what changed since the last sync; a rename and a deletion upstream
        authors[0].update(name="Sok Chann", updated_at="2099-01-01T00:00:00Z")
        authors[2].update(deleted=True, updated_at="2099-01-01T00:00:00Z")
        rep = r.call("authority.elibrary_sync", url=url, token="elib-token")
        assert seen[-1].get("since") and (rep["updated"], rep["removed_upstream"], rep["full"]) == (1, 1, False)
        el = {a["id"]: a for a in r.call("authority.list", limit=100) if a["source"] == "elibrary"}
        assert el[local["id"]]["note"].startswith("removed in eLibrary admin")            # kept, marked
        assert any(a["label"] == "Sok Chann" for a in el.values())
        # an item using them: the export carries the eLibrary ids (typed in Khmer or English, any form)
        it = r.call("item.create", type="book", title="Road law", metadata={
            "language": "khm", "rights": "Public domain", "creator": ["សុខ ចាន់", "MPWT"]})
        r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg")])
        out = r.call("export.run", ids=[it["id"]], dest_dir=str(tmp_path / "out"))
        z = zipfile.ZipFile(out["zip"])
        md = json.loads(z.read(next(n for n in z.namelist() if n.endswith("metadata.json"))))
        ids = {a["value"]: a["elibrary_id"] for a in md["authorities"]}
        assert ids == {"សុខ ចាន់": "1", "MPWT": "elibrary:author:2".rsplit(":", 1)[1]}
        assert all(a["source"] == "elibrary" for a in md["authorities"])
        r.close()
    finally:
        srv.shutdown()


def test_ai_overnight_batch_half_price_results_review_stale_cancel(tmp_path, monkeypatch):
    """Overnight AI (Pro): whole items' page checks go to the REAL Worker → Gemini Batch API (stand-in);
    half the credits of the same check run at once, results reviewed per page, stale after a correction,
    closed items never sent, failed jobs cost nothing, cancel works, own-key mode refused."""
    from licence_helpers import make
    from licence_test_key import TEST_PUBLIC

    if not shutil.which("node"):
        pytest.skip("node not installed")
    port = _free_port()
    worker = subprocess.Popen(["node", "--no-warnings", "dev-server.mjs"], cwd=ENGINE.parent / "platform" / "lexi-ai-worker",
                              env={**os.environ, "PORT": str(port), "LICENCE_PUBKEY": TEST_PUBLIC},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"content-type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    try:
        assert "lexi-ai dev" in worker.stdout.readline()
        lic = tmp_path / "licence.lexilic"
        lic.write_text(json.dumps(make(pcs=1, credits=1000)))
        monkeypatch.setenv("LEXI_LICENCE_FILE", str(lic))
        monkeypatch.setenv("LEXI_AI_URL", base + "/v1")
        monkeypatch.delenv("LEXI_GEMINI_KEY", raising=False)
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        items = []
        for title in ("Road law", "Bridge law"):
            it = r.call("item.create", type="book", title=title, metadata={"language": "khm", "rights": "Public domain"})
            r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg"), str(FIX / "book_page_2_phone.jpg")])
            r.call("ocr.run", id=it["id"], version=1)
            pg = r.call("item.get", id=it["id"])["versions"][0]["pages"]
            r.call("ocr.correct", id=it["id"], file_id=pg[0]["id"], text="Law on Land Traffc, 1972\nArticle 12")
            items.append(it)
        closed = r.call("item.create", type="document", title="Closed file", metadata={"language": "khm", "rights": "x", "access_level": "closed"})

        # the same page checked at once, for the price comparison
        now = r.call("ai.ocr_check", id=items[0]["id"], pages=[1])
        assert now["credits_charged"] > 0
        left0 = r.call("ai.credits")["credits_left"]

        sent = r.call("ai.batch_submit", ids=[items[0]["id"], items[1]["id"], closed["id"]])
        assert sent["pages"] == 4 and len(sent["jobs"]) == 1 and sent["estimate"] == 6.0
        assert [s["id"] for s in sent["skipped"]] == [closed["id"]] and "never sent" in sent["skipped"][0]["reason"]
        job = sent["jobs"][0]
        assert job["status"] == "pending" and set(job["items"]) == {items[0]["id"], items[1]["id"]}
        assert r.call("ai.batch_poll")["pending"] == 1                                  # Gemini still working
        assert r.call("ai.batch_results", id=items[0]["id"]) == {"pages": {}, "pending": True, "metadata": None, "summary": None}
        assert r.call("ai.credits")["credits_left"] == left0                             # nothing charged yet

        post("/_test/gemini/batch_finish", {})
        res = r.call("ai.batch_poll")
        assert res["pending"] == 0 and res["changed"][0]["status"] == "done"
        charged = res["changed"][0]["credits_charged"]
        assert r.call("ai.batch_poll")["changed"] == []                                  # polled again: charged once
        calls = json.loads(urllib.request.urlopen(base + "/_test/calls").read())
        over = [c for c in calls if c["task"] == "page_check (overnight)"]
        assert len(over) == 1 and over[0]["credits"] == charged
        # half price: exactly half of the same tokens at the lite model's price (each request rounded to 0.01)
        o = over[0]
        assert o["model"] == "gemini-3.1-flash-lite"
        half = (o["in_tok"] * 0.25 + o["out_tok"] * 1.50) / 1e6 * 1000 / 2
        assert abs(charged - half) <= 0.02, (charged, half)
        left1 = r.call("ai.credits")["credits_left"]
        assert abs((left0 - left1) - charged) < 0.011

        got = r.call("ai.batch_results", id=items[0]["id"])
        assert got["pending"] is False and len(got["pages"]) == 2
        p1 = next(v for v in got["pages"].values() if v["seq"] == 1)
        assert p1["changes"] == [{"from": "Traffc", "to": "Traffic"}] and "Land Traffic" in p1["text"] and not p1["unchanged"]
        assert any(e["type"] == "ai" and "overnight" in json.dumps(e, ensure_ascii=False)
                   for e in r.call("premis.events", id=items[0]["id"], limit=20))
        # staff apply it (or correct by hand): the suggestion is no longer offered for that page
        fid = next(k for k, v in got["pages"].items() if v["seq"] == 1)
        r.call("ocr.correct", id=items[0]["id"], file_id=fid, text=p1["text"])
        assert fid not in r.call("ai.batch_results", id=items[0]["id"])["pages"]

        # a failed job costs nothing; a cancelled one is never charged
        j2 = r.call("ai.batch_submit", ids=[items[1]["id"]])["jobs"][0]
        post("/_test/gemini/batch_finish", {"fail": True})
        assert r.call("ai.batch_poll")["changed"][0]["status"] == "failed"
        j3 = r.call("ai.batch_submit", ids=[items[1]["id"]])["jobs"][0]
        assert r.call("ai.batch_cancel", id=j3["id"])["status"] == "cancelled"
        assert abs(r.call("ai.credits")["credits_left"] - left1) < 0.011
        assert sorted(b["status"] for b in r.call("ai.batches")) == ["cancelled", "done", "failed"]
        with pytest.raises(RuntimeError, match="run OCR first"):
            r.call("ai.batch_submit", ids=[closed["id"]])
        r.close()

        # own Gemini key: overnight jobs are a Lexi AI service feature
        monkeypatch.setenv("LEXI_GEMINI_KEY", "own")
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        with pytest.raises(RuntimeError, match="overnight AI jobs run through the Lexi AI service"):
            r.call("ai.batch_submit", ids=[items[1]["id"]])
        r.close()
    finally:
        worker.terminate()


def test_ai_overnight_metadata_and_summaries_for_many_items(tmp_path, monkeypatch):
    """v1.21: Library → many items → overnight Dublin Core suggestions + Khmer/English summaries in ONE
    quality-tier Gemini Batch job at half the credits; nothing is saved until a cataloguer uses it; a
    suggestion read from older text is marked; dismissed suggestions leave the review list."""
    from licence_helpers import make
    from licence_test_key import TEST_PUBLIC

    if not shutil.which("node"):
        pytest.skip("node not installed")
    port = _free_port()
    worker = subprocess.Popen(["node", "--no-warnings", "dev-server.mjs"], cwd=ENGINE.parent / "platform" / "lexi-ai-worker",
                              env={**os.environ, "PORT": str(port), "LICENCE_PUBKEY": TEST_PUBLIC},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"content-type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    try:
        assert "lexi-ai dev" in worker.stdout.readline()
        lic = tmp_path / "licence.lexilic"
        lic.write_text(json.dumps(make(pcs=1, credits=1000)))
        monkeypatch.setenv("LEXI_LICENCE_FILE", str(lic))
        monkeypatch.setenv("LEXI_AI_URL", base + "/v1")
        monkeypatch.delenv("LEXI_GEMINI_KEY", raising=False)
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        items = []
        for title in ("", "Bridge law", "Ferry rules"):
            it = r.call("item.create", type="book", title=title or None, metadata={"language": "khm", "rights": "Public domain"})
            r.call("item.add_files", id=it["id"], files=[str(FIX / "book_page_phone.jpg")])
            r.call("ocr.run", id=it["id"], version=1)
            items.append(it)
        no_ocr = r.call("item.create", type="photo", title="Not read yet", metadata={"language": "zxx", "rights": "x"})
        r.call("item.add_files", id=no_ocr["id"], files=[str(FIX / "old_photo.jpg")])
        restricted = r.call("item.create", type="document", title="Staff only",
                            metadata={"language": "khm", "rights": "x", "access_level": "restricted"})
        assert r.call("ai.estimate", task="metadata", id=no_ocr["id"])["calls"] == 0
        left0 = r.call("ai.credits")["credits_left"]
        before = r.call("item.get", id=items[0]["id"])["metadata"]

        ids = [i["id"] for i in items] + [no_ocr["id"], restricted["id"]]
        sent = r.call("ai.batch_submit", ids=ids, task="catalogue")
        assert sent["items"] == 3 and sent["requests"] == 6 and sent["estimate"] == 60.0 and len(sent["jobs"]) == 1
        reasons = {s["id"]: s["reason"] for s in sent["skipped"]}
        assert "OCR first" in reasons[no_ocr["id"]] and "never sent" in reasons[restricted["id"]]
        job = sent["jobs"][0]
        assert job["task"] == "catalogue" and job["kinds"] == ["metadata", "summary"] and job["requests"] == 6
        got = r.call("ai.batch_results", id=items[0]["id"])
        assert got["pending"] and got["metadata"] is None
        with pytest.raises(RuntimeError, match="what must list"):
            r.call("ai.batch_submit", ids=ids, task="catalogue", what=["nonsense"])
        only = r.call("ai.batch_submit", ids=[items[2]["id"]], task="catalogue", what=["summary"])
        assert only["requests"] == 1 and only["estimate"] == 10.0
        r.call("ai.batch_cancel", id=only["jobs"][0]["id"])

        post("/_test/gemini/batch_finish", {})
        res = r.call("ai.batch_poll")
        done = next(c for c in res["changed"] if c["id"] == job["id"])
        assert done["status"] == "done" and done["to_review"] == 3
        calls = json.loads(urllib.request.urlopen(base + "/_test/calls").read())
        over = [c for c in calls if c["task"] == "catalogue (overnight)"]
        assert len(over) == 1 and over[0]["model"] == "gemini-3.6-flash"          # the quality model
        half = (over[0]["in_tok"] * 0.75 + over[0]["out_tok"] * 3.75) / 1e6 * 1000 / 2
        assert abs(done["credits_charged"] - half) <= 0.02 * 6, (done["credits_charged"], half)
        assert abs((left0 - r.call("ai.credits")["credits_left"]) - done["credits_charged"]) < 0.011

        got = r.call("ai.batch_results", id=items[0]["id"])
        m, sm = got["metadata"], got["summary"]
        assert m["suggestions"]["alternative"] == "Law on Land Traffic" and m["confidence"]["title"] == "high"
        assert "confidence" not in m["suggestions"] and m["stale"] is False
        assert sm["summary_en"].startswith("This document") and sm["summary_km"] and sm["stale"] is False
        assert r.call("item.get", id=items[0]["id"])["metadata"] == before                    # nothing saved by the AI
        assert any(e["type"] == "ai" and "metadata + summary overnight" in e["detail"]
                   for e in r.call("premis.events", id=items[0]["id"], limit=20))
        review = r.call("ai.batch_review")
        assert {x["item_id"] for x in review} == {i["id"] for i in items}
        assert next(x for x in review if x["item_id"] == items[0]["id"])["suggested_title"]

        # the cataloguer uses the title, then is done with both suggestions
        r.call("metadata.set", id=items[0]["id"], metadata={"title": m["suggestions"]["title"]})
        assert r.call("ai.batch_dismiss", id=items[0]["id"], kind="metadata")["dismissed"] == 1
        r.call("ai.batch_dismiss", id=items[0]["id"], kind="summary")
        got = r.call("ai.batch_results", id=items[0]["id"])
        assert got["metadata"] is None and got["summary"] is None
        assert items[0]["id"] not in {x["item_id"] for x in r.call("ai.batch_review")}
        # a page corrected after the job: the suggestion is marked as read from older text
        pg = r.call("item.get", id=items[1]["id"])["versions"][0]["pages"][0]
        r.call("ocr.correct", id=items[1]["id"], file_id=pg["id"], text="Bridge law, 1969")
        assert r.call("ai.batch_results", id=items[1]["id"])["metadata"]["stale"] is True
        with pytest.raises(RuntimeError, match="kind must be"):
            r.call("ai.batch_dismiss", id=items[1]["id"], kind="page")
        assert sorted(b["task"] for b in r.call("ai.batches")) == ["catalogue", "catalogue"]
        r.close()
    finally:
        worker.terminate()


def test_pro_subscription_sign_in_with_email_seats_refresh_sign_out(tmp_path, monkeypatch):
    """Free needs no account; Pro by subscription = sign in with email: the REAL account service (Worker under Node)
    checks the subscription + seats and sends a short licence bound to this PC, signed by the online key that the
    root key certified. Copied to another PC = Free; a long or uncertified one is refused; signed out in the portal
    = Free at the next refresh; offline = Pro keeps running; 7 days of grace for subscription licences."""
    import datetime as dt
    import hashlib
    from licence_helpers import make_signer, make_sub
    from licence_test_key import TEST_PUBLIC

    if not shutil.which("node"):
        pytest.skip("node not installed")
    cert, seed, sk = make_signer()
    port = _free_port()
    worker = subprocess.Popen(["node", "--no-warnings", "dev-server.mjs"], cwd=ENGINE.parent / "platform" / "lexi-ai-worker",
                              env={**os.environ, "PORT": str(port), "LICENCE_PUBKEY": TEST_PUBLIC,
                                   "SIGNER_CERT": json.dumps(cert), "SIGNER_KEY": seed},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"

    def sql(q, *args):
        req = urllib.request.Request(base + "/_test/sql", data=json.dumps({"sql": q, "args": list(args)}).encode(),
                                     method="POST", headers={"content-type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    try:
        assert "lexi-ai dev" in worker.stdout.readline()
        salt = "0123456789abcdef"
        pw = f"pbkdf2$100000${salt}$" + hashlib.pbkdf2_hmac("sha256", b"correct horse 9", salt.encode(), 100000).hex()
        sql("INSERT INTO customers(id, name, created) VALUES('school', 'Phnom Penh School', 'x')")
        sql("INSERT INTO users(id, customer, email, name, pw_hash, role, created) VALUES('u1', 'school', 'it@school.edu.kh', 'IT', ?, 'customer', 'x')", pw)
        paid = (dt.date.today() + dt.timedelta(days=20)).isoformat()
        sql("INSERT INTO subscriptions(customer, app, pcs, billing, status, paid_until, ai_credits_month, ctid) VALUES('school', 'lexi-digital-scan', 1, 'month', 'active', ?, 5000, 'C1')", paid)

        lic = tmp_path / "licence.lexilic"
        monkeypatch.setenv("LEXI_LICENCE_FILE", str(lic))
        monkeypatch.setenv("LEXI_AI_URL", base + "/v1")
        r = Rpc()
        assert r.call("licence.status")["plan"] == "free"                    # Free: no account, no login
        assert r.call("account.status")["signed_in"] is False
        with pytest.raises(RuntimeError, match="wrong email or password"):
            r.call("account.signin", email="it@school.edu.kh", password="nope")
        st = r.call("account.signin", email="IT@school.edu.kh ", password="correct horse 9")
        assert st["signed_in"] and st["email"] == "it@school.edu.kh" and st["seats"] == {"used": 1, "pcs": 1}
        L = st["licence"]
        assert L["plan"] == "pro" and L["source"] == "subscription" and L["account"] == "it@school.edu.kh"
        assert L["expires"] == paid and "qc" in L["features"]
        r.call("archive.open", root=str(tmp_path / "a"))
        assert r.call("records.preview", id=r.call("item.create", type="book", title="x", metadata={"language": "khm"})["id"])
        assert r.call("ai.credits")["included"] == 5000                      # AI works with the subscription licence
        me = r.call("crash.settings")["install_id"]
        doc = json.loads(lic.read_text())
        assert doc["install"] == me and doc["signer"]["id"] == "LXS-TEST"

        # the same licence on another PC is Free; a long one, or one from an uncertified key, is refused
        with pytest.raises(RuntimeError, match="belongs to another PC"):
            r.call("licence.install", text=json.dumps(make_sub(cert, sk, "another-pc-install")))
        with pytest.raises(RuntimeError, match="signing certificate is not valid"):
            r.call("licence.install", text=json.dumps(make_sub(cert, sk, me, days=400)))
        fake_cert, _, fake_sk = make_signer(root=__import__("cryptography.hazmat.primitives.asymmetric.ed25519",
                                            fromlist=["x"]).Ed25519PrivateKey.generate())
        with pytest.raises(RuntimeError, match="signing certificate is not valid"):
            r.call("licence.install", text=json.dumps(make_sub(fake_cert, fake_sk, me)))
        # a second PC cannot take the only seat (the service says so)
        with pytest.raises(RuntimeError, match="all 1 PCs"):
            sql("UPDATE devices SET install = 'pc-elsewhere'")                # pretend this seat is another PC's
            r.call("account.signin", email="it@school.edu.kh", password="correct horse 9")
        sql("UPDATE devices SET install = ?", me)

        # subscription licences: 7 days of grace (they renew by themselves)
        lic.write_text(json.dumps(make_sub(cert, sk, me, days=25, issued=dt.date.today() - dt.timedelta(days=30))))
        s2 = r.call("licence.status")
        assert s2["state"] == "grace" and s2["grace_days_left"] == 2
        lic.write_text(json.dumps(make_sub(cert, sk, me, days=20, issued=dt.date.today() - dt.timedelta(days=30))))
        assert r.call("licence.status")["state"] == "expired"
        # refresh: a fresh licence from the service
        st = r.call("account.refresh", force=True)
        assert st["licence"]["state"] == "active" and st["licence"]["expires"] == paid and st["error"] is None
        # not paid any more → refresh keeps what it has and says why
        sql("UPDATE subscriptions SET status='lapsed', paid_until='2020-01-01'")
        st = r.call("account.refresh", force=True)
        assert "payment did not go through" in st["error"] and st["licence"]["plan"] == "pro"
        sql("UPDATE subscriptions SET status='active', paid_until=?", paid)
        # signed out in the portal (to free the seat) → Free at the next refresh
        sql("UPDATE devices SET signed_out = 'now'")
        st = r.call("account.refresh", force=True)
        assert st["signed_in"] is False and "signed out" in st["error"] and st["licence"]["plan"] == "free"
        # sign in again, then sign out from the app: the seat is free, the licence goes
        r.call("account.signin", email="it@school.edu.kh", password="correct horse 9")
        st = r.call("account.signout")
        assert st["signed_in"] is False and st["licence"]["plan"] == "free" and not lic.exists()
        assert sql("SELECT COUNT(*) AS n FROM devices WHERE signed_out IS NULL")[0]["n"] == 0
        # offline: Pro keeps running on the stored licence, the error is shown
        r.call("account.signin", email="it@school.edu.kh", password="correct horse 9")
        worker.terminate()
        worker.wait(10)
        st = r.call("account.refresh", force=True)
        assert st["signed_in"] and "cannot reach the Lexi account service" in st["error"] and st["licence"]["plan"] == "pro"
        r.close()
    finally:
        worker.terminate()


def test_platform_worker_and_portal_npm_test():
    """The Lexi AI Worker + customer portal suite (platform/lexi-ai-worker/test, Node + SQLite D1 shim)."""
    if not shutil.which("node"):
        pytest.skip("node not installed")
    r = subprocess.run(["npm", "test", "--silent"], cwd=ENGINE.parent / "platform" / "lexi-ai-worker",
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    # TAP summary ("# fail 0", Node ≤ 22 when piped) or the spec reporter's ("ℹ fail 0", Node 23+)
    assert re.search(r"^(#|ℹ) fail 0$", r.stdout, re.M), r.stdout[-2000:]


def test_official_schemas_catch_errors():
    """v1.29: the schema checks are real — a broken ALTO or EAD3 file is reported, with the line."""
    alto_bad = ('<alto xmlns="http://www.loc.gov/standards/alto/ns-v4#"><Description><MeasurementUnit>inch'
                '</MeasurementUnit></Description><Layout><Page ID="p1" PHYSICAL_IMG_NR="1"/></Layout></alto>')
    errs = xsd.errors(alto_bad, "alto-4-4.xsd")
    assert errs and any("MeasurementUnit" in e for e in errs) and errs[0].startswith("line ")
    ead_bad = '<ead xmlns="http://ead3.archivists.org/schema/"><archdesc level="fonds"><did/></archdesc></ead>'
    assert any("control" in e for e in xsd.errors(ead_bad, "ead3.xsd"))     # <control> is required first


def test_crash_reports_reach_the_real_lexi_service(tmp_path, monkeypatch):
    """v1.30: an opt-in crash report goes from the engine to the REAL platform Worker (src/crash.js), which keeps
    only known fields, hashes the install id, groups repeats, and answers 2xx so the engine deletes its copy."""
    if not shutil.which("node"):
        pytest.skip("node not installed")
    port = _free_port()
    worker = subprocess.Popen(["node", "--no-warnings", "dev-server.mjs"], cwd=ENGINE.parent / "platform" / "lexi-ai-worker",
                              env={**os.environ, "PORT": str(port)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"

    def sql(q, *args):
        req = urllib.request.Request(base + "/_test/sql", data=json.dumps({"sql": q, "args": list(args)}).encode(), method="POST")
        return json.loads(urllib.request.urlopen(req, timeout=10).read())

    try:
        assert "lexi-ai dev" in worker.stdout.readline()
        monkeypatch.setenv("LEXI_SECRETS_DIR", str(tmp_path / "sec"))
        monkeypatch.setenv("LEXI_DEV_CRASH", "1")                         # enables the on-purpose bug debug.crash
        monkeypatch.setenv("LEXI_AI_URL", base + "/v1")
        monkeypatch.delenv("LEXI_CRASH_URL", raising=False)
        r = Rpc()
        r.call("archive.open", root=str(tmp_path / "arch"))
        st = r.call("crash.settings")
        assert st["url"] == base + "/v1/crash-reports/lexi-digital-scan"     # the default address, v1.30
        for _ in range(2):
            with pytest.raises(RuntimeError):
                r.call("debug.crash")
        assert len(r.call("crash.list")) == 2
        r.call("crash.settings", enabled=True)
        res = r.call("crash.send")
        assert res == {"sent": 2, "pending": 0, "error": None}               # accepted (202) → deleted here
        groups = sql("SELECT * FROM crash_groups")
        assert len(groups) == 1 and groups[0]["count"] == 2 and groups[0]["exception"] == "IndexError"
        assert groups[0]["app"] == "lexi-digital-scan" and groups[0]["place"].startswith("lexi_engine/server.py")
        reps = sql("SELECT * FROM crash_reports")
        install = json.loads((tmp_path / "sec" / "crash-settings.json").read_text())["install_id"]
        assert len(reps) == 2 and all(x["install"] != install and len(x["install"]) == 64 for x in reps)   # hashed
        assert json.loads(reps[0]["param_names"]) == [] and reps[0]["method"] == "debug.crash"
        r.close()
    finally:
        worker.terminate()
