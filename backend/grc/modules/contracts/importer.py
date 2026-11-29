"""Bulk contract import / repository migration (CSV or XLSX).

Reuses the asset-import wizard's machinery: its sheet reader (service._load_grid/_clean),
header-row detection and header auto-mapping (mapping.detect_header_row/guess_mapping,
driven by FIELDS below) and its date parser. Stateless the same way: the client re-sends
the file with the confirmed mapping.

  analyze  parse + suggest a column mapping + sample rows (no writes)
  preview  the full import run inside a transaction that is ROLLED BACK: per-row result
  commit   the same run, committed when there are no row errors (all-or-nothing)

Rows go through contracts.service.build_contract, so an import validates exactly like the
form. `parent_reference` names another contract (in the file or already saved); parents
are created before their children, so an existing repository with addenda lands as a tree.
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from grc.models import GRCUser, Team
from grc.models._60_helpdesk_native_models import HDCustomer, HDDepartment
from grc.modules.asset_import import mapping as M
from grc.modules.asset_import import service as asset_import

from . import service
from .models import Contract

_MAX_ROWS = 5000


def _f(label: str, *syn: str, required: bool = False) -> dict:
    return {"label": label, "syn": list(syn), "required": required}


FIELDS: Dict[str, dict] = {
    "reference": _f("Contract number", "contract no", "contract number", "contract id", "ref", required=True),
    "title": _f("Title", "name", "contract name", "description", "subject", required=True),
    "parent_reference": _f("Parent contract number", "parent", "parent contract", "master contract", "master reference"),
    "relation": _f("Relation to parent", "relationship", "addendum or renewal"),
    "kind": _f("Kind (supplier/customer/internal)", "contract kind", "category"),
    "contract_type": _f("Type", "contract type"),
    "supplier_name": _f("Supplier", "vendor", "supplier name", "vendor name", "counterparty"),
    "customer": _f("Customer", "customer name", "client"),
    "department": _f("Department", "dept", "business unit"),
    "support_reference": _f("Supplier support ID", "support id", "vendor reference"),
    "start_date": _f("Start date", "start", "effective date", "commencement date"),
    "end_date": _f("End date", "end", "expiry", "expiry date", "expiration date"),
    "auto_renew": _f("Auto renew (yes/no)", "auto renewal", "renews automatically"),
    "notice_days": _f("Notice days", "notice period", "notice"),
    "alert_days": _f("Alert days (e.g. 90,60,30)", "alerts", "reminder days"),
    "value": _f("Value", "amount", "contract value"),
    "currency": _f("Currency", "ccy"),
    "status": _f("Status (active/draft/terminated)", "contract status"),
    "accountable": _f("Accountable owner (email, team or department)", "accountable", "owner", "contract owner"),
    "responsible": _f("Responsible owner (email, team or department)", "responsible"),
    "primary_contact_name": _f("Primary contact name", "contact person", "primary contact"),
    "primary_contact_email": _f("Primary contact email", "contact email"),
    "primary_contact_phone": _f("Primary contact phone", "contact phone"),
    "primary_contact_role": _f("Primary contact role", "contact role", "designation"),
    "secondary_contact_name": _f("Secondary contact name", "secondary contact"),
    "secondary_contact_email": _f("Secondary contact email"),
    "secondary_contact_phone": _f("Secondary contact phone"),
    "secondary_contact_role": _f("Secondary contact role"),
    "notes": _f("Notes", "remarks", "comments"),
    "po_number": _f("PO number", "po", "po no", "purchase order", "purchase order number"),
    "po_date": _f("PO date", "purchase order date"),
}
_DATE_FIELDS = ("start_date", "end_date", "po_date")


def template_csv() -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(list(FIELDS))
    w.writerow(["MSA-001", "Core banking support", "", "", "supplier", "support", "Temenos", "", "",
                "TMN-88", "2026-01-01", "2028-12-31", "no", "30", "90,60,30", "250000", "USD", "active",
                "legal@bank.example", "IT Operations", "Jane Doe", "jane@vendor.example", "+1 555 0100",
                "Account manager", "", "", "", "", "", "PO-4471", "2025-12-15"])
    w.writerow(["MSA-001-A1", "Addendum 1: DR site", "MSA-001", "addendum"] + [""] * (len(FIELDS) - 4))
    return buf.getvalue()


def _grid(content: bytes, filename: str):
    grid = asset_import._clean(asset_import._load_grid(content, filename))
    if not grid:
        raise ValueError("No data rows found in the file.")
    h = M.detect_header_row(grid, fields=FIELDS)
    headers = [str(c if c is not None else "").strip() for c in grid[h]]
    data = grid[h + 1:]
    if len(data) > _MAX_ROWS:
        raise ValueError(f"Too many rows ({len(data)}); the limit is {_MAX_ROWS} per file.")
    return headers, data


def analyze(content: bytes, filename: str) -> dict:
    headers, data = _grid(content, filename)
    cols = [[r[i] for r in data[:25] if i < len(r)] for i in range(len(headers))]
    return {
        "columns": [h for h in headers if h],
        "row_count": len(data),
        "suggested_mapping": {h: v["field"] for h, v in M.guess_mapping(headers, cols, fields=FIELDS).items() if h},
        "fields": [{"key": k, "label": v["label"], "required": v["required"]} for k, v in FIELDS.items()],
        "sample_rows": [{h: _cell(r[i] if i < len(r) else None) for i, h in enumerate(headers) if h} for r in data[:5]],
    }


def _cell(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()[:10]
    return None if v is None else str(v).strip()


def _record(headers: List[str], row: List[Any], mapping: Dict[str, Optional[str]]) -> Dict[str, Any]:
    rec: Dict[str, Any] = {}
    for i, h in enumerate(headers):
        f = mapping.get(h)
        if f in FIELDS and i < len(row):
            v = _cell(row[i])
            if v not in (None, ""):
                rec[f] = v
    return rec


def _lookup(db: Session, tid: int, model, col, name: str) -> int:
    r = db.query(model.id).filter(model.tenant_id == tid, func.lower(col) == name.lower()).first()
    if not r:
        raise ValueError(f"Unknown {model.__name__.replace('HD', '').lower()} {name!r}.")
    return r[0]


def _owner(db: Session, tid: int, label: str, text: str) -> tuple:
    """email -> user; else a team name; else a department name."""
    if "@" in text:
        u = db.query(GRCUser.id).filter(func.lower(GRCUser.email) == text.lower()).first()
        if u:
            return "user", u[0]
        raise ValueError(f"{label}: no user with email {text!r}.")
    t = db.query(Team.id).filter(Team.tenant_id == tid, func.lower(Team.name) == text.lower()).first()
    if t:
        return "team", t[0]
    d = db.query(HDDepartment.id).filter(HDDepartment.tenant_id == tid, func.lower(HDDepartment.name) == text.lower()).first()
    if d:
        return "department", d[0]
    raise ValueError(f"{label}: {text!r} is not a user email, team or department.")


def _to_data(db: Session, tid: int, rec: Dict[str, Any], parent_id: Optional[int]) -> Dict[str, Any]:
    """Sheet record -> the dict build_contract takes (names resolved to ids)."""
    data: Dict[str, Any] = {k: rec[k] for k in ("reference", "title", "relation", "kind", "contract_type",
                                                 "supplier_name", "support_reference", "notice_days",
                                                 "alert_days", "value", "currency", "status", "notes",
                                                 "po_number") if k in rec}
    for k in _DATE_FIELDS:
        if k in rec:
            d = M._parse_date(rec[k])
            if d is None:
                raise ValueError(f"{k}: unreadable date {rec[k]!r}.")
            data[k] = d
    if "auto_renew" in rec:
        data["auto_renew"] = str(rec["auto_renew"]).lower() in ("yes", "y", "true", "1")
    if "customer" in rec:
        data["customer_id"] = _lookup(db, tid, HDCustomer, HDCustomer.customer_name, rec["customer"])
    if "department" in rec:
        data["department_id"] = _lookup(db, tid, HDDepartment, HDDepartment.name, rec["department"])
    for role in service.OWNER_ROLES:
        if role in rec:
            data[f"{role}_type"], data[f"{role}_id"] = _owner(db, tid, role, rec[role])
    for c in ("primary_contact", "secondary_contact"):
        parts = {k: rec.get(f"{c}_{k}", "") for k in service.CONTACT_KEYS}
        if any(parts.values()):
            data[c] = parts
    if parent_id:
        data["parent_id"] = parent_id
    return data


def run(db: Session, tid: int, content: bytes, filename: str, mapping: Dict[str, Optional[str]],
        *, commit: bool, user: Optional[str] = None) -> dict:
    """Import every row, parents first. Each row runs in its own savepoint so one bad row
    is reported without spoiling the rest. Committed only when commit=True and no row
    failed; otherwise everything is rolled back (preview)."""
    missing = [k for k, v in FIELDS.items() if v["required"] and k not in mapping.values()]
    if missing:
        raise ValueError(f"Map a column to: {', '.join(FIELDS[k]['label'] for k in missing)}.")
    headers, data = _grid(content, filename)
    recs = [(n, _record(headers, r, mapping)) for n, r in enumerate(data, start=2)]  # row 1 = header
    in_file = {r.get("reference") for _, r in recs if r.get("reference")}
    ids: Dict[str, int] = {}           # reference -> id, for contracts created in this run
    results: Dict[int, dict] = {}
    pending = list(recs)
    while pending:
        progressed, rest = False, []
        for n, rec in pending:
            pref = rec.get("parent_reference")
            if pref and pref in in_file and pref not in ids and pref != rec.get("reference"):
                rest.append((n, rec))  # its parent is later in the file (or failed: see below)
                continue
            progressed = True
            results[n] = _one(db, tid, rec, pref, ids, user)
        if not progressed:  # parents that never came: failed rows or a parent cycle in the file
            for n, rec in rest:
                results[n] = {"ok": False, "error": f"Parent {rec['parent_reference']!r} was not imported "
                                                     "(it has an error, or the parents form a cycle)."}
            break
        pending = rest
    rows = [dict(row=n, reference=rec.get("reference"), title=rec.get("title"),
                 parent_reference=rec.get("parent_reference"), **results[n]) for n, rec in recs]
    errors = [r for r in rows if not r["ok"]]
    committed = commit and not errors
    db.commit() if committed else db.rollback()
    return {"total": len(rows), "valid": len(rows) - len(errors), "errors": len(errors),
            "committed": committed, "created": len(rows) if committed else 0, "rows": rows}


def _one(db: Session, tid: int, rec: Dict[str, Any], pref: Optional[str], ids: Dict[str, int],
         user: Optional[str]) -> dict:
    sp = db.begin_nested()
    try:
        parent_id = None
        if pref:
            parent_id = ids.get(pref) or db.query(Contract.id).filter(
                Contract.tenant_id == tid, Contract.reference == pref).scalar()
            if not parent_id:
                raise ValueError(f"Unknown parent contract {pref!r}.")
        row = service.build_contract(db, tid, _to_data(db, tid, rec, parent_id), user)
        sp.commit()
        ids[row.reference] = row.id
        return {"ok": True, "error": None}
    except ValueError as exc:
        sp.rollback()
        return {"ok": False, "error": str(exc)}
    except SQLAlchemyError:  # e.g. a value longer than its column
        sp.rollback()
        return {"ok": False, "error": "Could not save this row: a value is too long or invalid."}
