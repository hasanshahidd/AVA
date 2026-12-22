"""One-time actions on a rejected software item or AI tool on PCs: "stop" now, or a check-only "preview" that lists
exactly the files and processes stopping would touch.

Flow: an admin (permission assets:software_enforcement:enforce: Administrator, or the preset role "Software
Enforcement") asks (request) -> one SoftwareAction row per PC, "queued", holding that PC's own recorded item (its
install folders / packages) -> the PC's agent (1.5.4+, never older) gets it signed with its 15-second job poll
("sw_actions") -> it re-checks the item, stops only processes whose program file is inside those exact folders (or
belongs to that exact package), never protected software, shows the person at the PC a short notice, and posts the
result (record_results). Re-checked when the PC fetches it: allowed again or protected meanwhile -> "cancelled".
A PC that does not come online before the action expires gets "expired" and nothing runs.
A PC without the agent is acted on through its agentless login (WinRM / SSH), with the same rules and the same result
(agentless.py): the row is signed when asked and run on the agentless workers at once. One method per PC.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from . import browser, decisions, signing, targets
from .models import SoftwareAction
from .protected import uninstall_on, why_protected

ACTION_MIN = (1, 5, 4)
KINDS = ("stop", "preview", "uninstall")
PLAN_KINDS = KINDS + ("keep",)
EXPIRES = {"stop": timedelta(hours=24), "preview": timedelta(hours=1), "keep": timedelta(hours=24),
           "unkeep": timedelta(hours=24), "uninstall": timedelta(hours=24)}
CHECK_VALID = timedelta(hours=24)   # uninstall: the check on the PC that showed the command, at most this old
OPEN = ("queued", "sent")
RESULT_STATES = ("done", "partly", "not_found", "changed", "refused", "needs_admin", "not_supported", "failed")
STATES = OPEN + RESULT_STATES + ("expired", "cancelled")
MAX_PCS = 200
MAX_PER_POLL = 20
RATE_WINDOW = timedelta(minutes=1)
ONLINE_WITHIN = timedelta(minutes=10)
MAX_FILES = 200
MAX_PROCS = 100

NO_KEY = ("The server has no signing key for PC actions (AI_ACTION_SIGNING_KEY), so nothing can be sent to PCs. "
          "Ask the CAIVA operator to set it.")
SWITCH_OFF = "Turn on \"Block rejected AI tools on PCs\" in the AI settings first."
NOT_REJECTED = "Not rejected for this PC."
OWN_ALLOWED = "Allowed on this PC by its own decision, which an organization-wide rejection does not change. Change it from the PC's Software tab."
OLD_AGENT = "The agent on this PC is older than 1.5.4. It can act once it updates."
UNIX_OFF = "Linux and Mac: turn on \"Also block on Linux and Mac\" in the AI settings first."
NEEDS_ADMIN = ("The agent does not run as administrator (Windows: LocalSystem; Linux/Mac: root). Reinstall it with the "
               "CAIVA installer, which runs it with these rights.")
NO_LOCATION = ("This PC recorded no install folder or package for it, so CAIVA cannot tell exactly which files are "
               "its own and does nothing (it never acts on a name alone).")
KEEP_PACKAGE = "Keep stopped for a system package (no own install folder) comes in the next step. Stop now works."
NO_PROGRAM = "This item has no program to stop (a library or a file)."
OLD_KEEP = ("Agent older than 1.5.4: stopped and blocked from the network every 5 minutes, but its program files are not "
            "kept from starting until the agent updates.")
WAITING = "Waiting for the PC. Its agent checks in every 15 seconds while it is on."
EXPIRED = "The PC did not come online in time, so nothing was done."
CANCELLED = "Not sent: by the time the PC came online it was no longer rejected there, or it is now protected."
BROWSER_ONLY_KEEP = ("A website or browser extension is blocked by browser policy: reject it with \"block in the "
                     "browsers\". Stop now and check are for programs.")
UNINSTALL_OFF = ("Uninstall on PCs is off for your organization. An administrator can turn it on in Inventory > "
                 "Software > Software control settings.")
UNINSTALL_SOFTWARE = "Uninstall works on a software entry. Find this AI tool in the software list and uninstall it there."
CHECK_FIRST = "Check on the PCs first: uninstall runs only the exact command a check in the last 24 hours showed."
CONFIRM = "Confirm the uninstall: type the name of the software exactly as shown."
AGENT_INACTIVE = "The CAIVA agent keeps this PC, but it is not active now (agentless never logs in to an agent PC)."


def _online(agent, now: datetime) -> bool:
    return bool(agent and agent.status == "active" and agent.last_heartbeat_at
                and now - agent.last_heartbeat_at <= ONLINE_WITHIN)


def _why_agent(agent, unix_needed: bool, need_admin: bool) -> Optional[str]:
    from grc.modules.ai_inventory.pc_block import _version_tuple
    if _version_tuple(agent.agent_version) < ACTION_MIN:
        return OLD_AGENT
    if unix_needed and (agent.os_family or "").lower() not in ("windows", ""):
        return UNIX_OFF
    if need_admin and agent.privileged is False:
        return NEEDS_ADMIN
    return None


# ─── the server-side preview, per PC ─────────────────────────────────────────

def plan(db: Session, tenant_id: int, target_type: str, key: str, asset_ids: Optional[Iterable[int]] = None,
         kind: str = "stop", assume_rejected: bool = False, deciding_for: Optional[int] = None) -> Dict[str, Any]:
    """What an action would do on each PC that has the target, before anything is sent: method, agent version, admin
    rights, online, where (the exact folders / packages) and whether it can act or why not. Changes nothing.
    kind "keep": the standing keep-stopped. assume_rejected: asked before the rejection is saved, so a PC counts as
    rejected unless its own decision says otherwise. deciding_for: the decision being saved is that PC's own, so its
    current own decision (e.g. an earlier "allowed") does not count."""
    from grc.modules.ai_inventory import pc_block
    key = targets.check(target_type, key)
    if kind not in PLAN_KINDS:
        raise ValueError(f"kind must be one of {', '.join(PLAN_KINDS)}")
    if target_type in browser.TYPES:
        return _browser_plan(db, tenant_id, target_type, key, asset_ids, kind, assume_rejected, deciding_for)
    now = datetime.utcnow()
    found = targets.pcs_with(db, tenant_id, target_type, key, asset_ids)
    settings = decisions._tenant_settings(db, tenant_id)
    agents = pc_block._agents_by_asset(db, tenant_id, [h.id for h, _ in found])
    is_ai = target_type == "ai"
    if is_ai:
        from grc.modules.ai_inventory.approval import approval_map
        on, unix_on, amap = pc_block.enabled(db, tenant_id), pc_block.unix_enabled(db, tenant_id), approval_map(db, tenant_id)
        general = SWITCH_OFF if not on else None if pc_block._blockable(key) else NO_PROGRAM
    else:
        on, unix_on, amap = True, True, None
        rows = decisions._rows(db, tenant_id, [key])
        general = None
    checks: Dict[int, SoftwareAction] = {}
    if kind == "uninstall":
        general = UNINSTALL_SOFTWARE if is_ai else UNINSTALL_OFF if not uninstall_on(settings) else None
        checks = _checks(db, tenant_id, target_type, key, [h.id for h, _ in found], now)
    from . import agentless
    pcs = []
    for h, snap in sorted(found, key=lambda f: (f[0].host_name or f[0].name or "").lower()):
        ag = agents.get(h.id)
        via = "agent" if ag else None
        if ag is None:
            via, _t, _p, why_less = agentless.method(db, h)
            if via == "agent":
                via, why_less = None, AGENT_INACTIVE
            elif via == "agentless" and is_ai:
                why_less = agentless.AGENTLESS_AI
        if is_ai:
            dec, own = pc_block._decision(amap, key, h.id), amap.get((key, h.id))
            rejected = (dec is not None and dec.status == "rejected") or (
                assume_rejected and (own is None or own.status in ("rejected", "unreviewed") or h.id == deciding_for))
        else:
            dec = decisions.effective(rows, key, h.id)
            own = next((r for r in rows if r.asset_id == h.id), None)
            rejected = (dec is not None and dec.status == "rejected") or (
                assume_rejected and (own is None or own.status == "rejected" or h.id == deciding_for))
        where = [] if is_ai else snap["locations"] + snap["packages"]
        protected = why_protected(snap["name"], snap.get("publisher"), snap.get("locations") or [], settings)
        if ag is None:
            why = why_less
        elif kind == "keep" and is_ai:
            why = pc_block._cannot_block(ag, unix_on) or (NEEDS_ADMIN if ag.privileged is False else None)
        else:
            why = _why_agent(ag, is_ai and not unix_on, need_admin=kind != "preview")
        place = None if is_ai else (NO_LOCATION if not where else
                                    KEEP_PACKAGE if kind == "keep" and not snap["locations"] else None)
        not_rejected = OWN_ALLOWED if own is not None and own.status in ("allowed", "approved", "approved_with_conditions") \
            else NOT_REJECTED
        reason = general or protected or (None if rejected or kind == "preview" else not_rejected) or place or why
        note = (OLD_KEEP if kind == "keep" and is_ai and reason is None
                and pc_block._version_tuple(ag.agent_version) < pc_block.DENY_MIN else None)
        command = None
        if kind == "uninstall" and reason is None:
            res = (checks[h.id].result or {}) if h.id in checks else {}
            command = res.get("uninstall") or None
            reason = None if command else res.get("uninstall_why") or CHECK_FIRST
        pcs.append({"host_asset_id": h.id, "host_name": h.host_name or h.name, "via": via,
                    "os_family": (ag.os_family if ag else h.os_family), "agent_version": ag.agent_version if ag else None,
                    "privileged": ag.privileged if ag else None, "online": _online(ag, now), "where": where,
                    "versions": snap.get("versions") or [], "can": reason is None, "reason": reason, "note": note, "command": command,
                    "protected": bool(protected)})
    return {"target_type": target_type, "key": key, "name": targets.display_name(target_type, key, found),
            "enabled": on, "signing": signing.private_key() is not None,
            "can_act": sum(p["can"] for p in pcs), "pcs": pcs}


# ─── request (admin) ─────────────────────────────────────────────────────────

def _checks(db: Session, tenant_id: int, target_type: str, key: str, asset_ids: List[int],
            now: datetime) -> Dict[int, SoftwareAction]:
    """The newest finished check (preview) per PC from the last 24 hours."""
    if not asset_ids:
        return {}
    rows = (db.query(SoftwareAction).filter(SoftwareAction.tenant_id == tenant_id, SoftwareAction.target_type == target_type,
                                            SoftwareAction.target_key == key, SoftwareAction.kind == "preview",
                                            SoftwareAction.state == "done", SoftwareAction.asset_id.in_(asset_ids),
                                            SoftwareAction.finished_at >= now - CHECK_VALID)
            .order_by(SoftwareAction.id.desc()).all())
    out: Dict[int, SoftwareAction] = {}
    for r in rows:
        out.setdefault(r.asset_id, r)
    return out


def _browser_plan(db: Session, tenant_id: int, target_type: str, key: str, asset_ids, kind: str,
                  assume_rejected: bool, deciding_for: Optional[int] = None) -> Dict[str, Any]:
    """A website / extension: blocked by browser policy on every PC the decision covers (browser.py)."""
    if kind != "keep":
        raise ValueError(BROWSER_ONLY_KEEP)
    rows = decisions._rows(db, tenant_id, [key])

    def not_rejected(asset_id: int) -> Optional[str]:
        """None when the decision covers this PC, else why not."""
        d = decisions.effective(rows, key, asset_id)
        own = next((r for r in rows if r.asset_id == asset_id), None)
        if (d is not None and d.status == "rejected") or (
                assume_rejected and (own is None or own.status == "rejected" or asset_id == deciding_for)):
            return None
        return OWN_ALLOWED if own is not None and own.status == "allowed" else NOT_REJECTED
    pcs = browser.plan_pcs(db, tenant_id, key, asset_ids, not_rejected)
    return {"target_type": target_type, "key": key, "name": browser.display_name(db, tenant_id, key),
            "enabled": True, "signing": signing.private_key() is not None,
            "can_act": sum(p["can"] for p in pcs), "pcs": pcs}


def request(db: Session, tenant_id: int, user_id: Optional[int], target_type: str, key: str, kind: str,
            asset_ids: Optional[List[int]] = None, confirm: Optional[str] = None) -> Dict[str, Any]:
    """Queue `kind` for every PC that has the target (or the given ones). PCs that cannot act get a row with the
    reason, so the screen shows them. Uninstall: needs the organization's switch, the item's name as confirmed by the
    admin, and sends each PC the exact command its check showed (signed; the PC runs only that). Audit-logged.
    Commits."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if target_type in browser.TYPES:
        raise ValueError(BROWSER_ONLY_KEEP)
    if signing.private_key() is None:
        raise ValueError(NO_KEY)
    if asset_ids is not None and len(asset_ids) > MAX_PCS:
        raise ValueError(f"At most {MAX_PCS} PCs at a time.")
    p = plan(db, tenant_id, target_type, key, asset_ids, kind=kind)
    key = p["key"]
    if not p["enabled"]:
        raise ValueError(SWITCH_OFF)
    if not p["pcs"]:
        raise ValueError("No PC has it now.")
    if kind == "uninstall":
        if target_type != "software":
            raise ValueError(UNINSTALL_SOFTWARE)
        if not uninstall_on(decisions._tenant_settings(db, tenant_id)):
            raise ValueError(UNINSTALL_OFF)
        if (confirm or "").strip() != p["name"].strip():
            raise ValueError(CONFIRM)
    if len(p["pcs"]) > MAX_PCS:
        raise ValueError(f"{len(p['pcs'])} PCs have it; pick at most {MAX_PCS} at a time.")
    now = datetime.utcnow()
    ids = [pc["host_asset_id"] for pc in p["pcs"]]
    # the same action on the same PCs: one a minute (a double click, a script); other PCs may be sent right away
    recent = (db.query(SoftwareAction.id).filter(SoftwareAction.tenant_id == tenant_id, SoftwareAction.target_key == key,
                                                  SoftwareAction.target_type == target_type, SoftwareAction.kind == kind,
                                                  SoftwareAction.requested_at > now - RATE_WINDOW,
                                                  SoftwareAction.asset_id.in_(ids)).first())
    if recent is not None:
        raise ValueError("This was just sent. Wait a minute before sending it again.")
    from grc.modules.ai_inventory.pc_block import _agents_by_asset
    agents = _agents_by_asset(db, tenant_id, ids)
    snaps = {h.id: s for h, s in targets.pcs_with(db, tenant_id, target_type, key, ids)}
    rows = []
    for pc in p["pcs"]:
        ag = agents.get(pc["host_asset_id"])
        snap = snaps.get(pc["host_asset_id"])
        if snap and kind == "uninstall" and pc["can"]:
            snap = {**snap, "expect": pc["command"]}
        row = SoftwareAction(tenant_id=tenant_id, asset_id=pc["host_asset_id"], target_type=target_type, target_key=key,
                             target_name=p["name"][:255], target=targets.canonical(snap) if snap else None, kind=kind,
                             via=pc["via"] if pc["can"] else None,
                             state="queued" if pc["can"] else "needs_admin" if pc["reason"] == NEEDS_ADMIN else "not_supported",
                             detail=None if pc["can"] else pc["reason"], agent_id=ag.id if ag else None,
                             requested_by=user_id, requested_at=now, expires_at=now + EXPIRES[kind],
                             finished_at=None if pc["can"] else now)
        db.add(row)
        rows.append(row)
    db.flush()
    from . import agentless
    for r in rows:
        if r.via == "agentless" and r.state == "queued":
            agentless.sign_row(r)
    from grc.rich_audit import write_rich_audit_log
    queued = [r for r in rows if r.state == "queued"]
    verb = {"stop": "Stop", "uninstall": "Uninstall"}.get(kind, "Check (preview)")
    write_rich_audit_log(db=db, tenant_id=tenant_id, user_id=user_id, action="software_enforce.action_requested",
                         resource_type="software_action", resource_id=rows[0].id, resource_name=p["name"],
                         resource_url="/assets",
                         summary=f"{verb} {p['name']} on {len(queued)} of {len(rows)} PCs",
                         after={"kind": kind, "queued": len(queued), "not_possible": len(rows) - len(queued)},
                         snapshot={"target_type": target_type, "target_key": key, "asset_ids": [r.asset_id for r in rows],
                                   "action_ids": [r.id for r in rows]})
    db.commit()
    agentless.submit(db, [r.id for r in queued if r.via == "agentless"])
    names = {pc["host_asset_id"]: pc["host_name"] for pc in p["pcs"]}
    return {"target_type": target_type, "key": key, "kind": kind, "queued": len(queued),
            "not_possible": len(rows) - len(queued), "actions": [_view(r, names) for r in rows]}


# ─── the agent side ──────────────────────────────────────────────────────────

def _expire(rows: List[SoftwareAction], now: datetime) -> None:
    for r in rows:
        if r.state in OPEN and r.expires_at <= now:
            r.state, r.detail, r.finished_at = "expired", EXPIRED, now


def still_wanted(db: Session, r: SoftwareAction) -> bool:
    """Still rejected on this PC, not protected, (AI) switch on. Admin rights are left to the PC (it answers
    needs_admin), so a heartbeat that has not come yet never cancels anything."""
    # uninstall: still rejected, not protected and the switch still on (the PC checks the command itself)
    kind = "stop" if r.kind == "uninstall" else r.kind if r.kind in PLAN_KINDS else "keep"
    if r.kind == "uninstall" and not uninstall_on(decisions._tenant_settings(db, r.tenant_id)):
        return False
    p = plan(db, r.tenant_id, r.target_type, r.target_key, [r.asset_id], kind=kind)["pcs"]
    return bool(p) and (p[0]["can"] or p[0]["reason"] == NEEDS_ADMIN)


def for_agent(db: Session, agent) -> Optional[List[Dict[str, Any]]]:
    """The job poll's "sw_actions" for this agent: open, unexpired actions of its PC, signed. None (field left out)
    for an agent older than 1.5.4, without a PC, or when the server cannot sign. Marks them "sent" and commits."""
    from grc.modules.ai_inventory.pc_block import _version_tuple
    if not agent.asset_id or _version_tuple(agent.agent_version) < ACTION_MIN or signing.private_key() is None:
        return None
    if not agent.api_token_hash:
        return None
    now = datetime.utcnow()
    rows = (db.query(SoftwareAction).filter(SoftwareAction.tenant_id == agent.tenant_id,
                                            SoftwareAction.asset_id == agent.asset_id, SoftwareAction.state.in_(OPEN),
                                            SoftwareAction.via == "agent")
            .order_by(SoftwareAction.id).limit(MAX_PER_POLL * 5).all())
    if not rows:
        return []
    _expire(rows, now)
    seen: Dict[tuple, bool] = {}
    for r in rows:
        if r.state not in OPEN:
            continue
        k = (r.target_type, r.target_key, r.kind)
        if k not in seen:
            seen[k] = still_wanted(db, r)
        if not seen[k]:
            r.state, r.detail, r.finished_at = "cancelled", CANCELLED, now
    out = []
    for r in [r for r in rows if r.state in OPEN][:MAX_PER_POLL]:
        exp = signing.ts(r.expires_at)
        tj = r.target or ""
        out.append({"id": r.id, "kind": r.kind, "type": r.target_type, "key": r.target_key, "name": r.target_name,
                    "asset_id": r.asset_id, "target": tj, "expires_at": exp,
                    "sig": signing.sign(signing.action_message(r.id, agent.api_token_hash, r.asset_id, r.kind,
                                                               r.target_type, r.target_key, tj, exp))})
        if r.state == "queued":
            r.state, r.sent_at, r.agent_id = "sent", now, agent.id
    db.commit()
    return out


def _int(v: Any) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10_000_000 else None


def _preview_lists(raw: Dict[str, Any]) -> Dict[str, Any]:
    """A preview's exact list of what stopping would touch (full paths: shown to the admin only)."""
    files = [str(f)[:400] for f in raw.get("files") or [] if isinstance(f, str) and f][:MAX_FILES]
    procs = [{"pid": _int(p.get("pid")), "path": str(p.get("path") or "")[:400]}
             for p in raw.get("processes") or [] if isinstance(p, dict) and _int(p.get("pid")) is not None][:MAX_PROCS]
    return {"files": files, "processes": procs}


def record_results(db: Session, agent, results: Iterable[Dict[str, Any]]) -> int:
    """Store what the agent did with each action of its own PC; audit-log each. Unknown ids, another PC's action,
    an unknown state or an action already finished are ignored. Commits."""
    if not agent.asset_id:
        return 0
    from grc.models import ITAsset
    host = db.query(ITAsset).filter(ITAsset.id == agent.asset_id, ITAsset.tenant_id == agent.tenant_id).first()
    pc = (host.host_name or host.name) if host else (agent.hostname or f"asset #{agent.asset_id}")
    n = 0
    for raw in list(results)[:MAX_PER_POLL * 5]:
        if not isinstance(raw, dict) or _int(raw.get("id")) is None or raw.get("state") not in RESULT_STATES:
            continue
        row = db.query(SoftwareAction).filter(SoftwareAction.id == raw["id"], SoftwareAction.tenant_id == agent.tenant_id,
                                              SoftwareAction.asset_id == agent.asset_id).first()
        # an action the agent got (sent) but answered after it expired here still ran: keep its real result
        if row is None or not (row.state in OPEN or (row.state == "expired" and row.sent_at is not None)):
            continue
        if isinstance(raw.get("privileged"), bool):
            agent.privileged = raw["privileged"]
        row.agent_id = agent.id
        store_result(db, row, raw, pc, agent_id=agent.id)
        n += 1
    db.commit()
    return n


VERBS = {"stop": "Stop", "preview": "Preview of stopping", "keep": "Keep stopped", "unkeep": "Allow again",
         "uninstall": "Uninstall"}


def store_result(db: Session, row: SoftwareAction, raw: Dict[str, Any], pc: str, agent_id: Optional[int] = None) -> None:
    """One PC's result for one action, the same for agent and agentless; audit-logged. The caller commits."""
    from grc.rich_audit import write_rich_audit_log
    row.state = raw["state"]
    row.detail = (str(raw.get("detail") or "").strip()[:500] or None)
    row.programs = signing.file_names(raw.get("programs"))
    result = {k: _int(raw.get(k)) for k in ("stopped", "still_running") if _int(raw.get(k)) is not None}
    result.update({k: raw[k] for k in ("privileged", "notice") if isinstance(raw.get(k), bool)})
    if row.kind == "preview":
        result.update(_preview_lists(raw))
    if row.kind in ("preview", "uninstall"):
        result.update({k: str(raw[k]).strip()[:600] for k in ("uninstall", "uninstall_why")
                       if isinstance(raw.get(k), str) and raw[k].strip()})
        code = raw.get("exit_code")
        if row.kind == "uninstall" and isinstance(code, int) and not isinstance(code, bool) and -2**31 <= code < 2**32:
            result["exit_code"] = code
    row.result = result
    row.finished_at = datetime.utcnow()
    db.flush()
    write_rich_audit_log(db=db, tenant_id=row.tenant_id, user_id=None, action="software_enforce.action_result",
                         resource_type="software_action", resource_id=row.id, resource_name=row.target_name,
                         resource_url=f"/assets/{row.asset_id}",
                         summary=f"{VERBS.get(row.kind, row.kind)} {row.target_name} on {pc}: {row.state}"
                                 + (f" ({row.detail})" if row.detail else ""),
                         after={"state": row.state, "detail": row.detail,
                                **{k: v for k, v in result.items() if k not in ("files", "processes")}},
                         snapshot={"target_type": row.target_type, "target_key": row.target_key, "asset_id": row.asset_id,
                                   "agent_id": agent_id, "via": row.via, "kind": row.kind, "programs": row.programs})


# ─── what the screen shows ───────────────────────────────────────────────────

def _view(r: SoftwareAction, names: Dict[int, Optional[str]]) -> Dict[str, Any]:
    return {"id": r.id, "host_asset_id": r.asset_id, "host_name": names.get(r.asset_id), "target_type": r.target_type,
            "key": r.target_key, "name": r.target_name, "kind": r.kind, "via": r.via, "state": r.state,
            "detail": r.detail or (WAITING if r.state in OPEN else None), "programs": r.programs or [],
            "result": r.result or {}, "requested_by": r.requested_by,
            "requested_at": signing.ts(r.requested_at) if r.requested_at else None,
            "finished_at": signing.ts(r.finished_at) if r.finished_at else None, "expires_at": signing.ts(r.expires_at)}


def status(db: Session, tenant_id: int, target_type: Optional[str] = None, key: Optional[str] = None,
           asset_id: Optional[int] = None, history: bool = False) -> Dict[str, Any]:
    """For one target, one PC, or (history) every action newest first: the newest action of each kind on each PC
    (history: all of them, up to 500). Expires what is overdue."""
    q = db.query(SoftwareAction).filter(SoftwareAction.tenant_id == tenant_id)
    if target_type:
        q = q.filter(SoftwareAction.target_type == target_type)
    if key:
        q = q.filter(SoftwareAction.target_key == key.strip().lower())
    if asset_id is not None:
        q = q.filter(SoftwareAction.asset_id == asset_id)
    rows = q.order_by(SoftwareAction.id.desc()).limit(500 if history else 2000).all()
    now = datetime.utcnow()
    if any(r.state in OPEN and r.expires_at <= now for r in rows):
        _expire(rows, now)
        db.commit()
    if not history:
        newest: Dict[tuple, SoftwareAction] = {}
        for r in rows:
            newest.setdefault((r.asset_id, r.target_type, r.target_key, r.kind), r)
        rows = list(newest.values())
    from grc.models import ITAsset
    ids = sorted({r.asset_id for r in rows})
    names = {a.id: (a.host_name or a.name) for a in
             db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id.in_(ids)).all()} if ids else {}
    out = [_view(r, names) for r in rows]
    if not history:
        out.sort(key=lambda v: ((v["host_name"] or "").lower(), v["key"], v["kind"]))
    return {"actions": out}


# ─── the preset role ─────────────────────────────────────────────────────────

ROLE_NAME = "Software Enforcement"
ROLE_PERMISSIONS = ("assets:software_enforcement:enforce", "assets:asset_inventory:view", "assets:ai_governance:view")


def seed_role(db: Session, tenant_id: int) -> None:
    """The preset "Software Enforcement" role (idempotent, like helpdesk_native.itsm_seed.seed_hd_roles): give it to
    people who may reject software and act on it on PCs without being Administrators."""
    from grc.models import Role, RolePermission
    from grc.routers.admin_router import _get_or_create_permission
    role = db.query(Role).filter(Role.tenant_id == tenant_id, Role.name == ROLE_NAME).first()
    if role is None:
        role = Role(tenant_id=tenant_id, name=ROLE_NAME, is_system_role=False,
                    description="Reject software found on PCs, stop it and keep it stopped (asset Software tab, "
                                "Software register, AI tools).")
        db.add(role)
        db.flush()
    linked = {rp.permission_id for rp in db.query(RolePermission).filter(RolePermission.role_id == role.id).all()}
    for name in ROLE_PERMISSIONS:
        perm = _get_or_create_permission(db, name)
        if perm and perm.id not in linked:
            db.add(RolePermission(role_id=role.id, permission_id=perm.id))
            linked.add(perm.id)
    db.commit()
