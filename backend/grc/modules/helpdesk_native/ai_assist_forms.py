"""What each Help Desk form lets the AI suggest (ai_assist.py runs them).

A form key names one create/edit form in the UI. Its spec says who may ask (the same permission as
the form's own save), what the form is for, which text the user typed may be read, and the fields
the AI may fill. A choice field's options are loaded from the tenant's own tables here, in exactly
the representation the form's state holds (an id as a string, a team name, a code), so a suggestion
can be applied as it is. The AI only ever sees option numbers and labels, never the values, and a
value outside the list is dropped (ai_assist.validate).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Callable, Optional

from sqlalchemy.orm import Session

from ...models import (
    HDAgent, HDAgentSkill, HDArticleCategory, HDBusinessService, HDChangeCategory, HDChangeType, HDCIType,
    HDConfigurationItem, HDCustomer, HDDepartment, HDIncidentCategory, HDProblemCategory, HDRequestItem, HDRoleMap,
    HDSavedReply, HDServiceCategory, HDServiceHolidayList, HDSupportGroupMap, HDTicketPriority, HDTicketTemplate, HDTicketType, Team,
)
from .html_sanitize import html_to_text  # ui-polish
from .ai_relevance import resolve_consistent

Opt = tuple  # (value as the form holds it, label a person reads[, what it is for: shown to the AI only])
MAX_OPTIONS = 150
MAX_CI_OPTIONS = 40
LEVELS: list[Opt] = [("low", "Low"), ("medium", "Medium"), ("high", "High")]
PROCESS_OPTS: list[Opt] = [("incident", "Incident (something is broken)"),
                           ("service_request", "Service request (someone needs something)"),
                           ("problem", "Problem (the cause behind recurring incidents)"),
                           ("change", "Change (a planned change to a system)")]
SR_URGENCY: list[Opt] = [("low", "Whenever, it's not blocking me"), ("medium", "Soon, it's slowing me down"),
                         ("high", "Urgent, I can't work until it's fixed")]
AFFECTED: list[Opt] = [("low", "Just me"), ("medium", "My team"), ("high", "The whole branch or many people")]

_LABEL_PREFIX = re.compile(r"^\s*(?:[-*•]\s*)?label\s*:\s*", re.I)
_ASK_TAIL = re.compile(r"\s*(?::\s*_*|\?|\.)\s*$")
_NEEDED = re.compile(r"\s+(?:needed|required)$", re.I)


def detail_lines(text: str) -> str:
    """qa5 B1: missing details as "Which account or system: ___" lines. The AI copied the prompt's 'Label: ___'
    literally ("Label: Which account or system?", "Label: Username needed."): drop a leading "Label:" and give
    that line, or any line ending in a bare ":", its blank."""
    out = []
    for line in text.splitlines():
        labelled = bool(_LABEL_PREFIX.match(line))
        s = _LABEL_PREFIX.sub("", line).rstrip()
        if labelled or (s.endswith(":") and s.strip() != ":"):
            name = _NEEDED.sub("", _ASK_TAIL.sub("", s)).strip()
            if not name:
                continue  # a bare "Label:" says nothing
            s = f"{name}: ___"
        out.append(s)
    return "\n".join(out).strip()


def _detail_hint(rewrite: str, example: str) -> str:
    return (f"{rewrite}, one fact per line, keeping every fact they gave; then one line per detail the team will "
            f"need that is still missing: the detail's name, a colon and three underscores (e.g. {example}). Never "
            f"write the word 'Label'. Never invent names, dates or account details.")


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "choice"            # choice | multi (several options, MULTI_SEP-joined) | text | int | bool
    source: Optional[Callable] = None  # (db, tid, ctx) -> list[Opt]
    hint: str = ""                   # what belongs here, for the AI
    max_chars: int = 300             # text
    lo: int = 0                      # int
    hi: int = 100_000
    as_int: bool = False             # the form's state holds this choice as a number
    after: tuple = ()                # dropped when one of these fields is being changed by the same answer
    check: Optional[Callable] = None  # (db, tid, ctx, value, merged values) -> bool: a subcategory under its category
    only: tuple = ()                 # offered only while the form's process is one of these
    match: bool = False              # open-ended list: the option must share words with the text (ai_relevance)
    grounded: bool = False           # text taken FROM the typed text: its words must be in it (ai_relevance)
    detail_lines: bool = False       # a rewrite ending in "Which account or system: ___" lines (detail_lines())


@dataclass(frozen=True)
class Form:
    perm: str
    purpose: str
    fields: tuple
    texts: tuple                     # the keys of the typed text the AI may read
    plain: bool = False              # requester-facing: reasons in plain words, no jargon
    llm: bool = True                 # False: only the local (deterministic) suggestions
    local: Optional[Callable] = None  # (db, tid, text, values) -> list[dict]
    thread: bool = False             # "ticket" is the whole masked thread (replies, notes, resolution), newest kept
    consistent: Optional[Callable] = None  # (picked {field: suggestion}) -> picked: drops answers that contradict
    kb_first: bool = False           # ai_kb_first: a strong KB article / resolved-ticket match fills fields first
    kb_reference: bool = False       # with kb_first: the match settles NO field; the AI gets it as a similar case only


MULTI_SEP = "\n"  # a multiple-choice value as the form sends and receives it (an option may contain a comma)


def _fixed(opts: list[Opt]) -> Callable:
    return lambda db, tid, ctx: opts


# --- option sources (all tenant-scoped) ---------------------------------------------------------------
def departments(db: Session, tid: int, ctx: dict) -> list[Opt]:
    """Each department with what it handles (its description, the ticket types and request templates it owns,
    its team), so the AI routes by the kind of work rather than by a name that matches the reporter."""
    owns: dict[int, list[str]] = {}
    for dept_id, name in [*db.query(HDTicketType.department_id, HDTicketType.name).filter(
            HDTicketType.tenant_id == tid, HDTicketType.department_id.isnot(None), HDTicketType.disabled.isnot(True)),
            *db.query(HDTicketTemplate.department_id, HDTicketTemplate.template_name).filter(
            HDTicketTemplate.tenant_id == tid, HDTicketTemplate.department_id.isnot(None),
            HDTicketTemplate.enabled.isnot(False))]:
        if name:
            owns.setdefault(dept_id, []).append(name)
    rows = db.query(HDDepartment).filter(HDDepartment.tenant_id == tid, HDDepartment.enabled.isnot(False))
    out = []
    for d in rows.order_by(HDDepartment.name).limit(MAX_OPTIONS):
        about = [html_to_text(d.description or "")[:160], ", ".join(owns.get(d.id, [])[:8]),
                 f"team {d.default_team.name}" if d.default_team else ""]
        out.append((str(d.id), d.name, "; ".join(a for a in about if a)))
    return out


def _teams(db: Session, tid: int):
    return db.query(Team).filter(Team.tenant_id == tid, Team.is_active.is_(True)).order_by(Team.name).limit(MAX_OPTIONS)


def team_names(db: Session, tid: int, ctx: dict) -> list[Opt]:
    return [(t.name, t.name + (f": {t.description[:60]}" if t.description else "")) for t in _teams(db, tid)]


def team_ids(db: Session, tid: int, ctx: dict) -> list[Opt]:
    return [(str(t.id), t.name + (f": {t.description[:60]}" if t.description else "")) for t in _teams(db, tid)]


def agents(db: Session, tid: int, ctx: dict) -> list[Opt]:
    """Active agents by login email, each labelled with their skills so the AI can route by skill."""
    skills: dict[str, list[str]] = {}
    for s in db.query(HDAgentSkill).filter(HDAgentSkill.tenant_id == tid).all():
        skills.setdefault((s.agent_user or "").lower(), []).append(f"{s.skill} ({s.proficiency})")
    rows = db.query(HDAgent).filter(HDAgent.tenant_id == tid, HDAgent.is_active.isnot(False))
    out = []
    for a in rows.order_by(HDAgent.agent_name).limit(MAX_OPTIONS):
        known = skills.get((a.user or "").lower())
        out.append((a.user, (a.agent_name or "an agent") + (f", skills: {', '.join(known)}" if known else "")))
    return out


def support_groups(db: Session, tid: int, ctx: dict) -> list[Opt]:
    rows = db.query(HDSupportGroupMap).filter(HDSupportGroupMap.tenant_id == tid).order_by(HDSupportGroupMap.code)
    return [(g.code, g.name) for g in rows.limit(MAX_OPTIONS)]


_CATEGORY_MODELS = {"incident": HDIncidentCategory, "problem": HDProblemCategory, "change": HDChangeCategory}


def _category_rows(db: Session, tid: int, process: str):
    model = _CATEGORY_MODELS.get(process)
    if model is None:
        return []
    return (db.query(model).filter(model.tenant_id == tid, model.enabled.isnot(False))
            .order_by(model.sort_order.asc().nullslast(), model.name.asc()).all())


def _process(ctx: dict, default: str = "incident") -> str:
    return (ctx["values"].get("process") or default).strip().lower()


def categories(db: Session, tid: int, ctx: dict) -> list[Opt]:
    return [(str(c.id), c.name) for c in _category_rows(db, tid, _process(ctx)) if c.level == "category"][:MAX_OPTIONS]


def subcategories(db: Session, tid: int, ctx: dict) -> list[Opt]:
    rows = _category_rows(db, tid, _process(ctx))
    names = {c.id: c.name for c in rows}
    return [(str(c.id), f"{names.get(c.parent_id, '?')} › {c.name}") for c in rows
            if c.level == "subcategory"][:MAX_OPTIONS]


def subcategory_parent(db: Session, tid: int, ctx: dict) -> dict:
    return {str(c.id): str(c.parent_id) for c in _category_rows(db, tid, _process(ctx)) if c.level == "subcategory"}


def incident_categories(db: Session, tid: int, ctx: dict) -> list[Opt]:
    return [(str(c.id), c.name) for c in _category_rows(db, tid, "incident") if c.level == "category"][:MAX_OPTIONS]


def catalog_categories(db: Session, tid: int, ctx: dict) -> list[Opt]:
    from .itsm_seed import SERVICE_CATALOG
    return [(k, k) for k in SERVICE_CATALOG]


def catalog_subcategories(db: Session, tid: int, ctx: dict) -> list[Opt]:
    from .itsm_seed import SERVICE_CATALOG
    return [(s, f"{k} › {s}") for k, subs in SERVICE_CATALOG.items() for s in subs]


def _in_catalog(db, tid, ctx, value: str, merged: dict) -> bool:
    from .itsm_seed import SERVICE_CATALOG
    return value in SERVICE_CATALOG.get(merged.get("request_category") or "", [])


def _under_category(db, tid, ctx, value: str, merged: dict) -> bool:
    return subcategory_parent(db, tid, ctx).get(value) == (merged.get("category") or "")


def change_types(db: Session, tid: int, ctx: dict) -> list[Opt]:
    rows = db.query(HDChangeType).filter(HDChangeType.tenant_id == tid).order_by(HDChangeType.code)
    return [(c.code, c.name) for c in rows.limit(MAX_OPTIONS)]


def _priorities(db: Session, tid: int):
    return (db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid, HDTicketPriority.disabled.isnot(True))
            .order_by(HDTicketPriority.name).limit(MAX_OPTIONS))


def priority_ids(db: Session, tid: int, ctx: dict) -> list[Opt]:
    return [(str(p.id), " · ".join(x for x in (p.name, p.level, (p.description or "")[:60]) if x)) for p in _priorities(db, tid)]


def priority_names(db: Session, tid: int, ctx: dict) -> list[Opt]:
    return [(p.name, " · ".join(x for x in (p.name, p.level) if x)) for p in _priorities(db, tid)]


def priority_ranks(db: Session, tid: int, ctx: dict) -> list[Opt]:
    """The P1-P5 scale as the tenant's own rows name it (rank as a string, the form's state)."""
    rows = (db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid, HDTicketPriority.code.isnot(None),
                                              HDTicketPriority.rank.isnot(None), HDTicketPriority.disabled.isnot(True))
            .order_by(HDTicketPriority.rank))
    return [(str(p.rank), f"Same severity as {p.name}") for p in rows]


def _types(db: Session, tid: int):
    return (db.query(HDTicketType).filter(HDTicketType.tenant_id == tid, HDTicketType.disabled.isnot(True))
            .order_by(HDTicketType.name).limit(MAX_OPTIONS))


def type_ids(db: Session, tid: int, ctx: dict) -> list[Opt]:
    return [(str(t.id), t.name + (f": {t.description[:60]}" if t.description else "")) for t in _types(db, tid)]


def type_names(db: Session, tid: int, ctx: dict) -> list[Opt]:
    return [(t.name, t.name + (f": {t.description[:60]}" if t.description else "")) for t in _types(db, tid)]


def kb_categories(db: Session, tid: int, ctx: dict) -> list[Opt]:
    rows = db.query(HDArticleCategory).filter(HDArticleCategory.tenant_id == tid).order_by(HDArticleCategory.category_name)
    return [(str(c.id), c.category_name or f"Category {c.id}") for c in rows.limit(MAX_OPTIONS)]


def macros(db: Session, tid: int, ctx: dict) -> list[Opt]:
    """Each saved reply with the start of its text, so the AI (and the relevance check) judge what it says."""
    rows = db.query(HDSavedReply).filter(HDSavedReply.tenant_id == tid).order_by(HDSavedReply.title)
    return [(str(r.id), r.title or f"Reply {r.id}", html_to_text(r.message or "")[:160]) for r in rows.limit(MAX_OPTIONS)]


_WORD = re.compile(r"[a-z0-9]{3,}")


def cis(db: Session, tid: int, ctx: dict) -> list[Opt]:
    """The configuration items whose name or code shares a word with the text, best overlap first:
    a CMDB holds thousands, and the AI only needs the plausible few."""
    words = set(_WORD.findall(ctx["text"].lower()))
    if not words:
        return []
    scored = []
    for c in db.query(HDConfigurationItem).filter(HDConfigurationItem.tenant_id == tid).limit(5000):
        hit = len(words & set(_WORD.findall(f"{c.name} {c.code}".lower())))
        if hit:
            kind = c.ci_type.name if c.ci_type else None
            scored.append((hit, str(c.id), " · ".join(x for x in (c.name, c.code, kind, c.environment) if x)))
    scored.sort(key=lambda s: -s[0])
    return [(v, label) for _, v, label in scored[:MAX_CI_OPTIONS]]


def portal_items(db: Session, tid: int, ctx: dict) -> list[Opt]:
    """What the request wizard offers, keyed as it keys them: live catalogue items, else the
    service-request templates it falls back to."""
    items = db.query(HDRequestItem).filter_by(tenant_id=tid, enabled=True).order_by(HDRequestItem.name).limit(MAX_OPTIONS).all()
    if items:
        return [(f"item-{r.id}", r.name + (f": {html_to_text(r.description)[:80]}" if r.description else "")) for r in items]
    tpls = (db.query(HDTicketTemplate).filter(HDTicketTemplate.tenant_id == tid, HDTicketTemplate.enabled.is_(True))
            .order_by(HDTicketTemplate.template_name).limit(MAX_OPTIONS).all())
    srs = [t for t in tpls if (t.process or "") == "service_request"] or tpls
    return [(f"tpl-{t.id}", t.template_name or t.default_subject or f"Request {t.id}") for t in srs]


def service_categories(db: Session, tid: int, ctx: dict) -> list[Opt]:
    rows = (db.query(HDServiceCategory).filter(HDServiceCategory.tenant_id == tid, HDServiceCategory.enabled.isnot(False))
            .order_by(HDServiceCategory.name))
    return [(str(c.id), c.name) for c in rows.limit(MAX_OPTIONS)]


def holiday_lists(db: Session, tid: int, ctx: dict) -> list[Opt]:
    rows = (db.query(HDServiceHolidayList).filter(HDServiceHolidayList.tenant_id == tid)
            .order_by(HDServiceHolidayList.holiday_list_name))
    return [(str(h.id), h.holiday_list_name) for h in rows.limit(MAX_OPTIONS)]


SLA_PATTERNS: list[Opt] = [("business", "Business hours: Monday to Friday, 09:00 to 17:00"),
                           ("extended", "Extended hours: Monday to Saturday, 08:00 to 20:00"),
                           ("24x7", "Around the clock: every day, 24 hours")]


def business_services(db: Session, tid: int, ctx: dict) -> list[Opt]:
    rows = db.query(HDBusinessService).filter(HDBusinessService.tenant_id == tid).order_by(HDBusinessService.name)
    return [(str(b.id), b.name + (f": {b.description[:60]}" if b.description else "")) for b in rows.limit(MAX_OPTIONS)]


def ci_types(db: Session, tid: int, ctx: dict) -> list[Opt]:
    rows = db.query(HDCIType).filter(HDCIType.tenant_id == tid).order_by(HDCIType.name)
    return [(str(t.id), t.name) for t in rows.limit(MAX_OPTIONS)]


def role_codes(db: Session, tid: int, ctx: dict) -> list[Opt]:
    rows = db.query(HDRoleMap).filter(HDRoleMap.tenant_id == tid).order_by(HDRoleMap.code)
    return [(r.code, f"{r.code}: {r.name}") for r in rows.limit(MAX_OPTIONS)]


def _template_sub(db, tid, ctx, value: str, merged: dict) -> bool:
    from .itsm_seed import SERVICE_CATALOG
    return value in SERVICE_CATALOG.get(merged.get("default_category") or "", [])


def resolution_codes(db: Session, tid: int, ctx: dict) -> list[Opt]:
    from .tickets import RESOLUTION_CODES
    return [(c, c) for c in RESOLUTION_CODES]


# --- deterministic suggestions (no AI, nothing leaves) ---------------------------------------------------
_EMAIL = re.compile(r"^\s*([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\s*$")


def contact_local(db: Session, tid: int, text: dict, values: dict) -> list[dict]:
    """A contact's names from the email's local part, and its company from a customer with that domain."""
    m = _EMAIL.match(text.get("email_id") or "")
    if not m:
        return []
    local, domain = m.group(1), m.group(2).lower()
    out = []
    parts = [p for p in re.split(r"[._-]+", local) if p.isalpha()]
    if len(parts) >= 2:
        out += [{"field": "first_name", "value": parts[0].capitalize(), "confidence": 0.7,
                 "reason": "From the email address."},
                {"field": "last_name", "value": parts[-1].capitalize(), "confidence": 0.7,
                 "reason": "From the email address."}]
    customer = db.query(HDCustomer).filter(HDCustomer.tenant_id == tid, HDCustomer.domain == domain).first()
    if customer:
        out.append({"field": "company_name", "value": customer.customer_name, "confidence": 0.9,
                    "reason": f"Customer {customer.customer_name} uses the domain {domain}."})
    return out


# --- the forms ------------------------------------------------------------------------------------------
EDIT, SETTINGS, PROCESSES_MANAGE = "helpdesk:tickets:edit", "helpdesk:settings:manage", "helpdesk:processes:manage"
KB_AUTHOR, REQUEST = "helpdesk:kb:author", "helpdesk:requests:create"
_CAT_AFTER = ("process",)
_CATEGORISED = ("incident", "problem", "change")
_RATED = ("incident", "problem", "service_request")

FORMS: dict[str, Form] = {
    "ticket": Form(EDIT, "An agent raising a new Help Desk ticket.", texts=("subject", "description"), kb_first=True, fields=(
        Field("subject", "Subject", "text", hint="a short summary, under 12 words", max_chars=200),
        Field("process", "Process", source=_fixed(PROCESS_OPTS)),
        Field("department", "Department", source=departments,
              hint="the department whose people do the work to fix or fulfil it, never the reporter's own"),
        Field("category", "Category", source=categories, after=_CAT_AFTER, only=_CATEGORISED),
        Field("subcategory", "Subcategory", source=subcategories, after=_CAT_AFTER, check=_under_category,
              only=_CATEGORISED),
        Field("request_category", "Request category", source=catalog_categories, after=_CAT_AFTER,
              only=("service_request",)),
        Field("request_subcategory", "Request subcategory", source=catalog_subcategories, after=_CAT_AFTER,
              check=_in_catalog, only=("service_request",)),
        Field("impact", "Impact", source=_fixed(LEVELS), hint="how many people or how much of the business",
              only=_RATED),
        Field("urgency", "Urgency", source=_fixed(LEVELS), hint="how soon it hurts", only=_RATED),
        Field("change_type", "Change type", source=change_types, after=_CAT_AFTER, only=("change",)),
        Field("change_risk", "Risk", source=_fixed(LEVELS), after=_CAT_AFTER, only=("change",)),
        Field("implementation_plan", "Implementation plan", "text", hint="numbered steps", max_chars=2000,
              after=_CAT_AFTER, only=("change",)),
        Field("backout_plan", "Backout plan", "text", hint="how to roll back", max_chars=1500, after=_CAT_AFTER,
              only=("change",)),
        Field("symptom", "Symptom", "text", hint="what users observe", max_chars=800, after=_CAT_AFTER,
              only=("problem",)),
        Field("team", "Team", source=team_names),
        Field("assignee", "Assignee", source=agents, hint="the agent whose skills fit best; leave out if unsure"),
        Field("support_group", "Support group", source=support_groups),
        Field("ci", "Affected CI", source=cis, hint="only a CI the text names"),
    )),
    "portal_report": Form(REQUEST, "An employee reporting a problem in the self-service portal.", plain=True, kb_first=True,
                          texts=("subject", "description"), fields=(
        Field("subject", "What's the problem?", "text", hint="a short title in the employee's words", max_chars=120),
        # qa5 B4: the same rewrite + missing-detail lines as Request something (the KB never fills it: not a
        # SOLUTION_FIELD, so the knowledge base still settles the choices first)
        Field("description", "Tell us more", "text", max_chars=1500, detail_lines=True, hint=_detail_hint(
            "rewrite what they typed into a clear description of the problem",
            "for a printer: 'Printer name or location: ___', 'Error message shown: ___', 'When it started: ___'")),
        Field("category", "What's it about?", source=incident_categories),
        Field("urgency", "How urgent is this?", source=_fixed(SR_URGENCY)),
        Field("impact", "Who is affected?", source=_fixed(AFFECTED)),  # rd-portal: feeds the priority matrix
    )),
    "portal_request": Form(REQUEST, "An employee describing what they need, to find the catalogue item.", plain=True,
                           texts=("need",), fields=(
        Field("item", "Request", source=portal_items, match=True),
    )),
    "portal_request_details": Form(REQUEST, "An employee adding details to a request for the catalogue item named in "
                                            "'request' (its 'category' and 'service' say what kind of request it is).",
                                   plain=True, texts=("request", "category", "service", "notes"), fields=(
        Field("urgency", "How urgent is this?", source=_fixed(SR_URGENCY)),
        Field("impact", "Who is it for?", source=_fixed(AFFECTED)),  # rd-portal: feeds the priority matrix
        # owner (deploy 4): refine what they typed into a clear request for THIS item; missing details as
        # "Username: ___" lines. The portal sends the typed notes as text only, so this is a rewrite, not a rival draft.
        Field("notes", "Anything else we should know?", "text", max_chars=1500, detail_lines=True, hint=_detail_hint(
            "rewrite the typed notes into a clear request for this item",
            "for a password reset: 'Which account or system: ___', 'Username: ___', 'Locked or forgotten: ___', "
            "'Needed by: ___'")),
    )),
    "change_plan": Form(PROCESSES_MANAGE, "A change manager writing the plan of a change.",
                        texts=("subject", "description", "implementation_plan", "test_plan", "backout_plan"), fields=(
        Field("implementation_plan", "Implementation plan", "text", hint="numbered steps", max_chars=2500),
        Field("test_plan", "Test plan", "text", hint="numbered steps: the checks that prove it worked", max_chars=1500),
        Field("backout_plan", "Backout plan", "text", hint="how to roll back and how to check the rollback", max_chars=1500),
    )),
    "problem": Form(PROCESSES_MANAGE, "A problem manager investigating the cause behind recurring incidents.", kb_first=True,
                    # rd-flows G3: "ticket" = the problem's thread + its linked incidents' threads + the approved RCA
                    thread=True, texts=("subject", "description", "symptom", "root_cause", "ticket"), fields=(
        Field("impact", "Impact", source=_fixed(LEVELS)),
        Field("urgency", "Urgency", source=_fixed(LEVELS)),
        Field("symptom", "Symptom", "text", hint="what users observe", max_chars=800),
        Field("workaround", "Workaround", "text", hint="a temporary mitigation, only if the text supports one", max_chars=800),
    )),
    "release": Form(PROCESSES_MANAGE, "A release manager planning a release of several changes.",
                    texts=("name", "notes"), fields=(
        Field("notes", "Notes", "text", hint="scope, deployment steps, rollback contact", max_chars=1500),
        Field("release_manager", "Release manager", source=agents, hint="only an agent whose skills match"),
    )),
    "kb_article": Form(KB_AUTHOR, "A knowledge-base author writing an article.", texts=("title", "content"), fields=(
        Field("title", "Title", "text", hint="how a reader would search for it, e.g. How to reset your password",
              max_chars=120),
        Field("category", "Category", source=kb_categories),
    )),
    "macro": Form(KB_AUTHOR, "An agent writing a saved reply (macro) to reuse on tickets.", texts=("message", "title"), fields=(
        Field("title", "Title", "text", hint="short, says when to use it, e.g. Waiting on customer logs", max_chars=80),
        # qa7 #6: a title alone is enough to draft the reply itself
        Field("message", "Reply text", "text", hint="the reply to the requester, two to four sentences; may use "
                                                     "{{ subject }} and {{ name }} placeholders", max_chars=1500),
    )),
    "macro_pick": Form(EDIT, "An agent choosing the saved reply that fits a ticket.", thread=True, texts=("ticket",), fields=(
        Field("macro", "Macro", source=macros, match=True,
              hint="only one about the same thing as the ticket's subject and category; leave out if none is"),
    )),
    "resolve": Form(EDIT, "An agent resolving a ticket.", thread=True, texts=("ticket", "notes"), kb_first=True,
                    kb_reference=True,
                    consistent=resolve_consistent, fields=(
        Field("code", "Resolution code", source=resolution_codes,
              hint="how the ticket ended, from its replies and notes; leave out if they don't say or it is not "
                   "resolved yet"),
        # r14: structured rich notes from the WHOLE ticket (description and its remediation steps, every reply and
        # note, the approved RCA, linked change outcome, CI), rendered as rich text in the Resolve editor
        Field("notes", "Resolution notes", "text", hint="Markdown with exactly these four bold headings, each on its "
              "own line: **What was wrong** (one or two sentences), **What was done** (a numbered list of the steps "
              "actually taken, from the replies, internal notes, the description's remediation steps and the approved "
              "root cause and fix), **How it was verified** (one sentence), **Follow-up** (one sentence, or 'None.'). "
              "Only facts the ticket records; when it records no work, the most likely fix for this issue under What "
              "was done (it is shown as a draft)", max_chars=3000),
    )),
    "contract": Form(SETTINGS, "A contract manager recording a supplier or customer contract.",
                     texts=("title", "reference", "notes"), fields=(
        Field("kind", "Kind", source=_fixed([("supplier", "Supplier (vendor) contract"),
                                             ("customer", "Customer SLA"), ("internal", "Internal OLA")])),
        Field("contract_type", "Type", source=_fixed([(k, k.replace("_", " ").capitalize()) for k in (
            "support", "maintenance", "managed_service", "warranty", "license", "other")])),
        Field("supplier_name", "Supplier", "text", hint="the vendor named in the title, if any", max_chars=120,
              after=("kind",), grounded=True),
        Field("supplier_terms", "Vendor commitment", "text", hint="e.g. 4h on-site, 24x7, only as the text states it",
              max_chars=120, after=("kind",), grounded=True),
    )),
    "maintenance": Form(SETTINGS, "An admin scheduling recurring preventive maintenance that raises a ticket each time.",
                        texts=("name", "description"), fields=(
        Field("subject", "Ticket subject", "text", max_chars=200),
        Field("process", "Process", source=_fixed(PROCESS_OPTS)),
        Field("category_id", "Category", source=lambda db, tid, ctx: categories(db, tid, ctx) + subcategories(db, tid, ctx),
              after=_CAT_AFTER, only=_CATEGORISED),
        Field("team_id", "Team", source=team_ids),
        Field("priority_id", "Priority", source=priority_ids),
        Field("checklist", "Checklist", "text", hint="one step per line", max_chars=2000),
    )),
    "contact": Form(SETTINGS, "A contact.", texts=("email_id",), llm=False, local=contact_local, fields=(
        Field("first_name", "First name", "text"), Field("last_name", "Last name", "text"),
        Field("company_name", "Company", "text"),
    )),
    "customer": Form(SETTINGS, "A customer organisation the desk serves.", texts=("customer_name", "domain"), fields=(
        Field("domain", "Domain", "text", hint="the organisation's email domain, only if well known", max_chars=140),
        Field("customer_name", "Customer name", "text", hint="the organisation's name for a known domain", max_chars=140),
    )),
    "escalation_rule": Form(SETTINGS, "An admin writing an SLA escalation rule; the name says what it should do.",
                            texts=("name",), fields=(
        Field("condition_type", "Condition", source=_fixed([
            ("sla_elapsed_pct", "SLA time used is at least N percent"), ("unassigned_for_minutes", "Unassigned for N minutes"),
            ("no_update_for_hours", "No update for N hours"), ("breached", "SLA is breached"),
            ("requester_vip", "The requester is a VIP customer or contact")])),
        # not "similar_incidents": a cluster rule needs its window and action set by hand
        Field("condition_value", "Value", "int", lo=1, hi=10_000, hint="the N of the condition"),
        Field("process", "Process", source=_fixed(PROCESS_OPTS)),
        Field("priority_id", "Priority", source=priority_ids, as_int=True),
        Field("reassign_team_id", "Reassign to team", source=team_ids, as_int=True),
        Field("raise_priority", "Raise priority one step", "bool"),
        Field("mark_escalated", "Mark as escalated", "bool"),
    )),
    "sla_target": Form(SETTINGS, "An admin recording a process SLA target (response and resolution minutes).",
                       texts=("priority_label", "notes"), fields=(
        Field("process", "Process", source=_fixed(PROCESS_OPTS)),
        Field("priority_code", "Priority code", "text", hint="e.g. P1", max_chars=20),
        Field("service_window", "Service window", "text", hint="e.g. 24x7 or Business hours", max_chars=40),
        Field("response_minutes", "Response (minutes)", "int", lo=1, hi=100_000),
        Field("resolution_minutes", "Resolution (minutes)", "int", lo=1, hi=1_000_000),
    )),
    "mail_rule": Form(SETTINGS, "An admin writing a mailbox rule that routes matching inbound email.",
                      texts=("name",), fields=(
        Field("set_process", "Process", source=_fixed(PROCESS_OPTS)),
        Field("set_ticket_type_id", "Ticket type", source=type_ids),
        Field("set_priority_id", "Priority", source=priority_ids),
        Field("set_department_id", "Department", source=departments),
        Field("set_team_id", "Team", source=team_ids),
    )),
    "department": Form(SETTINGS, "An admin adding a Help Desk department.", texts=("name", "description"), fields=(
        Field("description", "Description", "text", hint="what the department handles, one sentence", max_chars=300),
        Field("default_team", "Default team", source=team_ids),
    )),
    "ticket_status": Form(SETTINGS, "An admin adding a ticket status.", texts=("label_agent",), fields=(
        Field("category", "Category", source=_fixed([("Open", "Open: work continues"),
                                                     ("Paused", "Paused: waiting, the SLA clock stops"),
                                                     ("Resolved", "Resolved: work is done")])),
        Field("label_customer", "Customer label", "text", hint="the same status in plain words for the requester",
              max_chars=60),
    )),
    "agent_status": Form(SETTINGS, "An admin adding an agent availability status.", texts=("agent_status",), fields=(
        Field("category", "Category", source=_fixed([("Active", "Active: gets new tickets"),
                                                     ("Away", "Away: briefly unavailable"),
                                                     ("Unavailable", "Unavailable: off work")])),
    )),
    "ticket_type": Form(SETTINGS, "An admin adding a ticket type.", texts=("name",), fields=(
        Field("description", "Description", "text", hint="when to use this type, one sentence", max_chars=300),
    )),
    "priority": Form(SETTINGS, "An admin adding a ticket priority.", texts=("name",), fields=(
        Field("rank", "Severity", source=priority_ranks),
        Field("description", "Description", "text", hint="when to use it, one sentence", max_chars=300),
    )),
    "change_type": Form(SETTINGS, "An admin adding a change type.", texts=("name", "code"), fields=(
        Field("description", "Description", "text", hint="which changes belong here and how they are approved",
              max_chars=300),
    )),
    "kpi": Form(SETTINGS, "An admin recording a service KPI target.", texts=("kpi",), fields=(
        Field("definition", "Definition", "text", hint="how it is measured", max_chars=400),
        Field("target", "Target", "text", hint="e.g. P1 < 4h or ≥ 95% within SLA", max_chars=60),
        Field("frequency", "Review frequency", "text", hint="e.g. Monthly", max_chars=30),
    )),
}

_CRIT = [(v, v) for v in ("low", "medium", "high", "critical")]
_IMPACT = [("low", "low"), ("medium", "medium"), ("high", "high")]
FORMS.update({  # ai-rest: the remaining forms where AI has something real to suggest
    "catalogue_item": Form(SETTINGS, "An admin adding a service catalogue request item employees order from the portal.",
                           texts=("name", "description"), fields=(
        Field("description", "Description", "text", hint="what the requester gets, in plain words, one or two sentences",
              max_chars=500),
        Field("category_id", "Category", source=service_categories),
        Field("business_service_id", "Business service", source=business_services),
        Field("ci_type_id", "Asset type (CI type)", source=ci_types, hint="only when the item is a kind of asset"),
        Field("approval_required", "Approval required", "bool", hint="true for anything that costs money or grants access"),
        Field("approver_role", "Approver role", source=role_codes, hint="only when approval is required"),
        Field("sla_hours", "SLA (hours)", "int", lo=1, hi=2000, hint="a realistic fulfilment time"),
    )),
    "catalogue_service": Form(SETTINGS, "An admin adding a business service the organisation relies on.",
                              texts=("name", "description"), fields=(
        Field("description", "Description", "text", hint="what the business uses it for, one sentence", max_chars=500),
        Field("category_id", "Category", source=service_categories),
        Field("criticality", "Criticality", source=_fixed(_CRIT), hint="how badly the business suffers when it is down"),
        Field("service_owner_role", "Service owner role", source=role_codes),
    )),
    # qa7 #5: the two dialogs QA found without Fill with AI
    "sla_policy": Form(SETTINGS, "An admin creating an SLA policy; its name says the service level (e.g. Gold 24x7).",
                       texts=("service_level",), fields=(
        Field("working_pattern", "Service (working) days", source=_fixed(SLA_PATTERNS),
              hint="the hours the clock runs: 24x7 only when the name says so"),
        Field("apply_sla_for_resolution", "Track resolution time", "bool"),
        Field("holiday_list_id", "Holiday list", source=holiday_lists, hint="only one whose name fits the policy"),
    )),
    "catalogue_category": Form(SETTINGS, "An admin adding a category of the service catalogue employees order from.",
                               texts=("name", "description"), fields=(
        Field("description", "Description", "text", hint="what employees find in it, one sentence", max_chars=500),
        Field("parent_id", "Parent category", source=service_categories, hint="only when it is clearly a part of one"),
    )),
    "approval_chain": Form(SETTINGS, "An admin naming a multi-step approval chain for changes or service requests.",
                           texts=("name",), fields=(
        Field("process", "Process", source=_fixed([("change", "Change"), ("service_request", "Service request")])),
        Field("change_type", "Change type", source=change_types, after=_CAT_AFTER, only=("change",),
              hint="only when the name names one"),
        Field("request_category", "Request category", source=catalog_categories, after=_CAT_AFTER,
              only=("service_request",), hint="only when the name names one"),
    )),
    "request_template": Form(SETTINGS, "An admin writing a request template agents and requesters start a ticket from.",
                             texts=("template_name", "default_description"), fields=(
        Field("process", "Process", source=_fixed(PROCESS_OPTS)),
        Field("department_id", "Department", source=departments),
        Field("default_subject", "Subject", "text", hint="a short ticket subject", max_chars=200),
        Field("default_description", "Description", "text",
              hint="the starting text: the details the requester should add, as short prompts", max_chars=1500),
        Field("default_category", "Category", source=catalog_categories),
        Field("default_subcategory", "Subcategory", source=catalog_subcategories, after=("default_category",),
              check=_template_sub),
        Field("default_impact", "Impact", source=_fixed(_IMPACT)),
        Field("default_urgency", "Urgency", source=_fixed(_IMPACT)),
        Field("default_team_id", "Team", source=team_ids),
        Field("icon", "Icon", "text", hint="one lowercase icon word, e.g. laptop, key, wifi, printer", max_chars=30),
    )),
    "custom_field": Form(SETTINGS, "An admin adding a custom ticket field; the label says what it captures.",
                         texts=("label",), fields=(
        Field("field_type", "Type", source=_fixed([("text", "Text"), ("number", "Number"), ("select", "Dropdown"),
                                                   ("date", "Date"), ("checkbox", "Checkbox")])),
        Field("process", "Applies to", source=_fixed(PROCESS_OPTS), hint="only when the label is specific to one"),
        Field("options", "Options", "text", hint="for a Dropdown only: the choices, one per line", max_chars=800,
              after=("field_type",)),
    )),
    "escalate": Form(EDIT, "An agent escalating a ticket to the next support tier.", thread=True,
                     texts=("ticket", "reason"), fields=(
        Field("reason", "Reason", "text", hint="why it needs the next tier: what was tried and what blocks it, "
                                               "two sentences", max_chars=600),
    )),
    "major_update": Form(PROCESSES_MANAGE, "A major-incident manager posting a status update to everyone affected.",
                         thread=True, texts=("ticket", "message"), fields=(
        Field("message", "Update", "text", hint="for affected users: what is impacted, what is being done, when the "
                                                "next update comes; no internal detail", max_chars=1200),
    )),
    "pir": Form(PROCESSES_MANAGE, "A change manager recording the post-implementation review of a change.",
                thread=True, texts=("ticket", "lessons_learned"), fields=(
        Field("outcome", "Outcome", source=_fixed([("successful", "Successful"),
                                                   ("successful_with_issues", "Successful with issues"),
                                                   ("failed", "Failed"), ("rolled_back", "Rolled back")]),
              hint="only from what the ticket's notes say happened"),
        Field("lessons_learned", "Lessons learned", "text", hint="what went well and what to do differently, "
                                                                 "only from the ticket", max_chars=1500),
    )),
    "worklog": Form(EDIT, "An agent logging time on a ticket: the note says what was done.", thread=True,
                    texts=("ticket", "note"), fields=(
        Field("note", "Note", "text", hint="what was done in this time, from the latest replies and notes, one or "
                                           "two sentences", max_chars=400),
    )),
})

# Email-created tickets: what the agent sees on the ticket (ai_assist.suggest_for_email_ticket).
EMAIL_TICKET = Form(EDIT, "A ticket that arrived by email, still unclassified.", texts=("subject", "description"), fields=(
    Field("category_id", "Category", source=lambda db, tid, ctx: categories(db, tid, ctx) + subcategories(db, tid, ctx),
          only=_CATEGORISED),
    Field("request_category", "Request category", source=catalog_categories, only=("service_request",)),
    Field("ticket_type", "Ticket type", source=type_names),
    Field("priority", "Priority", source=priority_names),
))


# --- owner 22 Dec: "Fill with AI" also answers a catalogue item's own request form (portal) --------------------
FORM_KEY = "q"  # a request-form question's field key: "q<question id>"
_Q_TEXT = ("text", "textarea")
IN_USE = " · already in use here"


def _shown_when(src: str, equals: str) -> Callable:
    """Field.check for a show-if question: kept only when the answer it hangs on (as merged) shows it."""
    def check(db, tid, ctx, value, merged) -> bool:
        got = merged.get(src, "")
        said = {"true": "Yes", "false": "No"}.get(got, got)
        return equals in got.split(MULTI_SEP) if MULTI_SEP in got else said == equals
    return check


def _named_tools(tools: list) -> Callable:
    """The tools in use here plus any the typed text shares a word with: a short list, not the whole catalogue."""
    from .ai_relevance import shares_term
    return lambda db, tid, ctx: [t for t in tools if IN_USE in t[1] or shares_term(t[1], ctx.get("text") or "")][:MAX_OPTIONS]


def _question_field(db: Session, tid: int, q, tools: Optional[list]) -> Optional[Field]:
    key, hint = f"{FORM_KEY}{q.id}", (q.help_text or "")[:200]
    check = _shown_when(f"{FORM_KEY}{q.show_if['field_id']}", str(q.show_if.get("equals") or "")) \
        if isinstance(q.show_if, dict) and q.show_if.get("field_id") else None
    opts = [(o, o) for o in (q.options or []) if isinstance(o, str) and o.strip()][:MAX_OPTIONS]
    if q.field_type == "select" and opts:
        return Field(key, q.label, source=_fixed(opts), hint=hint, check=check)
    if q.field_type == "multiselect" and opts:
        return Field(key, q.label, "multi", source=_fixed(opts), hint=hint, check=check)
    if q.field_type == "yesno":
        return Field(key, q.label, "bool", hint=hint, check=check)
    if q.field_type == "aitool" and tools:
        # only a tool the text names or shares words with (match): never a guess from a long catalogue
        return Field(key, q.label, "multi", source=_named_tools(tools), match=True, check=check,
                     hint=(hint + " " if hint else "") + "only tools the text names or clearly describes")
    if q.field_type in _Q_TEXT:
        return Field(key, q.label, "text", max_chars=1500 if q.field_type == "textarea" else 300, check=check,
                     hint=(hint + "; " if hint else "") + "only from what they wrote; leave it out if they don't say")
    return None  # person, CI, date, number: the requester picks those


def with_request_form(db: Session, tid: int, spec: Form, item_id: int) -> Form:
    """``spec`` plus the enabled questions of catalogue item ``item_id``'s request form, as "q<id>" fields; its
    text answers are also read as typed text. An item of another tenant, or a disabled one, adds nothing."""
    from .custom_fields import _item_defs, ai_tools_for_form
    item = db.query(HDRequestItem.id).filter(HDRequestItem.tenant_id == tid, HDRequestItem.id == item_id,
                                             HDRequestItem.enabled.isnot(False)).first()
    qs = _item_defs(db, tid, item_id) if item else []
    tools = None
    if any(q.field_type == "aitool" for q in qs):  # the tools in use here first, as the picker lists them
        tools = [(t["key"], t["name"] + (IN_USE if t["in_use"] else ""))
                 for t in ai_tools_for_form(db, tid)]
    fields = [f for f in (_question_field(db, tid, q, tools) for q in qs) if f]
    texts = tuple(f"{FORM_KEY}{q.id}" for q in qs if q.field_type in _Q_TEXT)
    return replace(spec, fields=spec.fields + tuple(fields), texts=spec.texts + texts)
