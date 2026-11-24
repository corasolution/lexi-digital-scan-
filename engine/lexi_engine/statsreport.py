"""Monthly statistics report (v1.26): one calendar month of ``stats.report`` as a PDF or a CSV,
in English or Khmer, for a supervisor to hand on (for example to a ministry).

The numbers are exactly those of the Statistics screen for that month (same function, same PREMIS
events); this module only lays them out. The PDF is A4 portrait drawn with Pillow (Khmer shaped by
libraqm with the bundled Noto Sans Khmer) and wrapped by img2pdf, like the QR labels; since v1.27
every run of text drawn is also laid over the page as invisible text (Tesseract's GlyphLessFont),
so the PDF can be searched and its figures copied. The CSV is
UTF-8 with a BOM so Excel shows Khmer correctly; it holds the same sections one after another.
"""
from __future__ import annotations

import calendar
import csv
import datetime as dt
import io
from pathlib import Path

from . import __version__, stats

KM_MONTH = ["មករា", "កុម្ភៈ", "មីនា", "មេសា", "ឧសភា", "មិថុនា", "កក្កដា", "សីហា", "កញ្ញា", "តុលា", "វិច្ឆិកា", "ធ្នូ"]
KM_DAY = ["ចន្ទ", "អង្គារ", "ពុធ", "ព្រហស្បតិ៍", "សុក្រ", "សៅរ៍", "អាទិត្យ"]  # Monday first, as date.weekday()

# Khmer strings: the same wording as the Statistics screen (app/src/i18n/km.ts) wherever it exists
KM = {
    "Monthly digitization report": "របាយការណ៍ប្រចាំខែ ការធ្វើឌីជីថល",
    "Printed {v0} by {v1}": "បោះពុម្ពថ្ងៃ {v0} ដោយ {v1}",
    "Printed {v0}": "បោះពុម្ពថ្ងៃ {v0}",
    "Pages": "ទំព័រ",
    "New items": "ឯកសារថ្មី",
    "OCR runs": "ការដំណើរការ OCR",
    "Submitted": "បានដាក់ជូន",
    "Approved": "បានអនុម័ត",
    "Rejected": "បានបដិសេធ",
    "Exported packages": "កញ្ចប់ដែលបាននាំចេញ",
    "Working days": "ថ្ងៃធ្វើការ",
    "Approved the first time": "អនុម័តលើកដំបូង",
    "Typical wait for QC": "រយៈពេលរង់ចាំ\u200bត្រួតពិនិត្យ\u200bជាធម្មតា",
    "{v0} a working day": "{v0} ក្នុងមួយថ្ងៃធ្វើការ",
    "{v0} OCR runs": "OCR {v0} ដង",
    "{v0} rejected": "បដិសេធ {v0}",
    "of items reviewed": "នៃឯកសារដែលបានពិនិត្យ",
    "1 in 10 waited over {v0}": "១ ក្នុងចំណោម ១០ រង់ចាំលើស {v0}",
    "no reviews yet": "មិនទាន់មានការពិនិត្យ",
    "days with pages or new items": "ថ្ងៃដែលមានទំព័រ ឬឯកសារថ្មី",
    "export packages and pushes": "កញ្ចប់នាំចេញ និងការបញ្ជូន",
    "Pages per day": "ទំព័រក្នុងមួយថ្ងៃ",
    "{v0} pages photographed at a scan station, {v1} imported from files": "ទំព័រ {v0} ថតនៅស្ថានីយស្កេន, {v1} នាំចូលពីឯកសារ",
    "{v0} taken while the Lexi Hub was unreachable": "{v0} ថតពេល Lexi Hub មិនអាចភ្ជាប់បាន",
    "By day": "តាមថ្ងៃ",
    "By operator": "តាមប្រតិបត្តិករ",
    "Day": "ថ្ងៃ",
    "Operator": "ប្រតិបត្តិករ",
    "Sent back": "បានបញ្ជូន\u200bត្រឡប់",
    "Reviews done": "ការពិនិត្យ\u200bដែលបានធ្វើ",
    "No one logged in": "គ្មាននរណាចូល",
    "Total": "សរុប",
    "Nothing in this period.": "គ្មានអ្វីក្នុងរយៈពេលនេះទេ។",
    "Most common QC problems": "បញ្ហាត្រួតពិនិត្យគុណភាពញឹកញាប់បំផុត",
    "Found by the automated checks when items were submitted.": "រកឃើញដោយការត្រួតពិនិត្យស្វ័យប្រវត្តិ ពេលដាក់ជូនឯកសារ។",
    "No problems found in this period.": "រកមិនឃើញបញ្ហាក្នុងរយៈពេលនេះទេ។",
    "Problem": "បញ្ហា",
    "Severity": "កម្រិត",
    "Submissions": "ការដាក់ជូន",
    "error": "កំហុស",
    "warning": "ការព្រមាន",
    "Reasons given for sending items back": "មូលហេតុនៃការបញ្ជូនឯកសារត្រឡប់",
    "Reason": "មូលហេតុ",
    "Times": "ចំនួនដង",
    "Archive when printed": "បណ្ណសារ ពេលបោះពុម្ព",
    "Drafts": "សេចក្តីព្រាង",
    "Waiting for QC": "រង់ចាំ\u200bត្រួតពិនិត្យ",
    "Published": "បានផ្សព្វផ្សាយ",
    "Section": "ផ្នែក",
    "Summary": "សេចក្តីសង្ខេប",
    "Value": "តម្លៃ",
    "QC wait, median (hours)": "រយៈពេលរង់ចាំត្រួតពិនិត្យ មធ្យម (ម៉ោង)",
    "QC wait, 1 in 10 over (hours)": "រយៈពេលរង់ចាំត្រួតពិនិត្យ ១ ក្នុង ១០ លើស (ម៉ោង)",
    "Pages per working day": "ទំព័រក្នុងមួយថ្ងៃធ្វើការ",
    "Approved the first time (%)": "អនុម័តលើកដំបូង (%)",
    "Period": "រយៈពេល",
    "Archive": "បណ្ណសារ",
    "Counted from the audit trail (PREMIS): every capture, OCR run and QC decision. Nothing here can be edited.":
        "រាប់ពីកំណត់ត្រាសវនកម្ម (PREMIS)៖ រាល់ការថត ការដំណើរការ OCR និងការសម្រេចត្រួតពិនិត្យគុណភាព។ គ្មានអ្វីនៅទីនេះអាចកែប្រែបានទេ។",
    "Page {v0} of {v1}": "ទំព័រ {v0} នៃ {v1}",
    "{v0} min": "{v0} នាទី",
    "{v0} h": "{v0} ម៉ោង",
    "{v0} days": "{v0} ថ្ងៃ",
    "Page count": "ចំនួនទំព័រ", "Duplicates": "ទំព័រស្ទួន", "Blank page": "ទំព័រទទេ", "Blurry": "ព្រិល",
    "Page numbers": "លេខទំព័រ", "Metadata": "ទិន្នន័យមេតា", "Master grade": "កម្រិតច្បាប់មេ", "3D model": "គំរូ 3D",
    "Cannot decode": "មិនអាចបើក", "Possible duplicate item": "ឯកសារអាចស្ទួន", "Other": "ផ្សេងៗ",
}
CHECK = {"page_count": "Page count", "duplicates": "Duplicates", "blank": "Blank page", "blurry": "Blurry",
         "page_numbers": "Page numbers", "metadata": "Metadata", "grade": "Master grade", "model": "3D model",
         "decode": "Cannot decode", "duplicate_item": "Possible duplicate item", "other": "Other"}


class _T:
    def __init__(self, lang: str):
        self.km = lang == "km"

    def __call__(self, s: str, **v) -> str:
        out = KM.get(s, s) if self.km else s
        for k, x in v.items():
            out = out.replace("{" + k + "}", str(x))
        return out

    def month(self, d: dt.date) -> str:
        return f"ខែ{KM_MONTH[d.month - 1]} ឆ្នាំ {d.year}" if self.km else d.strftime("%B %Y")

    def date(self, d: dt.date, weekday: bool = False) -> str:
        if self.km:
            return (f"{KM_DAY[d.weekday()]} " if weekday else "") + f"{d.day} {KM_MONTH[d.month - 1]} {d.year}"
        return (d.strftime("%a ") if weekday else "") + f"{d.day} {d.strftime('%B %Y')}"

    def dur(self, h: float | None) -> str:
        if h is None:
            return "—"
        if h < 1:
            return self("{v0} min", v0=max(1, round(h * 60)))
        if h < 48:
            return self("{v0} h", v0=round(h, 1))
        return self("{v0} days", v0=round(h / 24, 1))

    def op(self, name: str) -> str:
        return self("No one logged in") if name == "unassigned" else name


def _month_bounds(month: str) -> tuple[dt.date, int]:
    try:
        y, m = (int(x) for x in str(month).split("-")[:2])
        first = dt.date(y, m, 1)
    except (TypeError, ValueError):
        raise ValueError("month must look like 2026-10") from None
    return first, calendar.monthrange(y, m)[1]


def month_report(cat, month: str, tz_offset_min: int = 0) -> dict:
    """``stats.report`` for one calendar month (local days)."""
    first, n = _month_bounds(month)
    off = max(-840, min(840, int(tz_offset_min or 0)))
    tz = dt.timezone(dt.timedelta(minutes=off))
    if first > dt.datetime.now(tz).date():
        raise ValueError("that month has not started yet")
    last = first.replace(day=n)
    until = dt.datetime.combine(last, dt.time(12), tz).isoformat()
    return stats.report(cat, n, off, until)


def export(cat, month: str, tz_offset_min: int = 0, lang: str = "en", fmt: str = "pdf",
           dest: str | None = None, printed_by: str | None = None) -> dict:
    fmt = (fmt or "pdf").lower()
    if fmt not in ("pdf", "csv"):
        raise ValueError("format must be pdf or csv")
    lang = "km" if lang == "km" else "en"
    r = month_report(cat, month, tz_offset_min)
    from .arrangement import repo_settings
    repo = repo_settings(cat)["repository_name"]
    tz = dt.timezone(dt.timedelta(minutes=int(r["period"]["tz_offset_min"])))
    printed = dt.datetime.now(tz).date()
    out = Path(dest) if dest else cat.root / "exports" / f"statistics-{month[:7]}-{lang}.{fmt}"
    out.parent.mkdir(parents=True, exist_ok=True)
    t = _T(lang)
    if fmt == "csv":
        out.write_bytes(_csv(r, t, repo).encode("utf-8-sig"))
        return {"path": str(out), "format": "csv", "month": month[:7], "lang": lang}
    pages, runs = _pdf_pages(r, t, repo, printed, printed_by)
    import img2pdf
    meta = {"title": f"{t('Monthly digitization report')} — {t.month(_month_bounds(month)[0])}",
            "author": repo, "creator": f"Lexi Digital Scan {__version__}"}
    raw = img2pdf.convert(pages, layout_fun=img2pdf.get_fixed_dpi_layout_fun((DPI, DPI)), **meta)
    out.write_bytes(_add_text_layer(raw, runs))
    return {"path": str(out), "format": "pdf", "month": month[:7], "lang": lang, "pages": len(pages)}


# ------------------------------------------------------------------ CSV

def _csv(r: dict, t: _T, repo: str) -> str:
    buf = io.StringIO()
    raw = csv.writer(buf, lineterminator="\r\n")

    class _W:
        @staticmethod
        def writerow(row):
            raw.writerow([x.replace("\u200b", "") if isinstance(x, str) else x for x in row])
    w = _W()
    tot, qc = r["totals"], r["qc"]
    p0 = dt.date.fromisoformat(r["period"]["from"])
    w.writerow([t("Monthly digitization report"), t.month(p0)])
    w.writerow([t("Archive"), repo])
    w.writerow([t("Period"), r["period"]["from"], r["period"]["to"]])
    w.writerow([])
    w.writerow([t("Summary"), t("Value")])
    for label, v in [("Pages", tot["pages"]), ("New items", tot["items"]), ("OCR runs", tot["ocr"]),
                     ("Submitted", tot["submitted"]), ("Approved", tot["approved"]), ("Rejected", tot["rejected"]),
                     ("Exported packages", tot["exported"]), ("Working days", tot["active_days"]),
                     ("Pages per working day", tot["pages_per_day"]),
                     ("Approved the first time (%)", "" if tot["first_time_rate"] is None else tot["first_time_rate"]),
                     ("QC wait, median (hours)", "" if qc["wait_hours"]["median"] is None else qc["wait_hours"]["median"]),
                     ("QC wait, 1 in 10 over (hours)", "" if qc["wait_hours"]["p90"] is None else qc["wait_hours"]["p90"])]:
        w.writerow([t(label), v])
    w.writerow([])
    cols = ["pages", "items", "ocr", "submitted", "approved", "rejected"]
    w.writerow([t("By day")])
    w.writerow([t("Day"), t("Pages"), t("New items"), t("OCR runs"), t("Submitted"), t("Approved"), t("Rejected")])
    for d in r["per_day"]:
        w.writerow([d["day"], *(d[c] for c in cols)])
    w.writerow([t("Total"), *(sum(d[c] for d in r["per_day"]) for c in cols)])
    w.writerow([])
    w.writerow([t("By operator")])
    w.writerow([t("Operator"), t("Pages"), t("New items"), t("OCR runs"), t("Submitted"), t("Sent back"),
                t("Reviews done"), t("Approved"), t("Rejected")])
    for o in r["per_operator"]:
        w.writerow([t.op(o["name"]), o["pages"], o["items"], o["ocr"], o["submitted"], o["rejected_own"],
                    o["reviews"], o["approved"], o["rejected"]])
    w.writerow([])
    w.writerow([t("Most common QC problems")])
    w.writerow([t("Problem"), t("Severity"), t("Submissions")])
    for i in qc["top_issues"]:
        w.writerow([t(CHECK.get(i["check"], i["check"])), t(i["severity"]), i["submissions"]])
    w.writerow([])
    w.writerow([t("Reasons given for sending items back")])
    w.writerow([t("Reason"), t("Times")])
    for x in qc["reject_reasons"]:
        w.writerow([x["reason"], x["count"]])
    w.writerow([])
    w.writerow([t("Archive when printed")])
    for k, label in (("draft", "Drafts"), ("qc", "Waiting for QC"), ("approved", "Approved"), ("published", "Published")):
        w.writerow([t(label), r["backlog"][k]])
    w.writerow([])
    w.writerow([t("Counted from the audit trail (PREMIS): every capture, OCR run and QC decision. Nothing here can be edited.")])
    return buf.getvalue()


# ------------------------------------------------------------------ PDF

DPI = 200
MM = DPI / 25.4
PT = DPI / 72
PAGE_W, PAGE_H = int(210 * MM), int(297 * MM)
MARGIN = 18 * MM
INK, MUTED, LINE, GRID, AXIS = (20, 24, 33), (98, 106, 122), (214, 219, 226), (230, 233, 238), (170, 177, 189)
BAR = (30, 79, 184)  # the Statistics screen's accent; ≥ 3:1 on white
ERR, WARN = (155, 28, 28), (122, 75, 0)


class _Doc:
    def __init__(self, t: _T, header: str, footer: str):
        from PIL import ImageFont, features
        self.t, self.header, self.footer = t, header, footer
        self.raqm = features.check("raqm")
        self._ImageFont = ImageFont
        self._fonts: dict = {}
        self.pages: list = []
        self.runs: list[list[tuple]] = []   # per page: (text, left, top, right, bottom, pt) in pixels
        self.new_page()

    def font(self, pt: float, bold: bool = False):
        key = (pt, bold)
        if key not in self._fonts:
            f = self._ImageFont.truetype(str(Path(__file__).parent / "fonts" / "NotoSansKhmer.ttf"), round(pt * PT),
                                         layout_engine=self._ImageFont.Layout.RAQM if self.raqm else self._ImageFont.Layout.BASIC)
            try:
                f.set_variation_by_axes([700 if bold else 420, 100])
            except Exception:
                pass
            self._fonts[key] = f
        return self._fonts[key]

    def new_page(self):
        from PIL import Image, ImageDraw
        self.img = Image.new("RGB", (PAGE_W, PAGE_H), (255, 255, 255))
        self.d = ImageDraw.Draw(self.img)
        self.pages.append(self.img)
        self.runs.append([])
        self.y = MARGIN
        if len(self.pages) > 1:
            self.text(MARGIN, self.y, self.header, 8, color=MUTED)
            self.y += 9 * MM

    def need(self, h: float):
        if self.y + h > PAGE_H - MARGIN - 10 * MM:
            self.new_page()

    def width(self, s: str, pt: float, bold=False) -> float:
        return self.d.textlength(s.replace("\u200b", ""), font=self.font(pt, bold))

    def text(self, x, y, s, pt, bold=False, color=INK, anchor="la", page: int | None = None):
        s = s.replace("\u200b", "")
        from PIL import ImageDraw
        d = self.d if page is None else ImageDraw.Draw(self.pages[page])
        f = self.font(pt, bold)
        d.text((x, y), s, font=f, fill=color, anchor=anchor)
        if s.strip():
            self.runs[-1 if page is None else page].append((s, *d.textbbox((x, y), s, font=f, anchor=anchor), pt))

    def fit(self, s: str, pt: float, maxw: float, bold=False) -> str:
        if self.width(s, pt, bold) <= maxw:
            return s
        while s and self.width(s + "…", pt, bold) > maxw:
            s = s[:-1]
        return s + "…"

    def wrap(self, s: str, pt: float, maxw: float, bold: bool = False, max_lines: int = 2) -> list[str]:
        """Break at spaces and at zero-width spaces (the Khmer strings mark word ends with U+200B); a
        piece that is still too wide breaks inside a Khmer run before a consonant (not after COENG)."""
        units: list[str] = []
        for k, word in enumerate(s.replace("\u200b", " \u200b").split(" ")):
            if not word:
                continue
            sep = "" if word.startswith("\u200b") or not units else " "
            word = word.lstrip("\u200b")
            if self.width(word, pt, bold) <= maxw:
                units.append(sep + word)
                continue
            parts, cur = [], ""
            for i, ch in enumerate(word):
                if cur and 0x1780 <= ord(ch) <= 0x17A2 and word[i - 1] != "\u17d2" and \
                        not (i + 1 < len(word) and word[i + 1] in "\u17cb\u17cc\u17cd\u17ce\u17cf\u17d0\u17d1\u17d2"):
                    parts.append(cur)
                    cur = ""
                cur += ch
            parts.append(cur)
            units += [(sep if j == 0 else "") + x for j, x in enumerate(parts)]
        lines, cur = [], ""
        for u in units:
            if cur and self.width(cur + u, pt, bold) > maxw:
                lines.append(cur)
                cur = u.lstrip()
            else:
                cur += u
        if cur:
            lines.append(cur)
        if len(lines) > max_lines:
            lines = lines[:max_lines - 1] + ["".join(lines[max_lines - 1:])]
        return [self.fit(x, pt, maxw, bold) for x in lines] or [""]

    def heading(self, s: str, note: str | None = None):
        self.need(22 * MM)
        self.y += 4 * MM
        self.text(MARGIN, self.y, s, 12, True)
        self.y += 7 * MM
        if note:
            self.text(MARGIN, self.y, note, 8, color=MUTED)
            self.y += 5.5 * MM

    def table(self, head: list[str], rows: list[list], widths: list[float], total: list | None = None,
              row_h: float = 6.6 * MM):
        """widths in mm; the first column is text (left), the others numbers (right)."""
        xs, x = [], MARGIN
        for wmm in widths:
            xs.append(x)
            x += wmm * MM
        right = MARGIN + sum(widths) * MM
        heads = [self.wrap(h, 8, widths[k] * MM - 2 * MM) for k, h in enumerate(head)]
        lh = 4.2 * MM
        head_h = max(6.6 * MM, max(len(x) for x in heads) * lh + 2.4 * MM)

        def head_row():
            for k, lines in enumerate(heads):
                y0 = self.y + head_h - 1.2 * MM - len(lines) * lh   # bottom-aligned
                for j, line in enumerate(lines):
                    yy = y0 + j * lh + lh / 2
                    if k == 0:
                        self.text(xs[k] + 1 * MM, yy, line, 8, color=MUTED, anchor="lm")
                    else:
                        self.text(xs[k] + widths[k] * MM - 1 * MM, yy, line, 8, color=MUTED, anchor="rm")
            self.y += head_h
            self.d.line([(MARGIN, self.y), (right, self.y)], fill=AXIS, width=2)

        self.need(head_h + row_h * 2)
        head_row()
        for i, row in enumerate(rows + ([total] if total else [])):
            if self.y + row_h > PAGE_H - MARGIN - 10 * MM:
                self.new_page()
                head_row()
            is_total = total is not None and i == len(rows)
            if is_total:
                self.d.line([(MARGIN, self.y), (right, self.y)], fill=AXIS, width=2)
            for k, v in enumerate(row):
                s = "—" if v is None else (f"{v:,}" if isinstance(v, int) else str(v))
                w = widths[k] * MM - 2 * MM
                if k == 0:
                    self.text(xs[k] + 1 * MM, self.y + row_h / 2, self.fit(s, 9, w, is_total), 9, is_total, anchor="lm")
                else:
                    self.text(xs[k] + widths[k] * MM - 1 * MM, self.y + row_h / 2, self.fit(s, 9, w, is_total), 9, is_total, anchor="rm")
            self.y += row_h
            if not is_total:
                self.d.line([(MARGIN, self.y), (right, self.y)], fill=GRID, width=1)
        self.y += 2 * MM


def _bar_chart(doc: _Doc, days: list[dict], h_mm: float = 58):
    """Pages per day: one series (no legend; the heading names it), every day on the axis."""
    t = doc.t
    doc.need(h_mm * MM + 6 * MM)
    left, right = MARGIN + 11 * MM, PAGE_W - MARGIN
    top, base = doc.y + 3 * MM, doc.y + (h_mm - 7) * MM
    mx = max([1] + [d["pages"] for d in days])
    step = 10 ** len(str(int(mx))) // 10 or 1
    nice = next((k * step for k in (1, 2, 5, 10) if mx / (k * step) <= 4), step * 10)
    top_v = -(-mx // nice) * nice
    y = lambda v: base - (base - top) * v / top_v  # noqa: E731
    for k in range(int(top_v // nice) + 1):
        v = k * nice
        doc.d.line([(left, y(v)), (right, y(v))], fill=GRID, width=1)
        doc.text(left - 2 * MM, y(v), f"{v:,}", 7.5, color=MUTED, anchor="rm")
    slot = (right - left) / len(days)
    bw = max(2.0, min(9 * MM, slot * 0.7))  # the rest of the slot is the surface gap between bars
    r = 0.8 * MM  # ≈ 4 px rounded data end at screen size
    peak = max(range(len(days)), key=lambda i: days[i]["pages"])
    for i, d in enumerate(days):
        x0 = left + i * slot + (slot - bw) / 2
        if d["pages"]:
            yt = y(d["pages"])
            rr = min(r, bw / 2, base - yt)
            doc.d.rounded_rectangle([x0, yt, x0 + bw, base], radius=rr, fill=BAR, corners=(True, True, False, False))
        dd = dt.date.fromisoformat(d["day"])
        weekend = dd.weekday() >= 5
        doc.text(x0 + bw / 2, base + 1.6 * MM, str(dd.day), 6.5, color=AXIS if weekend else MUTED, anchor="ma")
    doc.d.line([(left, base), (right, base)], fill=AXIS, width=2)
    if days[peak]["pages"]:  # one direct label: the busiest day
        px = left + peak * slot + slot / 2
        doc.text(px, y(days[peak]["pages"]) - 1.2 * MM, f"{days[peak]['pages']:,}", 7.5, True, anchor="md")
    doc.y = base + 7 * MM


def _pdf_pages(r: dict, t: _T, repo: str, printed: dt.date, printed_by: str | None) -> tuple[list[bytes], list]:
    p0 = dt.date.fromisoformat(r["period"]["from"])
    p1 = dt.date.fromisoformat(r["period"]["to"])
    title = t("Monthly digitization report")
    doc = _Doc(t, f"{repo} · {title} · {t.month(p0)}", t(
        "Counted from the audit trail (PREMIS): every capture, OCR run and QC decision. Nothing here can be edited."))
    tot, qc = r["totals"], r["qc"]

    doc.text(MARGIN, doc.y, repo, 10, color=MUTED)
    doc.y += 7 * MM
    doc.text(MARGIN, doc.y, title, 18, True)
    doc.y += 10.5 * MM
    doc.text(MARGIN, doc.y, t.month(p0), 13)
    doc.y += 8 * MM
    when = f"{t.date(p0)} – {t.date(p1)}"
    by = t("Printed {v0} by {v1}", v0=t.date(printed), v1=printed_by) if printed_by else t("Printed {v0}", v0=t.date(printed))
    doc.text(MARGIN, doc.y, f"{when} · {by}", 8.5, color=MUTED)
    doc.y += 9 * MM

    # summary tiles, 4 × 2
    wait = qc["wait_hours"]
    tiles = [
        (t("Pages"), f"{tot['pages']:,}", t("{v0} a working day", v0=f"{tot['pages_per_day']:,}")),
        (t("New items"), f"{tot['items']:,}", t("{v0} OCR runs", v0=f"{tot['ocr']:,}")),
        (t("Submitted"), f"{tot['submitted']:,}", ""),
        (t("Approved"), f"{tot['approved']:,}", t("{v0} rejected", v0=f"{tot['rejected']:,}")),
        (t("Approved the first time"), "—" if tot["first_time_rate"] is None else f"{tot['first_time_rate']}%", t("of items reviewed")),
        (t("Typical wait for QC"), t.dur(wait["median"]),
         t("1 in 10 waited over {v0}", v0=t.dur(wait["p90"])) if wait["reviews"] else t("no reviews yet")),
        (t("Exported packages"), f"{tot['exported']:,}", t("export packages and pushes")),
        (t("Working days"), f"{tot['active_days']:,}", t("days with pages or new items")),
    ]
    gap = 3 * MM
    tw = (PAGE_W - 2 * MARGIN - 3 * gap) / 4
    th = 24 * MM
    for k, (label, value, sub) in enumerate(tiles):
        x = MARGIN + (k % 4) * (tw + gap)
        y0 = doc.y + (k // 4) * (th + gap)
        doc.d.rounded_rectangle([x, y0, x + tw, y0 + th], radius=2 * MM, outline=LINE, width=2)
        doc.text(x + 3 * MM, y0 + 3 * MM, doc.fit(label, 7.5, tw - 6 * MM), 7.5, color=MUTED)
        doc.text(x + 3 * MM, y0 + 8 * MM, doc.fit(value, 17, tw - 6 * MM, True), 17, True)
        for j, line in enumerate(doc.wrap(sub, 7, tw - 6 * MM)):
            doc.text(x + 3 * MM, y0 + (16.6 + j * 3.4) * MM, line, 7, color=MUTED)
    doc.y += 2 * th + gap + 3 * MM

    doc.heading(t("Pages per day"))
    _bar_chart(doc, r["per_day"])
    src = r["sources"]
    if src.get("captured") or src.get("imported"):
        line = t("{v0} pages photographed at a scan station, {v1} imported from files",
                 v0=f"{src.get('captured', 0):,}", v1=f"{src.get('imported', 0):,}")
        if src.get("sent_late"):
            line += " · " + t("{v0} taken while the Lexi Hub was unreachable", v0=f"{src['sent_late']:,}")
        doc.text(MARGIN, doc.y, line, 8, color=MUTED)
        doc.y += 6 * MM

    doc.heading(t("By operator"))
    if r["per_operator"]:
        doc.table([t("Operator"), t("Pages"), t("New items"), t("OCR runs"), t("Submitted"), t("Sent back"),
                   t("Reviews done")],
                  [[t.op(o["name"]), o["pages"], o["items"], o["ocr"], o["submitted"], o["rejected_own"] or None,
                    o["reviews"] or None] for o in r["per_operator"]],
                  [46, 19, 21, 22, 22, 22, 22])
    else:
        doc.text(MARGIN, doc.y, t("Nothing in this period."), 9, color=MUTED)
        doc.y += 7 * MM

    doc.heading(t("Most common QC problems"), t("Found by the automated checks when items were submitted."))
    if qc["top_issues"]:
        doc.table([t("Problem"), t("Severity"), t("Submissions")],
                  [[t(CHECK.get(i["check"], i["check"])), t(i["severity"]), i["submissions"]] for i in qc["top_issues"]],
                  [110, 32, 32])
    else:
        doc.text(MARGIN, doc.y, t("No problems found in this period."), 9, color=MUTED)
        doc.y += 7 * MM
    if qc["reject_reasons"]:
        doc.heading(t("Reasons given for sending items back"))
        doc.table([t("Reason"), t("Times")], [[x["reason"], x["count"]] for x in qc["reject_reasons"]], [142, 32])

    doc.heading(t("Archive when printed"))
    b = r["backlog"]
    doc.table([t("Day"), t("Drafts"), t("Waiting for QC"), t("Approved"), t("Published")],
              [[t.date(printed), b["draft"], b["qc"], b["approved"], b["published"]]], [58, 29, 29, 29, 29])

    cols = ["pages", "items", "ocr", "submitted", "approved", "rejected"]
    doc.new_page()
    doc.y -= 4 * MM
    doc.heading(t("By day"))
    doc.table([t("Day"), t("Pages"), t("New items"), t("OCR runs"), t("Submitted"), t("Approved"), t("Rejected")],
              [[t.date(dt.date.fromisoformat(d["day"]), weekday=True), *(d[c] or None for c in cols)] for d in r["per_day"]],
              [54, 20, 20, 20, 20, 20, 20],
              total=[t("Total"), *(sum(d[c] for d in r["per_day"]) for c in cols)], row_h=6.1 * MM)

    out = []
    n = len(doc.pages)
    for k, img in enumerate(doc.pages, 1):
        from PIL import ImageDraw
        d = ImageDraw.Draw(img)
        yb = PAGE_H - MARGIN
        d.line([(MARGIN, yb - 7 * MM), (PAGE_W - MARGIN, yb - 7 * MM)], fill=GRID, width=1)
        foot = doc.fit(doc.footer, 7, PAGE_W - 2 * MARGIN - 45 * MM)
        doc.text(MARGIN, yb - 4.5 * MM, foot, 7, color=MUTED, page=k - 1)
        doc.text(PAGE_W - MARGIN, yb - 4.5 * MM, f"Lexi Digital Scan {__version__} · " + t("Page {v0} of {v1}", v0=k, v1=n),
                 7, color=MUTED, anchor="ra", page=k - 1)
        buf = io.BytesIO()
        img.save(buf, "PNG", dpi=(DPI, DPI), optimize=True)
        out.append(buf.getvalue())
    return out, doc.runs


# ------------------------------------------------------------------ searchable text (v1.27)

_TOUNICODE = b"""/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Adobe-Identity-UCS def
/CMapType 2 def
1 begincodespacerange
<0000> <FFFF>
endcodespacerange
1 beginbfrange
<0000> <FFFF> <0000>
endbfrange
endcmap
CMapName currentdict /CMap defineresource pop
end
end
"""


def _glyphless_font(pdf):
    """Tesseract's GlyphLessFont (its 572-byte pdf.ttf, Apache-2.0): every code maps to one empty
    glyph 500 units wide, and ToUnicode gives the text back as UTF-16 — the same font Tesseract
    puts in OCR'd PDFs, so viewers that search those search this too."""
    from pikepdf import Array, Dictionary, Name, String
    ttf = (Path(__file__).parent / "fonts" / "glyphless.ttf").read_bytes()
    ff = pdf.make_stream(ttf)
    ff.Length1 = len(ttf)
    desc = Dictionary(Type=Name.FontDescriptor, FontName=Name.GlyphLessFont, Flags=5,
                      FontBBox=Array([0, 0, 500, 1000]), ItalicAngle=0, Ascent=1000, Descent=0,
                      CapHeight=1000, StemV=80, FontFile2=ff)
    cid = Dictionary(Type=Name.Font, Subtype=Name.CIDFontType2, BaseFont=Name.GlyphLessFont,
                     CIDSystemInfo=Dictionary(Registry=String("Adobe"), Ordering=String("Identity"), Supplement=0),
                     FontDescriptor=desc, DW=500, CIDToGIDMap=pdf.make_stream(b"\x00\x01" * 65536))
    font = Dictionary(Type=Name.Font, Subtype=Name.Type0, BaseFont=Name.GlyphLessFont,
                      Encoding=Name("/Identity-H"), DescendantFonts=Array([pdf.make_indirect(cid)]),
                      ToUnicode=pdf.make_stream(_TOUNICODE))
    return pdf.make_indirect(font)


def _add_text_layer(pdf_bytes: bytes, runs: list[list[tuple]]) -> bytes:
    """Invisible text (render mode 3) over every run drawn on the page images, each stretched
    with Tz to the width it was drawn at, so search, select and copy land on the printed words."""
    import pikepdf
    pdf = pikepdf.open(io.BytesIO(pdf_bytes))
    font = _glyphless_font(pdf)
    k = 72 / DPI                                   # pixels → PDF points
    for page, page_runs in zip(pdf.pages, runs):
        if "/Resources" not in page.obj:
            page.obj.Resources = pikepdf.Dictionary()
        res = page.obj.Resources
        if "/Font" not in res:
            res.Font = pikepdf.Dictionary()
        res.Font.FLx = font
        ph = float(page.MediaBox[3]) - float(page.MediaBox[1])
        ops = [pikepdf.ContentStreamInstruction([], pikepdf.Operator("BT")),
               pikepdf.ContentStreamInstruction([3], pikepdf.Operator("Tr"))]
        for text, left, top, right, bottom, pt in page_runs:
            s = text + " "                             # a space between runs keeps words apart when copied
            units = len(text.encode("utf-16-be")) // 2  # stretch the text itself; the space falls after it
            width = max((right - left) * k, 0.5)
            base = bottom - 0.22 * (bottom - top)      # near the baseline of the drawn run
            ops += [
                pikepdf.ContentStreamInstruction([pikepdf.Name("/FLx"), round(pt, 2)], pikepdf.Operator("Tf")),
                pikepdf.ContentStreamInstruction([1, 0, 0, 1, round(left * k, 3), round(ph - base * k, 3)], pikepdf.Operator("Tm")),
                pikepdf.ContentStreamInstruction([round(100.0 * width / max(units * 0.5 * pt, 0.01), 3)], pikepdf.Operator("Tz")),
                pikepdf.ContentStreamInstruction([pikepdf.Array([pikepdf.String(s.encode("utf-16-be"))])], pikepdf.Operator("TJ")),
            ]
        ops.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("ET")))
        page.contents_add(pdf.make_stream(pikepdf.unparse_content_stream(ops)), prepend=False)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


# ------------------------------------------------------------------ automatic monthly report (v1.28)

AUTO_DIR = "monthly-statistics"
AUTO_LANGS = ("en", "km")
AUTO_FORMATS = ("pdf", "csv")


def _archive_json(cat) -> tuple[Path, dict]:
    import json
    p = cat.root / "archive.json"
    return p, (json.loads(p.read_text(encoding="utf-8")) if p.exists() else {})


def local_offset_min() -> int:
    """This computer's offset from UTC now, in minutes (a hub uses the server's own time zone)."""
    off = dt.datetime.now().astimezone().utcoffset()
    return int(off.total_seconds() // 60) if off else 0


def auto_settings(cat, enabled: bool | None = None) -> dict:
    """archive.json `monthly_report` = {enabled (default on), last: {month, at, files[]}}."""
    import json
    p, s = _archive_json(cat)
    mr = dict(s.get("monthly_report") or {})
    if enabled is not None:
        mr["enabled"] = bool(enabled)
        s["monthly_report"] = mr
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    return {"enabled": mr.get("enabled", True), "last": mr.get("last"), "folder": str(cat.root / "exports" / AUTO_DIR),
            "next": next_month_label(), "langs": list(AUTO_LANGS), "formats": list(AUTO_FORMATS)}


def next_month_label(now: dt.datetime | None = None) -> str:
    """When the next automatic report is made: the 1st of next month (local), as YYYY-MM-DD."""
    now = now or dt.datetime.now().astimezone()
    y, m = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
    return f"{y:04d}-{m:02d}-01"


def previous_month(now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now().astimezone()
    y, m = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
    return f"{y:04d}-{m:02d}"


def auto_due(cat, now: dt.datetime | None = None) -> str | None:
    """The month to report on now, or None: last month, once, if it is on, not done yet, and anything
    happened in that month (an archive started this month gets no empty report)."""
    st = auto_settings(cat)
    if not st["enabled"]:
        return None
    month = previous_month(now)
    if (st["last"] or {}).get("month") == month:
        return None
    first, n = _month_bounds(month)
    tz = dt.timezone(dt.timedelta(minutes=local_offset_min()))
    a = dt.datetime.combine(first, dt.time(), tz).astimezone(dt.timezone.utc).isoformat()
    b = dt.datetime.combine(first + dt.timedelta(days=n), dt.time(), tz).astimezone(dt.timezone.utc).isoformat()
    with cat.conn() as c:
        hit = c.execute("SELECT 1 FROM premis_events WHERE datetime >= ? AND datetime < ? LIMIT 1", (a, b)).fetchone()
    return month if hit else None


def auto_run(cat, month: str | None = None) -> dict:
    """Write one month's report in both languages, PDF and CSV, into <archive>/exports/monthly-statistics/,
    and remember it. Files of the same month are replaced (a re-run after a correction)."""
    import json
    month = (month or previous_month())[:7]
    _month_bounds(month)
    off = local_offset_min()
    folder = cat.root / "exports" / AUTO_DIR
    files = []
    for lang in AUTO_LANGS:
        for fmt in AUTO_FORMATS:
            r = export(cat, month, off, lang, fmt, str(folder / f"statistics-{month}-{lang}.{fmt}"),
                       printed_by="Lexi Digital Scan")
            files.append(r["path"])
    p, s = _archive_json(cat)
    mr = dict(s.get("monthly_report") or {})
    mr["last"] = {"month": month, "at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(), "files": files}
    s["monthly_report"] = mr
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    return {"month": month, "files": files, "folder": str(folder)}
