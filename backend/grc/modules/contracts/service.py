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

import math
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from grc.models import GRCUser, ITAsset, Team, TeamMember
from grc.models._60_helpdesk_native_models import (
    HDCustomer, HDDepartment, HDServiceLevelAgreement,
)
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem

from .models import Contract, ContractAsset, ContractDocument

KINDS = ("customer", "internal", "supplier")
CONTRACT_TYPES = ("support", "maintenance", "managed_service", "warranty", "license", "other")
STORED_STATUSES = ("draft", "active", "terminated")
LIVE = ("active", "expiring_soon")
COVER_ORDER = {"asset": 0, "customer": 1, "department": 2}

_TEXT = ("reference", "title", "supplier_name", "supplier_contact", "supplier_email",
         "supplier_phone", "support_reference", "supplier_terms", "currency", "notes", "po_number")
_DATES = ("start_date", "end_date", "po_date")
_INTS = ("customer_id", "department_id", "sla_id", "owner_user_id", "notice_days",
         "uc_response_minutes", "uc_resolve_minutes", "uc_calendar_sla_id")
RELATIONS = ("addendum", "renewal")
OWNER_TYPES = ("user", "team", "department")
OWNER_ROLES = ("accountable", "responsible")
CONTACT_KEYS = ("name", "email", "phone", "role")
DEFAULT_ALERT_DAYS = (90, 60, 30)
_PARTY = {"supplier": "supplier_name", "customer": "customer_id", "internal": "department_id"}
_MAX_DEPTH = 50   # a contract tree deeper than this is treated as corrupt
HOURS_PERIODS = ("one_off", "monthly", "yearly")
_MAX_HOURS = 100000
MAX_VALUE = 1_000_000_000_000   # a contract value above this is a typo, not a contract
MAX_NOTICE_DAYS = 3650
UC_FIELDS = ("uc_response_minutes", "uc_resolve_minutes", "uc_calendar_sla_id")
MAX_UC_MINUTES = 525600   # a year: a longer vendor target is a typo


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


def _contact(name: str, v) -> Optional[dict]:
    """{name, email, phone, role} -> trimmed strings (<=255), or None when all blank."""
    if v in (None, "", {}):
        return None
    if not isinstance(v, dict):
        raise ValueError(f"{name} must be an object with name/email/phone/role.")
    out = {k: str(v.get(k) or "").strip()[:255] for k in CONTACT_KEYS}
    if out["email"] and "@" not in out["email"]:
        raise ValueError(f"{name}: invalid email {out['email']!r}.")
    return out if any(out.values()) else None


def parse_alert_days(v) -> Optional[str]:
    """'90, 60,30' -> '90,60,30' (unique, descending, 1..3650 days, max 6). Blank -> None."""
    if v in (None, ""):
        return None
    parts = v if isinstance(v, (list, tuple)) else str(v).replace(";", ",").split(",")
    try:
        days = sorted({int(str(p).strip()) for p in parts if str(p).strip()}, reverse=True)
    except ValueError:
        raise ValueError("alert_days must be numbers of days, e.g. 90,60,30.")
    if not days:
        return None
    if len(days) > 6 or days[0] > 3650 or days[-1] < 1:
        raise ValueError("alert_days: up to 6 windows, each 1-3650 days.")
    return ",".join(str(d) for d in days)


def _windows(c: Contract) -> List[int]:
    return [int(d) for d in c.alert_days.split(",")] if c.alert_days else list(DEFAULT_ALERT_DAYS)


def _apply(row: Contract, data: Dict[str, Any]) -> None:
    for k in _TEXT:
        if k in data:
            v = data[k]
            setattr(row, k, (str(v).strip() or None) if v is not None else None)
    if "notes" in data:  # rte: notes are editor HTML; lazy import keeps the HD router out of load order
        from grc.modules.helpdesk_native.html_sanitize import clean_rich
        row.notes = clean_rich(row.notes)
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
            row.value = float(str(v).replace(",", "")) if v not in (None, "") else None
        except (TypeError, ValueError):
            raise ValueError("Value must be a number.")
    if "parent_id" in data:
        row.parent_id = _int("parent_id", data["parent_id"])
    if "relation" in data:
        row.relation = str(data["relation"] or "").strip().lower() or None
    for k in ("primary_contact", "secondary_contact"):
        if k in data:
            setattr(row, k, _contact(k, data[k]))
    if "alert_days" in data:
        row.alert_days = parse_alert_days(data["alert_days"])
    if "hours_total" in data:
        v = data["hours_total"]
        try:
            row.hours_total = float(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            raise ValueError("hours_total must be a number of hours.")
    if "hours_period" in data:
        row.hours_period = str(data["hours_period"] or "").strip().lower() or None
    if "hours_rollover" in data:
        row.hours_rollover = bool(data["hours_rollover"])
    for role in OWNER_ROLES:
        if f"{role}_type" not in data and f"{role}_id" not in data:
            continue
        typ = str(data.get(f"{role}_type", getattr(row, f"{role}_type")) or "").strip().lower() or None
        oid = _int(f"{role}_id", data.get(f"{role}_id", getattr(row, f"{role}_id")))
        setattr(row, f"{role}_type", typ)
        setattr(row, f"{role}_id", oid if typ else None)
        if role == "accountable":   # keep the legacy single-owner column in step
            row.owner_user_id = oid if typ == "user" else None


def _parent_of(db: Session, tid: int, pid: Optional[int]) -> Optional[Contract]:
    return db.query(Contract).filter(Contract.id == pid, Contract.tenant_id == tid).first() if pid else None


def _check_tree(db: Session, tid: int, row: Contract) -> Optional[Contract]:
    """The row's parent (tenant-scoped), refusing a parent that is the row itself or one
    of its own descendants. A child without a relation is an addendum."""
    if not row.parent_id:
        row.relation = None
        return None
    if row.id and row.parent_id == row.id:
        raise ValueError("A contract cannot be its own parent.")
    parent = _parent_of(db, tid, row.parent_id)
    if not parent:
        raise ValueError("Unknown parent contract.")
    node, depth = parent, 0
    while node is not None:
        if row.id and node.id == row.id:
            raise ValueError("That parent is a child of this contract (it would make a cycle).")
        depth += 1
        if depth > _MAX_DEPTH:
            raise ValueError("Contract tree is too deep.")
        node = _parent_of(db, tid, node.parent_id)
    row.relation = row.relation or "addendum"
    if row.relation not in RELATIONS:
        raise ValueError(f"relation must be one of {', '.join(RELATIONS)}.")
    return parent


def _inherit(row: Contract, parent: Contract, data: Dict[str, Any], creating: bool) -> None:
    """Blank party / dates on a child are taken from its parent (copied, so the child
    stands alone if the parent is later removed)."""
    if creating and "kind" not in data:
        row.kind = parent.kind
    fields = ["start_date", "end_date"]
    if parent.kind == row.kind and row.kind in _PARTY:
        fields.append(_PARTY[row.kind])
    for k in fields:
        if getattr(row, k) in (None, ""):
            setattr(row, k, getattr(parent, k))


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
    if row.start_date and row.end_date and row.end_date <= row.start_date:
        raise ValueError("The end date must be after the start date.")
    if row.value is not None:
        if not math.isfinite(row.value):
            raise ValueError("Value must be a number.")
        if row.value < 0:
            raise ValueError("Value can't be negative.")
        if row.value > MAX_VALUE:
            raise ValueError(f"Value is too large (the most is {MAX_VALUE:,}).")
    if row.po_number and len(row.po_number) > 120:
        raise ValueError("po_number can be at most 120 characters.")
    if row.notice_days is None:
        row.notice_days = 30
    elif not 0 <= row.notice_days <= MAX_NOTICE_DAYS:
        raise ValueError(f"Renewal alert must be 0 to {MAX_NOTICE_DAYS} days before the end date.")
    if row.kind == "supplier":
        if not row.supplier_name:
            raise ValueError("supplier_name is required for a supplier contract.")
        if row.sla_id:
            raise ValueError("A supplier contract cannot carry a Help Desk SLA (it is the vendor's "
                             "commitment to you); record its terms in supplier_terms instead.")
    _validate_uc(db, tid, row)
    if row.hours_total is not None:
        if row.kind == "supplier":
            raise ValueError("A supplier contract cannot carry a pre-paid hours bank (that is time "
                             "you sell to a customer or department).")
        if not 0 < row.hours_total <= _MAX_HOURS:
            raise ValueError(f"hours_total must be more than 0 and at most {_MAX_HOURS}.")
        row.hours_period = row.hours_period or "one_off"
        if row.hours_period not in HOURS_PERIODS:
            raise ValueError(f"hours_period must be one of {', '.join(HOURS_PERIODS)}.")
    else:
        row.hours_period = None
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
    for role in OWNER_ROLES:
        typ, oid = getattr(row, f"{role}_type"), getattr(row, f"{role}_id")
        if typ is None:
            continue
        if typ not in OWNER_TYPES:
            raise ValueError(f"{role}_type must be one of {', '.join(OWNER_TYPES)}.")
        if not oid or not _owner_exists(db, tid, typ, oid):
            raise ValueError(f"Unknown {role} {typ}.")
    dup = (db.query(Contract.id)
           .filter(Contract.tenant_id == tid, Contract.reference == row.reference, Contract.id != (row.id or 0))
           .first())
    if dup:
        raise ValueError(f"Contract reference {row.reference!r} already exists.")


def _validate_uc(db: Session, tid: int, row: Contract) -> None:
    """r18: underpinning-contract targets live on supplier contracts only (the vendor's clock)."""
    if row.kind != "supplier":
        if any(getattr(row, k) for k in UC_FIELDS):
            raise ValueError("Only a supplier contract carries underpinning response / resolve targets.")
        return
    for k in ("uc_response_minutes", "uc_resolve_minutes"):
        v = getattr(row, k)
        if v is not None and not 0 < v <= MAX_UC_MINUTES:
            raise ValueError(f"{k.replace('uc_', '').replace('_', ' ').capitalize()} must be 1 to "
                             f"{MAX_UC_MINUTES} minutes.")
    if not _owned(db, HDServiceLevelAgreement, tid, row.uc_calendar_sla_id):
        raise ValueError("Unknown SLA policy for the supplier's working hours.")


def _owner_exists(db: Session, tid: int, typ: str, oid: int) -> bool:
    if typ == "user":
        return db.query(GRCUser.id).filter(GRCUser.id == oid).first() is not None
    model = Team if typ == "team" else HDDepartment
    return _owned(db, model, tid, oid)


def owner_user_ids(db: Session, tid: int, typ: Optional[str], oid: Optional[int]) -> set:
    """The people behind an owner: the user; a team's lead + members; a department's
    default team's lead + members."""
    if not typ or not oid:
        return set()
    if typ == "user":
        return {oid}
    if typ == "department":
        d = db.query(HDDepartment.default_team_id).filter(HDDepartment.id == oid, HDDepartment.tenant_id == tid).first()
        oid = d[0] if d else None
    team = db.query(Team).filter(Team.id == oid, Team.tenant_id == tid).first() if oid else None
    if not team:
        return set()
    ids = {u for (u,) in db.query(TeamMember.user_id).filter(TeamMember.team_id == team.id)}
    return {i for i in ids | {team.lead_user_id} if i}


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


def days_left(c: Contract, end: Optional[datetime], now: datetime) -> Optional[int]:
    """Whole calendar days from today in the workspace time zone to `end` (a calendar date,
    never shifted): the one figure the Contracts list, its CSV and the expiry report show."""
    if not end:
        return None
    from ..report_scheduler import house_dates  # lazy: reporting helpers
    return (end.date() - house_dates.local_date(now, house_dates.session_tz(c))).days


def _row(db: Session, c: Contract, now: datetime, assets: Optional[list] = None) -> dict:
    nxt = _next_end(c, now)
    out = {k: getattr(c, k) for k in ("id", "reference", "title", "kind", "contract_type", "customer_id",
                                      "department_id", "supplier_name", "supplier_contact", "supplier_email",
                                      "supplier_phone", "support_reference", "supplier_terms", "sla_id",
                                      "auto_renew", "notice_days", "value", "currency", "owner_user_id",
                                      "status", "notes", "parent_id", "relation", "primary_contact",
                                      "secondary_contact", "responsible_type", "responsible_id",
                                      "hours_total", "hours_period", "hours_rollover", "po_number",
                                      *UC_FIELDS)}
    out["accountable_type"], out["accountable_id"] = _accountable(c)
    out["alert_days"] = ",".join(str(d) for d in _windows(c))
    for k in ("start_date", "end_date", "po_date", "created_at", "updated_at"):
        v = getattr(c, k)
        out[k] = v.isoformat() if v else None
    out["next_end_date"] = nxt.isoformat() if nxt else None
    out["days_left"] = days_left(c, nxt, now)
    out["effective_status"] = effective_status(c, now)
    if assets is not None:
        out["assets"] = assets
    return out


def _accountable(c: Contract) -> tuple:
    """(type, id). A legacy row with only owner_user_id reads as an accountable user."""
    if c.accountable_type:
        return c.accountable_type, c.accountable_id
    return ("user", c.owner_user_id) if c.owner_user_id else (None, None)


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


def build_contract(db: Session, tid: int, data: Dict[str, Any], user: Optional[str] = None) -> Contract:
    """Validate + add + flush, no commit (the bulk import runs many in one transaction)."""
    row = Contract(tenant_id=tid, kind="supplier", contract_type="support", status="active",
                   notice_days=30, currency="USD", auto_renew=False, created_by=user)
    _apply(row, data)
    parent = _check_tree(db, tid, row)
    if parent:
        _inherit(row, parent, data, creating=True)
    _validate(db, tid, row)
    db.add(row)
    db.flush()
    _set_assets(db, tid, row, data.get("asset_ids"))
    return row


def create_contract(db: Session, tid: int, data: Dict[str, Any], user: Optional[str] = None) -> Contract:
    row = build_contract(db, tid, data, user)
    db.commit()
    return row


def update_contract(db: Session, tid: int, cid: int, data: Dict[str, Any]) -> Contract:
    row = _get(db, tid, cid)
    allowance = (row.hours_total, row.hours_period)
    _apply(row, data)
    parent = _check_tree(db, tid, row)
    if parent:
        _inherit(row, parent, data, creating=False)
    _validate(db, tid, row)
    if "asset_ids" in data:
        _set_assets(db, tid, row, data.get("asset_ids"))
    if "end_date" in data or "notice_days" in data:
        row.last_alert_at = None      # a new term gets a fresh renewal alert
    if (row.hours_total, row.hours_period) != allowance:
        row.hours_alerts_sent = None  # a new allowance gets fresh 80% / 100% alerts
    db.commit()
    return row


def delete_contract(db: Session, tid: int, cid: int) -> None:
    row = _get(db, tid, cid)
    db.query(ContractAsset).filter(ContractAsset.contract_id == row.id).delete(synchronize_session=False)
    # children stand alone (they already carry copies of anything they inherited)
    db.query(Contract).filter(Contract.tenant_id == tid, Contract.parent_id == row.id).update(
        {Contract.parent_id: None, Contract.relation: None}, synchronize_session=False)
    keys = [k for (k,) in db.query(ContractDocument.storage_key).filter(
        ContractDocument.tenant_id == tid, ContractDocument.contract_id == row.id)]
    db.query(ContractDocument).filter(ContractDocument.contract_id == row.id).delete(synchronize_session=False)
    db.delete(row)
    db.commit()
    from .documents import remove_files   # after commit: a failed delete keeps its files
    remove_files(tid, keys)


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

def alert_recipients(db: Session, c: Contract) -> set:
    typ, oid = _accountable(c)
    return (owner_user_ids(db, c.tenant_id, typ, oid)
            | owner_user_ids(db, c.tenant_id, c.responsible_type, c.responsible_id))


def send_renewal_alerts(db: Session, tid: Optional[int] = None) -> int:
    """Bell + email to the accountable and responsible owners as a live contract's term
    end crosses each alert window (default 90/60/30 days). Each window fires once per
    term: the "<end>:<days>" key is kept in alerts_sent. A contract that first crosses
    several windows at once gets one alert (the nearest) and all of them are marked.
    The daily task passes no tid: each tenant has its own DB, so every row is that tenant's."""
    from grc.modules.helpdesk_native.notify import notify_users

    now = _now()
    sent = 0
    q = db.query(Contract)
    if tid is not None:
        q = q.filter(Contract.tenant_id == tid)
    for c in q:
        if effective_status(c, now) not in LIVE:
            continue
        end = _next_end(c, now)
        if end is None:
            continue
        crossed = [d for d in _windows(c) if end - now <= timedelta(days=d)]
        done = set(c.alerts_sent or [])
        keys = {f"{end:%Y-%m-%d}:{d}" for d in crossed}
        if not keys - done:
            continue
        users = alert_recipients(db, c)
        if not users:
            continue    # nobody to tell yet; alerts once an owner is set
        verb = "auto-renews" if c.auto_renew else "expires"
        notify_users(db, c.tenant_id, user_ids=users, kind="warning", link_path="/helpdesk/contracts",
                     subject=f"Contract {c.reference} {verb} on {end:%d %b %Y} ({min(crossed)}-day notice)",
                     message=f"'{c.title}' ({c.supplier_name or c.kind}) {verb} in {(end - now).days} days.")
        c.alerts_sent = sorted(done | keys)
        c.last_alert_at = now
        sent += 1
    db.commit()
    return sent
