"""What the data-leak rule counts: real secrets and real personal data, each value once per session.

Masking (grc.ai_gateway.masking) stays wide on purpose: it hides anything that may be a secret, e.g. every 40+
character run (file paths, test names, git hashes) and every "session = ..." / "token: ..." pair in code. That is
right for stored text and wrong for an alert: it made the rule fire on nearly every coding question. The rule counts
only what is a secret by its shape or by an assignment of a literal to a secret's name:
- private-key blocks; provider keys with a known prefix (AWS, GitHub, Slack, OpenAI / Anthropic sk-, Google AIza,
  Stripe live keys); JWTs; Bearer tokens; a password in a URL (user:pass@);
- password / secret / API key / access key / token = "<literal of 8+ characters with 2+ kinds of character>", not a
  placeholder (***, ${...}, <...>, your-..., changeme, example...);
and, of personal data, card numbers, IBANs, CNICs and SSNs (not e-mail addresses: every commit and config has one).
Each value is kept only as a 16-hex sha256 prefix, so the same value seen again in a session is not counted again.
"""
from __future__ import annotations

import hashlib
import re
from typing import Dict, Iterable, Tuple

_SHAPES: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("private key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[A-Za-z0-9+/=\s]{40,}")),
    ("AWS key", re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("API key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{24,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("Stripe key", re.compile(r"\b[rs]k_live_[0-9A-Za-z]{20,}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("bearer token", re.compile(r"\bBearer\s+([A-Za-z0-9._~+/-]{20,}=*)")),
    ("password in a URL", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@'\"]+:([^\s@/'\"]{4,})@", re.I)),
)
_NAMES = (r"password|passwd|pwd|secret|client[_-]?secret|api[_-]?key|apikey|access[_-]?key|secret[_-]?key|"
          r"private[_-]?key|auth[_-]?token|access[_-]?token|refresh[_-]?token|bot[_-]?token")
# NAME = "literal" / "NAME": "literal" / NAME: 'literal' (a quoted literal: code passing a variable is no leak)
_ASSIGN = re.compile(rf"""(?<![A-Za-z0-9_])["']?(?:{_NAMES})["']?\s*[:=]\s*(["'])([^"'\s]{{8,200}})\1""", re.I)
_PLACEHOLDER = re.compile(r"\*\*\*|\$\{|\{\{|<|>|^x+$|your|change.?me|example|placeholder|dummy|redacted|\.\.\.|"
                          r"^(?:password|secret|token|none|null|true|false|undefined)$", re.I)
PII_KINDS = ("CREDIT_CARD", "IBAN_CODE", "US_SSN", "PK_CNIC")     # personal data the rule counts


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:16]


def _classes(v: str) -> int:
    return sum(bool(re.search(p, v)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))


def secrets(text: str) -> Dict[str, str]:
    """{value digest: kind} of the real secrets in text."""
    out: Dict[str, str] = {}
    for kind, rx in _SHAPES:
        for m in rx.finditer(text):
            v = m.group(m.lastindex or 0)
            # a key's shape is the proof (a documented example key still counts); a user:pass is checked like a literal
            if kind != "password in a URL" or not _PLACEHOLDER.search(v):
                out.setdefault(digest(v), kind)
    for m in _ASSIGN.finditer(text):
        v = m.group(2)
        if _classes(v) >= 2 and not _PLACEHOLDER.search(v):
            out.setdefault(digest(v), "password or key")
    return out


def personal(masked: str, hits: Iterable, readable) -> Dict[str, str]:
    """{value digest: kind} of the detector's personal-data hits the rule counts (card, IBAN, CNIC, SSN)."""
    return {digest(masked[h.start:h.end]): readable(h.entity) for h in hits if h.entity in PII_KINDS}
