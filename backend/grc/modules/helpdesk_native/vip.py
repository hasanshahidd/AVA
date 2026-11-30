"""VIP requesters (r3-assign).

A customer or a contact can be flagged VIP (grc_hd_customer.is_vip / grc_hd_contact.is_vip,
boot-healed by itsm_seed; set on Help Desk -> Customers / Contacts, edit form). A ticket's
requester is VIP when its linked customer is VIP, or a VIP contact's email is the ticket's
contact or raised_by address. The ticket header shows a VIP chip (detail_block) and the
escalation rules offer the condition "Requester is VIP" (escalation_rules.matches).
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import HDContact, HDCustomer
from .audit import hd_audit


def lookup(db: Session, tid: int) -> tuple:
    """(VIP customer ids, VIP contact emails lower-cased) for the tenant: two queries,
    reused for every ticket the escalation sweep checks."""
    customers = {i for (i,) in db.query(HDCustomer.id)
                 .filter(HDCustomer.tenant_id == tid, HDCustomer.is_vip.is_(True)).all()}
    emails = {e for (e,) in db.query(func.lower(HDContact.email_id))
              .filter(HDContact.tenant_id == tid, HDContact.is_vip.is_(True)).all() if e}
    return customers, emails


def why_vip(ticket, vips: tuple) -> Optional[str]:
    """'customer' / 'contact' when the ticket's requester is VIP, else None."""
    customers, emails = vips
    if ticket.customer_id and ticket.customer_id in customers:
        return "customer"
    if {(ticket.contact or "").strip().lower(), (ticket.raised_by or "").strip().lower()} & emails:
        return "contact"
    return None


def detail_block(db: Session, tid: int, ticket) -> Optional[dict]:
    """Ticket header chip: {"via": "customer" | "contact", "label": ...} or None."""
    via = why_vip(ticket, lookup(db, tid))
    if via == "customer":
        c = db.query(HDCustomer.customer_name).filter(HDCustomer.id == ticket.customer_id,
                                                      HDCustomer.tenant_id == tid).scalar()
        return {"via": via, "label": f"VIP customer {c}" if c else "VIP customer"}
    return {"via": via, "label": "VIP contact"} if via else None


def set_flag(db: Session, tid: int, row, value, *, entity: str, actor: Optional[str]) -> None:
    """Write is_vip from an edit form (None = untouched) and audit a real change. Caller commits."""
    if value is None or bool(value) == bool(row.is_vip):
        return
    before = bool(row.is_vip)
    row.is_vip = bool(value)
    if row.id is None:
        db.flush()
    hd_audit(db, tenant_id=tid, actor_email=actor, action=f"{entity}.vip", entity=entity, entity_id=row.id,
             before={"is_vip": before}, after={"is_vip": row.is_vip})
