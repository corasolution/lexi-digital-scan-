"""Generate realistic test captures: a Khmer/English book page shot at an angle with
uneven light on a dark desk, a faded/dusty old photo, and a low-quality scanned PDF."""
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "fixtures")
OUT.mkdir(parents=True, exist_ok=True)
def _font(*candidates: str) -> str:
    """First font that exists: the Linux CI fonts, then macOS / Windows equivalents."""
    for c in candidates:
        if c and Path(c).is_file():
            return c
    raise FileNotFoundError("no font for the fixtures — tried: " + ", ".join(c for c in candidates if c))


import os  # noqa: E402

KM = _font(os.environ.get("LEXI_FIXTURE_KM_FONT", ""),
           "/usr/share/fonts/truetype/ttf-khmeros/KhmerOSsiemreap.ttf",
           str(Path(__file__).resolve().parents[1] / "lexi_engine" / "fonts" / "NotoSansKhmer.ttf"))  # bundled (OFL)
EN = _font(os.environ.get("LEXI_FIXTURE_EN_FONT", ""),
           "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
           "/System/Library/Fonts/Supplemental/Georgia.ttf", "C:/Windows/Fonts/georgia.ttf")
rng = np.random.default_rng(7)

KHMER = [
    "ច្បាប់ស្តីពីចរាចរណ៍ផ្លូវគោក",
    "មាត្រា ១២ អ្នកបើកបរយានយន្តគ្រប់ប្រភេទ",
    "ត្រូវគោរពសញ្ញាចរាចរណ៍ និងល្បឿនកំណត់",
    "នៅលើផ្លូវសាធារណៈ។",
]
ENGLISH = [
    "Law on Land Traffic, 1972",
    "Article 12. Drivers of all vehicles shall obey",
    "traffic signs and speed limits on public roads.",
    "Ministry of Public Works and Transport",
]


def page_image(w=1700, h=2300):
    im = Image.new("RGB", (w, h), (236, 226, 204))
    d = ImageDraw.Draw(im)
    fk = ImageFont.truetype(KM, 58, layout_engine=ImageFont.Layout.RAQM)
    fe = ImageFont.truetype(EN, 46)
    y = 160
    for line in KHMER:
        d.text((140, y), line, font=fk, fill=(45, 38, 30))
        y += 120
    y += 60
    for line in ENGLISH:
        d.text((140, y), line, font=fe, fill=(40, 36, 32))
        y += 90
    return np.array(im)[:, :, ::-1].copy()


def photographed(page):
    h, w = page.shape[:2]
    W, H = 3000, 2600
    desk = np.full((H, W, 3), (40, 48, 58), np.uint8)
    desk = cv2.add(desk, rng.integers(0, 18, desk.shape, dtype=np.uint8))
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = np.float32([[760, 180], [2290, 260], [2380, 2420], [640, 2330]])  # perspective + ~3° skew
    m = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(page, m, (W, H))
    mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), m, (W, H))
    out = desk.copy()
    out[mask > 0] = warped[mask > 0]
    # uneven light / shadow from the phone
    yy, xx = np.mgrid[0:H, 0:W]
    light = 1.0 - 0.45 * np.clip((xx - 1400) / 1600.0, 0, 1) * np.clip((yy - 900) / 1700.0, 0, 1)
    out = np.clip(out * light[..., None], 0, 255).astype(np.uint8)
    out = cv2.GaussianBlur(out, (3, 3), 0)
    noise = rng.normal(0, 6, out.shape)
    return np.clip(out + noise, 0, 255).astype(np.uint8)


def old_photo(w=1600, h=1100):
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = (160, 170, 175)
    cv2.rectangle(img, (0, int(h * 0.62)), (w, h), (90, 100, 95), -1)  # ground
    cv2.rectangle(img, (200, 380), (700, 700), (70, 75, 80), -1)       # building
    cv2.rectangle(img, (900, 300), (1350, 700), (110, 100, 95), -1)
    for x in range(260, 680, 90):
        cv2.rectangle(img, (x, 440), (x + 40, 520), (200, 210, 220), -1)
    cv2.circle(img, (1300, 180), 70, (235, 240, 245), -1)
    img = cv2.GaussianBlur(img, (0, 0), 2)
    # fade + yellow cast + low contrast
    f = img.astype(np.float32) * 0.55 + 90
    f[..., 0] *= 0.78  # less blue -> yellow
    f[..., 2] *= 1.05
    f += rng.normal(0, 10, f.shape)
    img = np.clip(f, 0, 255).astype(np.uint8)
    # dust specks + scratches
    for _ in range(140):
        cv2.circle(img, (int(rng.integers(0, w)), int(rng.integers(0, h))), int(rng.integers(1, 3)),
                   (245, 245, 240) if rng.random() < .6 else (25, 25, 25), -1)
    for _ in range(5):
        x = int(rng.integers(0, w))
        cv2.line(img, (x, 0), (x + int(rng.integers(-60, 60)), h), (230, 230, 225), 1)
    return img


if __name__ == "__main__":
    p = page_image()
    cv2.imwrite(str(OUT / "book_page_phone.jpg"), photographed(p), [cv2.IMWRITE_JPEG_QUALITY, 90])
    cv2.imwrite(str(OUT / "book_page_2_phone.jpg"), photographed(np.ascontiguousarray(p[:, ::1])),
                [cv2.IMWRITE_JPEG_QUALITY, 90])
    cv2.imwrite(str(OUT / "old_photo.jpg"), old_photo(), [cv2.IMWRITE_JPEG_QUALITY, 88])
    # low-quality scanned PDF: grey, noisy, slightly rotated
    bad = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
    bad = cv2.warpAffine(bad, cv2.getRotationMatrix2D((850, 1150), 1.8, 1), (1700, 2300),
                         borderValue=200)
    bad = np.clip(bad * 0.7 + 50 + rng.normal(0, 14, bad.shape), 0, 255).astype(np.uint8)
    bad = cv2.resize(bad, None, fx=0.6, fy=0.6)
    Image.fromarray(bad).save(OUT / "bad_scan.pdf", "PDF", resolution=180)
    print("fixtures in", OUT)


def more_text_page(w=1500, h=2100, seed=0):
    r = np.random.default_rng(seed)
    im = Image.new("RGB", (w, h), (238, 230, 210))
    d = ImageDraw.Draw(im)
    fk = ImageFont.truetype(KM, 46, layout_engine=ImageFont.Layout.RAQM)
    fe = ImageFont.truetype(EN, 38)
    words = ["traffic", "vehicle", "road", "speed", "driver", "signal", "license", "lane", "public", "transport",
             "ministry", "article", "safety", "permit", "highway", "bridge"]
    y = 140
    d.text((120, y), KHMER[1], font=fk, fill=(40, 34, 28))
    y += 110
    while y < h - 160:
        line = " ".join(r.choice(words) for _ in range(9)).capitalize() + "."
        d.text((120, y), line, font=fe, fill=(42, 38, 34))
        y += 64
    return np.array(im)[:, :, ::-1].copy()


def curl(img, amp=0.035):
    """Page curl: lines bow downward more strongly towards the gutter (right edge)."""
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    t = xx / w
    shift = amp * h * (t ** 2.2) * (0.6 + 0.4 * np.sin(np.pi * yy / h))
    return cv2.remap(img, xx, yy - shift, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


if __name__ == "__main__":
    left = more_text_page(seed=1)
    right = more_text_page(seed=2)
    spread = np.hstack([left, right]).astype(np.float32)
    W = spread.shape[1]
    xx = np.arange(W)
    shadow = 1 - 0.38 * np.exp(-((xx - W / 2) / (W * 0.02)) ** 2)  # binding shadow
    spread = np.clip(spread * shadow[None, :, None], 0, 255).astype(np.uint8)
    cv2.imwrite(str(OUT / "book_spread.jpg"), spread, [cv2.IMWRITE_JPEG_QUALITY, 90])
    cv2.imwrite(str(OUT / "curled_page.jpg"), curl(more_text_page(seed=3)), [cv2.IMWRITE_JPEG_QUALITY, 92])
    print("spread + curl fixtures")
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        Image.open(OUT / "book_page_phone.jpg").save(OUT / "book_page_iphone.heic", quality=80)
        print("heic fixture")
    except ImportError:
        pass
    except (KeyError, ValueError, RuntimeError):
        # decode-only pillow-heif (scripts/build-heif-decoder.sh) has no HEVC encoder: make this
        # fixture in a dev env with the PyPI wheel; the release venv only needs to READ it
        print("heic fixture skipped (decode-only pillow-heif)")
    try:  # a minimal LinearRaw DNG (16-bit linear light + colour matrix) — what a tethered camera / converter writes
        import tifffile

        src = np.asarray(Image.open(OUT / "book_page_phone.jpg").convert("RGB").resize((1500, 1300)))
        lin = ((src / 255.0) ** 2.2 * 65535).astype(np.uint16)
        srat = lambda vals: [x for v in vals for x in (int(round(v * 10000)), 10000)]  # noqa: E731
        xyz_to_srgb = [3.2406, -1.5372, -0.4986, -0.9689, 1.8758, 0.0415, 0.0557, -0.2040, 1.0570]
        tifffile.imwrite(OUT / "camera_raw.dng", lin, photometric=34892, planarconfig="contig", metadata=None,
                         software="Lexi test", subfiletype=0, extratags=[
                             (50706, "B", 4, (1, 4, 0, 0), True), (50707, "B", 4, (1, 1, 0, 0), True),
                             (50708, "s", 0, "Lexi Test Camera", True), (50721, "2i", 9, srat(xyz_to_srgb), True),
                             (50728, "2I", 3, [1, 1, 1, 1, 1, 1], True), (50778, "H", 1, 21, True),
                             (50717, "I", 1, 65535, True), (50714, "H", 1, 0, True)])
        print("dng fixture")
    except ImportError:
        print("dng fixture skipped (pip install tifffile)")
