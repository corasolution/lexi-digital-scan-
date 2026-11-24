"""Corrected OCR → word boxes → hOCR → the searchable PDF's invisible text layer.

Staff correct a page's OCR as plain text, line by line. To make the PDF's hidden text (and ALTO,
which is built from hOCR) match, the corrected words are placed on the machine lines of the
page's hOCR (v1.23, line-level re-layout):

1. **Anchors.** A word diff (difflib on word tokens) against the machine words. An unchanged word
   keeps its machine box and confidence; a one-for-one substitution (n machine words replaced by
   n corrected words) takes the replaced word's box.
2. **Lines.** Every corrected word goes to a machine line: an anchor to its own line; any other
   word to the line of the nearest anchor in the same corrected line (so a word moved to another
   line goes with its new neighbours, and a word joined across a line break — "infor-" + "mation"
   → "information" — stays where it starts). A corrected line with no anchor takes the lines its
   replaced machine words were on; a line that is wholly new (typed where Tesseract found nothing)
   takes an emptied machine line between its neighbours, or else a NEW line laid in the gap
   between them (or under the last line). With no room, it joins the line above.
3. **Within a line.** Words without a box are laid out across the gap between the anchors on each
   side (or the line's ends), by character length with a space between words. When that gap is
   too narrow for the words (less than half the room they need at the line's own character
   width), the whole line is laid out again from its left end to its right end, ignoring the
   anchors. Words never overlap and stay in reading order.

Corrected words get ``x_wconf 100``. Corrections are always made against the machine hOCR, so
undoing a correction gives back the machine boxes exactly.

The PDF is rewritten page by page: everything outside text objects (the page image) is kept,
the BT…ET blocks are regenerated with Tesseract's own GlyphLessFont resource (Identity-H,
UTF-16 codes, ToUnicode identity, DW 500), render mode 3 (invisible), each word stretched to
its box with Tz — the same technique Tesseract uses.
"""
from __future__ import annotations

import difflib
import re
import xml.etree.ElementTree as ET
from pathlib import Path

XHTML = "http://www.w3.org/1999/xhtml"
NS = {"h": XHTML}
ET.register_namespace("", XHTML)

_BBOX = re.compile(r"bbox (\d+) (\d+) (\d+) (\d+)")
_CONF = re.compile(r"x_wconf (\d+)")
_BASE = re.compile(r"baseline (-?[\d.]+) (-?[\d.]+)")
_XSIZE = re.compile(r"x_size ([\d.]+)")


def _bbox(title: str) -> tuple[int, int, int, int] | None:
    m = _BBOX.search(title or "")
    return tuple(int(x) for x in m.groups()) if m else None  # type: ignore[return-value]


def _norm(w: str) -> str:
    return w.strip().casefold()


def parse(hocr: str) -> dict:
    """Page size + lines (bbox, baseline, x_size) + words (text, bbox, conf, line index)."""
    root = ET.fromstring(hocr.encode("utf-8"))
    page = root.find(".//h:div[@class='ocr_page']", NS)
    pb = _bbox(page.get("title", "")) if page is not None else None
    lines, words = [], []
    for ln in root.iter(f"{{{XHTML}}}span"):
        cls = ln.get("class", "")
        if cls not in ("ocr_line", "ocr_caption", "ocr_header", "ocr_textfloat"):
            continue
        t = ln.get("title", "")
        b = _bbox(t)
        if not b:
            continue
        bl = _BASE.search(t)
        xs = _XSIZE.search(t)
        li = len(lines)
        lines.append({"bbox": b, "baseline": (float(bl.group(1)), float(bl.group(2))) if bl else (0.0, 0.0),
                      "x_size": float(xs.group(1)) if xs else None, "el": ln})
        for w in ln.iter(f"{{{XHTML}}}span"):
            if w.get("class") != "ocrx_word":
                continue
            txt = "".join(w.itertext()).strip()
            wb = _bbox(w.get("title", ""))
            if not txt or not wb:
                continue
            c = _CONF.search(w.get("title", ""))
            words.append({"text": txt, "bbox": wb, "conf": int(c.group(1)) if c else 0, "line": li})
    return {"root": root, "page": pb, "lines": lines, "words": words}


def _split_box(b, parts: list[str]):
    """Split a box horizontally by the characters of each part."""
    x0, y0, x1, y1 = b
    total = sum(max(len(p), 1) for p in parts) or 1
    out, x = [], float(x0)
    for p in parts:
        w = (x1 - x0) * max(len(p), 1) / total
        out.append((round(x), y0, round(x + w), y1))
        x += w
    return out


def _tokens(text: str) -> list[tuple[str, int]]:
    """Corrected words with the index of the corrected line they are on."""
    return [(w, ci) for ci, line in enumerate(text.splitlines()) for w in line.split()]


def _layout(words: list[str], left: float, right: float, y0: int, y1: int, pad_l: bool, pad_r: bool):
    """Boxes for words across [left, right] by character length, one space unit between words
    (and at an edge that touches another word)."""
    units = sum(max(len(w), 1) for w in words) + (len(words) - 1) + int(pad_l) + int(pad_r)
    u = max(right - left, 0.0) / max(units, 1)
    x, out = left + (u if pad_l else 0.0), []
    for w in words:
        wd = u * max(len(w), 1)
        out.append((round(x), y0, max(round(x + wd), round(x) + 1), y1))
        x += wd + u
    return out


def align(machine: list[dict], corrected_text: str, lines: list[dict] | None = None,
          page: tuple | None = None) -> tuple[list[dict], list[dict], dict]:
    """Corrected words placed on lines (see module doc).

    Returns (words, new_lines, stats). Each word: text, bbox, conf, line, corrected. ``line`` indexes
    ``lines`` (the machine lines) or, from ``len(lines)`` on, ``new_lines`` ({bbox, after}: a new line to
    insert after machine line ``after``, -1 = before the first)."""
    if lines is None:                                    # words only: one line per distinct index
        lines = [{"bbox": None} for _ in range(max((w["line"] for w in machine), default=-1) + 1)]
    toks = _tokens(corrected_text)
    cw = [t[0] for t in toks]
    mw = [w["text"] for w in machine]
    sm = difflib.SequenceMatcher(None, [_norm(w) for w in mw], [_norm(w) for w in cw], autojunk=False)
    box: dict[int, tuple] = {}            # corrected index → (machine index, changed)
    hint: dict[int, int] = {}             # corrected index → machine line it replaced
    inserted: set[int] = set()
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal" or (op == "replace" and i2 - i1 == j2 - j1):
            for k in range(j2 - j1):
                box[j1 + k] = (i1 + k, op == "replace")
        elif op == "replace":
            mlen = [max(len(mw[i]), 1) for i in range(i1, i2)]
            total, acc, bounds = sum(mlen), 0, []
            for L in mlen:
                acc += L
                bounds.append(acc / total)
            n = j2 - j1
            for k in range(n):
                centre = (k + 0.5) / n
                idx = next(b for b, edge in enumerate(bounds) if centre <= edge + 1e-9)
                hint[j1 + k] = machine[i1 + idx]["line"]
        elif op == "insert":
            inserted.update(range(j1, j2))

    # --- corrected line → machine line
    by_cline: dict[int, list[int]] = {}
    for j, (_, ci) in enumerate(toks):
        by_cline.setdefault(ci, []).append(j)
    clines = sorted(by_cline)
    target: dict[int, int | None] = {}
    last_vote: int | None = None
    for ci in clines:
        js = by_cline[ci]
        votes = [machine[box[j][0]]["line"] for j in js if j in box] or [hint[j] for j in js if j in hint]
        target[ci] = max(set(votes), key=lambda v: (votes.count(v), -v)) if votes else None
        # a corrected line with no anchor of its own does not share the line above: the cataloguer
        # put it on a line of its own, so it is laid out as a line of its own (step 2)
        vote = target[ci]
        if vote is not None and not any(j in box for j in js) and vote == last_vote:
            target[ci] = None
        if vote is not None:
            last_vote = vote
    # a line break the cataloguer MOVED: a machine line whose unchanged words now sit on two corrected
    # lines was split, so its words on a corrected line that belongs to another machine line move there
    # ("…shall | obey" → "…shall" / "obey traffic…"). Lines that were only joined keep their boxes.
    seen: dict[int, set[int]] = {}
    for j, (_, ci) in enumerate(toks):
        if j in box:
            seen.setdefault(machine[box[j][0]]["line"], set()).add(ci)
    split = {li for li, cs in seen.items() if len(cs) > 1}
    moved_conf: dict[int, int] = {}
    for j, (_, ci) in enumerate(toks):
        if j in box:
            li = machine[box[j][0]]["line"]
            if li in split and target.get(ci) is not None and target[ci] != li:
                moved_conf[j] = machine[box[j][0]]["conf"] if not box[j][1] else 100
                del box[j]
    claimed = {t for t in target.values() if t is not None}
    n_lines = len(lines)
    heights = [ln["bbox"][3] - ln["bbox"][1] for ln in lines if ln.get("bbox")]
    avg_h = sorted(heights)[len(heights) // 2] if heights else max(((page or (0, 0, 0, 1000))[3]) // 50, 10)
    new_lines: list[dict] = []
    k = 0
    while k < len(clines):                            # runs of wholly new corrected lines
        if target[clines[k]] is not None:
            k += 1
            continue
        run = [clines[k]]
        while k + len(run) < len(clines) and target[clines[k + len(run)]] is None:
            run.append(clines[k + len(run)])
        prev = next((target[c] for c in reversed(clines[:k]) if target[c] is not None), None)
        nxt = next((target[c] for c in clines[k + len(run):] if target[c] is not None), None)
        lo = -1 if prev is None else prev
        hi = n_lines if nxt is None else nxt
        free = [li for li in range(lo + 1, hi) if li not in claimed]
        for ci in run:
            if free:
                target[ci] = free.pop(0)
                claimed.add(target[ci])
        rest = [ci for ci in run if target[ci] is None]
        if rest:
            pb = lines[prev]["bbox"] if prev is not None and lines[prev].get("bbox") else None
            nb = lines[nxt]["bbox"] if nxt is not None and lines[nxt].get("bbox") else None
            refs = [b for b in (pb, nb) if b]
            x0 = min((b[0] for b in refs), default=(page[0] if page else 0) + 50)
            x1 = max((b[2] for b in refs), default=(page[2] if page else 1000) - 50)
            top = pb[3] if pb else (nb[1] - avg_h * (len(rest) + 0.5) if nb else (page[1] if page else 0) + avg_h)
            bottom = nb[1] if nb else (top + avg_h * (len(rest) + 0.5) if not page else min(page[3], top + avg_h * (len(rest) + 0.5)))
            gap = bottom - top
            if gap >= 0.5 * avg_h * len(rest):
                h = min(avg_h, gap / len(rest))
                y = top + (gap - h * len(rest)) / 2
                for ci in rest:
                    new_lines.append({"bbox": (int(x0), int(round(y)), int(x1), int(round(y + h))),
                                      "after": prev if prev is not None else -1})
                    target[ci] = n_lines + len(new_lines) - 1
                    y += h
            else:
                for ci in rest:                       # no room: join the line above (or below)
                    target[ci] = prev if prev is not None else nxt
        k += len(run)

    # --- word → line: anchors on their own line, others with the nearest anchor of their corrected line
    wline: list[int | None] = []
    for j, (_, ci) in enumerate(toks):
        if j in box:
            wline.append(machine[box[j][0]]["line"])
            continue
        js = by_cline[ci]
        pos = js.index(j)
        before = next((machine[box[q][0]]["line"] for q in reversed(js[:pos]) if q in box), None)
        after = next((machine[box[q][0]]["line"] for q in js[pos + 1:] if q in box), None)
        wline.append(before if before is not None else after if after is not None else target[ci])

    all_lines = [ln.get("bbox") for ln in lines] + [nl["bbox"] for nl in new_lines]
    groups: dict[int, list[int]] = {}
    for j, li in enumerate(wline):
        if li is not None:
            groups.setdefault(li, []).append(j)
    out: dict[int, dict] = {}
    relaid = 0
    pchars = sum(len(m["text"]) for m in machine)
    page_cw = (sum(m["bbox"][2] - m["bbox"][0] for m in machine) / pchars) if pchars else avg_h * 0.5
    for li, js in groups.items():
        lb = all_lines[li]
        if lb is None:                                 # no geometry: keep only what has a box
            for j in js:
                if j in box:
                    m = machine[box[j][0]]
                    out[j] = {"bbox": m["bbox"], "conf": 100 if box[j][1] else m["conf"], "line": li, "corrected": box[j][1]}
            continue
        mws = [m for m in machine if m["line"] == li]
        mchars = sum(len(m["text"]) for m in mws)
        cwid = (sum(m["bbox"][2] - m["bbox"][0] for m in mws) / mchars) if mchars else page_cw
        own = [j for j in js if j in box and machine[box[j][0]]["line"] == li]
        # anchored boxes must run left to right; otherwise lay the whole line out again
        xs = [machine[box[j][0]]["bbox"][0] for j in own]
        whole = xs != sorted(xs) or not mws
        runs: list[tuple[list[int], float, float, bool, bool]] = []
        if not whole:
            pending: list[int] = []
            left, pad_l = float(lb[0]), False
            for j in js:
                if j in own:
                    b = machine[box[j][0]]["bbox"]
                    if pending:
                        runs.append((pending, left, float(b[0]), pad_l, True))
                    pending, left, pad_l = [], float(b[2]), True
                else:
                    pending.append(j)
            if pending:
                runs.append((pending, left, float(lb[2]), pad_l, False))
            for r, L, R, pl, pr in runs:
                need = (sum(max(len(cw[j]), 1) for j in r) + len(r) - 1 + pl + pr) * cwid
                if R - L < 0.5 * need:
                    whole = True
                    break
        if whole:
            relaid += 1 if mws else 0
            # the line's own extent, longer to the right (up to the page edge) when the words need it
            need = (sum(max(len(cw[j]), 1) for j in js) + len(js) - 1) * cwid
            right = float(lb[2])
            if not mws:                                # a new or emptied line: the words' own width
                right = min(right, lb[0] + need)
            if page and lb[0] + need > right:
                right = max(right, min(float(page[2]) - cwid, lb[0] + need))
            for j, b in zip(js, _layout([cw[j] for j in js], float(lb[0]), right, lb[1], lb[3], False, False)):
                ch = j not in box or box[j][1]
                conf = moved_conf.get(j, 100) if j not in box else (100 if ch else machine[box[j][0]]["conf"])
                out[j] = {"bbox": b, "conf": conf, "line": li, "corrected": ch}
            continue
        for j in own:
            m = machine[box[j][0]]
            out[j] = {"bbox": m["bbox"], "conf": 100 if box[j][1] else m["conf"], "line": li, "corrected": box[j][1]}
        for r, L, R, pl, pr in runs:
            ys = [machine[box[j][0]]["bbox"] for j in own]
            y0 = min((b[1] for b in ys), default=lb[1])
            y1 = max((b[3] for b in ys), default=lb[3])
            for j, b in zip(r, _layout([cw[j] for j in r], L, R, y0, y1, pl, pr)):
                out[j] = {"bbox": b, "conf": moved_conf.get(j, 100), "line": li, "corrected": True}
    for k, nl in enumerate(new_lines):                 # a new line's box ends where its words end
        xs1 = [out[j]["bbox"][2] for j in groups.get(n_lines + k, []) if j in out]
        if xs1:
            x0, y0, _, y1 = nl["bbox"]
            nl["bbox"] = (x0, y0, max(xs1), y1)
    words = [{"text": cw[j], **out[j]} for j in range(len(cw)) if j in out]
    moved = sum(1 for j in range(len(cw)) if (j in inserted or j in moved_conf) and j in out)
    stats = {"relaid_lines": relaid, "new_lines": len(new_lines), "moved_words": moved}
    return words, new_lines, stats


def corrected_hocr(hocr: str, corrected_text: str) -> tuple[str, dict]:
    """Rewrite the hOCR words (and add new lines) for the corrected text. Returns (hocr, stats)."""
    doc = parse(hocr)
    words, new_lines, lstats = align(doc["words"], corrected_text, doc["lines"], doc["page"])
    parent = {c: p for p in doc["root"].iter() for c in p}
    line_els = [ln["el"] for ln in doc["lines"]]
    # new lines go into the paragraph of the line they follow (ALTO reads lines per paragraph)
    for k, nl in enumerate(new_lines):
        el = ET.Element(f"{{{XHTML}}}span")
        el.set("class", "ocr_line")
        el.set("id", f"line_c_{k + 1}")
        x0, y0, x1, y1 = nl["bbox"]
        h = y1 - y0
        el.set("title", "bbox %d %d %d %d; baseline 0 %d; x_size %d" % (x0, y0, x1, y1, -max(round(h * 0.2), 1), max(round(h * 0.75), 1)))
        el.tail = "\n"
        ref = line_els[nl["after"]] if nl["after"] >= 0 and line_els else (line_els[0] if line_els else None)
        if ref is not None:
            par = parent[ref]
            kids = list(par)
            pos = kids.index(ref) + (1 if nl["after"] >= 0 else 0)
            # keep several new lines after the same line in order
            while pos < len(kids) and kids[pos].get("id", "").startswith("line_c_"):
                pos += 1
            par.insert(pos, el)
            parent[el] = par
        else:
            pg = doc["root"].find(".//h:div[@class='ocr_page']", NS)
            if pg is None:
                continue
            area = ET.SubElement(pg, f"{{{XHTML}}}div", {"class": "ocr_carea", "title": "bbox %d %d %d %d" % nl["bbox"]})
            par = ET.SubElement(area, f"{{{XHTML}}}p", {"class": "ocr_par", "title": "bbox %d %d %d %d" % nl["bbox"]})
            par.append(el)
            parent[el] = par
        line_els.append(el)
    by_line: dict[int, list[dict]] = {}
    for w in words:
        by_line.setdefault(w["line"], []).append(w)
    n = 0
    for li, el in enumerate(line_els):
        for child in list(el):
            if child.get("class") == "ocrx_word":
                el.remove(child)
        el.text = "\n    "
        for w in by_line.get(li, []):
            n += 1
            s = ET.SubElement(el, f"{{{XHTML}}}span")
            s.set("class", "ocrx_word")
            s.set("id", f"word_c_{n}")
            s.set("title", "bbox %d %d %d %d; x_wconf %d" % (*w["bbox"], w["conf"]))
            s.text = w["text"]
            s.tail = " "
    body = ET.tostring(doc["root"], encoding="unicode")
    head = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" ' \
           '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">\n'
    stats = {"machine_words": len(doc["words"]), "words": len(words),
             "changed": sum(1 for w in words if w["corrected"]), **lstats}
    return head + body, stats


def _utf16_hex(s: str) -> bytes:
    return s.encode("utf-16-be")


def rewrite_page_text(pdf, page_index: int, hocr: str) -> int:
    """Replace the invisible text of one page of an open pikepdf.Pdf with the hOCR words."""
    import pikepdf

    doc = parse(hocr)
    page = pdf.pages[page_index]
    fonts = page.Resources.get("/Font") or {}
    fname = next((k for k in fonts.keys() if str(fonts[k].get("/BaseFont")) == "/GlyphLessFont"), None)
    if fname is None:
        raise ValueError("this PDF page has no Tesseract text font — run OCR again")
    dw = float(fonts[fname].DescendantFonts[0].get("/DW", 500)) / 1000.0
    mb = [float(x) for x in page.MediaBox]
    pw, ph = mb[2] - mb[0], mb[3] - mb[1]
    if not doc["page"]:
        raise ValueError("hOCR has no page box")
    sx = pw / (doc["page"][2] - doc["page"][0] or 1)
    sy = ph / (doc["page"][3] - doc["page"][1] or 1)

    kept, in_text = [], False
    for ins in pikepdf.parse_content_stream(page):
        op = str(ins.operator)
        if op == "BT":
            in_text = True
            continue
        if op == "ET":
            in_text = False
            continue
        if not in_text:
            kept.append(ins)

    text_ops = [pikepdf.ContentStreamInstruction([], pikepdf.Operator("BT")),
                pikepdf.ContentStreamInstruction([3], pikepdf.Operator("Tr"))]
    n = 0
    for w in doc["words"]:
        x0, y0, x1, y1 = w["bbox"]
        ln = doc["lines"][w["line"]]
        lx0, _, _, ly1 = ln["bbox"]
        m, c = ln["baseline"]
        base_px = ly1 + c + m * (x0 - lx0)          # hOCR baseline: y = line bottom + c + m·dx
        size_px = ln["x_size"] or (y1 - y0)
        size = max(size_px * sy, 1.0)
        s = w["text"] + " "
        units = len(s.encode("utf-16-be")) // 2
        width = max((x1 - x0) * sx, 0.5)
        tz = 100.0 * width / max(units * dw * size, 0.01)
        tx, ty = x0 * sx, ph - base_px * sy
        text_ops += [
            pikepdf.ContentStreamInstruction([pikepdf.Name(fname), round(size, 2)], pikepdf.Operator("Tf")),
            pikepdf.ContentStreamInstruction([1, 0, 0, 1, round(tx, 3), round(ty, 3)], pikepdf.Operator("Tm")),
            pikepdf.ContentStreamInstruction([round(tz, 3)], pikepdf.Operator("Tz")),
            pikepdf.ContentStreamInstruction([pikepdf.Array([pikepdf.String(_utf16_hex(s))])], pikepdf.Operator("TJ")),
        ]
        n += 1
    text_ops.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("ET")))
    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(kept + text_ops))
    return n


def rewrite_pdf(pdf_path: Path, page_hocr: dict[int, str]) -> int:
    """page_hocr: {0-based page index: hOCR}. Rewrites in place (atomic). Returns words written."""
    import os
    import tempfile

    import pikepdf

    total = 0
    with pikepdf.open(pdf_path) as pdf:
        for idx, h in sorted(page_hocr.items()):
            if idx < len(pdf.pages):
                total += rewrite_page_text(pdf, idx, h)
        fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=str(pdf_path.parent))
        os.close(fd)
        pdf.save(tmp, linearize=True)
    os.replace(tmp, pdf_path)
    return total
