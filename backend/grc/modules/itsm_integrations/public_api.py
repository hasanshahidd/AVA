"""Help Desk REST API v1 (r18-api): a FastAPI sub-app mounted at /helpdesk/v1 (the public URL is
/api/helpdesk/v1 through the web proxy), with its own OpenAPI document and JSON error shape.

Plumbing (auth, errors, idempotency, pagination) is api_core.py. Auth: an API key (service.create_key) in X-API-Key, plus X-Tenant-Slug unless the tenant host is used.
Each REST key acts as a service user: a call needs the key's scope AND that user's Help Desk permission
(service.API_OBJECTS), restricted-team scoping applies to that user, and every write runs through the
same route function the agent console calls, so status gates (resolution code, transitions, approvals,
change freezes, SLA) and the module's own audit rows still apply. Every write is also audited as
api.<action> with the key name and caller IP. POSTs honour Idempotency-Key; each key is rate limited
(router._rate, per process). Lists are cursor-paginated: {"data": [...], "next_cursor": ..., "has_more": ...}.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional, Tuple

from fastapi import Depends, FastAPI, Header, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_

from grc.models import HDArticle, HDTicketPriority, HDTicketStatus
from grc.models._60_helpdesk_native_models import HDTicket
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem
from grc.modules.helpdesk_native import (
    approvals, change as ch, cmdb_admin, contacts, kb, portal, problem as pr, relations, team_scope, tickets,
)
from grc.modules.helpdesk_native import router as hd
from grc.modules.helpdesk_native.attachments import article_attachments
from grc.modules.helpdesk_native.common import iso, ticket_row
from grc.modules.helpdesk_native.kb_ai import summary as kb_summary
from grc.modules.helpdesk_native.kb_visibility import is_public, public_only
from grc.routers.auth_router import require_tenant_permission

from . import dispatch, service
from .api_core import (
    ApiError, Ctx, Cursor, Limit, _dec, _enc, audit, idempotent, install_errors, listing, need, page, soft, when,
)

DOC = """The CAIVA Help Desk REST API: tickets of every process (incidents, service requests, problems,
changes), their comments and notes, change and problem actions, knowledge articles, CMDB items, the service
catalogue and a people lookup.

## Authentication
Create a key in **Help Desk → Integrations → API keys** and send it in the `X-API-Key` header. Also send
`X-Tenant-Slug` (your workspace ID) unless you call your workspace's own address. A key is shown once and
stored only as a hash. It can expire, be limited to IP addresses or ranges, and be revoked at any time.

Each key **acts as a service user**. A call needs the key's scope *and* that user's Help Desk permission,
the user's team restrictions apply, and the audit log records the user and the key name.

## Scopes
`tickets:read`, `tickets:write` (all processes), `comments:read`, `comments:write`, `changes:read`,
`changes:write`, `problems:read`, `problems:write`, `kb:write`, `cmdb:read`, `cmdb:write`, `catalogue:read`,
`users:read`. Any live key reads published knowledge articles; `kb:write` adds drafts and editing.

## Business rules still apply
Writes go through the same checks as the agent console. A ticket is resolved only with
`POST /tickets/{id}/resolve` (a resolution code and notes); setting a resolving status another way answers
409. Status moves follow your workflow, changes follow their approval lifecycle (a raiser can't approve
their own change; freezes block scheduling), and a published article needs content.

## Pagination
List endpoints return `{"data": [...], "next_cursor": "...", "has_more": true}`. Pass `cursor` to get the next
page and `limit` (1-100, default 25) to size it. `sort` takes a field, with `-` for descending
(e.g. `-modified`). Keep the same filters and sort while you page.

## Errors
Every error is `{"error": {"code": "...", "message": "...", "status": 409}}`. Codes: `bad_request`,
`unauthorized` (missing, wrong, revoked or expired key), `forbidden` (scope, IP address, or the service user's
permission), `not_found`, `conflict` (a business rule refused the change), `validation_error` (with
`details`), `rate_limited`, `idempotency_key_reused`, `idempotency_in_progress`.

## Rate limits
120 requests a minute per key. Over the limit you get 429 with `Retry-After` (seconds). The limit is counted
by each API server process, so the effective ceiling is higher when several run.

## Idempotency
Send `Idempotency-Key: <unique value>` on a POST. Retrying with the same key and body within 24 hours replays
the first answer (with `Idempotent-Replayed: true`) instead of doing it twice. The same key with a different
body answers 422.

## Webhooks
Help Desk → Integrations → Webhooks sends events as a signed JSON POST:
`{"event": "ticket_created", "sent_at": "...Z", "ticket": {...}}` with headers `X-CAIVA-Event` and
`X-CAIVA-Signature: sha256=<hex>`, the HMAC-SHA256 of the raw body with the webhook's signing secret. Check it
with a constant-time compare before trusting the body. Events: ticket_created, ticket_updated,
ticket_assigned, status_changed, ticket_resolved, reply_added, sla_breached, change_approved,
problem_known_error, major_incident_declared, major_incident_updated. Each is sent once, in the background,
with a 5-second timeout.

```python
import hashlib, hmac
expected = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
trusted = hmac.compare_digest(expected, headers["X-CAIVA-Signature"])
```

## Examples
List open incidents, newest change first:
```bash
curl -H "X-API-Key: $KEY" -H "X-Tenant-Slug: $TENANT"   "https://<your CAIVA address>/api/helpdesk/v1/tickets?process=incident&status_category=Open&sort=-modified&limit=50"
```
Raise an incident once, even if the call is retried:
```bash
curl -X POST -H "X-API-Key: $KEY" -H "X-Tenant-Slug: $TENANT" -H "Content-Type: application/json"   -H "Idempotency-Key: core-banking-alert-4711"   -d '{"subject": "Card switch time-outs", "process": "incident", "impact": "high", "urgency": "high",
       "raised_by": "ops@yourbank.com"}'   "https://<your CAIVA address>/api/helpdesk/v1/tickets"
```
Resolve it with a code and notes:
```bash
curl -X POST -H "X-API-Key: $KEY" -H "X-Tenant-Slug: $TENANT" -H "Content-Type: application/json"   -d '{"resolution_code": "Solved (permanently)", "notes": "Restarted the card switch."}'   "https://<your CAIVA address>/api/helpdesk/v1/tickets/123/resolve"
```
"""

api = FastAPI(title="CAIVA Help Desk API", version="1.0.0", description=DOC, docs_url=None, redoc_url=None,
              openapi_url=None, servers=[{"url": "/api/helpdesk/v1"}])
install_errors(api)


# ── tickets ─────────────────────────────────────────────────────────────────

_TICKET_SORT = {"id": HDTicket.id, "created": HDTicket.created_at, "modified": HDTicket.updated_at}


def _ticket(ctx: Ctx, tid_: int, process: Optional[str] = None) -> HDTicket:
    """A ticket this key's service user may see (404 otherwise, never 403: no probing)."""
    t = tickets._get_ticket(ctx.db, ctx.tid, str(tid_))
    if t is None or not team_scope.can_see(ctx.db, t) or (process and (t.process or "incident") != process):
        raise ApiError(404, f"No {process.replace('_', ' ') if process else 'ticket'} {tid_}.")
    return t


def _ticket_row(t: HDTicket) -> dict:
    row = {"id": t.id, **ticket_row(t), **tickets._process_fields(t)}
    for k in ("name", "cve_id"):
        row.pop(k, None)
    return row


def _ticket_out(ctx: Ctx, tid_: int) -> dict:
    d = tickets.get_detail(ctx.db, ctx.tid, str(tid_))["ticket"] or {}
    d = {"id": int(tid_), **d}
    for k in ("name", "creation", "severity", "cve_id", "finding_id"):
        d.pop(k, None)
    return d


@api.get("/tickets", tags=["Tickets"], summary="List tickets")
def list_tickets(process: Optional[Literal["incident", "service_request", "problem", "change", "question"]] = None,
                 status: Optional[str] = Query(None, max_length=140, description="Status label, e.g. In Progress."),
                 status_category: Optional[Literal["Open", "Paused", "Resolved"]] = None,
                 priority: Optional[str] = Query(None, max_length=140, description="e.g. P2 – High."),
                 team_id: Optional[int] = None,
                 assigned_to: Optional[str] = Query(None, max_length=255, description="Agent email."),
                 raised_by: Optional[str] = Query(None, max_length=255, description="Requester email."),
                 created_after: Optional[str] = None, updated_after: Optional[str] = None,
                 q: Optional[str] = Query(None, max_length=200, description="Words in the subject."),
                 sort: str = Query("-modified", description="id, created or modified; '-' for descending."),
                 limit: int = Limit, cursor: Optional[str] = Cursor, ctx: Ctx = Depends(need("tickets:read"))):
    db = ctx.db
    qy = db.query(HDTicket).filter(HDTicket.tenant_id == ctx.tid, *team_scope.where(db))
    if process:
        qy = qy.filter(or_(HDTicket.process == process, HDTicket.process.is_(None)) if process == "incident"
                       else HDTicket.process == process)
    if status:
        qy = qy.filter(HDTicket.status_id.in_(db.query(HDTicketStatus.id).filter(
            HDTicketStatus.tenant_id == ctx.tid, HDTicketStatus.label_agent == status)))
    if status_category:
        qy = qy.filter(HDTicket.status_category == status_category)
    if priority:
        qy = qy.filter(HDTicket.priority_id.in_(db.query(HDTicketPriority.id).filter(
            HDTicketPriority.tenant_id == ctx.tid, HDTicketPriority.name == priority)))
    if team_id:
        qy = qy.filter(HDTicket.agent_group_id == team_id)
    if assigned_to:
        qy = qy.filter(func.lower(HDTicket.assigned_agent) == assigned_to.strip().lower())
    if raised_by:
        qy = qy.filter(func.lower(HDTicket.raised_by) == raised_by.strip().lower())
    if created_after:
        qy = qy.filter(HDTicket.created_at > when(created_after, "created_after"))
    if updated_after:
        qy = qy.filter(HDTicket.updated_at > when(updated_after, "updated_after"))
    if q:
        qy = qy.filter(HDTicket.subject.ilike(f"%{q.strip()}%"))
    rows, nxt = page(qy, HDTicket, sort, cursor, limit, _TICKET_SORT)
    return listing([_ticket_row(t) for t in rows], nxt)


@api.get("/tickets/{ticket_id}", tags=["Tickets"], summary="Get a ticket")
def get_ticket(ticket_id: int, ctx: Ctx = Depends(need("tickets:read"))):
    _ticket(ctx, ticket_id)
    return _ticket_out(ctx, ticket_id)


@api.post("/tickets", tags=["Tickets"], summary="Create a ticket (any process)", status_code=201)
def create_ticket(body: hd.TicketCreate, ctx: Ctx = Depends(need("tickets:write"))):

    def run():
        res = soft(hd.create_ticket(body=body, db=ctx.db, current_user=ctx.user, _=True))
        new_id = int(res["name"])
        audit(ctx, "ticket.create", "ticket", new_id, process=body.process or "incident")
        return 201, _ticket_out(ctx, new_id)
    return idempotent(ctx, body.model_dump(mode="json"), run)


@api.patch("/tickets/{ticket_id}", tags=["Tickets"], summary="Update a ticket",
           description="Priority, type, status (by label), team (agent_group, by name), CI, department, customer, "
                       "contact. A resolving status answers 409: resolve with POST /tickets/{id}/resolve.")
def update_ticket(ticket_id: int, body: hd.TicketUpdate, ctx: Ctx = Depends(need("tickets:write"))):
    _ticket(ctx, ticket_id)
    soft(hd.update_ticket(name=str(ticket_id), body=body, db=ctx.db, current_user=ctx.user, _=True))
    audit(ctx, "ticket.update", "ticket", ticket_id, fields=sorted(body.model_fields_set))
    return _ticket_out(ctx, ticket_id)


class ResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolution_code: str = Field(..., max_length=60, description="One of the codes from GET /meta.")
    notes: str = Field(..., min_length=1, max_length=100_000, description="Resolution notes (text or HTML).")
    notify_requester: bool = False


@api.post("/tickets/{ticket_id}/resolve", tags=["Tickets"], summary="Resolve a ticket")
def resolve_ticket(ticket_id: int, body: ResolveIn, ctx: Ctx = Depends(need("tickets:write"))):
    _ticket(ctx, ticket_id)

    def run():
        soft(hd.resolve_ticket(name=str(ticket_id), body=hd.ResolveBody(**body.model_dump()), db=ctx.db,
                                current_user=ctx.user, _=True))
        audit(ctx, "ticket.resolve", "ticket", ticket_id, resolution_code=body.resolution_code)
        return 200, _ticket_out(ctx, ticket_id)
    return idempotent(ctx, body.model_dump(), run)


class AssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent: Optional[str] = Field(None, max_length=255, description="Agent email; null unassigns.")
    team: Optional[str] = Field(None, max_length=140, description="Team name.")


@api.post("/tickets/{ticket_id}/assign", tags=["Tickets"], summary="Assign a ticket",
          description="Needs tickets:write and the service user's helpdesk:tickets:assign permission.")
def assign_ticket(ticket_id: int, body: AssignIn, ctx: Ctx = Depends(need("tickets:write"))):
    _ticket(ctx, ticket_id)
    if not service.user_may(ctx.db, ctx.user, "helpdesk:tickets:assign"):
        raise ApiError(403, "The key's service user can't assign tickets (helpdesk:tickets:assign).")

    def run():
        hd.assign_ticket(name=str(ticket_id), body=hd.AssignBody(**body.model_dump(exclude_unset=True)),
                         db=ctx.db, current_user=ctx.user, _=True)
        audit(ctx, "ticket.assign", "ticket", ticket_id, agent=body.agent, team=body.team)
        return 200, _ticket_out(ctx, ticket_id)
    return idempotent(ctx, body.model_dump(exclude_unset=True), run)


@api.get("/meta", tags=["Tickets"], summary="Statuses, priorities, types and resolution codes")
def meta(ctx: Ctx = Depends(need("tickets:read"))):
    return {**tickets.meta(ctx.db, ctx.tid), "resolution_codes": list(tickets.RESOLUTION_CODES)}


# ── comments and notes ──────────────────────────────────────────────────────

_KIND = {"sent": "reply", "received": "received", "comment": "note"}


@api.get("/tickets/{ticket_id}/comments", tags=["Comments"], summary="List replies and internal notes",
         description="Oldest first, all on one page.")
def list_comments(ticket_id: int, ctx: Ctx = Depends(need("comments:read"))):
    t = _ticket(ctx, ticket_id)
    rows = [{"id": c["id"], "kind": _KIND[c["type"]], "author": c["sender"], "content": c["content"],
             "created": c["date"]} for c in tickets._conversation(ctx.db, ctx.tid, t) if c["type"] in _KIND]
    return listing(rows, None)


class CommentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(..., min_length=1, max_length=100_000, description="Text or HTML (sanitised).")
    internal: bool = Field(False, description="true = internal note (agents only); false = reply to the requester.")


@api.post("/tickets/{ticket_id}/comments", tags=["Comments"], summary="Add a reply or an internal note",
          status_code=201)
def add_comment(ticket_id: int, body: CommentIn, ctx: Ctx = Depends(need("comments:write"))):
    _ticket(ctx, ticket_id)

    def run():
        soft(hd.reply_ticket(name=str(ticket_id), body=hd.ReplyBody(content=body.content, internal=body.internal),
                              db=ctx.db, current_user=ctx.user, _=True))
        audit(ctx, "ticket.note" if body.internal else "ticket.reply", "ticket", ticket_id)
        return 201, {"ok": True, "ticket_id": ticket_id, "internal": body.internal}
    return idempotent(ctx, body.model_dump(), run)


# ── changes and problems (tickets with process change / problem) ────────────

ChangeAction = Literal["submit", "approve", "reject", "schedule", "start", "review", "complete", "cancel"]


class ChangeActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: Optional[str] = Field(None, max_length=2000, description="approve / reject / complete.")
    reason: Optional[str] = Field(None, max_length=2000, description="cancel.")
    planned_start: Optional[datetime] = Field(None, description="schedule.")
    planned_end: Optional[datetime] = Field(None, description="schedule.")


def _change_out(ctx: Ctx, cid: int) -> dict:
    return {**_ticket_out(ctx, cid), "approval": approvals.approval_detail(ctx.db, ctx.tid, cid)}


@api.get("/changes/{change_id}", tags=["Changes"], summary="Get a change with its approval")
def get_change(change_id: int, ctx: Ctx = Depends(need("changes:read"))):
    _ticket(ctx, change_id, "change")
    return _change_out(ctx, change_id)


@api.post("/changes/{change_id}/{action}", tags=["Changes"], summary="Move a change through its lifecycle",
          description="submit → approve / reject → schedule → start → review → complete, or cancel. Approve and "
                      "reject cast the service user's vote (CAB quorum and segregation of duties apply).")
def change_action(change_id: int, action: ChangeAction, body: Optional[ChangeActionIn] = None,
                  ctx: Ctx = Depends(need("changes:write"))):
    body = body or ChangeActionIn()
    _ticket(ctx, change_id, "change")
    kw = dict(cid=change_id, db=ctx.db, current_user=ctx.user, _=True)
    calls = {
        "submit": lambda: ch.submit_change(**kw),
        "approve": lambda: ch.approve_change(body=ch.VoteBody(comment=body.comment), **kw),
        "reject": lambda: ch.reject_change(body=ch.VoteBody(comment=body.comment), **kw),
        "schedule": lambda: ch.schedule_change(body=ch.ScheduleBody(planned_start=body.planned_start,
                                                                    planned_end=body.planned_end), **kw),
        "start": lambda: ch.start_change(**kw),
        "review": lambda: ch.review_change(**kw),
        "complete": lambda: ch.complete_change(body=ch.CompleteBody(comment=body.comment), **kw),
        "cancel": lambda: ch.cancel_change(body=ch.CancelBody(reason=body.reason), **kw),
    }

    def run():
        soft(calls[action]())
        audit(ctx, f"change.{action}", "change", change_id)
        return 200, _change_out(ctx, change_id)
    return idempotent(ctx, {"action": action, **body.model_dump(mode="json")}, run)


@api.patch("/changes/{change_id}", tags=["Changes"], summary="Edit a change's plans and window")
def update_change(change_id: int, body: ch.PlanBody, ctx: Ctx = Depends(need("changes:write"))):
    _ticket(ctx, change_id, "change")
    soft(ch.update_change_plan(cid=change_id, body=body, db=ctx.db, current_user=ctx.user, _=True))
    audit(ctx, "change.update", "change", change_id, fields=sorted(body.model_fields_set))
    return _change_out(ctx, change_id)


def _problem_out(ctx: Ctx, pid: int) -> dict:
    return {**_ticket_out(ctx, pid), **relations.related_block(ctx.db, ctx.tid, _ticket(ctx, pid, "problem"))}


@api.get("/problems/{problem_id}", tags=["Problems"], summary="Get a problem with its linked records")
def get_problem(problem_id: int, ctx: Ctx = Depends(need("problems:read"))):
    _ticket(ctx, problem_id, "problem")
    return _problem_out(ctx, problem_id)


@api.patch("/problems/{problem_id}", tags=["Problems"], summary="Edit root cause, workaround, symptom, impact")
def update_problem(problem_id: int, body: pr.ProblemUpdate, ctx: Ctx = Depends(need("problems:write"))):
    _ticket(ctx, problem_id, "problem")
    soft(pr.update_problem(pid=problem_id, body=body, db=ctx.db, current_user=ctx.user, _=True))
    audit(ctx, "problem.update", "problem", problem_id, fields=sorted(body.model_fields_set))
    return _problem_out(ctx, problem_id)


class KnownErrorIn(BaseModel):
    known_error: bool


@api.post("/problems/{problem_id}/known-error", tags=["Problems"], summary="Mark or clear a known error")
def set_known_error(problem_id: int, body: KnownErrorIn, ctx: Ctx = Depends(need("problems:write"))):
    _ticket(ctx, problem_id, "problem")

    def run():
        soft(pr.set_known_error(pid=problem_id, body=pr.KnownError(known_error=body.known_error), db=ctx.db,
                                 current_user=ctx.user, _=True))
        audit(ctx, "problem.known_error", "problem", problem_id, known_error=body.known_error)
        return 200, _problem_out(ctx, problem_id)
    return idempotent(ctx, body.model_dump(), run)


class IncidentLinkIn(BaseModel):
    incident_id: int


@api.post("/problems/{problem_id}/incidents", tags=["Problems"], summary="Link an incident to a problem")
def link_incident(problem_id: int, body: IncidentLinkIn, ctx: Ctx = Depends(need("problems:write"))):
    _ticket(ctx, problem_id, "problem")
    _ticket(ctx, body.incident_id, "incident")

    def run():
        soft(pr.link_incident(pid=problem_id, body=pr.IncidentLink(incident_id=body.incident_id), db=ctx.db,
                               current_user=ctx.user, _=True))
        audit(ctx, "problem.link_incident", "problem", problem_id, incident_id=body.incident_id)
        return 200, _problem_out(ctx, problem_id)
    return idempotent(ctx, body.model_dump(), run)


# ── knowledge base ──────────────────────────────────────────────────────────

_KB_SORT = {"id": HDArticle.id, "created": HDArticle.created_at, "modified": HDArticle.updated_at}


def _kb_reader(ctx: Ctx) -> Tuple[bool, bool]:
    """(sees internal articles, sees drafts): agents read agents-only articles; kb:write keys read everything."""
    author = ctx.has("kb:write")
    return author or kb._is_agent(ctx.db, ctx.tid, ctx.actor), author


def _article_row(a: HDArticle) -> dict:
    return {"id": a.id, "title": a.title, "status": a.status, "category_id": a.category_id,
            "category": a.category.category_name if a.category else None, "author": a.author,
            "visibility": "public" if is_public(a) else "internal", "summary": kb_summary(a.content),
            "published_on": iso(a.published_on), "created": iso(a.created_at), "modified": iso(a.updated_at)}


@api.get("/kb/articles", tags=["Knowledge base"], summary="List knowledge articles",
         description="Any live key: published articles (agents-only ones when the service user is an agent). "
                     "With kb:write, also drafts and archived articles (status filter).")
def list_articles(status: Optional[Literal["Draft", "Published", "Archived"]] = None,
                  category_id: Optional[int] = None,
                  q: Optional[str] = Query(None, max_length=200, description="Words in the title."),
                  updated_after: Optional[str] = None,
                  sort: str = Query("-modified", description="id, created or modified; '-' for descending."),
                  limit: int = Limit, cursor: Optional[str] = Cursor, ctx: Ctx = Depends(need(None))):
    internal, drafts = _kb_reader(ctx)
    qy = ctx.db.query(HDArticle).filter(HDArticle.tenant_id == ctx.tid)
    if not drafts:
        if status and status != "Published":
            raise ApiError(403, "Only a key with kb:write reads drafts and archived articles.", "insufficient_scope")
        status = "Published"
    if status:
        qy = qy.filter(HDArticle.status == status)
    if not internal:
        qy = qy.filter(public_only())
    if category_id:
        qy = qy.filter(HDArticle.category_id == category_id)
    if q:
        qy = qy.filter(HDArticle.title.ilike(f"%{q.strip()}%"))
    if updated_after:
        qy = qy.filter(HDArticle.updated_at > when(updated_after, "updated_after"))
    rows, nxt = page(qy, HDArticle, sort, cursor, limit, _KB_SORT)
    return listing([_article_row(a) for a in rows], nxt)


def _article(ctx: Ctx, article_id: int) -> dict:
    internal, drafts = _kb_reader(ctx)
    a = kb._get_article(ctx.db, ctx.tid, str(article_id))
    if a is None or (a.status != "Published" and not drafts) or (a.visibility == "internal" and not internal):
        raise ApiError(404, f"No article {article_id}.")
    return {**_article_row(a), "content": a.content, "attachments": article_attachments(ctx.db, ctx.tid, a.id)}


@api.get("/kb/articles/{article_id}", tags=["Knowledge base"], summary="Get a knowledge article")
def get_article(article_id: int, ctx: Ctx = Depends(need(None))):
    return _article(ctx, article_id)


class ArticleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Optional[str] = Field(None, max_length=255)
    content: Optional[str] = Field(None, max_length=500_000, description="HTML (sanitised).")
    status: Optional[Literal["Draft", "Published", "Archived"]] = Field(
        None, description="Published needs content; Archived takes the article out of its category.")
    category_id: Optional[int] = None
    visibility: Optional[Literal["public", "internal"]] = Field(None, description="internal = agents only.")


@api.post("/kb/articles", tags=["Knowledge base"], summary="Create a knowledge article", status_code=201)
def create_article(body: ArticleIn, ctx: Ctx = Depends(need("kb:write"))):

    def run():
        res = kb.r_create_article(body=kb.ArticleBody(**body.model_dump(exclude_unset=True)), db=ctx.db,
                                  user=ctx.user, _=True)
        aid = int(res["article"])
        audit(ctx, "kb.create", "article", aid, status=body.status or "Draft")
        return 201, _article(ctx, aid)
    return idempotent(ctx, body.model_dump(), run)


@api.patch("/kb/articles/{article_id}", tags=["Knowledge base"], summary="Edit, publish or archive an article")
def update_article(article_id: int, body: ArticleIn, ctx: Ctx = Depends(need("kb:write"))):
    _article(ctx, article_id)
    kb.r_update_article(name=str(article_id), body=kb.ArticleBody(**body.model_dump(exclude_unset=True)),
                        db=ctx.db, user=ctx.user, _=True)
    audit(ctx, "kb.update", "article", article_id, fields=sorted(body.model_fields_set), status=body.status)
    return _article(ctx, article_id)


# ── CMDB ────────────────────────────────────────────────────────────────────

_CI_SORT = {"id": HDConfigurationItem.id, "created": HDConfigurationItem.created_at,
            "modified": HDConfigurationItem.updated_at}


def _ci(ctx: Ctx, ci_id: int) -> dict:
    row = ctx.db.query(HDConfigurationItem).filter(HDConfigurationItem.tenant_id == ctx.tid,
                                                   HDConfigurationItem.id == ci_id).first()
    if row is None:
        raise ApiError(404, f"No configuration item {ci_id}.")
    return cmdb_admin._ci_row(row)


@api.get("/cmdb/cis", tags=["CMDB"], summary="List configuration items")
def list_cis(ci_type_id: Optional[int] = None, business_service_id: Optional[int] = None,
             status: Optional[str] = Query(None, max_length=40, description="e.g. in_use, retired."),
             q: Optional[str] = Query(None, max_length=200, description="Words in the name or code."),
             sort: str = Query("id", description="id, created or modified; '-' for descending."),
             limit: int = Limit, cursor: Optional[str] = Cursor, ctx: Ctx = Depends(need("cmdb:read"))):
    M = HDConfigurationItem
    qy = ctx.db.query(M).filter(M.tenant_id == ctx.tid)
    if ci_type_id:
        qy = qy.filter(M.ci_type_id == ci_type_id)
    if business_service_id:
        qy = qy.filter(M.business_service_id == business_service_id)
    if status:
        qy = qy.filter(M.status == status)
    if q:
        like = f"%{q.strip()}%"
        qy = qy.filter(or_(M.name.ilike(like), M.code.ilike(like)))
    rows, nxt = page(qy, M, sort, cursor, limit, _CI_SORT)
    return listing([cmdb_admin._ci_row(c) for c in rows], nxt)


@api.get("/cmdb/cis/{ci_id}", tags=["CMDB"], summary="Get a configuration item")
def get_ci(ci_id: int, ctx: Ctx = Depends(need("cmdb:read"))):
    return _ci(ctx, ci_id)


@api.post("/cmdb/cis", tags=["CMDB"], summary="Create a configuration item", status_code=201)
def create_ci(body: cmdb_admin.CICreate, ctx: Ctx = Depends(need("cmdb:write"))):

    def run():
        res = cmdb_admin.create_ci(body=body, db=ctx.db, user=ctx.user, _=True)
        audit(ctx, "ci.create", "ci", res["id"], code=body.code)
        return 201, _ci(ctx, res["id"])
    return idempotent(ctx, body.model_dump(mode="json"), run)


@api.patch("/cmdb/cis/{ci_id}", tags=["CMDB"], summary="Update a configuration item",
           description="Fields owned by the asset inventory can't be changed on an inventory-managed item (409).")
def update_ci(ci_id: int, body: cmdb_admin.CIUpdate, ctx: Ctx = Depends(need("cmdb:write"))):
    _ci(ctx, ci_id)
    cmdb_admin.update_ci(ci_id=ci_id, body=body, db=ctx.db, user=ctx.user, _=True)
    audit(ctx, "ci.update", "ci", ci_id, fields=sorted(body.model_fields_set))
    return _ci(ctx, ci_id)


# ── catalogue and people ────────────────────────────────────────────────────

@api.get("/catalogue/items", tags=["Service catalogue"], summary="List requestable catalogue items")
def list_catalogue(category_id: Optional[int] = None,
                   q: Optional[str] = Query(None, max_length=200, description="Words in the name."),
                   limit: int = Limit, cursor: Optional[str] = Cursor, ctx: Ctx = Depends(need("catalogue:read"))):
    items = sorted(portal.catalogue(ctx.db, ctx.tid)["requests"], key=lambda r: r["id"])  # small: sign-off reused
    if category_id:
        items = [r for r in items if r["category_id"] == category_id]
    if q:
        items = [r for r in items if q.strip().lower() in (r["name"] or "").lower()]
    if cursor:
        _, after = _dec(cursor, "id")
        items = [r for r in items if r["id"] > after]
    more = len(items) > limit
    items = items[:limit]
    return listing(items, _enc("id", items[-1]["id"], items[-1]["id"]) if more else None)


@api.get("/users", tags=["People"], summary="Look up requesters and agents",
         description="Active sign-ins and contacts matching a name or email; at most 20, one page.")
def lookup_users(q: str = Query(..., min_length=2, max_length=100), ctx: Ctx = Depends(need("users:read"))):
    return listing(contacts.search_requesters(ctx.db, ctx.tid, q), None)


# ── the OpenAPI document and webhook descriptions ───────────────────────────

class WebhookTicket(BaseModel):
    id: int
    subject: Optional[str] = None
    process: Optional[str] = None
    status: Optional[str] = Field(None, description="Open, Paused or Resolved.")
    priority: Optional[str] = None
    assigned_agent: Optional[str] = None
    team_id: Optional[int] = None
    sla: Optional[str] = None
    url: Optional[str] = None


class WebhookEvent(BaseModel):
    event: str
    sent_at: str
    ticket: WebhookTicket


def _webhook_doc(body: WebhookEvent, x_caiva_event: str = Header(..., alias="X-CAIVA-Event"),
                 x_caiva_signature: str = Header(..., alias="X-CAIVA-Signature",
                                                 description="sha256=<HMAC-SHA256 of the raw body, hex>")):
    """Documentation only: CAIVA calls your endpoint."""


for _ev in dispatch.EVENTS:
    api.webhooks.add_api_route(_ev, _webhook_doc, methods=["POST"], summary=dispatch._TITLE.get(_ev, _ev),
                               operation_id=f"webhook_{_ev}")


@api.get("/openapi.json", include_in_schema=False,
         dependencies=[Depends(require_tenant_permission("helpdesk:settings:manage"))])
def openapi_document():
    """The API description, for the API reference page and to import into Postman or a client generator.
    Each operation carries x-scope: the key scope it needs."""
    doc = api.openapi()
    for r in api.routes:
        for d in getattr(getattr(r, "dependant", None), "dependencies", []):
            scope = getattr(d.call, "api_scope", None)
            if scope and r.path in doc["paths"]:
                for m in r.methods:
                    doc["paths"][r.path][m.lower()]["x-scope"] = scope
    return doc
