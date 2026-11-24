"""Khmer → Latin transliteration following the ALA-LC Khmer romanization table (draft quality).

Khmer is written without spaces between words, and whether a bare consonant carries the inherent
vowel "a" or closes the previous syllable depends on the word — so a rule-based transliteration is
a DRAFT that a cataloguer must check. Word breaks come from spaces (or U+200B) in the input.

Rules implemented
  consonants, independent and dependent vowels, ṃ (nikahit), ḥ (reahmuk), coeng clusters
  inherent "a" on a bare consonant, except word-final or before ់ (bantoc) / ៍ (toandakhiat).
  (A bare consonant that actually closes a syllable in native words — e.g. ផ្លូវគោក written as one
  word — gets a spurious "a" or loses its break: put spaces between words before romanising.)
  ់ (bantoc) → ʹ  ·  ៍ (toandakhiat: the letter is silent) → letter kept, no vowel
  register shifters ៉ ៊, ៎ ៏ ៑ → omitted;  ៌ (robat) → r;  ៗ repeats the preceding word
  Khmer digits → Arabic digits; first letter of the string capitalised (MARC 245 practice)
"""
from __future__ import annotations

import re

CONS = {"ក": "k", "ខ": "kh", "គ": "g", "ឃ": "gh", "ង": "ṅ", "ច": "c", "ឆ": "ch", "ជ": "j", "ឈ": "jh", "ញ": "ñ",
        "ដ": "ṭ", "ឋ": "ṭh", "ឌ": "ḍ", "ឍ": "ḍh", "ណ": "ṇ", "ត": "t", "ថ": "th", "ទ": "d", "ធ": "dh", "ន": "n",
        "ប": "p", "ផ": "ph", "ព": "b", "ភ": "bh", "ម": "m", "យ": "y", "រ": "r", "ល": "l", "វ": "v", "ស": "s",
        "ហ": "h", "ឡ": "ḷ", "អ": "ʼ"}
INDEP = {"ឥ": "i", "ឦ": "ī", "ឧ": "u", "ឩ": "ū", "ឪ": "uv", "ឫ": "ṛ", "ឬ": "ṝ", "ឭ": "ḷ", "ឮ": "ḹ", "ឯ": "e",
         "ឰ": "ai", "ឱ": "o", "ឲ": "o", "ឳ": "au", "ឣ": "a", "ឤ": "ā"}
DEP = {"ា": "ā", "ិ": "i", "ី": "ī", "ឹ": "ẏ", "ឺ": "ȳ", "ុ": "u", "ូ": "ū", "ួ": "ua", "ើ": "oe", "ឿ": "ẏa",
       "ៀ": "ie", "េ": "e", "ែ": "ae", "ៃ": "ai", "ោ": "o", "ៅ": "au", "័": "a"}
SIGNS = {"ំ": "ṃ", "ះ": "ḥ", "ៈ": "ḥ"}
SKIP = set("៉៊៎៏៑៝")
COENG, BANTOC, TOANDA, ROBAT, REPEAT = "្", "់", "៍", "៌", "ៗ"
DIGITS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
KHMER = re.compile(r"[ក-៿]")


def has_khmer(s: str | None) -> bool:
    return bool(s and KHMER.search(s))


def _syllables(word: str) -> list[dict]:
    """Split a word into units: {cons:[..], vowel:str|None, signs:str, mute:bool, final_mark:str, other:str}."""
    units, i = [], 0
    while i < len(word):
        ch = word[i]
        if ch in CONS:
            u = {"cons": [CONS[ch]], "vowel": None, "signs": "", "mute": False, "bantoc": False}
            i += 1
            while i < len(word):
                c = word[i]
                if c == COENG and i + 1 < len(word) and word[i + 1] in CONS:
                    u["cons"].append(CONS[word[i + 1]])
                    i += 2
                elif c in DEP:
                    u["vowel"] = (u["vowel"] or "") + DEP[c]
                    i += 1
                elif c in SIGNS:
                    u["signs"] += SIGNS[c]
                    i += 1
                elif c == BANTOC:
                    u["bantoc"] = True
                    i += 1
                elif c == TOANDA:
                    u["mute"] = True
                    i += 1
                elif c == ROBAT:
                    u["signs"] += "r"
                    i += 1
                elif c in SKIP:
                    i += 1
                else:
                    break
            units.append(u)
        elif ch in INDEP:
            units.append({"text": INDEP[ch]})
            i += 1
        elif ch in SKIP:
            i += 1
        else:
            units.append({"text": ch.translate(DIGITS)})
            i += 1
    return units


def _word(word: str) -> str:
    units = _syllables(word)
    out = []
    for k, u in enumerate(units):
        if "text" in u:
            out.append(u["text"])
            continue
        cons = "".join(u["cons"])
        if u["vowel"]:
            out.append(cons + u["vowel"] + u["signs"])
        elif u["signs"] and u["signs"] not in ("r",):  # ṃ / ḥ on a bare consonant: inherent vowel + sign
            out.append(cons + "a" + u["signs"])
        else:
            nxt = units[k + 1] if k + 1 < len(units) else None
            final = nxt is None or "text" in nxt
            inherent = not (final or u["bantoc"] or u["mute"])
            out.append(cons + ("a" if inherent else "") + u["signs"])
        if u.get("bantoc"):
            out.append("ʹ")
    return "".join(out)


def romanize(text: str | None) -> str | None:
    if not text:
        return text
    words = re.split(r"([\s​]+|[,.;:!?()\[\]\"“”/–-]+)", text)
    out, last = [], ""
    for w in words:
        if not w:
            continue
        if KHMER.search(w):
            parts = w.split(REPEAT)
            r = _word(parts[0])
            for _ in parts[1:]:  # ៗ: repeat the word
                r = f"{r} {r}"
            out.append(r)
            last = r
        else:
            out.append(" " if w.isspace() or w == "​" else w)
    s = re.sub(r"\s+", " ", "".join(out)).strip()
    return s[:1].upper() + s[1:] if s else s
