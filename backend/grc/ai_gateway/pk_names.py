"""Pakistani names that spaCy's English model misses: Roman Urdu from a word list, and names in Urdu script.

Kept to low false hits (data/pk_names.yml):
- two or more list names in a row count by themselves ("Ali Raza", "محمد اقبال"; Roman ones must be capitalised);
- one list name counts only beside a context word ("Mr Bilal", "customer Ayesha", "Hamza sahab", "s/o Akram");
- in Urdu script, after a context word (نام، جناب، ولد ...) the next one to three words are the name, up to a stop word.
Same result on the Presidio path and the regex fallback (detectors.find calls this for PERSON on both).
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import List, Tuple

_URDU = "\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF"
_TOKEN = re.compile(rf"[A-Za-z]+|[{_URDU}]+")
_NEXT = re.compile(rf"[ \t]{{1,2}}([A-Za-z]+|[{_URDU}]+)")
_GAP = re.compile(r"[ \t]{1,2}")                 # name words sit on one line, one or two spaces apart
_WINDOW = 30                                     # characters before a name searched for a context word
SCORE = 0.8


@lru_cache(maxsize=1)
def _data():
    import yaml
    raw = yaml.safe_load((Path(__file__).parent / "data" / "pk_names.yml").read_text(encoding="utf-8"))
    words = lambda k: [str(w) for w in raw[k]]
    alt = lambda ws: "|".join(sorted((re.escape(w).replace(r"\ ", r"\s+") for w in ws), key=len, reverse=True))
    return {
        "latin": {w.lower() for w in words("first_names") + words("surnames")},
        "urdu": set(words("urdu_names")),
        "stop": set(words("urdu_stop")),
        "after": {w.lower() for w in words("context_after")} | set(words("urdu_context_after")),
        # a context word ending the text before the name, with at most one other word in between
        "before": re.compile(rf"(?i)(?<![\w{_URDU}])(?:{alt(words('context_before') + words('urdu_context_before'))})"
                             rf"(?![\w{_URDU}])[\s.:,،\-]*(?:[\w{_URDU}]+[ \t]+)?$"),
        "urdu_lead": re.compile(rf"(?<![{_URDU}])(?:{alt(words('urdu_context_before'))})(?![{_URDU}])[\s:،,.\-]*"),
    }


def _is_urdu(word: str) -> bool:
    return bool(re.match(rf"[{_URDU}]", word))


def _runs(text: str) -> List[List[re.Match]]:
    """Runs of list names: same script, on one line, one or two spaces apart."""
    d = _data()
    runs: List[List[re.Match]] = []
    for m in _TOKEN.finditer(text):
        w = m.group()
        if not (w in d["urdu"] if _is_urdu(w) else w.lower() in d["latin"]):
            continue
        prev = runs[-1][-1] if runs else None
        if prev is not None and _is_urdu(prev.group()) == _is_urdu(w) and _GAP.fullmatch(text[prev.end():m.start()]):
            runs[-1].append(m)
        else:
            runs.append([m])
    return runs


def _has_context(text: str, start: int, end: int) -> bool:
    d = _data()
    before = text[max(0, start - _WINDOW):start].split("\n")[-1]
    if d["before"].search(before):
        return True
    nxt = _NEXT.match(text, end)
    return bool(nxt and nxt.group(1).lower() in d["after"])


def find(text: str) -> List[Tuple[int, int, float]]:
    """(start, end, score) of each name found."""
    if not text:
        return []
    out: List[Tuple[int, int, float]] = []
    for run in _runs(text):
        start, end = run[0].start(), run[-1].end()
        urdu = _is_urdu(run[0].group())
        capitalised = urdu or all(m.group()[0].isupper() for m in run)
        if (len(run) >= 2 and capitalised) or _has_context(text, start, end):
            out.append((start, end, SCORE))
    out.extend(_urdu_after_context(text))
    return out


def _urdu_after_context(text: str) -> List[Tuple[int, int, float]]:
    """In Urdu script, the one to three words after a context word, up to a stop word ("جناب زلفی بخاری صاحب")."""
    d = _data()
    out = []
    for lead in d["urdu_lead"].finditer(text):
        pos, words = lead.end(), []
        while len(words) < 3:
            m = _TOKEN.match(text, pos)
            if not m or not _is_urdu(m.group()) or m.group() in d["stop"]:
                break
            words.append(m)
            gap = _GAP.match(text, m.end())
            if not gap:
                break
            pos = gap.end()
        if words:
            out.append((words[0].start(), words[-1].end(), SCORE))
    return out
