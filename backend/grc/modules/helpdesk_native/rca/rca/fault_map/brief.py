# Ported from Avacom (avacom/rca/fault_map/brief.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""The root cause in brief, for the panel that opens on the map's root (``grc.modules.helpdesk_native.rca.rca.fault_map``): what
happened, why (the chain from the cause to the symptoms), the cause with its graded confidence, the top
cited evidence and the fix in short, with its owner."""

import re

from grc.modules.helpdesk_native.rca.rca.fault_map.answer import Brief, BriefEvidence, BriefFix, Component, Owner
from grc.modules.helpdesk_native.rca.rca.fault_map.reading import Evidence, cited, own_hypothesis, probable_cause
from grc.modules.helpdesk_native.rca.rca.fault_map.signals import series_label

BRIEF_EVIDENCE = 3
BRIEF_FIX_STEPS = 4
MAX_TITLE = 140
MAX_ACTION = 160
MAX_WHY = 5
MAX_HELD_BACK = 3
_SENTENCES = re.compile(r"(?<=[.!?])\s+")
# the words that join a cause to its effect in a probable cause's statement
_CHAIN = re.compile(r"(?i)[,;]?\s*\b(?:which in turn (?:caused|led to)|in turn|causing|caused|leading to|led to"
                    r"|resulting in|results in|so that)\b\s*")
_DANGLING = re.compile(r"(?i)(?:,?\s*\b(?:which|this|that|and|subsequent)\s*)+$")
_GROUPS = {"alert": "alerts", "metric": "metrics", "pattern": "logs", "record": "logs"}


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def chain(statement: str) -> list[str]:
    """The statement's steps from the cause to the symptoms, where its words join them ("caused", "leading
    to"...); the whole statement when they do not."""
    steps = []
    for sentence in _SENTENCES.split(str(statement or "").strip()):
        for part in _CHAIN.split(sentence):
            part = _DANGLING.sub("", part.strip(" ,;.")).strip(" ,;.")
            if len(part) > 2 and part.lower() not in ("this", "it", "that"):
                first = part.split(" ", 1)[0]
                steps.append(part[0].upper() + part[1:] if first.isalpha() else part)  # never Hsm-02
    return steps[:MAX_WHY] or ([statement.strip()] if str(statement or "").strip() else [])


def _title(item_id: str, seen: Evidence) -> str:
    item = seen.items[item_id]
    if item.kind == "metric":
        return series_label(item.series or {})
    return _clip(next((text for text in item.texts if text.strip()), item_id), MAX_TITLE)


def top_evidence(report: dict, root: str, root_about: list[str], seen: Evidence) -> list[BriefEvidence]:
    """The cited evidence that best shows the cause: about the root first, one of each kind (alerts, metric
    series, event logs) before a second of any, and never a record beside its own pattern."""
    candidates = [item_id for item_id in cited(report) if item_id in seen.items]
    near = set(root_about)
    candidates.sort(key=lambda item_id: item_id not in near)  # stable: in the order cited
    chosen: list[str] = []

    def same_fact(item_id: str) -> bool:
        pattern = seen.pattern_of.get(item_id)
        return (pattern in chosen) or any(seen.pattern_of.get(other) == item_id for other in chosen)

    for kinds_seen in (set(), None):
        for item_id in candidates:
            group = _GROUPS[seen.items[item_id].kind]
            if len(chosen) == BRIEF_EVIDENCE or item_id in chosen or same_fact(item_id):
                continue
            if kinds_seen is None or group not in kinds_seen:
                chosen.append(item_id)
                if kinds_seen is not None:
                    kinds_seen.add(group)
    hosts = {item_id: sorted(seen.hosts.get(item_id, ())) for item_id in chosen}
    return [BriefEvidence(id=item_id, kind=seen.items[item_id].kind, title=_title(item_id, seen),
                          host=root if root in hosts[item_id] else (hosts[item_id][0] if hosts[item_id] else None))
            for item_id in chosen]


def brief(report: dict, root: Component, root_about: list[str], seen: Evidence) -> Brief:
    cause = probable_cause(report)
    fault = root.fault
    what = f"{root.name} ({root.module})" + (f": {fault.name.lower()}, {fault.label}" if fault else "")
    basis = cause.get("confidence_basis") if isinstance(cause.get("confidence_basis"), dict) else {}
    held_back = [str(reason.get("text")) for reason in basis.get("reasons") or []
                 if isinstance(reason, dict) and reason.get("limit") and reason.get("text")][:MAX_HELD_BACK]
    steps = [step for step in report.get("fix_steps") or [] if isinstance(step, dict)]
    owner = report.get("owner") if isinstance(report.get("owner"), dict) else {}
    claimed = cause.get("claimed_confidence")
    own = own_hypothesis(report)
    return Brief(
        component=root.id,
        what=what,
        why=chain(str(cause.get("statement") or "")),
        cause=str(cause.get("statement") or ""),
        hypothesis=(own or {}).get("id"),
        confidence=cause.get("confidence") if cause.get("confidence") in ("high", "medium", "low") else "low",
        claimed_confidence=claimed if claimed and claimed != cause.get("confidence") else None,
        reason=str(cause.get("confidence_reason") or ""),
        held_back=held_back,
        evidence=top_evidence(report, root.id.split(":", 1)[1], root_about, seen),
        fix=[BriefFix(action=_clip(step.get("action") or "", MAX_ACTION), kind=str(step.get("kind") or ""),
                      risk=str(step.get("risk") or ""), host=str(step.get("host") or ""))
             for step in steps[:BRIEF_FIX_STEPS]],
        fix_steps=len(steps),
        owner=Owner(team=str(owner.get("team") or ""), reason=str(owner.get("reason") or "")),
    )
