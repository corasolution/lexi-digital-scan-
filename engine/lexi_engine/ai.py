"""AI (Pro): Gemini, through the Lexi AI service or a direct Gemini key.

Providers
- "lexi" (default): the Lexi AI service (docs/LEXI_PLATFORM.md §3, a Cloudflare Worker at
  LEXI_AI_URL, default https://ai.lexicoretech.com/v1). It holds the Gemini key, checks the licence,
  meters every call from the real tokens (price = Gemini cost + 50 %, 1 credit = $0.0015) and keeps
  the customer's monthly credits. The station sends the licence file with each call; no key here.
- "gemini": a direct Gemini API key (LEXI_GEMINI_KEY, Settings → AI on a developer or bring-your-own-key
  install). No credits are counted. Models: LEXI_AI_MODEL_LITE / LEXI_AI_MODEL_QUALITY.

Tasks: "metadata" (Dublin Core suggestions from OCR text), "page_check" (Khmer/English OCR checked
against the page image), "summary" (Khmer + English). Results are SUGGESTIONS: nothing is written to the
catalogue here. Closed and restricted items are never sent (`refuse_private`).
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request

TIERS = {"metadata": "quality", "summary": "quality", "page_check": "lite", "catalogue": "quality"}
# rough credits per task, shown BEFORE a job; the service charges the real tokens afterwards
ESTIMATE = {"metadata": 20, "summary": 20, "page_check": 3}
# overnight "catalogue" jobs (v1.21): metadata and/or summary for many items, one quality-tier job
MODELS = {"lite": os.environ.get("LEXI_AI_MODEL_LITE", "gemini-3.1-flash-lite"),
          "quality": os.environ.get("LEXI_AI_MODEL_QUALITY", "gemini-3.6-flash")}
SERVICE = os.environ.get("LEXI_AI_URL", "https://ai.lexicoretech.com/v1").rstrip("/")
GEMINI = os.environ.get("LEXI_GEMINI_BASE", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")

PROMPTS = {
    "metadata": """You are a cataloguing assistant for a Cambodian library digitizing archives.
From the OCR text of a scanned {type} (Khmer and/or English, OCR errors likely), propose Dublin Core metadata.
Return ONLY a JSON object with any of these keys you can support from the text:
title, alternative (English title if the original is Khmer, or vice versa), creator (array), publisher,
date (ISO year or date), language (array of ISO 639-3 codes like "khm","eng","fra"), subject (array, 2-6 terms),
description (1-2 sentences, same language as title), coverage.
Also include "confidence": an object mapping each key you returned to "high" | "medium" | "low".
Do not invent facts that are not in the text; omit a key rather than guess.

Existing metadata (may be empty): {existing}

OCR text (first pages):
<<<
{text}
>>>""",
    "page_check": """You check machine OCR of one scanned page (Khmer and/or English) against the page image.
Return ONLY a JSON object: {{"text": the corrected full text of the page, keeping the line breaks,
"changes": [{{"from": wrong text, "to": corrected text}}] (at most 50, most important first),
"confidence": "high" | "medium" | "low"}}.
Correct only what the image shows; never add text that is not on the page; keep Khmer spelling as printed.

Machine OCR:
<<<
{text}
>>>""",
    "summary": """Summarise this scanned {type} for a library catalogue, from its OCR text (OCR errors likely).
Return ONLY a JSON object: {{"summary_km": 2-4 sentences in Khmer, "summary_en": 2-4 sentences in English,
"confidence": "high" | "medium" | "low"}}. Use only what the text says.

Title: {title}
OCR text:
<<<
{text}
>>>""",
}


class AiError(RuntimeError):
    pass


def provider() -> str:
    return "gemini" if os.environ.get("LEXI_GEMINI_KEY") else "lexi"


def refuse_private(item: dict) -> None:
    from . import access

    lvl = access.effective(item.get("metadata") or {})["level"]
    if lvl != "open":
        raise PermissionError(f"this item is {lvl} — it is never sent to an AI service")


def _licence_header() -> str:
    from . import licence

    doc = licence.load()
    if not doc:
        raise PermissionError("AI: it needs Lexi Digital Scan Pro — Settings → Licence")
    return "Lexi-Licence " + base64.b64encode(json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode()).decode()


def _install_id() -> str:
    from . import crash
    return crash.settings()["install_id"]


def _post(url: str, body: dict, headers: dict, timeout: int = 120) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", "")
            msg = msg.get("message", "") if isinstance(msg, dict) else msg
        except Exception:
            msg = ""
        if e.code == 402:
            raise AiError("out of AI credits for this month — buy a top-up (Settings → AI) or wait for "
                          "the monthly credits; scanning, OCR and export keep working")
        if e.code in (401, 403):
            raise PermissionError(f"the Lexi AI service refused the licence: {msg or e.reason}")
        raise AiError(f"the AI service answered {e.code}: {msg or e.reason}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AiError(f"cannot reach the AI service — check the internet connection ({getattr(e, 'reason', e)})")


def _json_out(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start < 0:
        raise AiError("the AI returned no answer we could read — try again")
    return json.loads(text[start:end + 1])


def generate(task: str, prompt: str, image_jpeg: bytes | None = None, batch: bool = False,
             max_output_tokens: int = 4096) -> dict:
    """One AI call → {data, model, credits_charged, credits_left, usage}."""
    tier = TIERS[task]
    parts: list[dict] = [{"text": prompt}]
    if image_jpeg:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(image_jpeg).decode()}})
    if provider() == "gemini":
        model = MODELS[tier]
        res = _post(f"{GEMINI}/models/{model}:generateContent",
                    {"contents": [{"role": "user", "parts": parts}],
                     "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": max_output_tokens}},
                    {"x-goog-api-key": os.environ["LEXI_GEMINI_KEY"]})
        text = "".join(p.get("text", "") for c in res.get("candidates", [])[:1]
                       for p in c.get("content", {}).get("parts", []))
        um = res.get("usageMetadata", {})
        return {"data": _json_out(text), "model": model, "provider": "gemini", "credits_charged": None,
                "credits_left": None, "usage": {"input_tokens": um.get("promptTokenCount"),
                                                "output_tokens": um.get("candidatesTokenCount")}}
    from . import __version__
    from .licence import APP_ID

    res = _post(f"{SERVICE}/generate",
                {"app": APP_ID, "app_version": __version__, "task": task, "tier": tier, "batch": batch,
                 "parts": parts, "json": True, "max_output_tokens": max_output_tokens},
                {"authorization": _licence_header(), "x-lexi-install": _install_id()})
    return {"data": _json_out(res.get("text", "")), "model": res.get("model"), "provider": "lexi",
            "credits_charged": res.get("credits_charged"), "credits_left": res.get("credits_left"),
            "usage": res.get("usage")}


# ---- overnight jobs (Lexi AI service → Gemini Batch API: half the credits, results within 24 h)
BATCH_BYTES = 15 << 20          # Gemini takes up to 20 MB of inline requests per job; leave room
BATCH_MAX = 500


def batch_submit(task: str, requests: list[dict], estimate: float | None = None) -> dict:
    if provider() != "lexi":
        raise ValueError("overnight AI jobs run through the Lexi AI service — with your own Gemini key, use Check with AI")
    from . import __version__
    from .licence import APP_ID
    return _post(f"{SERVICE}/batch", {"app": APP_ID, "app_version": __version__, "task": task, "tier": TIERS[task],
                                      "requests": requests, "json": True, "estimate": estimate},
                 {"authorization": _licence_header(), "x-lexi-install": _install_id()}, timeout=300)


def batch_get(batch_id: str) -> dict:
    req = urllib.request.Request(f"{SERVICE}/batch/{urllib.parse.quote(batch_id)}",
                                 headers={"authorization": _licence_header(), "x-lexi-install": _install_id()})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise AiError(f"the AI service answered {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AiError(f"cannot reach the AI service — check the internet connection ({getattr(e, 'reason', e)})")


def batch_cancel(batch_id: str) -> dict:
    return _post(f"{SERVICE}/batch/{urllib.parse.quote(batch_id)}/cancel", {},
                 {"authorization": _licence_header(), "x-lexi-install": _install_id()})


def page_request(key: str, ocr_text: str, image_path: str) -> dict:
    jpeg = page_jpeg(image_path)
    return {"key": key, "max_output_tokens": 8192,
            "parts": [{"text": PROMPTS["page_check"].format(text=ocr_text[:20000])},
                      {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}}]}


def text_request(key: str, task: str, item: dict, text: str) -> dict:
    """An overnight request for one item: Dublin Core suggestions ("metadata") or a summary ("summary")."""
    if task == "metadata":
        prompt = PROMPTS["metadata"].format(type=item["type"], existing=json.dumps(item.get("metadata") or {}, ensure_ascii=False),
                                            text=text[:12000])
        return {"key": key, "max_output_tokens": 1500, "parts": [{"text": prompt}]}
    if task == "summary":
        prompt = PROMPTS["summary"].format(type=item["type"], title=item.get("title") or "", text=text[:30000])
        return {"key": key, "max_output_tokens": 2000, "parts": [{"text": prompt}]}
    raise ValueError("task must be metadata or summary")


def credits() -> dict:
    """Balance from the Lexi AI service (own Gemini key: not counted)."""
    if provider() == "gemini":
        return {"provider": "gemini", "counted": False}
    req = urllib.request.Request(f"{SERVICE}/credits", headers={"authorization": _licence_header(),
                                                                "x-lexi-install": _install_id()})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return dict(json.loads(r.read()), provider="lexi", counted=True)
    except urllib.error.HTTPError as e:
        raise AiError(f"the AI service answered {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AiError(f"cannot reach the AI service — check the internet connection ({getattr(e, 'reason', e)})")


def page_jpeg(path: str, max_side: int = 1600) -> bytes:
    import cv2

    from .ops import load_bgr

    img = load_bgr(path)
    h, w = img.shape[:2]
    s = max_side / max(h, w)
    if s < 1:
        img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return buf.tobytes()


def suggest(ocr_text: str, item_type: str, existing: dict | None = None, max_chars: int = 12000) -> dict:
    if not ocr_text.strip():
        raise ValueError("Run OCR first — there is no text to read")
    r = generate("metadata", PROMPTS["metadata"].format(type=item_type, existing=json.dumps(existing or {}, ensure_ascii=False),
                                                        text=ocr_text[:max_chars]), max_output_tokens=1500)
    data = r.pop("data")
    conf = data.pop("confidence", {})
    return {"suggestions": data, "confidence": conf, **r}
