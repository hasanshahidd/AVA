"""What the data-protection page and the browser guard find in a text, using CAIVA's existing detectors only.

Secrets: the gateway detector's secret entities (detectors.find with custom_data secret_entities) plus the shapes the
data-leak rule counts (ai_observability/leaks.py: provider keys, JWTs, Bearer tokens, private keys, passwords in a
URL, quoted password literals). Overlapping secret spans count once. Personal data: detectors.find on the original
text; a personal-data hit inside a secret is not counted again. The masked text is exactly what the gateway stores
(content.mask with personal data masked). Nothing here stores or logs the text.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

# key -> (label, detector entity, example, browser kind?)
KINDS: Dict[str, Tuple[str, Optional[str], str, bool]] = {
    "secret": ("Passwords, keys and tokens", None, "password=Winter2024!x", True),
    "card": ("Card numbers", "CREDIT_CARD", "Card 4111 1111 1111 1111", True),
    "cnic": ("CNIC", "PK_CNIC", "CNIC 35202-1234567-1", True),
    "iban": ("IBAN / account numbers", "IBAN_CODE", "IBAN PK36SCBL0000001123456702", True),
    "ntn": ("NTN", "PK_NTN", "NTN 1234567-8", True),
    "passport": ("Passport numbers", "PK_PASSPORT", "Passport AB1234567", True),
    "ssn": ("US SSN", "US_SSN", "SSN 536-22-1234", True),
    "email": ("E-mail addresses", "EMAIL_ADDRESS", "jane.roe@example.com", True),
    "person": ("Names", "PERSON", "Ali Khan", False),
}
BROWSER_KINDS = [k for k, v in KINDS.items() if v[3]]
_BY_ENTITY = {v[1]: k for k, v in KINDS.items() if v[1]}


_DOTTED = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+$")


def _value_ok(value: str) -> bool:
    """An unquoted "password: value" counts only when the value looks like one (the extension's valueOk): a letter
    and a digit, or three kinds of character; never a placeholder or a dotted name without digits (self.password)."""
    from grc.modules.ai_observability import leaks
    if leaks._PLACEHOLDER.search(value) or (_DOTTED.match(value) and not re.search(r"\d", value)):
        return False
    return bool(re.search(r"[A-Za-z]", value) and re.search(r"\d", value)) or leaks._classes(value) >= 3


def _detector_secret_ok(text: str, h) -> bool:
    """The gateway masks every key=value pair it finds; here a pair (PASSWORD, or a ;-style connection string
    entry) needs a password-like value so "password: required" is not a secret."""
    hit = text[h.start:h.end]
    if h.entity != "PASSWORD" and not (h.entity == "CONNECTION_STRING" and "://" not in hit):
        return True
    return _value_ok(re.split(r"[:=]", hit, maxsplit=1)[-1].strip().strip("\"'"))


def _secret_spans(text: str) -> List[Tuple[int, int]]:
    """Secret spans, overlaps merged. A leak-rule shape counts only when leaks.secrets() accepts it on its own."""
    from grc.ai_gateway import detectors
    from grc.modules.ai_observability import leaks
    spans = [(h.start, h.end) for h in detectors.find(text, list(detectors.custom_data().get("secret_entities") or []))
             if _detector_secret_ok(text, h)]
    for rx in [rx for _, rx in leaks._SHAPES] + [leaks._ASSIGN]:
        spans += [m.span() for m in rx.finditer(text) if leaks.secrets(m.group(0))]
    merged: List[List[int]] = []
    for s, e in sorted(spans):
        if merged and s < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def find(text: str, kinds: Optional[List[str]] = None) -> List[Dict[str, object]]:
    """[{kind, label, start, end}] in text order; kinds limits the kinds looked for (default: all)."""
    from grc.ai_gateway import detectors
    want = kinds or list(KINDS)
    hits = [(s, e, "secret") for s, e in _secret_spans(text)] if "secret" in want else []
    entities = [KINDS[k][1] for k in want if KINDS[k][1]]
    for h in detectors.find(text, entities):
        if all(h.end <= s or h.start >= e for s, e, _ in hits):
            hits.append((h.start, h.end, _BY_ENTITY[h.entity]))
    return [{"kind": k, "label": KINDS[k][0], "start": s, "end": e} for s, e, k in sorted(hits)]


def counts(hits: List[Dict[str, object]]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for h in hits:
        out[h["kind"]] = out.get(h["kind"], 0) + 1
    return out


def browser_action(found: Dict[str, int], rules: Dict[str, str]) -> str:
    """block when any kind found is set to block, else warn when any is set to warn, else allow."""
    actions = {rules.get(k, "off") for k, n in found.items() if n and k in BROWSER_KINDS}
    return "block" if "block" in actions else "warn" if "warn" in actions else "allow"


def masked(text: str) -> str:
    """The text as the gateway would store it: secrets as ***, personal data as <ENTITY>."""
    from grc.ai_gateway.customer.content import mask
    return mask(text, True)[0]
