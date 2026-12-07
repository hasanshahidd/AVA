"""One secret-masking function for text CAIVA stores (the AI gateway's captured prompts and replies).

``mask_secrets(text) -> (masked, count)`` masks what the gateway secret detector finds (the guardrails'
``secret_entities``) plus the shared CAIVA rules (the same list as agent 1.3.6):
- key/value pairs whose key names a secret (``key=value`` and ``"key": value``);
- PEM private-key blocks; ``Bearer <token>``; ``user:pass@`` in URLs;
- any opaque run of 40+ characters of ``[A-Za-z0-9+/_-]``.
Kept this small on purpose: it will delegate to the shared grc/services/redact.py once that lands.
"""
from __future__ import annotations

import logging
import re
from typing import Tuple

logger = logging.getLogger(__name__)

MASK = "***"
_SEP = r"[ _-]?"
_TERMS = (r"pass|pwd|secret|token|credential|auth|session|cookie|"
          rf"api{_SEP}key|private{_SEP}key|access{_SEP}key|connection{_SEP}string")
_KEY = rf"[A-Za-z0-9_. -]{{0,40}}?(?:{_TERMS})[A-Za-z0-9_.-]{{0,40}}"

_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)", re.S)
_QUOTED_PAIR = re.compile(rf"""(["'])({_KEY})\1(\s*:\s*)("(?:[^"\\]|\\.)*"|'[^']*'|[^\s,}}\]]+)""", re.I)
_PAIR = re.compile(rf"""(?<![A-Za-z0-9_])({_KEY})(\s*=\s*)("[^"]*"|'[^']*'|[^\s&;,]+)""", re.I)
_BEARER = re.compile(r"\b(bearer)\s+[A-Za-z0-9._~+/=-]+", re.I)
_URL_CREDS = re.compile(r"\b([a-z][a-z0-9+.-]*://)[^\s:/@]+:[^\s@/]+@", re.I)
_OPAQUE = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{40,}(?![A-Za-z0-9+/_-])")


def _quoted_value(v: str) -> str:
    return f'"{MASK}"' if v.startswith('"') else f"'{MASK}'" if v.startswith("'") else MASK


def _rules(text: str) -> Tuple[str, int]:
    n = 0
    text, k = _PEM.subn(MASK, text); n += k
    text, k = _QUOTED_PAIR.subn(lambda m: f"{m[1]}{m[2]}{m[1]}{m[3]}{_quoted_value(m[4])}"
                                if m[4] not in (f'"{MASK}"', f"'{MASK}'", MASK) else m[0], text); n += k
    text, k = _PAIR.subn(lambda m: f"{m[1]}{m[2]}{_quoted_value(m[3])}" if MASK not in m[3] else m[0], text); n += k
    text, k = _BEARER.subn(lambda m: f"{m[1]} {MASK}", text); n += k
    text, k = _URL_CREDS.subn(lambda m: f"{m[1]}{MASK}:{MASK}@", text); n += k
    text, k = _OPAQUE.subn(MASK, text); n += k
    return text, n


def _detector(text: str) -> Tuple[str, int]:
    from . import detectors
    entities = list(detectors.custom_data().get("secret_entities") or [])
    hits = detectors.find(text, entities)
    out, last = [], 0
    for h in hits:
        out.append(text[last:h.start]); out.append(MASK); last = h.end
    out.append(text[last:])
    return "".join(out), len(hits)


def mask_secrets(text: str) -> Tuple[str, int]:
    """(text with every secret replaced by ***, how many were masked). Never returns the input unmasked: if the
    detector fails, the rule pass still runs and the failure is logged."""
    if not text:
        return text, 0
    masked, n = _rules(text)
    try:
        masked, k = _detector(masked)
        n += k
    except Exception:  # noqa: BLE001 - the regex rules above already ran; keep them rather than nothing
        logger.exception("secret detector failed; rule-based masking only")
    return masked, n
