"""Throughput and QC statistics (v1.24), read from the PREMIS audit trail.

Everything here is computed from ``premis_events`` (append-only, so the numbers cannot be edited
after the fact) plus the current QC state of each item. Nothing is stored; the report is rebuilt on
request. Days are local days: the caller passes its UTC offset in minutes (Phnom Penh = +420).

What is counted, per event:
- **pages**: ``capture`` (camera, phone, tethered) and ``ingestion`` events whose detail starts with
  "original page" — one per original page, never derived versions.
- **items**: ``accession`` events (a new item registered).
- **OCR**: ``creation`` events whose detail starts with "OCR".
- **submitted**: ``validation`` events "automated QC on submit…"; their outcome detail holds the
  automated QC issues of that moment, which give the most common problems.
- **approved / rejected**: ``validation`` events "QC review: approved|rejected[ — reason]". The wait is
  the time from the item's latest submit before that review. A rejection counts against the
  person who submitted.
- **first-time approvals**: items approved whose first review in the period was an approval.
- **exported**: ``dissemination`` events (export packages and pushes).
"""
from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter, defaultdict

MAX_DAYS = 366


def _parse(ts: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 1)


def report(cat, days: int = 30, tz_offset_min: int = 0, until: str | None = None) -> dict:
    days = max(1, min(int(days or 30), MAX_DAYS))
    tz = dt.timezone(dt.timedelta(minutes=max(-840, min(840, int(tz_offset_min or 0)))))
    end_local = (_parse(until).astimezone(tz) if until else dt.datetime.now(tz)).date()
    start_local = end_local - dt.timedelta(days=days - 1)
    start = dt.datetime.combine(start_local, dt.time(), tz).astimezone(dt.timezone.utc)
    end = dt.datetime.combine(end_local + dt.timedelta(days=1), dt.time(), tz).astimezone(dt.timezone.utc)
    # submits before the period still matter for waits that end inside it (look back 90 days)
    look = start - dt.timedelta(days=90)
    with cat.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT item_id, type, datetime, detail, outcome_detail, actor_id, actor_name FROM premis_events "
            "WHERE datetime >= ? AND datetime < ? AND type IN ('capture','ingestion','accession','creation',"
            "'validation','dissemination') ORDER BY datetime",
            (look.isoformat(), end.isoformat())).fetchall()]
        states = Counter(r["status"] or "draft" for r in c.execute("SELECT status FROM items").fetchall())
        waiting = [dict(r) for r in c.execute(
            "SELECT i.id, i.accession, i.title, q.submitted_at, q.submitted_by FROM items i JOIN qc q ON q.item_id = i.id "
            "WHERE i.status = 'qc' ORDER BY q.submitted_at").fetchall()]
        names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM operators").fetchall()}

    day_keys = [(start_local + dt.timedelta(days=k)).isoformat() for k in range(days)]
    per_day = {d: {"day": d, "pages": 0, "items": 0, "ocr": 0, "submitted": 0, "approved": 0, "rejected": 0}
               for d in day_keys}
    blank = lambda name: {"name": name, "pages": 0, "items": 0, "ocr": 0, "submitted": 0,  # noqa: E731
                          "reviews": 0, "approved": 0, "rejected": 0, "rejected_own": 0}
    ops: dict[str, dict] = {}
    totals = Counter()
    sources = Counter()
    issues = Counter()
    issue_sev: dict[str, str] = {}
    issue_eg: dict[str, str] = {}
    reasons = Counter()
    waits: list[float] = []
    last_submit: dict[str, tuple[dt.datetime, str]] = {}
    first_review: dict[str, str] = {}

    def who(r):
        name = names.get(r["actor_id"]) or r["actor_name"] or "unassigned"
        return ops.setdefault(name, blank(name))

    for r in rows:
        t = _parse(r["datetime"])
        inside = t >= start
        day = t.astimezone(tz).date().isoformat()
        det = r["detail"] or ""
        typ = r["type"]
        if typ == "validation" and det.startswith("automated QC on submit"):
            last_submit[r["item_id"]] = (t, names.get(r["actor_id"]) or r["actor_name"] or "unassigned")
            if not inside:
                continue
            per_day[day]["submitted"] += 1
            totals["submitted"] += 1
            who(r)["submitted"] += 1
            try:
                found = json.loads(r["outcome_detail"]) if r["outcome_detail"] else []
            except (TypeError, ValueError):
                found = []
            for code in {i.get("check") or "other" for i in found if isinstance(i, dict)}:
                issues[code] += 1
            for i in found:
                if isinstance(i, dict):
                    code = i.get("check") or "other"
                    if issue_sev.get(code) != "error":
                        issue_sev[code] = i.get("severity") or "warning"
                    issue_eg.setdefault(code, str(i.get("message") or "")[:200])
            continue
        if not inside:
            continue
        if typ in ("capture", "ingestion") and det.startswith("original page"):
            per_day[day]["pages"] += 1
            totals["pages"] += 1
            sources["captured" if typ == "capture" else "imported"] += 1
            if "while the hub was unreachable" in det:
                sources["sent_late"] += 1
            who(r)["pages"] += 1
        elif typ == "accession":
            per_day[day]["items"] += 1
            totals["items"] += 1
            who(r)["items"] += 1
        elif typ == "creation" and det.startswith("OCR"):
            per_day[day]["ocr"] += 1
            totals["ocr"] += 1
            who(r)["ocr"] += 1
        elif typ == "validation" and det.startswith("QC review: "):
            m = re.match(r"QC review: (approved|rejected)(?: — (.*))?$", det, re.S)
            if not m:
                continue
            decision, reason = m.group(1), (m.group(2) or "").strip()
            per_day[day][decision] += 1
            totals[decision] += 1
            rv = who(r)
            rv["reviews"] += 1
            rv[decision] += 1
            first_review.setdefault(r["item_id"], decision)
            sub = last_submit.get(r["item_id"])
            if sub:
                waits.append((t - sub[0]).total_seconds() / 3600)
                if decision == "rejected":
                    ops.setdefault(sub[1], blank(sub[1]))["rejected_own"] += 1
            if decision == "rejected" and reason:
                reasons[reason[:120]] += 1
        elif typ == "dissemination":
            totals["exported"] += 1

    now_utc = dt.datetime.now(dt.timezone.utc)
    reviewed = len(first_review)
    first_ok = sum(1 for d in first_review.values() if d == "approved")
    return {
        "period": {"from": start_local.isoformat(), "to": end_local.isoformat(), "days": days,
                   "tz_offset_min": int(tz_offset_min or 0)},
        "totals": {"pages": totals["pages"], "items": totals["items"], "ocr": totals["ocr"],
                   "submitted": totals["submitted"], "approved": totals["approved"], "rejected": totals["rejected"],
                   "exported": totals["exported"],
                   # per WORKING day (a day with any pages or new items), which is what a supervisor plans with
                   "active_days": (active := sum(1 for d in per_day.values() if d["pages"] or d["items"])),
                   "pages_per_day": round(totals["pages"] / active, 1) if active else 0,
                   "first_time_rate": round(100 * first_ok / reviewed) if reviewed else None},
        "per_day": list(per_day.values()),
        "per_operator": sorted(ops.values(), key=lambda o: (-o["pages"], -o["reviews"], o["name"])),
        "sources": dict(sources),
        "qc": {
            "wait_hours": {"median": _pct(waits, 0.5), "p90": _pct(waits, 0.9),
                           "max": round(max(waits), 1) if waits else None, "reviews": len(waits)},
            "waiting_now": [{"id": w["id"], "accession": w["accession"], "title": w["title"],
                             "submitted_by": names.get(w["submitted_by"]) or w["submitted_by"],
                             "hours": round((now_utc - _parse(w["submitted_at"])).total_seconds() / 3600, 1)
                             if w["submitted_at"] else None} for w in waiting][:50],
            "waiting_count": len(waiting),
            "top_issues": [{"check": k, "submissions": n, "severity": issue_sev.get(k, "warning"),
                            "example": issue_eg.get(k, "")} for k, n in issues.most_common(10)],
            "reject_reasons": [{"reason": k, "count": n} for k, n in reasons.most_common(10)],
        },
        "backlog": {s: states.get(s, 0) for s in ("draft", "qc", "approved", "published")},
    }
