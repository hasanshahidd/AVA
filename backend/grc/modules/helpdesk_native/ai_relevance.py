"""How well an AI form suggestion matches what it is about (ai_assist.validate applies these).

The AI rates its own confidence and rates almost everything at the cap, so on open-ended lists
(saved replies, catalogue items) a printer ticket got "Ask Outlook version" at 90%. Here:

  * ``overlap``: the share of an option's words (title + what it is for) that appear in the text.
    No shared word = no suggestion; the confidence shown is capped by how much matches.
  * ``grounded``: a text value the form says comes FROM the typed text (a supplier name) must mostly
    be made of words that are in it, so an invented vendor is dropped.
  * ``resolve_consistent``: a resolution code is dropped when the AI's own notes say the issue is
    not resolved.

Pure: no DB, no AI.
"""
from __future__ import annotations

import re

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "the and for are but not you your our was were has have had can cant could would should will with from "
    "this that these those into onto about after before when what which who why how all any some its it's "
    "they them their there here also just still been being does did doing done please thanks thank need needs "
    "ask asks want wants get gets got let make made use used using via per new issue issues problem problems "
    "ticket tickets user users request requests help".split())
STEM = 5           # "printer"/"printing" -> "print"
FULL_MATCH = 4     # this many shared words counts as a full match
MATCH_FLOOR = 0.5  # what a single shared word starts from...
MATCH_SPAN = 0.4   # ...up to 0.9 at a full match (the inferred-value cap)
GROUNDED_SHARE = 0.6


def _stem(w: str) -> str:
    return (w[:-1] if len(w) > 3 and w.endswith("s") else w)[:STEM]  # "jams" -> "jam", "printers" -> "print"


def words(text) -> set:
    return {_stem(w) for w in _WORD.findall(str(text or "").lower()) if len(w) >= 3 and w not in _STOP}


def overlap(option: str, text: str) -> float:
    """0..1: how much of the option is about what the text is about."""
    want = words(option)
    if not want:
        return 0.0
    return min(1.0, len(want & words(text)) / min(len(want), FULL_MATCH))


def matched_confidence(confidence: float, rel: float) -> float:
    """The AI's confidence, never above what the match supports; 0 when nothing matches."""
    return round(min(confidence, MATCH_FLOOR + MATCH_SPAN * rel), 2) if rel > 0 else 0.0


def grounded(value, text: str) -> bool:
    got = words(value)
    return bool(got) and len(got & words(text)) / len(got) >= GROUNDED_SHARE


_UNRESOLVED = re.compile(
    r"\bunresolved\b|\b(?:is|was|has|have|had|are|were)?\s*(?:not|n't|never)\s+(?:(?:yet|been|be|fully)\s+)*"
    r"(?:resolved|fixed|solved|restored)\b|\bstill\s+(?:open|failing|broken|down|occurring|happening|affected)\b"
    r"|\bremains?\s+(?:open|unresolved|broken|down)\b|\bno\s+(?:fix|resolution|solution)\b"
    r"|\b(?:pending|awaiting)\s+(?:a\s+)?(?:fix|resolution|vendor|customer|requester)\b", re.I)


def says_unresolved(*texts) -> bool:
    return any(_UNRESOLVED.search(str(t or "").replace("’", "'")) for t in texts)


def resolve_consistent(picked: dict) -> dict:
    """Drop the resolution code when the AI's own words say the ticket is not resolved."""
    code = picked.get("code")
    if code and says_unresolved((picked.get("notes") or {}).get("value"), code.get("reason")):
        return {k: v for k, v in picked.items() if k != "code"}
    return picked
