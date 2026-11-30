"""How well an AI form suggestion matches what it is about (ai_assist.validate applies these).

The AI rates its own confidence and rates almost everything at the cap, so on open-ended lists
(saved replies, catalogue items) a printer ticket got "Ask Outlook version" at 90%. Here:

  * ``overlap``: the share of an option's words (title + what it is for) that appear in the text.
    No shared word = no suggestion; the confidence shown is capped by how much matches.
  * ``grounded``: a text value the form says comes FROM the typed text (a supplier name) must mostly
    be made of words that are in it, so an invented vendor is dropped.
  * ``resolve_consistent``: a resolution code is dropped when the AI's own notes say the issue is
    not resolved; resolution notes must come from the work recorded on the ticket (replies, internal
    notes, a resolution), never echo the problem as it was reported (QA r10 #3).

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
KB_MATCH_FLOOR = 0.75  # ai_kb_first: share of an article title's / ticket subject's words in the typed text
JUDGED_MAX = 0.75      # a choice the text neither names nor shares words with: a judgement call, never "High"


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


# r9: words too generic to tie a saved reply / catalogue item to a ticket on their own, plus the
# labels the ticket text carries ("Subject:", "Requester:") and a template's {{ placeholders }}.
_GENERIC = frozenset(
    "issue issues problem problems request requests version versions help user users please subject "
    "description requester category ticket tickets thanks hello dear regards team report reported reporting "
    "which what where there".split())
_PLACEHOLDER = re.compile(r"\{\{.*?\}\}|\{%.*?%\}")
TERM_MIN = 4


def terms(text) -> set:
    """The meaningful terms of a text: 4+ letters, not a stopword, not generic; placeholders dropped."""
    plain = _PLACEHOLDER.sub(" ", str(text or "")).lower()
    return {_stem(w) for w in _WORD.findall(plain) if len(w) >= TERM_MIN and w not in _STOP and w not in _GENERIC}


def shares_term(option: str, text: str) -> bool:
    """The option (its title + what it says) and the ticket share at least one meaningful term."""
    return bool(terms(option) & terms(text))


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


# r10: the ticket thread (kb_ai.thread_text) labels each line; these say what was reported, the rest what
# was done about it. A line without a label continues the one before it.
_REPORTED = ("subject:", "symptom:", "description:", "category:", "requester:")
_WORK = ("agent reply:", "internal note:", "resolution", "root cause:", "workaround:", "linked problem")


def split_thread(text: str) -> tuple[str, str]:
    """(what was reported, what was done) of a ticket thread."""
    reported: list = []
    work: list = []
    into = None
    for line in str(text or "").splitlines():
        low = line.strip().lower()
        if low.startswith(_REPORTED):
            into = reported
        elif low.startswith(_WORK):
            into = work
        if into is not None:
            into.append(line)
    return "\n".join(reported), "\n".join(work)


def work_share(notes, reported: str, work: str) -> float:
    """0..1: how much of the notes is backed by the work on the ticket, beyond restating the problem. Words the
    report already holds don't count: notes that only say what was wrong (the description again) score 0."""
    own = words(notes) - words(reported)
    if not own:
        return 0.0
    return min(1.0, len(own & words(work)) / min(len(own), FULL_MATCH))


DRAFT_MAX = 0.55  # owner #31: a likely fix written with no recorded work never reads as "High"
DRAFT_REASON = ("AI draft: no knowledge article matched. Check this is what you actually did before resolving.")


def _draft(s: dict) -> dict:
    return {**s, "source": "ai_draft", "confidence": min(s.get("confidence") or 0, DRAFT_MAX), "reason": DRAFT_REASON}


def resolve_consistent(picked: dict, parts: dict | None = None) -> dict:
    """Drop the resolution code when the AI's own words say the ticket is not resolved (r10, kept). With the form's
    text (``parts``: "ticket" = the thread, "notes" = what the agent typed): notes that only echo the description are
    dropped; when work IS recorded, notes must be backed by it (an invented fix is dropped) and their confidence is
    capped by how much is backed. Owner #31: when NO work is recorded at all, the dialog still helps: the notes (a
    likely fix) and the code stay, but as an ``ai_draft`` the agent must check, never as recorded work."""
    code = picked.get("code")
    notes = picked.get("notes")
    if code and says_unresolved((notes or {}).get("value"), code.get("reason")):
        picked = {k: v for k, v in picked.items() if k != "code"}
    if parts is None:
        return picked
    reported, work = split_thread(parts.get("ticket") or "")
    work = f"{work}\n{parts.get('notes') or ''}"
    no_work = not words(work)
    if notes:
        if not (words(notes.get("value")) - words(reported)):
            picked = {k: v for k, v in picked.items() if k != "notes"}  # only restates the problem
        elif no_work:
            picked = {**picked, "notes": _draft(notes)}
        else:
            share = work_share(notes.get("value"), reported, work)
            if share <= 0:
                picked = {k: v for k, v in picked.items() if k != "notes"}  # a fix nobody recorded
            else:
                picked = {**picked, "notes": {**notes, "confidence": matched_confidence(notes["confidence"], share)}}
    if "code" in picked and no_work:
        picked = {**picked, "code": _draft(picked["code"])}  # nothing recorded says how it ended: a draft
    return picked
