"""One secret-masking function for text CAIVA stores (the AI gateway's captured prompts and replies).

``mask_secrets(text) -> (masked, count)`` masks what the gateway secret detector finds (the guardrails'
``secret_entities``) plus the shared CAIVA rules (the same list as agent 1.3.6):
- key/value pairs whose key names a secret (``key=value`` and ``"key": value``);
- PEM private-key blocks; ``Bearer <token>``; ``user:pass@`` in URLs;
- any opaque run of 40+ characters of ``[A-Za-z0-9+/_-]``.
Kept this small on purpose: it will delegate to the shared grc/services/redact.py once that lands.

Limits (what this does NOT catch; stored text can still hold these):
- secrets written as prose ("the password is the name of my dog plus 42", "my PIN is four four one two");
- short secrets (under 40 characters) with no secret-like key name next to them, e.g. a bare "Hunter2!";
- a secret split across messages, lines, list items or tool-call argument fragments;
- key names in other languages (only the English terms above are known);
- encodings the rules do not decode (a URL-encoded, hex or rot13 secret under 40 characters);
- personal data: that is the separate PII mask (tenant setting), not this function.
Callers cap each text before masking (content.PAYLOAD_CAP); the rules are linear in the text's length.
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
_TERM = re.compile(_TERMS, re.I)      # cheap pre-check: the pair rules try up to 80 characters per position
_PAIR = re.compile(rf"""(?<![A-Za-z0-9_])({_KEY})(\s*=\s*)("[^"]*"|'[^']*'|[^\s&;,]+)""", re.I)
_BEARER = re.compile(r"\b(bearer)\s+[A-Za-z0-9._~+/=-]+", re.I)
# The lookbehind (not \b) lets a scheme start at one place per run: \b retried every "a." of "a.a.a…" (quadratic).
_URL_CREDS = re.compile(r"(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*://)[^\s:/@]+:[^\s@/]+@", re.I)
_OPAQUE = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{40,}(?![A-Za-z0-9+/_-])")


def _quoted_value(v: str) -> str:
    return f'"{MASK}"' if v.startswith('"') else f"'{MASK}'" if v.startswith("'") else MASK


def _rules(text: str) -> Tuple[str, int]:
    n = 0
    text, k = _PEM.subn(MASK, text); n += k
    if _TERM.search(text):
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
