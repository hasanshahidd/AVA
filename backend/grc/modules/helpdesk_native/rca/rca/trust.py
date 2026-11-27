# Ported from Avacom (avacom/rca/trust.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Whether an RCA holds up, worked out by code from what it cites, never taken from the AI.

The AI rates its own confidence in the probable cause, and a model can rate
itself high on thin evidence. So the report stores a graded confidence: the
lower of the AI's claim (``claimed_confidence``) and what the cited evidence
supports. ``confidence_basis`` says what the grade rests on and why it is not
higher, as codes a program reads and sentences a person reads.

What the cited evidence supports:
- low: the cause cites nothing it was given, or only past incidents (I..),
  whose causes are leads for this one, never proof;
- at most medium, when any of these holds:
  - the cause rests on alerts alone, or on one kind of evidence;
  - the hypothesis the cause names (``probable_cause.hypothesis``) is not
    confirmed; an answer without that field falls back to the first
    confirmed hypothesis that shares a fact with the cause's citations;
  - another hypothesis is confirmed too: high needs one explanation, and a
    contributing factor belongs in the cause's own hypothesis;
  - a rival (any other hypothesis) is still likely;
  - no rival is ruled out by evidence of its own: metric series or event logs
    about a host or service the rival names or cites, showing a fact the
    cause and its hypothesis do not already rest on (a record shows its
    pattern's fact; a pattern whose template matches, placeholders as
    wildcards, on the same or fewer hosts, or a series of the same metric and
    module on the same or fewer labels, shows the same fact). Alerts never
    rule a rival out, and a rival that names nothing cannot be tested;
  - alerts, metrics or logs are cited against the cause's hypothesis;
  - it cites an audit record that failed its integrity check;
- high: none of these. That takes two kinds of evidence among alerts (A..),
  metric series (M..) and event logs (patterns P.. and their records E..).

The AI's verdicts on the correlation's chains (C..), and the chains it builds
itself (CC..), are shown but do not rule a rival out: a rival is a hypothesis
the AI states and tests itself. A chain that fails code's checks caps the
confidence at medium (``grc.modules.helpdesk_native.rca.rca.report``). Code does
not judge what a statement means: a rival the AI words as its own cause, or a
contradiction it files under a rival, is the AI's inconsistency to review.

A lead from a person (L.., ``grc.modules.helpdesk_native.rca.rca.leads``) is never evidence: it is not counted, and a hypothesis
whose evidence was leads alone (``rests_on_leads``) is not confirmed by evidence.

What a drill-down fetched (``grc.modules.helpdesk_native.rca.rca.drilldown``) counts as the kind it is,
a metric series or event logs: it comes from the same sources as the first
evidence, so it confirms a cause but is not a second, independent kind. The
calls it came from are listed in the basis.

Blind spots are what the analysis could not see, by area. Code adds what it
knows (a source that failed, a limit reached, no topology); the AI adds what
the evidence leaves open (no change records, no traces).
"""

import functools
import re

LEVELS = ("low", "medium", "high")
HYPOTHESIS_STATUSES = ("confirmed", "likely", "ruled_out")
BLIND_SPOT_AREAS = ("logs", "metrics", "changes", "topology", "traces", "other")
MAX_HYPOTHESES = 8
MAX_BLIND_SPOTS = 30
MAX_AI_BLIND_SPOTS = 20
MAX_TEXT = 600                     # characters of one hypothesis or blind spot the AI wrote
KIND_NAMES = {"alerts": "alerts", "metrics": "metric series", "logs": "event logs"}

# what the code's own notes (evidence.py, correlation.py, drilldown.py, report.py) are about, first match wins
_AREAS = (("other", re.compile(r"past_incident|^Fix step |^No fault was found|\blead L\d|for the on-call")),
          ("topology", re.compile(r"(?i)topology")),
          ("other", re.compile(r"(?i)baseline|correlation|onsets|drill-down (?:round|stop|was)|token budget"
                               r"|more queries|probable cause|verdict|cause chain")),
          ("metrics", re.compile(r"(?i)metric|measurement")))
_LEFT_OUT_AREAS = {"example records": "logs", "patterns": "logs", "metric series": "metrics"}


def _reason(code: str, text: str, limit: str | None = None, ids=()) -> dict:
    """``limit``: the highest level this reason allows; None for a note that does not lower the grade.
    ``ids``: what it is about (H.., A.., ...), apart from the text, so a channel can send the text alone."""
    return {"code": code, "limit": limit, "text": text, "ids": list(ids)}


def evidence_kinds(evidence: dict, past: list[dict]) -> dict[str, str]:
    """Each citable id and its kind: alerts, metrics, logs, past (a past incident) or lead (what a person said)."""
    kinds = {item["id"]: "alerts" for item in evidence.get("alerts") or []}
    kinds.update({item["id"]: "metrics" for item in evidence.get("metrics") or []})
    kinds.update({item["id"]: "logs" for key in ("patterns", "records") for item in evidence.get(key) or []})
    kinds.update({item["id"]: "past" for item in past})
    kinds.update({item["id"]: "lead" for item in evidence.get("leads") or [] if isinstance(item, dict) and "id" in item})
    return kinds


def _number(item: dict) -> int:
    digits = str(item.get("id", ""))[1:]
    return int(digits) if digits.isdigit() else 0


def _name(value) -> str:
    """A host or service as compared: lower case, trimmed, a host by its short name (db-01.bank.local is db-01)."""
    return str(value or "").strip().lower().split(".", 1)[0]


def _names(values) -> frozenset[str]:
    return frozenset(name for name in map(_name, values or []) if name)


_PLACEHOLDER = re.compile(r"<[^<>\s]*>")


@functools.lru_cache(maxsize=4096)
def _template_rule(template: str) -> re.Pattern:
    """A template as a rule: its placeholders (<*>, <num>, ...) stand for any text."""
    return re.compile(".+?".join(re.escape(part) for part in _PLACEHOLDER.split(template)) + r"\Z")


def _same_template(one: str, other: str) -> bool:
    return one == other or bool(_template_rule(one).match(other) or _template_rule(other).match(one))


def _nested(one: frozenset, other: frozenset) -> bool:
    return one <= other or other <= one


def _same_pattern(one: dict, other: dict) -> bool:
    return _nested(one["hosts"], other["hosts"]) and _same_template(one["template"], other["template"])


def _same_series(one: dict, other: dict) -> bool:
    """The same metric of the same module, on the same labels or fewer (a missing label matches any)."""
    return one["metric"] == other["metric"] and all(
        not one[label] or not other[label] or one[label] == other[label]
        for label in ("module", "source", "host", "service"))


def facts(evidence: dict) -> dict[str, str]:
    """Each id and the fact it shows, so one fact cited under two ids counts once: a record shows its
    pattern's; a pattern shows the first one whose template matches it (placeholders as wildcards) on the
    same hosts or fewer or more; a series shows the first one of the same metric and module on the same
    labels or fewer or more. A narrower drill-down fetch of what was cited is no new fact."""
    shown = {item["id"]: item["id"] for item in evidence.get("alerts") or []}
    patterns: list[dict] = []
    for pattern in sorted(evidence.get("patterns") or [], key=_number):
        this = {"id": pattern["id"], "template": " ".join(str(pattern.get("template") or "").lower().split()),
                "hosts": _names(pattern.get("hosts"))}
        same = next((seen for seen in patterns if _same_pattern(this, seen)), None)
        shown[pattern["id"]] = same["id"] if same else pattern["id"]
        patterns += [] if same else [this]
    series_seen: list[dict] = []
    for series in sorted(evidence.get("metrics") or [], key=_number):
        this = {"id": series["id"], "metric": str(series.get("metric") or "").strip().lower(),
                **{label: str(series.get(label) or "").strip().lower() for label in ("module", "source", "service")},
                "host": _name(series.get("host"))}
        same = next((seen for seen in series_seen if _same_series(this, seen)), None)
        shown[series["id"]] = same["id"] if same else series["id"]
        series_seen += [] if same else [this]
    for record in evidence.get("records") or []:
        shown[record["id"]] = shown.get(record.get("pattern"), record["id"])
    return shown


def _subjects(evidence: dict) -> dict[str, frozenset[str]]:
    """Each id and the hosts and services it is about."""
    about = {}
    for key in ("alerts", "records", "metrics"):
        for item in evidence.get(key) or []:
            about[item["id"]] = _names([item.get("host"), item.get("service")])
    for pattern in evidence.get("patterns") or []:
        about[pattern["id"]] = _names(list(pattern.get("hosts") or []) + list(pattern.get("services") or []))
    return about


def _fetched_by(evidence: dict) -> dict[str, str]:
    """The ids a drill-down fetched, and the call (D..) that fetched each."""
    return {item["id"]: item["drilldown"] for key in ("patterns", "records", "metrics")
            for item in evidence.get(key) or [] if item.get("drilldown")}


def leading(hypotheses: list[dict]) -> dict | None:
    """The hypothesis the AI put first for the cause: the first confirmed one, else the first likely one."""
    for status in ("confirmed", "likely"):
        found = next((h for h in hypotheses if h["status"] == status), None)
        if found:
            return found
    return None


_WORD = re.compile(r"[a-z0-9][a-z0-9._-]*")


def _proof(ids, kind_of: dict[str, str]) -> list[str]:
    """The ids that can prove or disprove: alerts, metric series and event logs (never a past incident)."""
    return [i for i in ids if kind_of.get(i) in KIND_NAMES]


def _own(cause: dict, hypotheses: list[dict], cited: set[str], fact_of: dict[str, str]) -> dict | None:
    """The hypothesis the cause states: the one it names, else (an answer without the field) the first
    confirmed one sharing a fact with its citations, else the one the AI put first."""
    if "hypothesis" in cause:
        return next((h for h in hypotheses if h["id"] == cause["hypothesis"]), None)
    return next((h for h in hypotheses if h["status"] == "confirmed"
                 and cited & {fact_of.get(i, i) for i in h["evidence_for"]}), None) or leading(hypotheses)


def _ledger(cause: dict, hypotheses: list[dict], evidence: dict, kind_of: dict[str, str]) -> dict:
    """The hypotheses sorted for the grade: the cause's own and its rivals (every other one). A rival is
    ruled out only by metric series or event logs about a host or service it names or cites, showing a
    fact the cause and its hypothesis do not already rest on."""
    fact_of, about = facts(evidence), _subjects(evidence)
    known = frozenset().union(*about.values()) if about else frozenset()
    cited = {fact_of.get(i, i) for i in cause["citations"]}
    own = _own(cause, hypotheses, cited, fact_of)
    tied = own is not None and own["status"] == "confirmed" and not own.get("rests_on_leads") and (
        "hypothesis" in cause or bool(cited & {fact_of.get(i, i) for i in own["evidence_for"]}))
    rests_on = cited | {fact_of.get(i, i) for i in (own["evidence_for"] if own else [])}
    rivals = [h for h in hypotheses if h is not own]

    def tested(rival: dict) -> bool:
        named = {word.rstrip("._-").split(".", 1)[0] for word in _WORD.findall(rival["statement"].lower())} & known
        subject = named | {name for i in rival["evidence_for"] for name in about.get(i, ())}
        against = [i for i in set(rival["evidence_against"]) - set(rival["evidence_for"])
                   if kind_of.get(i) in ("metrics", "logs")]
        return any(fact_of.get(i, i) not in rests_on and about.get(i, frozenset()) & subject for i in against)

    ruled = [h["id"] for h in rivals if h["status"] == "ruled_out" and tested(h)]
    return {
        "own": own,
        "confirmed_by": [own["id"]] if tied else [],
        "other_confirmed": [h["id"] for h in rivals if h["status"] == "confirmed"],
        "ruled_out": ruled,
        "untested": [h["id"] for h in rivals if h["status"] == "ruled_out" and h["id"] not in ruled],
        "open": [h["id"] for h in rivals if h["status"] == "likely"],
        "against": list(dict.fromkeys(_proof(own["evidence_against"] if own else [], kind_of))),
    }


def _limits(cause: dict, kinds: list[str], cited_past: bool, ledger: dict) -> list[dict]:
    """Why the cited evidence supports no more than it does; empty when it supports high."""
    if not kinds:
        return [_reason("past_incidents_only", "The cause cites only past incidents: their causes are leads for this "
                                               "one, not proof.", "low") if cited_past else
                _reason("no_evidence", "The cause cites no evidence it was given.", "low")]
    reasons = []
    if kinds == ["alerts"]:
        reasons.append(_reason("alerts_only", "The cause rests on alerts alone: high needs metric series or event "
                                              "logs that show it.", "medium"))
    elif len(kinds) == 1:
        reasons.append(_reason("one_kind", f"High needs a second kind of evidence: the cause cites only "
                                           f"{KIND_NAMES[kinds[0]]}.", "medium"))
    if not ledger["confirmed_by"]:
        reasons.append(_reason("cause_not_confirmed", "High needs the cause to be a hypothesis the evidence "
                                                      "confirms; it is not.", "medium",
                               [ledger["own"]["id"]] if ledger["own"] else []))
    if ledger["other_confirmed"]:
        reasons.append(_reason("other_confirmed", "High needs one confirmed explanation; another hypothesis is "
                                                  "confirmed too. A contributing factor belongs in the cause's own "
                                                  "hypothesis.", "medium", ledger["other_confirmed"]))
    if ledger["open"]:
        reasons.append(_reason("open_rival", "High needs every other possible cause settled; some are still open.",
                               "medium", ledger["open"]))
    if not ledger["ruled_out"]:
        reasons.append(_reason("nothing_ruled_out", "High needs another possible cause ruled out by evidence of its "
                                                    "own: metric series or event logs about what it names, showing "
                                                    "something the cause does not rest on. "
                                                    + ("The rivals marked ruled out cite no such evidence."
                                                       if ledger["untested"] else "None was."), "medium",
                               ledger["untested"]))
    if ledger["against"]:
        reasons.append(_reason("contradicted", "Cited evidence speaks against the cause.", "medium", ledger["against"]))
    if cause.get("verified") is False:
        reasons.append(_reason("integrity_failed", "The cause cites audit records that failed their integrity check.",
                               "medium"))
    return reasons


def grade(cause: dict, unknown: list[str], hypotheses: list[dict], evidence: dict,
          past: list[dict]) -> tuple[str, dict]:
    """The graded confidence of a checked probable cause and its basis. ``cause``: its checked citations,
    ``verified`` flag, the AI's ``confidence`` and, when the answer named one, its ``hypothesis`` (an H id,
    None when it named none that exists); ``unknown``: the ids it cited that the AI was not given."""
    claimed = cause["confidence"]
    kind_of = evidence_kinds(evidence, past)
    cited = [kind_of.get(i) for i in cause["citations"]]
    kinds = [kind for kind in KIND_NAMES if kind in cited]
    ledger = _ledger(cause, hypotheses, evidence, kind_of)
    limits = _limits(cause, kinds, "past" in cited, ledger)
    supports = min((reason["limit"] for reason in limits), key=LEVELS.index, default="high")
    graded = min(claimed, supports, key=LEVELS.index)
    notes = []
    if LEVELS.index(claimed) < LEVELS.index(supports):
        notes.append(_reason("claimed_lower", f"The AI rated it {claimed}; the cited evidence would allow {supports}. "
                                              "The lower rating stands."))
    past_cited = [i for i in cause["citations"] if kind_of.get(i) == "past"]
    if past_cited and kinds:
        notes.append(_reason("past_not_counted", "Past incidents are leads, not proof: they are not counted.",
                             ids=past_cited))
    if unknown:  # what they were is in the report's meta; the AI's made-up ids are not repeated here
        notes.append(_reason("unknown_ids", f"{len(unknown)} cited ids were not in the evidence and were ignored."))
    fetched = _fetched_by(evidence)
    return graded, {
        "supports": supports,
        "kinds": kinds,
        "leading": ledger["own"]["id"] if ledger["own"] else None,
        "confirmed_by": ledger["confirmed_by"],
        "other_confirmed": ledger["other_confirmed"],
        "ruled_out": ledger["ruled_out"],
        "open": ledger["open"],
        "contradicted_by": ledger["against"],
        "drilldown": list(dict.fromkeys(fetched[i] for i in cause["citations"] if i in fetched)),
        "reasons": limits + notes,
    }


# --- blind spots ---------------------------------------------------------------------------------------
def area_of(note: str) -> str:
    """The area one of the code's notes is about."""
    return next((area for area, words in _AREAS if words.search(note)), "logs")


def _spot(area: str, text: str, by: str) -> dict:
    return {"area": area, "text": text, "by": by}


def code_blind_spots(evidence: dict, gaps: list[str]) -> list[dict]:
    """What code knows the analysis could not see: the evidence's notes, the drill-down's, and ``gaps``
    (the code's own lines about the report)."""
    drilldown = evidence.get("drilldown") if isinstance(evidence.get("drilldown"), dict) else {}
    notes = [n for n in list(evidence.get("notes") or []) + list(drilldown.get("notes") or []) + gaps
             if isinstance(n, str) and n]
    spots = [_spot(area_of(note), note, "code") for note in dict.fromkeys(notes)]
    answered = any(isinstance(s, dict) and s.get("status") == "ok" for s in evidence.get("sources") or [])
    if evidence.get("window") and answered:
        if not evidence.get("metrics"):
            spots.append(_spot("metrics", "No metric series: none of the records the sources returned carried a "
                                          "measurement.", "code"))
        if not evidence.get("patterns"):
            spots.append(_spot("logs", "No event-log lines: the sources returned none for the incident's hosts, "
                                       "services and users in the window.", "code"))
    return spots


def left_out_spots(left_out: list[str]) -> list[dict]:
    """What was left out of what the AI read, to fit."""
    return [_spot(_LEFT_OUT_AREAS.get(label, "other"), f"Some {label} were left out of what the AI read, to fit.",
                  "code") for label in left_out]


def blind_spots(ai_spots: list[dict], evidence: dict, gaps: list[str]) -> list[dict]:
    """The code's blind spots, then the AI's, each text once."""
    spots, seen = [], set()
    for spot in code_blind_spots(evidence, gaps) + ai_spots:
        if spot["text"] not in seen:
            seen.add(spot["text"])
            spots.append(spot)
    return spots[:MAX_BLIND_SPOTS]
