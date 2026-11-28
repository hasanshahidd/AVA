"""/itsm-integrations/sync: two-way sync between Help Desk tickets and an external ITSM.

Admin (helpdesk:settings:manage):
  GET  /sync/connections                        ticketing connections + sync on/off, links, errors (24h)
  GET  /sync/connections/{cid}                  settings, maps, directions, suggestions, webhook setup
  PUT  /sync/connections/{cid}                  save settings / maps / directions
  POST /sync/connections/{cid}/webhook-secret   new webhook secret (returned ONCE)
  POST /sync/connections/{cid}/poll             sync every open linked ticket now
  GET  /sync/connections/{cid}/log              sync log (?result=error|conflict|...)
  POST /sync/log/{lid}/retry                    run a failed step again
Ticket (helpdesk:tickets:view / edit):
  GET  /sync/tickets/{ticket_id}                this ticket's external records + where it can be sent
  POST /sync/tickets/{ticket_id}/push           create it in (or sync it with) a connection now
Machine (the external tool):
  POST /sync/inbound/{tenant}/{cid}             webhook; signature/secret checked per provider
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from grc.models import GRCUser, IntegrationConnection, get_db
from grc.modules.helpdesk_native.audit import hd_audit
from grc.modules.helpdesk_native.common import require_edit, require_view
from grc.routers.auth_router import require_auth, require_tenant_permission

from . import sync_config as C
from . import sync_engine as E
from .odata import feed_db

router = APIRouter(prefix="/sync", tags=["Help Desk ITSM sync"])
_can_manage = require_tenant_permission("helpdesk:settings:manage")


def _ctx(user: GRCUser, db: Session):
    from .router import _actor, _tenant  # lazy: router.py includes this router
    return _tenant(user, db), _actor(user)


def _call(fn):
    try:
        return fn()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except (ValueError, E.SyncError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class MapRow(BaseModel):
    hd: str = Field(..., max_length=140)
    ext: str = Field(..., max_length=140)


class SyncBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: Optional[bool] = None
    auto_create: Optional[bool] = None
    conflict_rule: Optional[str] = Field(None, max_length=20)
    status_map: Optional[List[MapRow]] = Field(None, max_length=200)
    priority_map: Optional[List[MapRow]] = Field(None, max_length=200)
    group_map: Optional[List[MapRow]] = Field(None, max_length=200)
    directions: Optional[Dict[str, str]] = None


class PushBody(BaseModel):
    connection_id: int


# ── admin ───────────────────────────────────────────────────────────────────

@router.get("/connections", dependencies=[Depends(_can_manage)])
def connections(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid, _ = _ctx(current_user, db)
    return C.connections_view(db, tid)


@router.get("/connections/{cid}", dependencies=[Depends(_can_manage)])
def get_settings(cid: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid, _ = _ctx(current_user, db)
    view = _call(lambda: C.config_view(db, tid, E.get_connection(db, tid, cid), db.info.get("tenant_slug")))
    db.commit()  # first open stores the suggested maps
    return view


@router.put("/connections/{cid}", dependencies=[Depends(_can_manage)])
def save_settings(cid: int, body: SyncBody, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth)):
    tid, actor = _ctx(current_user, db)
    conn = _call(lambda: E.get_connection(db, tid, cid))
    data = body.model_dump(exclude_unset=True)
    before, after = _call(lambda: C.save_config(db, tid, conn, data, actor))
    hd_audit(db, tenant_id=tid, actor_email=actor, action="itsm.sync_settings", entity="integration_connection",
             entity_id=cid, before=before, after=after)
    db.commit()
    return C.config_view(db, tid, conn, db.info.get("tenant_slug"))


@router.post("/connections/{cid}/webhook-secret", dependencies=[Depends(_can_manage)])
def new_secret(cid: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid, actor = _ctx(current_user, db)
    raw = _call(lambda: C.rotate_secret(db, tid, E.get_connection(db, tid, cid)))
    hd_audit(db, tenant_id=tid, actor_email=actor, action="itsm.sync_webhook_secret", entity="integration_connection",
             entity_id=cid, after={"rotated": True})
    db.commit()
    return {"secret": raw, "note": "Copy this secret now. It is not shown again."}


@router.post("/connections/{cid}/poll", dependencies=[Depends(_can_manage)])
def poll_now(cid: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid, actor = _ctx(current_user, db)
    conn = _call(lambda: E.get_connection(db, tid, cid))
    cfg = E.config_row(db, tid, conn)
    if not cfg.enabled:
        raise HTTPException(status_code=400, detail="Turn two-way sync on first.")
    from grc.models import HDItsmTicketLink
    links = (db.query(HDItsmTicketLink)
             .filter(HDItsmTicketLink.tenant_id == tid, HDItsmTicketLink.connection_id == cid,
                     HDItsmTicketLink.external_id.isnot(None)).limit(E.POLL_BATCH).all())
    adapter = _call(lambda: E.adapter_for(conn))
    results = []
    for link in links:
        try:
            results.append(E.reconcile(db, tid, conn, cfg, link, adapter))
        except Exception:  # noqa: BLE001 — one bad link must not stop the rest
            db.rollback()
            results.append({"ok": False})
    hd_audit(db, tenant_id=tid, actor_email=actor, action="itsm.sync_poll", entity="integration_connection",
             entity_id=cid, after={"links": len(links)})
    db.commit()
    return {"links": len(links), "failed": sum(1 for r in results if not r.get("ok"))}


@router.get("/connections/{cid}/log", dependencies=[Depends(_can_manage)])
def sync_log(cid: int, result: Optional[str] = Query(None, max_length=10), limit: int = Query(200, ge=1, le=500),
             db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid, _ = _ctx(current_user, db)
    _call(lambda: E.get_connection(db, tid, cid))
    return C.log_view(db, tid, cid, result, limit)


@router.post("/log/{lid}/retry", dependencies=[Depends(_can_manage)])
def retry(lid: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid, actor = _ctx(current_user, db)
    res = _call(lambda: E.retry(db, tid, lid, actor))
    hd_audit(db, tenant_id=tid, actor_email=actor, action="itsm.sync_retry", entity="itsm_sync_log",
             entity_id=lid, after={"ok": res.get("ok")})
    db.commit()
    return res


# ── ticket ──────────────────────────────────────────────────────────────────

@router.get("/tickets/{ticket_id}", dependencies=[Depends(require_view)])
def ticket_links(ticket_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid, _ = _ctx(current_user, db)
    return C.ticket_view(db, tid, ticket_id)


@router.post("/tickets/{ticket_id}/push", dependencies=[Depends(require_edit)])
def push_ticket(ticket_id: int, body: PushBody, db: Session = Depends(get_db),
                current_user: GRCUser = Depends(require_auth)):
    tid, actor = _ctx(current_user, db)
    cfg_on = C.ticket_view(db, tid, ticket_id)
    if body.connection_id not in {a["connection_id"] for a in cfg_on["available"]} | \
            {l["connection_id"] for l in cfg_on["links"]}:
        raise HTTPException(status_code=400, detail="Two-way sync is not on for that connection.")
    res = _call(lambda: E.sync_ticket(db, tid, body.connection_id, ticket_id, actor=actor))
    hd_audit(db, tenant_id=tid, actor_email=actor, action="itsm.sync_push", entity="ticket", entity_id=ticket_id,
             after={"connection_id": body.connection_id, "external_id": res.get("external_id")})
    db.commit()
    return {**C.ticket_view(db, tid, ticket_id), "result": res}


# ── machine webhook ─────────────────────────────────────────────────────────

def _webhook_job(slug: str, cid: int, job) -> None:
    from grc.db import open_tenant_session
    db = open_tenant_session(slug)
    try:
        conn = db.query(IntegrationConnection).filter(IntegrationConnection.id == cid).first()
        if conn:
            E.run_webhook_job(db, conn, job)
    except Exception:  # noqa: BLE001 — failures land in the sync log
        db.rollback()
    finally:
        db.close()


@router.post("/inbound/{tenant}/{cid}")
async def inbound(tenant: str, cid: int, request: Request, background: BackgroundTasks,
                  db: Session = Depends(feed_db)):
    from starlette.concurrency import run_in_threadpool

    from .router import _rate
    body = await request.body()
    if len(body) > 512 * 1024:
        raise HTTPException(status_code=413, detail="Webhook body too large.")
    _rate(-cid)  # per-connection limit, shared with the API-key limiter (negative ids never collide)
    conn = await run_in_threadpool(lambda: db.query(IntegrationConnection).filter(
        IntegrationConnection.id == cid, IntegrationConnection.category == "ticketing").first())
    if not conn or not E.adapter_class(conn):
        raise HTTPException(status_code=404, detail="Unknown connection.")
    status, payload, job = await run_in_threadpool(E.handle_webhook, db, conn, body, dict(request.headers))
    if job:
        background.add_task(_webhook_job, db.info.get("tenant_slug") or tenant, cid, job)
    return JSONResponse(payload, status_code=status)
