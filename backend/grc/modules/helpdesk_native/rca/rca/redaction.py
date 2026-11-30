# Ported from Avacom (avacom/rca/redaction.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Mask credentials and personal data before evidence leaves for an AI service (Phase 6.7).

What an RCA needs stays: hosts, services, user names, addresses, times and
messages. What it never needs goes: passwords, keys and tokens wherever they
appear, card numbers (Luhn-checked), IBANs (checksum-checked) and email
addresses. Each replacement is counted, so the RCA can say what was removed.
"""

import re
from collections import Counter
from typing import Any

# a name that holds a secret, also inside a longer one: db_password, access_token, AWS_SECRET_ACCESS_KEY
_SECRET_WORD = (r"pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key"
                r"|credentials?|cookie|session[_-]?id")
_SECRET_KEY = re.compile(rf"(?i)(?:{_SECRET_WORD})|^authorization$")
MAX_KEY_PART = 64  # characters of a key before and after its secret word
_RULES = (
    # also a key cut off before its END line
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----|[\s\S]*$)"),
     "[PRIVATE KEY]"),
    ("bearer token", re.compile(r"(?i)\b(bearer|basic|digest|token|apikey|negotiate)\s+[A-Za-z0-9._~+/=-]{8,}"),
     r"\1 [REDACTED]"),
    ("token", re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), "[TOKEN]"),
    ("access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[ACCESS KEY]"),
    ("api key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}|\bmsn_[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}"
                           r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"), "[KEY]"),
    ("url credentials", re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,30}://)[^\s:/@]+:[^\s@/]+@"), r"\1[REDACTED]@"),
    # key=value, key: value, and "key": "value" (JSON inside a line); not masked twice. A key starts
    # a word and is bounded, so a long line of repeated words is scanned once, not once per letter.
    ("secret", re.compile(
        rf"(?i)(?<![\w.-])([\"']?)([\w.-]{{0,{MAX_KEY_PART}}}?(?:{_SECRET_WORD})[\w.-]{{0,{MAX_KEY_PART}}})\1"
        rf"(\s*[:=]\s*)(?![\"']?\[[A-Z ]+\])(\"[^\"]*\"|'[^']*'|[^\s,;&}}]+)"),
     r"\1\2\1\3[REDACTED]"),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"), "[EMAIL]"),
)
_CARD = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
# what every redactor masks, as Settings → AI lists it
ALWAYS_MASKED = ("Passwords, keys and tokens, wherever they appear", "Private keys",
                 "User names and passwords inside URLs", "Card numbers (Luhn-checked)", "IBANs (checksum-checked)",
                 "Email addresses")
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_HEXTET = r"[0-9A-Fa-f]{1,4}"
# masked only when a tenant asks for it (Settings → AI): the AI then cannot name a host known only by its
# address. IPv4 may carry tcpdump's port (10.0.0.1.443); IPv6 needs eight groups or a "::", so times
# (12:30:45) and MAC addresses stay.
OPTIONAL = {
    "ip address": (re.compile(
        rf"(?<![A-Za-z0-9.]){_OCTET}(?:\.{_OCTET}){{3}}(?=\.\d{{1,5}}(?![\w.])|(?![A-Za-z0-9]|\.\d))"
        rf"|(?<![\w:])(?:(?:{_HEXTET}:){{7}}{_HEXTET}|{_HEXTET}(?::{_HEXTET}){{0,6}}::(?:{_HEXTET}(?::{_HEXTET}){{0,6}})?"
        rf"|::{_HEXTET}(?::{_HEXTET}){{0,6}})(?![\w:]|\.\d)"), "[IP]"),
}


def _luhn(digits: str) -> bool:
    total = 0
    for position, char in enumerate(reversed(digits)):
        number = int(char)
        if position % 2:
            number = number * 2 - 9 if number > 4 else number * 2
        total += number
    return total % 10 == 0


def _iban(candidate: str) -> bool:
    compact = candidate.replace(" ", "")
    if not 15 <= len(compact) <= 34:
        return False
    rearranged = compact[4:] + compact[:4]
    return int("".join(str(int(char, 36)) for char in rearranged)) % 97 == 1


class Redactor:
    """Redact text and JSON-like values; ``counts`` says what was replaced. ``skip`` names
    rules not to apply (an audit line keeps the email address of whoever acted); ``extra``
    names ``OPTIONAL`` rules to apply as well."""

    def __init__(self, skip: tuple[str, ...] = (), extra: tuple[str, ...] = ()):
        self.counts: Counter = Counter()
        self.rules = [rule for rule in _RULES if rule[0] not in skip] + [(name, *OPTIONAL[name]) for name in extra]

    def text(self, value: str) -> str:
        for name, pattern, replacement in self.rules:
            value, found = pattern.subn(replacement, value)
            self.counts[name] += found
        value = _CARD.sub(self._card, value)
        return _IBAN.sub(self._iban, value)

    def _card(self, match: re.Match) -> str:
        digits = re.sub(r"\D", "", match.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            self.counts["card number"] += 1
            return "[CARD]"
        return match.group()

    def _iban(self, match: re.Match) -> str:
        if _iban(match.group()):
            self.counts["iban"] += 1
            return "[IBAN]"
        return match.group()

    def value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {key: self._field(key, item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.value(item) for item in value]
        return value

    def _field(self, key: Any, item: Any) -> Any:
        if isinstance(key, str) and _SECRET_KEY.search(key) and item not in (None, "", [], {}, "[REDACTED]"):
            self.counts["secret"] += 1
            return "[REDACTED]"
        return self.value(item)

    def summary(self) -> dict[str, int]:
        return {name: count for name, count in sorted(self.counts.items()) if count}
