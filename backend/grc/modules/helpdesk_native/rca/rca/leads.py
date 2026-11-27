# Ported from Avacom (avacom/rca/leads.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Leads from people: hints and the on-call's answers to the questions an RCA asked.

A person who may change an incident (write:incident) tells its analysis what the evidence may not show:
"we patched the SAN firmware last night", "ignore the DNS alerts, planned change". The on-call answers
the questions an RCA asked ("Was a firmware change made on san-ctrl-a yesterday?"). Both are stored
masked with the tenant's Redactor, with who wrote them and when (``grc.modules.helpdesk_native.rca.rca.hints``), and the next analysis
reads the newest of them as leads, L1..:

- the AI reads them in their own part of the dossier, labelled as what people said, not evidence;
- a lead is never evidence: code takes L ids out of every citation (the cause, findings, timeline,
  hypotheses, fix steps), so a lead can neither raise the confidence nor rule a rival out, and a
  hypothesis that rests on leads alone is not confirmed (``grc.modules.helpdesk_native.rca.rca.trust``);
- the AI gives each lead a verdict (``lead_review``): confirmed or contradicted by the alerts, metric
  series or event logs it cites, else not checked, and names the hypothesis the lead bears on;
- a lead may point the drill-down where to look: the hosts it names join what the tools may ask about
  (``named_hosts``: newest lead first, a name the evidence already knows or one shaped like a host name).

An RCA may ask the on-call up to MAX_QUESTIONS questions that only a person can answer. An answer is
stored as a hint; analyzing again reads it.
"""

import re
import unicodedata

from grc.modules.helpdesk_native.rca.providers.base_evidence_provider import valid_name

MAX_HINT_CHARS = 500
MAX_QUESTION_CHARS = 300
MAX_QUESTIONS = 2
MAX_LEAD_HOSTS = 10
LEAD_VERDICTS = ("confirmed", "contradicted", "unchecked")
PROOF_KINDS = ("alerts", "metrics", "logs")
_TOKEN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
# a host name as people write one, in lower case: three or more parts or parts with a digit (san-ctrl-a,
# dr-nas-01, app-core-03), letters then digits (db01), or a name in a domain (core.bank.local). Ticket ids
# (CHG-4711, INC0012345), versions (firmware-1.2.3, TLS1.2) and words (follow-up) do not fit.
_HOST_SHAPES = (re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+){2,}"), re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+"),
                re.compile(r"[a-z]{2,}\d+[a-z0-9]*"),
                re.compile(r"[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*[a-z0-9]){2,}"))
# what an RCA may not ask a person for; matched after hidden characters are removed, and once more with the
# spaces gone (p a s s w o r d)
_SECRET_ASKED = re.compile(r"(?i)pass(?:word|wd|phrase|code)|\bpwd\b|secret|credential|\bcreds?\b|api[ _-]?key"
                           r"|\btokens?\b|private[ _-]?key|ssh[ _-]?key|\bpin\b|\botp\b|one[ -]?time[ -]?(?:pass)?code"
                           r"|connection[ _-]?string")
_SECRET_SQUEEZED = re.compile(r"(?i)password|passwd|passphrase|passcode|credential|secret|apikey|privatekey|sshkey"
                              r"|connectionstring")
# a hint that holds a secret: a secret word, then is/was/=/: and a value ("the root password is Spring2026!")
_SECRET_TOLD = re.compile(r"(?i)\b(?:pass(?:word|wd|phrase|code)?|pwd|secret|token|api[ _-]?key|private[ _-]?key"
                          r"|credentials?)\b(?:\s+(?:for|of)\s+\S+)?\s*(?:\bis\b|\bwas\b|=|:)\s*\S{3,}")


def one_line(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def with_leads(evidence: dict, leads: list[dict]) -> dict:
    """The bundle with the leads the analysis read; as it was without any."""
    return {**evidence, "leads": leads} if leads and isinstance(evidence, dict) else evidence


def lead_ids(evidence: dict) -> set[str]:
    return {lead["id"] for lead in (evidence or {}).get("leads") or [] if isinstance(lead, dict) and lead.get("id")}


def dossier_lines(evidence: dict, clean) -> list[str]:
    """The leads' part of the dossier; nothing without leads. ``clean``: masks and flattens a value."""
    leads = [lead for lead in evidence.get("leads") or [] if isinstance(lead, dict) and lead.get("id")]
    if not leads:
        return []
    lines = ["", "LEADS FROM PEOPLE (what people on the incident said: claims to test against the evidence, "
                 "never evidence themselves)"]
    for lead in leads:
        said = (f'the on-call\'s answer to "{clean(lead.get("question"), MAX_QUESTION_CHARS)}"'
                if lead.get("kind") == "answer" else "a hint")
        lines.append(" | ".join([lead["id"], clean(lead.get("at"), 30), said, clean(lead.get("text"), MAX_HINT_CHARS)]))
    return lines


def _host_shaped(name: str) -> bool:
    if name != name.lower():
        return False
    if _HOST_SHAPES[0].fullmatch(name) or _HOST_SHAPES[2].fullmatch(name) or _HOST_SHAPES[3].fullmatch(name):
        return True
    return bool(_HOST_SHAPES[1].fullmatch(name)) and any(c.isdigit() for c in name)


def named_hosts(evidence: dict, known=frozenset()) -> list[str]:
    """The hosts the leads name, newest lead first, at most MAX_LEAD_HOSTS: a name the evidence knows
    (``known``, lower case: the incident's hosts and those its log lines name), or one shaped like a host name."""
    found = []
    for lead in reversed((evidence or {}).get("leads") or []):
        for text in (lead.get("text"), lead.get("question")) if isinstance(lead, dict) else ():
            for name in _TOKEN.findall(text if isinstance(text, str) else ""):
                if (name.lower() in known or _host_shaped(name)) and valid_name(name):
                    found.append(name)
    return list(dict.fromkeys(found))[:MAX_LEAD_HOSTS]


def _plain(text: str) -> str:
    """Without what draws nothing (zero-width and control characters), in compatibility form."""
    return "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) not in ("Cc", "Cf"))


def asks_for_secret(question: str) -> bool:
    plain = _plain(question)
    return bool(_SECRET_ASKED.search(plain) or _SECRET_SQUEEZED.search(re.sub(r"[\s._-]+", "", plain)))


def tells_secret(text: str) -> bool:
    """A hint that holds a password, key or token after the word for it; it is refused, not stored."""
    return bool(_SECRET_TOLD.search(_plain(text)))


# --- what the AI says about them, checked ---------------------------------------------------------------
def _objects(value) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def review(raw, evidence: dict, cited, kind_of: dict[str, str], hypotheses: list[dict]) -> tuple[list[dict], list[str]]:
    """One verdict per lead the AI was shown, and a gap for each lead it gave none. ``cited``: checks an
    item's citations (``report.check``); a verdict that cites no alert, metric series or event logs is
    "unchecked": a lead is settled by evidence only."""
    shown = {lead["id"]: lead for lead in evidence.get("leads") or [] if isinstance(lead, dict) and lead.get("id")}
    named = {h["id"] for h in hypotheses}
    reviews: dict[str, dict] = {}
    for item in _objects(raw):
        lead_id = _text(item.get("id")).strip().upper()
        if lead_id not in shown or lead_id in reviews:
            continue
        verdict = item.get("verdict") if item.get("verdict") in LEAD_VERDICTS else "unchecked"
        hypothesis = _text(item.get("hypothesis")).strip().upper()
        entry = cited(item, id=lead_id, lead=shown[lead_id].get("text", ""), kind=shown[lead_id].get("kind", "hint"),
                      verdict=verdict, reason=_text(item.get("reason")),
                      hypothesis=hypothesis if hypothesis in named else None)
        if verdict != "unchecked" and not any(kind_of.get(i) in PROOF_KINDS for i in entry["citations"]):
            entry = {**entry, "verdict": "unchecked", "claimed_verdict": verdict}
        reviews[lead_id] = entry
    gaps = [f"The AI gave no verdict on lead {lead_id}." for lead_id in shown if lead_id not in reviews]
    gaps += [f"The AI called lead {lead_id} {entry['claimed_verdict']} without evidence: it stays unchecked."
             for lead_id, entry in reviews.items() if "claimed_verdict" in entry]
    return [reviews[lead_id] for lead_id in shown if lead_id in reviews], gaps


def with_leads_named(hypotheses: list[dict], raw: dict[str, tuple[list[str], list[str]]], ids: set[str],
                     reviews: list[dict], kind_of: dict[str, str]) -> list[dict]:
    """Each hypothesis with the leads it bears on (``leads``). ``raw``: the ids the AI cited for and against
    each, leads included. One whose evidence for it was leads alone is ``rests_on_leads``, and is likely, not
    confirmed; one ruled out by leads with no metric series or event logs against it is likely, not ruled out.
    The AI's own status then stays in ``claimed_status``, so whatever reads the status (the grade, the
    incident report, the MCP tools) never reads a lead as proof."""
    bearing: dict[str, list[str]] = {}
    for entry in reviews:
        if entry.get("hypothesis"):
            bearing.setdefault(entry["hypothesis"], []).append(entry["id"])
    out = []
    for hypothesis in hypotheses:
        cited_for, cited_against = raw.get(hypothesis["id"], ([], []))
        named_for, named_against = [i for i in cited_for if i in ids], [i for i in cited_against if i in ids]
        named = list(dict.fromkeys(bearing.get(hypothesis["id"], []) + named_for + named_against))
        extra: dict = {"leads": named} if named else {}
        if named_for and not hypothesis["evidence_for"]:
            extra["rests_on_leads"] = True
        demoted = (hypothesis["status"] == "confirmed" and extra.get("rests_on_leads")) or (
            hypothesis["status"] == "ruled_out" and named_against
            and not any(kind_of.get(i) in ("metrics", "logs") for i in hypothesis["evidence_against"]))
        if demoted:
            extra.update(status="likely", claimed_status=hypothesis["status"])
        out.append({**hypothesis, **extra})
    return out


def questions(raw, hypotheses: list[dict]) -> tuple[list[dict], list[str]]:
    """At most MAX_QUESTIONS questions for the on-call, each once; a question asking for a secret is left
    out, with a gap that says so."""
    named = {h["id"] for h in hypotheses}
    asked, seen, gaps = [], set(), []
    for item in _objects(raw):
        question = one_line(_plain(_text(item.get("question"))), MAX_QUESTION_CHARS)
        if not question or question.lower() in seen:
            continue
        if asks_for_secret(_text(item.get("question"))):
            gaps.append("A question for the on-call asked for a secret and was left out.")
            continue
        if len(asked) == MAX_QUESTIONS:
            break
        seen.add(question.lower())
        hypothesis = _text(item.get("hypothesis")).strip().upper()
        asked.append({"id": f"Q{len(asked) + 1}", "question": question,
                      "why": one_line(_text(item.get("why")), MAX_QUESTION_CHARS),
                      "hypothesis": hypothesis if hypothesis in named else None})
    return asked, gaps


def not_counted(cited_leads: list[str]) -> list[dict]:
    """The confidence basis's note when the cause cited leads."""
    if not cited_leads:
        return []
    return [{"code": "leads_not_counted", "limit": None, "ids": cited_leads,
             "text": "Leads from people point where to look; they are not evidence and were not counted."}]
