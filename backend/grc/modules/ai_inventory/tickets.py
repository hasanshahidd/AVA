"""A rejected AI tool still found on a PC -> one Help Desk ticket per tool per PC, raised from its "Rejected AI tool"
finding through the vulnerability -> Help Desk path (itsm_service.push_finding: routed to the Security department,
then IT; linked to the finding by VulnTicketLink, so a rescan never raises it twice). The ticket asks for the tool to
be removed, with the PC, its users and the reason. It resolves with a note once a later scan no longer finds the tool
on the PC, or the tool is no longer rejected. Runs after the findings are written; a failure here never touches them."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List

logger = logging.getLogger(__name__)
RESOLVED_CODE = "Solved (permanently)"
SUBJECT = "Remove rejected AI tool {name} from {pc}"


def _native_conn(db, tenant_id: int, create: bool):
    """The tenant's in-app Help Desk anchor (the same one the finding's "Create Help Desk ticket" button uses)."""
    from grc.models import IntegrationConnection
    from grc.modules.vuln_management.routers.itsm import NATIVE_HELPDESK_TYPE, _helpdesk_conn
    conn = (db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id == tenant_id,
                                                   IntegrationConnection.integration_type == NATIVE_HELPDESK_TYPE,
                                                   IntegrationConnection.is_active.is_(True))
            .order_by(IntegrationConnection.id).first())
    if conn is None and create:
        conn = _helpdesk_conn(db, [tenant_id])
    return conn if conn is not None and conn.integration_type == NATIVE_HELPDESK_TYPE else None


def removal_steps(item: Dict[str, Any], pc: str) -> str:
    from .findings import rejection_reason
    name = item.get("name") or item["key"]
    users = ", ".join((item.get("users") or [])[:10]) or "every user of the PC"
    return "\n".join([
        f"1. Remove {name} from {pc} (uninstall the app, or remove the extension / CLI) for: {users}.",
        f"2. Why: {name} is rejected in AI inventory. Reason: {rejection_reason(item) or 'not given'}.",
        f"3. This ticket resolves by itself when a later scan no longer finds {name} on {pc}. "
        f"To allow the tool instead, change its decision in AI Observability > AI tools.",
    ])


def _raise(db, vuln, item: Dict[str, Any], pc: str, conn) -> None:
    from grc.models import HDTicket, VulnRemediationPlan
    from grc.services import itsm_service
    name = item.get("name") or item["key"]
    # a plan of our own first: push_finding then puts these steps in the ticket instead of "apply the vendor patch"
    if db.query(VulnRemediationPlan.id).filter(VulnRemediationPlan.vulnerability_id == vuln.id).first() is None:
        db.add(VulnRemediationPlan(tenant_id=vuln.tenant_id, vulnerability_id=vuln.id, fix_type="config",
                                   title=SUBJECT.format(name=name, pc=pc)[:255],
                                   summary=f"{name} is rejected in AI inventory and is still on {pc}. Remove it.",
                                   fix_artifact=removal_steps(item, pc),
                                   rationale="A rejected AI tool counts in the PC's risk until it is removed.",
                                   source="heuristic", status="recommended"))
        db.flush()
    out = itsm_service.push_finding(db, vuln, conn)
    if out.get("created") and out.get("external_ticket_id"):
        t = db.query(HDTicket).filter(HDTicket.tenant_id == vuln.tenant_id,
                                      HDTicket.id == int(out["external_ticket_id"])).first() \
            if str(out["external_ticket_id"]).isdigit() else None
        if t is not None:
            t.subject = SUBJECT.format(name=name, pc=pc)[:255]
    db.commit()


def _close(db, tenant_id: int, link, note: str) -> None:
    from grc.modules.helpdesk_native import tickets as hd
    r = hd.resolve(db, tenant_id, str(link.external_ticket_id), RESOLVED_CODE, note, system=True)
    if not r.get("ok"):
        logger.info("AI rejected-tool ticket %s not resolved: %s", link.external_ticket_id, r.get("error"))
    if link.resolved_at is None:     # resolve() reflects onto the link; also stop retrying a ticket a person closed
        link.resolved_at = datetime.utcnow()
    db.commit()


def sync_rejected_tickets(db, host, items: List[Dict[str, Any]], written: set) -> None:
    """Open a ticket for each rejected tool whose finding was just written on `host`; resolve the system-raised
    tickets of this host's tools that are gone or no longer rejected. `written` = the vuln_ids written now."""
    from grc.models import Vulnerability, VulnTicketLink
    from .findings import approval_status, vuln_id
    tid = host.tenant_id
    pc = host.host_name or host.ip_address or host.name or f"asset-{host.id}"
    by_vid = {vuln_id(host.id, "UNAPPROVED", it["key"]): it for it in items if it.get("key")}
    want = {v: it for v, it in by_vid.items()
            if v in written and it.get("status") != "removed" and approval_status(it) == "rejected"}
    conn = _native_conn(db, tid, create=bool(want))
    if conn is None:
        return
    vulns = {v.vuln_id: v for v in db.query(Vulnerability).filter(Vulnerability.tenant_id == tid,
                                                                    Vulnerability.vuln_id.in_(list(by_vid))).all()}
    live = {}
    if vulns:
        for link in db.query(VulnTicketLink).filter(VulnTicketLink.tenant_id == tid, VulnTicketLink.connection_id == conn.id,
                                                    VulnTicketLink.resolved_at.is_(None),
                                                    VulnTicketLink.vulnerability_id.in_([v.id for v in vulns.values()])).all():
            live[link.vulnerability_id] = link
    for vid, it in want.items():
        v = vulns.get(vid)
        if v is not None and v.id not in live:
            _raise(db, v, it, pc, conn)
    for vid, v in vulns.items():
        link = live.get(v.id)
        # only the tickets this raised (no person pushed them): a ticket someone opened by hand is theirs to close
        if vid in want or link is None or link.pushed_by_user_id is not None or not link.external_ticket_id:
            continue
        it = by_vid[vid]
        name = it.get("name") or it["key"]
        gone = it.get("status") == "removed" or vid not in written
        _close(db, tid, link, f"{name} is no longer found on {pc} by the latest scan." if gone and approval_status(it) == "rejected"
               else f"{name} is no longer rejected in AI inventory (decision now: {approval_status(it).replace('_', ' ').replace('unreviewed', 'not reviewed')}).")
