"""Extended Date/Time Format (EDTF, ISO 8601-2:2019) — levels 0 and 1, the parts archives use.

  1998 · 1998-05 · 1998-05-17           level 0 dates
  1979/1998 · 1998-05/1998-07           level 0 intervals
  1966? 1966~ 1966%                     uncertain / approximate / both
  196X 19XX 1998-XX                     unspecified digits
  1990/.. ../1998 1990/                 open / unknown interval ends
  1998-21 … 1998-24                     seasons (spring … winter)
  Y-12000 Y170000                       years beyond 4 digits
parse() returns earliest/latest year, a MARC 008 date type + Date1/Date2, and a display form for
264 $c / EAD unitdate. Anything else is reported as not EDTF (the text is still kept as entered).
"""
from __future__ import annotations

import re

_DATE = re.compile(r"^(?P<y>-?\d{4}|\d{3}X|\d{2}XX|Y-?\d{5,})(?:-(?P<m>\d{2}|XX))?(?:-(?P<d>\d{2}|XX))?(?P<q>[?~%])?$")


def _one(s: str) -> dict | None:
    if s in ("..", ""):
        return {"open": s == "..", "unknown": s == "", "lo": None, "hi": None, "q": None, "x": False}
    m = _DATE.match(s)
    if not m:
        return None
    y, mo, d, q = m.group("y"), m.group("m"), m.group("d"), m.group("q")
    if y.startswith("Y"):
        v = int(y[1:])
        return {"lo": v, "hi": v, "q": q, "x": False, "y": y}
    if mo and mo != "XX" and not (1 <= int(mo) <= 12 or 21 <= int(mo) <= 24):
        return None
    if d and d != "XX":
        if not mo or mo == "XX" or int(mo) > 12 or "X" in y:
            return None
        import calendar
        if not 1 <= int(d) <= calendar.monthrange(int(y), int(mo))[1]:
            return None
    x = "X" in y  # unspecified YEAR digits (unspecified month/day still give a known year)
    lo, hi = int(y.replace("X", "0")), int(y.replace("X", "9"))
    return {"lo": lo, "hi": hi, "q": q, "x": x, "y": y}


def parse(text: str | None) -> dict:
    s = (text or "").strip()
    if not s:
        return {"valid": False, "empty": True}
    parts = s.split("/")
    if len(parts) > 2:
        return {"valid": False}
    a = _one(parts[0])
    b = _one(parts[1]) if len(parts) == 2 else None
    if a is None or (len(parts) == 2 and b is None) or (len(parts) == 1 and a.get("lo") is None):
        return {"valid": False}
    if b and a.get("lo") is not None and b.get("hi") is not None and a["lo"] > b["hi"]:
        return {"valid": False, "error": "interval ends before it starts"}
    interval = len(parts) == 2
    lo = a.get("lo")
    hi = (b.get("hi") if b else a.get("hi"))
    uncertain = any(p and p.get("q") in ("?", "%") for p in (a, b))
    approx = any(p and p.get("q") in ("~", "%") for p in (a, b))

    def y4(v):
        return f"{v:04d}" if v is not None and 0 <= v <= 9999 else "uuuu"

    if interval:
        dtype = "q" if (uncertain or approx) else "i"
        d1 = y4(a["lo"]) if a.get("lo") is not None else "uuuu"
        d2 = y4(b["hi"]) if b.get("hi") is not None else ("9999" if b.get("open") else "uuuu")
    else:
        dtype = "q" if (uncertain or approx or a["x"]) else "s"
        d1, d2 = y4(lo), ("    " if dtype == "s" else y4(hi))
    disp = s
    if not interval and not a["x"]:
        core = s.rstrip("?~%")
        disp = {None: core, "?": f"[{core}?]", "~": f"[approximately {core}]", "%": f"[approximately {core}?]"}[a["q"]]
    elif not interval and a["x"]:
        disp = f"[{s.replace('XX', '--').replace('X', '-')}]"
    elif interval:
        left = parts[0] if parts[0] not in ("..", "") else ""
        right = parts[1] if parts[1] not in ("..", "") else ""
        disp = f"{left}-{right}" if not (uncertain or approx) else f"[{left}-{right}]"
    return {"valid": True, "earliest": lo, "latest": hi, "interval": interval, "uncertain": uncertain,
            "approximate": approx, "marc_date_type": dtype, "date1": d1, "date2": d2, "display": disp}
