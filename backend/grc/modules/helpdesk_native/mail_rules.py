"""Mailbox rules: evaluated on every inbound mail (IMAP and Graph, via mail.ingest)
AFTER the built-in loop guard and BEFORE the mail becomes a ticket or a reply.

Order: blocked senders first (dropped), then the enabled rules by `position`. The first
matching rule wins; a `route` rule with `continue_matching` lets later rules add values
it did not set (earlier rules win a conflict, tags accumulate). A drop action
(ignore / block_sender / spam) always stops. Route values only shape a NEW ticket; a
reply that threads onto an existing ticket is never re-routed.

Every inbound mail leaves one intake-log row (created / threaded / ignored / blocked /
spam / loop_guard) so an admin can see what happened to a mail that never became a ticket.

Regex conditions run on the `regex` engine with a real timeout per CONDITION (REGEX_TIMEOUT,
shrunk to whatever is left of the mail's EVAL_BUDGET), on length-capped values (VALUE_CAP chars,
at most VALUES_CAP recipients / header values). A condition that times out is a no-match and is
logged; once the budget is spent no further rule runs. Patterns are checked at save time
(compiles, at most PATTERN_CAP chars, no nested quantifier like `(a+)+`), so a pathological
pattern can't stall the mail poller.

block_sender only adds the sender to the blocklist when the receiving server's
Authentication-Results shows the From domain authenticated (dmarc=pass, or spf=pass and
dkim=pass for that domain); a spoofed From is just dropped, so a forger can't get a real
customer blocked.
"""
from __future__ import annotations

import email as _email
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.message import Message
from email.utils import getaddresses
from typing import List, Literal, Optional

import regex
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...models import (
    HDDepartment, HDMailBlockedSender, HDRequestItem, HDMailIntakeLog, HDMailRule, HDTicketPriority, HDTicketType, Team, get_db,
)
from .audit import hd_audit
from .common import current_user_email, iso, require_settings_manage, require_settings_view, tenant_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native) — Mailbox rules"])

DROP = {"ignore": "ignored", "block_sender": "blocked", "spam": "spam"}
ROUTE = (("process", "set_process"), ("ticket_type_id", "set_ticket_type_id"),
         ("priority_id", "set_priority_id"), ("department_id", "set_department_id"),
         ("agent_group_id", "set_team_id"), ("request_item_id", "set_request_item_id"))  # r18: catalogue item
SUBJECT_CAP = 500          # chars of subject a condition ever looks at
VALUE_CAP = SUBJECT_CAP    # chars of any value (sender, recipient, header) a condition looks at
PATTERN_CAP = 200          # chars of a regex pattern
REGEX_TIMEOUT = 0.05       # seconds per regex CONDITION (all its values together)
LOG_KEEP_DAYS = 30
VALUES_CAP = 50            # recipients / header values a condition ever looks at
EVAL_BUDGET = 0.5          # seconds for one mail's rule evaluation; later rules are skipped
_now = time.monotonic
BUILTIN_AUTO = "auto_replies"


# ─── the mail as the rules see it ─────────────────────────────────────────────
@dataclass
class Sample:
    sender: str
    subject: str
    to: List[str]
    headers: Message
    mailbox: Optional[str] = None


def sample(headers: Message, subject: str, sender: Optional[str], mailbox: Optional[str] = None) -> Sample:
    to = [a.strip().lower() for _, a in getaddresses(headers.get_all("To", []) + headers.get_all("Cc", [])) if a]
    if mailbox:
        to.append(mailbox.strip().lower())
    return Sample((sender or "").strip().lower()[:VALUE_CAP], (subject or "")[:SUBJECT_CAP],
                  [a[:VALUE_CAP] for a in to], headers, mailbox)


def _values(cond: dict, s: Sample) -> List[str]:
    f = cond.get("field")
    if f == "from":
        return [s.sender] if s.sender else []
    if f == "from_domain":
        return [s.sender.rsplit("@", 1)[-1]] if "@" in s.sender else []
    if f == "subject":
        return [s.subject]
    if f == "to":
        return s.to[:VALUES_CAP]
    if f == "header":
        return [str(v)[:VALUE_CAP] for v in s.headers.get_all(cond.get("header") or "", [])[:VALUES_CAP]]
    return []


def cond_matches(cond: dict, s: Sample, deadline: Optional[float] = None) -> bool:
    """`deadline` (a _now() value) is the mail's evaluation budget; a regex condition gets at
    most REGEX_TIMEOUT of it, across all its values."""
    vals, op, want = _values(cond, s), cond.get("op"), (cond.get("value") or "").lower()
    if op == "present":
        return any(v.strip() for v in vals)
    if op == "equals":
        return any(v.strip().lower() == want for v in vals)
    if op == "contains":
        return bool(want) and any(want in v.lower() for v in vals)
    if op == "regex":
        pattern = (cond.get("value") or "")[:PATTERN_CAP]
        stop = _now() + REGEX_TIMEOUT if deadline is None else min(_now() + REGEX_TIMEOUT, deadline)
        try:
            for v in vals:
                left = stop - _now()
                if left <= 0:
                    raise TimeoutError
                if regex.search(pattern, v, regex.IGNORECASE, timeout=left):
                    return True
        except (TimeoutError, regex.error):
            logger.warning("helpdesk.mail_rules regex condition skipped (timeout/invalid): no match")
        return False
    return False


def rule_matches(rule: HDMailRule, s: Sample, deadline: Optional[float] = None) -> bool:
    conds = rule.conditions or []
    if not conds:
        return False
    hits = (cond_matches(c, s, deadline) for c in conds)
    return any(hits) if rule.match == "any" else all(hits)


_BRACES = re.compile(r"\{\d*,?\d*\}")


def nested_quantifier(p: str) -> bool:
    """True when a repeated group itself contains a repeat — `(a+)+`, `(a*)*`, `(\w+\s?)*`,
    `((ab)+)+`: the classic catastrophic-backtracking shape. `(a+)?` is fine (at most once)."""
    stack, i, closed = [False], 0, None  # per open group: holds a quantifier?
    while i < len(p):
        c = p[i]
        if c == "\\":
            i, closed = i + 2, None
            continue
        if c == "[":  # skip a character class; its contents are literals
            j = i + 1 + (p[i + 1:i + 2] == "^")
            j += p[j:j + 1] == "]"
            while j < len(p) and p[j] != "]":
                j += 2 if p[j] == "\\" else 1
            i, closed = j + 1, None
            continue
        if c == "(":
            stack.append(False)
            i, closed = i + 1 + (p[i + 1:i + 2] == "?"), None  # (?: (?= (?P<..>: not a quantifier
            continue
        if c == ")":
            closed = stack.pop() if len(stack) > 1 else False
            stack[-1] = stack[-1] or closed
            i += 1
            continue
        brace = _BRACES.match(p, i) if c == "{" else None
        if c in "*+?" or brace:
            if closed and c != "?":
                return True
            stack[-1] = True
            i = brace.end() if brace else i + 1
            if i < len(p) and p[i] in "?+":  # lazy / possessive modifier, not a new repeat
                i += 1
        else:
            i += 1
        closed = None
    return False


def pattern_problem(p: str) -> Optional[str]:
    """Why a regex can't be saved, else None (the save routes turn it into a 400)."""
    if len(p) > PATTERN_CAP:
        return f"the regular expression is too long (at most {PATTERN_CAP} characters)"
    try:
        regex.compile(p)
    except regex.error as e:
        return f"invalid regular expression: {e}"
    if nested_quantifier(p):
        return ("this regular expression repeats a group that already repeats (like (a+)+), which can "
                "take forever on some mail. Rewrite it without the nested repeat, e.g. a+ instead of (a+)+")
    return None


# ─── defaults ─────────────────────────────────────────────────────────────────
_AUTO_CONDITIONS = [
    {"field": "header", "header": "Auto-Submitted", "op": "contains", "value": "auto-"},
    {"field": "header", "header": "X-Autoreply", "op": "present", "value": ""},
    {"field": "header", "header": "X-Autorespond", "op": "present", "value": ""},
    {"field": "header", "header": "Precedence", "op": "regex", "value": "^(bulk|junk|list)$"},
]


def ensure_defaults(db: Session, tid: int) -> None:
    """Ship the enabled "Ignore auto-replies and bulk mail" rule once per tenant. It is
    built-in: it can be disabled or reordered but not deleted, so it never re-appears."""
    if db.query(HDMailRule.id).filter(HDMailRule.tenant_id == tid, HDMailRule.builtin_key == BUILTIN_AUTO).first():
        return
    db.add(HDMailRule(tenant_id=tid, name="Ignore auto-replies and bulk mail", position=0, enabled=True,
                      builtin_key=BUILTIN_AUTO, match="any", conditions=_AUTO_CONDITIONS, action="ignore"))
    db.flush()


def _rules(db: Session, tid: int, enabled_only: bool = True) -> List[HDMailRule]:
    q = db.query(HDMailRule).filter(HDMailRule.tenant_id == tid)
    if enabled_only:
        q = q.filter(HDMailRule.enabled.is_(True))
    return q.order_by(HDMailRule.position, HDMailRule.id).all()


# ─── evaluation ───────────────────────────────────────────────────────────────
@dataclass
class Verdict:
    outcome: Optional[str] = None          # None = go on; else ignored | blocked | spam
    rule: Optional[HDMailRule] = None      # the deciding (first matching) rule
    matched: List[HDMailRule] = field(default_factory=list)
    fields: dict = field(default_factory=dict)  # create_ticket payload overrides
    tags: List[str] = field(default_factory=list)
    detail: Optional[str] = None


def _blocked(db: Session, tid: int, sender: str) -> bool:
    return bool(sender) and db.query(HDMailBlockedSender.id).filter(
        HDMailBlockedSender.tenant_id == tid, HDMailBlockedSender.address == sender).first() is not None


_AR_CLAUSE = re.compile(r"^\s*(dmarc|spf|dkim)\s*=\s*(\w+)", re.I)
_AR_PROP = re.compile(r"\b(header\.from|header\.d|header\.i|smtp\.mailfrom)\s*=\s*([^\s;()]+)", re.I)


def sender_authenticated(headers: Message, sender: str) -> bool:
    """dmarc=pass (for the From domain), or spf=pass AND dkim=pass both for the From domain, in the
    TOPMOST Authentication-Results header (the one our receiving server added; lower ones may be forged)."""
    domain = sender.rsplit("@", 1)[-1].lower() if "@" in sender else ""
    first = (headers.get_all("Authentication-Results") or [None])[0] if headers is not None else None
    if not domain or not first:
        return False
    passed = set()
    for clause in str(first)[:4000].split(";"):
        m = _AR_CLAUSE.match(clause)
        if not m or m.group(2).lower() != "pass":
            continue
        props = {k.lower(): val.rsplit("@", 1)[-1].lower().strip("\"'") for k, val in _AR_PROP.findall(clause)}
        method = m.group(1).lower()
        if method == "dmarc" and props.get("header.from", domain) == domain:
            passed.add("dmarc")
        elif method == "spf" and props.get("smtp.mailfrom") == domain:
            passed.add("spf")
        elif method == "dkim" and domain in (props.get("header.d"), props.get("header.i")):
            passed.add("dkim")
    return "dmarc" in passed or {"spf", "dkim"} <= passed


def evaluate(db: Session, tid: int, s: Sample, dry_run: bool = False) -> Verdict:
    """Run the blocklist + rules on one mail. `dry_run` (the Test box) never writes."""
    v = Verdict()
    if _blocked(db, tid, s.sender):
        v.outcome, v.detail = "blocked", "sender is on the blocked list"
        return v
    if not dry_run:
        ensure_defaults(db, tid)
    deadline = _now() + EVAL_BUDGET
    rules = _rules(db, tid)
    for i, r in enumerate(rules):
        if _now() > deadline:
            logger.warning("helpdesk.mail_rules time budget spent: %d rule(s) skipped", len(rules) - i)
            break
        if not rule_matches(r, s, deadline):
            continue
        v.matched.append(r)
        v.rule = v.rule or r
        if r.action in DROP:
            v.rule, v.outcome, v.detail = r, DROP[r.action], f"rule: {r.name}"[:255]
            if r.action == "block_sender" and s.sender and not sender_authenticated(s.headers, s.sender):
                v.detail = f"rule: {r.name} (not blocked: sender not authenticated)"[:255]
                logger.info("helpdesk.mail_rules not blocked: sender not authenticated (rule %s)", r.id)
            elif r.action == "block_sender" and s.sender and not dry_run:
                try:
                    with db.begin_nested():
                        db.add(HDMailBlockedSender(tenant_id=tid, address=s.sender[:255], rule_id=r.id))
                except IntegrityError:  # a concurrent poll blocked them first: still a drop
                    pass
            return v
        for key, col in ROUTE:
            if getattr(r, col) and key not in v.fields:
                v.fields[key] = getattr(r, col)
        if r.add_tag and r.add_tag not in v.tags:
            v.tags.append(r.add_tag)
        if not r.continue_matching:
            break
    return v


def record(db: Session, tid: int, s: Sample, outcome: str, rule: Optional[HDMailRule] = None,
           ticket_id=None, detail: Optional[str] = None) -> None:
    """One intake-log row (caller commits). Never raises: the log must not lose a mail."""
    try:
        with db.begin_nested():
            db.add(HDMailIntakeLog(tenant_id=tid, mailbox=(s.mailbox or "")[:255] or None,
                                   from_addr=s.sender[:255] or None, subject=s.subject[:255],
                                   outcome=outcome, detail=(detail or "")[:255] or None,
                                   rule_id=rule.id if rule else None,
                                   ticket_id=int(ticket_id) if ticket_id else None))
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk.mail_rules intake log write failed", exc_info=True)


def prune(db: Session, tid: int) -> None:
    try:
        with db.begin_nested():
            db.query(HDMailIntakeLog).filter(
                HDMailIntakeLog.tenant_id == tid,
                HDMailIntakeLog.received_at < datetime.utcnow() - timedelta(days=LOG_KEEP_DAYS),
            ).delete(synchronize_session=False)
    except Exception:  # noqa: BLE001 — housekeeping must never fail a poll
        logger.warning("helpdesk.mail_rules intake log prune failed", exc_info=True)


# ─── API ──────────────────────────────────────────────────────────────────────
class Cond(BaseModel):
    field: Literal["from", "from_domain", "subject", "to", "header"]
    op: Literal["contains", "equals", "regex", "present"]
    value: str = Field("", max_length=1000)  # the save routes enforce PATTERN_CAP with a clear 400
    header: Optional[str] = Field(None, max_length=80, pattern=r"^[A-Za-z0-9-]*$")

    @model_validator(mode="after")
    def _check(self):
        if self.field == "header" and not self.header:
            raise ValueError("a header condition needs the header name")
        if self.op != "present" and not self.value.strip():
            raise ValueError("this condition needs a value")
        return self


class RuleBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    enabled: bool = True
    match: Literal["all", "any"] = "all"
    conditions: List[Cond] = Field(..., min_length=1, max_length=10)
    action: Literal["ignore", "block_sender", "spam", "route"] = "route"
    continue_matching: bool = False
    set_process: Optional[Literal["incident", "problem", "change", "service_request", "question"]] = None
    set_ticket_type_id: Optional[int] = None
    set_priority_id: Optional[int] = None
    set_department_id: Optional[int] = None
    set_team_id: Optional[int] = None
    set_request_item_id: Optional[int] = None  # r18: the new ticket is a request for this catalogue item
    add_tag: Optional[str] = Field(None, max_length=140)

    @model_validator(mode="after")
    def _route(self):
        if self.action == "route" and not (self.set_process or self.set_ticket_type_id or self.set_priority_id
                                           or self.set_department_id or self.set_team_id or self.set_request_item_id
                                           or (self.add_tag or "").strip()):
            raise ValueError("a routing rule must set at least one value "
                             "(type, priority, department, team, process, request item or tag)")
        return self


class OrderBody(BaseModel):
    ids: List[int] = Field(..., min_length=1, max_length=500)


class TestBody(BaseModel):
    sender: str = Field("", max_length=255)
    to: str = Field("", max_length=1000)
    subject: str = Field("", max_length=1000)
    headers: str = Field("", max_length=5000)


def rule_dict(r: HDMailRule) -> dict:
    return {"id": r.id, "name": r.name, "position": r.position, "enabled": bool(r.enabled),
            "builtin": bool(r.builtin_key), "match": r.match, "conditions": r.conditions or [],
            "action": r.action, "continue_matching": bool(r.continue_matching),
            "set_process": r.set_process, "set_ticket_type_id": r.set_ticket_type_id,
            "set_priority_id": r.set_priority_id, "set_department_id": r.set_department_id,
            "set_team_id": r.set_team_id, "set_request_item_id": r.set_request_item_id, "add_tag": r.add_tag}


def _check_values(b: RuleBody) -> None:
    """Condition values as a 400 with a plain message (a 422 shows the admin nothing useful)."""
    for n, c in enumerate(b.conditions, 1):
        why = (pattern_problem(c.value) if c.op == "regex"
               else f"the value is too long (at most {PATTERN_CAP} characters)" if len(c.value) > PATTERN_CAP
               else None)
        if why:
            raise HTTPException(status_code=400, detail=f"Condition {n}: {why}")


def _check_refs(db: Session, tid: int, b: RuleBody) -> None:
    """Every routing target must exist in THIS tenant (a drop rule's targets are discarded)."""
    if b.action != "route":
        return
    for model, val, label in ((HDTicketType, b.set_ticket_type_id, "ticket type"),
                              (HDTicketPriority, b.set_priority_id, "priority"),
                              (HDDepartment, b.set_department_id, "department"),
                              (Team, b.set_team_id, "team"),
                              (HDRequestItem, b.set_request_item_id, "request item")):
        if val is not None and not db.query(model.id).filter(model.id == val, model.tenant_id == tid).first():
            raise HTTPException(status_code=400, detail=f"unknown {label}")


def _get(db: Session, tid: int, rid: int) -> HDMailRule:
    r = db.query(HDMailRule).filter(HDMailRule.id == rid, HDMailRule.tenant_id == tid).first()
    if not r:
        raise HTTPException(status_code=404, detail="rule not found")
    return r


def _write(r: HDMailRule, b: RuleBody) -> None:
    data = b.model_dump()
    data["conditions"] = [c.model_dump() for c in b.conditions]
    data["add_tag"] = (b.add_tag or "").strip() or None
    if b.action != "route":  # a drop rule never routes
        for _, col in ROUTE:
            data[col] = None
        data["add_tag"] = None
    for k, val in data.items():
        setattr(r, k, val)


@router.get("/mail-rules")
def list_rules(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    ensure_defaults(db, tid)
    db.commit()
    return {"rules": [rule_dict(r) for r in _rules(db, tid, enabled_only=False)]}


@router.post("/mail-rules")
def create_rule(body: RuleBody, request: Request, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    _check_values(body)
    _check_refs(db, tid, body)
    last = db.query(HDMailRule.position).filter(HDMailRule.tenant_id == tid).order_by(HDMailRule.position.desc()).first()
    r = HDMailRule(tenant_id=tid, position=(last[0] + 10) if last else 10)
    _write(r, body)
    db.add(r)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="helpdesk.mail_rule.create", entity="hd_mail_rule",
             entity_id=r.id, after={"action": r.action, "enabled": r.enabled, "conditions": len(r.conditions)},
             request=request)
    db.commit()
    return rule_dict(r)


@router.put("/mail-rules/{rule_id}")
def update_rule(rule_id: int, body: RuleBody, request: Request, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    r = _get(db, tid, rule_id)
    _check_values(body)
    _check_refs(db, tid, body)
    before = {"action": r.action, "enabled": bool(r.enabled)}
    _write(r, body)
    hd_audit(db, tenant_id=tid, actor_email=actor, action="helpdesk.mail_rule.update", entity="hd_mail_rule",
             entity_id=r.id, before=before, after={"action": r.action, "enabled": bool(r.enabled)}, request=request)
    db.commit()
    return rule_dict(r)


@router.delete("/mail-rules/{rule_id}")
def delete_rule(rule_id: int, request: Request, db: Session = Depends(get_db),
                actor: str = Depends(current_user_email), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    r = _get(db, tid, rule_id)
    if r.builtin_key:
        raise HTTPException(status_code=400, detail="a built-in rule can be disabled but not deleted")
    db.delete(r)
    hd_audit(db, tenant_id=tid, actor_email=actor, action="helpdesk.mail_rule.delete", entity="hd_mail_rule",
             entity_id=rule_id, request=request)
    db.commit()
    return {"ok": True}


@router.post("/mail-rules/reorder")
def reorder_rules(body: OrderBody, request: Request, db: Session = Depends(get_db),
                  actor: str = Depends(current_user_email), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    rules = {r.id: r for r in _rules(db, tid, enabled_only=False)}
    if set(body.ids) != set(rules) or len(body.ids) != len(rules):
        raise HTTPException(status_code=400, detail="send every rule id exactly once")
    for i, rid in enumerate(body.ids):
        rules[rid].position = (i + 1) * 10
    hd_audit(db, tenant_id=tid, actor_email=actor, action="helpdesk.mail_rule.reorder", entity="hd_mail_rule",
             after={"order": body.ids}, request=request)
    db.commit()
    return {"rules": [rule_dict(r) for r in _rules(db, tid, enabled_only=False)]}


@router.post("/mail-rules/test")
def test_rules(body: TestBody, db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    """Run a pasted sample through the loop guard, blocklist and rules. Writes nothing."""
    from .mail import auto_generated_reason  # lazy: mail imports this module
    tid = tenant_id(db)
    raw = "\n".join(line for line in body.headers.splitlines() if ":" in line)
    hdrs = _email.message_from_string(raw + "\n\n")
    if body.to.strip():
        hdrs["To"] = body.to
    s = sample(hdrs, body.subject, body.sender)
    loop = auto_generated_reason(hdrs)
    v = evaluate(db, tid, s, dry_run=True)
    rules = _rules(db, tid, enabled_only=False)
    outcome = "loop_guard" if loop else (v.outcome or "created")
    return {
        "outcome": outcome,
        "loop_guard": loop,
        "deciding_rule": rule_dict(v.rule) if (v.rule and not loop) else None,
        "sets": {k: val for k, val in v.fields.items()} if not (loop or v.outcome) else {},
        "tags": v.tags if not (loop or v.outcome) else [],
        "rules": [{"id": r.id, "name": r.name, "enabled": bool(r.enabled), "matches": rule_matches(r, s),
                   "applied": r in v.matched and not loop} for r in rules],
    }


@router.get("/mail-intake-log")
def intake_log(limit: int = 100, outcome: Optional[str] = None, db: Session = Depends(get_db),
               _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    q = db.query(HDMailIntakeLog).filter(HDMailIntakeLog.tenant_id == tid)
    if outcome:
        q = q.filter(HDMailIntakeLog.outcome == outcome)
    rows = q.order_by(HDMailIntakeLog.id.desc()).limit(max(1, min(limit, 500))).all()
    names = {r.id: r.name for r in db.query(HDMailRule).filter(HDMailRule.tenant_id == tid).all()}
    return {"entries": [{"id": e.id, "received_at": iso(e.received_at), "mailbox": e.mailbox, "from": e.from_addr,
                         "subject": e.subject, "outcome": e.outcome, "detail": e.detail, "rule_id": e.rule_id,
                         "rule_name": names.get(e.rule_id), "ticket": str(e.ticket_id) if e.ticket_id else None}
                        for e in rows]}


@router.get("/mail-blocked-senders")
def list_blocked(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    rows = (db.query(HDMailBlockedSender).filter(HDMailBlockedSender.tenant_id == tid)
            .order_by(HDMailBlockedSender.created_at.desc()).all())
    return {"senders": [{"id": b.id, "address": b.address, "rule_id": b.rule_id, "created_at": iso(b.created_at)}
                        for b in rows]}


@router.delete("/mail-blocked-senders/{block_id}")
def unblock(block_id: int, request: Request, db: Session = Depends(get_db),
            actor: str = Depends(current_user_email), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    n = db.query(HDMailBlockedSender).filter(
        HDMailBlockedSender.id == block_id, HDMailBlockedSender.tenant_id == tid).delete(synchronize_session=False)
    if not n:
        raise HTTPException(status_code=404, detail="not found")
    hd_audit(db, tenant_id=tid, actor_email=actor, action="helpdesk.mail_blocked_sender.delete",
             entity="hd_mail_blocked_sender", entity_id=block_id, request=request)
    db.commit()
    return {"ok": True}
