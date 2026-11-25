"""Contract management service: validation, effective status, Help Desk coverage,
the contract SLA override and renewal alerts.

Coverage of a ticket (most specific first):
  asset       the ticket's CI is linked to an asset the contract lists
  customer    contract.customer_id == ticket.customer_id
  department  contract.department_id == ticket.department_id
Only contracts whose effective status is active / expiring_soon cover anything.

SLA override: the first covering customer/internal contract (in the order above)
whose SLA is enabled and defines the ticket's priority wins. Supplier contracts are
underpinning contracts: shown to the agent, never driving the ticket clock.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from grc.models import ITAsset
from grc.models._34_workflow_automation_engine_standalone_config_driven import WorkflowNotification
from grc.models._60_helpdesk_native_models import (
    HDCustomer, HDDepartment, HDServiceLevelAgreement,
)
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem

from .models import Contract, ContractAsset

KINDS = ("customer", "internal", "supplier")
CONTRACT_TYPES = ("support", "maintenance", "managed_service", "warranty", "license", "other")
STORED_STATUSES = ("draft", "active", "terminated")
LIVE = ("active", "expiring_soon")
COVER_ORDER = {"asset": 0, "customer": 1, "department": 2}

_TEXT = ("reference", "title", "supplier_name", "supplier_contact", "supplier_email",
         "supplier_phone", "support_reference", "supplier_terms", "currency", "notes")
_DATES = ("start_date", "end_date")
_INTS = ("customer_id", "department_id", "sla_id", "owner_user_id", "notice_days")


def _now() -> datetime:
    return datetime.utcnow()


# ── coercion / validation ───────────────────────────────────────────────────

def _date(v) -> Optional[datetime]:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v)[:19])
    except ValueError:
        raise ValueError(f"Invalid date: {v!r} (use YYYY-MM-DD).")


def _int(name, v) -> Optional[int]:
    if v in (None, ""):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number.")


def _apply(row: Contract, data: Dict[str, Any]) -> None:
    for k in _TEXT:
        if k in data:
            v = data[k]
            setattr(row, k, (str(v).strip() or None) if v is not None else None)
    for k in _DATES:
        if k in data:
            setattr(row, k, _date(data[k]))
    for k in _INTS:
        if k in data:
            setattr(row, k, _int(k, data[k]))
    if "kind" in data:
        row.kind = str(data["kind"] or "").strip().lower()
    if "contract_type" in data:
        row.contract_type = str(data["contract_type"] or "support").strip().lower()
    if "status" in data:
        row.status = str(data["status"] or "active").strip().lower()
    if "auto_renew" in data:
        row.auto_renew = bool(data["auto_renew"])
    if "value" in data:
        v = data["value"]
        try:
            row.value = float(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            raise ValueError("value must be a number.")


def _owned(db: Session, model, tid: int, rid: Optional[int]) -> bool:
    return rid is None or db.query(model.id).filter(model.id == rid, model.tenant_id == tid).first() is not None


def _validate(db: Session, tid: int, row: Contract) -> None:
    if not row.reference:
        raise ValueError("reference (contract number) is required.")
    if not row.title:
        raise ValueError("title is required.")
    if row.kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}.")
    if row.contract_type not in CONTRACT_TYPES:
        raise ValueError(f"contract_type must be one of {', '.join(CONTRACT_TYPES)}.")
    if row.status not in STORED_STATUSES:
        raise ValueError(f"status must be one of {', '.join(STORED_STATUSES)}.")
    if row.start_date and row.end_date and row.end_date < row.start_date:
        raise ValueError("end_date is before start_date.")
    if row.notice_days is None or row.notice_days < 0:
        row.notice_days = 30
    if row.kind == "supplier":
        if not row.supplier_name:
            raise ValueError("supplier_name is required for a supplier contract.")
        if row.sla_id:
            raise ValueError("A supplier contract cannot carry a Help Desk SLA (it is the vendor's "
                             "commitment to you); record its terms in supplier_terms instead.")
    if row.kind == "customer" and not row.customer_id:
        raise ValueError("A customer contract needs a customer.")
    if row.kind == "internal" and not row.department_id:
        raise ValueError("An internal (OLA) contract needs a department.")
    if not _owned(db, HDCustomer, tid, row.customer_id):
        raise ValueError("Unknown customer.")
    if not _owned(db, HDDepartment, tid, row.department_id):
        raise ValueError("Unknown department.")
    if not _owned(db, HDServiceLevelAgreement, tid, row.sla_id):
        raise ValueError("Unknown SLA.")
    dup = (db.query(Contract.id)
           .filter(Contract.tenant_id == tid, Contract.reference == row.reference, Contract.id != (row.id or 0))
           .first())
    if dup:
        raise ValueError(f"Contract reference {row.reference!r} already exists.")


def _set_assets(db: Session, tid: int, row: Contract, asset_ids: Iterable[Any]) -> None:
    ids = sorted({_int("asset_ids", a) for a in (asset_ids or []) if a not in (None, "")})
    if ids:
        found = {r[0] for r in db.query(ITAsset.id).filter(ITAsset.id.in_(ids), ITAsset.tenant_id == tid)}
        missing = [i for i in ids if i not in found]
        if missing:
            raise ValueError(f"Unknown asset id(s): {missing}.")
    db.query(ContractAsset).filter(ContractAsset.contract_id == row.id).delete(synchronize_session=False)
    for aid in ids:
        db.add(ContractAsset(tenant_id=tid, contract_id=row.id, asset_id=aid))


# ── effective status ────────────────────────────────────────────────────────

def _next_end(c: Contract, now: datetime) -> Optional[datetime]:
    """End of the current term. An auto-renewing contract past its end rolls forward
    by its own term length (start->end) until the end is in the future."""
    end = c.end_date
    if not end or not c.auto_renew or end > now:
        return end
    term = (end - c.start_date) if c.start_date and end > c.start_date else timedelta(days=365)
    while end <= now:
        end += term
    return end


def effective_status(c: Contract, now: Optional[datetime] = None) -> str:
    now = now or _now()
    if c.status in ("draft", "terminated"):
        return c.status
    if c.start_date and c.start_date > now:
        return "pending"
    end = _next_end(c, now)
    if end is None:
        return "active"
    if end <= now:
        return "expired"
    if end <= now + timedelta(days=c.notice_days or 0):
        return "expiring_soon"
    return "active"


def _row(db: Session, c: Contract, now: datetime, assets: Optional[list] = None) -> dict:
    nxt = _next_end(c, now)
    out = {k: getattr(c, k) for k in ("id", "reference", "title", "kind", "contract_type", "customer_id",
                                      "department_id", "supplier_name", "supplier_contact", "supplier_email",
                                      "supplier_phone", "support_reference", "supplier_terms", "sla_id",
                                      "auto_renew", "notice_days", "value", "currency", "owner_user_id",
                                      "status", "notes")}
    for k in ("start_date", "end_date", "created_at", "updated_at"):
        v = getattr(c, k)
        out[k] = v.isoformat() if v else None
    out["next_end_date"] = nxt.isoformat() if nxt else None
    out["days_left"] = (nxt - now).days if nxt else None
    out["effective_status"] = effective_status(c, now)
    if assets is not None:
        out["assets"] = assets
    return out


def _assets_of(db: Session, ids: List[int]) -> Dict[int, list]:
    res: Dict[int, list] = {i: [] for i in ids}
    if not ids:
        return res
    q = (db.query(ContractAsset.contract_id, ITAsset.id, ITAsset.name)
         .join(ITAsset, ITAsset.id == ContractAsset.asset_id)
         .filter(ContractAsset.contract_id.in_(ids))
         .order_by(ITAsset.name))
    for cid, aid, name in q:
        res[cid].append({"id": aid, "name": name})
    return res


# ── CRUD ────────────────────────────────────────────────────────────────────

def _get(db: Session, tid: int, cid: int) -> Contract:
    c = db.query(Contract).filter(Contract.id == cid, Contract.tenant_id == tid).first()
    if not c:
        raise LookupError("Contract not found.")
    return c


def create_contract(db: Session, tid: int, data: Dict[str, Any], user: Optional[str] = None) -> Contract:
    row = Contract(tenant_id=tid, kind="supplier", contract_type="support", status="active",
                   notice_days=30, currency="USD", auto_renew=False, created_by=user)
    _apply(row, data)
    _validate(db, tid, row)
    db.add(row)
    db.flush()
    _set_assets(db, tid, row, data.get("asset_ids"))
    db.commit()
    return row


def update_contract(db: Session, tid: int, cid: int, data: Dict[str, Any]) -> Contract:
    row = _get(db, tid, cid)
    _apply(row, data)
    _validate(db, tid, row)
    if "asset_ids" in data:
        _set_assets(db, tid, row, data.get("asset_ids"))
    if "end_date" in data or "notice_days" in data:
        row.last_alert_at = None      # a new term gets a fresh renewal alert
    db.commit()
    return row


def delete_contract(db: Session, tid: int, cid: int) -> None:
    row = _get(db, tid, cid)
    db.query(ContractAsset).filter(ContractAsset.contract_id == row.id).delete(synchronize_session=False)
    db.delete(row)
    db.commit()


def get_contract(db: Session, tid: int, cid: int) -> dict:
    c = _get(db, tid, cid)
    return _row(db, c, _now(), _assets_of(db, [c.id])[c.id])


def list_contracts(db: Session, tid: int) -> List[dict]:
    rows = db.query(Contract).filter(Contract.tenant_id == tid).order_by(Contract.end_date.asc().nullslast(),
                                                                          Contract.id.asc()).all()
    assets = _assets_of(db, [c.id for c in rows])
    now = _now()
    return [_row(db, c, now, assets[c.id]) for c in rows]


def summary(db: Session, tid: int) -> dict:
    now = _now()
    out = {"total": 0, "active": 0, "expiring_soon": 0, "expired": 0, "pending": 0,
           "draft": 0, "terminated": 0}
    for c in db.query(Contract).filter(Contract.tenant_id == tid):
        out["total"] += 1
        out[effective_status(c, now)] += 1
    return out


# ── Help Desk coverage ──────────────────────────────────────────────────────

def _covering(db: Session, ticket) -> List[tuple]:
    """[(covers_by, Contract)] for live contracts covering the ticket, most specific first."""
    tid = ticket.tenant_id
    now = _now()
    found: Dict[int, tuple] = {}

    asset_id = None
    if getattr(ticket, "ci_id", None):
        r = db.query(HDConfigurationItem.ava_asset_id).filter(
            HDConfigurationItem.id == ticket.ci_id, HDConfigurationItem.tenant_id == tid).first()
        asset_id = r[0] if r else None
    if asset_id:
        q = (db.query(Contract).join(ContractAsset, ContractAsset.contract_id == Contract.id)
             .filter(Contract.tenant_id == tid, ContractAsset.asset_id == asset_id))
        for c in q:
            found.setdefault(c.id, ("asset", c))
    if getattr(ticket, "customer_id", None):
        for c in db.query(Contract).filter(Contract.tenant_id == tid, Contract.customer_id == ticket.customer_id):
            found.setdefault(c.id, ("customer", c))
    if getattr(ticket, "department_id", None):
        for c in db.query(Contract).filter(Contract.tenant_id == tid,
                                           Contract.department_id == ticket.department_id):
            found.setdefault(c.id, ("department", c))

    live = [(by, c) for by, c in found.values() if effective_status(c, now) in LIVE]
    live.sort(key=lambda t: (COVER_ORDER[t[0]], -(t[1].start_date or datetime.min).toordinal(), t[1].id))
    return live


def contracts_for_ticket(db: Session, ticket) -> List[dict]:
    now = _now()
    return [dict(_row(db, c, now), covers_by=by) for by, c in _covering(db, ticket)]


def contract_sla_for_ticket(db: Session, ticket) -> Optional[HDServiceLevelAgreement]:
    """The SLA a covering customer/internal contract imposes on this ticket, or None.
    Called first by helpdesk_native.sla._get_sla."""
    for _by, c in _covering(db, ticket):
        if c.kind == "supplier" or not c.sla_id:
            continue
        s = db.query(HDServiceLevelAgreement).filter(
            HDServiceLevelAgreement.id == c.sla_id, HDServiceLevelAgreement.tenant_id == ticket.tenant_id).first()
        if not s or not s.enabled:
            continue
        if ticket.priority_id and not any(p.priority_id == ticket.priority_id for p in s.priorities):
            continue
        return s
    return None


def contracts_for_asset(db: Session, tid: int, asset_id: int) -> List[dict]:
    now = _now()
    q = (db.query(Contract).join(ContractAsset, ContractAsset.contract_id == Contract.id)
         .filter(Contract.tenant_id == tid, ContractAsset.asset_id == asset_id))
    return [_row(db, c, now) for c in q]


# ── renewal alerts ──────────────────────────────────────────────────────────

def _notify(db: Session, tid: int, user_id: int, cid: int, *, subject: str, message: str) -> None:
    """Bell + email through the Help Desk notifier when it exists (P1), else a bell row."""
    try:
        from grc.modules.helpdesk_native.notify import notify_users
    except ImportError:
        notify_users = None
    if notify_users is not None:
        notify_users(db, tid, subject=subject, message=message, user_ids=[user_id], kind="warning",
                     link_path="/helpdesk/contracts")
        return
    db.add(WorkflowNotification(tenant_id=tid, user_id=user_id, notification_type="warning",
                                subject=subject, message=message))


def send_renewal_alerts(db: Session, tid: Optional[int] = None) -> int:
    """One in-app alert to the owner per contract term once it enters its notice window.
    The daily task passes no tid: each tenant has its own DB, so every row is that tenant's."""
    now = _now()
    sent = 0
    q = db.query(Contract).filter(Contract.owner_user_id.isnot(None))
    if tid is not None:
        q = q.filter(Contract.tenant_id == tid)
    for c in q:
        if effective_status(c, now) != "expiring_soon":
            continue
        end = _next_end(c, now)
        window_start = end - timedelta(days=c.notice_days or 0)
        if c.last_alert_at and c.last_alert_at >= window_start:
            continue
        verb = "auto-renews" if c.auto_renew else "expires"
        _notify(db, c.tenant_id, c.owner_user_id, c.id,
                subject=f"Contract {c.reference} {verb} on {end:%d %b %Y}",
                message=f"'{c.title}' ({c.supplier_name or c.kind}) {verb} in {(end - now).days} days.")
        c.last_alert_at = now
        sent += 1
    db.commit()
    return sent
