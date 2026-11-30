"""Contract management: validation, effective status, ticket coverage, the contract
SLA override and renewal alerts. In-memory SQLite with only the tables the module
touches (FKs to uncreated tables are inert on SQLite)."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, GRCUser, ITAsset
from grc.models._34_workflow_automation_engine_standalone_config_driven import WorkflowNotification
from grc.models._60_helpdesk_native_models import (
    HDCustomer, HDDepartment, HDServiceLevelAgreement, HDServiceLevelPriority, HDTicket,
)
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem
from grc.modules.contracts import service as S
from grc.modules.contracts.models import Contract, ContractAsset

TID = 1
NOW = datetime(2026, 11, 25, 12, 0, 0)


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        GRCUser.__table__, ITAsset.__table__, HDCustomer.__table__, HDDepartment.__table__,
        HDServiceLevelAgreement.__table__, HDServiceLevelPriority.__table__,
        HDTicket.__table__, HDConfigurationItem.__table__, WorkflowNotification.__table__,
        Contract.__table__, ContractAsset.__table__,
    ])
    monkeypatch.setattr(S, "_now", lambda: NOW)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _add(db, obj):
    db.add(obj)
    db.commit()
    return obj


def sla(db, name="Gold", priority_id=None, enabled=True):
    s = HDServiceLevelAgreement(tenant_id=TID, service_level=name, enabled=enabled)
    s.priorities = [HDServiceLevelPriority(priority_id=priority_id, response_time=3600, resolution_time=7200)]
    return _add(db, s)


def mk(db, **kw):
    d = dict(reference=f"C-{datetime.utcnow().timestamp()}", title="Support", kind="supplier",
             supplier_name="Cisco", start_date="2026-01-01", end_date="2027-01-01")
    d.update(kw)
    return S.create_contract(db, TID, d, user="t@x")


# ── validation ──────────────────────────────────────────────────────────────

def test_create_requires_reference_and_title(db):
    with pytest.raises(ValueError, match="reference"):
        S.create_contract(db, TID, {"title": "x", "kind": "supplier", "supplier_name": "V"})
    with pytest.raises(ValueError, match="title"):
        S.create_contract(db, TID, {"reference": "R1", "kind": "supplier", "supplier_name": "V"})


def test_create_rejects_unknown_kind_and_bad_dates(db):
    with pytest.raises(ValueError, match="kind"):
        mk(db, kind="partner")
    with pytest.raises(ValueError, match="after the start date"):
        mk(db, start_date="2027-01-01", end_date="2026-01-01")


def test_party_rules_per_kind(db):
    with pytest.raises(ValueError, match="supplier_name"):
        mk(db, supplier_name=None)
    with pytest.raises(ValueError, match="customer"):
        mk(db, kind="customer")
    with pytest.raises(ValueError, match="department"):
        mk(db, kind="internal")


def test_supplier_contract_cannot_carry_ticket_sla(db):
    s = sla(db)
    with pytest.raises(ValueError, match="SLA"):
        mk(db, sla_id=s.id)


def test_duplicate_reference_rejected(db):
    mk(db, reference="R-1")
    with pytest.raises(ValueError, match="already"):
        mk(db, reference="R-1")


def test_foreign_tenant_asset_rejected(db):
    other = _add(db, ITAsset(tenant_id=99, name="x", asset_type="infrastructure"))
    with pytest.raises(ValueError, match="asset"):
        mk(db, asset_ids=[other.id])


def test_update_changes_only_sent_keys_and_replaces_assets(db):
    a1 = _add(db, ITAsset(tenant_id=TID, name="r1", asset_type="infrastructure"))
    a2 = _add(db, ITAsset(tenant_id=TID, name="r2", asset_type="infrastructure"))
    c = mk(db, asset_ids=[a1.id])
    S.update_contract(db, TID, c.id, {"title": "New", "asset_ids": [a2.id]})
    row = S.get_contract(db, TID, c.id)
    assert row["title"] == "New" and row["supplier_name"] == "Cisco"
    assert [a["id"] for a in row["assets"]] == [a2.id]


# ── effective status ────────────────────────────────────────────────────────

@pytest.mark.parametrize("kw,expected", [
    (dict(end_date="2027-06-01"), "active"),
    (dict(end_date="2026-12-10", notice_days=30), "expiring_soon"),
    (dict(start_date="2025-01-01", end_date="2026-11-01"), "expired"),
    (dict(start_date="2027-01-01", end_date="2028-01-01"), "pending"),
    (dict(end_date=None), "active"),
    (dict(status="terminated"), "terminated"),
    (dict(status="draft"), "draft"),
])
def test_effective_status(db, kw, expected):
    c = mk(db, **kw)
    assert S.get_contract(db, TID, c.id)["effective_status"] == expected


def test_auto_renew_rolls_end_forward_instead_of_expiring(db):
    c = mk(db, start_date="2025-01-01", end_date="2026-01-01", auto_renew=True)
    row = S.get_contract(db, TID, c.id)
    assert row["effective_status"] == "active"
    assert row["next_end_date"].startswith("2027-01-01")


# ── ticket coverage and SLA override ────────────────────────────────────────

def _ticket(db, **kw):
    return _add(db, HDTicket(tenant_id=TID, subject="t", **kw))


def test_contracts_for_ticket_by_asset_customer_and_department(db):
    asset = _add(db, ITAsset(tenant_id=TID, name="core-sw", asset_type="infrastructure"))
    ci = _add(db, HDConfigurationItem(tenant_id=TID, code="CI-1", name="core-sw", ava_asset_id=asset.id))
    cust = _add(db, HDCustomer(tenant_id=TID, customer_name="Retail"))
    dept = _add(db, HDDepartment(tenant_id=TID, name="Treasury"))
    c_asset = mk(db, reference="A", asset_ids=[asset.id])
    c_cust = mk(db, reference="B", kind="customer", customer_id=cust.id, supplier_name=None)
    c_dept = mk(db, reference="C", kind="internal", department_id=dept.id, supplier_name=None)
    mk(db, reference="D", asset_ids=[asset.id], status="terminated")           # inactive: excluded
    t = _ticket(db, ci_id=ci.id, customer_id=cust.id, department_id=dept.id)
    got = {r["id"]: r["covers_by"] for r in S.contracts_for_ticket(db, t)}
    assert got == {c_asset.id: "asset", c_cust.id: "customer", c_dept.id: "department"}


def test_contract_sla_prefers_asset_then_customer_then_department(db):
    asset = _add(db, ITAsset(tenant_id=TID, name="atm", asset_type="infrastructure"))
    ci = _add(db, HDConfigurationItem(tenant_id=TID, code="CI-2", name="atm", ava_asset_id=asset.id))
    cust = _add(db, HDCustomer(tenant_id=TID, customer_name="Branches"))
    dept = _add(db, HDDepartment(tenant_id=TID, name="Ops"))
    s_cust, s_dept, s_asset = sla(db, "Cust"), sla(db, "Dept"), sla(db, "Asset")
    mk(db, reference="X1", kind="internal", department_id=dept.id, sla_id=s_dept.id, supplier_name=None)
    mk(db, reference="X2", kind="customer", customer_id=cust.id, sla_id=s_cust.id, supplier_name=None)
    t = _ticket(db, ci_id=ci.id, customer_id=cust.id, department_id=dept.id)
    assert S.contract_sla_for_ticket(db, t).id == s_cust.id
    mk(db, reference="X3", kind="customer", customer_id=cust.id, sla_id=s_asset.id,
       supplier_name=None, asset_ids=[asset.id])
    assert S.contract_sla_for_ticket(db, t).id == s_asset.id


def test_supplier_contract_never_drives_sla_and_disabled_or_wrong_priority_sla_ignored(db):
    cust = _add(db, HDCustomer(tenant_id=TID, customer_name="HQ"))
    off = sla(db, "Off", enabled=False)
    p2_only = sla(db, "P2", priority_id=2)
    mk(db, reference="S1", kind="customer", customer_id=cust.id, sla_id=off.id, supplier_name=None)
    t = _ticket(db, customer_id=cust.id, priority_id=1)
    assert S.contract_sla_for_ticket(db, t) is None
    mk(db, reference="S2", kind="customer", customer_id=cust.id, sla_id=p2_only.id, supplier_name=None)
    assert S.contract_sla_for_ticket(db, t) is None


# ── renewal alerts ──────────────────────────────────────────────────────────

def test_renewal_alert_sent_once_inside_window_to_owner(db):
    _add(db, GRCUser(id=7, username="owner", email="owner@x.test", is_active=True))
    mk(db, reference="N1", end_date="2026-12-10", notice_days=30, owner_user_id=7)
    mk(db, reference="N2", end_date="2027-06-01", notice_days=30, owner_user_id=7)   # outside window
    mk(db, reference="N3", end_date="2026-12-01", notice_days=30)                    # no owner
    assert S.send_renewal_alerts(db, TID) == 1
    assert S.send_renewal_alerts(db, TID) == 0
    n = db.query(WorkflowNotification).all()
    assert len(n) == 1 and n[0].user_id == 7 and "N1" in n[0].subject


def test_summary_counts(db):
    mk(db, reference="Q1")
    mk(db, reference="Q2", end_date="2026-12-10")
    mk(db, reference="Q3", start_date="2025-01-01", end_date="2026-01-01")
    s = S.summary(db, TID)
    assert (s["total"], s["active"], s["expiring_soon"], s["expired"]) == (3, 1, 1, 1)
