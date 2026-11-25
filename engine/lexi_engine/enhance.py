"""Image enhancement profiles for Lexi Scan.

Every function takes and returns a BGR uint8 numpy array. Nothing here touches
disk or the catalog: originals are never modified, callers write the result as
a new version.

Profiles
- document / book : page detect + warp, deskew, shadow flattening, CLAHE, denoise
- photo           : colour balance (fade repair), denoise, CLAHE on L, dust/scratch
                    inpaint, unsharp, optional 2x upscale
- map             : page detect + warp, per-channel illumination flattening,
                    gentle colour balance, sharpen (keeps colour, never binarises)
"""
from __future__ import annotations

import cv2
import numpy as np

# ---------------------------------------------------------------- geometry


def order_quad(pts: np.ndarray) -> np.ndarray:
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]],
                    dtype=np.float32)  # tl, tr, br, bl


def detect_page(img: np.ndarray, min_area_ratio: float = 0.2, supported_only: bool = False):
    """Return the 4 page corners (tl,tr,br,bl) in image coords, or None.
    supported_only: only an outline whose every side lies on real image edges (the capture-time
    crop uses it, so an uncertain outline — e.g. one page of a spread — never cuts a shot).

    Works on a downscaled copy for speed. Used both for live camera preview
    (auto-crop overlay) and for the warp step.
    """
    h, w = img.shape[:2]
    scale = 800.0 / max(h, w) if max(h, w) > 800 else 1.0
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else img
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    best = None
    best_area = min_area_ratio * small.shape[0] * small.shape[1]
    for edges in (cv2.Canny(gray, 50, 150),
                  cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]):
        edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)
        cnts, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:5]:
            peri = cv2.arcLength(c, True)
            approx = cv2.approxPolyDP(c, 0.02 * peri, True)
            area = cv2.contourArea(approx)
            if len(approx) == 4 and area > best_area and cv2.isContourConvex(approx):
                best, best_area = approx, area
        if best is not None:
            break
    contour = None if best is None else order_quad(best.reshape(4, 2))
    region = _detect_page_region(small, gray, min_area_ratio) if contour is None else None
    # A white book on a light desk next to a white lamp: the contour / region outline swallows the
    # lamp and runs to the frame edge. Score every candidate — incl. quads from the page's long
    # straight edges — by how much of each side lies on a real image edge (a side along the frame
    # border or across the desk has none) and keep the largest well-supported one.
    quad = _best_supported_quad(gray, [q for q in (contour, region) if q is not None], min_area_ratio, small)
    if quad is None and not supported_only:
        quad = contour if contour is not None else region  # nothing well supported: as before
    if quad is None:
        return None
    quad = order_quad(quad / scale)
    # Reject "page" == whole frame (nothing to crop)
    frame_area = h * w
    if cv2.contourArea(quad) > 0.98 * frame_area:
        return None
    return quad


EDGE_SUPPORT_MIN = 0.45  # every side of an accepted outline lies on an image edge for ≥ 45 % of its length


def _edge_dist(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    v = float(np.median(gray))
    edges = cv2.Canny(gray, int(max(10, 0.5 * v)), int(min(255, 1.2 * v + 30)))
    dist = cv2.distanceTransform(255 - cv2.dilate(edges, np.ones((3, 3), np.uint8)), cv2.DIST_L2, 3)
    return edges, dist


def _side_support(quad: np.ndarray, dist: np.ndarray) -> list[float]:
    """Per side: share of its length within 3 px of an image edge (points on the frame border count 0)."""
    h, w = dist.shape
    out = []
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        t = np.linspace(0.05, 0.95, max(8, int(np.linalg.norm(b - a) / 2)))[:, None]
        p = a + (b - a) * t
        x = np.clip(p[:, 0].round().astype(int), 0, w - 1)
        y = np.clip(p[:, 1].round().astype(int), 0, h - 1)
        inside = (p[:, 0] > 2) & (p[:, 0] < w - 3) & (p[:, 1] > 2) & (p[:, 1] < h - 3)
        out.append(float(((dist[y, x] <= 3) & inside).mean()))
    return out


def _line_quads(edges: np.ndarray, min_area: float) -> list[np.ndarray]:
    """Quads from pairs of long near-horizontal and near-vertical edge lines (Hough)."""
    import itertools

    h, w = edges.shape
    segs = cv2.HoughLinesP(edges, 1, np.pi / 360, threshold=60, minLineLength=int(0.2 * min(h, w)),
                           maxLineGap=int(0.03 * max(h, w)))
    if segs is None:
        return []
    segs = segs.reshape(-1, 4).astype(np.float32)
    length = np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1])
    ang = np.degrees(np.arctan2(segs[:, 3] - segs[:, 1], segs[:, 2] - segs[:, 0])) % 180

    def pick(ok, horizontal: bool) -> list[int]:
        chosen: list[int] = []
        tol = 0.025 * (h if horizontal else w)
        for i in np.argsort(-length):
            if not ok(i):
                continue
            off = (segs[i][1] + segs[i][3]) / 2 if horizontal else (segs[i][0] + segs[i][2]) / 2
            same = any(abs(off - ((segs[j][1] + segs[j][3]) / 2 if horizontal else (segs[j][0] + segs[j][2]) / 2)) < tol
                       and abs(ang[i] - ang[j]) < 6 for j in chosen)
            if not same:  # text baselines give dozens of near-copies of one line
                chosen.append(i)
            if len(chosen) == 12:
                break
        return chosen

    def meet(l1, l2):
        (x1, y1, x2, y2), (x3, y3, x4, y4) = l1, l2
        d = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if abs(d) < 1e-6:
            return None
        a, b = x1 * y2 - y1 * x2, x3 * y4 - y3 * x4
        return np.array([(a * (x3 - x4) - (x1 - x2) * b) / d, (a * (y3 - y4) - (y1 - y2) * b) / d], np.float32)

    hor = pick(lambda i: min(ang[i], 180 - ang[i]) < 30, True)
    ver = pick(lambda i: abs(ang[i] - 90) < 30, False)
    out = []
    for t, b in itertools.combinations(hor, 2):
        for l, r in itertools.combinations(ver, 2):
            pts = [meet(segs[t], segs[l]), meet(segs[t], segs[r]), meet(segs[b], segs[r]), meet(segs[b], segs[l])]
            if any(p is None for p in pts):
                continue
            q = order_quad(np.array(pts))
            if not cv2.isContourConvex(q.reshape(-1, 1, 2)):
                continue
            if (q[:, 0] < -0.02 * w).any() or (q[:, 0] > 1.02 * w).any() or (q[:, 1] < -0.02 * h).any() or (q[:, 1] > 1.02 * h).any():
                continue
            if min_area < cv2.contourArea(q) < 0.97 * w * h:
                out.append(q)
    return out


GRABCUT_IOU_MIN = 0.8  # a candidate must cover the same area as the colour region (intersection / union)
GRABCUT_IOU_TIE = 0.03  # overlaps this close count as equal…
GRABCUT_EDGE_MARGIN = 0.03  # …and a rival wins only with CLEARLY better edges (a crease just inside the top edge must not)


def _angles_ok(q: np.ndarray, lo: float = 55, hi: float = 125) -> bool:
    """A page photographed from above keeps corners near 90° even at an angle; steep diagonals are
    lines inside the picture (a dress, an arm), not the page edge."""
    for i in range(4):
        v1, v2 = q[i - 1] - q[i], q[(i + 1) % 4] - q[i]
        cos = float(np.dot(v1, v2) / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-9))
        if not lo <= np.degrees(np.arccos(np.clip(cos, -1, 1))) <= hi:
            return False
    return True


def _grabcut_mask(small: np.ndarray):
    """The page as a COLOUR region (GrabCut from the central rectangle, at ≤ 256 px, 3 rounds): a
    blue cover on brown wood has the same grey level as the desk, so grey thresholds miss it.
    Filled largest component at `small` size, or None when it is tiny or the whole frame."""
    h, w = small.shape[:2]
    s = min(1.0, 256.0 / max(h, w))
    im = cv2.resize(small, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else small
    H, W = im.shape[:2]
    m = max(2, int(0.04 * max(H, W)))
    mask = np.zeros((H, W), np.uint8)
    try:
        cv2.grabCut(im, mask, (m, m, W - 2 * m, H - 2 * m), np.zeros((1, 65), np.float64),
                    np.zeros((1, 65), np.float64), 3, cv2.GC_INIT_WITH_RECT)
    except cv2.error:
        return None
    fg = np.where((mask == 1) | (mask == 3), 255, 0).astype(np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(fg)
    if n < 2:
        return None
    big = np.where(lab == 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA])), 255, 0).astype(np.uint8)
    cnts, _ = cv2.findContours(big, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(big)
    cv2.drawContours(filled, cnts, -1, 255, cv2.FILLED)
    if not 0.12 * H * W <= cv2.countNonZero(filled) <= 0.95 * H * W:
        return None
    return cv2.resize(filled, (w, h), interpolation=cv2.INTER_NEAREST) if s < 1 else filled


def _best_supported_quad(gray: np.ndarray, extra: list[np.ndarray], min_area_ratio: float, small: np.ndarray | None = None):
    """The best outline among the contour/region results and quads from long straight edges.
    With a colour region (GrabCut, when `small` is given): the candidate that covers the same area
    best (IoU ≥ GRABCUT_IOU_MIN), edge support as tie-breaker — so a straight-edge quad on the real
    page edge beats both the rough colour outline and strong straight lines INSIDE a picture cover.
    Without one: the largest candidate whose every side lies on image edges (area × mean support²).
    Candidates with steep corners are dropped either way (`_angles_ok`)."""
    edges, dist = _edge_dist(gray)
    sa = float(gray.shape[0] * gray.shape[1])
    cands = list(extra) + _line_quads(edges, min_area_ratio * sa)
    fg = _grabcut_mask(small) if small is not None else None
    best = None
    if fg is not None:
        cnts, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        g = _max_area_quad(cv2.convexHull(max(cnts, key=cv2.contourArea)))
        if g is not None:
            cands.append(order_quad(g))
        fga = cv2.countNonZero(fg)
        scored = []
        for q in cands:
            if not _angles_ok(q):
                continue
            qm = np.zeros_like(fg)
            cv2.fillConvexPoly(qm, q.astype(np.int32), 255)
            inter = cv2.countNonZero(cv2.bitwise_and(qm, fg))
            iou = inter / (cv2.countNonZero(qm) + fga - inter + 1e-9)
            if iou >= GRABCUT_IOU_MIN:
                sides = _side_support(q, dist)
                scored.append((iou, (float(np.mean(sides)) + min(sides)) / 2, q))
        if scored:
            # best overlap, unless a near-equal one (within GRABCUT_IOU_TIE) has clearly better edges. A white
            # lamp as white as the cover joins the colour region, so the outline that takes it in overlaps
            # a little MORE; its top side runs across the desk, though, so it loses on edges (25 Nov 2026).
            first = max(scored, key=lambda r: r[0])
            rivals = [r for r in scored if r[0] >= first[0] - GRABCUT_IOU_TIE and r[1] >= first[1] + GRABCUT_EDGE_MARGIN]
            best = (0.0, (max(rivals, key=lambda r: r[1]) if rivals else first)[2])
        if best is not None:
            return best[1]
    for q in sorted(cands, key=cv2.contourArea, reverse=True):
        if best is not None and cv2.contourArea(q) / sa <= best[0]:
            break  # score ≤ area share (support ≤ 1): no smaller quad can win — same result, far fewer checks
        if not _angles_ok(q):
            continue
        sides = _side_support(q, dist)
        if min(sides) < EDGE_SUPPORT_MIN:
            continue
        score = cv2.contourArea(q) / sa * float(np.mean(sides)) ** 2
        if best is None or score > best[0]:
            best = (score, q)
    return None if best is None else best[1]


def _max_area_quad(hull: np.ndarray):
    """The 4 hull vertices enclosing the largest area (a clipped or covered corner, e.g. a
    sticker or a finger, then costs only that corner instead of the whole outline)."""
    import itertools

    pts = hull.reshape(-1, 2).astype(np.float32)
    peri = cv2.arcLength(pts.reshape(-1, 1, 2), True)
    eps = 0.004
    while len(pts) > 24:  # ≤ 10,626 combinations
        pts = cv2.approxPolyDP(hull.reshape(-1, 1, 2).astype(np.float32), eps * peri, True).reshape(-1, 2)
        eps *= 1.5
    if len(pts) < 4:
        return None
    # all 4-vertex combinations at once (hull order keeps each one a simple polygon): shoelace area
    idx = np.array(list(itertools.combinations(range(len(pts)), 4)))
    q = pts[idx]  # (n, 4, 2)
    x, y = q[..., 0].astype(np.float64), q[..., 1].astype(np.float64)
    area = 0.5 * np.abs((x * np.roll(y, -1, axis=1)).sum(1) - (y * np.roll(x, -1, axis=1)).sum(1))
    return q[int(np.argmax(area))]


def _detect_page_region(small: np.ndarray, gray: np.ndarray, min_area_ratio: float):
    """Fallback when no clean 4-sided contour exists — a book cover on a cluttered desk
    (its edge merges with a laptop or a cup) or held up to a webcam. Segments the page as a
    REGION (bright / dark by Otsu, or closed edges), fills its holes (text, pictures),
    cuts thin bridges to neighbouring objects, and fits the largest quad inside its hull.
    Returns corners in `small` coordinates, or None."""
    sh, sw = gray.shape[:2]
    sa = float(sh * sw)
    r = max(5, int(0.025 * max(sh, sw))) | 1
    ell = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (r, r))

    def filled(m):
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        f = np.zeros_like(m)
        cv2.drawContours(f, cnts, -1, 255, cv2.FILLED)
        return cv2.morphologyEx(f, cv2.MORPH_OPEN, ell)

    otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
    edges = cv2.morphologyEx(cv2.Canny(gray, 40, 120), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    best = None
    for m in (filled(otsu), filled(255 - otsu), filled(edges)):
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:4]:
            if cv2.contourArea(c) < min_area_ratio * sa:
                break
            hull = cv2.convexHull(c)
            q = _max_area_quad(hull)
            if q is None:
                continue
            q = order_quad(q)
            qa = cv2.contourArea(q)
            if not (min_area_ratio * sa < qa < 0.95 * sa):
                continue
            qm = np.zeros_like(gray)
            cv2.fillConvexPoly(qm, q.astype(np.int32), 255)
            inside = cv2.countNonZero(cv2.bitwise_and(qm, m)) / max(cv2.countNonZero(qm), 1)
            spill = cv2.contourArea(hull) / qa  # region reaching far beyond the quad = not a page
            touch = sum([q[:, 0].min() < 3, q[:, 1].min() < 3, q[:, 0].max() > sw - 4, q[:, 1].max() > sh - 4])
            if inside < 0.85 or spill > 1.2 or touch >= 3:  # 3+ frame sides = background
                continue
            score = qa * inside ** 2 / spill ** 2
            if best is None or score > best[0]:
                best = (score, q)
    return None if best is None else best[1]


def warp_quad(img: np.ndarray, quad) -> np.ndarray:
    quad = order_quad(quad)
    tl, tr, br, bl = quad
    width = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
    height = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
    dst = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(quad, dst)
    return cv2.warpPerspective(img, m, (width, height), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_REPLICATE)


def estimate_skew(gray: np.ndarray) -> float:
    """Skew angle in degrees (text lines), range +-15. 0 if unsure."""
    h, w = gray.shape
    scale = 1500.0 / max(h, w) if max(h, w) > 1500 else 1.0
    g = cv2.resize(gray, None, fx=scale, fy=scale) if scale < 1 else gray
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3)))
    lines = cv2.HoughLinesP(bw, 1, np.pi / 720, threshold=100,
                            minLineLength=g.shape[1] // 6, maxLineGap=20)
    if lines is None:
        return 0.0
    angles = []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        a = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        if abs(a) < 15:
            angles.append(a)
    if len(angles) < 3:
        return 0.0
    return float(np.median(angles))


def rotate(img: np.ndarray, angle: float) -> np.ndarray:
    if abs(angle) < 0.1:
        return img
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    return cv2.warpAffine(img, m, (nw, nh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


# ---------------------------------------------------------------- tone / colour


def flatten_illumination(img: np.ndarray, kernel: int = 0) -> np.ndarray:
    """Remove shadows / uneven lighting by dividing by an estimated background."""
    h, w = img.shape[:2]
    k = kernel or max(15, (min(h, w) // 25) | 1)
    out = []
    for ch in cv2.split(img):
        bg = cv2.dilate(ch, np.ones((7, 7), np.uint8))
        bg = cv2.medianBlur(bg, k if k % 2 else k + 1)
        norm = cv2.divide(ch, bg, scale=255)
        out.append(norm)
    return cv2.merge(out)


COLOUR_PAGE_MIN = 0.03  # share of clearly coloured pixels: text pages measure ~0.000, covers 0.07–0.11


def colour_share(img: np.ndarray) -> float:
    """Share of pixels with clear colour (Lab chroma > 25) — tells a cover / illustrated page
    from a text page, whose ink and paper are near neutral."""
    s = min(1.0, 600.0 / max(img.shape[:2]))
    sm = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img
    lab = cv2.cvtColor(sm, cv2.COLOR_BGR2LAB).astype(np.float32)
    return float((np.hypot(lab[..., 1] - 128, lab[..., 2] - 128) > 25).mean())


def flatten_luminance(img: np.ndarray) -> np.ndarray:
    """Shadow removal for colour pages: corrects brightness only (Lab L), from a background
    estimated over ~1/6 of the page, so large coloured areas — a title, a picture — are not
    mistaken for background and turned white, and their hue never shifts."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l = lab[..., 0]
    h, w = l.shape
    s = min(1.0, 400.0 / max(h, w))
    sm = cv2.resize(l, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else l
    k = max(15, (min(sm.shape) // 6) | 1)
    bg = cv2.GaussianBlur(cv2.dilate(sm, np.ones((9, 9), np.uint8)), (k, k), 0)
    bg = cv2.resize(bg, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    gain = np.clip(float(np.percentile(bg, 95)) / np.maximum(bg, 1), 1.0, 2.0)  # only brighten shadows
    lab[..., 0] = np.clip(l.astype(np.float32) * gain, 0, 255).astype(np.uint8)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def color_balance(img: np.ndarray, strength: float = 1.0) -> np.ndarray:
    """Repair faded / yellowed prints without inventing colour:
    1) gray-world white balance, blended by `strength` (0..1) so real tints survive;
    2) contrast stretch on luminance only (LAB L), 0.5/99.5 percentiles."""
    strength = float(np.clip(strength, 0, 1))
    f = img.astype(np.float32)
    means = f.reshape(-1, 3).mean(axis=0)
    gain = means.mean() / np.maximum(means, 1)
    gain = 1 + (gain - 1) * strength
    f = np.clip(f * gain, 0, 255).astype(np.uint8)
    lab = cv2.cvtColor(f, cv2.COLOR_BGR2LAB)
    l = lab[..., 0].astype(np.float32)
    lo, hi = np.percentile(l, (1.0, 99.5))
    if hi - lo > 10:
        stretched = np.clip((l - lo) * 255.0 / (hi - lo), 0, 255)
        lab[..., 0] = np.clip(0.4 * l + 0.6 * stretched, 0, 255).astype(np.uint8)  # keep midtones
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def clahe_lab(img: np.ndarray, clip: float = 2.0, tile: int = 8) -> np.ndarray:
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=clip, tileGridSize=(tile, tile)).apply(l)
    return cv2.cvtColor(cv2.merge([l, a, b]), cv2.COLOR_LAB2BGR)


def unsharp(img: np.ndarray, amount: float = 0.6, sigma: float = 1.2) -> np.ndarray:
    blur = cv2.GaussianBlur(img, (0, 0), sigma)
    return cv2.addWeighted(img, 1 + amount, blur, -amount, 0)


def denoise(img: np.ndarray, strength: int = 5) -> np.ndarray:
    if strength <= 0:
        return img
    return cv2.fastNlMeansDenoisingColored(img, None, strength, strength, 7, 21)


def saturation(img: np.ndarray, factor: float) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[..., 1] = np.clip(hsv[..., 1] * factor, 0, 255)
    return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)


def remove_dust_scratches(img: np.ndarray, sensitivity: int = 28) -> np.ndarray:
    """Find dust specks and thin scratches (bright or dark) and inpaint them.
    Keeps: anything blob-like and bigger than a speck. Removes: specks, and long
    components whose average width is <= 3 px (scratches, hairs, crease lines)."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, k)
    blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, k)
    mask = ((tophat > sensitivity) | (blackhat > sensitivity)).astype(np.uint8) * 255
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    speck_max = max(30, img.shape[0] * img.shape[1] // 20000)
    keep_ids = []
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        length = max(stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT])
        if area <= speck_max or (length >= 40 and area / length <= 3.0):
            keep_ids.append(i)
    if not keep_ids:
        return img
    keep = np.isin(labels, keep_ids).astype(np.uint8) * 255
    keep = cv2.dilate(keep, np.ones((3, 3), np.uint8))
    return cv2.inpaint(img, keep, 3, cv2.INPAINT_TELEA)


def whiten_paper(img: np.ndarray, strength: float = 1.0) -> np.ndarray:
    """After shadow flattening the paper sits near (not at) white and keeps faint mottling.
    Set the white point at the paper level (85th percentile of L) so the background goes
    clean white while ink and mid-tones keep their values."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l = lab[..., 0].astype(np.float32)
    white = float(np.percentile(l, 85)) - 4
    if white < 120:  # dark material (photo-heavy page): leave alone
        return img
    out = np.clip(l * 255.0 / white, 0, 255)
    lab[..., 0] = np.clip(l + (out - l) * strength, 0, 255).astype(np.uint8)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def binarize(img: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 35, 15)
    return cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)


# ---------------------------------------------------------------- profiles

DEFAULTS = {
    "document": {"crop": True, "deskew": True, "flatten": True, "whiten": 1.0, "clahe": 1.5, "denoise": 3,
                 "sharpen": 0.5, "grayscale": False, "binarize": False},
    "book": {"crop": True, "split_spread": True, "deskew": True, "dewarp": True, "flatten": True, "whiten": 1.0, "clahe": 1.5, "denoise": 3,
             "sharpen": 0.5, "grayscale": False, "binarize": False},
    "photo": {"crop": False, "deskew": False, "denoise": 7, "dust": True, "color_balance": 0.7,
              "clahe": 1.2, "saturation": 1.08, "sharpen": 0.35, "upscale": 1},
    "map": {"crop": True, "deskew": False, "flatten": True, "color_balance": 0.4, "denoise": 3,
            "sharpen": 0.4, "saturation": 1.05},
}


def resolve_options(profile: str, options: dict | None) -> dict:
    if profile not in DEFAULTS:
        raise ValueError(f"unknown profile '{profile}', expected one of {list(DEFAULTS)}")
    opts = dict(DEFAULTS[profile])
    opts.update({k: v for k, v in (options or {}).items() if v is not None})
    return opts


def enhance(img: np.ndarray, profile: str, options: dict | None = None):
    """Run a profile. Returns (image, report) where report lists what was applied."""
    o = resolve_options(profile, options)
    report: dict = {"profile": profile, "steps": []}

    if o.get("crop"):
        quad = o.get("corners")
        quad = np.array(quad, dtype=np.float32) if quad else detect_page(img)
        if quad is not None:
            img = warp_quad(img, quad)
            t = max(2, int(0.008 * min(img.shape[:2])))
            img = img[t:-t, t:-t]
            report["steps"].append("crop")
            report["corners"] = quad.tolist()

    if o.get("deskew"):
        ang = estimate_skew(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        if abs(ang) >= 0.2:
            img = rotate(img, ang)
            report["steps"].append("deskew")
            report["skew_deg"] = round(ang, 2)

    if o.get("dewarp"):
        from .spread import dewarp

        img, dr = dewarp(img)
        if dr.get("applied"):
            report["steps"].append("dewarp")
            report["curl_px"] = dr.get("max_curve_px")

    # Noise and defects first, tone after: stretching contrast before denoising amplifies grain.
    if o.get("dust"):  # before denoise: NL-means would soften scratches below the detector threshold
        img = remove_dust_scratches(img)
        report["steps"].append("dust")

    if o.get("denoise"):
        img = denoise(img, int(o["denoise"]))
        report["steps"].append("denoise")

    colour = profile in ("book", "document") and (o.get("flatten") or o.get("whiten")) \
        and not o.get("grayscale") and not o.get("binarize") and colour_share(img) >= COLOUR_PAGE_MIN
    if colour:
        report["colour_page"] = True

    if o.get("flatten"):
        if colour:  # cover / illustrated page: per-channel division would bleach solid colour areas
            img = flatten_luminance(img)
            report["steps"].append("flatten_luminance")
        else:
            img = flatten_illumination(img)
            report["steps"].append("flatten")

    if o.get("whiten") and colour:
        report["steps"].append("whiten_skipped_colour")  # its paper-white point would wash out the colours
    elif o.get("whiten"):
        img = whiten_paper(img, float(o["whiten"]))
        report["steps"].append("whiten")

    if o.get("color_balance"):
        img = color_balance(img, float(o["color_balance"]))
        report["steps"].append("color_balance")

    if o.get("clahe"):
        img = clahe_lab(img, float(o["clahe"]))
        report["steps"].append("clahe")

    if o.get("saturation") and abs(float(o["saturation"]) - 1) > 0.01:
        img = saturation(img, float(o["saturation"]))
        report["steps"].append("saturation")

    if o.get("sharpen"):
        img = unsharp(img, float(o["sharpen"]))
        report["steps"].append("sharpen")

    if int(o.get("upscale") or 1) > 1:
        f = int(o["upscale"])
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_LANCZOS4)
        report["steps"].append(f"upscale_x{f}")

    if o.get("grayscale"):
        img = cv2.cvtColor(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
        report["steps"].append("grayscale")

    if o.get("binarize"):
        img = binarize(img)
        report["steps"].append("binarize")

    report["options"] = {k: v for k, v in o.items() if k != "corners"}
    return img, report


def enhance_multi(img: np.ndarray, profile: str, options: dict | None = None) -> list[tuple[np.ndarray, dict]]:
    """Like enhance(), but a two-page book spread comes back as TWO pages (left, right).
    Crop happens once on the whole spread, then each half runs the rest of the profile."""
    o = resolve_options(profile, options)
    if not o.get("split_spread"):
        return [enhance(img, profile, options)]
    from .spread import split_spread

    pre_steps = []
    rest = {**(options or {}), "corners": None, "split_spread": False}
    if o.get("corners"):  # user-set corners: crop the whole spread exactly, then split
        img = warp_quad(img, np.array(o["corners"], dtype=np.float32))
        pre_steps.append("crop")
        rest["crop"] = False
    else:
        # Check the UNCROPPED shot first: the gutter shadow can look like a page edge, and
        # auto-crop would keep one page and silently drop the other.
        parts, info = split_spread(img)
        if len(parts) == 1 and o.get("crop"):
            quad = detect_page(img)
            if quad is not None:
                cropped = warp_quad(img, quad)
                t = max(2, int(0.008 * min(cropped.shape[:2])))
                cropped = cropped[t:-t, t:-t]
                parts2, info2 = split_spread(cropped)
                if len(parts2) == 2:
                    img, parts, info = cropped, parts2, info2
                    pre_steps.append("crop")
                    rest["crop"] = False
        if len(parts) == 2:
            # each half finds its own page edges
            rest["crop"] = o.get("crop") and "crop" not in pre_steps
            out = []
            for i, part in enumerate(parts):
                im, rep = enhance(part, profile, rest)
                rep["steps"] = pre_steps + ["split_" + ("left", "right")[i]] + rep["steps"]
                rep["spread"] = info
                rep["options"] = {**rep["options"], "split_spread": True}
                out.append((im, rep))
            return out
        return [enhance(img, profile, {**(options or {}), "split_spread": False})]
    parts, info = split_spread(img)  # corners path
    out = []
    for i, part in enumerate(parts):
        im, rep = enhance(part, profile, rest)
        rep["steps"] = pre_steps + (["split_" + ("left" if i == 0 else "right")] if len(parts) > 1 else []) + rep["steps"]
        rep["spread"] = info if len(parts) > 1 else None
        rep["options"] = {**rep["options"], "split_spread": True, "crop": o.get("crop")}
        out.append((im, rep))
    return out


def ocr_prep(img: np.ndarray) -> np.ndarray:
    """Internal copy used only to feed Tesseract (never stored as a version)."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h = gray.shape[0]
    if h < 1800:  # tesseract likes ~300dpi; upsample small captures
        gray = cv2.resize(gray, None, fx=1800 / h, fy=1800 / h, interpolation=cv2.INTER_CUBIC)
    return gray
