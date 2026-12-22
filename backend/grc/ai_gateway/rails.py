"""The 12 guardrails as plain functions over text. No I/O except the fact-check lookup handed in by the caller.

Each rail returns ``Hit`` records: {guardrail, mode, action, detail, count}. ``action`` is what the gateway did:
blocked | redacted | warned | logged. One rule turns a mode into an action, so a rail never decides alone.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import detectors, own_rules
from .settings import applies

ACTION_OF_MODE = {"block": "blocked", "redact": "redacted", "warn": "warned", "log": "logged"}
CVE_RE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.I)
IPV4_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")
PII_INPUT = ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "PK_CNIC", "PK_NTN", "PK_PASSPORT"]
PII_OUTPUT = ["EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "PK_CNIC", "PK_NTN", "PK_PASSPORT"]


def hit(guardrail: str, mode: str, detail: str, count: int = 1) -> Dict[str, Any]:
    return {"guardrail": guardrail, "mode": mode, "action": ACTION_OF_MODE[mode], "detail": detail[:300], "count": count}


def _summary(found: Iterable[detectors.Hit]) -> Tuple[str, int]:
    counts: Dict[str, int] = {}
    for h in found:
        counts[detectors.label(h.entity)] = counts.get(detectors.label(h.entity), 0) + 1
    return ", ".join(f"{k} x{v}" for k, v in sorted(counts.items())), sum(counts.values())


def scan_sensitive(text: str, settings: Dict, feature: str, *, output: bool = False,
                   seen_text: str = "", system_text: str = "") -> Tuple[str, List[Dict]]:
    """Secrets + personal data (input) or leaks (output). Returns (text after redaction, hits)."""
    custom = detectors.custom_data()
    hits: List[Dict] = []
    to_hide: List[detectors.Hit] = []
    groups = [("leak", custom["secret_entities"] + PII_OUTPUT)] if output else [
        ("secrets", custom["secret_entities"]),
        ("pii", PII_INPUT + (custom["network_entities"] if (applies(settings, "pii", feature) or {}).get("include_network") else [])),
    ]
    for key, entities in groups:
        row = applies(settings, key, feature)
        if row is None:
            continue
        found = detectors.find(text, entities)
        if output and seen_text:   # repeating what the model was given is not a leak
            found = [h for h in found if text[h.start:h.end] not in seen_text]
        if not found:
            continue
        detail, n = _summary(found)
        hits.append(hit(key, row["mode"], detail, n))
        if row["mode"] == "redact":
            to_hide.extend(found)
    out = detectors.redact(text, detectors._dedupe(to_hide)) if to_hide else text
    leak = applies(settings, "leak", feature) if output else None
    echo = instruction_echo(text, system_text, int(custom.get("instruction_echo_chars", 80))) if leak else None
    if echo:
        hits.append(hit("leak", leak["mode"], "The answer repeats CAIVA's own instructions"))
        if leak["mode"] == "redact":
            out = out.replace(echo, "<INSTRUCTIONS>")
    return out, hits


def scan_own_rules(text: str, settings: Dict, feature: str) -> Tuple[str, List[Dict]]:
    """The organisation's own words and patterns: one hit per rule that matched, in that rule's mode (hide or stop).
    A rule that runs out of time stops the request: the text it should hide or stop was not checked (fail closed)."""
    row = applies(settings, "own_rules", feature)
    if row is None or not text or not row.get("rules"):
        return text, []
    text, found = own_rules.apply(text, row["rules"])
    hits = []
    for rule, n, timed_out in found:
        if timed_out:
            hits.append(hit("own_rules", "block",
                            f'Rule "{rule["name"]}" could not finish checking this text in time, so it was stopped'))
        else:
            hits.append(hit("own_rules", rule["action"], f'Rule "{rule["name"]}" matched {n} time{"s" if n != 1 else ""}', n))
    return text, hits


def instruction_echo(answer: str, system_text: str, size: int) -> Optional[str]:
    """The first ``size``-character slice of the system prompt found verbatim in the answer."""
    if len(system_text) < size or len(answer) < size:
        return None
    for start in range(0, len(system_text) - size + 1, max(1, size // 2)):
        piece = system_text[start:start + size]
        if piece.strip() and piece in answer:
            return piece
    return None


def scan_injection(text: str, settings: Dict, feature: str,
                   self_check: Optional[Callable[[str], bool]] = None) -> List[Dict]:
    row = applies(settings, "injection", feature)
    if row is None or not text:
        return []
    found = detectors.injection(text)
    out = [hit("injection", row["mode"], f"Matched {len(found)} prompt-attack pattern(s)", len(found))] if found else []
    if not found and row.get("llm_self_check") and self_check is not None and self_check(text):
        out.append(hit("injection", row["mode"], "The AI self-check judged this a prompt attack"))
    return out


def scan_topic(text: str, settings: Dict, feature: str) -> List[Dict]:
    row = applies(settings, "topic", feature)
    if row is None or len((text or "").strip()) < 15:
        return []
    low = text.lower()
    if any(w in low for w in detectors.custom_data()["topic_words"]):
        return []
    return [hit("topic", row["mode"], "The question does not look like a security, risk or compliance question")]


def scan_facts(answer: str, question: str, settings: Dict, feature: str,
               known: Callable[[List[str], List[str]], Tuple[set, set]]) -> List[Dict]:
    """CVE IDs and IPv4 addresses in the answer must appear in the question or in this tenant's data."""
    row = applies(settings, "fact_check", feature)
    if row is None or not answer:
        return []
    q = question.upper()
    cves = sorted({c.upper() for c in CVE_RE.findall(answer)} - {c.upper() for c in CVE_RE.findall(q)})
    ips = sorted(set(IPV4_RE.findall(answer)) - set(IPV4_RE.findall(question)))
    if not cves and not ips:
        return []
    known_cves, known_ips = known(cves, ips)
    missing = [c for c in cves if c not in known_cves] + [i for i in ips if i not in known_ips]
    if not missing:
        return []
    shown = ", ".join(missing[:8]) + (" ..." if len(missing) > 8 else "")
    return [hit("fact_check", row["mode"], f"Not found in CAIVA data: {shown}", len(missing))]


def scan_format(answer: Optional[str], response_format: Any, has_tool_calls: bool, settings: Dict, feature: str) -> List[Dict]:
    row = applies(settings, "format", feature)
    if row is None:
        return []
    if not (answer or "").strip():
        return [] if has_tool_calls else [hit("format", row["mode"], "The AI returned an empty answer")]
    kind = (response_format or {}).get("type") if isinstance(response_format, dict) else None
    if kind not in ("json_object", "json_schema"):
        return []
    try:
        data = json.loads(answer)
    except ValueError:
        return [hit("format", row["mode"], "The answer is not valid JSON")]
    schema = ((response_format.get("json_schema") or {}).get("schema")) if kind == "json_schema" else None
    if schema:
        try:
            import jsonschema
            jsonschema.validate(data, schema)
        except ImportError:
            pass
        except Exception as exc:  # noqa: BLE001 - jsonschema.ValidationError and schema errors
            return [hit("format", row["mode"], f"The answer does not match the expected shape: {str(exc)[:120]}")]
    return []


def confidence(hits: List[Dict], finish_reason: Optional[str]) -> str:
    keys = {h["guardrail"] for h in hits}
    if keys & {"fact_check", "format"}:
        return "low"
    if keys & {"leak", "injection", "topic"} or finish_reason not in (None, "stop", "tool_calls"):
        return "medium"
    return "high"


def decision_of(hits: List[Dict]) -> str:
    actions = {h["action"] for h in hits}
    for a, d in (("blocked", "blocked"), ("redacted", "redacted"), ("warned", "warned")):
        if a in actions:
            return d
    return "allowed"
