"""Read-only OData v4 (JSON) feed of Help Desk data, for Power BI and Excel.

GET /itsm-integrations/odata/{tenant}                 service document
GET /itsm-integrations/odata/{tenant}/$metadata       CSDL (XML)
GET /itsm-integrations/odata/{tenant}/{EntitySet}     Tickets | Worklogs | SlaOutcomes | Csat

Auth: an API key with the reporting:read scope. A key with that scope holds no other
scope (service.create_key), and this router has only GET routes, so a feed key can never
write. The key is sent as X-API-Key, or as the password of HTTP Basic auth (what Power BI
and Excel send for "Basic"; the user name is ignored). The tenant is in the path, so a
Power BI URL needs no custom header.

Query options: $select, $filter, $orderby, $top, $skip, $count. $filter accepts only
comparisons of a listed property with a literal (eq ne gt ge lt le), joined by 'and',
optionally in parentheses. Literals are typed by the property ('text', 12, 1.5,
true/false, null, 2026-01-31, 2026-01-31T10:00:00Z). The parser tokenises with one regex
and every value becomes a SQLAlchemy bound parameter: no SQL text, no eval.
Paging: at most PAGE_MAX rows per response, then @odata.nextLink; $skip is capped at SKIP_MAX.
Links are built from HELPDESK_PORTAL_URL (+ /api, the Next.js proxy the admin copies the
feed URL from) or, when that is unset, are relative; the Host / X-Forwarded-Host headers
are never trusted. An unknown tenant answers the same 401 as a bad key (no tenant
enumeration). Free-text fields (Worklogs.Note, Csat.Comment) are only in the feed of a key
created with "include free text" (the reporting:free_text scope).
"""
from __future__ import annotations

import base64
import binascii
import operator
import os
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import Boolean, case, or_, type_coerce
from sqlalchemy.orm import Query, Session

from grc.models import HDTicketWorklog, Team
from grc.models._60_helpdesk_native_models import (
    HDDepartment, HDServiceLevelAgreement, HDTicket, HDTicketFeedbackOption, HDTicketPriority,
    HDTicketStatus, HDTicketType,
)

from . import service

router = APIRouter(prefix="/odata", tags=["Help Desk Integrations"])

SCOPE = "reporting:read"
PAGE_MAX = 1000
SKIP_MAX = 1_000_000
NAMESPACE = "CAIVA.HelpDesk"
_FILTER_MAX_LEN = 2000
_FILTER_MAX_TERMS = 25
_FILTER_MAX_DEPTH = 8
_STR_MAX = 500
_UNSUPPORTED = ("$expand", "$search", "$apply", "$compute", "$levels", "$skiptoken", "$deltatoken", "$index")
_EDM = {"int": "Edm.Int32", "str": "Edm.String", "bool": "Edm.Boolean", "dt": "Edm.DateTimeOffset",
        "date": "Edm.Date", "num": "Edm.Double"}
_OPS = {"eq": operator.eq, "ne": operator.ne, "gt": operator.gt, "ge": operator.ge,
        "lt": operator.lt, "le": operator.le}


class ODataError(ValueError):
    """A bad query option: a 400 with an OData error body."""


@dataclass(frozen=True)
class Prop:
    name: str
    kind: str          # key of _EDM
    expr: Any          # SQLAlchemy column expression
    free_text: bool = False  # people's own words: only for a key with service.REPORTING_TEXT


@dataclass(frozen=True)
class EntitySet:
    name: str
    type_name: str
    key: str
    props: Tuple[Prop, ...]
    base: Callable[[Session, int], Query]

    def prop(self, name: str) -> Optional[Prop]:
        return next((p for p in self.props if p.name == name), None)

    def visible(self, free_text: bool) -> "EntitySet":
        """The set as a key sees it: without the free-text properties unless it may read them."""
        return self if free_text else replace(self, props=tuple(p for p in self.props if not p.free_text))


def _met(done, due):
    """True when done by the deadline; null while either is missing."""
    return type_coerce(case((or_(done.is_(None), due.is_(None)), None), else_=done <= due), Boolean)


def _hd_scope(db: Session) -> list:
    """Help Desk "restrict tickets to own team" criteria bound by _auth (helpdesk_native/team_scope.py)."""
    from grc.modules.helpdesk_native import team_scope  # lazy: helpdesk_native imports the world
    return team_scope.where(db)


def _tickets_base(db: Session, tid: int) -> Query:
    return (db.query(HDTicket.id).select_from(HDTicket)
            .outerjoin(HDTicketStatus, HDTicketStatus.id == HDTicket.status_id)
            .outerjoin(HDTicketPriority, HDTicketPriority.id == HDTicket.priority_id)
            .outerjoin(HDTicketType, HDTicketType.id == HDTicket.ticket_type_id)
            .outerjoin(HDDepartment, HDDepartment.id == HDTicket.department_id)
            .outerjoin(Team, Team.id == HDTicket.agent_group_id)
            .filter(HDTicket.tenant_id == tid, *_hd_scope(db)))


def _sla_base(db: Session, tid: int) -> Query:
    return (db.query(HDTicket.id).select_from(HDTicket)
            .outerjoin(HDServiceLevelAgreement, HDServiceLevelAgreement.id == HDTicket.sla_id)
            .outerjoin(HDTicketPriority, HDTicketPriority.id == HDTicket.priority_id)
            .filter(HDTicket.tenant_id == tid, *_hd_scope(db),
                    or_(HDTicket.response_by.isnot(None), HDTicket.resolution_by.isnot(None))))


def _csat_base(db: Session, tid: int) -> Query:
    return (db.query(HDTicket.id).select_from(HDTicket)
            .outerjoin(HDTicketFeedbackOption, HDTicketFeedbackOption.id == HDTicket.feedback_id)
            .outerjoin(Team, Team.id == HDTicket.agent_group_id)
            .filter(HDTicket.tenant_id == tid, HDTicket.feedback_rating.isnot(None), *_hd_scope(db)))


def _worklog_base(db: Session, tid: int) -> Query:
    q = db.query(HDTicketWorklog.id).filter(HDTicketWorklog.tenant_id == tid)
    scope = _hd_scope(db)
    return q.filter(HDTicketWorklog.ticket_id.in_(db.query(HDTicket.id).filter(*scope))) if scope else q


T = HDTicket
SETS: Dict[str, EntitySet] = {es.name: es for es in (
    EntitySet("Tickets", "Ticket", "Id", (
        Prop("Id", "int", T.id), Prop("Subject", "str", T.subject), Prop("Process", "str", T.process),
        Prop("Status", "str", HDTicketStatus.label_agent), Prop("StatusCategory", "str", T.status_category),
        Prop("Priority", "str", HDTicketPriority.level), Prop("TicketType", "str", HDTicketType.name),
        Prop("Department", "str", HDDepartment.name), Prop("Team", "str", Team.name),
        Prop("AssignedAgent", "str", T.assigned_agent), Prop("RaisedBy", "str", T.raised_by),
        Prop("CustomerId", "int", T.customer_id), Prop("IsMajor", "bool", T.is_major),
        Prop("AgreementStatus", "str", T.agreement_status), Prop("ResponseBy", "dt", T.response_by),
        Prop("FirstRespondedOn", "dt", T.first_responded_on), Prop("ResolutionBy", "dt", T.resolution_by),
        Prop("ResolutionDate", "dt", T.resolution_date), Prop("ResolutionCode", "str", T.resolution_code),
        Prop("FeedbackRating", "num", T.feedback_rating), Prop("CreatedAt", "dt", T.created_at),
        Prop("UpdatedAt", "dt", T.updated_at),
    ), _tickets_base),
    EntitySet("Worklogs", "Worklog", "Id", (
        Prop("Id", "int", HDTicketWorklog.id), Prop("TicketId", "int", HDTicketWorklog.ticket_id),
        Prop("Agent", "str", HDTicketWorklog.agent), Prop("Minutes", "int", HDTicketWorklog.minutes),
        Prop("WorkDate", "date", HDTicketWorklog.work_date), Prop("Billable", "bool", HDTicketWorklog.billable),
        Prop("ContractId", "int", HDTicketWorklog.contract_id), Prop("Note", "str", HDTicketWorklog.note, True),
        Prop("CreatedAt", "dt", HDTicketWorklog.created_at),
    ), _worklog_base),
    EntitySet("SlaOutcomes", "SlaOutcome", "TicketId", (
        Prop("TicketId", "int", T.id), Prop("Sla", "str", HDServiceLevelAgreement.service_level),
        Prop("Priority", "str", HDTicketPriority.level), Prop("AgreementStatus", "str", T.agreement_status),
        Prop("ResponseBy", "dt", T.response_by), Prop("FirstRespondedOn", "dt", T.first_responded_on),
        Prop("ResponseMet", "bool", _met(T.first_responded_on, T.response_by)),
        Prop("ResolutionBy", "dt", T.resolution_by), Prop("ResolutionDate", "dt", T.resolution_date),
        Prop("ResolutionMet", "bool", _met(T.resolution_date, T.resolution_by)),
        Prop("CreatedAt", "dt", T.created_at),
    ), _sla_base),
    EntitySet("Csat", "CsatResponse", "TicketId", (
        Prop("TicketId", "int", T.id), Prop("Rating", "num", T.feedback_rating),
        Prop("Feedback", "str", HDTicketFeedbackOption.label), Prop("Comment", "str", T.feedback_extra, True),
        Prop("AssignedAgent", "str", T.assigned_agent), Prop("Team", "str", Team.name),
        Prop("ResolutionDate", "dt", T.resolution_date), Prop("CreatedAt", "dt", T.created_at),
    ), _csat_base),
)}


# ── $filter parser ──────────────────────────────────────────────────────────

_TOKEN = re.compile(r"""\s*(?:
    (?P<str>'(?:[^']|'')*')
  | (?P<dt>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,7})?)?(?:Z|[+-]\d{2}:\d{2})?)
  | (?P<date>\d{4}-\d{2}-\d{2})
  | (?P<num>-?\d{1,15}(?:\.\d{1,15})?)
  | (?P<word>[A-Za-z_][A-Za-z0-9_]{0,63})
  | (?P<lp>\()
  | (?P<rp>\))
)""", re.X | re.A)   # ASCII: no Unicode digits / letters


def _tokens(text: str) -> List[Tuple[str, str]]:
    text = text.strip()
    out, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise ODataError(f"$filter: unexpected text at position {pos}.")
        out.append((m.lastgroup, m.group(m.lastgroup)))
        pos = m.end()
    return out


def _datetime(text: str) -> datetime:
    try:
        d = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ODataError(f"$filter: {text} is not a valid date and time.")
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def _literal(p: Prop, tok: Tuple[str, str]) -> Any:
    kind, text = tok
    if kind == "word" and text == "null":
        return None
    try:
        if p.kind == "str" and kind == "str":
            v = text[1:-1].replace("''", "'")
            if len(v) > _STR_MAX:
                raise ODataError(f"$filter: text values are limited to {_STR_MAX} characters.")
            return v
        if p.kind == "int" and kind == "num" and "." not in text and abs(int(text)) < 2 ** 31:
            return int(text)
        if p.kind == "num" and kind == "num":
            return float(text)
        if p.kind == "bool" and kind == "word" and text in ("true", "false"):
            return text == "true"
        if p.kind == "dt" and kind == "dt":
            return _datetime(text)
        if p.kind in ("dt", "date") and kind == "date":
            d = date.fromisoformat(text)
            return datetime(d.year, d.month, d.day) if p.kind == "dt" else d
    except ValueError as exc:
        if isinstance(exc, ODataError):
            raise
        raise ODataError(f"$filter: {text} is not a valid value for {p.name}.")
    raise ODataError(f"$filter: {p.name} needs a {_EDM[p.kind]} value, not {text}.")


class _Parser:
    def __init__(self, es: EntitySet, toks: List[Tuple[str, str]]):
        self.es, self.toks, self.i, self.terms = es, toks, 0, 0

    def _next(self, what: str) -> Tuple[str, str]:
        if self.i >= len(self.toks):
            raise ODataError(f"$filter: expected {what} at the end.")
        tok = self.toks[self.i]
        self.i += 1
        return tok

    def _peek(self, kind: str, text: Optional[str] = None) -> bool:
        if self.i >= len(self.toks):
            return False
        k, t = self.toks[self.i]
        return k == kind and (text is None or t == text)

    def parse(self) -> List[Tuple[Prop, str, Any]]:
        out = self._expr(0)
        if self.i < len(self.toks):
            word = self.toks[self.i][1]
            hint = " Only 'and' is supported." if word in ("or", "not") else ""
            raise ODataError(f"$filter: unexpected '{word}'.{hint}")
        return out

    def _expr(self, depth: int) -> List[Tuple[Prop, str, Any]]:
        if depth > _FILTER_MAX_DEPTH:
            raise ODataError("$filter: too many nested parentheses.")
        out = self._term(depth)
        while self._peek("word", "and"):
            self.i += 1
            out += self._term(depth)
        return out

    def _term(self, depth: int) -> List[Tuple[Prop, str, Any]]:
        if self._peek("lp"):
            self.i += 1
            out = self._expr(depth + 1)
            if self._next("')'") != ("rp", ")"):
                raise ODataError("$filter: missing ')'.")
            return out
        self.terms += 1
        if self.terms > _FILTER_MAX_TERMS:
            raise ODataError(f"$filter: at most {_FILTER_MAX_TERMS} comparisons.")
        kind, name = self._next("a property name")
        p = self.es.prop(name) if kind == "word" else None
        if not p:
            raise ODataError(f"$filter: unknown property '{name}' on {self.es.name}.")
        kind, op = self._next("an operator")
        if kind != "word" or op not in _OPS:
            raise ODataError(f"$filter: unsupported operator '{op}' (use {', '.join(_OPS)}).")
        value = _literal(p, self._next("a value"))
        if (value is None or p.kind == "bool") and op not in ("eq", "ne"):
            raise ODataError(f"$filter: {p.name} can only be compared with eq or ne here.")
        return [(p, op, value)]


def parse_filter(es: EntitySet, text: str) -> List[Tuple[Prop, str, Any]]:
    if len(text) > _FILTER_MAX_LEN:
        raise ODataError(f"$filter is limited to {_FILTER_MAX_LEN} characters.")
    toks = _tokens(text)
    if not toks:
        return []
    return _Parser(es, toks).parse()


def _condition(p: Prop, op: str, value: Any):
    if value is None:
        return p.expr.is_(None) if op == "eq" else p.expr.isnot(None)
    return _OPS[op](p.expr, value)


# ── the other query options ─────────────────────────────────────────────────

@dataclass
class FeedQuery:
    select: List[Prop]
    where: List[Tuple[Prop, str, Any]]
    order: List[Tuple[Prop, bool]]      # (prop, descending)
    top: Optional[int]
    skip: int
    count: bool


def _int_option(params, name: str) -> Optional[int]:
    v = params.get(name)
    if v is None:
        return None
    if not re.fullmatch(r"[0-9]{1,9}", v.strip()):
        raise ODataError(f"{name} must be a whole number of 0 or more.")
    return int(v)


def parse_query(es: EntitySet, params) -> FeedQuery:
    for k in params.keys():
        if k.lower() in _UNSUPPORTED:
            raise ODataError(f"{k} is not supported by this feed.")
    fmt = (params.get("$format") or "json").lower()
    if fmt not in ("json", "application/json"):
        raise ODataError("Only $format=json is supported.")
    select: List[Prop] = []
    for name in filter(None, (s.strip() for s in (params.get("$select") or "").split(","))):
        p = es.prop(name)
        if not p:
            raise ODataError(f"$select: unknown property '{name}' on {es.name}.")
        if p not in select:
            select.append(p)
    order: List[Tuple[Prop, bool]] = []
    for item in filter(None, (s.strip() for s in (params.get("$orderby") or "").split(","))):
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]{0,63})(?: +(asc|desc))?", item)
        p = es.prop(m.group(1)) if m else None
        if not p:
            raise ODataError(f"$orderby: '{item}' is not a property of {es.name} (optionally asc or desc).")
        order.append((p, m.group(2) == "desc"))
    count = (params.get("$count") or "false").lower()
    if count not in ("true", "false"):
        raise ODataError("$count must be true or false.")
    skip = _int_option(params, "$skip") or 0
    if skip > SKIP_MAX:
        raise ODataError(f"$skip is limited to {SKIP_MAX}; narrow the rows with $filter instead.")
    return FeedQuery(select=select or list(es.props), where=parse_filter(es, params.get("$filter") or ""),
                     order=order, top=_int_option(params, "$top"), skip=skip, count=count == "true")


def _value(p: Prop, v: Any) -> Any:
    if v is None:
        return None
    if p.kind == "dt":
        return v.strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(v, datetime) else str(v)
    if p.kind == "date":
        return v.isoformat()
    if p.kind == "bool":
        return bool(v)
    if p.kind == "num":
        return float(v)
    return int(v) if p.kind == "int" else v


def run(db: Session, tid: int, es: EntitySet, fq: FeedQuery) -> Tuple[List[dict], bool, Optional[int]]:
    """(rows, more pages, total when $count). Always tenant-scoped by the key's tenant."""
    q = es.base(db, tid).filter(*[_condition(*w) for w in fq.where])
    total = q.order_by(None).count() if fq.count else None
    key = es.prop(es.key)
    order = [p.expr.desc() if desc else p.expr.asc() for p, desc in fq.order]
    if key not in [p for p, _ in fq.order]:
        order.append(key.expr.asc())   # stable pages
    page = PAGE_MAX if fq.top is None else min(fq.top, PAGE_MAX)
    rows = (q.with_entities(*[p.expr.label(p.name) for p in fq.select])
            .order_by(*order).offset(fq.skip).limit(page + 1).all())
    more = len(rows) > page and (fq.top is None or fq.top > page)
    return [{p.name: _value(p, v) for p, v in zip(fq.select, r)} for r in rows[:page]], more, total


_NOT_NULL = ' Nullable="false"'


def metadata_xml(free_text: bool = True) -> str:
    types, sets = [], []
    for es in (s.visible(free_text) for s in SETS.values()):
        props = "".join(f'<Property Name="{p.name}" Type="{_EDM[p.kind]}"{_NOT_NULL if p.name == es.key else ""}/>'
                        for p in es.props)
        types.append(f'<EntityType Name="{es.type_name}"><Key><PropertyRef Name="{es.key}"/></Key>{props}</EntityType>')
        sets.append(f'<EntitySet Name="{es.name}" EntityType="{NAMESPACE}.{es.type_name}"/>')
    return ('<?xml version="1.0" encoding="utf-8"?>'
            '<edmx:Edmx Version="4.0" xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx"><edmx:DataServices>'
            f'<Schema Namespace="{NAMESPACE}" xmlns="http://docs.oasis-open.org/odata/ns/edm">{"".join(types)}'
            f'<EntityContainer Name="HelpDesk">{"".join(sets)}</EntityContainer>'
            '</Schema></edmx:DataServices></edmx:Edmx>')


# ── HTTP ────────────────────────────────────────────────────────────────────

_TENANT = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")


def _active_slug(slug: str) -> Optional[str]:
    from grc.db import MasterSession
    from grc.middleware.subdomain import _lookup_tenant

    m = MasterSession()
    try:
        t = _lookup_tenant(m, subdomain=None, slug=slug)
        return t.slug if t else None
    finally:
        m.close()


async def feed_db(request: Request, tenant: str):
    """The path tenant's DB (the middleware's header / subdomain resolution is not used:
    Power BI sends neither)."""
    from starlette.concurrency import run_in_threadpool

    from grc.db import open_tenant_session, release_after_endpoint

    slug = await run_in_threadpool(_active_slug, tenant) if _TENANT.fullmatch(tenant) else None
    if not slug:
        raise _unauthorized()  # the same answer as a bad key: a caller can't probe which tenants exist
    db = open_tenant_session(slug)
    release_after_endpoint(request, db)
    try:
        yield db
    finally:
        db.close()


def _raw_key(request: Request) -> Optional[str]:
    if request.headers.get("x-api-key"):
        return request.headers["x-api-key"]
    auth = request.headers.get("authorization") or ""
    if auth[:6].lower() != "basic ":
        return None
    try:
        return base64.b64decode(auth[6:].strip(), validate=True).decode("utf-8").partition(":")[2] or None
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def _unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="Missing, invalid or revoked reporting API key.",
                         headers={"WWW-Authenticate": 'Basic realm="CAIVA Help Desk OData"'})


def _auth(request: Request, db: Session):
    from .router import _rate   # lazy: router.py includes this router

    key = service.authenticate(db, _raw_key(request), SCOPE, service.client_ip(request))
    if not key:
        raise _unauthorized()
    _rate(key.id)
    # Help Desk "restrict tickets to own team": a feed key sees what its creator may see
    from grc.modules.helpdesk_native import team_scope  # lazy: helpdesk_native imports the world
    team_scope.bind(db, team_scope.for_email(db, key.tenant_id, key.created_by))
    return key


def _free_text(key) -> bool:
    return service.REPORTING_TEXT in (key.scopes or [])


def _root(tenant: str) -> Optional[str]:
    """The public service root from config (the Next.js /api proxy the admin copies the feed URL
    from), or None: links are then relative. Host / X-Forwarded-Host are never trusted."""
    portal = (os.environ.get("HELPDESK_PORTAL_URL") or "").strip().rstrip("/")
    return f"{portal}/api/itsm-integrations/odata/{tenant}" if portal.startswith(("https://", "http://")) else None


def _json(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"OData-Version": "4.0"},
                        media_type="application/json;odata.metadata=minimal")


def _error(status: int, code: str, message: str) -> JSONResponse:
    return _json({"error": {"code": code, "message": message}}, status)


@router.get("/{tenant}")
def service_document(tenant: str, request: Request, db: Session = Depends(feed_db)):
    _auth(request, db)
    root = _root(tenant)
    # relative: against the request URL .../odata/{tenant} and then the context URL, both land in .../odata/{tenant}/
    return _json({"@odata.context": f"{root}/$metadata" if root else f"{tenant}/$metadata",
                  "value": [{"name": n, "kind": "EntitySet", "url": f"{root}/{n}" if root else n} for n in SETS]})


@router.get("/{tenant}/$metadata")
def metadata(tenant: str, request: Request, db: Session = Depends(feed_db)):
    key = _auth(request, db)
    return Response(metadata_xml(_free_text(key)), media_type="application/xml", headers={"OData-Version": "4.0"})


@router.get("/{tenant}/{entity_set}")
def entity_set(tenant: str, entity_set: str, request: Request, db: Session = Depends(feed_db)):
    key = _auth(request, db)
    es = SETS.get(entity_set)
    if not es:
        return _error(404, "NotFound", f"No entity set '{entity_set}'. Use one of {', '.join(SETS)}.")
    es = es.visible(_free_text(key))  # no free text: those fields can't be selected, filtered or sorted on
    try:
        fq = parse_query(es, request.query_params)
    except ODataError as exc:
        return _error(400, "BadRequest", str(exc))
    rows, more, total = run(db, key.tenant_id, es, fq)
    root = _root(tenant)
    sel = f"({','.join(p.name for p in fq.select)})" if request.query_params.get("$select") else ""
    out: Dict[str, Any] = {"@odata.context": f"{root + '/' if root else ''}$metadata#{es.name}{sel}"}
    if total is not None:
        out["@odata.count"] = total
    out["value"] = rows
    if more:
        nxt = dict(request.query_params)
        nxt["$skip"] = str(fq.skip + len(rows))
        if fq.top is not None:
            nxt["$top"] = str(fq.top - len(rows))
        out["@odata.nextLink"] = f"{root + '/' if root else ''}{es.name}?{urlencode(nxt, quote_via=quote, safe='$')}"
    return _json(out)
