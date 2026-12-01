"""Native Help Desk router — the full `/helpdesk/*` surface from
`docs/HELPDESK_API_CONTRACT.md`, served from AVA's own DB instead of the Frappe
proxy.

The ticket core (list/detail/meta/create/status/reply/update/assign) lives here;
every other section is a sibling module wired in at the bottom of this file.
`grc/main.py` mounts `helpdesk_native_router`.

Contract invariants honoured: 200 + empty shapes on "empty" (never 4xx, §E);
mutating POSTs return {"ok": true}; status/priority values are the label strings
the UI's style maps key on.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import GRCUser, HDSupportGroupMap, Team, get_db
from ...routers.auth_router import require_auth
from . import (  # noqa: F401 (assignment used by tickets)
    tickets, sla, assignment, people, kb, replies, dashboard,
    masters, agent_status, contacts, tags, views, settings, analytics, department, mail,
    incident, problem, change, service_request, itsm_seed, request_templates,
    portal, attachments, catalogue_admin, cmdb_admin, cmdb_sync, governance_admin,
    approvals, relations, ticket_cis, ticket_kb, convert,
    major_incident, approval_chains, watchers, worklogs, merge,
)
from . import locations, custom_fields, change_calendar  # wave-e
from . import escalation_rules  # SLA watch + escalation rules + manual Escalate
from . import escalation_stats  # r13: escalation rules page KPI strip
from . import people_directory  # r13: Agents & access as one list
from .html_sanitize import RICH_MAX  # rte
from . import channels  # wave-f: WhatsApp channel (public webhooks + admin config)
from . import maintenance  # rfp-b: preventive maintenance schedules
from . import skills, escalation_cluster, releases  # night-e: skills routing, cluster escalation, releases
from . import kb_draft  # night-a: KB article from a resolved ticket
from . import mail_rules, notify_prefs, collab_posts  # night-b: mailbox rules, my notifications + digest, channel posts
from . import ai_assist  # ai-fill: AI form suggestions + email-ticket AI category
from . import team_scope, team_weights, vip  # r3-assign: restrict tickets to own team, weights, VIP requesters
from . import kb_capture, kb_suggest, agent_assist  # ai-kb: knowledge capture, AI KB suggestions, agent assist
from . import ticket_family  # ui-polish: parent / child tickets
from . import status_flow  # r4: allowed next statuses
from . import script_reports, change_risk_ai  # r5-insight: SQL script reports, AI change risk
from . import fulfilment  # r14: service request fulfilment tasks
from .common import tenant_id, require_view, require_view_or_admin, require_masterdata_view, require_edit, require_tickets_assign, require_kb_author

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])


# ─── request bodies ──────────────────────────────────────────────────────
class StatusUpdate(BaseModel):
    status: str


class ReplyBody(BaseModel):
    content: str = ""
    body: str = ""
    internal: bool = False
    cc: Optional[str] = None
    bcc: Optional[str] = None
    attachments: list[int] = Field(default_factory=list, max_length=20)  # r14 G3: ids from POST .../attachments


class TicketUpdate(BaseModel):
    priority: Optional[str] = None
    ticket_type: Optional[str] = None
    status: Optional[str] = None
    agent_group: Optional[str] = None
    # §1 affected-CI linkage (agents set/clear it at triage). Explicit null clears,
    # so the route below dumps with exclude_unset (not exclude_none) to preserve it.
    ci_id: Optional[int] = None
    business_service_id: Optional[int] = None
    support_group_code: Optional[str] = None
    # AVA net-new: agents correct the intake department / customer / contact on the
    # ticket detail rail post-create (explicit null clears; route dumps exclude_unset).
    department_id: Optional[int] = None
    customer_id: Optional[int] = None
    contact: Optional[str] = None


class AssignBody(BaseModel):
    agent: Optional[str] = None
    team: Optional[str] = None


class TicketCreate(BaseModel):
    subject: str
    description: Optional[str] = None
    raised_by: Optional[str] = None
    status_id: Optional[int] = None
    priority_id: Optional[int] = None
    ticket_type_id: Optional[int] = None
    agent_group_id: Optional[int] = None
    customer_id: Optional[int] = None
    contact: Optional[str] = None
    department_id: Optional[int] = None    # AVA net-new: multi-department intake
    assigned_agent: Optional[str] = None   # §1c explicit assignee at create (agent email)
    team: Optional[str] = None             # explicit Team (by name) picked in the form
    # ITSM §0/§2: let the agent console raise ANY process (not just the default
    # incident) and type it. process is set-once; impact/urgency feed the priority
    # matrix; change_type/change_risk drive the CAB-vs-auto-approve routing
    # (approvals.requirements_for_change). create_ticket already honours all of
    # these via _extension_kwargs — they were just not reachable from this form.
    process: Optional[str] = None
    impact: Optional[str] = None
    urgency: Optional[str] = None
    change_type: Optional[str] = None
    change_risk: Optional[str] = None
    # §1 affected-CI linkage set at create (agent triage; requesters don't pick CIs)
    ci_id: Optional[int] = None
    business_service_id: Optional[int] = None
    support_group_code: Optional[str] = None  # ITIL support group → routes to its mapped team
    # problem / change / request detail entered in the create form (create_ticket's
    # _extension_kwargs already persists them; approval_* stay update-only on purpose)
    planned_start: Optional[str] = None
    planned_end: Optional[str] = None
    implementation_plan: Optional[str] = None
    backout_plan: Optional[str] = None
    test_plan: Optional[str] = None
    root_cause: Optional[str] = None
    workaround: Optional[str] = None
    symptom: Optional[str] = None
    known_error: Optional[Any] = None
    linked_incident_ids: Optional[Any] = None
    origin_ticket_id: Optional[int] = None
    origin_process: Optional[str] = None
    request_category: Optional[str] = None
    request_subcategory: Optional[str] = None
    request_item_id: Optional[int] = None  # r16: the catalogue item a service request is for (as on the portal)
    incident_category_id: Optional[int] = None
    problem_category_id: Optional[int] = None
    change_category_id: Optional[int] = None
    location_id: Optional[int] = None      # wave-e site/building/floor (tenant-validated)
    custom_fields: Optional[dict] = None   # wave-e {field id: value}; required ones enforced here


class SavedReplyBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    message: str = Field("", max_length=RICH_MAX)  # rte: editor HTML
    # night-a macros: [{"action_type": "Set Status", "value": "Open"}, ...]; None = leave as is
    actions: Optional[list[dict]] = Field(None, max_length=20)


# ─── dashboard ──────────────────────────────────────────────────────────────
@router.get("/dashboard")
def dashboard_view(db: Session = Depends(get_db), _: bool = Depends(require_view)):
    return dashboard.recent(db, tenant_id(db))


# ─── tickets (CORE — converted) ────────────────────────────────────────────
@router.get("/tickets")
def list_tickets(request: Request, status: Optional[str] = None, q: Optional[str] = None,
                 db: Session = Depends(get_db), _: bool = Depends(require_view)):
    from . import drill  # r6-dash: dashboard drill-down filters (created_from, has, channel, ...)
    try:
        f = drill.parse(request.query_params)
    except drill.DrillError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return tickets.list_tickets(db, tenant_id(db), status, q, drill=f)


@router.get("/meta")
def meta(db: Session = Depends(get_db), _: bool = Depends(require_view)):
    return tickets.meta(db, tenant_id(db))


@router.get("/tickets/{name}")
def ticket_detail(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    detail = tickets.get_detail(db, tid, name)
    # Agent CAB read surface (flow #4): attach the approval + vote tally so the
    # detail view can show quorum progress / who voted, not just the buttons.
    t = tickets._get_ticket(db, tid, name)
    if t is not None:
        detail["approval"] = approvals.approval_detail(db, tid, t.id)
        # B22: a closed change's governance closure sign-off (who/when/comment).
        detail["closure_approval"] = approvals.approval_detail(db, tid, t.id, kind="closure")
        # ITIL cross-process links (Batch 4 linkage A), reverse-resolved so an
        # incident shows its parent problem(s), a problem its incidents + changes,
        # and a change its origin.
        detail.update(relations.related_block(db, tid, t))
        # Batch 4 linkage B — the SET of CIs this ticket impacts (beyond its
        # primary `ci`); the change CAB check unions these for exposure.
        detail["impacted_cis"] = ticket_cis.list_impacted(db, tid, t)
        # Batch 4 linkage C — KB articles attached to this ticket.
        detail["kb_links"] = ticket_kb.list_links(db, tid, t)
        detail["major"] = major_incident.block(db, tid, t)  # wave-b: major incident / parent major
        detail["merge_links"] = merge.links_block(db, tid, t)
        # Resolve button only when the process workflow allows moving to Resolved now.
        target = tickets._resolved_status(db, tid, t.process)
        open_ = t.status_category != tickets.RESOLVED
        ok, why = tickets.transition_allowed(db, tid, t, target) if target and open_ else (False, None)
        detail["can_resolve"] = ok
        # r9: say why Resolve isn't offered on an open ticket (a change resolves through its lifecycle)
        detail["resolve_hint"] = None if ok or not open_ or t.process == "change" else (
            why or "No resolving status is set up for this kind of ticket (Governance → Statuses).")
        detail["escalation"] = escalation_rules.detail_block(db, t)  # level/reason for the Escalate button
        detail["location"] = locations.detail_block(db, tid, t)  # wave-e
        detail["custom_fields"] = custom_fields.detail_block(db, tid, t)  # wave-e
        detail["request_form"] = custom_fields.request_form_block(db, tid, t)  # r18: the item's form answers
        detail["cluster_suggestion"] = escalation_cluster.block(db, tid, t)  # night-e: suggested major incident
        detail["release"] = releases.for_change(db, tid, t)  # night-e: the change's release
        detail["tags"] = tags.serialize_ticket_tags(db, t.id)  # night-a
        detail["family"] = ticket_family.block(db, tid, t)  # ui-polish: parent / child tickets
        detail["requester_vip"] = vip.detail_block(db, tid, t)  # r3-assign: header VIP chip
        detail["next_statuses"] = status_flow.next_statuses(db, tid, t)  # r4: the status picker's real options
        from . import ticket_guide  # owner #23/#24: assignee eligibility + next-step guidance
        detail["assign"] = ticket_guide.assign_block(db, tid, t)
        detail["auto_close_days"] = ticket_guide.auto_close_days(db, tid)
        detail["from_alert"] = ticket_guide.from_alert(db, tid, t)
        detail["fulfilment"] = fulfilment.summary(db, tid, t)  # r14: service request task progress
    return detail


@router.post("/tickets")
def create_ticket(body: TicketCreate, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    tid = tenant_id(db)
    data = body.model_dump()
    # An explicitly-picked Team (by name) wins over department routing.
    _team = data.pop("team", None)
    if _team and not data.get("agent_group_id"):
        t = db.query(Team).filter(Team.tenant_id == tid, Team.name == _team).first()
        if t:
            data["agent_group_id"] = t.id
    # NET-NEW department routing: a chosen department stamps the ticket's Team, then
    # the existing assignment + SLA pipeline runs unchanged. An explicit agent_group wins.
    if data.get("department_id") and not data.get("agent_group_id"):
        team_id = department.resolve_department_team(db, tid, data["department_id"])
        if team_id:
            data["agent_group_id"] = team_id
    # r16: a service request for a catalogue item gets what the portal gives it (team, sign-off, checklist)
    item_id = data.pop("request_item_id", None)
    ri = portal.catalogue_item(db, tid, item_id) if (data.get("process") or "") == "service_request" else None
    if item_id and ri is None and (data.get("process") or "") == "service_request":
        raise HTTPException(status_code=400, detail="That catalogue item no longer exists. Pick another one.")
    if ri is not None and ri.fulfilment_team_id and not data.get("agent_group_id"):
        data["agent_group_id"] = ri.fulfilment_team_id
    if data.get("assigned_agent"):
        err = tickets._unassignable_reason(db, tid, data["assigned_agent"])
        if err:
            raise HTTPException(status_code=400, detail=err)
    res = tickets.create_ticket(db, tid, data, raised_by=current_user.email, enforce_required_fields=True)
    if res.get("ok"):  # r13 (prod #18): raised in the agent console, even on behalf of a requester
        made = tickets._get_ticket(db, tid, res["name"])
        if made is not None:
            made.intake_channel = "Agent console"
            db.commit()
    portal.apply_catalogue_item(db, tid, res, ri, current_user.email)
    return res


@router.post("/tickets/{name}/status")
def set_ticket_status(name: str, body: StatusUpdate, db: Session = Depends(get_db),
                      current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    return _refused_as_http(tickets.set_status(db, tenant_id(db), name, body.status, actor_email=current_user.email,
                                                  require_resolution=True))


def _refused_as_http(res: dict) -> dict:
    """r4: a refused status change / edit is a real HTTP error (404 / 409 / 400), never 200 {ok:false}."""
    if res.get("ok") is False:
        code = 404 if res.get("error") == "not found" else 409 if res.get("code") == "transition" else 400
        raise HTTPException(status_code=code, detail="That ticket no longer exists." if code == 404 else res["error"])
    return res


class ResolveBody(BaseModel):
    resolution_code: str = Field(..., max_length=60)
    notes: str = Field(..., max_length=RICH_MAX)  # rte: editor HTML
    notify_requester: bool = False
    publish_kb: bool = False  # ai-kb: publish the captured article (auto-publish mode, KB authors)


@router.get("/resolution-codes")
def resolution_codes(_: bool = Depends(require_view)):
    return {"codes": list(tickets.RESOLUTION_CODES)}


@router.post("/tickets/{name}/resolve")
def resolve_ticket(name: str, body: ResolveBody, db: Session = Depends(get_db),
                   current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    tid = tenant_id(db)
    queued = body.publish_kb and attachments._has_perm(db, current_user, "helpdesk:kb:author")         and kb_capture.request_publish(db, tid, name, current_user.email)  # ai-kb
    res = tickets.resolve(db, tid, name, body.resolution_code, body.notes,
                          body.notify_requester, actor_email=current_user.email)
    if queued and not res.get("ok"):
        kb_capture.drop_request(db, tid, name)
    if res.get("ok"):  # r13: the banner states the real capture outcome, not "the AI is writing…"
        res["kb_capture"] = kb_capture.outcome(db, tid, name)
    return res


@router.post("/tickets/{name}/reply")
def reply_ticket(name: str, body: ReplyBody, db: Session = Depends(get_db),
                 current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    return tickets.reply(db, tenant_id(db), name, body.model_dump(), sender=current_user.email)


@router.post("/tickets/{name}/update")
def update_ticket(name: str, body: TicketUpdate, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    return _refused_as_http(tickets.update(db, tenant_id(db), name, body.model_dump(exclude_unset=True),
                                           actor_email=current_user.email, require_resolution=True))


@router.post("/tickets/{name}/assign")
def assign_ticket(name: str, body: AssignBody, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_tickets_assign)):
    # Only forward the fields the client actually sent, so updating the team doesn't
    # wipe the agent (bug 1). model_fields_set tells "sent as null" from "omitted".
    sent = body.model_fields_set
    res = tickets.assign(
        db, tenant_id(db), name,
        agent=body.agent if "agent" in sent else tickets._UNSET,
        team=body.team if "team" in sent else tickets._UNSET,
        actor_email=current_user.email,
    )
    if res.get("ok") is False:  # a real HTTP error, so bulk assign (hdCall) reports it per ticket
        raise HTTPException(status_code=404 if res["error"] == "not found" else 400, detail=res["error"])
    return res


# ─── people ─────────────────────────────────────────────────────────────────
@router.get("/agents")
def agents(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    return people.list_agents(db, tenant_id(db))


@router.get("/teams")
def teams(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    return people.list_teams(db, tenant_id(db))


@router.get("/support-groups")
def support_groups(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    """Light list for the ticket-form support-group picker: code, name, and whether
    the group is mapped to a team (Governance → Support groups owns the mapping)."""
    tid = tenant_id(db)
    rows = (db.query(HDSupportGroupMap)
            .filter(HDSupportGroupMap.tenant_id == tid)
            .order_by(HDSupportGroupMap.code.asc()).all())
    return {"support_groups": [
        {"code": g.code, "name": g.name, "mapped": g.team_id is not None} for g in rows]}


@router.get("/customers")
def customers(db: Session = Depends(get_db), _: bool = Depends(require_view_or_admin)):
    return people.list_customers(db, tenant_id(db))


# /contacts is now served by contacts.router (full contact store).


# ─── knowledge base ─────────────────────────────────────────────────────────
@router.get("/articles")
def articles(db: Session = Depends(get_db), _: bool = Depends(require_view)):
    # Agent console (tickets:view-gated) sees Draft/Archived too; the requester
    # path (portal) calls list_articles with the safe published_only default.
    return kb.list_articles(db, tenant_id(db), published_only=False)


# ─── saved / canned replies ──────────────────────────────────────────────────
@router.get("/canned-responses")
def canned_responses(db: Session = Depends(get_db), _: bool = Depends(require_view)):
    return replies.list_canned_responses(db, tenant_id(db))


@router.get("/saved-replies")
def saved_replies(db: Session = Depends(get_db), _: bool = Depends(require_view)):
    return replies.list_saved_replies(db, tenant_id(db))


@router.post("/saved-replies")
def create_saved_reply(body: SavedReplyBody, db: Session = Depends(get_db),
                       user: GRCUser = Depends(require_auth), _: bool = Depends(require_kb_author)):
    return replies.create_saved_reply(db, tenant_id(db), body.model_dump(), actor_email=user.email)


@router.put("/saved-replies/{name}")
def update_saved_reply(name: str, body: SavedReplyBody, db: Session = Depends(get_db),
                       user: GRCUser = Depends(require_auth), _: bool = Depends(require_kb_author)):
    return replies.update_saved_reply(db, tenant_id(db), name, body.model_dump(), actor_email=user.email)


@router.delete("/saved-replies/{name}")
def delete_saved_reply(name: str, db: Session = Depends(get_db),
                       user: GRCUser = Depends(require_auth), _: bool = Depends(require_kb_author)):
    return replies.delete_saved_reply(db, tenant_id(db), name, actor_email=user.email)


# /config is now served by settings.router (real HD Settings public subset).


# ─── aggregate: the full native surface main.py mounts ──────────────────────
# The core `router` (prefix /helpdesk) above + every converted module's sub-router.
# Sub-routers that are prefix-less (masters, sla config) are mounted under /helpdesk
# here; the rest already carry their own /helpdesk path and mount as-is.
helpdesk_native_router = APIRouter(dependencies=[Depends(team_scope.bind_request)])  # r3-assign: team-scoped tickets
helpdesk_native_router.include_router(router)                               # ticket core + reads
helpdesk_native_router.include_router(masters.router, prefix="/helpdesk")   # status/type/template/feedback CRUD
helpdesk_native_router.include_router(sla.config_router, prefix="/helpdesk")  # SLA + holiday-list config CRUD
helpdesk_native_router.include_router(tickets.extra_router)                 # bulk-reply/delete
helpdesk_native_router.include_router(people.people_write_router)           # agent/customer/membership write
helpdesk_native_router.include_router(people_directory.router)                # /helpdesk/people
helpdesk_native_router.include_router(agent_status.router)                  # /helpdesk/agent-statuses
helpdesk_native_router.include_router(contacts.router)                      # /helpdesk/contacts (store)
helpdesk_native_router.include_router(replies.actions_router)               # rendered + apply-saved-reply-actions
helpdesk_native_router.include_router(kb.kb_write_router)                   # article/category CRUD + feedback
helpdesk_native_router.include_router(dashboard.dashboard_router)           # /helpdesk/dashboard-data
helpdesk_native_router.include_router(analytics.router)                     # /helpdesk/analytics/*
helpdesk_native_router.include_router(tags.router)                          # /helpdesk/tags, ticket tags
helpdesk_native_router.include_router(views.router)                         # /helpdesk/views
helpdesk_native_router.include_router(settings.router)                      # /helpdesk/settings + /helpdesk/config
helpdesk_native_router.include_router(department.router)                    # /helpdesk/departments (NET-NEW)
helpdesk_native_router.include_router(mail.router)                          # /helpdesk/email-accounts + email poll/feedback
helpdesk_native_router.include_router(incident.router)                      # /helpdesk/incidents (ITIL process)
helpdesk_native_router.include_router(problem.router)                       # /helpdesk/problems + link/known-error
helpdesk_native_router.include_router(change.router)                        # /helpdesk/changes + approval workflow
helpdesk_native_router.include_router(service_request.router)               # /helpdesk/service-requests + service-catalog
helpdesk_native_router.include_router(itsm_seed.router)                     # /helpdesk/itsm/seed (per-tenant ITSM seeder)
helpdesk_native_router.include_router(request_templates.router)             # /helpdesk/request-templates + /helpdesk/sla-preview
helpdesk_native_router.include_router(portal.router)                        # /helpdesk/portal/* (end-user requester surface)
from . import portal_home  # noqa: E402 — rd-portal: portal AI status, popular items, approval history
helpdesk_native_router.include_router(portal_home.router)                   # /helpdesk/portal/ai-status|popular|my-approvals/history
helpdesk_native_router.include_router(attachments.router)                   # /helpdesk/tickets/{id}/attachments + download (persisted files)
helpdesk_native_router.include_router(ticket_cis.router)                     # /helpdesk/tickets/{id}/impacted-cis (Batch 4 linkage B)
from . import ci_impact  # noqa: E402 — r18: CI impact across the CMDB dependency graph
helpdesk_native_router.include_router(ci_impact.router)                      # /helpdesk/tickets/{id}/impact + admin/cmdb/cis/{id}/impact
helpdesk_native_router.include_router(convert.router)                        # /helpdesk/tickets/{id}/convert (B13/B19 → problem/change)
helpdesk_native_router.include_router(ticket_kb.router)                      # /helpdesk/tickets/{id}/kb-links + kb-suggestions (Batch 4 linkage C)
helpdesk_native_router.include_router(watchers.router)                       # /helpdesk/tickets/{id}/watch + watchers (wave C)
helpdesk_native_router.include_router(worklogs.router)                       # /helpdesk/tickets/{id}/worklogs (wave C)
helpdesk_native_router.include_router(merge.router)                          # /helpdesk/tickets/{id}/merge + split (wave C)
helpdesk_native_router.include_router(catalogue_admin.router)                # /helpdesk/admin/catalogue (service catalogue CRUD)
helpdesk_native_router.include_router(cmdb_admin.router)                     # /helpdesk/admin/cmdb (CMDB CRUD + graph)
helpdesk_native_router.include_router(cmdb_sync.router)                      # /helpdesk/admin/cmdb (inventory sync + sync-status + /cis/{id}/software)
helpdesk_native_router.include_router(major_incident.router)                 # /helpdesk/tickets/{id}/major/* (wave-b)
helpdesk_native_router.include_router(approval_chains.router)                # /helpdesk/admin/approval-chains + /helpdesk/approval-links/* (wave-b)
helpdesk_native_router.include_router(governance_admin.router)               # /helpdesk/admin/governance (priority/SLA/change/CAB/transitions/categories/org)
helpdesk_native_router.include_router(locations.router)                      # /helpdesk/locations + ticket location (wave-e)
helpdesk_native_router.include_router(custom_fields.router)                  # /helpdesk/custom-fields + ticket values (wave-e)
helpdesk_native_router.include_router(change_calendar.router)                # /helpdesk/change-calendar + change-freezes (wave-e)
helpdesk_native_router.include_router(escalation_stats.router)               # /helpdesk/admin/escalation-rules/stats (before /{rid})
helpdesk_native_router.include_router(escalation_rules.router)               # /helpdesk/admin/escalation-rules CRUD + /tickets/{id}/escalate
helpdesk_native_router.include_router(channels.router)                       # /helpdesk/channels/whatsapp (config + public provider webhooks)
helpdesk_native_router.include_router(maintenance.router)                    # /helpdesk/maintenance (rfp-b preventive maintenance)
helpdesk_native_router.include_router(skills.router)                         # /helpdesk/skills + agents/{user}/skills + admin/skill-requirements (night-e)
helpdesk_native_router.include_router(escalation_cluster.router)             # /helpdesk/tickets/{id}/cluster/accept|dismiss (night-e)
helpdesk_native_router.include_router(releases.router)                       # /helpdesk/releases + changes (night-e)
helpdesk_native_router.include_router(kb_draft.router)                       # /helpdesk/tickets/{id}/kb-draft (night-a)
helpdesk_native_router.include_router(mail_rules.router)                     # /helpdesk/mail-rules + intake log + blocked senders (night-b)
helpdesk_native_router.include_router(notify_prefs.router)                   # /helpdesk/my-notifications + digest preview (night-b)
helpdesk_native_router.include_router(collab_posts.router)                   # /helpdesk/collab-posts (night-b)
helpdesk_native_router.include_router(ai_assist.router)                      # /helpdesk/ai/* + tickets/{id}/ai-suggestions (ai-fill)
helpdesk_native_router.include_router(kb_capture.router)                     # /helpdesk/kb/captured + kb/capture-settings (ai-kb)
helpdesk_native_router.include_router(kb_suggest.router)                     # /helpdesk/portal/kb/suggest + ai/kb-status (ai-kb)
helpdesk_native_router.include_router(agent_assist.router)                   # /helpdesk/tickets/{id}/ai/summary|reply-draft (ai-kb)
helpdesk_native_router.include_router(ticket_family.router)                  # /helpdesk/tickets/{id}/children|parent (ui-polish)
helpdesk_native_router.include_router(fulfilment.router)                     # /helpdesk/tickets/{id}/tasks (r14)
from . import portal_ai  # noqa: E402 — ai-rest: portal KB AI search + similar resolved tickets
helpdesk_native_router.include_router(portal_ai.router)                      # /helpdesk/portal/kb/search + similar-resolved (ai-rest)
helpdesk_native_router.include_router(team_weights.router)                   # /helpdesk/teams/{id}/weights (r3-assign)
from . import sla_unify  # noqa: E402 — sla-unify: one priority scale + requester priority preview
helpdesk_native_router.include_router(sla_unify.router)                      # /helpdesk/priority-preview (sla-unify)
from .rca.router import router as rca_router  # noqa: E402 — AI root cause analysis (ported from Avacom)
helpdesk_native_router.include_router(rca_router)                            # /helpdesk/tickets/{id}/rca/* + /helpdesk/rca/*
from . import tat  # noqa: E402 — round-3 reports: MIS / TAT per team, priority, agent + export
helpdesk_native_router.include_router(tat.router)                            # /helpdesk/dashboard-tat (+ /export)
helpdesk_native_router.include_router(script_reports.router)                 # /helpdesk/script-reports (r5-insight)
from . import report_builder, report_library  # noqa: E402 — r18: no-code report builder + report library
helpdesk_native_router.include_router(report_builder.router)                 # /helpdesk/report-builder (r18)
helpdesk_native_router.include_router(report_library.router)                 # /helpdesk/report-library (r18)
helpdesk_native_router.include_router(change_risk_ai.router)                 # /helpdesk/changes/{id}/ai-risk (r5-insight)
from . import holidays, routing_setup  # noqa: E402 — r5-ops: named holidays + routing setup checklist
helpdesk_native_router.include_router(holidays.router)                       # /helpdesk/holiday-lists/{id}/holidays (r5-ops)
helpdesk_native_router.include_router(routing_setup.router)                  # /helpdesk/routing-setup (r5-ops)
from . import root_cause, incident_reports  # noqa: E402 — rd-rca-kb: RCA per ITIL process; Reports → Incident reports
helpdesk_native_router.include_router(root_cause.router)                     # /helpdesk/tickets/{id}/root-cause + find-root-cause (rd-rca-kb)
helpdesk_native_router.include_router(incident_reports.router)               # /helpdesk/incident-reports (+ /eligible) (rd-rca-kb)
from . import same_cause  # noqa: E402 — r16: suggest + link open incidents with the same cause
helpdesk_native_router.include_router(same_cause.router)                     # /helpdesk/tickets/{id}/same-cause (+ /link) (r16)
from . import announcements  # noqa: E402 — r15: portal announcements
helpdesk_native_router.include_router(announcements.router)                 # /helpdesk/announcements + /helpdesk/portal/announcements (r15)
from . import virtual_agent, va_teams  # noqa: E402 — r18: virtual agent (portal chat, website widget, Teams)
helpdesk_native_router.include_router(virtual_agent.router)                 # /helpdesk/portal/assistant/* + settings/virtual-agent + widget/policy (r18)
helpdesk_native_router.include_router(va_teams.router)                      # /helpdesk/teams/messages (r18, off by default)
from . import ola  # noqa: E402 — r18: OLA targets + OLA / underpinning-contract legs (also registers the leg listener)
helpdesk_native_router.include_router(ola.router)                           # /helpdesk/ola-targets (r18)
from . import kb_governance, known_issues  # noqa: E402 — r18: KB versions + controlled documents; known errors on the portal
helpdesk_native_router.include_router(kb_governance.router)                 # /helpdesk/articles/{name}/versions|governance|review/* (r18)
helpdesk_native_router.include_router(known_issues.router)                  # /helpdesk/problems/{id}/known-issue + /helpdesk/portal/known-issues (r18)
