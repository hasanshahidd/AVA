"""The bank's own rules: words and patterns it names (project code names, internal terms, its own ID formats), each
set to hide the match or stop the request. Stored in the "own_rules" guardrail row (settings.py), run on every
prompt by the input side of the gateway (gateway._scan_messages), so CAIVA's own AI calls, the customer gateway and
the Test a prompt console all apply them.

A pattern is the bank's input, so it is checked before it is saved and bounded when it runs:
- at most 300 characters, compiled with the ``regex`` module (same syntax as Python's ``re``);
- refused when it can match empty text, or has a quantifier on a group that already repeats ("(a+)+");
- refused when it takes too long on long probe texts; and every run has a time limit (``regex``'s timeout), after
  which a "stop" rule still stops the request and a "hide" rule is reported.
"""
from __future__ import annotations

import logging
import re
from functools import lru_cache
from typing import Any, Dict, List, Tuple

import regex

logger = logging.getLogger(__name__)

KINDS = ("keyword", "regex")
ACTIONS = ("redact", "block")
FIELDS = ("name", "kind", "pattern", "action")
MAX_RULES = 100
MAX_NAME = 80
MAX_PATTERN = 300
CHECK_TIMEOUT_S = 0.05      # a probe text must finish within this when the rule is saved
RUN_TIMEOUT_S = 0.25        # one rule over one prompt text
MASK = "<HIDDEN>"
# a group that ends in a quantifier and is itself repeated: the classic catastrophic-backtracking shape
_NESTED = re.compile(r"\((?:[^()\\]|\\.)*(?:[*+]|\{\d*,?\d*\})\)[*+{]")
_PROBES = tuple(c * 5000 + "!" for c in ("a", "1", " ", "x-", "aA1. ", "\n"))


@lru_cache(maxsize=512)
def _compiled(kind: str, pattern: str) -> "regex.Pattern":
    if kind == "keyword":   # whole words, any case, any run of spaces between the words
        body = r"\s+".join(regex.escape(w) for w in pattern.split())
        return regex.compile(rf"(?<!\w){body}(?!\w)", regex.IGNORECASE | regex.V0)
    return regex.compile(pattern, regex.V0)


def _check_pattern(kind: str, pattern: str) -> None:
    try:
        rx = _compiled(kind, pattern)
    except regex.error as exc:
        raise ValueError(f"is not valid ({exc})")
    if kind == "keyword":
        return
    if _NESTED.search(pattern):
        raise ValueError("repeats a group that already repeats, e.g. (a+)+; this can hang. Simplify it")
    for probe in ("", "a", "test 123", "x y"):
        if any(m.end() == m.start() for m in rx.finditer(probe, timeout=CHECK_TIMEOUT_S)):
            raise ValueError("can match empty text, so it would match everywhere")
    try:
        for probe in _PROBES:
            rx.search(probe, timeout=CHECK_TIMEOUT_S)
    except TimeoutError:
        raise ValueError("takes too long on long text; simplify it")


def validate_rules(raw: Any) -> List[Dict[str, str]]:
    """The rules as stored. Raises ValueError naming the rule and what is wrong."""
    if not isinstance(raw, list) or len(raw) > MAX_RULES:
        raise ValueError(f"your own rules must be a list of at most {MAX_RULES}")
    out = []
    for i, r in enumerate(raw, 1):
        if not isinstance(r, dict) or set(r) - set(FIELDS):
            raise ValueError(f"rule {i} may only have {', '.join(FIELDS)}")
        name = str(r.get("name") or "").strip()
        kind, action = r.get("kind"), r.get("action")
        pattern = r.get("pattern") if isinstance(r.get("pattern"), str) else ""
        label = f"rule {i} ({name})" if name else f"rule {i}"
        if not name or len(name) > MAX_NAME:
            raise ValueError(f"{label} needs a name of 1 to {MAX_NAME} characters")
        if kind not in KINDS or action not in ACTIONS:
            raise ValueError(f"{label}: type must be a word or a pattern, and it must hide or stop")
        if not pattern.strip() or len(pattern) > MAX_PATTERN:
            raise ValueError(f"{label} needs a {'word' if kind == 'keyword' else 'pattern'} of 1 to {MAX_PATTERN} characters")
        if kind == "keyword":
            pattern = " ".join(pattern.split())
        try:
            _check_pattern(kind, pattern)
        except ValueError as exc:
            raise ValueError(f"{label}: the pattern {exc}")
        out.append({"name": name, "kind": kind, "pattern": pattern, "action": action})
    return out


def apply(text: str, rules: List[Dict[str, str]]) -> Tuple[str, List[Tuple[Dict[str, str], int, bool]]]:
    """(text with every "hide" rule's matches replaced, [(rule, matches, timed_out)] for the rules that matched or
    ran out of time). "Stop" rules only count; the caller stops the request."""
    found = []
    for rule in rules:
        rx = _compiled(rule["kind"], rule["pattern"])
        try:
            if rule["action"] == "redact":
                text, n = rx.subn(MASK, text, timeout=RUN_TIMEOUT_S)
            else:
                n = sum(1 for _ in rx.finditer(text, timeout=RUN_TIMEOUT_S))
        except TimeoutError:
            logger.warning("AI gateway: own rule %r ran out of time", rule["name"])
            found.append((rule, 0, True))
            continue
        if n:
            found.append((rule, n, False))
    return text, found
